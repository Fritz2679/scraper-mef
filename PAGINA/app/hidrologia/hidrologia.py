"""Hidrología: nivel y caudal de los ríos (SENAMHI, Monitoreo Hidrológico).

SENAMHI no responde a servidores en la nube, así que la recolección la hace el navegador (HIDROLOGIA/senamhi_navegador.js)
y entrega un archivo «SENAMHI_crudo_AAAA-MM-DD.json». La página guarda sus piezas tal cual, comprimidas, en la tabla
«senamhi_crudo» (una fila por hidrograma, por consulta de Información Diaria y por mes), y con ellas arma al vuelo los
mismos CSV que el notebook HIDROLOGIA/SENAMHI_Rios.ipynb y los datos del gráfico. Guardar las piezas y no las filas ocupa
unas 10 veces menos en la base de datos.
"""
import csv
import io
import json
import os
import re
import tempfile
import threading
import time
import unicodedata
import zipfile
import zlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import text

from .. import db

INICIO = date(2023, 1, 1)                      # si aún no se sabe desde cuándo se recolectó; si no, vale inicio()
SERIES = ("datoActual", "datoAnterior", "minimo", "maximo", "promHistorico", "rojo", "naranja", "amarillo")
ZONALES = {"01": "DZ 1 · Piura", "02": "DZ 2 · Lambayeque", "03": "DZ 3 · Cajamarca", "04": "DZ 4 · Lima",
           "05": "DZ 5 · Ica", "06": "DZ 6 · Arequipa", "07": "DZ 7 · Tacna", "08": "DZ 8 · Loreto",
           "09": "DZ 9 · San Martín", "10": "DZ 10 · Huánuco", "11": "DZ 11 · Junín", "12": "DZ 12 · Cusco",
           "13": "DZ 13 · Puno"}
DEPTOS = {"16": "LORETO", "22": "SAN MARTIN", "25": "UCAYALI"}
ZONAL_DE = {"16": "08", "22": "09", "25": "10"}  # dirección zonal que atiende a cada departamento (si SENAMHI no da el departamento)
MES_EN = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6, "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10,
          "NOV": 11, "DEC": 12}
_RE_CLAVE = re.compile(r"^(meta|estaciones|zonales|infoMeta|fichas|historiaOk|monitoreo|graf:[^:]{1,40}:(NIVEL|CAUDAL):\d{4}"
                       r"|men:\d{4}-\d{2}|inf:\d{4}-\d{2}-\d{2}:\d{2}:\d{2})$")
ARCHIVOS = {"diario": "SENAMHI_rios_diario.csv", "no-publicado": "SENAMHI_rios_diario_no_publicado.csv", "info-diaria": "SENAMHI_rios_info_diaria.csv",
            "mensual": "SENAMHI_rios_mensual.csv", "estaciones": "SENAMHI_ESTACIONES.csv",
            "control": "CONTROL SENAMHI rios_diario.csv", "control-info": "CONTROL SENAMHI rios_info_diaria.csv",
            "control-mensual": "CONTROL SENAMHI rios_mensual.csv", "log": "LOG SENAMHI consultas.csv"}
COLS = {
    "diario": ["COD_ESTACION", "ESTACION", "RIO", "VARIABLE", "UNIDAD", "FECHA", "AÑO", "MES", "DIA", "AÑO_HIDROLOGICO", "VALOR",
               "MINIMO", "MAXIMO", "PROM_HISTORICO", "UMBRAL_ROJO", "UMBRAL_NARANJA", "UMBRAL_AMARILLO", "SERIE", "FECHA_EXTRACCION", "DATO_DUDOSO"],
    "no-publicado": None,                                   # mismas columnas que «diario» (se completa abajo)
    "info-diaria": ["COD_ESTACION", "ESTACION", "CUERPO_AGUA", "CUENCA", "DEPARTAMENTO", "ZONA", "REGION_HIDROGRAFICA", "COD_ZONAL",
                    "FECHA", "AÑO", "MES", "DIA", "HORA", "UNIDAD", "VALOR", "ANOMALIA", "UNIDAD_ANOMALIA", "TENDENCIA", "UMBRAL_ROJO",
                    "FECHA_EXTRACCION"],
    "mensual": ["AÑO", "MES", "FECHA", "COD_ESTACION", "ESTACION", "CUERPO_AGUA", "DEPARTAMENTO", "ZONA", "REGION_HIDROGRAFICA",
                "COD_ZONAL", "UNIDAD", "VALOR_MES", "VALOR_MES_ANTERIOR", "ANOMALIA", "UNIDAD_ANOMALIA", "TENDENCIA", "UMBRAL_ROJO",
                "FECHA_EXTRACCION"],
    "estaciones": ["ID_ESTACION", "COD_ESTACION", "ESTACION", "SUB_ESTACION", "ESTADO", "COD_ZONAL", "DIRECCION_ZONAL", "DEPARTAMENTO",
                   "FECHA_HORA_ULTIMA", "VARIABLE_OPCION", "RIO", "VARIABLES_CON_DATOS", "LATITUD", "LONGITUD", "FECHA_EXTRACCION"],
    "control": ["COD_ESTACION", "ESTACION", "VARIABLE", "ESTADO", "PRIMERA_FECHA", "ULTIMA_FECHA", "DIAS_CON_DATO", "DIAS_FALTANTES",
                "SALTOS_RAROS", "DATOS_DUDOSOS", "LLEGA_AL_INICIO", "CRUCE_MENSUAL_DIF_MAX_%", "FECHA_EXTRACCION"],
    "control-info": ["FECHA", "HORA", "ESTACIONES", "CON_DATO", "ESTADO", "FECHA_EXTRACCION"],
    "control-mensual": ["AÑO", "MES", "SERVIDO", "ESTACIONES", "ESTADO", "FECHA_EXTRACCION"],
    "log": ["COD_ESTACION", "ESTACION", "VARIABLE", "VARIABLE_OPCION", "FECHA_HORA_PEDIDA", "INICIO_SERIE", "FILAS", "ESTADO",
            "FECHA_EXTRACCION"],
}


COLS["no-publicado"] = COLS["diario"]
NO_PUBLICADA = "NO PUBLICADA POR SENAMHI"


# ── utilidades ───────────────────────────────────────────────────────────────
def sin_tildes(t):
    return "".join(c for c in unicodedata.normalize("NFKD", str(t)) if not unicodedata.combining(c)).upper().strip()


def num(v):
    """Número o None (SENAMHI usa -999 para «sin dato»)."""
    if v is None or v == "":
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return None if v <= -999 or v != v else round(v, 4)


def _fecha_ms(ms):
    return (datetime(1970, 1, 1) + timedelta(milliseconds=int(ms))).date()


def _un_año_antes(d):
    try:
        return d.replace(year=d.year - 1)
    except ValueError:
        return None


def año_hidrologico(d):
    """De setiembre a agosto; se nombra por el año en que empieza."""
    return d.year if d.month >= 9 else d.year - 1


def _dmy(d):
    return d.strftime("%d/%m/%Y") if d else ""


def _dia_txt(iso):
    """«2026-11-12» → «12/11/2026»."""
    return f"{iso[8:10]}/{iso[5:7]}/{iso[:4]}" if iso and len(iso) >= 10 else ""


# ── tabla de piezas crudas ───────────────────────────────────────────────────
_tabla_lista = None
_candado = threading.Lock()


def _tabla():
    global _tabla_lista
    m = db.motor()
    if _tabla_lista is m:
        return
    binario = "BYTEA" if m.dialect.name == "postgresql" else "BLOB"
    with m.begin() as cx:
        cx.execute(text(f"CREATE TABLE IF NOT EXISTS senamhi_crudo (clave TEXT PRIMARY KEY, datos {binario}, huella TEXT, "
                        "dia TEXT, actualizado TEXT)"))
    _tabla_lista = m


def indice():
    """{clave: huella} de lo guardado: el navegador lo compara con su archivo y sube solo lo que cambió."""
    _tabla()
    with db.motor().connect() as cx:
        return {c: h for c, h in cx.execute(text("SELECT clave, huella FROM senamhi_crudo")).all()}


