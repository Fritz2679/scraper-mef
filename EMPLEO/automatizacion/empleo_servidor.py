"""Corre Scraping_MTPE_Empleo_x_Region_Actividad.ipynb sin Colab (GitHub Actions) y carga el Excel en la base del API.

    python EMPLEO/automatizacion/empleo_servidor.py                         # los 26 ámbitos del tablero, sin el total Perú
    python EMPLEO/automatizacion/empleo_servidor.py --regiones LOR,SMN,UCA  # Loreto, San Martín y Ucayali
    python EMPLEO/automatizacion/empleo_servidor.py --regiones "La Libertad,Piura"  # solo esas (las demás no se tocan)
    python EMPLEO/automatizacion/empleo_servidor.py --desde 2016            # todos los años del tablero
    python EMPLEO/automatizacion/empleo_servidor.py --desde 2023-07         # desde julio de 2023

El notebook trae el total de trabajadores de cada región (sin sectores) desde 2025 hasta el último mes publicado.

Cómo lo hace: lee las celdas de código del notebook (el mismo de Colab: si cambia allá, cambia aquí), quita las líneas
«!apt-get»/«!pip», responde la pregunta de regiones (el «input» del selector) y reemplaza la descarga de Colab por una
carpeta de trabajo. Luego sube el Excel con app.carga, como si se subiera en la página. Necesita DATABASE_URL.
"""
import argparse
import ast
import asyncio
import json
import os
import re
import sys
import time
import traceback
import types
from datetime import datetime
from pathlib import Path

AQUI = Path(__file__).resolve().parent
RAIZ = AQUI.parent.parent
NOTEBOOK = AQUI.parent / "Scraping_MTPE_Empleo_x_Region_Actividad.ipynb"
TRABAJO = Path(os.environ.get("EMPLEO_TRABAJO", Path.home() / "empleo_trabajo"))
# números del selector del notebook (REGIONES): 18 Loreto, 24 San Martín, 27 Ucayali; 2-27 = todas menos «Perú»
SELECCION = {"LOR,SMN,UCA": "18,24,27", "TODAS": "2-27"}
# el selector del notebook: 1 Perú y luego los 26 ámbitos en este orden (app.empleo.REGIONES)
AMBITOS = ["Amazonas", "Áncash", "Apurímac", "Arequipa", "Ayacucho", "Cajamarca", "Callao", "Cusco", "Huancavelica",
           "Huánuco", "Ica", "Junín", "La Libertad", "Lambayeque", "Lima Metropolitana", "Lima Provincias", "Loreto",
           "Madre de Dios", "Moquegua", "Pasco", "Piura", "Puno", "San Martín", "Tacna", "Tumbes", "Ucayali"]


def _clave(t):
    import unicodedata
    return re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower())


def seleccion(texto):
    """«TODAS», «LOR,SMN,UCA» o nombres de regiones separados por comas (con o sin tildes) -> números del notebook.
    Solo se reemplazan en la base las regiones raspadas; las demás quedan como están."""
    if texto.strip().upper() in SELECCION:
        return SELECCION[texto.strip().upper()]
    claves = {_clave(r): i for i, r in enumerate(AMBITOS, 2)}
    nums, malas = [], []
    for r in (x for x in texto.split(",") if x.strip()):
        (nums.append(str(claves[_clave(r)])) if _clave(r) in claves else malas.append(r.strip()))
    if malas or not nums:
        raise SystemExit(f"Región no válida: {', '.join(malas) or '(ninguna)'}. Usa TODAS, LOR,SMN,UCA o nombres como «La Libertad,Piura».")
    return ",".join(nums)


def sustituir_colab():
    colab, files = types.ModuleType("google.colab"), types.ModuleType("google.colab.files")
    files.download = lambda *a, **k: None
    colab.files = files
    sys.modules["google.colab"], sys.modules["google.colab.files"] = colab, files


SECTORES = ["Agrícola", "Minería", "Manufactura", "Construcción", "Comercio", "Servicios", "No precisa"]


def celdas(seleccion, desde=None, sectores=False):
    """Las celdas de código del notebook, con la pregunta de regiones respondida y, si se pide, otro DESDE_ANIO."""
    nb = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
    salida, pregunta = [], False
    for c in nb["cells"]:
        if c["cell_type"] != "code":
            continue
        lineas, sigue = [], False
        for linea in "".join(c["source"]).split("\n"):
            if sigue or linea.lstrip().startswith(("!", "%")):     # «!apt-get … \» sigue en la línea de abajo
                sigue = linea.rstrip().endswith("\\")
                continue
            if re.match(r"^entrada\s*=\s*input\(", linea):
                linea, pregunta = f"entrada = {seleccion!r}", True
            if sectores and re.match(r"^ACTIVIDADES\s*=", linea):
                linea = f"ACTIVIDADES = {SECTORES!r}"
            if desde and re.match(r"^DESDE_ANIO\s*=", linea):
                linea = f"DESDE_ANIO = {int(str(desde)[:4])}"
            lineas.append(linea)
        salida.append("\n".join(lineas))
    if not pregunta:
        raise RuntimeError("El notebook ya no pregunta las regiones con «entrada = input(…)»: revisa empleo_servidor.py")
    return salida


