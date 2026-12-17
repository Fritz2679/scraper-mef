"""Consulta fiscal en palabras sencillas (sin IA): qué entiende de la pregunta y que responda con las cifras de los cuadros."""
import io

import pandas as pd

from app.fiscal import consulta


def test_entiende_la_pregunta():
    q = consulta.entender("¿Cuánto fue la inversión del gobierno regional de San Martín en octubre de 2026 vs 2024?", "16", "gasto")
    assert (q["departamento"], q["sector"], q["nivel"], q["mes"], q["anio"], q["comparar"]) == ("22", "inversion", "R", 10, 2026, 2024)
    q = consulta.entender("gasto en planillas de las municipalidades, acumulado", "25", "inversion")
    assert (q["departamento"], q["sector"], q["nivel"], q["item"], q["vista"]) == ("25", "gasto", "M", ["personal"], "acumulado")
    q = consulta.entender("principales variaciones", "16", "gasto")
    assert (q["sector"], q["tema"]) == ("inversion", "variaciones")
    q = consulta.entender("obras en carreteras de enero a junio", "16", "gasto")
    assert (q["sector"], q["item"], q["mes"], q["vista"]) == ("inversion", ["transporte"], 6, "acumulado")
    assert consulta.entender("inversión vs 2024", "16", "gasto")["comparar"] == 2024
    assert consulta.entender("cómo va el último mes", "16", "gasto")["item"] is None       # palabras sueltas no son funciones


def _texto(r):
    return " ".join(t["t"] for p in r["respuesta"]["parrafos"] for t in p)


def test_responde_con_las_cifras_de_los_cuadros(datos):
    c = datos.get("/v1/cuadros/ejecucion?departamento=16&sector=inversion&periodo=2026-06").json()["cuadros"]
    r = datos.get("/v1/fiscal/consulta", params={"q": "inversión de Loreto en junio de 2026", "departamento": "16"}).json()
    tot = c["niveles"][-1]
    assert f"S/ {tot['mes_a']:,.1f} millones" in _texto(r) and f"S/ {tot['acum_a']:,.1f} millones" in _texto(r)
    assert "avance" in _texto(r) and r["respuesta"]["entendido"]["periodo"] == "Junio 2026"
    assert r["ir"] == {"departamento": "16", "sector": "inversion", "periodo": "2026-06", "comparar": "2025", "nivel": ""}


def test_funcion_nivel_y_sin_datos(datos):
    r = datos.get("/v1/fiscal/consulta", params={"q": "inversión en educación del gobierno regional"}).json()
    assert r["respuesta"]["entendido"]["detalle"] == "Educación" and r["respuesta"]["entendido"]["nivel"] == "Gobiernos Regionales"
    c = datos.get("/v1/cuadros/ejecucion?departamento=16&sector=inversion&nivel=R").json()["cuadros"]
    edu = next(f for f in c["detalle"] if f["nombre"].endswith("EDUCACION"))
    assert f"S/ {edu['mes_a']:,.1f} millones" in _texto(r)
    r = datos.get("/v1/fiscal/consulta", params={"q": "gasto en diciembre de 2026", "departamento": "16"}).json()
    assert r["respuesta"] is None and "último mes con datos es Setiembre 2026" in r["aviso"]
    r = datos.get("/v1/fiscal/consulta", params={"q": "gasto de Loreto 2025", "departamento": "16"}).json()
    assert r["respuesta"]["entendido"]["periodo"] == "Diciembre 2025"           # solo el año: el último mes de ese año
    r = datos.get("/v1/fiscal/consulta", params={"q": "principales variaciones acumulado"}).json()
    assert "Mayores aumentos" in _texto(r) and "Mayores caídas" in _texto(r)
    assert datos.get("/v1/fiscal/consulta").json()["sugerencias"]


