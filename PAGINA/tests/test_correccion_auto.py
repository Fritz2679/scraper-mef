import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "FISCAL" / "automatizacion" / "consulta_amigable"))
import correccion_auto as ca  # noqa: E402


def _bloque(clave, anio, niveles):
    return {"clave": clave, "anio": anio, "niveles": [{"nivel": n, "estado": e, "dif": d} for n, e, d in niveles]}


def test_contraste_solo_revisar_por_encima_del_umbral_y_del_anio():
    contrastes = {
        "16": [_bloque("Funcion", 2026, [("E", "revisar", 5_000.0), ("R", "revisar", 150.0), ("M", "coincide", 0.0)]),
               _bloque("Funcion", 2025, [("E", "revisar", 9_000.0)])],                     # otro año: no
        "22": [_bloque("Generica", 2026, [("M", "mes en curso", -80_000.0), ("R", "revisar", -350.0)])],
        "25": [_bloque("Fuente", 2026, [("E", "sin control", 0.0)])],
    }
    assert ca.casos_contraste(contrastes, 2026, 200) == {("E", "Funcion", "16"), ("R", "Generica", "22")}


def test_registro_separa_base_fiscal_y_detalle_municipal():
    filas = [{"AÑO": "2026", "MES": "3: Marzo", "NIVEL": "R", "BLOQUE": "Generica", "DEPARTAMENTO": "25: UCAYALI", "ERROR": "timeout"},
             {"AÑO": "2026", "MES": "4: Abril", "NIVEL": "M", "BLOQUE": "Funcion", "DEPARTAMENTO": "08: CUSCO", "ERROR": "500"},
             {"AÑO": "2026", "MES": "4: Abril", "NIVEL": "E", "BLOQUE": "Fuente", "DEPARTAMENTO": "16: LORETO", "ERROR": "",
              "AVISO": "no cuadra"},                                                           # aviso: trajo datos
             {"AÑO": "2026", "MES": "ANUAL", "NIVEL": "E", "BLOQUE": "PIM", "DEPARTAMENTO": "16: LORETO", "ERROR": "x"}]
    assert ca.casos_registro(filas, 2026) == ({("R", "Generica", "25")}, {"08"})


def test_plan_dirigida_y_municipal():
    d = ca.plan_dirigida({("R", "Generica", "25"), ("E", "Funcion", "16")}, "2026-01", "2026-11")
    assert (d["niveles"], d["bloques"], d["regiones"]) == ("E,R", "Funcion,Generica", "16,25")
    assert ca.plan_dirigida(set(), "2026-01", "2026-11") is None
    remiendo = {"departamentos": "02,16", "funciones": "15", "desde": "2026-01", "hasta": "2026-11"}
    m = ca.plan_municipal(remiendo, {("16", "13")}, set(), "2026-01", "2026-11")
    assert (m["departamentos"], m["funciones"]) == ("02,16", "13,15")
    m = ca.plan_municipal(None, {("16", "13")}, {"08"}, "2026-01", "2026-11")   # un departamento entero: todas las funciones
    assert (m["departamentos"], m["funciones"]) == ("08,16", "")
    assert ca.plan_municipal(None, set(), set(), "2026-01", "2026-11") is None


def test_armar_con_los_csv_de_la_corrida(tmp_path):
    ctl = tmp_path / "scrapeo-output-tramo2" / "CARPETA DE CONTROL"
    ctl.mkdir(parents=True)
    pd.DataFrame([{"AÑO": 2026, "MES": "9: Setiembre", "NIVEL": "M", "BLOQUE": "Funcion", "DEPARTAMENTO": "22: SAN MARTÍN",
                   "ERROR": "la URL no aplicó el filtro"}]).to_csv(ctl / "LOG Scraper 2026 - JUL-NOV.csv", index=False, encoding="utf-8-sig")
    pd.DataFrame([{"AÑO": 2026, "MES": 10, "COD_DEPTO": "3", "COD_FUNCION": "15", "ERROR": "x"}]).to_csv(
        ctl / "HUECOS Funcion.Municipalidad 2026 - JUL-NOV.csv", index=False, encoding="utf-8-sig")
    plan = ca.armar(200, tmp_path, con_base=False, hoy=date(2026, 12, 17))
    assert plan["anio"] == 2026
    assert {k: plan["dirigida"][k] for k in ("desde", "hasta", "niveles", "bloques", "regiones")} == \
        {"desde": "2026-01", "hasta": "2026-11", "niveles": "M", "bloques": "Funcion", "regiones": "22"}
    assert plan["archivos"] == [{"archivo": "dev-municipalidad", "desde": "2026-01", "hasta": "2026-11", "departamentos": "03",
                                 "funciones": "15"}]
    assert "corrección dirigida" in ca.resumen(plan)


def test_enero_corrige_el_anio_anterior(tmp_path):
    plan = ca.armar(200, tmp_path, con_base=False, hoy=date(2027, 1, 17))
    assert plan["anio"] == 2026 and plan["dirigida"] is None and plan["archivos"] == []
    assert "nada que corregir" in ca.resumen(plan)
