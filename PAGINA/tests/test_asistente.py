"""Asistente por sectores: responde con los cuadros del sector que nombra la pregunta o del de la página abierta."""
import io

import pandas as pd

from tests import test_empleo, test_manufactura


def _cargar(c):
    for nombre, datos in (("IVFM-LO 2026 TOTAL.xlsx", test_manufactura.ivfm()), ("Loreto_empleo.xlsx", test_empleo.excel_scraper())):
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
    j = _preguntar(cliente, "empleo en manufactura", "manu")
    assert j["respuesta"]["entendido"]["sector"] == "Empleo" and j["respuesta"]["entendido"]["detalle"] == "Manufactura"
    assert "2,669 trabajadores" in _texto(j)
    j = _preguntar(cliente, "manufactura no primaria", "manu")
    assert j["respuesta"]["entendido"]["detalle"] == "Manufactura no primaria"
    assert _preguntar(cliente, "manufactura", "empleo")["respuesta"]["entendido"]["detalle"] is None      # el total del sector
    # gasto e inversión siguen yendo a la consulta fiscal
    assert _preguntar(cliente, "inversion de loreto", "manu").get("aviso", "").startswith("Todavía no hay datos del MEF")


def test_mes_variaciones_y_errores(cliente):
    _cargar(cliente)
    j = _preguntar(cliente, "empleo en comersio", "empleo")
    assert j["correcciones"] == [{"escrito": "comersio", "entendido": "comercio"}] and j["respuesta"]["entendido"]["detalle"] == "Comercio"
    j = _preguntar(cliente, "principales variaciones del empleo")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Principales variaciones" and "Mayores caídas: Construcción" in t and "No encontré" not in t
    assert "Refinación de petróleo" in _texto(_preguntar(cliente, "variaciones de la manufactura"))
    assert "No encontré «cacao»" in _texto(_preguntar(cliente, "cacao", "empleo"))
    assert "último mes con datos es abril 2026" in _preguntar(cliente, "empleo en diciembre 2027")["aviso"]
    assert "¿De qué sector?" in _preguntar(cliente, "cuanto fue")["mensaje"]
    assert _preguntar(cliente, "hola", "empleo")["mensaje"].startswith("En empleo puedo darte")
    assert "Empleo en servicios" in _preguntar(cliente, "", "empleo")["sugerencias"]


def test_invitado_solo_lo_compartido():
    from app import compartir
    assert compartir.permitido({"lor": ["manu"]}, "GET", "/v1/consulta", {"q": "x"})[0]
    assert not compartir.permitido({"lor": ["hidrologia"]}, "GET", "/v1/consulta", {"q": "x"})[0]
    # cada pregunta se revisa con depto_ok: con manufactura de Loreto no se responde empleo ni la manufactura de Ucayali
    assert compartir.depto_ok({"lor": ["manu"]}, "manu", "16") and not compartir.depto_ok({"lor": ["manu"]}, "empleo", "16")
    assert not compartir.depto_ok({"lor": ["manu"]}, "manu", "25")


def test_ultimos_meses(cliente):
    _cargar(cliente)
    t = _texto(_preguntar(cliente, "manufactura ultimos 2 meses"))
    assert "en promedio, índice 83.0" in t and "No encontré" not in t          # un índice se promedia, no se suma
    assert "Solo hay datos de 1 de los últimos tres meses" in _texto(_preguntar(cliente, "empleo ultimos 3 meses"))


def test_frases_libres(cliente):
    _cargar(cliente)
    j = _preguntar(cliente, "como le fue a la manufactura el mes pasado")
    assert j["respuesta"]["entendido"]["periodo"] == "Enero 2026" and "No encontré" not in _texto(j)
    j = _preguntar(cliente, "cuantos trabajadores habia en abril del 25")
    assert j["respuesta"]["entendido"]["periodo"] == "Abril 2025" and "No encontré" not in _texto(j)
    assert _preguntar(cliente, "como esta la chamba en comercio")["respuesta"]["entendido"]["detalle"] == "Comercio"