def test_invitado_solo_lo_compartido():
    from app import compartir
    assert compartir.permitido({"lor": ["inversion"]}, "GET", "/v1/fiscal/consulta", {"q": "x"})[0]
    assert not compartir.permitido({"lor": ["manu"]}, "GET", "/v1/fiscal/consulta", {"q": "x"})[0]
    # la pregunta puede pedir otra región: el endpoint la revisa con depto_ok
    assert compartir.depto_ok({"lor": ["inversion"]}, "inversion", "16") and not compartir.depto_ok({"lor": ["inversion"]}, "inversion", "22")


def test_errores_de_escritura():
    q = consulta.entender("inverison del gobierno regioal de lorto en octubr de 2026", "25", "gasto")
    assert (q["departamento"], q["sector"], q["nivel"], q["mes"]) == ("16", "inversion", "R", 10)
    assert ("inverison", "inversion") in q["correcciones"] and ("lorto", "loreto") in q["correcciones"]
    q = consulta.entender("gasot en planilas de las municipalidaes", "16", "inversion")
    assert (q["sector"], q["nivel"], q["item"]) == ("gasto", "M", ["personal"])
    assert consulta.entender("prinsipales variasiones", "16", "gasto")["tema"] == "variaciones"
    assert consulta.entender("iversion en trasnporte", "16", "gasto")["item"] == ["transporte"]
    # no se «corrige» lo que no se parece de verdad: «clima» no es Lima
    q = consulta.entender("qué tal el clima", "16", "gasto")
    assert q["correcciones"] == [] and not q["reconocido"]


def test_charla_y_preguntas_que_no_se_entienden(datos):
    assert "Hola" in datos.get("/v1/fiscal/consulta", params={"q": "hola"}).json()["mensaje"]
    assert "Con gusto" in datos.get("/v1/fiscal/consulta", params={"q": "gracias!"}).json()["mensaje"]
    r = datos.get("/v1/fiscal/consulta", params={"q": "saldo de la deuda externa"}).json()
    assert r["respuesta"] is None and r["mensaje"].startswith("No reconocí la pregunta")
    r = datos.get("/v1/fiscal/consulta", params={"q": "inverison de lorto en junio de 2026"}).json()
    assert r["respuesta"]["entendido"]["periodo"] == "Junio 2026"
    assert {"escrito": "lorto", "entendido": "loreto"} in r["correcciones"]


def test_verbos_funciones_y_ultimos_meses(datos):
    # «invirtió» es inversión aunque la página sea la del gasto; «educación» es una función (solo la inversión la tiene)
    q = consulta.entender("Cuanto invirtió Loreto en educación en los últimos tres meses?", "16", "gasto")
    assert (q["sector"], q["item"], q["ultimos"]) == ("inversion", ["educacion"], 3)
    assert consulta.entender("en salud", "16", "gasto")["sector"] == "inversion"
    assert consulta.entender("inversion ultimo semestre", "16", "gasto")["ultimos"] == 6
    j = datos.get("/v1/consulta", params={"q": "Cuanto invirtió Loreto en educación en los últimos tres meses?", "sector": "gasto"}).json()
    t = " ".join("".join(x["t"] for x in p) for p in j["respuesta"]["parrafos"])
    assert j["respuesta"]["entendido"]["detalle"] == "Educación"
    assert "en los últimos tres meses, de julio a setiembre de 2026: S/ 120.0 millones" in t and "Mes a mes: Jul. S/ 40.0 mill." in t
    # si pide gasto en una función, se explica por qué no hay ese detalle
    j = datos.get("/v1/consulta", params={"q": "gasto en salud", "sector": "gasto"}).json()
    assert "«salud» es una función" in " ".join("".join(x["t"] for x in p) for p in j["respuesta"]["parrafos"])


