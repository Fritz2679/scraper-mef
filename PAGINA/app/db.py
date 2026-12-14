"""Conexión a la base de datos (Postgres en Railway; SQLite en local) y lecturas por base."""
import base64
import json
import os
import re
import threading
import time
from collections import OrderedDict
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone

import pandas as pd
from sqlalchemy import create_engine, event, exc, inspect, text

from .catalogo import BASES, INTERNAS


def url_base_datos():
    url = os.environ.get("DATABASE_URL", "sqlite:///fiscal_local.db")
    # Railway entrega postgresql://…; SQLAlchemy necesita el driver explícito
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


_motor = None
# Tope de cada consulta en el servidor de la página (segundos; main.py lo fija al arrancar). Los scrapers de GitHub usan
# este mismo módulo sin tope: sus cargas y mantenimientos pueden tardar más.
TOPE_CONSULTA_S = None


def _opciones(url):
    """Que una caída de Neon o de la red no deje hilos esperando para siempre: sin estos topes, unas pocas consultas
    colgadas agotaban los hilos del servidor y la página entera dejaba de responder."""
    if not url.startswith("postgresql"):
        return {}
    return {"connect_args": {"connect_timeout": 15},       # Neon despierta en 1-5 s; 15 s = la base no está
            "pool_timeout": 20,                            # esperar una conexión libre del pool, a lo más 20 s
            "pool_recycle": 280}                           # Neon cierra las conexiones inactivas a los 5 min


_candado = threading.Lock()
_creadas = set()


def motor():
    global _motor
    if _motor is not None:
        return _motor
    with _candado:                                  # dos peticiones simultáneas al arrancar no crean dos motores
        if _motor is None:
            _motor = _nuevo_motor()
    return _motor


def _nuevo_motor():
    url = url_base_datos()
    m = create_engine(url, pool_pre_ping=True, **_opciones(url))
    if TOPE_CONSULTA_S and m.dialect.name == "postgresql":
        @event.listens_for(m, "connect")
        def _tope(conexion, _registro):
            try:
                with conexion.cursor() as cur:
                    cur.execute(f"SET statement_timeout = {int(TOPE_CONSULTA_S * 1000)}")
                conexion.commit()
            except Exception:          # un pooler que no acepte SET no debe tumbar la conexión: se sigue sin tope
                conexion.rollback()
    _crear(m, "CREATE TABLE IF NOT EXISTS cargas (id INTEGER PRIMARY KEY, fecha TEXT, origen TEXT, resumen TEXT)"
           if m.dialect.name == "sqlite" else "CREATE TABLE IF NOT EXISTS cargas (id SERIAL PRIMARY KEY, fecha TEXT, origen TEXT, resumen TEXT)")
    return m


def _crear(m, sentencia):
    """Un CREATE TABLE IF NOT EXISTS que aguanta la carrera: en Postgres, dos conexiones que crean la misma tabla en el
    mismo instante chocan (UniqueViolation en pg_type) y una petición devolvía error 500."""
    try:
        with m.begin() as cx:
            cx.execute(text(sentencia))
    except (exc.IntegrityError, exc.ProgrammingError):
        nombre = re.search(r"CREATE TABLE IF NOT EXISTS\s+\"?(\w+)", sentencia, re.I).group(1)
        if not inspect(m).has_table(nombre):
            raise


def crear_tablas(*sentencias):
    """Crea las tablas auxiliares una sola vez por proceso (antes, cada lectura de un documento, del IPC o del avance
    abría una transacción de escritura solo para el CREATE TABLE IF NOT EXISTS)."""
    if all(x in _creadas for x in sentencias):
        return
    m = motor()
    with _candado:
        for x in sentencias:
            if x not in _creadas:
                _crear(m, x)
                _creadas.add(x)


