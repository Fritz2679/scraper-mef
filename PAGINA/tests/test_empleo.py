"""Empleo: carga del Excel del scraper y cuadro de la síntesis, comparado con lo publicado (Loreto, Cuadro N° 6, junio 2026)."""
import io
import os

import pandas as pd
import pytest
from openpyxl import load_workbook
from sqlalchemy import text

from app import db
from tests.test_api import cliente_http

# Cuadro N° 6 de la síntesis de Loreto (junio 2026): abril 2025, abril 2026 y diciembre 2025
LORETO = {"Agrícola": (3199, 3373, 3829), "Comercio": (10295, 10469, 10338), "Construcción": (3085, 2947, 2996),
          "Manufactura": (2495, 2669, 2696), "Minería": (233, 304, 307), "No precisa": (1461, 1339, 1284),
          "Servicios": (17506, 18577, 18187)}
PUBLICADO = {"Agrícola": (5.4, -11.9), "Comercio": (1.7, 1.3), "Construcción": (-4.5, -1.6), "Manufactura": (7.0, -1.0),
             "Minería": (30.5, -1.0), "Otros": (-8.4, 4.3), "Servicios": (6.1, 2.1), "Total": (3.7, 0.1)}


def excel_scraper():
    filas = []
    for act, (abr25, abr26, dic25) in LORETO.items():
        for (a, m), v in {(2025, 4): abr25, (2026, 4): abr26, (2025, 12): dic25}.items():
            filas.append(dict(AÑO=a, MES=m, REGIÓN="Loreto", ACTIVIDAD_ECONOMICA=act, EMPLEO=v))
        filas.append(dict(AÑO=2026, MES=4, REGIÓN="Perú", ACTIVIDAD_ECONOMICA=act, EMPLEO=1))
    for region in ("Lima Metropolitana", "Lima Provincias"):
        filas.append(dict(AÑO=2026, MES=4, REGIÓN=region, ACTIVIDAD_ECONOMICA="Comercio", EMPLEO=100))
    buf = io.BytesIO()
    pd.DataFrame(filas).to_excel(buf, index=False)
    return buf.getvalue()


