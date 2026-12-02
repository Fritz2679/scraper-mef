"""Scraper 2.0 (FISCAL/automatizacion/datos_abiertos/datos_abiertos.py): del CSV de datos abiertos del MEF a las tablas de la página, y
la comparación con lo que ya tiene guardado."""
import importlib
import sys
from pathlib import Path

import pandas as pd
import pytest

pytest.importorskip("duckdb")
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "FISCAL" / "automatizacion" / "datos_abiertos"))
da = importlib.import_module("datos_abiertos")

COLUMNAS = ["ANO_EJE", "NIVEL_GOBIERNO", "SEC_EJEC", "EJECUTORA", "EJECUTORA_NOMBRE", "FUNCION", "FUNCION_NOMBRE",
            "DEPARTAMENTO_META", "FUENTE_FINANCIAMIENTO", "FUENTE_FINANCIAMIENTO_NOMBRE", "CATEGORIA_GASTO", "TIPO_TRANSACCION",
            "GENERICA", "GENERICA_NOMBRE", "SUBGENERICA", "MONTO_PIM"] + [f"MONTO_DEVENGADO_{m}" for m in da.MESES]


def fila(nivel, depto, cat, gen, fun, fte, oct_, pim=0, subgen="1", sec="", ubigeo="", nombre=""):
    d = dict.fromkeys(COLUMNAS, "0")
    d.update(ANO_EJE="2026", NIVEL_GOBIERNO=nivel, SEC_EJEC=sec, EJECUTORA=ubigeo, EJECUTORA_NOMBRE=nombre, FUNCION=fun,
             FUNCION_NOMBRE={"15": "TRANSPORTE", "22": "EDUCACION", "03": "PLANEAMIENTO"}[fun], DEPARTAMENTO_META=depto,
             FUENTE_FINANCIAMIENTO=fte, FUENTE_FINANCIAMIENTO_NOMBRE={"1": "RECURSOS ORDINARIOS", "5": "RECURSOS DETERMINADOS"}[fte],
             CATEGORIA_GASTO=cat, TIPO_TRANSACCION="2", GENERICA=gen,
             GENERICA_NOMBRE={"1": "PERSONAL Y OBLIGACIONES SOCIALES", "6": "ADQUISICION DE ACTIVOS NO FINANCIEROS",
                              "8": "SERVICIO DE LA DEUDA PUBLICA"}[gen],
             SUBGENERICA=subgen, MONTO_PIM=str(pim), MONTO_DEVENGADO_OCTUBRE=str(oct_), MONTO_DEVENGADO_SEPTIEMBRE="10")
    return d


@pytest.fixture()
def armadas(tmp_path):
    filas = [
        fila("E", "16", "6", "6", "15", "1", 1000.4, pim=5000),
        fila("E", "16", "5", "1", "22", "1", 200.6),
        fila("R", "16", "6", "6", "22", "5", 300, pim=900),
        fila("M", "16", "6", "6", "15", "5", 70.2, pim=100, sec="301422", ubigeo="160101", nombre="MUNICIPALIDAD PROVINCIAL DE MAYNAS"),
        fila("M", "16", "6", "6", "15", "5", 30.4, pim=50, sec="301425", ubigeo="160104", nombre="MUNICIPALIDAD DISTRITAL DE INDIANA"),
        fila("M", "16", "6", "6", "15", "5", 999, sec="900001", ubigeo="160101", nombre="MANCOMUNIDAD MUNICIPAL DEL AMAZONAS"),
        fila("M", "16", "7", "8", "03", "1", 50, subgen="1"),
        fila("M", "16", "7", "8", "03", "1", 4, subgen="2"),
        fila("M", "16", "7", "8", "03", "1", 1, subgen="3"),
        fila("E", "15", "6", "6", "15", "1", 777),            # Lima: solo entra en el detalle de 25 departamentos y el PIM
    ]
    csv = tmp_path / "2026-Gasto-Devengado-Mensual.csv"
    pd.DataFrame(filas, columns=COLUMNAS).to_csv(csv, index=False)
    ag = da.agregar(csv)
    assert da.ultimo_mes(ag) == 10
    return da.tablas(ag, 2026, [9, 10])


def de(df, **filtro):
    for k, v in filtro.items():
        df = df[df[k] == v]
    return df