def vaciar(cx, tabla):
    """Borra todas las filas de una tabla dentro de la transacción «cx». En Postgres con TRUNCATE, que devuelve el espacio
    al instante: DELETE deja filas muertas y, tras varias reescrituras completas, la tabla ocupaba el doble en Neon."""
    if cx.dialect.name == "postgresql":
        cx.execute(text(f'TRUNCATE TABLE "{tabla}"'))
    else:
        cx.execute(text(f'DELETE FROM "{tabla}"'))
    invalidar()


def reiniciar_motor():
    """Para las pruebas: vuelve a leer DATABASE_URL."""
    global _motor
    _motor = None
    _creadas.clear()


def existe(tabla):
    return inspect(motor()).has_table(tabla)


def guardar(base_id, df):
    """Reemplaza en la tabla las filas de los mismos periodos, departamentos y niveles que trae df (recargar no duplica)."""
    b = BASES[base_id]
    if df.empty:
        return 0
    m = motor()
    with m.begin() as cx:
        if existe(b.tabla):                            # una columna nueva del catálogo se agrega a la tabla existente
            tiene = {c["name"] for c in inspect(cx).get_columns(b.tabla)}
            for col in b.columnas:
                if col not in tiene:
                    tipo = "DOUBLE PRECISION" if pd.api.types.is_numeric_dtype(df[col]) else "TEXT"
                    cx.execute(text(f'ALTER TABLE "{b.tabla}" ADD COLUMN "{col}" {tipo}'))
        if existe(b.tabla) and b.reemplaza_periodo:
            # la serie completa: se borra el tramo de periodos que trae, en todos los departamentos (un lote puede
            # cambiar de departamento cuando se cruza con el mapa)
            for nivel, g in df.groupby("_nivel"):
                p = g["_anio"] * 100 + g["_mes"]
                cx.execute(text(f'DELETE FROM "{b.tabla}" WHERE _nivel = :n AND (_anio * 100 + _mes) BETWEEN :p0 AND :p1'),
                           {"n": nivel, "p0": int(p.min()), "p1": int(p.max())})
        elif existe(b.tabla):
            # un solo DELETE por cada 400 claves (antes, uno por clave: cada uno recorría la tabla entera)
            claves = [(int(a), int(m), str(d), str(n)) for a, m, d, n in df[INTERNAS].drop_duplicates().itertuples(index=False)]
            for i in range(0, len(claves), 400):
                lote, params = claves[i:i + 400], {}
                for j, (a, m, d, n) in enumerate(lote):
                    params.update({f"a{j}": a, f"m{j}": m, f"d{j}": d, f"n{j}": n})
                valores = ", ".join(f"(:a{j}, :m{j}, :d{j}, :n{j})" for j in range(len(lote)))
                cx.execute(text(f'DELETE FROM "{b.tabla}" WHERE (_anio, _mes, _depto, _nivel) IN (VALUES {valores})'), params)
        df[b.columnas + INTERNAS].to_sql(b.tabla, cx, if_exists="append", index=False, chunksize=5000)
    invalidar()
    return len(df)


# ── caché de lecturas ────────────────────────────────────────────────────────
# Neon cobra (en el plan gratuito, limita) la transferencia de datos que salen de la base: ~5 GB al mes. Sin caché, cada
# pestaña que se abría volvía a bajar las tablas completas del departamento. Ahora el servidor guarda en memoria lo que ya
# leyó y solo vuelve a Neon si la tabla cambió. Para saberlo pide la «versión» de la tabla (unos bytes): un contador en
# la tabla cache_versiones que un disparador (trigger) de la propia base sube con cada INSERT, UPDATE, DELETE o TRUNCATE.
# Así se detectan también las cargas de los flujos de GitHub Actions, que escriben directo en Neon, y la versión no cambia
# cuando Neon apaga y vuelve a encender la base (lo hace tras 5 minutos sin uso). Si no se pudiera crear el disparador,
# se usan los contadores de Postgres (pg_stat_user_tables), que vuelven a cero en cada encendido. Lo que escribe la propia
# página se borra de la caché en el acto (invalidar). En SQLite (pruebas y uso local) no hay caché.
CACHE_MAX = int(float(os.environ.get("CACHE_MB", "80")) * 2**20)    # memoria total de la caché (el servidor tiene 512 MB)
CACHE_ITEM_MAX = CACHE_MAX // 3                                      # una lectura más grande no se guarda
VERSION_CADA_S = 2.0                                                 # la versión de una tabla se vuelve a pedir a lo más cada 2 s
_cache, _cache_bytes, _versiones = OrderedDict(), [0], {}
_cache_lock = threading.Lock()
CACHE_STATS = {"aciertos": 0, "lecturas": 0, "sin_cache": 0, "version_falla": 0}
# solo las lecturas de la página (peticiones GET; main.py lo activa por petición) usan la caché: las cargas, las subidas,
# las correcciones y los scripts de GitHub Actions leen siempre directo de la base
USAR_CACHE = ContextVar("usar_cache", default=False)


