"""Informe de ejecución de un departamento en Excel: lo que se entrega cada semana a los suscriptores.

    python -m app.informe --departamento 16                          # inversión de Loreto, último mes con datos
    python -m app.informe --departamento 22 --sector gasto --salida informes
    python -m app.informe --departamento 25 --periodo 2026-09 --comparar 2025

Lee la base (DATABASE_URL) y arma el mismo Excel que el API en /v1/cuadros/ejecucion?formato=xlsx.
"""
import argparse
import re
import sys
from pathlib import Path

from . import db
from .catalogo import DEPARTAMENTOS, NIVELES
from .fiscal import ejecucion, ipc


def generar(departamento, sector="inversion", periodo=None, comparar=None, nivel=None):
    """-> (nombre del archivo, bytes del Excel), o None si la base aún no tiene datos de ese sector y departamento."""
    if departamento not in DEPARTAMENTOS:
        raise ValueError(f"Departamento no válido: {departamento}.")
    if sector not in ("gasto", "inversion"):
        raise ValueError("El sector es «gasto» o «inversion».")
    if periodo and not re.match(r"^\d{4}-(0[1-9]|1[0-2])$", periodo):
        raise ValueError(f"Periodo no válido: {periodo!r} (formato AAAA-MM).")
    region = DEPARTAMENTOS[departamento].title().replace(" De ", " de ")
    niveles = list(NIVELES.values())
    ipc.refrescar()
    if sector == "gasto":
        panel, pim = ejecucion.panel_gasto(db.leer("gasto-dev-generica", [departamento], niveles, "1990-01", "2100-12")), None
    else:
        panel = ejecucion.panel_inversion(db.leer("inv-dev-funcion", [departamento], niveles, "1990-01", "2100-12"))
        pim = ejecucion.panel_pim(db.leer("inv-pim-funcion", [departamento], niveles, "1990-01", "2100-12"))
    c = ejecucion.cuadros(sector, panel, pim, ipc.serie(), periodo or None, str(comparar) if comparar else None, nivel or None)
    if c is None:
        return None
    variaciones = None
    if sector == "inversion":
        muni = ejecucion.panel_municipalidad(db.leer("inv-dev-municipalidad", [departamento], [], "1990-01", "2100-12"))
        variaciones = ejecucion.variaciones(panel, muni, c["periodo"], str(c["comparar"]))
    nombre = f"{'Gasto corriente' if sector == 'gasto' else 'Inversión pública'} {region} {c['periodo']} vs {c['comparar']}.xlsx"
    return nombre, ejecucion.excel(region, c, variaciones)


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--departamento", required=True, help="código de dos dígitos (16 Loreto, 22 San Martín, 25 Ucayali, …)")
    a.add_argument("--sector", default="inversion", choices=["inversion", "gasto"])
    a.add_argument("--periodo", help="AAAA-MM (por defecto, el último mes con datos)")
    a.add_argument("--comparar", type=int, help="año contra el que se compara (por defecto, el anterior)")
    a.add_argument("--nivel", choices=["E", "R", "M"], help="solo un nivel de gobierno")
    a.add_argument("--salida", default=".", help="carpeta donde se guarda el Excel")
    args = a.parse_args(argv)
    try:
        r = generar(args.departamento, args.sector, args.periodo, args.comparar, args.nivel)
    except ValueError as e:
        sys.exit(str(e))
    if r is None:
        sys.exit("Todavía no hay datos de ese sector y departamento en la base.")
    nombre, contenido = r
    destino = Path(args.salida)
    destino.mkdir(parents=True, exist_ok=True)
    (destino / nombre).write_bytes(contenido)
    print(destino / nombre)


if __name__ == "__main__":
    main()