def test_tablas_con_las_columnas_y_etiquetas_de_la_pagina(armadas):
    from app.catalogo import BASES
    for base_id, df in armadas.items():
        assert list(df.columns[:len(BASES[base_id].columnas)]) == BASES[base_id].columnas
    f = de(armadas["inv-dev-funcion"], _mes=10, _depto="16")
    assert f.set_index("_nivel")["DEVENGADO"].to_dict() == {"E": 1000.0, "R": 300.0, "M": 100.0}  # GL: 70 + 30, sin la mancomunidad
    e = de(f, _nivel="E").iloc[0]
    assert (e["MES"], e["NIVEL_GOBIERNO"], e["DEPARTAMENTO"], e["ENTIDAD"], e["FUNCION"]) == \
        ("10: Octubre", "E: GOBIERNO NACIONAL", "16: LORETO", "GOBIERNO NACIONAL", "15: TRANSPORTE")
    assert de(f, _nivel="R").iloc[0]["ENTIDAD"] == "GOBIERNO REGIONAL DE LORETO"
    m = de(armadas["inv-dev-municipalidad"], _mes=10)
    assert sorted(m["MUNICIPALIDAD"]) == ["160101-301422: MUNICIPALIDAD PROVINCIAL DE MAYNAS",
                                          "160104-301425: MUNICIPALIDAD DISTRITAL DE INDIANA"]
    g = de(armadas["gasto-dev-generica"], _mes=10, _nivel="M", COD_GENERICA="7-2-8")
    assert g.set_index("DESGLOSE")["DEVENGADO"].to_dict() == {"AMORTIZACIÓN": 50.0, "INTERESES Y COMISIONES": 5.0}
    assert set(g["GENERICA"]) == {"7-28: SERVICIO DE LA DEUDA PUBLICA"}
    # la genérica del gasto total sí incluye a las mancomunidades (la Consulta solo las quita del detalle municipal)
    assert de(armadas["gasto-dev-generica"], _mes=10, _nivel="M", COD_GENERICA="6-2-6")["DEVENGADO"].sum() == 1100.0
    assert de(armadas["gasto-dev-generica"], _mes=10, _nivel="E").set_index("COD_GENERICA")["GENERICA"].to_dict() == \
        {"5-2-1": "5-21: PERSONAL Y OBLIGACIONES SOCIALES", "6-2-6": "6-26: ADQUISICION DE ACTIVOS NO FINANCIEROS"}
    fu = de(armadas["gasto-dev-fuente"], _mes=10, _nivel="E")
    assert fu.set_index("COD_FUENTE")["DEVENGADO"].to_dict() == {1: 1201.0} and set(fu["GENERICA"]) == {"TODAS"}
    assert set(de(armadas["inv-dev-fuente"], _mes=10)["GENERICA"]) == {"6-2-6"}
    p = armadas["inv-pim-funcion"]
    assert de(p, _depto="16").set_index("NIVEL DE GOBIERNO")["PIM"].to_dict() == \
        {"GOBIERNO NACIONAL": 5000.0, "GOBIERNOS REGIONALES": 900.0, "GOBIERNOS LOCALES": 150.0}
    assert "15" in set(p["_depto"]) and "15" not in set(armadas["inv-dev-fuente"]["_depto"])
    assert de(armadas["inv-pim-municipalidad"], _depto="16")["PIM"].sum() == 150.0


def test_comparar_detecta_diferencias_y_tolera_el_redondeo(armadas):
    nuevo = armadas["inv-dev-funcion"]
    pagina = nuevo.copy()
    pagina["FUNCION"] = pagina["FUNCION"].str.title()                    # otra escritura de la misma función
    pagina.loc[pagina["_nivel"] == "R", "DEVENGADO"] += 0.6                # redondeo: no cuenta
    pagina.loc[(pagina["_nivel"] == "E") & (pagina["_mes"] == 10), "DEVENGADO"] += 500
    r, d = da.comparar("inv-dev-funcion", nuevo, pagina)
    assert r["difieren"] == 1 and d.iloc[0]["dif"] == -500 and d.iloc[0]["_nivel"] == "E"
    r, d = da.comparar("inv-dev-funcion", nuevo, pagina.iloc[0:0])        # la página no tiene nada
    assert r["difieren"] == int((nuevo["DEVENGADO"].abs() > 1).sum()) and r["total_pagina"] == 0


def test_url_del_anio_prefiere_la_version_mensual():
    lista = {"2026-Gasto-Devengado-Diario.csv": "d", "2026-Gasto-Devengado-Mensual.csv": "m", "2024-Gasto-Devengado.csv": "c"}
    assert da.url_del_anio(2026, lista) == "m" and da.url_del_anio(2024, lista) == "c"
    with pytest.raises(SystemExit):
        da.url_del_anio(2030, lista)