def invalidar():
    """Vacía la caché (la llaman las escrituras de la página: cargas, subidas, correcciones)."""
    with _cache_lock:
        _cache.clear()
        _versiones.clear()
        _cache_bytes[0] = 0


_con_disparador, _sin_disparador = {}, {}          # tabla -> oid con disparador ya puesto · tabla -> (momento, error)
_disparador_lock = threading.Lock()                  # de a uno: dos peticiones a la vez chocaban al crear la función
REINTENTO_S = 300                                    # una tabla donde falló se vuelve a intentar a los 5 minutos


def _disparador(cx, tabla, oid):
    """Crea (una vez por tabla y proceso) el disparador que sube la versión de la tabla en cada escritura. True si quedó.
    «oid» identifica la tabla: si se borró y se volvió a crear, es otra y necesita su propio disparador."""
    if _con_disparador.get(tabla) == oid:
        return True
    fallo = _sin_disparador.get(tabla)
    if fallo and time.monotonic() - fallo[0] < REINTENTO_S:
        return False
    with _disparador_lock:
        if _con_disparador.get(tabla) == oid:
            return True
        return _crear_disparador(cx, tabla, oid)


def _crear_disparador(cx, tabla, oid):
    try:
        with cx.begin_nested():
            # un candado de la base: tampoco choca con otro proceso (los flujos de GitHub Actions) que lo cree a la vez
            cx.execute(text("SELECT pg_advisory_xact_lock(hashtext('cache_versiones'))"))
            cx.execute(text("CREATE TABLE IF NOT EXISTS cache_versiones (tabla TEXT PRIMARY KEY, v BIGINT NOT NULL DEFAULT 0)"))
            cx.execute(text("""CREATE OR REPLACE FUNCTION cache_marcar() RETURNS trigger LANGUAGE plpgsql AS $f$
                BEGIN
                    INSERT INTO cache_versiones (tabla, v) VALUES (TG_TABLE_NAME, 1)
                    ON CONFLICT (tabla) DO UPDATE SET v = cache_versiones.v + 1;
                    RETURN NULL;
                END $f$"""))
            cx.execute(text(f'CREATE OR REPLACE TRIGGER cache_marca AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON "{tabla}" '
                            f'FOR EACH STATEMENT EXECUTE FUNCTION cache_marcar()'))
        cx.commit()
        _con_disparador[tabla] = oid
        _sin_disparador.pop(tabla, None)
        return True
    except exc.SQLAlchemyError as e:
        cx.rollback()
        _sin_disparador[tabla] = (time.monotonic(), str(getattr(e, "orig", e)).splitlines()[0][:200])
        return False


