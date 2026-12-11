"""Banco de frases del asistente: formas reales de preguntar (verbos en otros tiempos, abreviaturas, coloquiales,
errores de tipeo, expresiones de tiempo) y lo que se debe entender de cada una. Para enseñarle una forma nueva al
asistente, se agrega aquí la frase y lo esperado, y se ajusta `app/lexico.py` hasta que pase."""
import pytest

from app import asistente, lexico
from app.fiscal import consulta

# frase, página (sector), lo esperado de consulta.entender (solo las claves que se dan)
FISCAL = [
    # verbos en distintos tiempos y personas
    ("cuanto invirtió loreto", "gasto", {"sector": "inversion"}),
    ("cuánto invirtieron los gobiernos locales", "gasto", {"sector": "inversion", "nivel": "M"}),
    ("cuanto se ha invertido en salud", "gasto", {"sector": "inversion", "item": ["salud"]}),
    ("cuanto invertimos en transporte", "gasto", {"sector": "inversion", "item": ["transporte"]}),
    ("cuanto invierte el gobierno regional", "gasto", {"sector": "inversion", "nivel": "R"}),
    ("cuanto se gastó en planillas", "inversion", {"sector": "gasto", "item": ["personal"]}),
    ("cuánto gastaron las municipalidades", "inversion", {"sector": "gasto", "nivel": "M"}),
    ("lo que gastaba el gobierno nacional", "inversion", {"sector": "gasto", "nivel": "E"}),
    ("cuanto ha gastado el gore", "inversion", {"sector": "gasto", "nivel": "R"}),
    ("cuanto se ejecutó de inversion", "gasto", {"sector": "inversion"}),
    # abreviaturas y coloquiales
    ("inv de la muni en oct", "gasto", {"sector": "inversion", "nivel": "M", "mes": 10}),
    ("cuanta plata invirtio el gore de iquitos", "gasto", {"sector": "inversion", "nivel": "R", "departamento": "16"}),
    ("inversion de pucallpa", "gasto", {"departamento": "25"}),
    ("inversion en tarapoto", "gasto", {"departamento": "22"}),
    ("gasto de los municipios", "inversion", {"sector": "gasto", "nivel": "M"}),
    ("inversion del minsa", "gasto", {"item": ["salud"]}),
    ("inversion en pistas y colegios", "gasto", {"item": ["transporte", "educacion"]}),
    # errores de tipeo: letras cambiadas, de más, de menos, dobles, pegadas y escritas como suenan
    ("inverison en educasion", "gasto", {"sector": "inversion", "item": ["educacion"]}),
    ("imbercion en salú", "gasto", {"sector": "inversion", "item": ["salud"]}),
    ("inversiooon de loreto", "gasto", {"sector": "inversion", "departamento": "16"}),
    ("inverssion en transsporte", "gasto", {"sector": "inversion", "item": ["transporte"]}),
    ("la inversion deloreto", "gasto", {"departamento": "16"}),
    ("gasot del gobierno regioal", "inversion", {"sector": "gasto", "nivel": "R"}),
    ("imbersion de ucayaly", "gasto", {"sector": "inversion", "departamento": "25"}),
    ("inbersion en saneamiento", "gasto", {"item": ["saneamiento"]}),
    ("inversion en setiembre", "gasto", {"mes": 9}),
    ("inversion en septiembre", "gasto", {"mes": 9}),
    ("inversion en novienbre", "gasto", {"mes": 11}),
    # tiempo
    ("inversion de oct 25", "gasto", {"mes": 10, "anio": 2025}),
    ("inversion de octubre del 25", "gasto", {"mes": 10, "anio": 2025}),
    ("inversion dic-24", "gasto", {"mes": 12, "anio": 2024}),
    ("inversion de dos mil veinticinco", "gasto", {"anio": 2025}),
    ("inversion del año pasado", "gasto", {"anio_rel": -1}),
    ("inversion de este año", "gasto", {"anio_rel": 0}),
    ("inversion del mes pasado", "gasto", {"mes_rel": -1}),
    ("inversion del primer trimestre", "gasto", {"bloque": (3, 3)}),
    ("inversion del III trimestre", "gasto", {"bloque": (9, 3)}),
    ("inversion del segundo semestre", "gasto", {"bloque": (12, 6)}),
    ("inversion 2026 frente al año pasado", "gasto", {"anio": 2026, "anio_rel": None}),
    # «respecto al año pasado» es la comparación, no el año que se mira (también con «a l» separado por error)
    ("cuanto varió la inversión de noviembre respecto a l año pasado", "gasto", {"mes": 11, "anio": None, "anio_rel": None}),
    ("inversion de octubre frente al mismo mes del año anterior", "gasto", {"mes": 10, "anio_rel": None}),
    ("cuanto crecio la inversion en comparacion con el año pasado", "gasto", {"anio_rel": None, "tema": None}),
    ("gasto de noviembre vs el año pasado", "inversion", {"mes": 11, "anio_rel": None}),
    ("inversion en los ultimos 4 meses", "gasto", {"ultimos": 4}),
    ("inversion del ultimo trimestre", "gasto", {"ultimos": 3}),
    # qué se pide: variaciones solo si pregunta qué subió o cayó más
    ("que funcion crecio mas", "inversion", {"tema": "variaciones"}),
    ("en que cayó la inversion", "gasto", {"tema": "variaciones"}),
    ("principales variaciones", "inversion", {"tema": "variaciones"}),
    ("cuanto crecio la inversion", "gasto", {"tema": None}),
    ("cuanto aumentó el gasto", "inversion", {"tema": None, "sector": "gasto"}),
]


