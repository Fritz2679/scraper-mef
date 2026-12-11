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


def test_preguntas_reales_de_exportaciones(cliente):  # noqa: F811
    """Frases completas como las escriben los usuarios (la primera, tal cual llegó: «Cuán», sin tilde en «ultimo»)."""
    _cargar(cliente)
    # el producto más exportado: la fila de detalle más grande, no «Productos tradicionales»
    for q in ["Cuán fue el producto más exportado en el ultimo mes?", "cual es el principal producto de exportacion de loreto",
              "que es lo que mas exporta loreto"]:
        j = _preguntar(cliente, q, "expo")
        t = _texto(j)
        assert j["respuesta"]["entendido"]["tema"] == "Ranking", q
        assert t.startswith("El producto más exportado de Loreto") and "Petróleo crudo y derivados" in t and "% del total" in t, (q, t)
        assert j["correcciones"] == [], (q, j["correcciones"])           # «producto», «principal» y «cuán» no son errores
    # varios: una lista numerada
    j = _preguntar(cliente, "cuales son los 3 productos que mas se exportan", "expo")
    items = [p for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ol"]
    assert len(items) == 3 and items[0][0]["t"] == "Petróleo crudo y derivados"
    assert "menos exportado" in _texto(_preguntar(cliente, "cual es el producto menos exportado", "expo"))
    # cuánto pesa una fila en el total; «petróleo» en la página de exportaciones es el petróleo exportado
    for q in ["que porcentaje del total es el petroleo", "que tanto pesa el petroleo en las exportaciones"]:
        j = _preguntar(cliente, q, "expo")
        assert j["respuesta"]["entendido"]["sector"] == "Exportaciones" and _texto(j).startswith("Representa el "), q
    # «en lo que va del año» es el acumulado; «pescado» es la fila «Pesqueros»; «agroexportaciones», la de agropecuarios
    assert _texto(_preguntar(cliente, "cuanto se exporto en lo que va del año", "expo")).startswith("Las exportaciones de Loreto de enero a")
    assert _preguntar(cliente, "cuanto se exporta de pescado", "expo")["respuesta"]["entendido"]["detalle"] == "Pesqueros"
    assert _preguntar(cliente, "como van las agroexportaciones", "expo")["respuesta"]["entendido"]["detalle"] == "Agropecuarios"
    # sin notas de más
    for q in ["a cuanto ascienden las exportaciones de Loreto", "cuantos millones de dolares se exportaron"]:
        assert "No encontré" not in _texto(_preguntar(cliente, q, "expo")), q


def test_lo_que_mas_pesa_en_otros_sectores(cliente):  # noqa: F811
    _cargar(cliente)
    assert "El lote con más producción de petróleo de Loreto" in _texto(_preguntar(cliente, "cual es el lote que mas produce", "hidro"))
    assert "no tiene producción de gas natural" in _texto(_preguntar(cliente, "que lote produce mas gas", "hidro"))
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


def _estaduca():
    """Un ESTAD de Ucayali (hoja 15.XLS) con exportaciones mayores que las de Loreto en el acumulado y menores en agosto."""
    import io
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "01.XLS"
    filas = ["TOTAL EXPORTACIONES", None, "PRODUCTOS TRADICIONALES", "Petróleo crudo y derivados", "PRODUCTOS NO TRADICIONALES",
             "Maderas y sus manufacturas", "Madera aserrada"]
    val = lambda rot, a, m: (900 if rot in ("PRODUCTOS TRADICIONALES", "Petróleo crudo y derivados") else 30000 if m < 8 else 9000) \
        if rot not in ("TOTAL EXPORTACIONES",) else 900 + (30000 if m < 8 else 9000)
    test_exportaciones._hoja(wb.create_sheet("15.XLS"), "UCAYALI: EXPORTACIONES FOB POR GRUPO DE PRODUCTOS1/", filas, val)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_que_region_y_que_mes(cliente):  # noqa: F811
    """Solo si se pregunta: «¿qué región exporta más?» compara las regiones; «¿en qué mes…?», los meses."""
    _cargar(cliente)
    r = cliente.post("/v1/cargas", files=[("archivos", ("ESTADUCA.xlsx", _estaduca(), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    j = _preguntar(cliente, "que region exporta mas", "expo")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Por región"
    assert t.startswith("La región con más exportaciones en agosto de 2026: Loreto"), t
    items = [p[0]["t"] for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ol"]
    assert items == ["Loreto", "Ucayali"]
    t = _texto(_preguntar(cliente, "cual de las regiones exporto mas en lo que va del año", "expo"))
    assert t.startswith("La región con más exportaciones de enero a agosto de 2026: Ucayali"), t
    assert "La región con menos exportaciones" in _texto(_preguntar(cliente, "que region exporta menos", "expo"))
    # una fila: el petróleo exportado en cada región
    assert "exportaciones de petróleo crudo y derivados" in _texto(_preguntar(cliente, "que region exporta mas petroleo", "expo"))
    # el mes
    j = _preguntar(cliente, "en que mes se exporto mas", "expo")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Por mes" and t.startswith("El mes con más exportaciones de Loreto en 2026 (de enero a agosto)"), t
    assert len([p for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ol"]) == 8
    assert "agosto" in _texto(_preguntar(cliente, "cual fue el peor mes de las exportaciones", "expo")).split(":")[1]
    t = _texto(_preguntar(cliente, "en que mes de 2025 se exporto mas", "expo"))
    assert "en 2025 (de todo el año)" in t, t
    # sin preguntar por regiones ni meses, no compara
    assert _preguntar(cliente, "cuanto exporto loreto", "expo")["respuesta"]["entendido"]["tema"] is None
    assert _preguntar(cliente, "cual es el producto mas exportado", "expo")["respuesta"]["entendido"]["tema"] == "Ranking"
