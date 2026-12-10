"""Consulta fiscal en palabras sencillas (sin IA): qué entiende de la pregunta y que responda con las cifras de los cuadros."""
from app.fiscal import consulta
from tests.test_ejecucion import datos  # noqa: F401  (Loreto con gasto, inversión, PIM e IPC: 2025-01 a 2026-09)
from tests.test_hidrocarburos import cliente  # noqa: F401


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


def test_responde_con_las_cifras_de_los_cuadros(datos):  # noqa: F811
    c = datos.get("/v1/cuadros/ejecucion?departamento=16&sector=inversion&periodo=2026-06").json()["cuadros"]
    r = datos.get("/v1/fiscal/consulta", params={"q": "inversión de Loreto en junio de 2026", "departamento": "16"}).json()
    tot = c["niveles"][-1]
    assert f"S/ {tot['mes_a']:,.1f} millones" in _texto(r) and f"S/ {tot['acum_a']:,.1f} millones" in _texto(r)
    assert "avance" in _texto(r) and r["respuesta"]["entendido"]["periodo"] == "Junio 2026"
    assert r["ir"] == {"departamento": "16", "sector": "inversion", "periodo": "2026-06", "comparar": "2025", "nivel": ""}


def test_funcion_nivel_y_sin_datos(datos):  # noqa: F811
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
    assert not compartir.permitido({"lor": ["pesca"]}, "GET", "/v1/fiscal/consulta", {"q": "x"})[0]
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


def test_charla_y_preguntas_que_no_se_entienden(datos):  # noqa: F811
    assert "Hola" in datos.get("/v1/fiscal/consulta", params={"q": "hola"}).json()["mensaje"]
    assert "Con gusto" in datos.get("/v1/fiscal/consulta", params={"q": "gracias!"}).json()["mensaje"]
    r = datos.get("/v1/fiscal/consulta", params={"q": "saldo de la deuda externa"}).json()
    assert r["respuesta"] is None and r["mensaje"].startswith("No reconocí la pregunta")
    r = datos.get("/v1/fiscal/consulta", params={"q": "inverison de lorto en junio de 2026"}).json()
    assert r["respuesta"]["entendido"]["periodo"] == "Junio 2026"
    assert {"escrito": "lorto", "entendido": "loreto"} in r["correcciones"]


def test_verbos_funciones_y_ultimos_meses(datos):  # noqa: F811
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