@pytest.mark.parametrize("frase,pagina,esperado", FISCAL, ids=[f[0] for f in FISCAL])
def test_frases_de_gasto_e_inversion(frase, pagina, esperado):
    q = consulta.entender(frase, "16", pagina)
    assert q["reconocido"], frase
    assert {k: q[k] for k in esperado} == esperado


# frase -> sector que debe entender el asistente
SECTORES = [
    ("cuanto se exportó", "expo"), ("cuánto exportamos en octubre", "expo"), ("esportasiones de loreto", "expo"),
    ("expo del mes", "expo"), ("cuanto se importó", "impo"), ("importasiones", "impo"),
    ("cuanto petroleo se produjo", "hidro"), ("cuánto produjo el lote 95", "hidro"), ("barriles del lote 8", "hidro"),
    ("canon petrolero", "hidro"), ("petrolio de loreto", "hidro"),
    ("cuanto se pescó", "pesca"), ("pescado en marzo", "pesca"), ("peses ornamentales", "pesca"),
    ("como va la manufactura", "manu"), ("manufatura primaria", "manu"), ("las fabricas", "manu"),
    ("cuantos trabajadores hay", "empleo"), ("como esta la chamba", "empleo"), ("enpleo formal", "empleo"),
    ("cuanto se invirtio", "fiscal"), ("cuanto se ejecutó del presupuesto", "fiscal"),
]


@pytest.mark.parametrize("frase,sector", SECTORES, ids=[f[0] for f in SECTORES])
def test_frases_de_cada_sector(frase, sector):
    assert asistente.sector_de(frase) == sector


def test_no_corrige_de_mas():
    # palabras comunes que se parecen a otras conocidas no se tocan
    for frase in ["qué tal el clima", "no importa", "el importe total", "bajo qué criterio"]:
        t, cambios = consulta.corregir(frase)
        assert cambios == [], (frase, cambios)
    assert "inversion" not in lexico.normalizar("no importa")
    assert asistente.sector_de("qué tal el clima") is None


def test_tiempo_relativo_y_bloques():
    # la pregunta del usuario: noviembre del año en curso frente a noviembre del anterior
    p = consulta.aplicar_tiempo(consulta.entender("cuanto varió la inversión de noviembre respecto a l año pasado", "16", "inversion"), 202611)
    assert (p["anio"], p["mes"]) == (None, 11)
    p = consulta.aplicar_tiempo({**consulta.entender("inversion del año pasado", "16", "gasto")}, 202609)
    assert (p["anio"], p["vista"]) == (2025, "acumulado")
    p = consulta.aplicar_tiempo({**consulta.entender("inversion del mes pasado", "16", "gasto")}, 202601)
    assert (p["anio"], p["mes"]) == (2025, 12)
    p = consulta.aplicar_tiempo({**consulta.entender("inversion del primer trimestre", "16", "gasto")}, 202609)
    assert (p["mes"], p["vista"], p["ultimos"]) == (3, "acumulado", None)
    p = consulta.aplicar_tiempo({**consulta.entender("inversion del tercer trimestre", "16", "gasto")}, 202609)
    assert (p["mes"], p["ultimos"]) == (9, 3)


