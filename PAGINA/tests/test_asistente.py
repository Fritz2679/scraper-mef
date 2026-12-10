"""Asistente por sectores: responde con los cuadros del sector que nombra la pregunta o del de la página abierta."""
from tests import test_empleo, test_exportaciones, test_manufactura, test_pesca_cuadros
from tests.test_hidrocarburos import cliente, csvs, subir  # noqa: F401


def _cargar(c):
    subir(c, csvs())
    for nombre, datos in (("IVFM-LO 2026 TOTAL.xlsx", test_manufactura.ivfm()), ("Loreto_empleo.xlsx", test_empleo.excel_scraper()),
                          ("LOR_PESCA_LONG.xlsx", test_pesca_cuadros.lor()), ("ESTADLO.xlsx", test_exportaciones.estadlo())):
        r = c.post("/v1/cargas", files=[("archivos", (nombre, datos, "application/octet-stream"))])
        assert r.status_code == 200, r.text


def _preguntar(c, q, sector="", departamento="16"):
    r = c.get("/v1/consulta", params={"q": q, "sector": sector, "departamento": departamento})
    assert r.status_code == 200, r.text
    return r.json()


def _texto(j):
    return " ".join("".join(x["t"] for x in p) for p in j["respuesta"]["parrafos"])


def test_cada_sector_responde_con_su_cuadro(cliente):  # noqa: F811
    _cargar(cliente)
    j = _preguntar(cliente, "produccion del lote 95", "hidro")
    assert j["respuesta"]["entendido"]["detalle"] == "Petróleo: Lote 95" and "455.4 miles de barriles" in _texto(j)
    assert j["ir"] == {"departamento": "16", "sector": "hidro", "periodo": "2025-12", "comparar": ""}
    # el sector de la pregunta manda sobre el de la página
    j = _preguntar(cliente, "exportaciones de petroleo", "hidro")
    assert j["respuesta"]["entendido"]["sector"] == "Exportaciones" and "petróleo crudo y derivados" in _texto(j)
    assert "US$ 17.03 millones" in _texto(j)
    j = _preguntar(cliente, "empleo en manufactura")
    assert j["respuesta"]["entendido"]["detalle"] == "Manufactura" and "2,669 trabajadores" in _texto(j)
    j = _preguntar(cliente, "manufactura no primaria", "manu")
    assert j["respuesta"]["entendido"]["detalle"] == "Manufactura no primaria"
    assert _preguntar(cliente, "manufactura", "pesca")["respuesta"]["entendido"]["detalle"] is None      # el total del sector
    # gasto e inversión siguen yendo a la consulta fiscal
    assert _preguntar(cliente, "inversion de loreto", "pesca").get("aviso", "").startswith("Todavía no hay datos del MEF")


def test_mes_variaciones_y_errores(cliente):  # noqa: F811
    _cargar(cliente)
    j = _preguntar(cliente, "boquichco en febrero", "pesca")
    assert j["correcciones"] == [{"escrito": "boquichco", "entendido": "boquichico"}]
    assert j["respuesta"]["entendido"]["periodo"] == "Febrero 2026" and "120.0 t" in _texto(j)
    j = _preguntar(cliente, "principales variaciones del empleo")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Principales variaciones" and "Mayores caídas: Construcción" in t and "No encontré" not in t
    assert "Refinación de petróleo" in _texto(_preguntar(cliente, "variaciones de la manufactura"))
    j = _preguntar(cliente, "cacao", "expo")
    assert "No encontré «cacao»" in _texto(j)
    assert "último mes con datos es agosto 2026" in _preguntar(cliente, "exportaciones en diciembre 2027")["aviso"]
    assert "¿De qué sector?" in _preguntar(cliente, "cuanto fue")["mensaje"]
    assert _preguntar(cliente, "hola", "pesca")["mensaje"].startswith("En pesca puedo darte")
    assert "Lote 95, acumulado del año" in _preguntar(cliente, "", "hidro")["sugerencias"]


def test_invitado_solo_lo_compartido():
    from app import compartir
    assert compartir.permitido({"lor": ["pesca"]}, "GET", "/v1/consulta", {"q": "x"})[0]
    assert not compartir.permitido({"lor": ["hidrologia"]}, "GET", "/v1/consulta", {"q": "x"})[0]
    # cada pregunta se revisa con depto_ok: con pesca de Loreto no se responde hidrocarburos ni la pesca de Ucayali
    assert compartir.depto_ok({"lor": ["pesca"]}, "pesca", "16") and not compartir.depto_ok({"lor": ["pesca"]}, "hidro", "16")
    assert not compartir.depto_ok({"lor": ["pesca"]}, "pesca", "25")


def test_ultimos_meses(cliente):  # noqa: F811
    _cargar(cliente)
    t = _texto(_preguntar(cliente, "lote 95 en los últimos tres meses", "hidro"))
    assert "en los últimos tres meses (Oct. 2025 a Dic. 2025): 1,306.5 miles de barriles" in t
    t = _texto(_preguntar(cliente, "manufactura ultimos 2 meses"))
    assert "en promedio, índice 83.0" in t and "No encontré" not in t          # un índice se promedia, no se suma
    assert "Solo hay datos de 1 de los últimos tres meses" in _texto(_preguntar(cliente, "empleo ultimos 3 meses"))


def test_frases_libres(cliente):  # noqa: F811
    _cargar(cliente)
    j = _preguntar(cliente, "como le fue a la pesca el mes pasado")
    assert j["respuesta"]["entendido"]["periodo"] == "Febrero 2026" and "No encontré" not in _texto(j)
    t = _texto(_preguntar(cliente, "cuantos barriles produjo el lote 95 en el segundo semestre", "hidro"))
    assert "últimos seis meses (Jul. 2025 a Dic. 2025)" in t
    j = _preguntar(cliente, "cuanto se exporto en el primer trimestre")
    assert j["respuesta"]["entendido"]["periodo"] == "Marzo 2026" and _texto(j).startswith("Las exportaciones de Loreto de enero a marzo")
    j = _preguntar(cliente, "cuantos trabajadores habia en abril del 25")
    assert j["respuesta"]["entendido"]["periodo"] == "Abril 2025" and "No encontré" not in _texto(j)
    assert _preguntar(cliente, "como esta la chamba en comercio")["respuesta"]["entendido"]["detalle"] == "Comercio"
    assert _preguntar(cliente, "cuanto se exportó de madera")["respuesta"]["entendido"]["detalle"] == "Maderas y sus manufacturas"