def guardar(piezas, dia):
    """Guarda piezas [{clave, huella, valor}] recolectadas el día «dia» (AAAA-MM-DD). No pisa lo recolectado en un día
    posterior (por si se sube un archivo viejo). Devuelve cuántas guardó y cuántas dejó pasar."""
    _tabla()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", dia or ""):
        raise ValueError("Falta el día de la recolección (AAAA-MM-DD).")
    ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
    claves = [str(p.get("clave", "")) for p in piezas]
    malas = [c for c in claves if not _RE_CLAVE.match(c)]
    if malas:
        raise ValueError(f"Pieza no reconocida: {malas[0][:60]}")
    guardadas = viejas = 0
    meta = next((p.get("valor") for p, c in zip(piezas, claves) if c == "meta"), None)
    with db.motor().begin() as cx:
        previas = {}
        for i in range(0, len(claves), 400):
            lote = claves[i:i + 400]
            marcas = ", ".join(f":c{k}" for k in range(len(lote)))
            previas.update({c: d for c, d in cx.execute(text(f"SELECT clave, dia FROM senamhi_crudo WHERE clave IN ({marcas})"),
                                                        {f"c{k}": c for k, c in enumerate(lote)}).all()})
        for p, clave in zip(piezas, claves):
            if clave in previas and (previas[clave] or "") > dia:
                viejas += 1
                continue
            datos = zlib.compress(json.dumps(p.get("valor"), ensure_ascii=False, separators=(",", ":")).encode("utf-8"), 6)
            par = {"c": clave, "d": datos, "h": str(p.get("huella", ""))[:40], "dia": dia, "a": ahora}
            if clave in previas:
                cx.execute(text("UPDATE senamhi_crudo SET datos = :d, huella = :h, dia = :dia, actualizado = :a WHERE clave = :c"), par)
            else:
                cx.execute(text("INSERT INTO senamhi_crudo (clave, datos, huella, dia, actualizado) VALUES (:c, :d, :h, :dia, :a)"), par)
                previas[clave] = dia
            guardadas += 1
        # desde cuándo hay datos: la fecha «Desde» más antigua con que se recolectó (las corridas diarias empiezan más tarde)
        desde = str((meta or {}).get("desdeFecha") or "")
        if re.match(r"^\d{4}-\d{2}-\d{2}$", desde):
            previo = cx.execute(text("SELECT datos FROM senamhi_crudo WHERE clave = 'inicio'")).first()
            previo = json.loads(zlib.decompress(bytes(previo[0]))) if previo else None
            if previo is None or desde < previo:
                cx.execute(text("DELETE FROM senamhi_crudo WHERE clave = 'inicio'"))
                cx.execute(text("INSERT INTO senamhi_crudo (clave, datos, huella, dia, actualizado) VALUES ('inicio', :d, '', :dia, :a)"),
                           {"d": zlib.compress(json.dumps(desde).encode()), "dia": dia, "a": ahora})
    _olvidar()
    return {"guardadas": guardadas, "omitidas_por_viejas": viejas}


def inicio():
    """Primer día de los CSV y del control: la fecha «Desde» más antigua con que se recolectó (por defecto, 01/01/2023)."""
    d = _leer("inicio")
    try:
        return date.fromisoformat(d) if d else INICIO
    except (TypeError, ValueError):
        return INICIO


# ── variables que SENAMHI no publica en una estación ─────────────────────────
# SENAMHI deshabilita en su página el botón «Nivel» o «Caudal» de las estaciones donde no publica esa variable (Cañad: solo caudal;
# Bellavista: solo nivel). Si se le pide igual, devuelve datos: probablemente las lecturas internas con que calcula lo que sí publica,
# pero sin validar. Se conservan aparte (SENAMHI_rios_diario_no_publicado.csv) y no se usan en el mapa, las alertas, los gráficos ni el
# reporte. Una estación y variable va aparte si alguna de sus piezas lo indica: la marca del recolector, el formulario o la unidad.
_RE_DESHABILITADO = {"NIVEL": re.compile(r"id=[\"']rbtVariableN[\"'][^>]*\bdisabled", re.I), "CAUDAL": re.compile(r"id=[\"']rbtVariableC[\"'][^>]*\bdisabled", re.I)}
_no_mide_cache = {"version": None, "conjunto": frozenset(), "nombres": {}}


def motivo_no_mide(g):
    """Por qué lo guardado en esta pieza no es de la variable que dice ser (vacío si está bien)."""
    var = g.get("variable")
    if g.get("estado") == "NO MIDE" or g.get("noPublicado") or (g.get("disp") or {}).get(var) is False:
        return "SENAMHI no publica esa variable en la estación"
    if var in _RE_DESHABILITADO and _RE_DESHABILITADO[var].search(g.get("formulario") or ""):
        return "SENAMHI no publica esa variable en la estación"
    unidad = str((g.get("data") or {}).get("unidad") or "").lower().replace(" ", "").replace(".", "")
    if var == "NIVEL" and ("m3" in unidad or "m³" in unidad):
        return "la unidad es de caudal, no de nivel"
    if var == "CAUDAL" and unidad in ("m", "cm", "msnm"):
        return "la unidad es de nivel, no de caudal"
    return ""


def no_mide():
    """{(estación, variable)} que SENAMHI no publica: van aparte y no se usan en el mapa, las alertas, los gráficos ni el reporte."""
    v = version()
    if _no_mide_cache["version"] != v:
        conjunto, nombres = set(), {}
        for clave, g, _ in _piezas("graf:"):
            cod, var = clave.split(":")[1:3]
            if motivo_no_mide(g):
                conjunto.add((cod, var))
            nom = (g.get("data") or {}).get("nomEstacion")
            if nom:
                nombres.setdefault(cod, nom)                  # el nombre que trae el hidrograma (por si falta en la lista de estaciones)
        _no_mide_cache.update(version=v, conjunto=frozenset(conjunto), nombres=nombres)
    return _no_mide_cache["conjunto"]


def nombres_de_hidrogramas():
    no_mide()
    return _no_mide_cache["nombres"]


def piezas_de_archivo(crudo):
    """El archivo «SENAMHI_crudo_….json» del navegador, partido en piezas (lo mismo que hace la página al subirlo)."""
    out = [{"clave": k, "valor": crudo[k]} for k in ("meta", "estaciones", "zonales", "infoMeta", "fichas", "monitoreo") if crudo.get(k)]
    for g in crudo.get("graficas") or []:
        out.append({"clave": f"graf:{g['cod']}:{g['variable']}:{g['y']}", "valor": g})
    out += [{"clave": f"men:{k}", "valor": v} for k, v in (crudo.get("mensual") or {}).items()]
    out += [{"clave": f"inf:{k[:10]}:{k[11:]}", "valor": v} for k, v in (crudo.get("infoDiaria") or {}).items()]
    return out


# ── memoria de las piezas de hidrograma ─────────────────────────────────────
# La base está en la nube: cada consulta es una ida y vuelta. Un hidrograma de varios años leía ~45 piezas, una por una. Las piezas
# «graf:» ya leídas se guardan en memoria (las últimas _MEM_MAX) hasta que cambian los datos. Quien las recibe no las modifica.
_MEM_MAX = 160
_mem = {"v": None, "d": {}}
_ver = {"v": None, "t": 0.0}


def _olvidar():
    """Tras guardar algo: lo que se tenía en memoria ya no vale."""
    _ver.update(v=None, t=0.0)
    _mem.update(v=None, d={})


def _en_memoria(clave):
    v = version()
    if _mem["v"] != v:
        _mem.update(v=v, d={})
    return _mem["d"].get(clave, _mem)                           # _mem como marca de «no está»


def _recordar(clave, valor):
    d = _mem["d"]
    if len(d) >= _MEM_MAX:
        d.pop(next(iter(d)))                                    # se va la más antigua
    d[clave] = valor


def _precargar(prefijo):
    """Trae de una vez (dos consultas) todas las piezas que empiezan con «prefijo» y las deja en memoria."""
    _en_memoria("")
    for c, g, _ in _piezas(prefijo):
        _recordar(c, g)


def _leer(clave, defecto=None):
    graf = clave.startswith("graf:")
    if graf:
        x = _en_memoria(clave)
        if x is not _mem:
            return defecto if x is None else x
    _tabla()
    with db.motor().connect() as cx:
        r = cx.execute(text("SELECT datos FROM senamhi_crudo WHERE clave = :c"), {"c": clave}).first()
    valor = None if r is None else json.loads(zlib.decompress(bytes(r[0])))
    if graf:
        _recordar(clave, valor)
    return defecto if valor is None else valor