def test_conjugaciones():
    for forma in ["invirtio", "invirtieron", "invertimos", "invertido", "invierte", "invertia", "invertira"]:
        assert lexico.VERBOS[forma] == "inversion", forma
    for forma in ["gasto" + x for x in ("", "s")] + ["gastaron", "gastaba", "gastado", "gastando", "gastara"]:
        assert lexico.normalizar(forma) == "gasto", forma
    assert lexico.normalizar("disminuyó") == "cayo" and lexico.normalizar("se incrementó") == "crecio"


# ── errores de dedo: tecla vecina, letra que falta o sobra, letras cambiadas, espacios y signos en medio, tildes, mayúsculas ──
TIPEO = [
    ("hasto corriente de loreto", "gasto corriente de loreto"),                     # tecla vecina (h por g)
    ("forriente", "corriente"),                                                     # tecla vecina en la primera letra
    ("xiciembre inversion", "diciembre inversion"),
    ("kjunin inversion", "junin inversion"),                                        # tecla de más antes de la primera
    ("gastop de loreto", "gasto de loreto"),                                        # tecla de más al final
    ("invetsion de loreto", "inversion de loreto"),                                 # r por t
    ("inversion en educaion", "inversion en educacion"),                            # letra que falta
    ("etroleo de loreto", "petroleo de loreto"),                                    # la primera letra falta
    ("proyecots que explican la variacion", "proyectos que explican la variacion"),  # letras cambiadas de lugar
    ("noviem bre inversion", "noviembre inversion"),                                # espacio en medio
    ("gas to corriente", "gasto corriente"),
    ("inversion de Ucaya li, octubr e 2025", "inversion de ucayali octubre 2025"),
    ("inv.ersion de lor,eto", "inversion de loreto"),                               # signo en medio
    ("inversionregional de loreto", "inversion regional de loreto"),                 # sin espacio
    ("inversion noviembre2025", "inversion noviembre 2025"),
    ("INVERSIÓN DE LORETO", "inversion de loreto"),                                 # mayúsculas y tildes
    ("invérsion de lóreto", "inversion de loreto"),                                 # tildes fuera de lugar
    ("n0viembre inversion", "noviembre inversion"),                                 # el 0 junto a la o
    ("empelo en loreto", "empleo en loreto"),
    ("la pesac en loreto", "la pesca en loreto"),
]


@pytest.mark.parametrize("frase, esperado", TIPEO)
def test_errores_de_dedo(frase, esperado):
    assert consulta.corregir(frase)[0] == esperado


def test_errores_de_dedo_en_masa():
    """Todas las variantes de un error en las palabras más preguntadas: al menos 97 % se entienden igual que bien escritas."""
    filas = ["1234567890", "qwertyuiop", "asdfghjklñ", "zxcvbnm"]
    pos = {c: (i, j + 0.3 * i) for i, f in enumerate(filas) for j, c in enumerate(f)}
    vec = lambda c: [d for d, (y, x) in pos.items() if c in pos and d != c and d.isalpha() and abs(y - pos[c][0]) <= 1 and abs(x - pos[c][1]) <= 1.1]
    palabras = ["inversion", "gasto", "corriente", "loreto", "ucayali", "noviembre", "setiembre", "educacion", "salud",
                "transporte", "ejecucion", "exportaciones", "proyectos", "regional", "pesca", "manufactura", "hidrocarburos"]
    bien = mal = 0
    for w in palabras:
        base = consulta.corregir(f"cuanto {w} en 2025")[0]
        vs = set()
        for i, c in enumerate(w):
            vs |= {w[:i] + v + w[i + 1:] for v in vec(c)} | {w[:i] + v + w[i:] for v in vec(c)}
            vs |= {w[:i] + w[i + 1:], w[:i] + w[i + 1:i + 2] + c + w[i + 2:]}
            if 2 <= i <= len(w) - 2:
                vs |= {w[:i] + " " + w[i:], w[:i] + "." + w[i:]}
        for v in vs:
            if consulta.corregir(f"cuanto {v} en 2025")[0] == base:
                bien += 1
            else:
                mal += 1
    assert bien / (bien + mal) >= 0.97, (bien, mal)


def test_no_toca_palabras_comunes():
    for frase in ["necesito informacion de la sierra y la selva", "quiero ver reportes de la fuente oficial",
                  "el puerto y la madera del gobierno central", "el tipo de cambio", "compartir los datos"]:
        assert consulta.corregir(frase)[1] == [], frase
