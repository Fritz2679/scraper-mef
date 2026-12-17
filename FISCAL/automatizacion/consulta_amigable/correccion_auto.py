"""Corrección automática después de la corrida mensual del scraper del MEF (.github/workflows/fiscal_corregir.yml).

    python FISCAL/automatizacion/consulta_amigable/correccion_auto.py --umbral 200 --registros carpeta_con_los_CSV --salida plan.json

Arma, sin lanzar nada, el plan de lo que hay que volver a raspar porque quedó fuera de los parámetros, para el año de la
corrida mensual (el del último mes cerrado):
  · Base fiscal de Loreto, San Martín y Ucayali (corrección dirigida de «Fiscal · scraper del MEF»):
      - los niveles de gobierno que en el «Contraste» de la página salen «revisar» frente a lo publicado por el MEF por más
        de `umbral` soles (del año en curso, un faltante sale «mes en curso» y no se toca: es lo devengado en el mes abierto);
      - las consultas que fallaron tras reintentar en la última corrida (CSV «LOG Scraper …» del artefacto).
  · Los tres archivos de los 25 departamentos («Fiscal · archivo del MEF»): lo mismo que el botón «Corregir» de la página
    (controles.remiendo, con el mismo umbral) y, en el detalle por municipalidad, las funciones que quedaron sin bajar
    (CSV «HUECOS …») o los departamentos cuya consulta falló (LOG, Funcion en gobiernos locales).
El flujo lanza las corridas del plan. Necesita DATABASE_URL (sin ella solo usa los CSV de la corrida).
"""
import argparse
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
sys.path.insert(0, str(AQUI.parents[2] / "PAGINA"))

from scraper_servidor import BLOQUES_DIRIGIDA, NIVELES_DIRIGIDA, REGIONES, periodo_por_defecto  # noqa: E402

ARCHIVOS = ["dev-municipalidad", "pim-funcion", "pim-municipalidad"]


def periodo(hoy=None):
    """El año que trae la corrida mensual: de enero al último mes cerrado (en enero, todo el año anterior)."""
    return periodo_por_defecto(hoy)


def _codigo(texto):
    m = re.match(r"^\s*(\d+)", str(texto or ""))
    return m.group(1).zfill(2) if m else ""


def casos_contraste(contrastes, anio, umbral):
    """contrastes: {departamento: salida de controles.contraste (gasto e inversión juntos)} -> {(nivel, bloque, depto)}
    de los niveles que salen «revisar» frente al MEF por más de `umbral` soles en ese año."""
    casos = set()
    for dep, bloques in contrastes.items():
        for b in bloques:
            if b.get("anio") != anio or b.get("clave") not in BLOQUES_DIRIGIDA:
                continue
            for n in b.get("niveles", []):
                if n.get("estado") == "revisar" and abs(n.get("dif") or 0) > umbral and n.get("nivel") in NIVELES_DIRIGIDA:
                    casos.add((n["nivel"], b["clave"], dep))
    return casos


def casos_registro(filas, anio):
    """Filas de los «LOG Scraper …» (consultas con error tras reintentar) -> ({(nivel, bloque, depto)} de la base fiscal de
    las tres regiones, {departamento} del detalle municipal de los otros departamentos). Los avisos de cuadre interno (sin
    columna ERROR) no cuentan: la consulta sí trajo datos."""
    dirigida, municipal = set(), set()
    for f in filas:
        if not str(f.get("ERROR") or "").strip() or str(f.get("AÑO", anio)).strip() not in ("", str(anio)):
            continue
        nivel, bloque, dep = str(f.get("NIVEL", "")).strip(), str(f.get("BLOQUE", "")).strip(), _codigo(f.get("DEPARTAMENTO"))
        if nivel not in NIVELES_DIRIGIDA or bloque not in BLOQUES_DIRIGIDA or not dep:
            continue
        if dep in REGIONES:
            dirigida.add((nivel, bloque, dep))
        elif (bloque, nivel) == ("Funcion", "M"):
            municipal.add(dep)
    return dirigida, municipal


def casos_huecos(filas, anio):
    """Filas de los «HUECOS Funcion.Municipalidad …» -> {(depto, función)} del detalle municipal que quedó sin bajar."""
    return {(_codigo(f.get("COD_DEPTO")), _codigo(f.get("COD_FUNCION"))) for f in filas
            if str(f.get("AÑO", anio)).strip() in ("", str(anio)) and _codigo(f.get("COD_DEPTO")) and _codigo(f.get("COD_FUNCION"))}