def periodo_desde(texto):
    """«2016» o «2023-07» (de 2016-01 en adelante, que es lo que trae el tablero). Error legible si no."""
    t = str(texto).strip()
    m = re.fullmatch(r"(20\d\d)(?:-(0[1-9]|1[0-2]))?", t)
    if not m or t[:4] < "2016":
        raise argparse.ArgumentTypeError(f"«{texto}» no es un año (AAAA) ni un mes (AAAA-MM) desde 2016")
    return t


def recortar(df, desde):
    """Quita las filas anteriores a «AAAA-MM»."""
    a, m = int(desde[:4]), int(desde[5:7])
    return df[(df["AÑO"] > a) | ((df["AÑO"] == a) & (df["MES"] >= m))].reset_index(drop=True)


class Avance:
    """Deja el avance en la tabla «progreso» de la base para la barra de la página: lee los «REGIÓN [i/n]: X» que imprime
    el notebook. Solo en GitHub Actions (GITHUB_RUN_ID) y con base; si falla, el scraper sigue igual."""
    PATRON = re.compile(r"REGIÓN \[(\d+)/(\d+)\]: (.+)")

    def __init__(self, salida):
        self.salida, self.corrida = salida, os.environ.get("GITHUB_RUN_ID")
        self.activo = bool(self.corrida and os.environ.get("DATABASE_URL"))

    def marcar(self, fraccion, texto):
        if not self.activo:
            return
        try:
            sys.path.insert(0, str(RAIZ / "PAGINA"))
            from app import db
            db.guardar_progreso(self.corrida, 1, fraccion, texto)
        except Exception as e:                          # la barra no debe tumbar el scraper
            self.salida.write(f"[avance] no se pudo guardar: {e}\n")
            self.activo = False

    def write(self, texto):
        m = self.PATRON.search(texto)
        if m:
            i, n, region = int(m.group(1)), int(m.group(2)), m.group(3).strip()
            self.marcar((i - 1) / n * 0.97, f"{region} ({i} de {n} regiones)")
        return self.salida.write(texto)

    def flush(self):
        self.salida.flush()

    def __getattr__(self, k):
        return getattr(self.salida, k)


