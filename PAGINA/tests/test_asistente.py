"""Asistente por sectores: responde con los cuadros del sector que nombra la pregunta o del de la página abierta."""
from tests import test_empleo, test_manufactura, test_pesca_cuadros


def _cargar(c):
    for nombre, datos in (("IVFM-LO 2026 TOTAL.xlsx", test_manufactura.ivfm()), ("Loreto_empleo.xlsx", test_empleo.excel_scraper()),
                          ("LOR_PESCA_LONG.xlsx", test_pesca_cuadros.lor())):
        r = c.post("/v1/cargas", files=[("archivos", (nombre, datos, "application/octet-stream"))])
        assert r.status_code == 200, r.text


def _preguntar(c, q, sector="", departamento="16"):
    r = c.get("/v1/consulta", params={"q": q, "sector": sector, "departamento": departamento})
    assert r.status_code == 200, r.text
    return r.json()


def _texto(j):
    return " ".join("".join(x["t"] for x in p) for p in j["respuesta"]["parrafos"])


def test_cada_sector_responde_con_su_cuadro(cliente):
    _cargar(cliente)
    # el sector de la pregunta manda sobre el de la página
    j = _preguntar(cliente, "empleo en manufactura", "pesca")
    assert j["respuesta"]["entendido"]["sector"] == "Empleo" and j["respuesta"]["entendido"]["detalle"] == "Manufactura"
    assert "2,669 trabajadores" in _texto(j)
    j = _preguntar(cliente, "manufactura no primaria", "manu")
    assert j["respuesta"]["entendido"]["detalle"] == "Manufactura no primaria"
    assert _preguntar(cliente, "manufactura", "pesca")["respuesta"]["entendido"]["detalle"] is None      # el total del sector
    # gasto e inversión siguen yendo a la consulta fiscal
    assert _preguntar(cliente, "inversion de loreto", "pesca").get("aviso", "").startswith("Todavía no hay datos del MEF")


def test_mes_variaciones_y_errores(cliente):
    _cargar(cliente)
    j = _preguntar(cliente, "boquichco en febrero", "pesca")
    assert j["correcciones"] == [{"escrito": "boquichco", "entendido": "boquichico"}]
    assert j["respuesta"]["entendido"]["periodo"] == "Febrero 2026" and "120.0 t" in _texto(j)
    j = _preguntar(cliente, "principales variaciones del empleo")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Principales variaciones" and "Mayores caídas: Construcción" in t and "No encontré" not in t
    assert "Refinación de petróleo" in _texto(_preguntar(cliente, "variaciones de la manufactura"))
    assert "No encontré «cacao»" in _texto(_preguntar(cliente, "cacao", "pesca"))
    assert "último mes con datos es marzo 2026" in _preguntar(cliente, "pesca en diciembre 2027")["aviso"]
    assert "¿De qué sector?" in _preguntar(cliente, "cuanto fue")["mensaje"]
    assert _preguntar(cliente, "hola", "pesca")["mensaje"].startswith("En pesca puedo darte")
    assert "Desembarque total, acumulado" in _preguntar(cliente, "", "pesca")["sugerencias"]


def test_invitado_solo_lo_compartido():
    from app import compartir
    assert compartir.permitido({"lor": ["pesca"]}, "GET", "/v1/consulta", {"q": "x"})[0]
    assert not compartir.permitido({"lor": ["hidrologia"]}, "GET", "/v1/consulta", {"q": "x"})[0]
    # cada pregunta se revisa con depto_ok: con pesca de Loreto no se responde manufactura ni la pesca de Ucayali
    assert compartir.depto_ok({"lor": ["pesca"]}, "pesca", "16") and not compartir.depto_ok({"lor": ["pesca"]}, "manu", "16")
    assert not compartir.depto_ok({"lor": ["pesca"]}, "pesca", "25")


def test_ultimos_meses(cliente):
    _cargar(cliente)
    t = _texto(_preguntar(cliente, "manufactura ultimos 2 meses"))
    assert "en promedio, índice 83.0" in t and "No encontré" not in t          # un índice se promedia, no se suma
    assert "Solo hay datos de 1 de los últimos tres meses" in _texto(_preguntar(cliente, "empleo ultimos 3 meses"))


def test_frases_libres(cliente):
    _cargar(cliente)
    j = _preguntar(cliente, "como le fue a la pesca el mes pasado")
    assert j["respuesta"]["entendido"]["periodo"] == "Febrero 2026" and "No encontré" not in _texto(j)
    j = _preguntar(cliente, "cuantos trabajadores habia en abril del 25")
    assert j["respuesta"]["entendido"]["periodo"] == "Abril 2025" and "No encontré" not in _texto(j)
    assert _preguntar(cliente, "como esta la chamba en comercio")["respuesta"]["entendido"]["detalle"] == "Comercio"


def test_lo_que_mas_pesa_en_otros_sectores(cliente):
    _cargar(cliente)
    t = _texto(_preguntar(cliente, "cual es la especie mas pescada", "pesca"))
    assert t.startswith("La especie más desembarcada de Loreto") and "Estado" not in t
    t = _texto(_preguntar(cliente, "en que rama hay mas empleo", "empleo"))
    assert t.startswith("La rama con más trabajadores de Loreto")
    assert "con menos trabajadores" in _texto(_preguntar(cliente, "que rama genera menos empleo", "empleo"))
    # en manufactura el índice no compara tamaños: lo explica y da lo que más creció
    t = _texto(_preguntar(cliente, "que rama produce mas", "manu"))
    assert "no dice cuál produce más" in t and "Mayores aumentos" in t
    # la participación de una rama en el total
    assert "Representa el " in _texto(_preguntar(cliente, "cuantos trabajadores hay en comercio", "empleo"))


def test_que_region_y_que_mes(cliente):
    """Solo si se pregunta: «¿qué región pesca más?» compara las regiones; «¿en qué mes…?», los meses."""
    _cargar(cliente)
    for nombre, datos in (("SMN_PESCA_LONG.xlsx", test_pesca_cuadros.smn()), ("UCA_PESCA_LONG.xlsx", test_pesca_cuadros.uca())):
        r = cliente.post("/v1/cargas", files=[("archivos", (nombre, datos, "application/octet-stream"))])
        assert r.status_code == 200, r.text
    j = _preguntar(cliente, "que region pesca mas", "pesca")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Por región"
    assert t.startswith("La región con más producción pesquera en marzo de 2026: Loreto"), t
    assert [p[0]["t"] for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ol"] == ["Loreto", "Ucayali", "San Martín"]
    j = _preguntar(cliente, "en que mes se pesco mas", "pesca")
    assert j["respuesta"]["entendido"]["tema"] == "Por mes" and "tienen el mismo valor" in _texto(j)
    # sin preguntar por regiones ni meses, no compara
    assert _preguntar(cliente, "como le fue a la pesca", "pesca")["respuesta"]["entendido"]["tema"] is None