def _version(tabla):
    """Versión de la tabla en Postgres (cambia con cualquier escritura); None = sin caché (SQLite o no se pudo saber)."""
    m = motor()
    if m.dialect.name != "postgresql":
        return None
    ahora = time.monotonic()
    with _cache_lock:
        v = _versiones.get(tabla)
        if v is not None and ahora - v[1] < VERSION_CADA_S:
            return v[0]
    try:
        with m.connect() as cx:
            oid = cx.execute(text("SELECT to_regclass(:q)::oid"), {"q": f'"{tabla}"'}).scalar()
            if oid is None:
                return None                                  # la tabla aún no existe: nada que guardar
            if _disparador(cx, tabla, oid):
                n = cx.execute(text("SELECT v FROM cache_versiones WHERE tabla = :t"), {"t": tabla}).scalar()
                r = ("disparador", oid, n or 0)
            else:
                r = cx.execute(text("SELECT s.n_tup_ins, s.n_tup_upd, s.n_tup_del, c.relfilenode, pg_postmaster_start_time() "
                                    "FROM pg_stat_user_tables s JOIN pg_class c ON c.oid = s.relid WHERE s.relname = :t"), {"t": tabla}).first()
    except exc.SQLAlchemyError:
        CACHE_STATS["version_falla"] += 1
        return None
    valor = tuple(str(x) for x in r) if r else None
    with _cache_lock:
        _versiones[tabla] = (valor, ahora)
    return valor


def _con_cache(tabla, clave, cargar):
    """El DataFrame de «cargar()», guardado en memoria mientras la tabla no cambie. Devuelve siempre una copia."""
    v = _version(tabla) if USAR_CACHE.get() else None
    if v is None:
        CACHE_STATS["sin_cache"] += 1
        return cargar()
    clave = (tabla, clave)
    with _cache_lock:
        e = _cache.get(clave)
        if e is not None and e[0] == v:
            _cache.move_to_end(clave)
            CACHE_STATS["aciertos"] += 1
            return e[1].copy()
    df = cargar()
    CACHE_STATS["lecturas"] += 1
    tam = int(df.memory_usage(deep=True).sum())
    if tam <= CACHE_ITEM_MAX:
        with _cache_lock:
            viejo = _cache.pop(clave, None)
            if viejo is not None:
                _cache_bytes[0] -= viejo[2]
            _cache[clave] = (v, df.copy(), tam)
            _cache_bytes[0] += tam
            while _cache_bytes[0] > CACHE_MAX and _cache:
                _, (_, _, t) = _cache.popitem(last=False)          # sale lo que lleva más tiempo sin usarse
                _cache_bytes[0] -= t
    return df


def estado_cache():
    with _cache_lock:
        return {**CACHE_STATS, "entradas": len(_cache), "mb": round(_cache_bytes[0] / 2**20, 1), "tope_mb": round(CACHE_MAX / 2**20),
                "con_disparador": len(_con_disparador), "sin_disparador": len(_sin_disparador),
                "tablas_sin_disparador": {t: err for t, (_, err) in _sin_disparador.items()}}


def _filtro(b, deptos, niveles, desde, hasta):
    """(WHERE, parámetros) de una base por departamento, nivel y periodo; None si no puede haber filas."""
    if not deptos or (b.usa_niveles and not niveles):
        return None
    params = {f"d{i}": d for i, d in enumerate(deptos)}
    filtro = [f"_depto IN ({', '.join(':' + k for k in params)})"]
    if b.usa_niveles:
        params.update({f"n{i}": n for i, n in enumerate(niveles)})
        filtro.append(f"_nivel IN ({', '.join(':n' + str(i) for i in range(len(niveles)))})")
    a0, m0 = int(desde[:4]), int(desde[5:7])
    a1, m1 = int(hasta[:4]), int(hasta[5:7])
    if b.periodicidad == "anual":
        filtro.append("_anio BETWEEN :a0 AND :a1")
        params.update(a0=a0, a1=a1)
    else:
        filtro.append("(_anio * 100 + _mes) BETWEEN :p0 AND :p1")
        params.update(p0=a0 * 100 + m0, p1=a1 * 100 + m1)
    return " AND ".join(filtro), params


def _orden(b):
    return ["_anio", "_mes", "_depto", "_nivel"] + [c for c in b.columnas if c not in ("AÑO", "MES", b.valor)]