def raspar(seleccion, desde=None, sectores=False):
    TRABAJO.mkdir(parents=True, exist_ok=True)
    for viejo in TRABAJO.glob("*_empleo.xlsx"):
        viejo.unlink()
    os.chdir(TRABAJO)                                   # el notebook guarda el Excel en la carpeta actual
    sustituir_colab()
    g = {"__name__": "__main__", "display": lambda *x, **k: print(*x)}
    avance = Avance(sys.stdout)
    avance.marcar(0.0, "abriendo el tablero del MTPE")
    sys.stdout = avance
    for i, codigo in enumerate(celdas(seleccion, desde, sectores), 1):
        print(f"\n── celda {i} ──", flush=True)
        obj = compile(codigo, f"empleo.ipynb#celda{i}", "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
        resultado = eval(obj, g)                        # una celda con «await» devuelve una corrutina
        if asyncio.iscoroutine(resultado):
            asyncio.run(resultado)
    sys.stdout = avance.salida
    avance.marcar(0.97, "cargando en la base de datos")
    archivos = sorted(TRABAJO.glob("*_empleo.xlsx"))
    if not archivos:
        raise RuntimeError("El scraper no generó el Excel de empleo (ver los mensajes de arriba).")
    return archivos[-1]


def cargar(ruta):
    sys.path.insert(0, str(RAIZ / "PAGINA"))
    from app import carga
    return carga.cargar(f"scraper de empleo en GitHub Actions ({datetime.now():%Y-%m-%d %H:%M})", [(ruta.name, ruta.read_bytes())])


def control_sectores(df):
    """Compara la suma de los 7 sectores con el total de la región guardado en la base (base «empleo»): una diferencia
    grande delata un filtro de actividad que no tomó (la región entera contada como un sector)."""
    sys.path.insert(0, str(RAIZ / "PAGINA"))
    from app import db
    from app.empleo import empleo
    tot = db.leer("empleo", sorted({empleo.depto_de(r) for r in df["REGIÓN"]}), [], "1990-01", "2100-12")
    tot = tot[tot["ACTIVIDAD_ECONOMICA"].str.lower() == "total"].assign(K=lambda d: d["REGIÓN"].map(empleo._clave))
    suma = df.assign(K=df["REGIÓN"].map(empleo._clave)).groupby(["K", "REGIÓN", "AÑO", "MES"], as_index=False)["EMPLEO"].sum()
    m = suma.merge(tot[["K", "AÑO", "MES", "EMPLEO"]].rename(columns={"EMPLEO": "TOTAL"}), on=["K", "AÑO", "MES"], how="left")
    m["DIF_%"] = (m["EMPLEO"] / m["TOTAL"] - 1) * 100
    malos = m[m["TOTAL"].notna() & (m["DIF_%"].abs() > 1)]
    faltan = df.groupby("REGIÓN")["ACTIVIDAD_ECONOMICA"].nunique()
    faltan = faltan[faltan < len(SECTORES)]
    salida = ["", f"**Control suma de sectores = total:** {len(m) - len(malos)} de {len(m)} región-mes cuadran (±1 %)."]
    if len(malos):
        salida.append("Regiones con diferencias (revisar y volver a correr con --regiones): "
                      + ", ".join(f"{r} ({n} meses)" for r, n in malos.groupby("REGIÓN").size().items()))
    if len(faltan):
        salida.append("Regiones con actividades faltantes: " + ", ".join(f"{r} ({n} de 7)" for r, n in faltan.items()))
    print("\n".join(salida))
    return salida


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--regiones", default="TODAS", help="TODAS, LOR,SMN,UCA o nombres separados por comas («La Libertad,Piura»)")
    ap.add_argument("--sectores", action="store_true", help="por actividad económica (7 sectores); se guarda en la base aparte «empleo-sectores»")
    ap.add_argument("--desde", type=periodo_desde, default=None,
                    help="primer año (AAAA) o mes (AAAA-MM) a guardar; por defecto, el DESDE_ANIO del notebook: 2025")
    a = ap.parse_args()
    lineas = [f"## Scraper de empleo (MTPE) · {a.regiones} · {datetime.now():%d/%m/%Y %H:%M}", ""]
    t0, ok = time.time(), True
    try:
        ruta = raspar(seleccion(a.regiones), a.desde, a.sectores)
        if a.sectores:                                  # otro nombre, para no confundirlo con el del total
            ruta = ruta.rename(ruta.with_name(ruta.name.replace("_empleo.xlsx", "_empleo_sectores.xlsx")))
        import pandas as pd
        df = pd.read_excel(ruta)
        if a.desde and len(a.desde) == 7:               # el notebook filtra por año; los meses anteriores se quitan aquí
            df = recortar(df, a.desde)
            df.to_excel(ruta, index=False)
        ultimo = df.assign(P=df["AÑO"] * 100 + df["MES"]).groupby("REGIÓN")["P"].max()
        lineas.append(f"**Raspado: ✅** {len(df):,} filas en {(time.time() - t0) / 60:.1f} min ({ruta.name}).")
        lineas += ["", "| Región | Actividades | Meses | Desde | Último mes |", "|---|---|---|---|---|"]
        for r, p in ultimo.items():
            d = df[df["REGIÓN"] == r].sort_values(["AÑO", "MES"])
            lineas.append(f"| {r} | {d['ACTIVIDAD_ECONOMICA'].nunique()} | {len(d[['AÑO', 'MES']].drop_duplicates())} | "
                          f"{d['AÑO'].iloc[0]}-{d['MES'].iloc[0]:02d} | {p // 100}-{p % 100:02d} |")
        if not os.environ.get("DATABASE_URL"):
            lineas.append("⚠ Falta DATABASE_URL: no se cargó en la base de datos.")
            ok = False
        else:
            r = cargar(ruta)
            x = r["bases"].get("empleo")
            lineas += ["", f"**Carga en la base de datos: {'✅' if x else '❌'}**"
                       + (f" {x['filas']:,} filas · {x['periodos'][0]} a {x['periodos'][-1]}" if x else "")]
            lineas += [f"- {m}" for m in r["avisos"]]
            ok = bool(x)
            if a.sectores:
                x = r["bases"].get("empleo-sectores")
                lineas[-1 - len(r["avisos"])] = (f"**Carga en la base de datos (empleo-sectores): {'✅' if x else '❌'}**"
                                                 + (f" {x['filas']:,} filas · {x['periodos'][0]} a {x['periodos'][-1]}" if x else ""))
                ok = bool(x)
                lineas += control_sectores(df)
    except BaseException as e:
        traceback.print_exc()
        lineas.append(f"**❌ {type(e).__name__}: {str(e)[:500]}**")
        ok = False
    texto = "\n".join(lineas)
    print("\n" + texto)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(texto + "\n")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
