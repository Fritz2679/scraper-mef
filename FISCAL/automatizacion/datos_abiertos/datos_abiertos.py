"""Scraper 2.0: la base fiscal desde el Portal de Datos Abiertos del MEF, sin consultar la Consulta Amigable.

    python FISCAL/automatizacion/datos_abiertos/datos_abiertos.py                     # compara el año en curso y el anterior con la página
    python FISCAL/automatizacion/datos_abiertos/datos_abiertos.py --anios 2026        # solo ese año
    python FISCAL/automatizacion/datos_abiertos/datos_abiertos.py --csv archivo.csv --anios 2026   # un CSV ya descargado (pruebas)
    python FISCAL/automatizacion/datos_abiertos/datos_abiertos.py --cargar --cargar-ingresos-proyectos   # y guarda en la base

Fuente: conjunto «Presupuesto y Ejecución de Gasto – Devengado Mensual» (datosabiertos.mef.gob.pe), que el MEF describe
como proveniente de la Consulta Amigable. Un archivo por año (ZIP de ~120 MB, CSV de ~2.7 GB): el del año en curso y el
del anterior se actualizan cada mes (2025-Gasto-Devengado-Mensual, 2026-Gasto-Devengado-Mensual); los años cerrados
tienen el suyo (2024-Gasto-Devengado). Cada fila es una meta con su departamento (DEPARTAMENTO_META), nivel, ejecutora,
función, fuente, clasificador de gasto, PIM y el devengado de cada mes.

Con DuckDB se lee el CSV sin cargarlo entero en memoria y se arman las mismas tablas que llena el scraper actual
(Fiscal_Scraper.ipynb + app.carga), con las mismas columnas y etiquetas:
  inv-dev-funcion, inv-dev-municipalidad, inv-dev-fuente, inv-pim-funcion, inv-pim-municipalidad,
  gasto-dev-generica, gasto-dev-fuente.
Compara con lo que tiene la página (informe en el resumen de la corrida de GitHub y un CSV con cada diferencia); con
--cargar guarda el gasto como una carga normal. En paralelo, solo para comparar, arma también:
  · ingresos: «Presupuesto y Ejecución de Ingreso – Recaudado Mensual», como ingresos_mef.py (pliego del gobierno
    regional, municipalidades por departamento y las ramas del clasificador que pide el ESTAD);
  · inv-proyectos: los proyectos detrás de las variaciones del último mes, como Fiscal_Proyectos.ipynb (con el
    PRODUCTO_PROYECTO del mismo archivo de gasto).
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
PAGINA = AQUI.parents[2] / "PAGINA"
for _ruta in (PAGINA, AQUI.parent / "procesamiento"):          # app de la página y proyectos_servidor
    if str(_ruta) not in sys.path:
        sys.path.insert(0, str(_ruta))
from app.catalogo import BASES, DEPARTAMENTOS, INTERNAS, NIVEL_MEF, NIVEL_PIM  # noqa: E402

DETALLE = "https://datosabiertos.mef.gob.pe/Rest/PortalWebDatasetDetalle/v1.0/getDatasetDetalle"
CONJUNTO = "presupuesto-y-ejecucion-de-gasto-devengado-mensual"
CONJUNTO_INGRESOS = "presupuesto-y-ejecucion-de-ingreso-recaudado-mensual"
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
def recursos(conjunto=None):
    """{título del recurso: URL del ZIP} de un conjunto del portal (por defecto, el «Devengado Mensual»)."""
    pedido = urllib.request.Request(DETALLE, data=json.dumps({"dataset": conjunto or CONJUNTO}).encode(),
                                    headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(pedido, timeout=60) as r:
        d = json.load(r)
    return {x["resource_title"]: x.get("resource_download_url_zip") or x["resource_url"] for x in d.get("resources", [])}


def url_del_anio(anio, lista=None, prefijo="Gasto-Devengado"):
    """La versión mensual del año (en curso y anterior) o la del año cerrado; nunca la diaria."""
    lista = lista if lista is not None else recursos()
    for titulo in (f"{anio}-{prefijo}-Mensual.csv", f"{anio}-{prefijo}.csv"):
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


# ── ingresos (hojas INGRESOS G.R. y G.L. del ESTAD) ──────────────────────────
# Como FISCAL/automatizacion/consulta_amigable/ingresos_mef.py: el gobierno regional es su pliego (sector 99) y los gobiernos locales, las
# municipalidades (sin mancomunidades) cuya ejecutora está en el departamento. Del clasificador se abren las mismas ramas.
PLIEGO_GR = {"16": "453", "22": "459", "25": "462"}
DEPTO_INGRESOS = {"16": "16: LORETO", "22": "22: SAN MARTIN", "25": "25: UCAYALI"}
NIVEL_INGRESOS = {"R": "R: GOBIERNOS REGIONALES", "M": "M: GOBIERNOS LOCALES"}
ABRIR_INGRESOS = {"1-3", "1-4", "1-5", "1-4-1", "1-4-2", "1-4-1-3", "1-4-1-4", "1-4-2-3", "1-4-1-3-1", "1-4-2-3-1", "1-4-1-4-1",
                  "1-4-1-4-6"}
NIVELES_CLASIF = [("GENERICA", "GENERICA"), ("SUBGENERICA", "SUBGENERICA"), ("DETALLE_SUBGENERICA", "SUBGENERICA_DET"),
                  ("ESPECIFICA", "ESPECIFICA"), ("ESPECIFICA_DETALLE", "ESPECIFICA_DET")]


def agregar_ingresos(csv):
    """Recaudado mensual de los gobiernos regionales y locales de las tres regiones, al detalle del clasificador."""
    import duckdb
    ruta = str(csv).replace("'", "''")
    meses = ", ".join(f'SUM(TRY_CAST("MONTO_RECAUDADO_{m}" AS DOUBLE)) AS m{i}' for i, m in enumerate(MESES, 1))
    pliegos = ", ".join(f"'{p}'" for p in PLIEGO_GR.values())
    deptos = ", ".join(f"'{d}'" for d in REGIONES)
    cols = ", ".join(f"TRIM({c}) AS {c}, ANY_VALUE(TRIM({c}_NOMBRE)) AS {c}_NOMBRE"
                     for c in ["TIPO_TRANSACCION", "GENERICA", "SUBGENERICA", "SUBGENERICA_DET", "ESPECIFICA", "ESPECIFICA_DET",
                               "FUENTE_FINANCIAMIENTO", "RUBRO"])
    sql = f"""
        SELECT TRIM(ANO_DOC) AS anio, TRIM(NIVEL_GOBIERNO) AS nivel,
               CASE WHEN TRIM(NIVEL_GOBIERNO) = 'R' THEN TRIM(PLIEGO) ELSE LPAD(TRIM(DEPARTAMENTO_EJECUTORA), 2, '0') END AS clave,
               {cols}, {meses}
        FROM read_csv('{ruta}', all_varchar = true, header = true)
        WHERE (TRIM(NIVEL_GOBIERNO) = 'R' AND TRIM(PLIEGO) IN ({pliegos}))
           OR (TRIM(NIVEL_GOBIERNO) = 'M' AND LPAD(TRIM(DEPARTAMENTO_EJECUTORA), 2, '0') IN ({deptos})
               AND EJECUTORA_NOMBRE NOT ILIKE '%mancomunidad%')
        GROUP BY anio, nivel, clave, TIPO_TRANSACCION, GENERICA, SUBGENERICA, SUBGENERICA_DET, ESPECIFICA, ESPECIFICA_DET,
                 FUENTE_FINANCIAMIENTO, RUBRO"""
    with duckdb.connect() as con:
        df = con.execute(sql).df()
    df["anio"] = df["anio"].astype(int)
    df["depto"] = [({v: k for k, v in PLIEGO_GR.items()}[c] if n == "R" else c) for n, c in zip(df["nivel"], df["clave"])]
    df[[f"m{i}" for i in range(1, 13)]] = df[[f"m{i}" for i in range(1, 13)]].fillna(0.0)
    return df


def tabla_ingresos(ag, anio, meses):
    """La base «ingresos» de la página (CLASIFICADOR, CODIGO, CONCEPTO y RECAUDADO por mes), como ingresos_mef.py."""
    ag = ag[ag["anio"] == anio].fillna("")
    mm = [f"m{i}" for i in range(1, 13)]
    partes = []
    codigo = ag["TIPO_TRANSACCION"]
    for i, (clasif, col) in enumerate(NIVELES_CLASIF):
        padre = codigo
        codigo = codigo + "-" + ag[col]
        abre = pd.Series(True, index=ag.index) if i == 0 else padre.isin(ABRIR_INGRESOS)
        x = ag[abre].assign(CLASIFICADOR=clasif, CODIGO=codigo[abre], CONCEPTO=ag.loc[abre, f"{col}_NOMBRE"])
        partes.append(x.groupby(["depto", "nivel", "CLASIFICADOR", "CODIGO"], as_index=False).agg(
            {"CONCEPTO": "first", **{m: "sum" for m in mm}}))
    for clasif, col in (("FUENTE", "FUENTE_FINANCIAMIENTO"), ("RUBRO", "RUBRO")):
        x = ag.assign(CLASIFICADOR=clasif, CODIGO=ag[col], CONCEPTO=ag[f"{col}_NOMBRE"])
        partes.append(x.groupby(["depto", "nivel", "CLASIFICADOR", "CODIGO"], as_index=False).agg(
            {"CONCEPTO": "first", **{m: "sum" for m in mm}}))
    t = pd.concat(partes, ignore_index=True)
    filas = []
    for m in meses:
        x = t[["depto", "nivel", "CLASIFICADOR", "CODIGO", "CONCEPTO", f"m{m}"]].rename(columns={f"m{m}": "RECAUDADO"})
        filas.append(x.assign(_mes=m))
    df = pd.concat(filas, ignore_index=True)
    df["RECAUDADO"] = df["RECAUDADO"].round(2)
    df["AÑO"], df["_anio"], df["_archivo"] = anio, anio, 0
    df["MES"] = [f"{m:02d}: {NOMBRE_MES[m - 1]}" for m in df["_mes"]]
    df["NIVEL_GOBIERNO"], df["_nivel"] = df["nivel"].map(NIVEL_INGRESOS), df["nivel"]
    df["DEPARTAMENTO"], df["_depto"] = df["depto"].map(DEPTO_INGRESOS), df["depto"]
    return df[BASES["ingresos"].columnas + INTERNAS + ["_archivo"]]


# ── proyectos detrás de las variaciones (como Fiscal_Proyectos.ipynb) ─────────
TOP_FUNCIONES, TOP_PROYECTOS = 5, 5
DEPTO_PROYECTOS = {"16": "LORETO", "22": "SAN MARTÍN", "25": "UCAYALI"}
NIVEL_PROYECTOS = {"E": "GOBIERNO NACIONAL", "R": "GOBIERNO REGIONAL", "M": "GOBIERNOS LOCALES"}
MES_CORTO = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Set", "Oct", "Nov", "Dic"]


def agregar_proyectos(csv):
    """Devengado mensual de la genérica 2.6 por departamento (meta), nivel, función y producto/proyecto (tres regiones)."""
    import duckdb
    ruta = str(csv).replace("'", "''")
    meses = ", ".join(f'SUM(TRY_CAST("MONTO_DEVENGADO_{m}" AS DOUBLE)) AS m{i}' for i, m in enumerate(MESES, 1))
    deptos = ", ".join(f"'{d}'" for d in REGIONES)
    sql = f"""
        SELECT TRIM(ANO_EJE) AS anio, LPAD(TRIM(DEPARTAMENTO_META), 2, '0') AS depto, TRIM(NIVEL_GOBIERNO) AS nivel,
               LPAD(TRIM(FUNCION), 2, '0') AS fun, TRIM(PRODUCTO_PROYECTO) AS codigo,
               ANY_VALUE(TRIM(PRODUCTO_PROYECTO_NOMBRE)) AS proyecto, {meses}
        FROM read_csv('{ruta}', all_varchar = true, header = true)
        WHERE CATEGORIA_GASTO = '6' AND TIPO_TRANSACCION = '2' AND GENERICA = '6'
          AND LPAD(TRIM(DEPARTAMENTO_META), 2, '0') IN ({deptos})
        GROUP BY ALL"""
    with duckdb.connect() as con:
        df = con.execute(sql).df()
    df["anio"] = df["anio"].astype(int)
    df[[f"m{i}" for i in range(1, 13)]] = df[[f"m{i}" for i in range(1, 13)]].fillna(0.0)
    return df


def _tops(t):
    """Igual que el notebook (y Principales variaciones): TOP aumentos y TOP caídas, sin los ítems en 0 en ambos
    periodos y sin repetir un ítem en las dos listas."""
    t = t[(t["ANTERIOR"] != 0) | (t["ACTUAL"] != 0)]
    sube = t.nlargest(TOP_FUNCIONES, "VARIACION")
    baja = t.drop(sube.index).nsmallest(TOP_FUNCIONES, "VARIACION")
    return sube, baja


def tabla_proyectos(funcion, proy, anio, mes):
    """La base «inv-proyectos» del mes `mes` de `anio`: por departamento y nivel, las funciones que más explican la
    variación de la inversión contra el mismo mes del año anterior y sus proyectos con mayor devengado.
    funcion: inv-dev-funcion armada (ambos años); proy: agregar_proyectos de ambos años."""
    from proyectos_servidor import filas
    u, u_ant = pd.Timestamp(anio, mes, 1), pd.Timestamp(anio - 1, mes, 1)
    f = funcion[funcion["_mes"] == mes].copy()
    f["cod"] = _codigo(f["FUNCION"]).str.zfill(2).replace({"16": "15"})
    plan = []
    for depto, nombre in DEPTO_PROYECTOS.items():
        for nivel, nnombre in NIVEL_PROYECTOS.items():
            s = f[(f["_depto"] == depto) & (f["_nivel"] == nivel)]
            if s.empty or not {anio - 1, anio} <= set(s["_anio"]):
                continue
            a = s[s["_anio"] == anio - 1].groupby("cod")["DEVENGADO"].sum().rename("ANTERIOR")
            b = s[s["_anio"] == anio].groupby("cod")["DEVENGADO"].sum().rename("ACTUAL")
            t = pd.concat([a, b], axis=1).fillna(0.0)
            t["VARIACION"] = t["ACTUAL"] - t["ANTERIOR"]
            dif = float(t["VARIACION"].sum())
            positivo = dif >= 0
            sube, baja = _tops(t)
            fecha = u if positivo else u_ant
            funciones = []
            for cod, x in (sube if positivo else baja).iterrows():
                cods = ["15", "16"] if cod == "15" else [cod]
                pr = proy[(proy["anio"] == fecha.year) & (proy["depto"] == depto) & (proy["nivel"] == nivel) & proy["fun"].isin(cods)]
                pr = pr.groupby("codigo", as_index=False).agg(proyecto=("proyecto", "first"), d=(f"m{mes}", "sum"))
                pr["d"] = pr["d"].round(0)
                pr = pr[pr["d"] != 0].sort_values("d", ascending=False, kind="stable")   # la Consulta no lista los que no devengaron
                funciones.append({"nombre": "15: TRANSPORTE (incl. 16: Comunicaciones)" if cod == "15" else
                                  f"{cod}: {FUNCIONES_NOMBRE.get(cod, '')}",
                                  "anterior": x["ANTERIOR"], "actual": x["ACTUAL"], "diferencia": x["VARIACION"],
                                  "proyectos": list(pr.head(TOP_PROYECTOS)[["codigo", "proyecto", "d"]].itertuples(index=False, name=None)),
                                  "devengado_funcion": float(pr["d"].sum())})
            plan.append({"cod_depto": depto, "departamento": nombre, "nivel": {"codigo": nivel, "nombre": nnombre},
                         "diferencia": dif, "positivo": positivo, "fecha": fecha, "funciones": funciones})
    df = filas({"u": u, "u_ant": u_ant, "etq_mes": lambda x: f"{MES_CORTO[x.month - 1]}-{x:%y}", "plan": plan})
    if not df.empty:
        df["_archivo"] = 0
    return df


FUNCIONES_NOMBRE = {f"{i:02d}": n for i, n in enumerate([
    "LEGISLATIVA", "RELACIONES EXTERIORES", "PLANEAMIENTO, GESTION Y RESERVA DE CONTINGENCIA", "DEFENSA Y SEGURIDAD NACIONAL",
    "ORDEN PUBLICO Y SEGURIDAD", "JUSTICIA", "TRABAJO", "COMERCIO", "TURISMO", "AGROPECUARIA", "PESCA", "ENERGIA", "MINERIA",
    "INDUSTRIA", "TRANSPORTE", "COMUNICACIONES", "AMBIENTE", "SANEAMIENTO", "VIVIENDA Y DESARROLLO URBANO", "SALUD",
    "CULTURA Y DEPORTE", "EDUCACION", "PROTECCION SOCIAL", "PREVISION SOCIAL", "DEUDA PUBLICA"], start=1)}


# ── comparación con la página ────────────────────────────────────────────────
def _codigo(serie):
    """El código al inicio de una etiqueta («15: TRANSPORTE» -> «15», «160101-301422: MUNI…» -> «160101-301422»)."""
    return serie.astype(str).str.extract(r"^\s*([^:]+?)\s*:")[0].fillna(serie.astype(str)).str.strip()


CLAVES = {  # columnas que identifican una fila en cada tabla (las etiquetas se comparan por su código)
    "inv-dev-funcion": ["FUNCION"], "inv-dev-municipalidad": ["FUNCION", "MUNICIPALIDAD"], "inv-dev-fuente": ["COD_FUENTE"],
    "inv-pim-funcion": ["FUNCION"], "inv-pim-municipalidad": ["FUNCION", "MUNICIPALIDAD"],
    "gasto-dev-generica": ["COD_GENERICA", "DESGLOSE"], "gasto-dev-fuente": ["COD_FUENTE"],
    "ingresos": ["CLASIFICADOR", "CODIGO"], "inv-proyectos": ["FUNCION", "CODIGO"],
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
    if base_id == "inv-proyectos":
        df["_nivel"] = df["NIVEL_GOBIERNO"].map({v: k for k, v in NIVEL_PROYECTOS.items()}).fillna("")
    elif "NIVEL_GOBIERNO" in df.columns:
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
    nombre = {**{b: BASES[b].nombre for b in BASES}, "inv-proyectos": "Proyectos detrás de las variaciones",
              "ingresos": "Ingresos recaudados (GR y GL)"}
    for anio, info in anios_info.items():
        l.append(f"- **{anio}**: archivo del MEF actualizado el {info['fecha'] or 's/f'}; meses comparados: "
                 f"{info['meses'] or 'ninguno'}" + (f"; ingresos: archivo del {info['fecha_ing']}" if info.get("fecha_ing") else ""))
        if info.get("no_cargado"):
            l.append(f"  - ⛔ {info['no_cargado']}")
        if info.get("no_cargado_ing"):
            l.append(f"  - ⛔ {info['no_cargado_ing']}")
    l += ["", f"Diferencia: datos abiertos − página. Se cuentan las claves con más de S/ {TOLERANCIA:.0f} de diferencia (menos es redondeo).", "",
          "| Año | Tabla | Claves | Difieren | Total datos abiertos (mill. S/) | Total página (mill. S/) | Mayor diferencia (S/) |",
          "|---|---|---:|---:|---:|---:|---:|"]
    for anio, r in resumenes:
        if r.get("sin_pagina"):
            l.append(f"| {anio} | {nombre[r['base']]} | {r['claves']:,} | — | {r['total_abiertos'] / 1e6:,.3f} | "
                     "la página no guarda esta tabla para ese año | — |")
            continue
        l.append(f"| {anio} | {nombre[r['base']]} | {r['claves']:,} | {r['difieren']:,} | "
                 f"{r['total_abiertos'] / 1e6:,.3f} | {r['total_pagina'] / 1e6:,.3f} | {r['max_dif']:,.0f} |")
    l += ["", "El detalle de cada diferencia está en el artefacto «datos-abiertos» de la corrida (diferencias.csv)."]
    return "\n".join(l) + "\n"


def archivo_del_mes(fecha_http, hoy=None):
    """¿El MEF ya actualizó el archivo este mes? (cabecera Last-Modified). El archivo mensual se publica alrededor del día
    2: si es de un mes anterior, cargarlo pisaría con cifras viejas lo que la página ya tiene (p. ej. el último mes
    raspado de la Consulta Amigable)."""
    from email.utils import parsedate_to_datetime
    hoy = hoy or date.today()
    try:
        f = parsedate_to_datetime(fecha_http).date()
    except (TypeError, ValueError):
        return False
    return f >= date(hoy.year, hoy.month, 1)


def cuadra_con_la_pagina(base_id, df, anio, meses):
    """Informe de la carga de ingresos y proyectos: en los meses que la página YA tiene, ¿0 diferencias?
    -> (bool, texto). No frena la carga: el MEF ajusta meses pasados con frecuencia."""
    deptos = deptos_de(base_id)
    pag = leer_pagina(base_id, anio, meses, deptos)
    df = df[df["_depto"].isin(deptos)]
    if pag.empty:
        return True, "la página no tenía esos meses"
    comunes = set(pag["_mes"].astype(int))
    r, _ = comparar(base_id, df[df["_mes"].isin(comunes)], pag)
    nuevos = sorted(set(df["_mes"].astype(int)) - comunes)
    texto = f"{r['difieren']} diferencias en los meses que ya tenía" + (f"; meses nuevos: {nuevos}" if nuevos else "")
    return r["difieren"] == 0, texto


def guardar_base(base_id, df):
    from app import db
    df = df[df["_depto"].isin(deptos_de(base_id))].copy()
    return {"filas": db.guardar(base_id, df), "departamentos": sorted(df["_depto"].unique().tolist()),
            "periodos": sorted({f"{a}" if m == 0 else f"{a}-{int(m):02d}" for a, m in zip(df["_anio"], df["_mes"])})}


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
    ap.add_argument("--cargar", action="store_true", help="guarda las tablas del gasto en la base, como una carga normal")
    ap.add_argument("--cargar-ingresos-proyectos", action="store_true",
                    help="guarda también ingresos y proyectos (reemplazan lo que había; las diferencias quedan en el informe)")
    ap.add_argument("--forzar-carga", action="store_true",
                    help="carga aunque el archivo mensual del MEF no se haya actualizado este mes")
    ap.add_argument("--sin-ingresos", action="store_true", help="no arma los ingresos")
    ap.add_argument("--sin-proyectos", action="store_true", help="no arma los proyectos detrás de las variaciones")
    a = ap.parse_args()

    ultimo_cerrado = (hoy.year, hoy.month - 1) if hoy.month > 1 else (hoy.year - 1, 12)
    anios = [int(x) for x in a.anios.split(",") if x.strip()] or [ultimo_cerrado[0], ultimo_cerrado[0] - 1]
    trabajo = Path(a.trabajo)
    salida = Path(a.salida or trabajo)
    salida.mkdir(parents=True, exist_ok=True)
    lista = None if a.csv else recursos()
    resumenes, diferencias, anios_info, cargados = [], [], {}, {}
    proy, funcion, topes = [], [], {}
    controles = []                                        # (tabla, año, cargada, motivo) de ingresos y proyectos
    vigente = {}                                          # año -> ¿su archivo mensual se actualizó este mes?

    def cargar_si_cuadra(base_id, df, anio, meses, al_dia=True):
        if not a.cargar_ingresos_proyectos or not vigente.get(anio, True) or not al_dia:
            return
        # se carga siempre (el MEF ajusta meses pasados con frecuencia); la comparación queda solo como información
        ok, texto = cuadra_con_la_pagina(base_id, df, anio, meses) if not a.sin_comparar else (True, "sin comparar")
        cargados.setdefault(anio, {})[base_id] = guardar_base(base_id, df)
        print(f"   guardado {base_id} {anio}: {cargados[anio][base_id]['filas']:,} filas ({texto})", flush=True)
        controles.append((base_id, anio, ok, texto))
    lista_ing = None if (a.csv or a.sin_ingresos) else recursos(CONJUNTO_INGRESOS)

    def comparar_y_anotar(base_id, df, anio, meses):
        if a.sin_comparar:
            return
        deptos = deptos_de(base_id)
        pag = leer_pagina(base_id, anio, meses, deptos)
        r, d = comparar(base_id, df[df["_depto"].isin(deptos)], pag)
        resumenes.append((anio, r))
        diferencias.append(d)
        print(f"   {base_id:<24} claves {r['claves']:>7,}  difieren {r['difieren']:>6,}  "
              f"total {r['total_abiertos'] / 1e6:>12,.3f} vs {r['total_pagina'] / 1e6:>12,.3f} mill.", flush=True)
    for anio in anios:
        t0 = time.time()
        if a.csv:
            csv, fecha = Path(a.csv), ""
        else:
            url = url_del_anio(anio, lista)
            print(f"{anio}: bajando {url}", flush=True)
            csv, fecha = descargar(url, trabajo / str(anio))
            if "Mensual" in url and not a.forzar_carga:
                vigente[anio] = archivo_del_mes(fecha)
        print(f"{anio}: agregando {csv.name} ({csv.stat().st_size / 2**30:.1f} GB)…", flush=True)
        ag = agregar(csv)
        if not a.sin_proyectos:
            proy.append(agregar_proyectos(csv))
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
        topes[anio] = tope
        funcion.append(armadas["inv-dev-funcion"])
        for base_id in BASES_DA:
            df = armadas[base_id]
            df.to_csv(salida / f"{base_id}_{anio}.csv", index=False, encoding="utf-8-sig")
            comparar_y_anotar(base_id, df, anio, meses)
        if lista_ing is not None:                     # ingresos: archivo de ~6 MB por año (solo se compara)
            try:
                csv_i, fecha_i = descargar(url_del_anio(anio, lista_ing, "Ingreso-Recaudado"), trabajo / f"ing{anio}")
                anios_info[anio]["fecha_ing"] = fecha_i
                ing = tabla_ingresos(agregar_ingresos(csv_i), anio, meses)
                csv_i.unlink()
                ing.to_csv(salida / f"ingresos_{anio}.csv", index=False, encoding="utf-8-sig")
                comparar_y_anotar("ingresos", ing, anio, meses)
                # los ingresos tienen su propio archivo: si el MEF aún no lo actualizó este mes, no pisan lo que hay
                ing_al_dia = a.forzar_carga or archivo_del_mes(fecha_i)
                if a.cargar and a.cargar_ingresos_proyectos and not ing_al_dia:
                    aviso_i = (f"{anio}: ingresos NO se cargaron: su archivo del MEF es del {fecha_i} "
                               "(aún no publica la actualización de este mes); se quedan como estaban")
                    print("   " + aviso_i, flush=True)
                    anios_info[anio]["no_cargado_ing"] = aviso_i
                cargar_si_cuadra("ingresos", ing, anio, meses, ing_al_dia)
            except Exception as e:                      # los ingresos no detienen al gasto
                print(f"   ingresos {anio}: no se pudieron armar ({type(e).__name__}: {e})", flush=True)
        if a.cargar and not vigente.get(anio, True):
            aviso = (f"{anio}: NO se cargó: el archivo del MEF es del {fecha} (aún no publica la actualización de este mes); "
                     "la página se queda como estaba")
            print("   " + aviso, flush=True)
            anios_info[anio]["no_cargado"] = aviso
        elif a.cargar:
            cargados.setdefault(anio, {}).update(cargar(armadas))
    # proyectos: el último mes del año más reciente contra el mismo mes del año anterior (solo se compara)
    if proy and topes:
        anio = max(topes)
        if anio - 1 in topes and topes[anio] and topes[anio - 1] >= topes[anio]:
            try:
                pj = tabla_proyectos(pd.concat(funcion, ignore_index=True), pd.concat(proy, ignore_index=True), anio, topes[anio])
                pj.to_csv(salida / f"inv-proyectos_{anio}-{topes[anio]:02d}.csv", index=False, encoding="utf-8-sig")
                comparar_y_anotar("inv-proyectos", pj, anio, [topes[anio]])
                cargar_si_cuadra("inv-proyectos", pj, anio, [topes[anio]])
            except Exception as e:
                print(f"   proyectos: no se pudieron armar ({type(e).__name__}: {e})", flush=True)
    if resumenes:
        texto = informe(resumenes, anios_info)
        if controles:
            texto += "\n### Carga de ingresos y proyectos\n\n" + "\n".join(
                f"- ✅ cargado: {b} {anio} ({t}{'' if ok else '; reemplazó lo anterior: ver diferencias.csv'})"
                for b, anio, ok, t in controles) + "\n"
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
    # para el workflow: si entró gasto o inversión nuevos, se rearman los Excel de «Archivos» (Fiscal · procesamiento)
    if os.environ.get("GITHUB_OUTPUT"):
        nuevo = any(b in BASES_DA for r in cargados.values() for b in r)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"cargo_gasto={'true' if nuevo else 'false'}\n")


if __name__ == "__main__":
    main()