def leer(base_id, deptos, niveles, desde, hasta):
    """Filas de una base filtradas por departamento, nivel (códigos E/R/M) y periodo (AAAA-MM), en el orden de las hojas."""
    b = BASES[base_id]
    f = _filtro(b, deptos, niveles, desde, hasta)
    if f is None or not existe(b.tabla):
        return pd.DataFrame(columns=b.columnas)

    def cargar():
        with motor().connect() as cx:
            df = _completar(pd.read_sql(text(f'SELECT * FROM "{b.tabla}" WHERE {f[0]}'), cx, params=f[1]), b)
        orden = _orden(b)
        df = df.sort_values(orden, ascending=[False, True] + [True] * (len(orden) - 2), kind="stable")
        return df[b.columnas].reset_index(drop=True)
    return _con_cache(b.tabla, ("leer", f[0], tuple(sorted(f[1].items()))), cargar)


def iterar(base_id, deptos, niveles, desde, hasta, lote=20000):
    """Las mismas filas y el mismo orden que leer(), por partes de `lote` filas (DataFrames con las columnas de la hoja),
    ordenadas en la base de datos. Para las descargas grandes: el detalle municipal de dos años (más de 350 mil filas)
    leído entero pasaba los 512 MB del servidor y Render lo reiniciaba (502)."""
    b = BASES[base_id]
    f = _filtro(b, deptos, niveles, desde, hasta)
    if f is None or not existe(b.tabla):
        return
    with motor().connect().execution_options(stream_results=True) as cx:
        tiene = {c["name"] for c in inspect(cx).get_columns(b.tabla)}
        orden = ", ".join(f'"{c}"' + (" DESC" if i == 0 else "") for i, c in enumerate(_orden(b)) if c in tiene)
        for parte in pd.read_sql(text(f'SELECT * FROM "{b.tabla}" WHERE {f[0]} ORDER BY {orden}'), cx, params=f[1],
                                 chunksize=lote):
            yield _completar(parte, b)[b.columnas]


def muestra(base_id, deptos, niveles, desde, hasta, filas):
    """(número de filas, las primeras «filas» en el orden de las hojas), contadas y cortadas en la base de datos: la
    vista previa de descargas antes leía la base entera (cientos de miles de filas) para mostrar 8, en cada cambio de filtro."""
    b = BASES[base_id]
    f = _filtro(b, deptos, niveles, desde, hasta)
    if f is None or not existe(b.tabla):
        return 0, pd.DataFrame(columns=b.columnas)
    with motor().connect() as cx:
        tiene = {c["name"] for c in inspect(cx).get_columns(b.tabla)}
        orden = ", ".join(f'"{c}"' + (" DESC" if i == 0 else "") for i, c in enumerate(_orden(b)) if c in tiene)
        total = cx.execute(text(f'SELECT COUNT(*) FROM "{b.tabla}" WHERE {f[0]}'), f[1]).scalar()
        df = pd.read_sql(text(f'SELECT * FROM "{b.tabla}" WHERE {f[0]} ORDER BY {orden} LIMIT {int(filas)}'), cx, params=f[1])
    return int(total or 0), _completar(df, b)[b.columnas]


def distintos(base_id, columnas, donde="", params=None):
    """Combinaciones distintas de unas columnas (lista de tuplas), calculadas en la base de datos: por ejemplo los meses
    o los RUC de una base sin bajar sus cientos de miles de filas. «donde» es SQL con parámetros con nombre."""
    b = BASES[base_id]
    if not existe(b.tabla):
        return []
    cols = ", ".join(f'"{c}"' for c in columnas)
    with motor().connect() as cx:
        return [tuple(f) for f in cx.execute(text(f'SELECT DISTINCT {cols} FROM "{b.tabla}"' + (f" WHERE {donde}" if donde else "")), params or {}).all()]