def _piezas(prefijo):
    """(clave, valor, día de recolección) de las piezas cuyo nombre empieza con «prefijo», en orden de clave."""
    _tabla()
    with db.motor().connect() as cx:
        claves = sorted((c for (c,) in cx.execute(text("SELECT clave FROM senamhi_crudo WHERE clave LIKE :p"),
                                                  {"p": prefijo + "%"}).all()), key=lambda c: c.split(":"))
        for i in range(0, len(claves), 200):
            lote = claves[i:i + 200]
            marcas = ", ".join(f":c{k}" for k in range(len(lote)))
            filas = {c: (d, dia) for c, d, dia in cx.execute(
                text(f"SELECT clave, datos, dia FROM senamhi_crudo WHERE clave IN ({marcas})"), {f"c{k}": c for k, c in enumerate(lote)}).all()}
            for c in lote:
                if c in filas:
                    yield c, json.loads(zlib.decompress(bytes(filas[c][0]))), filas[c][1] or ""


def crudo_completo():
    """(nombre, ruta de un .zip temporal) con un solo «SENAMHI_crudo_<día>_completo.json»: todo lo guardado, rearmado
    con la forma del archivo del recolector (sirve para volver a subirlo aquí, a Colab o a la Release de GitHub). Se
    escribe por partes, sin tener todo en memoria. Quien lo llama borra el archivo."""
    _tabla()
    meta = _leer("meta", {}) or {}
    dia = str(meta.get("hoy") or _dia_recoleccion().isoformat())[:10]
    nombre = f"SENAMHI_crudo_{dia}_completo.json"
    fd, ruta = tempfile.mkstemp(prefix="senamhi_crudo_", suffix=".zip")
    os.close(fd)
    dump = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
    with zipfile.ZipFile(ruta, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z, z.open(nombre, "w", force_zip64=True) as f:
        w = lambda t: f.write(t.encode("utf-8"))
        w('{"generado":' + dump(datetime.now(timezone.utc).isoformat(timespec="seconds")))
        for k in ("meta", "estaciones", "zonales", "infoMeta", "fichas", "monitoreo", "historiaOk"):
            v = _leer(k)
            if v is not None:
                w("," + dump(k) + ":" + dump(v))
        w(',"graficas":[')
        for i, (_, v, _d) in enumerate(_piezas("graf:")):
            w(("," if i else "") + dump(v))
        w('],"mensual":{')
        for i, (c, v, _d) in enumerate(_piezas("men:")):
            w(("," if i else "") + dump(c[4:]) + ":" + dump(v))
        w('},"infoDiaria":{')
        for i, (c, v, _d) in enumerate(_piezas("inf:")):
            w(("," if i else "") + dump(c[4:14] + " " + c[15:]) + ":" + dump(v))
        w("}}")
    return nombre.replace(".json", ".zip"), ruta


def version():
    """Cambia cada vez que se guarda algo: sirve para saber si lo armado en disco sigue vigente. Se consulta a lo más cada 5 s
    (una página pide varias cosas seguidas); al guardar en este mismo servidor se olvida al instante."""
    if _ver["v"] is not None and time.monotonic() - _ver["t"] < 5:
        return _ver["v"]
    _tabla()
    with db.motor().connect() as cx:
        n, a = cx.execute(text("SELECT COUNT(*), MAX(actualizado) FROM senamhi_crudo")).first()
    _ver.update(v=f"{n}-{a or ''}", t=time.monotonic())
    return _ver["v"]


# ── ubicación de las estaciones ──────────────────────────────────────────────
_UBICACION = Path(__file__).with_name("senamhi_ubicacion.json")


def ubicacion():
    """{código: {lat, lon, zonal, color}}. La lista del mapa de SENAMHI que trae el recolector (pieza «monitoreo»: es la que
    pinta el mapa, con el color de alerta del día) y, si no está, la copia guardada en el repositorio (09/11/2026)."""
    out = {c: {"lat": v[0], "lon": v[1], "zonal": v[2], "color": None}
           for c, v in json.loads(_UBICACION.read_text(encoding="utf-8"))["estaciones"].items()}
    for x in _leer("monitoreo", []) or []:
        try:
            cod = str(x["codEstacion"])
            color = str(x.get("nomZonal") or "").split("-")[0].upper()
            out[cod] = {"lat": round(float(x["latitud"]), 5), "lon": round(float(x["longitud"]), 5), "zonal": str(x.get("codZonal") or ""),
                        "color": color if re.match(r"^#[0-9A-F]{6}$", color) else None}
        except (KeyError, TypeError, ValueError):
            continue
    return out


# ── del crudo a filas (las mismas reglas que el notebook) ────────────────────
def _filas_grafica(g):
    """Filas diarias de un hidrograma: datoActual es el año hidrológico pedido y datoAnterior, el anterior."""
    c = g.get("data") or {}
    fh = c.get("fechaHora") or []
    if g.get("estado") != "OK" or not fh:
        return []
    s = {k: (list(c.get(k) or []) + [None] * len(fh))[:len(fh)] for k in SERIES}
    base = [str(c.get("codEstacion", "") or g.get("cod", "")), c.get("nomEstacion", ""), c.get("nomRio", ""), g.get("variable", ""),
            c.get("unidad", "")]
    out = []
    for i, ms in enumerate(fh):
        f = _fecha_ms(ms)
        v = num(s["datoActual"][i])
        if v is not None:
            out.append((f, "ACTUAL", base, v, num(s["minimo"][i]), num(s["maximo"][i]), num(s["promHistorico"][i]),
                        num(s["rojo"][i]), num(s["naranja"][i]), num(s["amarillo"][i])))
        va, fa = num(s["datoAnterior"][i]), _un_año_antes(f)
        if va is not None and fa is not None:
            out.append((fa, "ANTERIOR", base, va, None, None, None, None, None, None))
    return out


def _cuantil(valores, q):
    """Cuantil con interpolación lineal (como pandas)."""
    v = sorted(valores)
    if not v:
        return 0.0
    p = (len(v) - 1) * q
    i = int(p)
    return v[i] + (v[min(i + 1, len(v) - 1)] - v[i]) * (p - i)


def _escritor(ruta, columnas):
    f = open(ruta, "w", encoding="utf-8-sig", newline="")
    w = csv.writer(f, lineterminator="\n")
    w.writerow(columnas)
    return f, w


def _v(x):
    return "" if x is None else x


def _departamento(cod, meta_info, zonales):
    """Departamento de la estación: el que da SENAMHI (Información Diaria) o, si no, vacío."""
    return sin_tildes((meta_info.get(cod) or {}).get("nomDepa") or "")


# ── datos dudosos: picos aislados que un río no puede hacer ───────────────────
# Ejemplo real: el nivel del Nanay el 24/02/2020 fue 124,3 · 137,0 · 124,7 (subir y bajar 12,7 m en dos días). SENAMHI lo publica así y la
# página lo conserva en los CSV, pero lo marca (columna DATO_DUDOSO) y en el gráfico lo saca de la línea y lo muestra aparte.
# Solo se revisa el NIVEL: el caudal de los ríos de montaña tiene crecidas relámpago de un día que sí son reales.
VARIABLES_DUDOSAS = ("NIVEL",)
_estado_dud = {"d": {}}                                 # {(estación, variable): {fecha: valor}} de la última vez que se armaron los CSV


def _cuantil_(xs, q):
    xs = sorted(xs)
    return xs[int(q * (len(xs) - 1))] if xs else 0.0


def datos_dudosos(valores, tramo_max=2):
    """Marca los datos DUDOSOS de una serie diaria (lista con None donde falta el día): picos aislados de 1 o 2 días que se salen
    de golpe y vuelven al nivel de antes. No se borra nada: solo se señalan. Un tramo se marca si (a) el día de antes y el de después
    coinciden entre sí (si no, es un cambio de nivel y no un pico), (b) todo el tramo queda por encima (o por debajo) de ambos en más
    de un umbral, y (c) el umbral es grande para esa estación: 8 veces el cambio diario habitual (percentil 90) y 1,5 veces el rango
    normal de la serie (percentil 5 a 95). Devuelve una lista de True/False del mismo largo."""
    n = len(valores)
    marcas = [False] * n
    cambios = [abs(b - a) for a, b in zip(valores, valores[1:]) if a is not None and b is not None]
    if len(cambios) < 30:                                # una serie muy corta no permite saber qué es normal
        return marcas
    ordenados = sorted(v for v in valores if v is not None)
    rango = ordenados[int(0.95 * (len(ordenados) - 1))] - ordenados[int(0.05 * (len(ordenados) - 1))]
    umbral = max(8 * _cuantil_(cambios, 0.9), 1.5 * rango, 1e-9)
    for largo in range(1, tramo_max + 1):
        for i in range(1, n - largo):
            ant, sig, tramo = valores[i - 1], valores[i + largo], valores[i:i + largo]
            if ant is None or sig is None or any(v is None for v in tramo) or any(marcas[i:i + largo]):
                continue
            if abs(sig - ant) > umbral / 4:
                continue
            if min(tramo) - max(ant, sig) > umbral or min(ant, sig) - max(tramo) > umbral:
                for j in range(i, i + largo):
                    marcas[j] = True
    return marcas


def _marcados(codigo, variable):
    """{fecha: valor} de los datos dudosos de la estación (de la última vez que se armaron los CSV)."""
    preparado()
    return _estado_dud["d"].get((str(codigo), variable)) or {}


class _Ordenador:
    """Junta filas y las devuelve ordenadas por una clave usando una base SQLite temporal en disco, no la memoria.
    Con varios años de Información Diaria hay millones de filas: en una lista de Python pasaban los 512 MB del servidor."""

    def __init__(self, carpeta):
        import sqlite3
        self.ruta = os.path.join(str(carpeta), "_orden.sqlite")
        self.cx = sqlite3.connect(self.ruta)
        self.cx.execute("PRAGMA journal_mode=OFF"); self.cx.execute("PRAGMA synchronous=OFF")
        self.cx.execute("CREATE TABLE t (k1 TEXT, k2 TEXT, k3 TEXT, fila TEXT)")
        self.buf, self.n = [], 0

    def agregar(self, k1, k2, k3, fila):
        self.buf.append((str(k1), str(k2), str(k3), json.dumps(fila, ensure_ascii=False, default=str)))
        self.n += 1
        if len(self.buf) >= 20000:
            self.cx.executemany("INSERT INTO t VALUES (?, ?, ?, ?)", self.buf); self.buf = []

    def ordenadas(self):
        if self.buf:
            self.cx.executemany("INSERT INTO t VALUES (?, ?, ?, ?)", self.buf); self.buf = []
        for k1, fila in self.cx.execute("SELECT k1, fila FROM t ORDER BY k1, k2, k3"):
            yield k1, json.loads(fila)

    def cerrar(self):
        self.cx.close()
        if os.path.exists(self.ruta):
            os.remove(self.ruta)


def armar(carpeta):
    """Escribe en «carpeta» todos los CSV y devuelve el resumen (filas, estaciones, fechas, estaciones por departamento)."""
    carpeta = Path(carpeta)
    meta = _leer("meta", {}) or {}
    estaciones = _leer("estaciones", []) or []
    ubic = ubicacion()
    zonales = {**{c: u["zonal"] for c, u in ubic.items() if u["zonal"]}, **{str(k): str(v) for k, v in (_leer("zonales", {}) or {}).items()}}
    fichas = _leer("fichas", {}) or {}
    meta_info = {str(k): v for k, v in (_leer("infoMeta", {}) or {}).items()}
    nombre_est = {str(e.get("codEstacion")): e.get("nomEstacion", "") for e in estaciones}
    hoy_txt = _dia_txt(meta.get("hoy", ""))
    INI = inicio()

    # 1. Información Mensual (antes que el diario: el control la cruza)
    f, w = _escritor(carpeta / ARCHIVOS["mensual"], COLS["mensual"])
    fc, wc = _escritor(carpeta / ARCHIVOS["control-mensual"], COLS["control-mensual"])
    mensual, filas_m, n_men = {}, _Ordenador(carpeta), 0                       # {(cod, unidad, año, mes): valor}
    for clave, contenido, dia in _piezas("men:"):
        a, m = int(clave[4:8]), int(clave[9:11])
        servido, filas = (None, None), []
        for bloque in contenido or []:
            r = re.match(r"([A-Z]{3})-(\d{2})$", str((bloque.get("informacion") or {}).get("primDescripcion", "")).strip().upper())
            servido = (2000 + int(r.group(2)), MES_EN[r.group(1)]) if r and r.group(1) in MES_EN else (None, None)
            filas += bloque.get("detalle") or []
        ok = servido == (a, m)
        wc.writerow([a, m, f"{servido[1]:02d}/{servido[0]}" if servido[0] else "", len(filas),
                     "OK" if ok and filas else "SIN DATOS" if not filas else "AÚN NO PUBLICADO (devuelve otro mes)", _dia_txt(dia)])
        if not ok:
            continue
        for x in filas:
            cod = str(x.get("codEsta", ""))
            valor = num(x.get("dato"))
            filas_m.agregar(cod, f"{a:04d}", f"{m:02d}", [a, m, f"01/{m:02d}/{a}", cod, x.get("nomEsta", ""), x.get("cuerpoAgua", ""), x.get("nomDepa", ""),
                                        x.get("nomSector", ""), x.get("uniHidrografica", ""), x.get("codZonal", ""), x.get("unidad", ""),
                                        _v(valor), _v(num(x.get("datoAnt"))), _v(num(x.get("datAnomalia"))), x.get("uniAnomalia", ""),
                                        x.get("tendencia") or "", _v(num(x.get("umbralRojo"))), _dia_txt(dia)])
            if valor:
                mensual[(cod, sin_tildes(x.get("unidad", "")), a, m)] = valor
            if cod not in meta_info and x.get("nomDepa"):
                meta_info[cod] = {"nomDepa": x.get("nomDepa"), "cuerpoAgua": x.get("cuerpoAgua")}
    for _, fila in filas_m.ordenadas():
        w.writerow(fila)
        n_men += 1
    filas_m.cerrar()
    f.close(); fc.close()

    # 2. Hidrograma diario, estación por estación
    f, w = _escritor(carpeta / ARCHIVOS["diario"], COLS["diario"])
    fn, wn = _escritor(carpeta / ARCHIVOS["no-publicado"], COLS["no-publicado"])
    fl, wl = _escritor(carpeta / ARCHIVOS["log"], COLS["log"])
    control, rio, variables, n_dia, n_nopub, ultima = [], {}, {}, 0, 0, None
    dudosos_nuevos = {}
    grupo, clave_g = [], None

    NM = no_mide()
    nombre_est = {**nombres_de_hidrogramas(), **{k: v for k, v in nombre_est.items() if v}}

    def cerrar(grupo):
        nonlocal n_dia, n_nopub, ultima
        if not grupo:
            return
        cod, var = grupo[0][0].split(":")[1:3]
        nopub = (cod, var) in NM                              # SENAMHI no la publica: sus filas van al archivo aparte
        elegidas, estados = {}, []
        # prioridad: el dato del año pedido (ACTUAL) sobre el visto desde el año siguiente; a igualdad, lo más reciente
        for clave, g, dia in sorted(grupo, key=lambda t: t[2], reverse=True):
            filas = _filas_grafica(g)
            ini = _fecha_ms(g["inicio"]) if g.get("inicio") is not None else None
            estado = g.get("estado", "")
            estados.append(estado)
            wl.writerow([cod, nombre_est.get(cod, ""), var, g.get("opcion", ""), g.get("fh", ""), _dmy(ini), len(filas),
                         (f"DEVOLVIO OTRO AÑO ({_dmy(ini)})" if estado == "DEVOLVIO OTRO AÑO" and ini else estado) + (f" · {NO_PUBLICADA}" if nopub else ""), _dia_txt(dia)])
            for fila in filas:
                if fila[0] < INI:
                    continue
                previa = elegidas.get(fila[0])
                if previa is None or (previa[1] != "ACTUAL" and fila[1] == "ACTUAL"):
                    elegidas[fila[0]] = fila + (dia,)
        fila_c = {"COD_ESTACION": cod, "ESTACION": nombre_est.get(cod, ""), "VARIABLE": var}
        if not elegidas:
            fila_c["ESTADO"] = (f"{NO_PUBLICADA} (sin datos guardados)" if nopub else
                                "SIN DATOS" if all(e == "SIN DATOS" for e in estados) else
                                "SIN RESPUESTA" if "SIN RESPUESTA" in estados else estados[0] if estados else "SIN DATOS")
            control.append(fila_c)
            return
        fechas = sorted(elegidas)
        valores, meses = [], {}
        dud = {}
        if var in VARIABLES_DUDOSAS and not nopub:
            denso = [None] * ((fechas[-1] - fechas[0]).days + 1)
            for d in fechas:
                denso[(d - fechas[0]).days] = elegidas[d][3]
            marcas = datos_dudosos(denso)
            dud = {d: elegidas[d][3] for d in fechas if marcas[(d - fechas[0]).days]}
            if dud:
                dudosos_nuevos[(cod, var)] = dud
        for d in fechas:
            _, serie, base, v, mn, mx, prom, ro, na, am, dia = elegidas[d]
            (wn if nopub else w).writerow(base + [_dmy(d), d.year, d.month, d.day, año_hidrologico(d), v, _v(mn), _v(mx), _v(prom), _v(ro), _v(na), _v(am),
                                                  serie, _dia_txt(dia), "SI" if d in dud else ""])
            valores.append(v)
            k = (sin_tildes(base[4]), d.year, d.month)
            s = meses.setdefault(k, [0.0, 0])
            s[0] += v; s[1] += 1
        base = elegidas[fechas[-1]][2]
        if nopub:
            n_nopub += len(fechas)
        else:
            n_dia += len(fechas)
            rio.setdefault(cod, base[2])
            variables.setdefault(cod, set()).add(var)
        fila_c["ESTACION"] = fila_c["ESTACION"] or base[1]
        saltos_abs = [abs(b - a) for a, b in zip(valores, valores[1:])]
        lim = _cuantil(saltos_abs, 0.9) if len(saltos_abs) > 10 else 0
        saltos = sum(1 for s in saltos_abs if s > 20 * lim) if lim > 0 else 0
        llega = fechas[0] <= INI + timedelta(days=31)
        cruces = [abs((s / n) / mensual[(cod, u, a, m)] - 1) * 100 for (u, a, m), (s, n) in meses.items()
                  if n >= 25 and mensual.get((cod, u, a, m))]
        fila_c.update({"PRIMERA_FECHA": _dmy(fechas[0]), "ULTIMA_FECHA": _dmy(fechas[-1]), "DIAS_CON_DATO": len(fechas),
                       "DIAS_FALTANTES": (fechas[-1] - fechas[0]).days + 1 - len(fechas), "SALTOS_RAROS": saltos, "DATOS_DUDOSOS": len(dud), "LLEGA_AL_INICIO": llega,
                       "CRUCE_MENSUAL_DIF_MAX_%": round(max(cruces), 2) if cruces else "",
                       "ESTADO": "REVISAR (saltos)" if saltos else "OK" if llega else
                       f"OK desde {_dmy(fechas[0])} (SENAMHI no trae más atrás)"})
        if nopub:
            fila_c["ESTADO"] = f"{NO_PUBLICADA} (aparte)"
        control.append(fila_c)
        if nopub:
            return
        if ultima is None or fechas[-1] > ultima:
            ultima = fechas[-1]

    for clave, g, dia in _piezas("graf:"):
        k = clave.rsplit(":", 1)[0]
        if k != clave_g:
            cerrar(grupo)
            grupo, clave_g = [], k
        grupo.append((clave, g, dia))
    cerrar(grupo)
    f.close(); fn.close(); fl.close()
    _estado_dud["d"] = dudosos_nuevos
    f, w = _escritor(carpeta / ARCHIVOS["control"], COLS["control"])
    for c in control:
        w.writerow([_v(c.get(k)) for k in COLS["control"][:-1]] + [hoy_txt])
    f.close()

    # 3. Información Diaria
    f, w = _escritor(carpeta / ARCHIVOS["info-diaria"], COLS["info-diaria"])
    fc, wc = _escritor(carpeta / ARCHIVOS["control-info"], COLS["control-info"])
    filas_i, n_inf, est_inf = _Ordenador(carpeta), 0, set()
    for clave, (n, filas), dia in _piezas("inf:"):
        d, hora = date(int(clave[4:8]), int(clave[9:11]), int(clave[12:14])), clave[15:]
        wc.writerow([_dmy(d), hora, n, len(filas), "OK", _dia_txt(dia)])
        for cod, dato, anom, tend, umbral, unidad, uni_anom in filas:
            v = num(dato)
            if v is None:
                continue
            m = meta_info.get(str(cod)) or {}
            filas_i.agregar(str(cod), d.isoformat(), hora, [str(cod), m.get("nomEsta", ""), m.get("cuerpoAgua", ""), m.get("nomCuenca", ""),
                                                m.get("nomDepa", ""), m.get("nomSector", ""), m.get("uniHidrografica", ""),
                                                m.get("codZonal", ""), _dmy(d), d.year, d.month, d.day, hora, unidad or "", v,
                                                _v(num(anom)), uni_anom or "", tend or "", _v(num(umbral)), _dia_txt(dia)])
    for cod, fila in filas_i.ordenadas():
        w.writerow(fila)
        est_inf.add(cod)
        n_inf += 1
    filas_i.cerrar()
    f.close(); fc.close()

    # 4. Estaciones
    f, w = _escritor(carpeta / ARCHIVOS["estaciones"], COLS["estaciones"])
    por_depto = {}
    for e in estaciones:
        cod = str(e.get("codEstacion"))
        depto = _departamento(cod, meta_info, zonales)
        fi = fichas.get(cod) or {}
        w.writerow([_v(e.get("idEstacion")), cod, e.get("nomEstacion", ""), _v(e.get("subEstacion")), _v(e.get("estado")),
                    zonales.get(cod, ""), ZONALES.get(zonales.get(cod, ""), ""), depto, fi.get("fecha_hora", ""),
                    fi.get("variable_opcion", ""), rio.get(cod, ""), " / ".join(sorted(variables.get(cod, []))),
                    _v((ubic.get(cod) or {}).get("lat")), _v((ubic.get(cod) or {}).get("lon")), hoy_txt])
        if cod in variables:
            por_depto[depto or "(sin departamento)"] = por_depto.get(depto or "(sin departamento)", 0) + 1
    f.close()
    return {"recolectado": meta.get("hoy", ""), "ultima_fecha": ultima.isoformat() if ultima else "", "estaciones": len(estaciones),
            "estaciones_con_datos": len(variables), "filas_diario": n_dia, "filas_no_publicadas": n_nopub, "filas_info_diaria": n_inf, "estaciones_info_diaria": len(est_inf),
            "filas_mensual": n_men, "a_revisar": sum(1 for c in control if str(c.get("ESTADO", "")).startswith("REVISAR")),
            "por_departamento": por_depto}


def _dia_recoleccion():
    """El día en que se recolectó lo guardado (fecha de referencia para saber si un dato es reciente)."""
    try:
        return date.fromisoformat((_leer("meta", {}) or {}).get("hoy"))
    except (TypeError, ValueError):
        return datetime.now(timezone(timedelta(hours=-5))).date()


# ── lo armado, en disco (se rehace solo cuando cambian los datos) ────────────
_armado = {"version": None, "carpeta": None, "resumen": None}


def preparado():
    """(carpeta con los CSV, resumen). Los arma si los datos cambiaron desde la última vez."""
    with _candado:
        v = version()
        if _armado["version"] != v or not (_armado["carpeta"] and os.path.isdir(_armado["carpeta"])):
            carpeta = tempfile.mkdtemp(prefix="senamhi_")
            resumen = armar(carpeta)
            vieja = _armado["carpeta"]
            _armado.update(version=v, carpeta=carpeta, resumen=resumen)
            _catalogo.clear()
            if vieja and os.path.isdir(vieja):
                for n in os.listdir(vieja):
                    os.remove(os.path.join(vieja, n))
                os.rmdir(vieja)
        return _armado["carpeta"], _armado["resumen"]


def hay_datos():
    _tabla()
    with db.motor().connect() as cx:
        return bool(cx.execute(text("SELECT COUNT(*) FROM senamhi_crudo WHERE clave LIKE 'graf:%'")).scalar())


def estado():
    """Resumen para la página (sin armar nada si aún no hay datos)."""
    if not hay_datos():
        return {"hay": False}
    return {"hay": True, **preparado()[1]}


def _zonales():
    return {**{c: u["zonal"] for c, u in ubicacion().items() if u["zonal"]}, **{str(k): str(v) for k, v in (_leer("zonales", {}) or {}).items()}}


# ── alertas: doble control ───────────────────────────────────────────────────
# Una alerta solo se da por «confirmada» si coinciden dos fuentes independientes: la que calcula la página con los umbrales y
# el dato del día, y el color que SENAMHI pinta en su propio mapa. Además se controla que el dato sea reciente, que los umbrales
# sean coherentes y que el valor no sea un salto brusco. Si la página y SENAMHI no coinciden, se muestra lo que marca SENAMHI
# (con el motivo). Solo cuando falta el color de SENAMHI y no se pasan los controles queda «a verificar».
COLOR_A_NIVEL = {"#FF0000": "roja", "#FFA500": "naranja", "#FFFF00": "amarilla", "#FFFFFF": "normal"}
SEVERIDAD = {"normal": 0, "amarilla": 1, "naranja": 2, "roja": 3}
DIAS_FRESCO = 2                                    # un dato más viejo que esto (respecto del día de la recolección) no dispara alertas


def _tipo_umbral(rojo, naranja, amarillo, promedio):
    """(baja, inferido, problema): «baja» si los umbrales son de nivel bajo (rojo < naranja < amarillo); False si son de crecida
    (rojo > naranja > amarillo); «inferido» si solo hay umbral rojo y el tipo sale de compararlo con el promedio."""
    otros = [x for x in (naranja, amarillo) if x is not None]
    if not otros:
        if promedio is None or promedio == rojo:
            return None, True, "solo hay umbral rojo y no se puede saber si es de nivel bajo o de crecida"
        return rojo < promedio, True, ""
    serie = [rojo] + [x for x in (naranja, amarillo) if x is not None]
    if all(a <= b for a, b in zip(serie, serie[1:])) and len(set(serie)) > 1:
        return True, False, ""
    if all(a >= b for a, b in zip(serie, serie[1:])) and len(set(serie)) > 1:
        return False, False, ""
    return None, False, f"los umbrales no son coherentes (rojo {rojo:g}, naranja {naranja if naranja is not None else '—'}, amarillo {amarillo if amarillo is not None else '—'})"


def _salto_brusco(historia):
    """¿El último valor se aleja del anterior mucho más de lo habitual en la propia serie (últimos 90 días)?"""
    if len(historia) < 12:
        return False
    difs = [abs(b - a) for a, b in zip(historia, historia[1:])]
    ultimo, resto = difs[-1], sorted(difs[:-1])
    q90 = resto[int(0.9 * (len(resto) - 1))]
    rango = max(historia) - min(historia)
    return ultimo > max(5 * q90, 0.1 * rango) if rango > 0 else False


def evaluar_alerta(u, hoy, color_senamhi, historia):
    """Evalúa la alerta de una variable de una estación con el doble control.
    u: último dato {fecha, valor, rojo, naranja, amarillo, promedio}; hoy: día de la recolección; color_senamhi: el color de la
    estación en el mapa de SENAMHI («#RRGGBB») o None si no se tiene; historia: últimos valores diarios (el último es el dato).
    Devuelve {estado, nivel, baja, calculada, senamhi, motivos}; «nivel» es lo que se pinta (roja, naranja, amarilla, normal o None).
    Estados: confirmada · senamhi (solo SENAMHI marca alerta) · sin_confirmar · a_verificar · normal · sin_umbral · sin_dato."""
    motivos = []
    f = date.fromisoformat(u["fecha"])
    edad = (hoy - f).days
    senamhi = COLOR_A_NIVEL.get(str(color_senamhi or "").upper())
    fresco = edad <= DIAS_FRESCO
    calculada, baja, problema, inferido = None, None, "", False
    if not fresco:
        motivos.append(f"el último dato es del {f:%d/%m/%Y}, hace {edad} días: no se usa para dar alertas")
    if u.get("rojo") is not None and u.get("valor") is not None:
        baja, inferido, problema = _tipo_umbral(u["rojo"], u.get("naranja"), u.get("amarillo"), u.get("promedio"))
        if problema:
            motivos.append(problema[0].upper() + problema[1:])
        if baja is not None:
            pasa = (lambda t: t is not None and u["valor"] <= t) if baja else (lambda t: t is not None and u["valor"] >= t)
            calculada = "roja" if pasa(u["rojo"]) else "naranja" if pasa(u.get("naranja")) else "amarilla" if pasa(u.get("amarillo")) else "normal"
            if inferido:
                motivos.append("solo hay umbral rojo: el tipo (nivel bajo o crecida) se dedujo del promedio histórico")
    en_alerta = calculada not in (None, "normal")
    controles = fresco and not problema and not inferido and not (u.get("rojo") is not None and baja is None)
    if en_alerta and _salto_brusco(historia):
        controles = False
        motivos.append("el valor cambió bruscamente respecto del día anterior (más de 5 veces lo habitual): puede ser un dato errado")
    if en_alerta and len(historia) >= 2 and calculada != "normal":
        prev, t = historia[-2], u["rojo"] if calculada == "roja" else u.get("naranja") if calculada == "naranja" else u.get("amarillo")
        sostenida = (prev <= t) if baja else (prev >= t)
        motivos.append("el día anterior ya estaba en esa condición" if sostenida else "es el primer día en esa condición")
    # decisión
    if not fresco:                                  # sin dato reciente la página no alerta; si SENAMHI marca alerta, se muestra la de SENAMHI
        if senamhi not in (None, "normal"):
            estado, nivel = "senamhi", senamhi
            motivos.insert(0, f"el mapa de SENAMHI marca {senamhi}")
        else:
            estado, nivel = "sin_dato", None
    elif senamhi is not None:
        if en_alerta and senamhi == calculada:
            estado, nivel = "confirmada", calculada
            motivos.insert(0, "la página y el mapa de SENAMHI coinciden")
        elif en_alerta and senamhi != calculada:     # no coinciden: se muestra lo que marca SENAMHI y se deja el motivo
            estado, nivel = ("normal", "normal") if senamhi == "normal" else ("senamhi", senamhi)
            motivos.insert(0, f"se muestra como en el mapa de SENAMHI ({'sin alerta' if senamhi == 'normal' else senamhi}); con los umbrales "
                              f"la página calcula {calculada}")
        elif not en_alerta and senamhi != "normal":
            estado, nivel = "senamhi", senamhi
            motivos.insert(0, f"el mapa de SENAMHI marca {senamhi}; la página, con sus umbrales, {'no ve alerta' if calculada == 'normal' else 'no puede calcularla'}")
        elif calculada is None:
            estado, nivel = "sin_umbral", None
        else:
            estado, nivel = ("normal" if fresco else "sin_dato"), "normal" if fresco else None
    else:
        if not en_alerta:
            estado = "sin_umbral" if calculada is None else ("normal" if fresco else "sin_dato")
            nivel = "normal" if estado == "normal" else None
        elif controles:
            estado, nivel = "sin_confirmar", calculada
            motivos.insert(0, "calculada con los umbrales; falta el color de SENAMHI para confirmarla (corre el recolector)")
        else:
            estado, nivel = "a_verificar", None
    if estado == "sin_dato" and not motivos:
        motivos.append("sin dato reciente")
    return {"estado": estado, "nivel": nivel, "baja": baja, "calculada": calculada, "senamhi": senamhi, "motivos": motivos}


def texto_alerta(a):
    n = (a["nivel"] or a["calculada"] or "").capitalize()
    tipo = "" if a["baja"] is None else " · nivel bajo" if a["baja"] else " · crecida"
    return {"confirmada": f"{n}{tipo} · confirmada", "senamhi": f"Según SENAMHI: {n}", "sin_confirmar": f"{n}{tipo} · sin confirmar",
            "a_verificar": "A verificar", "normal": "Sin alerta", "sin_umbral": "Sin umbral", "sin_dato": "Sin dato reciente"}[a["estado"]]


def _alerta_publica(a):
    """La alerta tal como la ve un invitado: solo lo que publica SENAMHI, sin el doble control de la página (estado interno,
    alerta calculada, color leído ni motivos). Lo calculado sin confirmar o que no pasó los controles queda «Sin reporte de SENAMHI»."""
    if not a:
        return a
    out = {"variable": a["variable"]} if "variable" in a else {}
    est = a.get("estado")
    if est in ("sin_confirmar", "a_verificar"):
        return {**out, "estado": "sin_reporte", "nivel": None, "baja": None, "texto": "Sin reporte de SENAMHI", "motivos": []}
    texto = "" if est == "sin_dato" else str(a.get("texto") or "").removesuffix(" · confirmada").removeprefix("Según SENAMHI: ")
    return {**out, "estado": "senamhi" if est in ("confirmada", "senamhi") else est, "nivel": a.get("nivel"), "baja": a.get("baja"),
            "texto": texto, "motivos": []}


def estaciones_publicas(estaciones):
    """Copia de estaciones_de() para un invitado: cada alerta (de la estación y de cada variable) pasa por _alerta_publica.
    No toca el catálogo en memoria."""
    out = []
    for e in estaciones:
        e2 = {**e, "variables": {}}
        if "alerta" in e:
            e2["alerta"] = _alerta_publica(e["alerta"])
        for var, v in e["variables"].items():
            v2 = dict(v)
            if v.get("ultimo"):
                v2["ultimo"] = {**v["ultimo"], "alerta": _alerta_publica(v["ultimo"].get("alerta"))}
            e2["variables"][var] = v2
        out.append(e2)
    return out


def _codigos(departamento):
    """Estaciones de un departamento («16», «22», «25»; «todos» = todo el país): las que SENAMHI marca con ese departamento
    y, de las que no traen departamento, las de la dirección zonal que lo atiende. {código: True si el departamento es seguro}."""
    meta_info = {str(k): v for k, v in (_leer("infoMeta", {}) or {}).items()}
    zonales = _zonales()
    out = {}
    for e in _leer("estaciones", []) or []:
        cod = str(e.get("codEstacion"))
        d = sin_tildes((meta_info.get(cod) or {}).get("nomDepa") or "")
        if departamento == "todos":
            out[cod] = bool(d)
        elif d == DEPTOS[departamento]:
            out[cod] = True
        elif not d and zonales.get(cod) == ZONAL_DE[departamento]:
            out[cod] = False
    return out


def filtrar(archivo, departamento=""):
    """(nombre, ruta del CSV). Con departamento, deja solo sus estaciones (en un archivo temporal aparte)."""
    carpeta, _ = preparado()
    origen = os.path.join(carpeta, ARCHIVOS[archivo])
    if not departamento or "COD_ESTACION" not in COLS[archivo]:
        return ARCHIVOS[archivo], origen
    codigos = set(_codigos(departamento))
    k = COLS[archivo].index("COD_ESTACION")
    nombre = ARCHIVOS[archivo].replace(".csv", f"_{DEPTOS[departamento].replace(' ', '_')}.csv")
    destino = os.path.join(carpeta, "_" + nombre)
    if not os.path.exists(destino):
        with open(origen, encoding="utf-8-sig", newline="") as fi, open(destino + ".tmp", "w", encoding="utf-8-sig", newline="") as fo:
            r, w = csv.reader(fi), csv.writer(fo, lineterminator="\n")
            w.writerow(next(r))
            w.writerows(fila for fila in r if fila[k] in codigos)
        os.replace(destino + ".tmp", destino)
    return nombre, destino


def paquete(departamento=""):
    """Zip con todos los CSV (de un departamento o de todo el país)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for a in ARCHIVOS:
            if departamento and "COD_ESTACION" not in COLS[a]:
                continue
            nombre, ruta = filtrar(a, departamento)
            z.write(ruta, ("CONTROL/" if a.startswith(("control", "log")) else "DATA/") + nombre)
    return buf.getvalue()


# ── paquete para compartir: Excel con nombres claros + LEEME + diccionario ────
_paquete = {"ruta": None, "hilo": None, "error": ""}


def paquete_legible():
    """(estado, ruta): «listo» (y el .zip), «armando» o «error». El zip se arma aparte (puede tardar un minuto con la serie diaria
    completa) y queda guardado junto a los CSV hasta que lleguen datos nuevos."""
    from . import hidrologia_paquete
    carpeta, resumen = preparado()
    ruta = os.path.join(carpeta, "_paquete_legible.zip")
    if os.path.exists(ruta):
        return "listo", ruta
    with _candado:
        hilo = _paquete["hilo"]
        if hilo is not None and hilo.is_alive() and _paquete["ruta"] == ruta:
            return "armando", None
        if _paquete["ruta"] == ruta and _paquete["error"]:
            return "error", None

        def trabajo():
            try:
                dia = str(resumen.get("recolectado") or "")[:10]
                dia = date.fromisoformat(dia) if re.match(r"^\d{4}-\d{2}-\d{2}$", dia) else date.today()
                hidrologia_paquete.armar_paquete(carpeta, ruta + ".tmp", resumen, dia.strftime("%d/%m/%Y"), ARCHIVOS, f"desde el {inicio():%d/%m/%Y}")
                os.replace(ruta + ".tmp", ruta)
            except Exception as e:                                  # noqa: BLE001
                _paquete["error"] = f"{type(e).__name__}: {e}"[:300]
        _paquete.update(ruta=ruta, error="", hilo=threading.Thread(target=trabajo, daemon=True))
        _paquete["hilo"].start()
        return "armando", None


# ── gráfico: el hidrograma de SENAMHI ────────────────────────────────────────
_catalogo = {}


def estaciones_de(departamento):
    """Estaciones del departamento con datos: variables, años hidrológicos y el último dato de cada variable."""
    preparado()
    if departamento in _catalogo:
        return _catalogo[departamento]
    if departamento != "todos":                              # una región: se filtra la lista del país (no se vuelve a leer todo)
        codigos = _codigos(departamento)
        lista = [{**e, "departamento_seguro": codigos[e["codigo"]]} for e in estaciones_de("todos") if e["codigo"] in codigos]
        _catalogo[departamento] = lista
        return lista
    codigos = _codigos(departamento)
    meta_info = {str(k): v for k, v in (_leer("infoMeta", {}) or {}).items()}
    nombres = {str(e.get("codEstacion")): e.get("nomEstacion", "") for e in _leer("estaciones", []) or []}
    ubic, zonales, NM = ubicacion(), _zonales(), no_mide()
    out = {}
    for clave, g, dia in _piezas("graf:"):
        _, cod, var, y = clave.split(":")
        c = g.get("data") or {}
        if cod not in codigos or g.get("estado") != "OK" or not c.get("fechaHora") or (cod, var) in NM:
            continue
        e = out.setdefault(cod, {"codigo": cod, "estacion": c.get("nomEstacion") or nombres.get(cod, cod), "rio": c.get("nomRio", ""),
                                 "cuenca": (meta_info.get(cod) or {}).get("nomCuenca", ""), "departamento_seguro": codigos[cod],
                                 "departamento": sin_tildes((meta_info.get(cod) or {}).get("nomDepa") or ""),
                                 "zonal": zonales.get(cod, ""), "direccion_zonal": ZONALES.get(zonales.get(cod, ""), ""),
                                 "lat": (ubic.get(cod) or {}).get("lat"), "lon": (ubic.get(cod) or {}).get("lon"),
                                 "color": (ubic.get(cod) or {}).get("color"), "variables": {}})
        v = e["variables"].setdefault(var, {"unidad": c.get("unidad", ""), "años": set(), "ultimo": None})
        y = int(y)
        v["años"].add(y)
        if any(num(x) is not None for x in c.get("datoAnterior") or []):
            v["años"].add(y - 1)
        if v["ultimo"] is None or y >= v["ultimo"]["_y"]:
            actual = c.get("datoActual") or []
            for i in range(len(actual) - 1, -1, -1):
                if num(actual[i]) is not None:
                    serie = lambda k: num((c.get(k) or [None] * len(actual))[i])   # noqa: E731
                    v["ultimo"] = {"_y": y, "fecha": _fecha_ms(c["fechaHora"][i]).isoformat(), "valor": num(actual[i]),
                                   "anterior": serie("datoAnterior"), "promedio": serie("promHistorico"), "rojo": serie("rojo"),
                                   "naranja": serie("naranja"), "amarillo": serie("amarillo"),
                                   "_hist": [x for x in (num(t) for t in actual[:i + 1]) if x is not None][-90:]}
                    break
    lista, ah_min = [], año_hidrologico(inicio())
    hoy = _dia_recoleccion()
    for e in out.values():
        for v in e["variables"].values():
            v["años"] = sorted(a for a in v["años"] if a >= ah_min)
            if v["ultimo"]:
                v["ultimo"].pop("_y")
                a = evaluar_alerta(v["ultimo"], hoy, e["color"], v["ultimo"].pop("_hist"))
                a["texto"] = texto_alerta(a)
                v["ultimo"]["alerta"] = a
        # la alerta de la estación: la variable con la alerta más firme (confirmada > sin confirmar > a verificar) y, a igual firmeza, la más grave
        firmeza = {"confirmada": 4, "senamhi": 4, "sin_confirmar": 3, "a_verificar": 2, "normal": 1, "sin_umbral": 0, "sin_dato": 0}
        cand = [(firmeza[v["ultimo"]["alerta"]["estado"]], SEVERIDAD.get(v["ultimo"]["alerta"]["nivel"] or v["ultimo"]["alerta"]["calculada"] or "", 0), var)
                for var, v in e["variables"].items() if v.get("ultimo")]
        if cand:
            var = max(cand)[2]
            e["alerta"] = {**e["variables"][var]["ultimo"]["alerta"], "variable": var}
        lista.append(e)
    lista.sort(key=lambda e: (e["rio"], e["estacion"]))
    _catalogo[departamento] = lista
    return lista


def serie(codigo, variable, año):
    """El hidrograma de un año hidrológico (1 de setiembre a 31 de agosto): el año, el anterior, el promedio histórico,
    mínimo y máximo del día y los umbrales. Si ese año no se pidió directamente, se arma con lo que traen los vecinos."""
    if (codigo, variable) in no_mide():
        return None
    propio = _leer(f"graf:{codigo}:{variable}:{año}")
    sig = _leer(f"graf:{codigo}:{variable}:{año + 1}")
    ant = _leer(f"graf:{codigo}:{variable}:{año - 1}")
    ok = lambda g: g and g.get("estado") == "OK" and (g.get("data") or {}).get("fechaHora")   # noqa: E731
    propio, sig, ant = (g["data"] if ok(g) else None for g in (propio, sig, ant))
    if not (propio or sig):
        return None
    dias, d = [], date(año, 9, 1)
    while d < date(año + 1, 9, 1):
        dias.append(d)
        d += timedelta(days=1)

    def por_dia(c, k, corrimiento=0):
        """{(mes, día): valor} de la serie k; con corrimiento, la fecha se lleva tantos años atrás o adelante."""
        if not c or not c.get(k):
            return {}
        out = {}
        for ms, v in zip(c["fechaHora"], c[k]):
            f, v = _fecha_ms(ms), num(v)
            if v is not None:
                out[(f.month, f.day)] = v
        return out

    toma = lambda m: [m.get((d.month, d.day)) for d in dias]   # noqa: E731
    fuente = propio or sig or ant
    # SENAMHI recorta el «actual» de cada consulta al día de hoy: el año completo viene como «anterior» de la consulta del año
    # siguiente. Se unen las dos fuentes y, en un mismo día, vale el «actual» de la consulta propia
    actual = {**por_dia(sig, "datoAnterior"), **por_dia(propio, "datoActual")}
    anterior = {**por_dia(ant, "datoActual"), **por_dia(propio, "datoAnterior")}
    ref = propio or sig
    # datos dudosos: se sacan de la línea y se devuelven aparte ({posición del día: valor}) para dibujarlos como puntos sueltos
    marcados, marcas = _marcados(codigo, variable), {"actual": {}, "anterior": {}}
    cerca = lambda a, b: a is not None and abs(a - b) <= 1e-3 + 1e-6 * abs(b)   # noqa: E731
    for i, d in enumerate(dias):
        if d in marcados and cerca(actual.get((d.month, d.day)), marcados[d]):
            marcas["actual"][str(i)] = marcados[d]
            actual[(d.month, d.day)] = None
        try:
            antes = d.replace(year=d.year - 1)
        except ValueError:
            continue
        if antes in marcados and cerca(anterior.get((d.month, d.day)), marcados[antes]):
            marcas["anterior"][str(i)] = marcados[antes]
            anterior[(d.month, d.day)] = None
    return {"codigo": codigo, "variable": variable, "año": año, "estacion": fuente.get("nomEstacion", ""), "rio": fuente.get("nomRio", ""),
            "unidad": fuente.get("unidad", ""), "desde": dias[0].isoformat(), "dias": len(dias),
            "actual": toma(actual), "anterior": toma(anterior), "promedio": toma(por_dia(ref, "promHistorico")),
            "minimo": toma(por_dia(propio, "minimo")), "maximo": toma(por_dia(propio, "maximo")),
            "rojo": toma(por_dia(ref, "rojo")), "naranja": toma(por_dia(ref, "naranja")), "amarillo": toma(por_dia(ref, "amarillo")),
            "dudosos": marcas}


def rango(codigo, variable, desde, hasta):
    """La serie continua entre dos fechas (hasta 5 años): se une el hidrograma de cada año hidrológico que toca el tramo.
    «anterior» es el mismo día un año antes, como en el gráfico de SENAMHI."""
    if hasta < desde:
        desde, hasta = hasta, desde
    if (hasta - desde).days > 10 * 366:
        raise ValueError("El rango puede ser de hasta 10 años.")
    claves = ("actual", "anterior", "promedio", "minimo", "maximo", "rojo", "naranja", "amarillo")
    out = {k: [] for k in claves}
    dud = {"actual": {}, "anterior": {}}
    base = None
    _precargar(f"graf:{codigo}:{variable}:")
    for y in range(año_hidrologico(desde), año_hidrologico(hasta) + 1):
        s = serie(codigo, variable, y)
        inicio = date(y, 9, 1)
        n = (date(y + 1, 9, 1) - inicio).days
        for i in range(n):
            d = inicio + timedelta(days=i)
            if desde <= d <= hasta:
                for k in ("actual", "anterior"):
                    if s and str(i) in s["dudosos"][k]:
                        dud[k][str(len(out[k]))] = s["dudosos"][k][str(i)]
                for k in claves:
                    out[k].append(s[k][i] if s else None)
        if s and base is None:
            base = s
    if base is None or not any(v is not None for v in out["actual"]):
        return None
    return {"codigo": codigo, "variable": variable, "estacion": base["estacion"], "rio": base["rio"], "unidad": base["unidad"],
            "desde": desde.isoformat(), "hasta": hasta.isoformat(), "dias": len(out["actual"]), "dudosos": dud, **out}


def anios(codigo, variable):
    """Todos los años hidrológicos de una estación sobre el mismo eje (1 de setiembre a 31 de agosto, con 29 de febrero), para
    compararlos. {años: {año: [valor por día]}, promedio y umbrales del año más reciente}. None si no hay datos."""
    if (codigo, variable) in no_mide():
        return None
    disponibles = set()
    _en_memoria("")
    for clave, g, _ in _piezas(f"graf:{codigo}:{variable}:"):
        _recordar(clave, g)
        if g.get("estado") == "OK" and (g.get("data") or {}).get("fechaHora"):
            y = int(clave.rsplit(":", 1)[1])
            disponibles.update({y, y - 1})
    ah_min = año_hidrologico(inicio())                       # desde el año en que empieza la recolección
    series = {y: s for y in sorted(disponibles) if y >= ah_min and (s := serie(codigo, variable, y)) and any(v is not None for v in s["actual"])}
    if not series:
        return None
    base = date(2023, 9, 1)                                   # eje de referencia: setiembre 2023 a agosto 2024 (tiene 29 de febrero)
    dias = [base + timedelta(days=i) for i in range(366)]
    clave_dia = lambda d: (d.month, d.day)                    # noqa: E731

    def sobre_el_eje(s, k):
        por = {clave_dia(date.fromisoformat(s["desde"]) + timedelta(days=i)): v for i, v in enumerate(s[k])}
        return [por.get(clave_dia(d)) for d in dias]

    ultimo = series[max(series)]
    dud = {}                                                  # {año: {posición en el eje: valor}} de los datos dudosos de cada año
    for y, s in series.items():
        por = {clave_dia(date.fromisoformat(s["desde"]) + timedelta(days=int(i))): v for i, v in s["dudosos"]["actual"].items()}
        puestos = {str(j): por[clave_dia(d)] for j, d in enumerate(dias) if clave_dia(d) in por}
        if puestos:
            dud[str(y)] = puestos
    return {"codigo": codigo, "variable": variable, "estacion": ultimo["estacion"], "rio": ultimo["rio"], "unidad": ultimo["unidad"],
            "desde": base.isoformat(), "dias": 366, "años": {str(y): sobre_el_eje(s, "actual") for y, s in series.items()},
            "inicio": inicio().isoformat(), "dudosos": dud,
            **{k: sobre_el_eje(ultimo, k) for k in ("promedio", "rojo", "naranja", "amarillo")}}