def test_leer_pagina_y_comparar_lo_mismo_no_da_diferencias(armadas, tmp_path, monkeypatch):
    from app import db
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'prueba.db'}")
    db.reiniciar_motor()
    try:
        for base_id, df in armadas.items():
            db.guardar(base_id, df.copy())
        for base_id, df in armadas.items():
            pagina = da.leer_pagina(base_id, 2026, [9, 10], da.deptos_de(base_id))
            r, d = da.comparar(base_id, df, pagina)
            assert r["difieren"] == 0 and r["claves"] > 0, (base_id, d.head())
        vacia = da.leer_pagina("inv-dev-fuente", 2025, [1], da.REGIONES)
        r, _ = da.comparar("inv-dev-fuente", armadas["inv-dev-fuente"], vacia)
        assert r["total_pagina"] == 0
    finally:
        db.reiniciar_motor()


def test_cargar_guarda_solo_los_departamentos_de_cada_tabla(armadas, tmp_path, monkeypatch):
    from app import db
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'prueba.db'}")
    db.reiniciar_motor()
    try:
        hechos = da.cargar(armadas)
        assert hechos["inv-dev-funcion"]["departamentos"] == ["16"]          # Lima (15) no: la página guarda solo LOR, SMN, UCA
        assert "15" in hechos["inv-pim-funcion"]["departamentos"]            # el PIM sí va para los 25 departamentos
        assert hechos["gasto-dev-generica"]["periodos"] == ["2026-09", "2026-10"]
        r, _ = da.comparar("inv-dev-funcion", armadas["inv-dev-funcion"].query("_depto in @da.REGIONES"),
                           da.leer_pagina("inv-dev-funcion", 2026, [9, 10], da.REGIONES))
        assert r["difieren"] == 0
    finally:
        db.reiniciar_motor()


ING = ["ANO_DOC", "NIVEL_GOBIERNO", "PLIEGO", "EJECUTORA_NOMBRE", "DEPARTAMENTO_EJECUTORA"] + \
      [c + s for c in ["TIPO_TRANSACCION", "GENERICA", "SUBGENERICA", "SUBGENERICA_DET", "ESPECIFICA", "ESPECIFICA_DET",
                       "FUENTE_FINANCIAMIENTO", "RUBRO"] for s in ("", "_NOMBRE")] + [f"MONTO_RECAUDADO_{m}" for m in da.MESES]


def test_ingresos_como_ingresos_mef(tmp_path):
    def f(nivel, pliego, depto, gen, sub, det, esp, espd, oct_, nombre="MUNICIPALIDAD PROVINCIAL DE MAYNAS"):
        d = dict.fromkeys(ING, "0")
        d.update(ANO_DOC="2026", NIVEL_GOBIERNO=nivel, PLIEGO=pliego, EJECUTORA_NOMBRE=nombre, DEPARTAMENTO_EJECUTORA=depto,
                 TIPO_TRANSACCION="1", GENERICA=gen, SUBGENERICA=sub, SUBGENERICA_DET=det, ESPECIFICA=esp, ESPECIFICA_DET=espd,
                 GENERICA_NOMBRE=f"GEN {gen}", SUBGENERICA_NOMBRE="SUB", SUBGENERICA_DET_NOMBRE="DET", ESPECIFICA_NOMBRE="ESP",
                 ESPECIFICA_DET_NOMBRE="CANON PETROLERO", FUENTE_FINANCIAMIENTO="5", FUENTE_FINANCIAMIENTO_NOMBRE="RECURSOS DETERMINADOS",
                 RUBRO="18", RUBRO_NOMBRE="CANON", MONTO_RECAUDADO_OCTUBRE=str(oct_))
        return d
    filas = [f("R", "453", "15", "4", "1", "4", "1", "1", 100.25),     # GR de Loreto (su pliego), aunque la ejecutora esté en Lima
             f("R", "999", "16", "4", "1", "4", "1", "1", 5000),       # otro pliego: no
             f("M", "", "16", "4", "1", "4", "1", "1", 30),
             f("M", "", "16", "1", "1", "1", "1", "1", 7),             # 1-1: no se abre más allá de la genérica
             f("M", "", "16", "4", "1", "4", "1", "1", 999, nombre="MANCOMUNIDAD MUNICIPAL X")]
    csv = tmp_path / "ing.csv"
    pd.DataFrame(filas, columns=ING).to_csv(csv, index=False)
    t = da.tabla_ingresos(da.agregar_ingresos(csv), 2026, [10])
    from app.catalogo import BASES
    assert list(t.columns[:8]) == BASES["ingresos"].columnas
    m = t[t["_nivel"] == "M"].set_index(["CLASIFICADOR", "CODIGO"])["RECAUDADO"].to_dict()
    assert m == {("GENERICA", "1-1"): 7.0, ("GENERICA", "1-4"): 30.0, ("SUBGENERICA", "1-4-1"): 30.0,
                 ("DETALLE_SUBGENERICA", "1-4-1-4"): 30.0, ("ESPECIFICA", "1-4-1-4-1"): 30.0,
                 ("ESPECIFICA_DETALLE", "1-4-1-4-1-1"): 30.0, ("FUENTE", "5"): 37.0, ("RUBRO", "18"): 37.0}
    r = t[t["_nivel"] == "R"]
    assert set(r["DEPARTAMENTO"]) == {"16: LORETO"} and r[r["CLASIFICADOR"] == "GENERICA"]["RECAUDADO"].tolist() == [100.25]
    assert set(t["MES"]) == {"10: Octubre"} and set(t["NIVEL_GOBIERNO"]) == {"R: GOBIERNOS REGIONALES", "M: GOBIERNOS LOCALES"}


