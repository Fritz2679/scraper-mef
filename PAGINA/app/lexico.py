"""Vocabulario del asistente (sin IA): lleva la pregunta, tal como la escribe la gente, a las palabras que entienden
las reglas de `fiscal.consulta` y `asistente`.

Capas, en orden:
1. Minúsculas, sin tildes, sin signos de pregunta; letras repetidas de más («inversiooon»).
2. Abreviaturas, siglas y palabras coloquiales («inv», «muni», «gore», «chamba», «plata», «Iquitos» -> Loreto).
3. Verbos en cualquier tiempo y persona, llevados a su concepto («invirtió», «invertimos», «se gastaron»,
   «exportaba», «produjo», «creció», «disminuyó»): las conjugaciones regulares se generan; las irregulares se listan.
4. Expresiones de tiempo: años de dos dígitos («oct 25», «dic-25»), años en letras («dos mil veinticinco»), «el año
   pasado», «este año», «el mes pasado», trimestres y semestres.
Los errores de tipeo los corrige `fiscal.consulta.corregir`, que usa además `fonetica` (b/v, s/c/z, h muda, ll/y…) y el teclado
(`VECINAS`: la tecla de al lado o una de más cuestan medio error; `CORTAS`: los pedazos de una palabra cortada se unen).
"""
import re
import unicodedata