def test_lo_que_mas_pesa_en_otros_sectores(cliente):
    _cargar(cliente)
    t = _texto(_preguntar(cliente, "en que rama hay mas empleo", "empleo"))
    assert t.startswith("La rama con más trabajadores de Loreto")
    assert "con menos trabajadores" in _texto(_preguntar(cliente, "que rama genera menos empleo", "empleo"))
    # en manufactura el índice no compara tamaños: lo explica y da lo que más creció
    t = _texto(_preguntar(cliente, "que rama produce mas", "manu"))
    assert "no dice cuál produce más" in t and "Mayores aumentos" in t
    # la participación de una rama en el total
    assert "Representa el " in _texto(_preguntar(cliente, "cuantos trabajadores hay en comercio", "empleo"))


def _empleo_tres_regiones():
    """Total y comercio de Loreto, San Martín y Ucayali, enero-abril de 2025 y 2026 (Loreto siempre el mayor)."""
    filas = []
    for region, base in (("Loreto", 50000), ("San Martín", 40000), ("Ucayali", 30000)):
        for a in (2025, 2026):
            for m in (1, 2, 3, 4):
                v = base + (1000 * m if a == 2026 else 0)
                filas += [dict(AÑO=a, MES=m, REGIÓN=region, ACTIVIDAD_ECONOMICA="Total", EMPLEO=v),
                          dict(AÑO=a, MES=m, REGIÓN=region, ACTIVIDAD_ECONOMICA="Comercio", EMPLEO=v // 4)]
    buf = io.BytesIO()
    pd.DataFrame(filas).to_excel(buf, index=False)
    return buf.getvalue()


def test_que_region_y_que_mes(cliente):
    """Solo si se pregunta: «¿qué región tiene más empleo?» compara las regiones; «¿en qué mes…?», los meses."""
    r = cliente.post("/v1/cargas", files=[("archivos", ("Empleo_tres.xlsx", _empleo_tres_regiones(), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    j = _preguntar(cliente, "que region tiene mas empleo", "empleo")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Por región"
    assert t.startswith("La región con más empleo formal en abril de 2026: Loreto"), t
    assert [p[0]["t"] for p in j["respuesta"]["parrafos"] if p[0].get("li") == "ol"] == ["Loreto", "San Martín", "Ucayali"]
    j = _preguntar(cliente, "en que mes hubo mas empleo", "empleo")
    t = _texto(j)
    assert j["respuesta"]["entendido"]["tema"] == "Por mes" and t.startswith("El mes con más empleo formal de Loreto en 2026 (de enero a abril): abril"), t
    # sin preguntar por regiones ni meses, no compara
    assert _preguntar(cliente, "como le fue al empleo", "empleo")["respuesta"]["entendido"]["tema"] is None


def test_tramos_de_meses_en_empleo(cliente):
    """El empleo no se acumula: un tramo de meses es el promedio de esos meses (los datos llegan a abril de 2026)."""
    r = cliente.post("/v1/cargas", files=[("archivos", ("Empleo_tres.xlsx", _empleo_tres_regiones(), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    t = _texto(_preguntar(cliente, "empleo de febrero a abril", "empleo"))
    assert "en los últimos tres meses (Feb. 2026 a Abr. 2026): en promedio, 53,000 trabajadores" in t
    t = _texto(_preguntar(cliente, "empleo del primer trimestre", "empleo"))
    assert "de Ene. 2026 a Mar. 2026 (tres meses): en promedio, 52,000 trabajadores" in t
    assert "en promedio, 53,500 trabajadores" in _texto(_preguntar(cliente, "empleo entre marzo y abril", "empleo"))
    # «comparado con 2025» es el año de comparación, no el año que se mira
    j = _preguntar(cliente, "empleo de abril comparado con 2025", "empleo")
    assert j["respuesta"]["entendido"]["periodo"] == "Abril 2026" and "compara siempre" not in _texto(j)
    # «qué región… en los últimos tres meses»: compara el último mes y lo dice
    assert "Comparo las regiones en abril de 2026" in _texto(_preguntar(cliente, "que region tuvo mas empleo en los ultimos tres meses", "empleo"))