def test_proyectos_como_el_notebook():
    def fun(anio, nivel, cod, dev):
        return {"AÑO": anio, "MES": "10: Octubre", "NIVEL_GOBIERNO": "", "DEPARTAMENTO": "16: LORETO", "ENTIDAD": "",
                "FUNCION": f"{cod}: X", "DEVENGADO": dev, "_anio": anio, "_mes": 10, "_depto": "16", "_nivel": nivel}
    funcion = pd.DataFrame([fun(2025, "E", "15", 100), fun(2026, "E", "15", 300), fun(2025, "E", "16", 0), fun(2026, "E", "16", 50),
                            fun(2025, "E", "22", 80), fun(2026, "E", "22", 10)])
    m = {f"m{i}": 0.0 for i in range(1, 13)}
    proy = pd.DataFrame([{"anio": 2026, "depto": "16", "nivel": "E", "fun": "15", "codigo": "2001", "proyecto": "CARRETERA", **m, "m10": 250},
                         {"anio": 2026, "depto": "16", "nivel": "E", "fun": "16", "codigo": "2002", "proyecto": "ANTENA", **m, "m10": 50},
                         {"anio": 2026, "depto": "16", "nivel": "E", "fun": "15", "codigo": "2003", "proyecto": "PUENTE", **m, "m10": 50},
                         {"anio": 2026, "depto": "16", "nivel": "E", "fun": "15", "codigo": "2004", "proyecto": "SIN GASTO", **m}])
    t = da.tabla_proyectos(funcion, proy, 2026, 10)
    assert set(t["NIVEL_GOBIERNO"]) == {"GOBIERNO NACIONAL"} and set(t["MES_CONSULTADO"]) == {"Oct-26"}   # subió: año del informe
    tr = t[t["N_FUNCION"] == 1]
    assert tr["FUNCION"].iloc[0] == "15: TRANSPORTE (incl. 16: Comunicaciones)" and tr["CODIGO"].tolist() == ["2001", "2002", "2003"]
    assert tr["PCT_FUNCION"].tolist() == [71.4, 14.3, 14.3] and tr["DIFERENCIA_FUNCION"].iloc[0] == 250


def test_informe_de_ingresos_y_proyectos_detecta_diferencias(armadas, tmp_path, monkeypatch):
    from app import db
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'prueba.db'}")
    db.reiniciar_motor()
    try:
        df = armadas["inv-dev-fuente"]
        assert da.cuadra_con_la_pagina("inv-dev-fuente", df, 2026, [9, 10])[0]            # la página vacía: sin diferencias
        da.guardar_base("inv-dev-fuente", df[df["_mes"] == 9])
        ok, texto = da.cuadra_con_la_pagina("inv-dev-fuente", df, 2026, [9, 10])
        assert ok and "meses nuevos: [10]" in texto                                       # octubre es nuevo
        otro = df.copy()
        otro.loc[otro["_mes"] == 9, "DEVENGADO"] += 1000
        assert not da.cuadra_con_la_pagina("inv-dev-fuente", otro, 2026, [9, 10])[0]     # septiembre no cuadra: se informa
    finally:
        db.reiniciar_motor()


def test_archivo_del_mes():
    from datetime import date
    hoy = date(2026, 12, 3)
    assert da.archivo_del_mes("Wed, 02 Dec 2026 21:15:48 GMT", hoy)
    assert not da.archivo_del_mes("Mon, 02 Nov 2026 21:15:48 GMT", hoy)       # aún el de noviembre: no se carga
    assert not da.archivo_del_mes("", hoy)