def filas_donde(base_id, donde, params=None):
    """Las filas de una base que cumplen una condición SQL (con las columnas del catálogo), sin bajar el resto."""
    b = BASES[base_id]
    if not existe(b.tabla):
        return pd.DataFrame(columns=b.columnas)

    def cargar():
        with motor().connect() as cx:
            df = _completar(pd.read_sql(text(f'SELECT * FROM "{b.tabla}" WHERE {donde}'), cx, params=params or {}), b)
        orden = _orden(b)                                # el mismo orden que leer(): «el primero de cada grupo» no cambia
        df = df.sort_values(orden, ascending=[False, True] + [True] * (len(orden) - 2), kind="stable")
        return df[b.columnas].reset_index(drop=True)
    return _con_cache(b.tabla, ("donde", donde, tuple(sorted((params or {}).items()))), cargar)


def filas_guardadas(base_id, depto, anio, meses):
    """Filas tal como están en la tabla (con sus columnas internas) de un departamento, año y meses."""
    b = BASES[base_id]
    if not meses or not existe(b.tabla):
        return pd.DataFrame(columns=b.columnas + INTERNAS)
    params = {"d": depto, "a": int(anio), **{f"m{i}": int(m) for i, m in enumerate(meses)}}
    with motor().connect() as cx:
        df = pd.read_sql(text(f'SELECT * FROM "{b.tabla}" WHERE _depto = :d AND _anio = :a AND _mes IN '
                              f'({", ".join(":m" + str(i) for i in range(len(meses)))})'), cx, params=params)
    return df[[c for c in b.columnas + INTERNAS if c in df.columns]]


def leer_todo(base_id):
    """Todas las filas de una base, sin columnas internas (None si está vacía)."""
    b = BASES[base_id]
    if not existe(b.tabla):
        return None

    def cargar():
        with motor().connect() as cx:
            return _completar(pd.read_sql(text(f'SELECT * FROM "{b.tabla}"'), cx), b)[b.columnas]
    return _con_cache(b.tabla, ("todo",), cargar)


def _completar(df, b):
    """Una columna que el catálogo agregó después de crear la tabla (se crea en la próxima carga) sale vacía."""
    for c in b.columnas:
        if c not in df.columns:
            df[c] = None
    return df