@pytest.fixture()
def cliente(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ.get("PRUEBA_DATABASE_URL") or f"sqlite:///{tmp_path / 'empleo.db'}")
    monkeypatch.delenv("APP_CLAVE", raising=False)
    db.reiniciar_motor()
    if db.motor().dialect.name == "postgresql":
        with db.motor().begin() as cx:
            cx.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
        db.reiniciar_motor()
    c = cliente_http()
    r = c.post("/v1/cargas", files=[("archivos", ("Loreto_empleo.xlsx", excel_scraper(), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    yield c
    db.reiniciar_motor()


def test_carga(cliente):
    e = cliente.get("/v1/estado").json()["bases"]["empleo-sectores"]     # los sectores van a su base aparte
    assert e["departamentos"] == ["15", "16"] and e["desde"] == "2025-04" and e["hasta"] == "2026-04"
    avisos = cliente.get("/v1/estado").json()["ultima_carga"]["resumen"]["avisos"]
    assert any("Perú" in a for a in avisos)                      # el total nacional no se guarda


def test_lima_metropolitana_y_provincias_no_se_pisan(cliente):
    d = cliente.get("/v1/descargas?base=empleo-sectores&departamento=15&desde=2026-01&hasta=2026-12&formato=json").json()["empleo-sectores"]["datos"]
    assert sorted(f["REGIÓN"] for f in d) == ["Lima Metropolitana", "Lima Provincias"]


def test_cuadro_igual_al_publicado(cliente):
    c = cliente.get("/v1/cuadros/empleo?departamento=16&periodo=2026-04").json()["cuadros"]
    assert c["periodo"] == "2026-04" and [f["rama"] for f in c["cuadro"]] == list(PUBLICADO)
    for f in c["cuadro"]:
        assert (f["var_mes"], f["var_dic"]) == PUBLICADO[f["rama"]], f["rama"]
    total = c["cuadro"][-1]
    assert (total["mes_anterior"], total["mes"], total["diciembre"]) == (38274, 39678, 39637)
    assert c["grafico"][-1] == {"periodo": "Abr. 2026", "var": 3.7}
    assert c["anexo"][-1]["Agricultura"] == 5.4 and c["anexo"][-1]["Total"] == 3.7
    assert c["niveles"] == [{"periodo": "Abr. 2025", "trabajadores": 38274.0}, {"periodo": "Dic. 2025", "trabajadores": 39637.0},
                            {"periodo": "Abr. 2026", "trabajadores": 39678.0}]


def test_cuadro_por_defecto_y_errores(cliente):
    assert cliente.get("/v1/cuadros/empleo?departamento=16").json()["cuadros"]["periodo"] == "2026-04"
    assert cliente.get("/v1/cuadros/empleo?departamento=16&periodo=2026-09").status_code == 422
    assert cliente.get("/v1/cuadros/empleo?departamento=25").json()["cuadros"] is None


def test_cuadro_en_excel(cliente):
    r = cliente.get("/v1/cuadros/empleo?departamento=16&periodo=2026-04&formato=xlsx")
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Cuadro", "Gráfico", "Trabajadores", "Anexo"]
    ws = wb["Cuadro"]
    assert ws["A1"].value == "LORETO: TRABAJADORES ASALARIADOS PRIVADOS FORMALES"
    assert [c.value for c in ws[4]] == ["Rama de actividad", "Abril 2025", "Abril 2026", "Var. %", "Dic. 2025", "Abr. 2026", "Var. %"]
    assert [c.value for c in ws[12]][:4] == ["Total", 38274, 39678, 3.7]


def test_long_como_el_scraper(cliente):
    r = cliente.get("/v1/descargas/empleo?regiones=Loreto")
    assert 'filename="Loreto_empleo.xlsx"' in r.headers["content-disposition"]
    df = pd.read_excel(io.BytesIO(r.content))
    assert list(df.columns) == ["AÑO", "MES", "REGIÓN", "ACTIVIDAD_ECONOMICA", "EMPLEO"] and len(df) == 21
    assert list(df["ACTIVIDAD_ECONOMICA"].iloc[:3]) == ["Agrícola"] * 3 and list(df["MES"].iloc[:3]) == [4, 12, 4]


def test_long_grupos_y_todas(cliente):
    j = cliente.get("/v1/descargas/empleo?regiones=lima metropolitana,LORETO&formato=json").json()
    assert j["archivo"] == "Lima_Metropolitana_Loreto_empleo.xlsx" and j["filas"] == 22 and j["sin_datos"] == []
    j = cliente.get("/v1/descargas/empleo?regiones=todas&desde=2026-01&formato=json").json()
    assert j["archivo"] == "26_regiones_empleo.xlsx" and j["filas"] == 9 and j["desde"] == j["hasta"] == "2026-04"
    assert "Ucayali" in j["sin_datos"] and "Loreto" not in j["sin_datos"]
    assert cliente.get("/v1/descargas/empleo?regiones=Perú").status_code == 422
    r = cliente.get("/v1/descargas/empleo?regiones=Loreto,San Martin,Ucayali&formato=csv")
    assert "filename*=UTF-8''Loreto_San_Mart%C3%ADn_Ucayali_empleo.csv" in r.headers["content-disposition"]
    cat = cliente.get("/v1/catalogo").json()["empleo"]
    assert len(cat["regiones"]) == 26 and all(set(g) <= set(cat["regiones"]) for g in cat["grupos"].values())


def test_solo_el_total_desde_2025(cliente):
    """El scraper nuevo trae solo «Total» por región: reemplaza los sectores de esos meses y da el total por mes."""
    filas = [dict(AÑO=a, MES=m, REGIÓN=r, ACTIVIDAD_ECONOMICA="Total", EMPLEO=v)
             for r, base in (("Loreto", 40000), ("Ucayali", 20000))
             for (a, m), v in {(2025, 4): base, (2025, 5): base + 100, (2026, 4): base + 1000, (2026, 5): base + 2000}.items()]
    buf = io.BytesIO()
    pd.DataFrame(filas).to_excel(buf, index=False)
    r = cliente.post("/v1/cargas", files=[("archivos", ("2_regiones_empleo.xlsx", buf.getvalue(), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    c = cliente.get("/v1/cuadros/empleo?departamento=16&periodo=2026-05").json()["cuadros"]
    assert not c["por_sectores"] and [f["rama"] for f in c["cuadro"]] == ["Total"] and c["anexo"] == []
    assert c["cuadro"][0]["mes"] == 42000 and c["cuadro"][0]["var_mes"] == 4.7
    assert c["mensual"][3] == {"mes": "Abril", "anterior": 40000.0, "actual": 41000.0, "var": 2.5}
    assert c["mensual"][5] == {"mes": "Junio", "anterior": None, "actual": None, "var": None}
    # diciembre 2025 conserva los sectores que ya estaban (no vino en el archivo nuevo)
    assert c["cuadro"][0]["diciembre"] == 39637
    t = cliente.get("/v1/empleo/totales?desde=2025").json()
    assert t["anios"] == [2025, 2026] and t["ultimo"] == "2026-05"
    lor = next(x for x in t["regiones"] if x["region"] == "Loreto")
    assert lor["valores"]["2026-05"] == 42000 and lor["var"]["2026-04"] == 2.5 and lor["var"]["2025-04"] is None
    assert {x["region"] for x in t["regiones"]} >= {"Loreto", "Ucayali", "Lima Metropolitana"}
    x = cliente.get("/v1/empleo/totales?desde=2025&formato=xlsx")
    ws = load_workbook(io.BytesIO(x.content))["Trabajadores"]
    assert ws["A4"].value == "Región" and ws["B4"].value == "Ene. 2025"
    lg = pd.read_excel(io.BytesIO(cliente.get("/v1/empleo/totales?desde=2025&formato=long").content))
    assert list(lg.columns) == ["AÑO", "MES", "REGIÓN", "EMPLEO", "VAR_%"]
    f = lg[(lg["REGIÓN"] == "Loreto") & (lg["AÑO"] == 2026) & (lg["MES"] == 4)].iloc[0]
    assert (f["EMPLEO"], f["VAR_%"]) == (41000, 2.5)
    assert cliente.get("/v1/empleo/totales?desde=2025&formato=csv").text.lstrip("\ufeff").startswith("AÑO,MES,REGIÓN,EMPLEO,VAR_%\n2026,4,Lima Metropolitana,100,")


def test_sectores_aparte_del_total(cliente):
    """Los sectores viven en «empleo-sectores»: subir el total no los borra y subir sectores no cambia el total."""
    total = pd.DataFrame([dict(AÑO=2026, MES=4, REGIÓN="Loreto", ACTIVIDAD_ECONOMICA="Total", EMPLEO=40000)])
    buf = io.BytesIO(); total.to_excel(buf, index=False)
    cliente.post("/v1/cargas", files=[("archivos", ("Loreto_empleo.xlsx", buf.getvalue(), "application/octet-stream"))])
    c = cliente.get("/v1/cuadros/empleo?departamento=16&periodo=2026-04").json()["cuadros"]
    assert c["por_sectores"] and c["cuadro"][-1]["mes"] == 40000 and c["cuadro"][0]["mes"] == 3373   # Agrícola sigue ahí
    s = cliente.get("/v1/empleo/sectores?desde=2025&actividad=Comercio").json()
    lor = next(x for x in s["regiones"] if x["region"] == "Loreto")
    assert lor["valores"]["2026-04"] == 10469 and lor["var"]["2026-04"] == 1.7
    lg = pd.read_excel(io.BytesIO(cliente.get("/v1/empleo/sectores?desde=2025&formato=long").content))
    assert list(lg.columns) == ["AÑO", "MES", "REGIÓN", "ACTIVIDAD_ECONOMICA", "EMPLEO", "VAR_%"]
    assert set(lg["ACTIVIDAD_ECONOMICA"]) >= {"Agrícola", "Comercio", "No precisa"}
    assert cliente.get("/v1/empleo/sectores?actividad=Pesca").status_code == 422
    assert cliente.get("/v1/empleo/sectores?actividad=Minería&formato=xlsx").status_code == 200
    t = cliente.get("/v1/empleo/sectores?desde=2025&actividad=Todos").json()
    lor = [x for x in t["regiones"] if x["region"] == "Loreto"]
    assert [x["sector"] for x in lor][:2] == ["Agrícola", "Minería"] and next(x for x in lor if x["sector"] == "Comercio")["valores"]["2026-04"] == 10469
    ws = load_workbook(io.BytesIO(cliente.get("/v1/empleo/sectores?desde=2025&actividad=Todos&formato=xlsx").content))["Trabajadores"]
    assert (ws["A4"].value, ws["B4"].value, ws["C4"].value) == ("Región", "Sector", "Ene. 2025")


def _servidor():
    """EMPLEO/automatizacion/empleo_servidor.py, cargado por su ruta (no es un paquete)."""
    import importlib.util
    from pathlib import Path
    ruta = Path(__file__).resolve().parents[2] / "EMPLEO" / "automatizacion" / "empleo_servidor.py"
    spec = importlib.util.spec_from_file_location("empleo_servidor", ruta)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_desde_acepta_anio_o_mes_y_recorta_los_meses_anteriores():
    import argparse
    s = _servidor()
    assert s.periodo_desde("2016") == "2016" and s.periodo_desde(" 2023-07 ") == "2023-07"
    for malo in ("2015", "2015-12", "2023-13", "23-07", "julio"):
        with pytest.raises(argparse.ArgumentTypeError):
            s.periodo_desde(malo)
    df = pd.DataFrame({"AÑO": [2023, 2023, 2023, 2024], "MES": [5, 6, 7, 1], "EMPLEO": [1, 2, 3, 4]})
    assert s.recortar(df, "2023-06")["EMPLEO"].tolist() == [2, 3, 4]
    # el notebook recibe solo el año: filtra por año y el servidor quita los meses anteriores
    assert any(c.count("DESDE_ANIO = 2023") for c in s.celdas("18", "2023-06"))


def test_actualizar_empleo_valida_el_desde(monkeypatch):
    from app.fiscal import mef
    lanzados = []
    monkeypatch.setattr(mef, "configurado", lambda: True)
    monkeypatch.setattr(mef, "lanzar", lambda nombre, inputs: lanzados.append(inputs))
    monkeypatch.delenv("APP_CLAVE", raising=False)
    c = cliente_http()
    for desde in ("", "2016", "2023-07"):
        assert c.post(f"/v1/empleo/actualizar?regiones=TODAS&desde={desde}").status_code == 200, desde
    assert [x["desde"] for x in lanzados] == ["", "2016", "2023-07"]
    for desde in ("2015-12", "2023-13", "2023-7", "abc"):
        assert c.post(f"/v1/empleo/actualizar?regiones=TODAS&desde={desde}").status_code == 422, desde
