"""Scraper 2.0: la base fiscal desde el Portal de Datos Abiertos del MEF, sin consultar la Consulta Amigable.

    python FISCAL/automatizacion/datos_abiertos.py                     # compara el año en curso y el anterior con la página
    python FISCAL/automatizacion/datos_abiertos.py --anios 2026        # solo ese año
    python FISCAL/automatizacion/datos_abiertos.py --csv archivo.csv --anios 2026   # un CSV ya descargado (pruebas)
    python FISCAL/automatizacion/datos_abiertos.py --cargar            # además guarda en la base (aún NO se usa)

Fuente: conjunto «Presupuesto y Ejecución de Gasto – Devengado Mensual» (datosabiertos.mef.gob.pe), que el MEF describe
como proveniente de la Consulta Amigable. Un archivo por año (ZIP de ~120 MB, CSV de ~2.7 GB): el del año en curso y el
del anterior se actualizan cada mes (2025-Gasto-Devengado-Mensual, 2026-Gasto-Devengado-Mensual); los años cerrados
tienen el suyo (2024-Gasto-Devengado). Cada fila es una meta con su departamento (DEPARTAMENTO_META), nivel, ejecutora,
función, fuente, clasificador de gasto, PIM y el devengado de cada mes.

Con DuckDB se lee el CSV sin cargarlo entero en memoria y se arman las mismas tablas que llena el scraper actual
(Fiscal_Scraper.ipynb + app.carga), con las mismas columnas y etiquetas:
  inv-dev-funcion, inv-dev-municipalidad, inv-dev-fuente, inv-pim-funcion, inv-pim-municipalidad,
  gasto-dev-generica, gasto-dev-fuente.
Mientras corre en paralelo con el scraper actual, solo COMPARA con lo que tiene la página (informe en el resumen de la
corrida de GitHub y un CSV con cada diferencia); con --cargar guardaría como una carga normal.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

import pandas as pd

AQUI = Path(__file__).resolve().parent
PAGINA = AQUI.parent.parent / "PAGINA"
if str(PAGINA) not in sys.path:
    sys.path.insert(0, str(PAGINA))
from app.catalogo import BASES, DEPARTAMENTOS, INTERNAS, NIVEL_MEF, NIVEL_PIM  # noqa: E402

DETALLE = "https://datosabiertos.mef.gob.pe/Rest/PortalWebDatasetDetalle/v1.0/getDatasetDetalle"
CONJUNTO = "presupuesto-y-ejecucion-de-gasto-devengado-mensual"
REGIONES = ["16", "22", "25"]                                   # Loreto, San Martín y Ucayali
NACIONAL = [f"{i:02d}" for i in range(1, 26)]                  # el detalle municipal y el PIM: los 25 departamentos
MESES = ["ENERO", "FEBRERO", "MARZO", "ABRIL", "MAYO", "JUNIO", "JULIO", "AGOSTO", "SEPTIEMBRE", "OCTUBRE",
         "NOVIEMBRE", "DICIEMBRE"]
NOMBRE_MES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Setiembre", "Octubre",
              "Noviembre", "Diciembre"]
INVERSION = ("6", "2", "6")                                     # categoría, tipo de transacción y genérica de la 2.6
BASES_DA = ["inv-dev-funcion", "inv-dev-municipalidad", "inv-dev-fuente", "inv-pim-funcion", "inv-pim-municipalidad",
            "gasto-dev-generica", "gasto-dev-fuente"]
TOLERANCIA = 5.0                                                # soles: redondeo (el total municipal suma cientos de filas redondeadas)
_RE_MANCOM = re.compile(r"mancomunidad", re.I)


def depto(cod):
    return f"{cod}: {DEPARTAMENTOS[cod]}"


def mes(m):
    return f"{m}: {NOMBRE_MES[m - 1]}"


# ── descarga ─────────────────────────────────────────────────────────────────
def recursos():
    """{título del recurso: URL del ZIP} del conjunto «Devengado Mensual» (servicio interno del portal)."""
    pedido = urllib.request.Request(DETALLE, data=json.dumps({"dataset": CONJUNTO}).encode(),
                                    headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(pedido, timeout=60) as r:
        d = json.load(r)
    return {x["resource_title"]: x.get("resource_download_url_zip") or x["resource_url"] for x in d.get("resources", [])}


def url_del_anio(anio, lista=None):
    """La versión mensual del año (en curso y anterior) o la del año cerrado; nunca la diaria."""
    lista = lista if lista is not None else recursos()
    for titulo in (f"{anio}-Gasto-Devengado-Mensual.csv", f"{anio}-Gasto-Devengado.csv"):
        if titulo in lista:
            return lista[titulo]
    raise SystemExit(f"El portal no tiene el devengado mensual de {anio} (recursos: {', '.join(sorted(lista))[:300]})")


def descargar(url, carpeta, intentos=4):
    """Baja el ZIP y extrae el CSV. -> (ruta del CSV, fecha de actualización del archivo según el servidor)."""
    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    zip_ = carpeta / Path(url).name
    for i in range(intentos):
        try:
            with urllib.request.urlopen(url, timeout=300) as r, open(zip_, "wb") as f:
                fecha = r.headers.get("Last-Modified", "")
                while bloque := r.read(1 << 20):
                    f.write(bloque)
            break
        except OSError:
            if i + 1 == intentos:
                raise
            time.sleep(30 * (i + 1))
    with zipfile.ZipFile(zip_) as z:
        nombre = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        z.extract(nombre, carpeta)
    zip_.unlink()
    return carpeta / nombre, fecha


# ── agregación ───────────────────────────────────────────────────────────────
def agregar(csv):
    """Suma el CSV del MEF al detalle que piden las tablas (DuckDB, sin cargarlo entero en memoria). La ejecutora solo se
    conserva en la inversión de los gobiernos locales (detalle municipal); el resto queda por departamento de la meta."""
    import duckdb
    ruta = str(csv).replace("'", "''")
    meses = ", ".join(f'SUM(TRY_CAST("MONTO_DEVENGADO_{m}" AS DOUBLE)) AS m{i}' for i, m in enumerate(MESES, 1))
    es_inv_muni = ("NIVEL_GOBIERNO = 'M' AND CATEGORIA_GASTO = '6' AND TIPO_TRANSACCION = '2' AND GENERICA = '6'")
    sql = f"""
        SELECT TRIM(ANO_EJE) AS anio, LPAD(TRIM(DEPARTAMENTO_META), 2, '0') AS depto, TRIM(NIVEL_GOBIERNO) AS nivel,
               TRIM(CATEGORIA_GASTO) AS cat, TRIM(TIPO_TRANSACCION) AS tt, TRIM(GENERICA) AS gen,
               ANY_VALUE(TRIM(GENERICA_NOMBRE)) AS gen_nombre,
               CASE WHEN GENERICA = '8' THEN TRIM(SUBGENERICA) ELSE '' END AS subgen,
               LPAD(TRIM(FUNCION), 2, '0') AS fun, ANY_VALUE(TRIM(FUNCION_NOMBRE)) AS fun_nombre,
               TRIM(FUENTE_FINANCIAMIENTO) AS fte, ANY_VALUE(TRIM(FUENTE_FINANCIAMIENTO_NOMBRE)) AS fte_nombre,
               CASE WHEN {es_inv_muni} THEN TRIM(EJECUTORA) ELSE '' END AS ubigeo,
               CASE WHEN {es_inv_muni} THEN TRIM(SEC_EJEC) ELSE '' END AS sec_ejec,
               ANY_VALUE(CASE WHEN {es_inv_muni} THEN TRIM(EJECUTORA_NOMBRE) ELSE '' END) AS ejecutora,
               SUM(TRY_CAST(MONTO_PIM AS DOUBLE)) AS pim, {meses}
        FROM read_csv('{ruta}', all_varchar = true, header = true)
        GROUP BY ALL"""
    with duckdb.connect() as con:
        df = con.execute(sql).df()
    df["anio"] = df["anio"].astype(int)
    cols = ["pim"] + [f"m{i}" for i in range(1, 13)]
    df[cols] = df[cols].fillna(0.0)
    return df


def ultimo_mes(ag):
    """Último mes con devengado en el archivo (el del año en curso trae hasta el último mes cerrado que publicó el MEF)."""
    con_dev = [i for i in range(1, 13) if ag[f"m{i}"].abs().sum() > 0]
    return max(con_dev) if con_dev else 0


def _largo(df, claves, meses):
    """De una fila por clave con m1…m12 a una fila por clave y mes (columna _mes y DEVENGADO), en soles enteros como los
    muestra la Consulta Amigable (el archivo trae céntimos)."""
    partes = []
    for m in meses:
        p = df[claves + [f"m{m}"]].rename(columns={f"m{m}": "DEVENGADO"})
        p["DEVENGADO"] = p["DEVENGADO"].round(0)
        partes.append(p.assign(_mes=m))
    return pd.concat(partes, ignore_index=True) if partes else pd.DataFrame(columns=claves + ["DEVENGADO", "_mes"])


def _comunes(df, anio, nivel_col="nivel"):
    """AÑO, MES, NIVEL_GOBIERNO, DEPARTAMENTO y las columnas internas, como las deja app.carga."""
    df = df.copy()
    df["AÑO"], df["_anio"], df["_archivo"] = anio, anio, 0
    if "_mes" in df.columns:
        df["MES"] = df["_mes"].map(mes)
    df["DEPARTAMENTO"] = df["depto"].map(depto)
    df["_depto"] = df["depto"]
    if nivel_col:
        df["NIVEL_GOBIERNO"] = df[nivel_col].map(NIVEL_MEF)
        df["_nivel"] = df[nivel_col]
    else:
        df["_nivel"] = ""
    return df


def _funcion(df):
    return df["fun"] + ": " + df["fun_nombre"]


def _sumar(df, claves, valores):
    return df.groupby(claves, as_index=False, dropna=False)[valores].sum()


def tablas(ag, anio, meses):
    """Las tablas de la página para un año y sus meses, a partir de la agregación del CSV.
    -> {base_id: DataFrame con las columnas de la base y las internas (_anio, _mes, _depto, _nivel, _archivo)}."""
    ag = ag[ag["anio"] == anio]
    meses = list(meses)
    mm = [f"m{i}" for i in range(1, 13)]
    inv = ag[(ag["cat"] == INVERSION[0]) & (ag["tt"] == INVERSION[1]) & (ag["gen"] == INVERSION[2])]
    reg = ag[ag["depto"].isin(REGIONES)]
    inv_reg = inv[inv["depto"].isin(REGIONES)]
    # detalle municipal: solo municipalidades (sin mancomunidades), como el filtro «M: MUNICIPALIDADES» de la Consulta
    muni = inv[(inv["nivel"] == "M") & inv["depto"].isin(NACIONAL) & ~inv["ejecutora"].fillna("").str.contains(_RE_MANCOM)]
    muni = muni.assign(MUNICIPALIDAD=muni["ubigeo"] + "-" + muni["sec_ejec"] + ": " + muni["ejecutora"], FUNCION=_funcion(muni))
    out = {}

    # inversión por función: GN y GR de las tres regiones; GL = suma de las municipalidades (25 departamentos)
    er = inv_reg[inv_reg["nivel"].isin(["E", "R"])].assign(FUNCION=lambda d: _funcion(d))
    er = _sumar(er, ["depto", "nivel", "FUNCION"], mm)
    er = _comunes(_largo(er, ["depto", "nivel", "FUNCION"], meses), anio)
    er["ENTIDAD"] = [("GOBIERNO NACIONAL" if n == "E" else f"GOBIERNO REGIONAL DE {DEPARTAMENTOS[d]}")
                     for n, d in zip(er["_nivel"], er["depto"])]
    dm = _comunes(_largo(_sumar(muni, ["depto", "FUNCION", "MUNICIPALIDAD"], mm), ["depto", "FUNCION", "MUNICIPALIDAD"], meses),
                  anio, nivel_col=None)
    out["inv-dev-municipalidad"] = dm
    gl = _sumar(dm, ["_anio", "_mes", "_depto", "_archivo", "AÑO", "MES", "DEPARTAMENTO", "FUNCION", "depto"], ["DEVENGADO"])
    gl["NIVEL_GOBIERNO"], gl["ENTIDAD"], gl["_nivel"] = NIVEL_MEF["M"], "MUNICIPALIDADES (SUMA)", "M"
    out["inv-dev-funcion"] = pd.concat([er, gl], ignore_index=True)

    # fuentes: de la inversión (genérica 2.6) y del gasto total
    for base_id, origen, generica in [("inv-dev-fuente", inv_reg, "6-2-6"), ("gasto-dev-fuente", reg, "TODAS")]:
        f = _sumar(origen.assign(FUENTE=origen["fte"] + ": " + origen["fte_nombre"]), ["depto", "nivel", "fte", "FUENTE"], mm)
        f = _comunes(_largo(f, ["depto", "nivel", "fte", "FUENTE"], meses), anio)
        f["GENERICA"], f["COD_FUENTE"] = generica, pd.to_numeric(f["fte"])
        out[base_id] = f

    # genéricas, con la 2.8 Servicio de la deuda desglosada en amortización e intereses y comisiones
    g = reg.assign(COD_GENERICA=reg["cat"] + "-" + reg["tt"] + "-" + reg["gen"],
                   GENERICA=reg["cat"] + "-" + reg["tt"] + reg["gen"] + ": " + reg["gen_nombre"],
                   DESGLOSE=[("" if s == "" else "AMORTIZACIÓN" if s == "1" else "INTERESES Y COMISIONES") for s in reg["subgen"]])
    g = _sumar(g, ["depto", "nivel", "COD_GENERICA", "GENERICA", "DESGLOSE"], mm)
    out["gasto-dev-generica"] = _comunes(_largo(g, ["depto", "nivel", "COD_GENERICA", "GENERICA", "DESGLOSE"], meses), anio)

    # PIM anual de la 2.6 por función (25 departamentos) y por municipalidad
    p = inv[inv["depto"].isin(NACIONAL)].assign(FUNCION=lambda d: _funcion(d))
    p = _comunes(_sumar(p, ["depto", "nivel", "FUNCION"], ["pim"]).rename(columns={"pim": "PIM"}).round({"PIM": 0}), anio)
    p["NIVEL DE GOBIERNO"], p["_mes"] = p["_nivel"].map(NIVEL_PIM), 0
    out["inv-pim-funcion"] = p.drop(columns="NIVEL_GOBIERNO")
    pm = _comunes(_sumar(muni, ["depto", "FUNCION", "MUNICIPALIDAD"], ["pim"]).rename(columns={"pim": "PIM"}).round({"PIM": 0}),
                  anio, nivel_col=None)
    pm["_mes"] = 0
    out["inv-pim-municipalidad"] = pm

    for base_id, df in out.items():
        b = BASES[base_id]
        df = df[b.columnas + INTERNAS + ["_archivo"]].copy()
        df["_mes"] = df["_mes"].astype(int)
        out[base_id] = df
    return out


# ── comparación con la página ────────────────────────────────────────────────
def _codigo(serie):
    """El código al inicio de una etiqueta («15: TRANSPORTE» -> «15», «160101-301422: MUNI…» -> «160101-301422»)."""
    return serie.astype(str).str.extract(r"^\s*([^:]+?)\s*:")[0].fillna(serie.astype(str)).str.strip()


CLAVES = {  # columnas que identifican una fila en cada tabla (las etiquetas se comparan por su código)
    "inv-dev-funcion": ["FUNCION"], "inv-dev-municipalidad": ["FUNCION", "MUNICIPALIDAD"], "inv-dev-fuente": ["COD_FUENTE"],
    "inv-pim-funcion": ["FUNCION"], "inv-pim-municipalidad": ["FUNCION", "MUNICIPALIDAD"],
    "gasto-dev-generica": ["COD_GENERICA", "DESGLOSE"], "gasto-dev-fuente": ["COD_FUENTE"],
}


def _llaves(df, base_id):
    k = df[INTERNAS].copy()
    k["_anio"], k["_mes"] = k["_anio"].astype(int), k["_mes"].astype(int)
    for c in CLAVES[base_id]:
        v = df[c]
        if c in ("FUNCION", "MUNICIPALIDAD"):
            v = _codigo(v)
        elif c == "COD_FUENTE":
            v = pd.to_numeric(v, errors="coerce").fillna(-1).astype(int).astype(str)
        elif c == "DESGLOSE":
            v = v.fillna("").replace({"SIN DESGLOSE": ""})
        k[c] = v.fillna("").astype(str)
    if base_id == "inv-dev-funcion":   # «16: COMUNICACIONES» y «16: Comunicaciones» son la misma función
        k["FUNCION"] = k["FUNCION"].str.zfill(2)
    return k


def comparar(base_id, nuevo, pagina):
    """-> (resumen, diferencias). Compara por clave los montos de la tabla armada con datos abiertos contra los de la página;
    una clave que falta en un lado vale 0 (la Consulta Amigable lista también las funciones sin devengado en el mes)."""
    b = BASES[base_id]
    a = _llaves(nuevo, base_id).assign(abiertos=pd.to_numeric(nuevo[b.valor]).values)
    p = _llaves(pagina, base_id).assign(pagina=pd.to_numeric(pagina[b.valor]).values) if not pagina.empty else \
        a.iloc[0:0].drop(columns="abiertos").assign(pagina=pd.Series(dtype=float))
    claves = INTERNAS + CLAVES[base_id]
    a = a.groupby(claves, as_index=False)["abiertos"].sum()
    p = p.groupby(claves, as_index=False)["pagina"].sum()
    u = a.merge(p, on=claves, how="outer").fillna({"abiertos": 0.0, "pagina": 0.0})
    u["dif"] = u["abiertos"] - u["pagina"]
    difiere = u["dif"].abs() > TOLERANCIA
    resumen = {"base": base_id, "claves": len(u), "difieren": int(difiere.sum()), "sin_pagina": bool(pagina.empty),
               "total_abiertos": float(u["abiertos"].sum()), "total_pagina": float(u["pagina"].sum()),
               "max_dif": float(u["dif"].abs().max() or 0.0) if len(u) else 0.0}
    return resumen, u[difiere].assign(base=base_id).sort_values("dif", key=abs, ascending=False)


def leer_pagina(base_id, anio, meses, deptos):
    """Lo que tiene la página para esos departamentos, año y meses (lectura directa de Neon)."""
    from app import db
    b = BASES[base_id]
    if b.periodicidad == "anual":
        desde, hasta = f"{anio}-01", f"{anio}-12"
    else:
        desde, hasta = f"{anio}-{min(meses):02d}", f"{anio}-{max(meses):02d}"
    df = db.leer(base_id, deptos, ["E", "R", "M"], desde, hasta)
    if df.empty:
        return df.assign(_anio=pd.Series(dtype=int), _mes=pd.Series(dtype=int), _depto="", _nivel="")
    # db.leer devuelve las columnas de la hoja: se rehacen las internas desde ellas
    df["_anio"] = df["AÑO"].astype(int)
    df["_mes"] = df["MES"].astype(str).str.extract(r"^(\d+)")[0].astype(int) if "MES" in df.columns else 0
    df["_depto"] = df["DEPARTAMENTO"].astype(str).str.extract(r"^(\d+)")[0].str.zfill(2)
    if "NIVEL_GOBIERNO" in df.columns:
        df["_nivel"] = df["NIVEL_GOBIERNO"].astype(str).str[0]
    elif "NIVEL DE GOBIERNO" in df.columns:
        df["_nivel"] = df["NIVEL DE GOBIERNO"].map({v: k for k, v in NIVEL_PIM.items()}).fillna("")
    else:
        df["_nivel"] = ""
    return df


def deptos_de(base_id):
    """Departamentos que la página guarda en cada tabla (inv-dev-funcion: solo las tres regiones)."""
    return NACIONAL if base_id in ("inv-dev-municipalidad", "inv-pim-funcion", "inv-pim-municipalidad") else REGIONES


def informe(resumenes, anios_info):
    """Resumen en Markdown para la página de la corrida en GitHub."""
    l = ["## Scraper 2.0 (datos abiertos del MEF) contra la página", ""]
    for anio, info in anios_info.items():
        l.append(f"- **{anio}**: archivo del MEF actualizado el {info['fecha'] or 's/f'}; meses comparados: "
                 f"{info['meses'] or 'ninguno'}")
    l += ["", f"Diferencia: datos abiertos − página. Se cuentan las claves con más de S/ {TOLERANCIA:.0f} de diferencia (menos es redondeo).", "",
          "| Año | Tabla | Claves | Difieren | Total datos abiertos (mill. S/) | Total página (mill. S/) | Mayor diferencia (S/) |",
          "|---|---|---:|---:|---:|---:|---:|"]
    for anio, r in resumenes:
        if r.get("sin_pagina"):
            l.append(f"| {anio} | {BASES[r['base']].nombre} | {r['claves']:,} | — | {r['total_abiertos'] / 1e6:,.3f} | "
                     "la página no guarda esta tabla para ese año | — |")
            continue
        l.append(f"| {anio} | {BASES[r['base']].nombre} | {r['claves']:,} | {r['difieren']:,} | "
                 f"{r['total_abiertos'] / 1e6:,.3f} | {r['total_pagina'] / 1e6:,.3f} | {r['max_dif']:,.0f} |")
    l += ["", "El detalle de cada diferencia está en el artefacto «datos-abiertos» de la corrida (diferencias.csv)."]
    return "\n".join(l) + "\n"


def cargar(armadas):
    """Guarda las tablas como una carga normal (reemplaza los mismos meses, departamentos y niveles), solo en los
    departamentos que la página guarda en cada una. Lo que no viene (p. ej. un mes que el MEF aún no publica) no se toca."""
    from app import db
    hechos = {}
    for base_id in BASES_DA:
        df = armadas[base_id]
        df = df[df["_depto"].isin(deptos_de(base_id))].copy()
        hechos[base_id] = {"filas": db.guardar(base_id, df), "departamentos": sorted(df["_depto"].unique().tolist()),
                           "periodos": sorted({f"{a}" if m == 0 else f"{a}-{m:02d}" for a, m in zip(df["_anio"], df["_mes"])})}
        print(f"   guardado {base_id}: {hechos[base_id]['filas']:,} filas", flush=True)
    return hechos


def main():
    hoy = date.today()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--anios", default="", help="años separados por comas (por defecto: el del último mes cerrado y el anterior)")
    ap.add_argument("--csv", default="", help="un CSV del MEF ya descargado (en vez de bajarlo del portal)")
    ap.add_argument("--trabajo", default=os.environ.get("DATOS_ABIERTOS_TRABAJO", str(Path.home() / "datos_abiertos")))
    ap.add_argument("--salida", default="", help="carpeta para el CSV de diferencias (por defecto, la de trabajo)")
    ap.add_argument("--sin-comparar", action="store_true", help="no lee la página (sin DATABASE_URL)")
    ap.add_argument("--cargar", action="store_true", help="guarda las tablas en la base, como una carga normal (aún no se usa)")
    a = ap.parse_args()

    ultimo_cerrado = (hoy.year, hoy.month - 1) if hoy.month > 1 else (hoy.year - 1, 12)
    anios = [int(x) for x in a.anios.split(",") if x.strip()] or [ultimo_cerrado[0], ultimo_cerrado[0] - 1]
    trabajo = Path(a.trabajo)
    salida = Path(a.salida or trabajo)
    salida.mkdir(parents=True, exist_ok=True)
    lista = None if a.csv else recursos()
    resumenes, diferencias, anios_info, cargados = [], [], {}, {}
    for anio in anios:
        t0 = time.time()
        if a.csv:
            csv, fecha = Path(a.csv), ""
        else:
            url = url_del_anio(anio, lista)
            print(f"{anio}: bajando {url}", flush=True)
            csv, fecha = descargar(url, trabajo / str(anio))
        print(f"{anio}: agregando {csv.name} ({csv.stat().st_size / 2**30:.1f} GB)…", flush=True)
        ag = agregar(csv)
        if not a.csv:
            csv.unlink()                                    # 2.7 GB: no se guarda
        tope = ultimo_mes(ag[ag["anio"] == anio])
        if anio == ultimo_cerrado[0]:
            tope = min(tope, ultimo_cerrado[1])
        meses = list(range(1, tope + 1))
        anios_info[anio] = {"fecha": fecha, "meses": f"enero a {NOMBRE_MES[tope - 1].lower()}" if tope else ""}
        print(f"{anio}: {len(ag):,} filas agregadas en {time.time() - t0:.0f} s; meses 1 a {tope}", flush=True)
        if not meses:
            continue
        armadas = tablas(ag, anio, meses)
        for base_id in BASES_DA:
            df = armadas[base_id]
            df.to_csv(salida / f"{base_id}_{anio}.csv", index=False, encoding="utf-8-sig")
            if not a.sin_comparar:
                deptos = deptos_de(base_id)
                pag = leer_pagina(base_id, anio, meses, deptos)
                r, d = comparar(base_id, df[df["_depto"].isin(deptos)], pag)
                resumenes.append((anio, r))
                diferencias.append(d)
                print(f"   {base_id:<24} claves {r['claves']:>7,}  difieren {r['difieren']:>6,}  "
                      f"total {r['total_abiertos'] / 1e6:>12,.3f} vs {r['total_pagina'] / 1e6:>12,.3f} mill.", flush=True)
        if a.cargar:
            cargados[anio] = cargar(armadas)
    if resumenes:
        texto = informe(resumenes, anios_info)
        print(texto)
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
                f.write(texto)
        pd.concat(diferencias, ignore_index=True).to_csv(salida / "diferencias.csv", index=False, encoding="utf-8-sig")
    if cargados:
        from app import db
        db.registrar_carga(f"datos abiertos del MEF ({date.today().isoformat()})",
                           {"bases": {f"{b} {anio}": v for anio, r in cargados.items() for b, v in r.items()},
                            "avisos": [f"{anio}: {anios_info[anio]['meses']} (archivo del MEF del {anios_info[anio]['fecha']})"
                                       for anio in cargados]})


if __name__ == "__main__":
    main()