_PROY = {"region": "Loreto", "periodo": "2026-09", "meses": ["2026-09"], "proyectos": [
    {"nivel": "GOBIERNO NACIONAL", "diferencia": 450e6, "consultado": "Set-26", "nota": None, "funciones": [
        {"funcion": "15: TRANSPORTE", "anterior": 100e6, "actual": 550e6, "diferencia": 450e6, "nota": None,
         "proyectos": [{"codigo": "2001621", "proyecto": "CARRETERA IQUITOS-NAUTA", "devengado": 300e6, "pct": 54.5}]}]},
    {"nivel": "GOBIERNO REGIONAL", "diferencia": -90e6, "consultado": "Set-25", "nota": None, "funciones": [
        {"funcion": "22: EDUCACION", "anterior": 150e6, "actual": 60e6, "diferencia": -90e6, "nota": None,
         "proyectos": [{"codigo": "111", "proyecto": "COLEGIO X", "devengado": 50e6, "pct": 33.0}]}]},
    {"nivel": "GOBIERNOS LOCALES", "diferencia": 45e6, "consultado": "Set-26", "nota": "Sin funciones", "funciones": []}]}


def test_proyectos_que_explican_la_variacion(datos, monkeypatch):
    from app import main
    monkeypatch.setattr(main, "proyectos", lambda d, p: _PROY)
    txt = lambda j: " ".join("".join(x["t"] for x in p) for p in j["respuesta"]["parrafos"])
    # la pregunta del usuario, con «pryecto» mal escrito a propósito
    j = datos.get("/v1/consulta", params={"q": "Cual es el pryecto que explica la mayor variacion en la inversión?", "sector": "inversion"}).json()
    assert j["correcciones"] == [{"escrito": "pryecto", "entendido": "proyecto"}] and j["ir"]["pestana"] == "Proyectos"
    assert "La mayor variación la explica la función Transporte y Comunicaciones (Gobierno Nacional): +S/ 450.0 mill." in txt(j)
    # cada proyecto es un renglón de una lista numerada, con el nombre legible
    fila = next(p for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ol")
    assert "".join(x["t"] for x in fila) == "Carretera Iquitos-Nauta — S/ 300.0 mill. (54.5 % de la función · cód. 2001621)"
    j = datos.get("/v1/consulta", params={"q": "que obras explican la caida", "sector": "gasto"}).json()
    assert "La mayor caída la explica la función Educación (Gobierno Regional)" in txt(j)
    j = datos.get("/v1/consulta", params={"q": "proyectos de los gobiernos locales"}).json()
    assert "No hay funciones con proyectos consultados" in txt(j)


def test_cada_nivel_de_gobierno(datos):
    # «¿Cuánto varió cada nivel de gobierno?»: nacional, regional y local, cada uno con su variación y su peso
    for q in ["Cuanto varió cada nivel de gobierno?", "inversion por nivel de gobierno", "cuanto invirtio cada gobierno"]:
        assert consulta.entender(q, "16", "inversion")["tema"] == "niveles", q
    assert consulta.entender("inversion del gobierno nacional", "16", "inversion")["tema"] is None
    j = datos.get("/v1/consulta", params={"q": "Cuanto varió cada nivel de gobierno?", "sector": "inversion"}).json()
    assert j["respuesta"]["entendido"]["tema"] == "Por nivel de gobierno"
    items = [p for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ul"]
    assert [p[0]["t"] for p in items[:3]] == ["Gobierno Nacional", "Gobiernos Regionales", "Gobiernos Locales"]
    assert len(items) == 6 and all("% del total" in p[-1]["t"] for p in items)       # el mes y el acumulado
    j = datos.get("/v1/consulta", params={"q": "inversion por nivel de gobierno en lo que va del año", "sector": "inversion"}).json()
    assert len([p for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ul"]) == 3   # solo el acumulado


def test_cada_nivel_en_cada_anio(datos):
    # la pregunta del usuario: el peso de cada nivel de gobierno, año por año
    q = "Cuanto representa la inversión de cada nivel de gobierno como porcentaje del total de la inversión en cada año?"
    p = consulta.entender(q, "16", "inversion")
    assert p["tema"] == "niveles" and p["por_anio"]
    j = datos.get("/v1/consulta", params={"q": q, "sector": "inversion"}).json()
    assert j["respuesta"]["entendido"]["tema"] == "Por nivel y año"
    items = [p for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ul"]
    assert len(items) >= 1 and all("G.N." in p[2]["t"] and "G.R." in p[2]["t"] and "G.L." in p[2]["t"] for p in items)
    # cada año suma 100 %
    import re as _re
    for p in items:
        assert abs(sum(float(x) for x in _re.findall(r"([\d.]+) %", p[2]["t"])) - 100) < 0.3
    # sin niveles: el total de cada año
    j = datos.get("/v1/consulta", params={"q": "inversion por año", "sector": "inversion"}).json()
    assert j["respuesta"]["entendido"]["tema"] == "Por año"
    # «los últimos tres meses» siguen siendo meses
    assert consulta.entender("inversion de los ultimos tres meses", "16", "inversion")["ultimos"] == 3
    assert consulta.entender("inversion de los ultimos tres años", "16", "inversion")["ultimos_anios"] == 3


def test_que_region_y_que_mes_en_inversion_y_gasto(datos):
    """«¿Qué región invierte más?» compara Loreto y Ucayali (la mitad de los montos, el mismo IPC); «¿en qué mes…?», los meses."""
    from tests.test_api import _csv, zip_de
    from tests.test_ejecucion import scraper

    uca = {}
    for k, v in scraper().items():
        df = pd.read_csv(io.BytesIO(v), encoding="utf-8-sig")
        df["DEPARTAMENTO"] = "25: UCAYALI"
        for col in ("DEVENGADO", "PIM"):
            if col in df:
                df[col] = df[col] / 2
        uca[k.replace(" - LOR - SMN - UCA", " - UCA")] = _csv(df)
    r = datos.post("/v1/cargas", files=[("archivos", ("output_uca.zip", zip_de(uca), "application/zip"))])
    assert r.status_code == 200, r.text
    texto = lambda q, s="inversion": " ".join("".join(x["t"] for x in p) for p in datos.get("/v1/consulta", params={"q": q, "sector": s}).json()["respuesta"]["parrafos"])
    j = datos.get("/v1/consulta", params={"q": "que region invierte mas", "sector": "inversion"}).json()
    assert j["respuesta"]["entendido"]["tema"] == "Por región"
    assert [p[0]["t"] for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ol"] == ["Loreto", "Ucayali"]
    t = texto("que region invierte mas")
    assert t.startswith("La región con más inversión pública en setiembre de 2026: Loreto") and "66.7 % de lo que suman las dos regiones" in t, t
    assert texto("que region gasta menos", "gasto").startswith("La región con menos gasto corriente no financiero en setiembre de 2026: Ucayali")
    assert "de enero a setiembre de 2026" in texto("que region invirtio mas en educacion en lo que va del año")
    assert texto("en que region crecio mas la inversion").startswith("La región donde la inversión pública creció más")
    # el mes: todos los meses del ejemplo tienen el mismo monto
    j = datos.get("/v1/consulta", params={"q": "en que mes se invirtio mas", "sector": "inversion"}).json()
    assert j["respuesta"]["entendido"]["tema"] == "Por mes" and "mismo monto" in texto("en que mes se invirtio mas")
    # sin preguntar por regiones o meses, igual que antes
    assert datos.get("/v1/consulta", params={"q": "inversion de loreto", "sector": "inversion"}).json()["respuesta"]["entendido"]["tema"] is None


def test_ultimos_meses_por_nivel_de_gobierno(datos):
    """«¿Cuánto gastó Loreto en los últimos tres meses, en total y por nivel de gobierno?»: la suma de esos meses, no el
    último mes ni el acumulado del año."""
    j = datos.get("/v1/consulta", params={"q": "cuanto gastó loreto en los ultimos tres meses, en total y por nivel de gobierno",
                                          "sector": "gasto", "departamento": "16"}).json()
    r = j["respuesta"]
    assert r["entendido"]["tema"] == "Por nivel de gobierno" and r["entendido"]["periodo"] == "Jul.-Set. 2026"
    t = " ".join("".join(x["t"] for x in p) for p in r["parrafos"])
    assert "en los últimos tres meses, de julio a setiembre de 2026" in t and "En total sumó S/ 252.0 millones" in t
    niveles = [p for p in r["parrafos"] if p[0].get("li") == "ul"]
    assert [p[0]["t"] for p in niveles] == ["Gobierno Nacional", "Gobiernos Regionales", "Gobiernos Locales"]
    assert [p[2]["t"] for p in niveles] == ["S/ 51.0 millones", "S/ 84.0 millones", "S/ 117.0 millones"]      # suman el total
    assert "Total mes a mes: Jul. S/ 84.0 mill.; Ago. S/ 84.0 mill.; Set. S/ 84.0 mill." in t
    assert "De enero a" not in t                                                       # no el acumulado del año


def _q(datos, q, sector="gasto"):
    r = datos.get("/v1/consulta", params={"q": q, "sector": sector, "departamento": "16"}).json()["respuesta"]
    return r, " ".join("".join(x["t"] for x in p) for p in r["parrafos"]), [p for p in r["parrafos"] if p[0].get("li") == "ul"]


def test_tramos_de_meses_y_comparaciones(datos):
    """Simulaciones de preguntas por tramos de meses (los datos de prueba llegan a setiembre de 2026)."""
    # «de julio a setiembre», «entre agosto y setiembre»: la suma del tramo, no el acumulado del año
    r, t, _ = _q(datos, "cuanto se gastó de julio a setiembre")
    assert r["entendido"]["periodo"] == "Jul.-Set. 2026" and "de julio a setiembre de 2026: S/ 252.0 millones" in t
    r, t, _ = _q(datos, "gasto entre agosto y setiembre de 2026")
    assert r["entendido"]["periodo"] == "Ago.-Set. 2026" and "S/ 168.0 millones" in t
    # un tramo que no llega al último mes con datos no son «los últimos»
    r, t, niv = _q(datos, "gasto del segundo trimestre de 2026 por nivel de gobierno")
    assert "de abril a junio de 2026 (tres meses)" in t and "últimos" not in t and len(niv) == 3
    # «de enero a setiembre» sigue siendo el acumulado
    r, t, _ = _q(datos, "gasto de enero a setiembre por nivel")
    assert "de enero a setiembre de 2026, frente al mismo periodo de 2025" in t
    # un tramo que cruza de año; noviembre y diciembre de 2025 no tienen con qué compararse (no hay 2024)
    r, t, _ = _q(datos, "gasto de noviembre de 2025 a febrero de 2026")
    assert r["entendido"]["periodo"] == "Nov. 2025-Feb. 2026" and "S/ 318.0 millones; no se puede comparar" in t
    r, t, _ = _q(datos, "gasto de los ultimos tres meses comparado con 2024")
    assert "no se puede comparar con los mismos meses de 2024" in t


def test_partidas_y_avance_por_nivel(datos):
    r, t, niv = _q(datos, "bienes y servicios por nivel de gobierno")
    assert r["entendido"]["detalle"] == "Bienes y servicios" and [p[0]["t"] for p in niv] == ["Gobierno Nacional", "Gobiernos Regionales", "Gobiernos Locales"]
    assert "Gobierno Nacional — S/ 6.0 millones en setiembre" in t and "S/ 54.0 millones en el acumulado" in t
    r, t, niv = _q(datos, "inversion en transporte por nivel de gobierno", "inversion")
    assert "Gobiernos Regionales — sin datos de esa partida" in t                    # el regional invierte en educación
    r, t, niv = _q(datos, "avance del pim por nivel de gobierno", "inversion")
    assert "Avance del PIM de 2026 a setiembre, por nivel de gobierno (ritmo parejo: 75.0 %). En total, 55.0 %" in t
    assert len(niv) == 3 and all("de un PIM de S/" in "".join(x["t"] for x in p) for p in niv)