def plan_dirigida(casos, desde, hasta):
    """{(nivel, bloque, depto)} -> entradas de la corrección dirigida (niveles x bloques x regiones: cubre todos los casos)."""
    if not casos:
        return None
    orden = lambda vals, validos: ",".join(v for v in validos if v in vals)
    return {"desde": desde, "hasta": hasta, "niveles": orden({c[0] for c in casos}, NIVELES_DIRIGIDA),
            "bloques": orden({c[1] for c in casos}, BLOQUES_DIRIGIDA), "regiones": orden({c[2] for c in casos}, REGIONES),
            "casos": [f"{n} · {b} · {d}" for n, b, d in sorted(casos)]}


def plan_municipal(remiendo, huecos, deptos_enteros, desde, hasta):
    """Une el remiendo del control (controles.remiendo de dev-municipalidad), las funciones sin bajar y los departamentos
    cuya consulta falló entera. Funciones vacías = todas (si algún departamento va entero)."""
    deps, funcs, todas = set(), set(), bool(deptos_enteros)
    if remiendo:
        deps |= set(remiendo["departamentos"].split(","))
        funcs |= {f for f in remiendo["funciones"].split(",") if f}
        todas = todas or not remiendo["funciones"]
    deps |= {d for d, _ in huecos} | set(deptos_enteros)
    funcs |= {f for _, f in huecos}
    if not deps:
        return None
    return {"archivo": "dev-municipalidad", "desde": desde, "hasta": hasta,
            "departamentos": "TODOS" if len(deps) == 25 else ",".join(sorted(deps)),
            "funciones": "" if todas else ",".join(sorted(funcs))}


def leer_registros(carpeta):
    """Los CSV «LOG Scraper …» y «HUECOS …» que haya bajo la carpeta (artefactos de la corrida)."""
    import pandas as pd
    logs, huecos = [], []
    if not carpeta or not Path(carpeta).is_dir():
        return logs, huecos
    for p in sorted(Path(carpeta).rglob("*.csv")):
        if p.name.startswith("LOG Scraper"):
            logs += pd.read_csv(p, encoding="utf-8-sig", dtype=str).fillna("").to_dict("records")
        elif p.name.startswith("HUECOS"):
            huecos += pd.read_csv(p, encoding="utf-8-sig", dtype=str).fillna("").to_dict("records")
    return logs, huecos


def armar(umbral, carpeta=None, con_base=True, hoy=None):
    hoy = hoy or date.today()
    desde, hasta = periodo(hoy)
    anio = int(desde[:4])
    logs, huecos = leer_registros(carpeta)
    dirigida, municipal_log = casos_registro(logs, anio)
    remiendos = {}
    if con_base:
        from app.fiscal import controles
        contrastes = {d: controles.contraste(d, "gasto", hoy) + controles.contraste(d, "inversion", hoy) for d in REGIONES}
        dirigida |= casos_contraste(contrastes, anio, umbral)
        remiendos = {a: controles.remiendo(a, umbral, anio=anio, hoy=hoy) for a in ARCHIVOS}
    archivos = []
    m = plan_municipal(remiendos.get("dev-municipalidad"), casos_huecos(huecos, anio), municipal_log, desde, hasta)
    if m:
        archivos.append(m)
    for a in ("pim-funcion", "pim-municipalidad"):
        r = remiendos.get(a)
        if r:
            archivos.append({"archivo": a, "desde": f"{anio}-01", "hasta": f"{anio}-12",
                             "departamentos": "TODOS" if r["departamentos"].count(",") == 24 else r["departamentos"], "funciones": ""})
    return {"anio": anio, "umbral": umbral, "dirigida": plan_dirigida(dirigida, desde, hasta), "archivos": archivos}


def resumen(plan):
    lineas = [f"## Corrección automática · {plan['anio']} · umbral S/ {plan['umbral']:,.0f}", ""]
    d = plan["dirigida"]
    if d:
        lineas += [f"- **Base fiscal (corrección dirigida):** niveles {d['niveles']} · bloques {d['bloques']} · regiones {d['regiones']} "
                   f"· {d['desde']} a {d['hasta']}", f"  - casos: {', '.join(d['casos'])}"]
    for a in plan["archivos"]:
        lineas.append(f"- **{a['archivo']}:** {a['desde']} a {a['hasta']} · {a['departamentos']}"
                      + (f" · funciones {a['funciones']}" if a["funciones"] else ""))
    if not d and not plan["archivos"]:
        lineas.append("Todo dentro de los parámetros: no hay nada que corregir.")
    return "\n".join(lineas)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--umbral", type=float, default=200.0, help="diferencia con el MEF, en soles, desde la que se corrige")
    ap.add_argument("--registros", default="", help="carpeta con los CSV de la última corrida (LOG Scraper …, HUECOS …)")
    ap.add_argument("--salida", default="", help="dónde dejar el plan en JSON")
    a = ap.parse_args()
    plan = armar(a.umbral, a.registros, con_base=bool(os.environ.get("DATABASE_URL")))
    texto = resumen(plan)
    print(texto)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(texto + "\n")
    if a.salida:
        Path(a.salida).write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