def _norm(t):
    t = unicodedata.normalize("NFKD", str(t or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


# ── 3. verbos ──
def conjugar(infinitivo):
    """Formas regulares de un verbo (sin tildes): presente, pretérito, imperfecto, futuro, condicional, subjuntivo,
    participio, gerundio y algunas formas con pronombre («gastaron», «gastaba», «gastará», «gastado», «gastando»)."""
    r, t = infinitivo[:-2], infinitivo[-2:]
    if t == "ar":
        fin = ["ar", "o", "as", "a", "amos", "an", "e", "es", "emos", "en", "aste", "aron", "aba", "abas", "abamos", "aban",
               "ara", "aran", "aremos", "aria", "arian", "ado", "ada", "ados", "adas", "ando", "ase", "asen", "arse", "ado"]
    else:
        fin = ["er" if t == "er" else "ir", "o", "es", "e", "emos" if t == "er" else "imos", "en", "a", "as", "amos", "an", "i",
               "iste", "io", "ieron", "ia", "ias", "iamos", "ian", "era", "eran", "ira", "iran", "eria" if t == "er" else "iria",
               "ido", "ida", "idos", "idas", "iendo", "iera", "ieran"]
    return {r + f for f in fin}


# concepto -> verbos (regulares) y formas sueltas (irregulares, sustantivos, coloquiales)
_CONCEPTOS = {
    "inversion": (["invertir"], ["invierte", "invierten", "invierta", "inviertan", "invirtio", "invirtieron", "invirtiendo",
                                 "invirtiera", "invirtieran", "inversiones", "invercion", "inbersion", "inv", "invers"]),
    "gasto": (["gastar"], ["gastos", "gastito", "egreso", "egresos"]),
    "exportaciones": (["exportar"], ["exportacion", "expo", "expos", "exportadores", "exportador"]),
    "importaciones": (["importar"], ["importacion", "impo", "impos", "importadores", "importador"]),
    "produccion": (["producir"], ["produjo", "produjeron", "produce", "producen", "produzca", "produciendo", "producido",
                                  "producida", "prod"]),
    "pesca": (["pescar"], ["pescados", "pescadores", "pesqueria"]),
    "empleo": (["emplear"], ["trabajadores", "trabajan", "trabajaron", "trabajaban", "chamba", "chambas", "chambear",
                             "empleos", "empleados", "ocupados", "puestos"]),
    "ejecucion": (["ejecutar", "devengar"], ["devengo", "devengos"]),
    # crecer / caer: neutros; las reglas los leen como «principales variaciones» solo con «más» («¿qué creció más?»)
    "crecio": (["crecer", "aumentar", "subir", "incrementar", "elevar", "repuntar", "mejorar"],
               ["crece", "crecen", "crecio", "crecieron", "creciendo", "crecimiento", "incremento", "alza", "repunte"]),
    "cayo": (["caer", "bajar", "disminuir", "reducir", "contraer", "retroceder", "descender", "empeorar"],
             ["cae", "caen", "cayo", "cayeron", "cayendo", "caido", "caida", "disminuye", "disminuyo", "disminuyeron",
              "disminucion", "reduce", "redujo", "redujeron", "reduccion", "contrajo", "contraccion", "descenso", "baja",
              "retroceso", "desciende", "descendio"]),
}
# formas que no se tocan: son otra cosa («importa» = da igual; «importe» = monto; «baja» en «bajo»…; «aumentos» y
# «caidas», en plural, ya piden las principales variaciones)
_NO_TOCAR = {"importa", "importan", "importe", "importes", "bajo", "sube", "aumentos", "caidas", "subes", "mejor", "inversiones",
             "gaste", "baje", "bajas", "cayos", "eleva"}
VERBOS = {}
for _c, (_inf, _sueltas) in _CONCEPTOS.items():
    for _v in _inf:
        for _f in conjugar(_v):
            VERBOS.setdefault(_f, _c)
    for _f in _sueltas:
        VERBOS[_f] = _c
for _f in _NO_TOCAR:
    VERBOS.pop(_f, None)
VERBOS.pop("gasto", None)
VERBOS["gastos"] = "gasto"

# ── 2. abreviaturas, siglas y coloquiales (palabra -> texto) ──
ABREV = {
    "q": "que", "k": "que", "ke": "que", "xq": "porque", "pq": "porque", "porq": "porque", "x": "por", "dl": "del", "d": "de",
    "tb": "tambien", "tmb": "tambien", "pls": "", "porfa": "", "xfa": "", "please": "", "plis": "", "xfavor": "",
    "cuantos": "cuanto", "cuanta": "cuanto", "cuantas": "cuanto",
    "plata": "monto", "dinero": "monto", "lana": "monto", "billete": "monto", "recursos": "monto", "fondos": "monto",
    "mill": "millones", "mll": "millones", "mm": "millones", "millon": "millones", "mlls": "millones",
    "gob": "gobierno", "gobs": "gobiernos", "reg": "regional", "nac": "nacional", "gr": "regional", "gn": "nacional", "gl": "local",
    "gore": "gobierno regional", "goreloreto": "gobierno regional loreto", "muni": "municipalidad", "munis": "municipalidades",
    "municipio": "municipalidad", "municipios": "municipalidades", "alcaldia": "municipalidad", "alcaldias": "municipalidades",
    "minsa": "salud", "minedu": "educacion", "mtc": "transporte", "mef": "presupuesto",
    "manu": "manufactura", "hidro": "hidrocarburos", "fabricas": "manufactura", "industria": "industria",
    "iquitos": "loreto", "yurimaguas": "loreto", "nauta": "loreto", "pucallpa": "ucayali", "tarapoto": "san martin",
    "moyobamba": "san martin", "lor": "loreto", "smn": "san martin", "uca": "ucayali", "sanmartin": "san martin",
    "petro": "petroleo", "oro negro": "petroleo", "colegios": "colegios", "pistas": "carreteras", "pista": "carreteras",
    "puestos de trabajo": "empleo", "trabajo formal": "empleo", "planilla privada": "empleo",
    "ano": "ano", "anio": "ano", "anho": "ano", "anios": "anos", "año": "ano",
    "agroexportaciones": "exportaciones agropecuario", "agroexportacion": "exportaciones agropecuario", "agro": "agropecuario",
    "agroindustria": "agropecuario", "maderas": "madera", "madereras": "madera", "madereros": "madera",
}
_ABREV_MULTI = sorted((k for k in ABREV if " " in k), key=len, reverse=True)

# ── 4. tiempo ──
_MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "setiembre", "octubre", "noviembre", "diciembre"]
_MES_RE = r"(enero|febrero|marzo|abril|mayo|junio|julio|agosto|setiembre|septiembre|octubre|noviembre|diciembre|ene|feb|mar|abr|may|jun|jul|ago|set|sep|sept|oct|nov|dic)"
_UNIDADES = {"veinte": 20, "veintiuno": 21, "veintiun": 21, "veintidos": 22, "veintitres": 23, "veinticuatro": 24, "veinticinco": 25,
             "veintiseis": 26, "veintisiete": 27, "veintiocho": 28, "veintinueve": 29, "treinta": 30, "diecinueve": 19, "dieciocho": 18}
_ORDINAL = {"primer": 1, "primero": 1, "1er": 1, "1ro": 1, "i": 1, "1": 1, "segundo": 2, "2do": 2, "ii": 2, "2": 2,
            "tercer": 3, "tercero": 3, "3er": 3, "3ro": 3, "iii": 3, "3": 3, "cuarto": 4, "4to": 4, "iv": 4, "4": 4}


def _tiempo(t):
    # «oct 25», «octubre del 25», «dic-25», «set/25», «oct'25» -> «octubre 2025»
    t = re.sub(rf"\b{_MES_RE}\s*(?:de |del |-|/|'|\s)\s*(\d{{2}})\b(?!\d)", lambda m: f"{m.group(1)} 20{m.group(2)}", t)
    # «dos mil veinticinco» -> 2025; «2 mil 25» -> 2025
    t = re.sub(r"\bdos mil (?:y )?(" + "|".join(_UNIDADES) + r")\b", lambda m: str(2000 + _UNIDADES[m.group(1)]), t)
    t = re.sub(r"\b2 ?mil (\d{1,2})\b", lambda m: str(2000 + int(m.group(1))), t)
    # trimestres y semestres: «primer trimestre», «I trimestre», «1T», «T3», «segundo semestre»
    t = re.sub(r"\b(?:t([1-4])|([1-4])t)\b", lambda m: f"{['', 'primer', 'segundo', 'tercer', 'cuarto'][int(m.group(1) or m.group(2))]} trimestre", t)
    t = re.sub(r"\b(?:([1-2])s|s([1-2]))\b", lambda m: f"{['', 'primer', 'segundo'][int(m.group(1) or m.group(2))]} semestre", t)
    return t


def tiempo(t):
    """Expresiones de tiempo relativas del texto ya normalizado: {anio_rel, mes_rel, periodo: (mes final, n meses)}.
    anio_rel: -1 «el año pasado», 0 «este año»; mes_rel: -1 «el mes pasado»; periodo: un trimestre o un semestre."""
    out = {"anio_rel": None, "mes_rel": None, "bloque": None}
    # «frente al año pasado», «vs el año anterior»: es la comparación de siempre, no el año que se mira
    # (con hasta tres palabras en medio: «respecto a lo del año pasado», «comparado con el mismo mes del año anterior»)
    t = re.sub(r"\b(vs|versus|contra|comparad[oa]s?|comparar|compara|comparacion|respecto|frente|relacion|con el|sobre el|que el)\b"
               r"(\s+[a-z]+){0,4}?\s+(ano pasado|ano anterior|anterior ano|pasado ano)\b", " ", t)
    if re.search(r"\b(ano pasado|ano anterior|anterior ano|pasado ano)\b", t):
        out["anio_rel"] = -1
    elif re.search(r"\b(ante ?pasado|hace dos anos)\b", t):
        out["anio_rel"] = -2
    elif re.search(r"\b(este ano|ano actual|presente ano|en lo que va del ano|ano en curso)\b", t):
        out["anio_rel"] = 0
    if re.search(r"\b(mes pasado|mes anterior|penultimo mes)\b", t):
        out["mes_rel"] = -1
    m = re.search(r"\b(" + "|".join(_ORDINAL) + r")\s+(trimestre|semestre)\b", t)
    if m:
        k, tipo = _ORDINAL[m.group(1)], m.group(2)
        if tipo == "trimestre" and k <= 4:
            out["bloque"] = (3 * k, 3)
        elif tipo == "semestre" and k <= 2:
            out["bloque"] = (6 * k, 6)
    return out


# ── todo junto ──
def normalizar(texto):
    """Texto en minúsculas, sin tildes y con el vocabulario de las reglas (ver el docstring del módulo)."""
    t = _norm(texto).replace("–", "-").replace("—", "-")
    t = re.sub(r"[¿?¡!,;:()\"“”«»]", " ", t)
    t = re.sub(r"\b(a|de) l\b", r"\1l", t)                           # «a l año» -> «al año», «de l mes» -> «del mes»
    t = re.sub(r"\b(iv|iii|ii|i)\s+(trimestre|semestre)\b", lambda m: f"{['i', 'ii', 'iii', 'iv'].index(m.group(1)) + 1} {m.group(2)}", t)
    t = re.sub(r"([a-z])\1{2,}", r"\1", t)                      # «inversiooon» -> «inversion»
    t = re.sub(r"\bs/\.?\s*", "soles ", t)
    for k in _ABREV_MULTI:
        t = re.sub(rf"\b{re.escape(k)}\b", ABREV[k], t)
    t = re.sub(r"\b(se|le|les|lo|la|nos)\s+(?!(que|cual|cuales|como|de|del|el|la|las|los|mas|me|te|se|nos|una|uno|ese|esa|este|esta)\b)"
               r"(?=\w+(aron|ieron|io|o|an|en|a|e|ado|ido)\b)", "", t)          # no «lo que va»   # «se gastó» -> «gastó»
    t = _tiempo(t)

    def palabra(m):
        w = m.group(0)
        if w in ABREV and " " not in w:
            return ABREV[w]
        return VERBOS.get(w, w)
    t = re.sub(r"[a-z0-9ñ']+", palabra, t)
    return re.sub(r"\s+", " ", t).strip()


def fonetica(w):
    """Cómo suena una palabra (para errores que se escriben como se oyen): b/v, s/c/z/x, h muda, ll/y, qu/k/c, g/j,
    m/n antes de b/p y letras dobles."""
    w = w.replace("ch", "X").replace("ll", "y").replace("qu", "k")
    w = re.sub(r"c(?=[ei])", "s", w)
    w = w.replace("c", "k").replace("z", "s").replace("x", "s").replace("v", "b").replace("w", "u")
    w = re.sub(r"g(?=[ei])", "j", w).replace("gu", "g")
    w = w.replace("h", "")
    w = re.sub(r"m(?=[bp])", "n", w)
    w = re.sub(r"(.)\1", r"\1", w)
    return w.replace("X", "ch")


# ── teclado ──
# Errores de dedo: la tecla de al lado («hasto» por «gasto»), una tecla de más al pulsar dos a la vez («gastop»). Teclado
# español QWERTY (el mismo de los celulares); la fila de números cuenta porque «n0viembre» lleva el 0 por la o.
_FILAS = ["1234567890", "qwertyuiop", "asdfghjklñ", "zxcvbnm"]
_POS = {c: (i, j + 0.3 * i) for i, f in enumerate(_FILAS) for j, c in enumerate(f)}
VECINAS = {c: {d for d, (yy, xx) in _POS.items() if d != c and abs(yy - y) <= 1 and abs(xx - x) <= 1.1}
           for c, (y, x) in _POS.items()}


def vecinas(a, b):
    """True si las teclas a y b están una al lado de la otra (o son la misma)."""
    return a == b or b in VECINAS.get(a, ())


# palabras cortas de verdad: si un espacio o un signo cae en medio de una palabra («noviem bre», «inv.ersion»), los pedazos
# que no son palabras se vuelven a unir; estas no («de loreto» no se une)
CORTAS = {"a", "al", "de", "del", "el", "en", "la", "las", "lo", "los", "y", "o", "u", "e", "que", "se", "le", "les", "su", "sus",
          "mi", "tu", "un", "una", "uno", "es", "me", "te", "por", "con", "sin", "mes", "ano", "hay", "fue", "va", "ha", "han",
          "yo", "ya", "no", "si", "mas", "muy", "hoy", "cual", "dia", "gas", "son", "da", "dan", "ni", "pues", "vs", "cada"}


# palabras comunes que el corrector no debe tocar (no son errores: «segundo» no es «según»)
COMUNES = {"primer", "primero", "primera", "segundo", "segunda", "tercer", "tercero", "tercera", "cuarto", "cuarta", "trimestre",
           "semestre", "trimestres", "semestres", "pasado", "pasada", "anterior", "actual", "presente", "curso", "mitad",
           "fines", "inicio", "inicios", "comienzo", "final", "finales", "durante", "todo", "toda", "todos", "todas", "cada",
           "tambien", "porque", "alguna", "algun", "mucho", "mucha", "poco", "poca", "bien", "esta", "estan", "estuvo", "estado",
           "tenemos", "tienen", "tengo", "dime", "decir", "podrias", "puedo", "necesito", "busco", "favor", "consulta",
           "pregunta", "respuesta", "region", "regiones", "provincia", "distrito", "ciudad", "comparar", "comparacion",
           "diferencia", "cifra", "cifras", "numero", "numeros", "valor", "valores", "porcentaje", "tasa", "promedio",
           # haber, ser, estar, tener, ir, ir le: «cuántos había», «cómo le fue», «cómo va»
           "habia", "habian", "hubo", "habra", "haya", "hayan", "fueron", "seran", "sera", "eran", "estaba", "estaban",
           "estuvieron", "tenia", "tenian", "tuvieron", "tendra", "iban", "vamos", "como", "fueran", "sido", "estamos",
           # palabras de todos los días que quedan a una letra de una del vocabulario («información» no es «importación»,
           # «sierra» no es «será», «reportes» no es «deportes»): no son errores
           "informacion", "informe", "informes", "reporte", "reportes", "sierra", "selva", "costa", "central", "centro",
           "puerto", "puertos", "fuente", "fuentes", "madera", "compartir", "compara", "publica", "publicas", "publico",
           "publicos", "mensuales", "anuales", "policia", "policias", "cuenta", "cuentas", "datos", "dato", "tabla", "tablas",
           "grafico", "graficos", "resumen", "detalle", "pais", "mundo", "gente", "personas", "poblacion", "ahora", "antes",
           "despues", "desde", "hasta", "entre", "sobre", "donde", "cuando", "cuanto", "cuanta", "cuantos", "cuantas", "quiero",
           "quisiera", "saber", "ver", "mostrar", "muestra", "muestrame", "explicar", "explicame", "dinero", "monto", "montos",
           "obra", "obras", "ultimo", "ultima", "ultimos", "ultimas", "nuevo", "nueva", "mismo", "misma", "otro", "otra",
           "otros", "otras", "mayor", "menor", "menos", "total", "totales", "parte", "partes", "nivel", "niveles", "puente",
           "puentes", "proyecto", "producto", "principal", "cuan", "especie", "acumuladas", "acumulados", "representa", "representan", "porcentaje", "participacion", "pesa", "pesan", "peso", "mejor", "mejores", "peor", "peores", "menor", "menores", "ranking", "record", "maximo", "minimo", "genera", "generan", "generado", "recibio", "recibe", "reciben", "ascienden", "asciende", "variaron", "vario", "variado", "dolares", "formalmente", "importe", "importes", "importa", "camino", "caminos", "cambio", "cambios", "tipo", "clima", "lluvia", "rural", "rurales", "precio", "precios", "deuda", "impuestos", "descargar"}
CONCEPTOS = set(_CONCEPTOS) | COMUNES | {"monto", "porque", "tambien", "municipalidad", "municipalidades", "carreteras", "colegios"}