def disponibilidad():
    """Por base: departamentos cargados, primer y último periodo y número de filas. Una consulta por base (la página la
    pide cada vez que se abre)."""
    salida = {}
    m = motor()
    tablas = set(inspect(m).get_table_names())
    with m.connect() as cx:
        for b in BASES.values():
            if b.tabla not in tablas:
                salida[b.id] = {"filas": 0, "departamentos": [], "desde": None, "hasta": None}
                continue
            filas = cx.execute(text(f'SELECT _depto, COUNT(*), MIN(_anio * 100 + _mes), MAX(_anio * 100 + _mes) FROM "{b.tabla}" '
                                    f'GROUP BY _depto ORDER BY _depto')).all()
            periodo = (lambda p: None if p is None else (str(p // 100) if b.periodicidad == "anual" else f"{p // 100}-{p % 100:02d}"))
            salida[b.id] = {"filas": int(sum(f[1] for f in filas)), "departamentos": [f[0] for f in filas],
                            "desde": periodo(min((f[2] for f in filas), default=None)), "hasta": periodo(max((f[3] for f in filas), default=None))}
    return salida


def registrar_carga(origen, resumen):
    with motor().begin() as cx:
        cx.execute(text("INSERT INTO cargas (fecha, origen, resumen) VALUES (:f, :o, :r)"),
                   {"f": datetime.now(timezone.utc).isoformat(timespec="seconds"), "o": origen, "r": json.dumps(resumen, ensure_ascii=False)})


def ultima_carga():
    with motor().connect() as cx:
        r = cx.execute(text("SELECT fecha, origen, resumen FROM cargas ORDER BY id DESC LIMIT 1")).first()
    return None if r is None else {"fecha": r[0], "origen": r[1], "resumen": json.loads(r[2])}


# ── Avance de los scrapers en GitHub (barra de carga de la página): una fila por corrida y tramo ──
def _progreso():
    crear_tablas("CREATE TABLE IF NOT EXISTS progreso (corrida TEXT, tramo INTEGER, fraccion REAL, texto TEXT, fecha TEXT, "
                 "PRIMARY KEY (corrida, tramo))")


def guardar_progreso(corrida, tramo, fraccion, texto):
    _progreso()
    ahora = datetime.now(timezone.utc)
    with motor().begin() as cx:
        cx.execute(text("DELETE FROM progreso WHERE (corrida = :c AND tramo = :t) OR fecha < :viejo"),
                   {"c": str(corrida), "t": int(tramo), "viejo": (ahora - timedelta(days=7)).isoformat(timespec="seconds")})
        cx.execute(text("INSERT INTO progreso (corrida, tramo, fraccion, texto, fecha) VALUES (:c, :t, :x, :tx, :f)"),
                   {"c": str(corrida), "t": int(tramo), "x": float(fraccion), "tx": texto[:200], "f": ahora.isoformat(timespec="seconds")})


def progreso(corridas):
    """{corrida: [{tramo, fraccion, texto, fecha}]} de las corridas pedidas."""
    corridas = [str(c) for c in corridas]
    if not corridas:
        return {}
    _progreso()
    params = {f"c{i}": c for i, c in enumerate(corridas)}
    with motor().connect() as cx:
        filas = cx.execute(text(f"SELECT corrida, tramo, fraccion, texto, fecha FROM progreso WHERE corrida IN "
                                f"({', '.join(':' + k for k in params)}) ORDER BY tramo"), params).all()
    salida = {}
    for c, t, x, tx, f in filas:
        salida.setdefault(c, []).append({"tramo": t, "fraccion": x, "texto": tx, "fecha": f})
    return salida


# ── Documentos (notas, ESTAD fiscal, archivos de los notebooks): un archivo por nombre ──
def _documentos():
    crear_tablas("CREATE TABLE IF NOT EXISTS documentos (nombre TEXT PRIMARY KEY, contenido TEXT, modificado TEXT, fecha TEXT)")


def guardar_documento(nombre, contenido, modificado):
    _documentos()
    with motor().begin() as cx:
        cx.execute(text("DELETE FROM documentos WHERE nombre = :n"), {"n": nombre})
        cx.execute(text("INSERT INTO documentos (nombre, contenido, modificado, fecha) VALUES (:n, :c, :m, :f)"),
                   {"n": nombre, "c": contenido, "m": modificado, "f": datetime.now(timezone.utc).isoformat(timespec="seconds")})


def documento(nombre):
    """(contenido, modificado) o None."""
    _documentos()
    with motor().connect() as cx:
        r = cx.execute(text("SELECT contenido, modificado FROM documentos WHERE nombre = :n"), {"n": nombre}).first()
    return None if r is None else (r[0], r[1])


# ── Archivos generados por los notebooks (Excel del procesamiento fiscal, variaciones, proyectos) ──
# Se guardan como documentos «archivo:<carpeta>/<nombre>» con el contenido en base64.
def guardar_archivo(carpeta, nombre, contenido):
    guardar_documento(f"archivo:{carpeta}/{nombre}", base64.b64encode(contenido).decode("ascii"),
                      datetime.now(timezone.utc).isoformat(timespec="seconds"))


def archivos(carpeta):
    """[{nombre, fecha, kb}] de una carpeta, el más reciente primero."""
    _documentos()
    prefijo = f"archivo:{carpeta}/"
    with motor().connect() as cx:
        filas = cx.execute(text("SELECT nombre, modificado, LENGTH(contenido) FROM documentos WHERE nombre LIKE :p"),
                           {"p": prefijo + "%"}).all()
    salida = [{"nombre": n[len(prefijo):], "fecha": m, "kb": round(int(t or 0) * 3 / 4 / 1024)} for n, m, t in filas]
    return sorted(salida, key=lambda x: (x["fecha"] or "", x["nombre"]), reverse=True)


def archivo(carpeta, nombre):
    """bytes o None."""
    doc = documento(f"archivo:{carpeta}/{nombre}")
    return None if doc is None else base64.b64decode(doc[0])
