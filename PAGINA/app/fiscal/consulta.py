"""Consulta fiscal sin IA: lee una pregunta escrita en palabras sencillas («inversión de Loreto en octubre de 2026»,
«gasto en personal del gobierno regional, acumulado») y responde con las mismas cifras de los cuadros de ejecución.

No hay modelo de lenguaje: el texto se recorre con reglas fijas (departamento, gasto o inversión, mes y año, año de
comparación, nivel de gobierno, función o genérica, avance del PIM, principales variaciones). Lo que no se reconoce se
deja de lado y la respuesta dice qué se entendió, así la persona ve si la pregunta se leyó bien. Las cifras salen de
`ejecucion.cuadros` y `ejecucion.variaciones`, las mismas funciones de la pestaña «Cuadros»: nunca se inventan.
"""
import re

from .. import lexico
from ..catalogo import DEPARTAMENTOS
from .ejecucion import CORTO, MESES, MESES_CORTOS, NIVELES, _nombre_funcion, _norm

# ── vocabulario ──
_MES_PALABRA = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
                "setiembre": 9, "septiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
                "ene": 1, "feb": 2, "abr": 4, "jun": 6, "jul": 7, "ago": 8, "set": 9, "sep": 9, "sept": 9, "oct": 10,
                "nov": 11, "dic": 12}
_NIVEL_REGLAS = [("E", r"\b(gobierno nacional|nacional|g\.?\s?n\.?|gn|ministerios?)\b"),
                 ("R", r"\b(gobiernos? regional(es)?|regional|g\.?\s?r\.?|gr|gore)\b"),
                 ("M", r"\b(gobiernos? locales?|locales?|municipal(es|idad|idades)?|g\.?\s?l\.?|gl|alcaldias?)\b")]
# «¿cuánto varió cada nivel de gobierno?», «inversión por nivel de gobierno», «los tres niveles», «cómo le fue a cada gobierno»
_POR_NIVEL = (r"\b(cada|por|los tres|todos los|segun|entre los|distintos|diferentes)\s+(nivel(es)?|gobiernos?)\b"
              r"|\bnivel(es)? de gobierno\b|\bnacional,? regional y local\b")
# «en cada año», «por año», «anual», «evolución», «histórico», «desde 2020», «en los últimos cinco años»
_POR_ANIO = (r"\b(cada ano|por ano|por anos|anual(es|mente)?|todos los anos|cada uno de los anos|historic\w*|evolucion|"
             r"a lo largo de los anos|ano (a|por|tras) ano|(ultimos|ultimas) \w+ anos|desde (el )?(ano )?\d{4}|serie anual)\b")
_INVERSION = r"\b(inversion(es)?|invirti\w*|invert\w*|invierte\w*|obras?|proyectos?|pim|avance|funcion(es)?|capital)\b"
_GASTO = r"\b(gasto( corriente)?|gast[oóa]\w*|corriente|planillas?|remuneraciones?|sueldos?|pensiones?|bienes y servicios|generica)\b"
# «principales variaciones», «¿qué creció más?», «¿en qué cayó?» («crecio» y «cayo» son los conceptos de `lexico`: creció,
# aumentó, subió, disminuyó, bajó, se redujo…); «¿cuánto creció la inversión?» no: pide la variación del total
VARIACIONES = (r"\b(variacion(es)? principales?|principales variaciones|variaciones|aumentos|caidas|explica|explican|mayores|top|ranking)\b"
               r"|\b(mayor(es)?|principal(es)?)\s+(variacion|crecio|cayo)\b"
               r"|\b(que|cuales?|donde|quienes?)\b[a-z ]*\b(crecio|cayo)\b|\b(crecio|cayo)\s+mas\b|\bmas\s+(crecio|cayo)\b")
_VARIACIONES = VARIACIONES
_AVANCE = r"\b(avance|pim|ejecucion del pim|porcentaje de ejecucion|ritmo)\b"
_ACUMULADO = r"\b(acumulad[oa]|en lo que va del ano|en lo que va del año|al mes de|ene(ro)?\s*-|hasta)\b"
# palabras sueltas -> palabra que aparece en el nombre de la función (inversión) o de la genérica (gasto)
_SINONIMOS = {"carretera": "transporte", "carreteras": "transporte", "vias": "transporte", "caminos": "transporte", "puentes": "transporte",
              "colegios": "educacion", "escuelas": "educacion", "colegio": "educacion", "hospital": "salud", "hospitales": "salud",
              "postas": "salud", "agua": "saneamiento", "desague": "saneamiento", "alcantarillado": "saneamiento",
              "seguridad": "orden", "policia": "orden", "agricultura": "agropecuaria", "agro": "agropecuaria",
              "electricidad": "energia", "luz": "energia", "deporte": "cultura", "deportes": "cultura", "comunicaciones": "transporte",
              "telecomunicaciones": "transporte", "educativa": "educacion", "educativo": "educacion", "sanitario": "salud",
              "planilla": "personal", "planillas": "personal", "sueldos": "personal", "sueldo": "personal", "remuneraciones": "personal",
              "jubilacion": "pensiones", "pensiones": "pensiones", "bienes": "bienes", "servicios": "bienes", "compras": "bienes",
              "transferencias": "donaciones", "donaciones": "donaciones"}
# palabras con las que se reconoce una función (inversión) o una genérica (gasto): las de sus nombres en el MEF
_VOCABULARIO = {"legislativa", "relaciones", "exteriores", "planeamiento", "contingencia", "defensa", "orden", "justicia", "trabajo",
                "comercio", "turismo", "agropecuaria", "pesca", "energia", "mineria", "industria", "transporte", "ambiente",
                "saneamiento", "vivienda", "desarrollo", "urbano", "salud", "cultura", "educacion", "proteccion", "prevision",
                "personal", "obligaciones", "pensiones", "prestaciones", "bienes", "donaciones"}
# palabras que solo son funciones (inversión), no genéricas del gasto corriente
_FUNCIONES = {"legislativa", "relaciones", "exteriores", "planeamiento", "defensa", "orden", "justicia", "trabajo", "comercio",
              "turismo", "agropecuaria", "pesca", "energia", "mineria", "industria", "transporte", "ambiente", "saneamiento",
              "vivienda", "desarrollo", "urbano", "salud", "cultura", "educacion", "proteccion"}
_NUMEROS = {"un": 1, "uno": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10,
            "once": 11, "doce": 12}


def ultimos_meses(t):
    """«los últimos tres meses», «últimos 6 meses», «último trimestre», «último semestre» -> número de meses, o None."""
    m = re.search(r"\bultim[oa]s?\s+(\d{1,2}|" + "|".join(_NUMEROS) + r")\s+mes(es)?\b", t)
    if m:
        n = int(m.group(1)) if m.group(1).isdigit() else _NUMEROS[m.group(1)]
        return n if 2 <= n <= 12 else None
    if re.search(r"\bultimo trimestre\b", t):
        return 3
    if re.search(r"\bultimo semestre\b", t):
        return 6
    return None


EJEMPLOS = ["Inversión de Loreto en octubre de 2026", "Gasto en personal del gobierno regional, acumulado",
            "Avance del PIM de los gobiernos locales", "Inversión en transporte 2026 vs 2024",
            "Principales variaciones de la inversión", "¿Qué proyectos explican la variación de la inversión?"]


def _palabras(t):
    return re.findall(r"[a-z0-9ñ]+", t)


def _departamento(t):
    for cod, nombre in sorted(DEPARTAMENTOS.items(), key=lambda x: -len(x[1])):     # «SAN MARTÍN» antes que «MARTÍN»…
        if cod in ("98", "99"):
            continue
        if re.search(rf"\b{re.escape(_norm(nombre))}\b", t):
            return cod
    return None


# ── errores de escritura ──
# palabras que el asistente conoce: si una palabra de la pregunta no está aquí pero se parece mucho a una de ellas
# («inverison», «lorto», «regioal», «octubr»), se toma la conocida y la respuesta avisa qué se corrigió
_COMUNES = {"de", "del", "la", "las", "los", "el", "en", "y", "o", "a", "al", "que", "cuanto", "cuanta", "cuantos", "como", "cual",
            "cuales", "fue", "es", "son", "era", "esta", "este", "ese", "esa", "por", "para", "con", "sin", "sobre", "segun", "entre",
            "desde", "hasta", "mes", "meses", "ano", "anos", "ultimo", "ultima", "ultimos", "ultimas", "trimestre", "semestre", "invirtio", "invirtieron", "invertir", "gasto", "gastaron", "dame", "quiero", "saber", "muestrame",
            "mostrar", "ver", "total", "monto", "montos", "soles", "millones", "hola", "gracias", "ayuda", "dato", "datos", "hay",
            "tiene", "tuvo", "cuando", "donde", "porque", "mas", "menos", "mayor", "menor", "igual", "mismo", "periodo", "anterior",
            "pasado", "actual", "ahora", "region", "departamento", "sector", "publica", "publico", "presupuesto", "devengado",
            "ejecucion", "ejecutado", "gastado", "invertido", "comparado", "comparada", "contra", "versus", "frente", "respecto",
            "gobierno", "gobiernos", "principales", "variaciones", "variacion", "aumentos", "caidas", "acumulado", "acumulada",
            "avance", "ritmo", "inversion", "inversiones", "gasto", "gastos", "corriente", "obras", "proyectos", "funcion", "generica",
            "nacional", "regional", "regionales", "local", "locales", "municipal", "municipales", "municipalidad", "municipalidades",
            "ministerios", "alcaldias", "mensual", "buenas", "buenos", "dias", "tardes", "noches", "puedes", "hacer", "funciona",
            "subio", "bajo", "cayo", "explica", "explican", "mayores",
            # los otros sectores del asistente (app/asistente.py)
            "pesquera", "pesquero", "peces", "pescado", "desembarque", "ornamentales", "acuicultura", "especies", "especie",
            "hidrocarburos", "petroleo", "crudo", "natural", "lote", "lotes", "barriles", "canon", "sobrecanon", "liquidos",
            "manufactura", "manufacturera", "industrial", "refinacion", "primaria", "empleo", "empleos", "trabajadores",
            "empleados", "exportaciones", "exportacion", "importaciones", "importacion", "produccion", "valor", "bruto",
            "tradicionales", "productos", "variaciones", "crecio", "indice", "ramas", "rama"}
_CONOCIDAS = (_COMUNES | lexico.CONCEPTOS | {w for v in lexico.ABREV.values() for w in v.split() if len(w) >= 4} | {w for w in _MES_PALABRA if len(w) >= 4} | set(_SINONIMOS) | set(_SINONIMOS.values()) | _VOCABULARIO
              | {w for n in DEPARTAMENTOS.values() for w in re.findall(r"[a-z]+", _norm(n)) if len(w) >= 4})


def _distancia(a, b, tope):
    """Distancia de Damerau-Levenshtein entre lo escrito (a) y una palabra conocida (b), con el teclado: una letra por la
    de la tecla vecina («hasto» por «gasto») o una tecla de más junto a la que se quería pulsar («gastop», «kjunin»)
    cuestan medio error; dos letras vecinas cambiadas de lugar, tres cuartos; una letra que falta, una de más lejos de
    sus vecinas o un cambio lejano cuestan uno. Deja de calcular cuando ya pasa el tope."""
    if abs(len(a) - len(b)) > tope:
        return tope + 1
    previa, actual = None, [float(j) for j in range(len(b) + 1)]
    for i in range(1, len(a) + 1):
        x = a[i - 1]
        # tecla de más: cuesta medio si está junto a la letra anterior o la siguiente de lo escrito
        de_mas = 0.5 if (i > 1 and vecinas(a[i - 2], x)) or (i < len(a) and vecinas(a[i], x)) else 1.0
        antes, previa, actual = previa, actual, [actual[0] + de_mas] + [0.0] * len(b)
        for j in range(1, len(b) + 1):
            y = b[j - 1]
            cambio = 0.0 if x == y else 0.5 if vecinas(x, y) else 1.0
            actual[j] = min(previa[j] + de_mas, actual[j - 1] + 1, previa[j - 1] + cambio)
            if i > 1 and j > 1 and x == b[j - 2] and a[i - 2] == y:
                actual[j] = min(actual[j], antes[j - 2] + 0.75)        # dos letras cambiadas de lugar: muy común al tipear rápido
        if min(actual) > tope:
            return tope + 1
    return actual[-1]


def _distancia_simple(a, b, tope):
    """La misma distancia sin el teclado (todo error vale uno): para no tomar muchos medios errores como uno solo."""
    if abs(len(a) - len(b)) > tope:
        return tope + 1
    previa, actual = None, list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        antes, previa, actual = previa, actual, [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            actual[j] = min(previa[j] + 1, actual[j - 1] + 1, previa[j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                actual[j] = min(actual[j], antes[j - 2] + 1)
        if min(actual) > tope:
            return tope + 1
    return actual[-1]


vecinas = lexico.vecinas
_FON = {}


def _primera(w, c):
    """Casi siempre se acierta la primera letra: se exige, para no leer «clima» como «lima». En palabras de 5 letras o más
    se acepta un error de dedo en ella: tecla vecina («xiciembre»), una de más antes («kjunin»), la primera que falta
    («etroleo») o las dos primeras cambiadas de lugar («ivnersion»). Devuelve el recargo (0 si coincide) o None."""
    if c[0] == w[0] or c[:2] == w[1::-1]:
        return 0.0
    if len(w) >= 5 and len(c) >= 4 and (vecinas(w[0], c[0]) or c[0] == w[1] or c[1] == w[0]):
        return 0.25
    return None


def _cerca(w, conocidas):
    """Las palabras conocidas más cerca de w: (distancia, [palabras]) o (None, [])."""
    tope = 1 if len(w) <= 5 else 2
    cerca = []
    for c in conocidas:
        if (r := _primera(w, c)) is None:
            continue
        d = _distancia(w, c, tope) + r
        # en palabras cortas, un solo error de verdad; en las largas, hasta uno más si son de dedo
        if d <= tope and _distancia_simple(w, c, tope + (len(w) >= 8)) <= tope + (len(w) >= 8):
            cerca.append((d, c))
    if not cerca:
        # se escribe como suena («imbercion», «esportasiones», «salú», «ejecusion»): misma pronunciación, o casi
        fw = lexico.fonetica(w)
        t2 = tope - 1 if len(fw) <= 5 else tope
        cerca = [(d, c) for c in conocidas if len(c) >= 4 and _FON.setdefault(c, lexico.fonetica(c))[:1] == fw[:1]
                 and (d := _distancia_simple(fw, _FON[c], t2)) <= t2]
    if not cerca:
        return None, []
    mejor = min(d for d, _ in cerca)
    opciones = sorted({c for d, c in cerca if d == mejor})
    # singular y plural igual de cerca («municipalidade»): da lo mismo, se toma el plural
    if len(opciones) == 2 and opciones[1] in (opciones[0] + "s", opciones[0] + "es"):
        opciones = [opciones[1]]
    return mejor, opciones


def _real(w, conocidas):
    return w in conocidas or w in lexico.CORTAS or w in lexico.ABREV or w.isdigit()


def _unir(t, conocidas):
    """Une los pedazos de una palabra cortada por un espacio o un signo («noviem bre», «inv.ersion», «gas to») y separa
    del número la palabra pegada a él («noviembre2025»)."""
    t = re.sub(r"(?<=[a-z])[.,;:'`´\-]+(?=[a-z])", " ", t)
    t = re.sub(r"\b([a-z]{4,})(\d{4})\b", r"\1 \2", t)
    t = re.sub(r"\b(\d{4})([a-z]{4,})\b", r"\1 \2", t)
    toks = re.sub(r"\s+", " ", re.sub(r"[¿?¡!,;:()\"“”«»]", " ", t)).strip().split(" ")
    out = []
    i = 0
    while i < len(toks):
        a = toks[i]
        if i + 1 < len(toks) and re.fullmatch(r"[a-z]+", a) and re.fullmatch(r"[a-z]+", toks[i + 1] or "-"):
            b = toks[i + 1]
            junta = a + b
            ra, rb = _real(a, conocidas), _real(b, conocidas)
            if not (ra and rb) and len(junta) >= 4:
                if junta in conocidas:
                    out.append(junta); i += 2; continue
                # dos pedazos que no son palabras: se unen si juntos son casi una conocida («produ cion»)
                if not ra and not rb and _cerca(junta, conocidas)[1][:1] and len(_cerca(junta, conocidas)[1]) == 1:
                    out.append(junta); i += 2; continue
        out.append(a)
        i += 1
    return " ".join(out)


def _partir(w, conocidas):
    """Dos palabras pegadas («inversionde», «gastoloreto», «saludenloreto» no): w = conocida + conocida, o None."""
    mejor = None
    for k in range(2, len(w) - 1):
        a, b = w[:k], w[k:]
        if _real(a, conocidas) and _real(b, conocidas) and max(len(a), len(b)) >= 4 and not a.isdigit() and not b.isdigit():
            puntaje = min(len(a), len(b))
            if mejor is None or puntaje > mejor[0]:
                mejor = (puntaje, f"{a} {b}")
    return mejor and mejor[1]


def corregir(texto, extra=()):
    """(texto normalizado y corregido, [(lo escrito, lo que se entendió)]). Solo palabras de 4 letras o más que no se
    conocen; hasta 1 error en palabras de 4 o 5 letras y hasta 2 en las más largas (los errores de dedo, ver `_distancia`,
    cuentan medio). Si dos palabras conocidas quedan igual de cerca, no se corrige. La primera letra debe coincidir, salvo
    un error de dedo en palabras largas (`_primera`). Antes se unen las palabras cortadas por un espacio o un signo
    (`_unir`). extra: más palabras conocidas (las filas del cuadro de un sector)."""
    conocidas = _CONOCIDAS | set(extra) if extra else _CONOCIDAS
    t = lexico.normalizar(_unir(re.sub(r"\s+", " ", lexico._norm(texto)).strip(), conocidas))
    cambios = []

    def arreglar(m):
        w = m.group(0)
        if len(w) < 4 or w.isdigit() or w in conocidas:
            return w
        # letras dobles de más («inverssion», «loretto»)
        sin_dobles = re.sub(r"([a-z])\1", r"\1", w)
        if sin_dobles != w and sin_dobles in conocidas:
            w2 = lexico.VERBOS.get(sin_dobles, lexico.ABREV.get(sin_dobles, sin_dobles))
            cambios.append((w, w2))
            return w2
        # palabras pegadas («deloreto», «enoctubre», «lainversion»)
        for pre in ("del", "de", "en", "la", "el", "los", "las", "al"):
            resto = w[len(pre):]
            if w.startswith(pre) and len(resto) >= 4 and resto in conocidas:
                cambios.append((w, f"{pre} {resto}"))
                return f"{pre} {resto}"
        _, opciones = _cerca(w, conocidas)
        if len(opciones) != 1:
            # dos conocidas sin espacio («inversionregional», «gastoloreto»)
            if not opciones and (dos := _partir(w, conocidas)):
                cambios.append((w, dos))
                return dos
            return w
        # lo corregido pasa por el mismo vocabulario que lo bien escrito («invirtip» -> «invirtio» -> «inversion»)
        w2 = lexico.VERBOS.get(opciones[0], lexico.ABREV.get(opciones[0], opciones[0]))
        cambios.append((w, w2))
        return w2

    return re.sub(r"[a-z0-9ñ]+", arreglar, t), cambios


_SALUDO = r"^\s*(hola|buen[oa]s( dias| tardes| noches)?|saludos|hey)\b"
_GRACIAS = r"\b(gracias|muchas gracias|genial|perfecto|ok|listo)\b"
_AYUDA = r"\b(ayuda|que puedes hacer|como funciona|como te uso|que sabes|instrucciones|\?)\s*$"


def charla(texto):
    """Respuesta a un saludo, un agradecimiento o un pedido de ayuda (sin cifras), o None."""
    t = _norm(texto)
    if re.fullmatch(r"\s*(gracias|muchas gracias|genial|perfecto|ok|listo)[\s!.]*", t):
        return "Con gusto. Si quieres otra cifra, escríbela: por ejemplo, el mismo dato para otro mes o nivel de gobierno."
    if re.match(_SALUDO, t) and len(_palabras(t)) <= 3:
        return "¡Hola! Pregúntame por la inversión pública o el gasto corriente: región, mes y año, nivel de gobierno o función."
    if re.fullmatch(r"\s*(ayuda|que puedes hacer|como funciona|como te uso|que sabes( hacer)?|instrucciones)[\s?!.]*", t):
        return AYUDA
    return None


AYUDA = ("Puedo responder con las cifras del MEF: inversión pública o gasto corriente no financiero; "
         "un mes o el acumulado del año, comparado con otro año; por nivel de gobierno (nacional, regional o local); "
         "por función (transporte, educación, salud…) o genérica (personal, bienes y servicios…); el avance del PIM y las "
         "principales variaciones. Si no dices la región o el mes, uso los que tienes abiertos y el último mes con datos.")


def aplicar_tiempo(p, ultimo):
    """Lleva «el año pasado», «el mes pasado», «este año», «primer trimestre»… (de `lexico.tiempo`) a mes, año, vista y
    últimos meses, sabiendo el último mes con datos (ultimo = AAAAMM)."""
    if p.get("bloque") and not p["mes"]:
        mes, n = p["bloque"]
        p["mes"] = mes
        if n == mes:
            p["vista"] = "acumulado"                 # primer trimestre o semestre = el acumulado a marzo o junio
        else:
            p["ultimos"] = n
    if p.get("mes_rel") == -1 and not p["mes"] and not p["anio"]:
        y, m = divmod(ultimo, 100)
        p["anio"], p["mes"] = (y - 1, 12) if m == 1 else (y, m - 1)
    if p.get("anio_rel") is not None and not p["anio"]:
        p["anio"] = ultimo // 100 + p["anio_rel"]
        if not p["mes"] and not p.get("ultimos"):
            p["vista"] = p["vista"] or "acumulado"    # «el año pasado»: el año entero; «este año»: lo que va del año
    return p


def entender(texto, departamento=None, sector=None):
    """Lo que pide la pregunta. departamento y sector: los de la página abierta (se usan si la pregunta no los dice)."""
    t, cambios = corregir(texto)
    depto = _departamento(t)
    q = {"texto": (texto or "").strip(), "departamento": depto or departamento, "sector": None, "mes": None,
         "anio": None, "comparar": None, "nivel": None, "item": None, "tema": None, "vista": None, "correcciones": cambios,
         **lexico.tiempo(t)}
    inv, gas = re.search(_INVERSION, t), re.search(_GASTO, t)
    q["sector"] = "inversion" if inv and not gas else "gasto" if gas and not inv else sector if not inv else "inversion"
    for k, regla in _NIVEL_REGLAS:
        if re.search(regla, t):
            q["nivel"] = k
            break
    meses = [_MES_PALABRA[w] for w in _palabras(t) if w in _MES_PALABRA]
    tramo = None
    if meses:
        q["mes"] = meses[-1]                         # «de enero a octubre»: el último mes nombrado, en acumulado
        if len(meses) > 1:
            if meses[0] == 1:
                q["vista"] = "acumulado"
            else:                                    # «de julio a setiembre», «entre agosto y octubre»: la suma del tramo
                tramo = (meses[-1] - meses[0]) % 12 + 1
    anios = [int(a) for a in re.findall(r"\b(20\d{2}|19\d{2})\b", t)]
    if tramo and meses[0] > meses[-1] and len(anios) >= 2:
        anios = [max(anios)]                         # «de noviembre de 2025 a febrero de 2026»: un solo tramo, no una comparación
    if anios:
        # «2026 vs 2024», «2024 contra 2026», «comparado con 2024»: el año mayor es el que se mira; el menor, la comparación
        if len(anios) >= 2:
            q["anio"], q["comparar"] = max(anios), min(anios)
        else:
            q["anio"] = anios[0]
            m = re.search(r"\b(vs\.?|versus|contra|comparad[oa] con|respecto (a|al|de)|frente a)\s+(?:el\s+)?(?:ano\s+)?(\d{4})", t)
            if m:
                q["comparar"], q["anio"] = int(m.group(3)), None
    # «¿qué proyecto explica la mayor variación?», «principales proyectos», «obras que explican la caída»
    if re.search(r"\bproyectos?\b", t) or (re.search(r"\bobras?\b", t) and re.search(_VARIACIONES, t)):
        q["tema"] = "proyectos"
        q["sector"] = "inversion"
    elif re.search(_VARIACIONES, t):
        q["tema"] = "variaciones"
        q["sector"] = "inversion"
    elif re.search(_AVANCE, t):
        q["tema"] = "avance"
        q["sector"] = "inversion"
    elif q["nivel"] is None and re.search(_POR_NIVEL, t):
        q["tema"] = "niveles"
    if re.search(_ACUMULADO, t) or q["vista"]:
        q["vista"] = "acumulado"
    elif re.search(r"\b(en el mes|del mes|mensual|solo el mes)\b", t):
        q["vista"] = "mes"
    vistas = [_SINONIMOS.get(w, w) for w in _palabras(t)]
    q["item"] = [w for w in vistas if any(w == v or (len(w) >= 5 and v.startswith(w)) or w.startswith(v) for v in _VOCABULARIO)] or None
    # «educación», «salud», «transporte»… son funciones: solo la inversión se abre por función
    if q["item"] and not gas and any(w in _FUNCIONES for w in q["item"]) and q["sector"] == "gasto":
        q["sector"] = "inversion"
    q["ultimos"] = ultimos_meses(t) or tramo
    q["por_nivel"] = bool(re.search(_POR_NIVEL, t))
    q["por_anio"] = bool(re.search(_POR_ANIO, t))
    m = re.search(r"\b(ultimos|ultimas) (\w+) anos\b", t)
    q["ultimos_anios"] = (int(m.group(2)) if m.group(2).isdigit() else _NUMEROS.get(m.group(2))) if m else None
    if q["por_anio"]:
        q["ultimos"] = None                                             # «los últimos cinco años» no son meses
    # ¿la pregunta dijo algo que se pueda usar? (si no, se responde con la ayuda en lugar de un total por defecto)
    q["reconocido"] = bool(depto or inv or gas or q["nivel"] or q["mes"] or q["anio"] or q["comparar"] or q["tema"] or q["item"]
                           or q["vista"] or q["ultimos"] or q["por_anio"] or q["anio_rel"] is not None or q["mes_rel"] or q["bloque"] or re.search(r"\b(total|cuanto|como va|ultimo mes|resumen)\b", t))
    return q


def _sin_codigo(nombre):
    return re.sub(r"^\s*\d+\s*:\s*", "", str(nombre))


def buscar_item(palabras, detalle):
    """La fila del detalle (función o genérica) que nombra la pregunta, o None. Coincide si una palabra de la pregunta
    es una palabra del nombre o el comienzo de ella (al menos 5 letras: «educ» no basta, «educac» sí)."""
    if not palabras:
        return None
    for f in detalle:
        if f["nombre"] == "Total":
            continue
        nombre = _palabras(_norm(_sin_codigo(f["nombre"])))
        if any(w == n or (len(w) >= 5 and n.startswith(w)) or (len(n) >= 5 and w.startswith(n)) for w in palabras for n in nombre):
            return f
    return None


# ── redacción ──
def _num(v):
    """Millones con un decimal, como el resto de la página (es-PE: 1,234.5)."""
    return "n.d." if v is None else f"{v:,.1f}"


def _var(v, real):
    tipo = "real" if real else "nominal"
    if v is None:
        return "sin variación calculable"
    if abs(v) < 0.05:
        return f"sin variación {tipo}"
    return f"{'un aumento' if v > 0 else 'una caída'} {tipo} de {abs(v):,.1f} %"


def _nombre_item(f, sector):
    if sector == "inversion":
        return f"la función {_nombre_funcion(f['nombre'])}"
    return f"la genérica {_sin_codigo(f['nombre'])}"


def fila_de(q, c):
    """(fila del cuadro que pide la pregunta, la función o genérica si la nombró): la del ítem, si no la del nivel, si
    no la del total."""
    item = buscar_item(q["item"], c["detalle"]) if q.get("item") else None
    if item is not None:
        return item, item
    return (next((f for f in c["niveles"] if f["nombre"] == c["nivel_nombre"]), None) if c["nivel"] else c["niveles"][-1]), None


def _suma_meses(filas, real):
    """(suma, suma del año anterior, var. %) de las filas de varios meses. Real: cada mes del año anterior se lleva a
    precios de este con su propia variación real, como en los cuadros; si falta alguna, la variación es nominal."""
    suma = sum(f["mes_a"] or 0 for f in filas)
    suma_b = sum(f["mes_b"] or 0 for f in filas)
    clave = "var_mes" if real else "var_mes_nominal"
    if any(f["mes_a"] and not f["mes_b"] for f in filas):
        return suma, suma_b, None                    # algún mes no tiene con qué compararse: la suma no es comparable
    if all(f.get(clave) is not None and f["mes_a"] for f in filas):
        base = sum(f["mes_a"] / (1 + f[clave] / 100) for f in filas)
        var = (suma / base - 1) * 100 if base else None
    else:
        var = (suma / suma_b - 1) * 100 if suma_b else None
    return suma, suma_b, var


def _tramo(c0, c1):
    """«setiembre a noviembre de 2026» (o «diciembre de 2025 a febrero de 2026»)."""
    desde = f"{c0['titulo_mes'].lower()} de {c0['anio']}" if c0["anio"] != c1["anio"] else c0["titulo_mes"].lower()
    return f"{desde} a {c1['titulo_mes'].lower()} de {c1['anio']}"


def _en_los_meses(c0, c1, n):
    """«en los últimos tres meses, de julio a setiembre de 2026» si el tramo llega al último mes con datos; si no,
    «de abril a junio de 2026 (tres meses)»."""
    n = EN_LETRAS.get(n, n)
    if c1["periodo"] == c1.get("ultimo"):
        return f"en los últimos {n} meses, de {_tramo(c0, c1)}"
    return f"de {_tramo(c0, c1)} ({n} meses)"


def _etq_tramo(c0, c1):
    """«Jul.-Set. 2026» o, si el tramo cruza de año, «Nov. 2025-Feb. 2026»."""
    if c0["anio"] != c1["anio"]:
        return f"{c0['titulo_mes'][:3]}. {c0['anio']}-{c1['titulo_mes'][:3]}. {c1['anio']}"
    return f"{c0['titulo_mes'][:3]}.-{c1['titulo_mes'][:3]}. {c1['anio']}"


def _mismos_meses(c):
    """«los mismos meses del año anterior» o, si se comparó con otro año, «los mismos meses de 2024»."""
    return "los mismos meses del año anterior" if c["comparar"] == c["anio"] - 1 else f"los mismos meses de {c['comparar']}"


def _ultimos(serie, sujeto, real):
    """Párrafo de «los últimos N meses»: la suma de los meses y su variación frente a los mismos meses del año de comparación."""
    (c0, _), (c1, _) = serie[0], serie[-1]
    suma, suma_b, var = _suma_meses([f for _, f in serie], real)
    meses = "; ".join(f"{c['titulo_mes'][:3]}. S/ {_num(f['mes_a'])} mill." for c, f in serie)
    return [[{"t": f"{sujeto} {_en_los_meses(c0, c1, len(serie))}: "},
             {"t": f"S/ {_num(suma)} millones", "b": True},
             {"t": f", {_var(var, real)} frente a {_mismos_meses(c1)} (S/ {_num(suma_b)} millones)." if var is not None
              else f"; no se puede comparar con {_mismos_meses(c1)}: la página no tiene todos esos meses."}],
            [{"t": f"Mes a mes: {meses}"}]]


EN_LETRAS = {2: "dos", 3: "tres", 4: "cuatro", 5: "cinco", 6: "seis", 7: "siete", 8: "ocho", 9: "nueve", 10: "diez", 11: "once", 12: "doce"}


def responder(q, c, region, v=None, serie=None, por_nivel=None):
    """Texto de la respuesta: lista de párrafos (cada uno, lista de trozos {t, b?} para poner en negrita las cifras),
    más lo que se entendió. c: salida de ejecucion.cuadros (ya con el nivel pedido). v: de ejecucion.variaciones."""
    inv = c["sector"] == "inversion"
    real = c["real"]
    a, b, mes = c["anio"], c["comparar"], c["titulo_mes"].lower()
    m3 = MESES_CORTOS[int(c["periodo"][5:]) - 1]
    quien = c["nivel_nombre"].lower() if c["nivel"] else "los tres niveles de gobierno"
    sujeto = "La inversión pública" if inv else "El gasto corriente no financiero"
    fila, item = fila_de(q, c)
    va = fila["var_acum"] if real else fila["var_acum_nominal"]
    vm = fila["var_mes"] if real else fila["var_mes_nominal"]
    que = f"{sujeto} de {region} en {_nombre_item(item, c['sector'])}" if item else f"{sujeto} de {region}"
    parrafos = []
    mes_p = [{"t": f"{que} ({quien}) sumó "}, {"t": f"S/ {_num(fila['mes_a'])} millones", "b": True},
             {"t": f" en {mes} de {a}, {_var(vm, real)} respecto a {mes} de {b} (S/ {_num(fila['mes_b'])} millones)."}]
    acum_p = [{"t": f"En el acumulado de enero a {mes} de {a} suma "}, {"t": f"S/ {_num(fila['acum_a'])} millones", "b": True},
              {"t": f", {_var(va, real)} frente al mismo periodo de {b} (S/ {_num(fila['acum_b'])} millones)."}]
    if q.get("tema") == "niveles" and not c["nivel"] and item and por_nivel:
        parrafos += _item_por_nivel(q, por_nivel, f"{sujeto} de {region} en {_nombre_item(item, c['sector'])}", real)
    elif q.get("tema") == "niveles" and not c["nivel"] and not item:
        if serie and len(serie) > 1:
            parrafos += _ultimos_por_nivel([cx for cx, _ in serie], sujeto, region, real)
        else:
            parrafos += _por_nivel(c, sujeto, region, q.get("vista"), real)
    elif serie and len(serie) > 1:
        parrafos += _ultimos(serie, f"{que} ({quien})", real)
        parrafos.append([{"t": f"En el acumulado de enero a {mes} de {a}: S/ {_num(fila['acum_a'])} millones ({_var(va, real)})."}])
    elif q.get("vista") == "acumulado":
        acum_p[0]["t"] = f"{que} ({quien}) suma "
        acum_p[-1]["t"] = f" de enero a {mes} de {a}, {_var(va, real)} frente a Ene.-{m3} de {b} (S/ {_num(fila['acum_b'])} millones)."
        parrafos += [acum_p, [{"t": f"Solo en {mes} de {a}: S/ {_num(fila['mes_a'])} millones ({_var(vm, real)})."}]]
    else:
        parrafos += [mes_p, acum_p]
    if inv and q.get("tema") == "avance" and q.get("por_nivel") and not c["nivel"] and not item:
        parrafos += _avance_por_nivel(c)
    elif inv and fila.get("pim") is not None and q.get("tema") != "niveles":
        parejo = round(int(c["periodo"][5:]) / 12 * 100, 1)
        av = fila.get("avance")
        juicio = "" if av is None else " por encima del" if av > parejo + 2 else " por debajo del" if av < parejo - 2 else " cerca del"
        parrafos.append([{"t": f"El PIM de {a} es S/ {_num(fila['pim'])} millones y su avance a {mes} es de "},
                         {"t": f"{_num(av)} %", "b": True},
                         {"t": f",{juicio} ritmo parejo ({_num(parejo)} %)" if juicio else ""},
                         {"t": f"; a {mes} de {b} era {_num(fila.get('avance_b'))} %." if fila.get("avance_b") is not None else "."}])
    if not inv and not c["nivel"] and not item and q.get("tema") != "niveles":
        partes = ", ".join(f"{p['nivel']} {_num(p['pct'])} %" for p in c["participacion"])
        parrafos.append([{"t": f"Participación de cada nivel en el acumulado: {partes}."}])
    if item is None and q.get("item") and q["tema"] is None:
        if not inv and any(w in _FUNCIONES for w in q["item"]):
            parrafos.append([{"t": f"«{' '.join(q['item'])}» es una función: el gasto corriente se abre por genérica (personal, bienes y servicios…). "
                                   f"Para verla, pregunta por la inversión, por ejemplo «inversión en {q['item'][0]}». Muestro el total."}])
        else:
            parrafos.append([{"t": "No encontré la " + ("función" if inv else "genérica") + f" «{' '.join(q['item'])}» en los datos: muestro el total."}])
    if v and q.get("tema") == "variaciones":
        parrafos += _variaciones(v, q.get("vista"), c["nivel"])
    if not real:
        parrafos.append([{"t": "Variación nominal: falta el IPC de Lima de algún mes para deflactar."}])
    entendido = {"departamento": region, "sector": "Inversión pública" if inv else "Gasto corriente no financiero",
                 "periodo": (_etq_tramo(serie[0][0], c) if serie and len(serie) > 1 else f"{c['titulo_mes']} {a}"), "comparar": str(b), "nivel": c["nivel_nombre"] if c["nivel"] else "Los tres niveles",
                 "detalle": (_nombre_funcion(item["nombre"]) if inv else _sin_codigo(item["nombre"])) if item else None, "tema": {"variaciones": "Principales variaciones", "avance": "Avance del PIM", "niveles": "Por nivel de gobierno"}.get(q.get("tema"))}
    return {"parrafos": parrafos, "entendido": entendido}


def _por_nivel(c, sujeto, region, vista, real):
    """Cada nivel de gobierno (nacional, regional, local) en el mes y en el acumulado, con su variación y su peso."""
    a, b, mes = c["anio"], c["comparar"], c["titulo_mes"].lower()
    niveles, total = c["niveles"][:3], c["niveles"][-1]
    nombres = [NIVELES[n] for n in NIVELES]

    def lista(k):
        out = []
        for nombre, f in zip(nombres, niveles):
            v = f.get(f"var_{k}") if real else f.get(f"var_{k}_nominal")
            pct = f[f"{k}_a"] / total[f"{k}_a"] * 100 if total.get(f"{k}_a") else None
            out.append([{"t": nombre, "li": "ul"}, {"t": " — "}, {"t": f"S/ {_num(f[f'{k}_a'])} millones", "b": True},
                        {"t": f", {_var(v, real)}"}] + ([{"t": f" ({_num(pct)} % del total)", "s": True}] if pct is not None else []))
        return out
    vt_m = total["var_mes"] if real else total["var_mes_nominal"]
    vt_a = total["var_acum"] if real else total["var_acum_nominal"]
    mes_b = [[{"t": f"{sujeto} de {region} por nivel de gobierno en {mes} de {a}, frente a {mes} de {b}. En total sumó "},
              {"t": f"S/ {_num(total['mes_a'])} millones", "b": True}, {"t": f", {_var(vt_m, real)}:"}]] + lista("mes")
    acum_b = [[{"t": f"De enero a {mes} de {a}, frente al mismo periodo de {b}. En total suma "},
               {"t": f"S/ {_num(total['acum_a'])} millones", "b": True}, {"t": f", {_var(vt_a, real)}:"}]] + lista("acum")
    if vista == "acumulado":
        acum_b[0][0]["t"] = f"{sujeto} de {region} por nivel de gobierno de enero a {mes} de {a}, frente al mismo periodo de {b}. En total suma "
        return acum_b
    return mes_b + acum_b


def _avance_por_nivel(c):
    """«Avance del PIM por nivel de gobierno»: el PIM del año y el avance a la fecha de cada nivel y del total."""
    a, mes = c["anio"], c["titulo_mes"].lower()
    parejo = round(int(c["periodo"][5:]) / 12 * 100, 1)
    total = c["niveles"][-1]
    out = [[{"t": f"Avance del PIM de {a} a {mes}, por nivel de gobierno (ritmo parejo: {_num(parejo)} %). En total, "},
            {"t": f"{_num(total.get('avance'))} %", "b": True}, {"t": f" de S/ {_num(total.get('pim'))} millones:"}]]
    for nombre, f in zip([NIVELES[n] for n in NIVELES], c["niveles"][:3]):
        if f.get("pim") is None:
            continue
        out.append([{"t": nombre, "li": "ul"}, {"t": " — "}, {"t": f"{_num(f.get('avance'))} %", "b": True},
                    {"t": f" de un PIM de S/ {_num(f['pim'])} millones"},
                    {"t": f" (a {mes} de {c['comparar']}: {_num(f['avance_b'])} %)", "s": True} if f.get("avance_b") is not None else {"t": ""}])
    return out


def _item_por_nivel(q, por_nivel, que, real):
    """«Bienes y servicios por nivel de gobierno», «inversión en transporte por nivel»: la genérica o función en cada
    nivel, en el mes y en el acumulado. por_nivel = {código del nivel: cuadros de ese nivel}."""
    c = next(iter(por_nivel.values()))
    a, b, mes = c["anio"], c["comparar"], c["titulo_mes"].lower()
    out = [[{"t": f"{que}, por nivel de gobierno: {mes} de {a} y acumulado de enero a {mes} (variación frente a {b}):"}]]
    for k in NIVELES:
        cx = por_nivel.get(k)
        f, item = fila_de(q, cx) if cx else (None, None)
        if item is None:
            out.append([{"t": NIVELES[k], "li": "ul"}, {"t": " — sin datos de esa partida"}])
            continue
        vm = f["var_mes"] if real else f["var_mes_nominal"]
        va = f["var_acum"] if real else f["var_acum_nominal"]
        out.append([{"t": NIVELES[k], "li": "ul"}, {"t": " — "}, {"t": f"S/ {_num(f['mes_a'])} millones", "b": True},
                    {"t": f" en {mes} ({_var(vm, real)}); "}, {"t": f"S/ {_num(f['acum_a'])} millones", "b": True},
                    {"t": f" en el acumulado ({_var(va, real)})"}])
    return out


def _ultimos_por_nivel(cuadros, sujeto, region, real):
    """«Los últimos N meses, por nivel de gobierno»: la suma de esos meses de cada nivel y del total, con su variación
    frente a los mismos meses del año de comparación y su peso en el total; luego el total mes a mes."""
    c0, c1 = cuadros[0], cuadros[-1]
    nombres = [NIVELES[n] for n in NIVELES]
    total = _suma_meses([c["niveles"][-1] for c in cuadros], real)
    filas = []
    for k, nombre in enumerate(nombres):
        suma, _, var = _suma_meses([c["niveles"][k] for c in cuadros], real)
        pct = suma / total[0] * 100 if total[0] else None
        filas.append([{"t": nombre, "li": "ul"}, {"t": " — "}, {"t": f"S/ {_num(suma)} millones", "b": True},
                      {"t": f", {_var(var, real)}"}] + ([{"t": f" ({_num(pct)} % del total)", "s": True}] if pct is not None else []))
    meses = "; ".join(f"{c['titulo_mes'][:3]}. S/ {_num(c['niveles'][-1]['mes_a'])} mill." for c in cuadros)
    return ([[{"t": f"{sujeto} de {region} por nivel de gobierno {_en_los_meses(c0, c1, len(cuadros))}, frente a "
                    f"{_mismos_meses(c1)}. En total sumó "},
              {"t": f"S/ {_num(total[0])} millones", "b": True}, {"t": f", {_var(total[2], real)} (S/ {_num(total[1])} millones):"}]]
            + filas + [[{"t": f"Total mes a mes: {meses}"}]])


def responder_anual(q, panel, sector, region, desde=None, hasta=None):
    """«¿Cuánto representa cada nivel de gobierno en cada año?», «inversión por año»: cada año del panel (soles
    corrientes), con el peso de cada nivel cuando se pregunta por niveles. El año en curso va hasta su último mes."""
    inv = sector == "inversion"
    sujeto = "la inversión pública" if inv else "el gasto corriente no financiero"
    x = panel.assign(A=panel["P"] // 100, M=panel["P"] % 100)
    if q.get("nivel"):
        x = x[x["NIVEL"] == q["nivel"]]
    anios = sorted(set(x["A"]))
    if desde:
        anios = [a for a in anios if a >= desde]
    if hasta:
        anios = [a for a in anios if a <= hasta]
    if q.get("ultimos_anios"):
        anios = anios[-q["ultimos_anios"]:]
    if not anios:
        return {"parrafos": [[{"t": f"No hay datos anuales de {sujeto} de {region} para esos años."}]], "entendido": {"tema": "Por año"}}
    niveles = q.get("tema") == "niveles" and not q.get("nivel")
    quien = f" ({NIVELES[q['nivel']].lower()})" if q.get("nivel") else ""
    out = [[{"t": (f"Participación de cada nivel de gobierno en {sujeto} de {region}, por año" if niveles
                   else f"{sujeto[:1].upper()}{sujeto[1:]} de {region}{quien}, por año") + " (en soles corrientes):"}]]
    previo, peso = None, {}
    for a in anios:
        y = x[x["A"] == a]
        meses = sorted(set(y["M"]))
        tot = y["MONTO"].sum() / 1e6
        etq = str(a) if meses == list(range(1, 13)) else f"{a} ({MESES_CORTOS[meses[0] - 1].lower()}-{MESES_CORTOS[meses[-1] - 1].lower()})"
        fila = [{"t": etq, "b": True, "li": "ul"}, {"t": " — "}]
        if niveles:
            por = y.groupby("NIVEL")["MONTO"].sum() / 1e6
            peso[a] = {n: (por.get(n, 0) / tot * 100 if tot else None) for n in NIVELES}
            fila.append({"t": " · ".join(f"{CORTO[n]} {_num(peso[a][n])} %" for n in NIVELES if peso[a][n] is not None)})
            fila.append({"t": f" (total S/ {_num(tot)} millones)", "s": True})
        else:
            fila.append({"t": f"S/ {_num(tot)} millones", "b": True})
            if previo and len(meses) == 12 and previo[1] == 12:
                fila.append({"t": f" ({(tot / previo[0] - 1) * 100:+,.1f} % nominal)", "s": True})
        previo = (tot, len(meses))
        out.append(fila)
    if niveles and len(anios) > 1:
        ult, pri = anios[-1], anios[0]
        mayor = lambda a: max(NIVELES, key=lambda n: peso[a][n] or 0)
        frase = f"En {ult}, el mayor peso lo tienen los {NIVELES[mayor(ult)].lower()} ({_num(peso[ult][mayor(ult)])} %)" \
            if mayor(ult) != "E" else f"En {ult}, el mayor peso lo tiene el gobierno nacional ({_num(peso[ult]['E'])} %)"
        if mayor(pri) != mayor(ult):
            frase += f"; en {pri} eran {'los ' + NIVELES[mayor(pri)].lower() if mayor(pri) != 'E' else 'el gobierno nacional'} ({_num(peso[pri][mayor(pri)])} %)"
        out.append([{"t": frase + ". G.N.: Gobierno Nacional; G.R.: Gobiernos Regionales; G.L.: Gobiernos Locales."}])
    elif niveles:
        out.append([{"t": "G.N.: Gobierno Nacional; G.R.: Gobiernos Regionales; G.L.: Gobiernos Locales."}])
    return {"parrafos": out, "entendido": {"departamento": region, "sector": "Inversión pública" if inv else "Gasto corriente no financiero",
                                           "periodo": f"{anios[0]}-{anios[-1]}" if len(anios) > 1 else str(anios[0]),
                                           "nivel": NIVELES[q["nivel"]] if q.get("nivel") else "Los tres niveles",
                                           "tema": "Por nivel y año" if niveles else "Por año"}}


def _lo_que(q, c):
    """«la inversión pública», «la inversión en educación», «el gasto corriente de los gobiernos locales»."""
    inv = c["sector"] == "inversion"
    fila, item = fila_de(q, c)
    que = "la inversión pública" if inv else "el gasto corriente no financiero"
    if item:
        que += f" en {_nombre_item(item, c['sector'])}"
    if c["nivel"]:
        que += f" ({NIVELES[c['nivel']].lower()})"
    return que


def responder_regiones(q, datos, c0):
    """«¿Qué región invierte más?»: datos = [(región, cuadro)] del mismo mes. Ordena por el monto (mes o acumulado) o,
    si se pregunta qué creció o cayó más, por la variación real."""
    k = "acum" if q.get("vista") == "acumulado" else "mes"
    filas = [(r, fila_de(q, c)[0], c) for r, c in datos]
    real = all(c["real"] for _, _, c in filas)
    vkey = f"var_{k}" if real else f"var_{k}_nominal"
    por_var = q.get("por_var")
    clave = (lambda f: f[vkey] if f[vkey] is not None else float("-inf")) if por_var else (lambda f: f[f"{k}_a"])
    menos = q.get("sentido") == "menos"
    filas.sort(key=lambda x: clave(x[1]), reverse=not menos)
    a, b, mes = c0["anio"], c0["comparar"], c0["titulo_mes"].lower()
    cuando = f"de enero a {mes} de {a}" if k == "acum" else f"en {mes} de {a}"
    que = _lo_que(q, c0)
    entendido = {"sector": "Inversión pública" if c0["sector"] == "inversion" else "Gasto corriente no financiero",
                 "periodo": f"{c0['titulo_mes']} {a}", "comparar": str(b), "tema": "Por región"}
    if len(filas) < 2:
        return {"parrafos": [[{"t": f"Solo hay datos de {que} {cuando} para {filas[0][0] if filas else 'ninguna región'}: no hay con qué comparar.".replace(" de el ", " del ")}]],
                "entendido": entendido}
    r1, f1, _ = filas[0]
    suma = sum(f[f"{k}_a"] for _, f, _ in filas) or None
    if por_var:
        cab = [{"t": f"La región donde {que} {'creció más' if not menos else 'creció menos (o cayó más)'} {cuando}: "}, {"t": r1, "b": True},
               {"t": f", {_var(f1[vkey], real)} frente a {b}."}]
    else:
        cab = [{"t": f"La región con {'menos' if menos else 'más'} {que.split(' (')[0].replace('la ', '', 1).replace('el ', '', 1)}"
                     f"{' (' + que.split(' (')[1] if ' (' in que else ''} {cuando}: "}, {"t": r1, "b": True}, {"t": ", con "},
               {"t": f"S/ {_num(f1[f'{k}_a'])} millones", "b": True},
               {"t": f" ({_num(f1[f'{k}_a'] / suma * 100)} % de lo que suman las {EN_LETRAS.get(len(filas), len(filas))} regiones)." if suma else "."}]
    out = [cab]
    for r, f, _ in filas:
        out.append([{"t": r, "li": "ol"}, {"t": " — "}, {"t": f"S/ {_num(f[f'{k}_a'])} millones", "b": True},
                    {"t": f" ({_var(f[vkey], real)} frente a {b})", "s": True}])
    return {"parrafos": out, "entendido": entendido}


def responder_meses(q, datos, region, anio):
    """«¿En qué mes se invirtió más?»: datos = [(mes, cuadro)] de un año; ordena los meses por su monto."""
    vals = [(m, fila_de(q, c)[0]["mes_a"]) for m, c in datos]
    vals = [(m, v) for m, v in vals if v is not None]
    c0 = datos[-1][1] if datos else None
    entendido = {"departamento": region, "periodo": str(anio), "tema": "Por mes"}
    if not vals:
        return {"parrafos": [[{"t": f"No hay meses con datos en {anio}."}]], "entendido": entendido}
    entendido["sector"] = "Inversión pública" if c0["sector"] == "inversion" else "Gasto corriente no financiero"
    menos = q.get("sentido") == "menos"
    orden = sorted(vals, key=lambda x: x[1], reverse=not menos)
    m1, v1 = orden[0]
    empate = sorted(m for m, v in orden if abs(v - v1) < 1e-9)
    if len(empate) == len(vals) and len(vals) > 1:
        return {"parrafos": [[{"t": f"Todos los meses de {anio} con datos tienen el mismo monto: "}, {"t": f"S/ {_num(v1)} millones", "b": True},
                              {"t": "."}]], "entendido": entendido}
    hasta = "de todo el año" if vals[-1][0] == 12 and len(vals) == 12 else f"de {MESES[vals[0][0] - 1].lower()} a {MESES[vals[-1][0] - 1].lower()}"
    prom = sum(v for _, v in vals) / len(vals)
    que = _lo_que(q, c0)
    out = [[{"t": f"El mes con {'menos' if menos else 'más'} {que.split(' (')[0].replace('la ', '', 1).replace('el ', '', 1)} de {region} en {anio} ({hasta}): "},
            {"t": MESES[m1 - 1].lower() if len(empate) == 1 else ", ".join(MESES[m - 1].lower() for m in empate[:-1]) + " y "
                  + MESES[empate[-1] - 1].lower() + " (empatados)", "b": True}, {"t": ", con "}, {"t": f"S/ {_num(v1)} millones", "b": True},
            {"t": f" (el promedio mensual fue S/ {_num(prom)} millones)." if len(vals) > 1 else "."}]]
    if len(vals) > 1:
        out.append([{"t": "Los meses, de mayor a menor:" if not menos else "Los meses, de menor a mayor:"}])
        out += [[{"t": MESES[m - 1], "li": "ol"}, {"t": " — "}, {"t": f"S/ {_num(v)} millones", "b": True}] for m, v in orden]
    return {"parrafos": out, "entendido": entendido}


def _variaciones(v, vista, nivel):
    comp = next((x for x in v["comparaciones"] if x["clave"] == ("mes" if vista == "mes" else "acumulado")), v["comparaciones"][-1])
    nombre = f"{NIVELES[nivel]} · por función" if nivel else "Todos los niveles (nivel · función)"
    bloque = next((x for x in comp["bloques"] if x["nombre"] == nombre), None)
    if bloque is None or bloque.get("sin_datos"):
        return [[{"t": f"No hay datos suficientes para las principales variaciones ({comp['titulo']})."}]]
    def nombre_de(item):
        partes = [re.sub(r"\b\d+\s*:\s*", "", x).strip() for x in str(item).split("·")]
        return " · ".join(x if re.fullmatch(r"(G\.[NRL]\.)", x) else x[:1] + x[1:].lower() for x in partes)
    lista = lambda filas: "; ".join(f"{nombre_de(f['item'])} ({'+' if f['dif'] >= 0 else '−'}S/ {_num(abs(f['dif']))} mill.)" for f in filas[:3])
    todas = bloque["aumentos"] + bloque["caidas"]
    sube = sorted([f for f in todas if f["dif"] > 0], key=lambda f: -f["dif"])
    baja = sorted([f for f in todas if f["dif"] < 0], key=lambda f: f["dif"])
    out = [[{"t": f"Principales variaciones en soles corrientes, {comp['titulo']}:"}]]
    out.append([{"t": "Mayores aumentos: ", "b": True}, {"t": (lista(sube) if sube else "ninguno") + "."}])
    out.append([{"t": "Mayores caídas: ", "b": True}, {"t": (lista(baja) if baja else "ninguna") + "."}])
    return out


# ── nombres de proyectos del MEF (en mayúsculas y sin tildes) a texto legible ──
_TILDES = {"educacion": "educación", "ampliacion": "ampliación", "creacion": "creación", "instalacion": "instalación",
           "rehabilitacion": "rehabilitación", "construccion": "construcción", "recuperacion": "recuperación",
           "adquisicion": "adquisición", "renovacion": "renovación", "institucion": "institución", "atencion": "atención",
           "proteccion": "protección", "prevencion": "prevención", "gestion": "gestión", "electrificacion": "electrificación",
           "transitabilidad": "transitabilidad", "via": "vía", "vias": "vías", "vehicular": "vehicular", "peatonal": "peatonal",
           "basica": "básica", "publica": "pública", "publico": "público", "publicos": "públicos", "deportiva": "deportiva",
           "academica": "académica", "tecnica": "técnica", "tecnico": "técnico", "electrico": "eléctrico", "energia": "energía",
           "rio": "río", "aguas": "aguas", "potable": "potable", "sanitaria": "sanitaria", "medico": "médico", "medica": "médica",
           "unica": "única", "ruta": "ruta", "pais": "país", "region": "región", "regional": "regional", "jose": "José",
           "maria": "María", "raul": "Raúl", "ramon": "Ramón", "jesus": "Jesús", "tecnologico": "tecnológico", "camara": "cámara", "tomas": "tomás", "martin": "martín",
           "maranon": "marañón", "peru": "Perú", "lopez": "lópez", "garcia": "garcía", "rodriguez": "rodríguez"}
_SIGLAS = {"i.e.", "i.e", "ie", "iiee", "ii.ee.", "ugel", "ebr", "ebe", "cetpro", "iest", "iestp", "c.p.", "cp", "aa.hh.", "aahh",
           "pronoei", "unap", "essalud", "minsa", "minedu", "mtc", "ptar", "ptap", "pip", "snip", "iirsa", "ii", "iii", "iv"}
# después de estas palabras va un nombre propio (con mayúscula)
_ANTES_DE_NOMBRE = {"distrito", "provincia", "departamento", "region", "localidad", "comunidad", "caserio", "centro", "poblado",
                    "ciudad", "sector", "asentamiento", "humano", "rio", "carretera", "tramo", "puente", "hospital", "ugel",
                    "nativa", "campesina", "calle", "jiron", "avenida", "pasaje", "barrio", "anexo", "cuenca", "lago", "quebrada",
                    "i.e.", "ie", "institucion", "educativa", "colegio"}
_PROPIOS = {w for n in DEPARTAMENTOS.values() for w in _norm(n).split() if len(w) > 3} | {"iquitos", "nauta", "yurimaguas", "pucallpa", "tarapoto",
            "moyobamba", "requena", "contamana", "caballococha", "amazonas", "maynas", "ucayali", "maranon", "napo", "nanay", "itaya",
            "putumayo", "mariscal", "ramon", "castilla", "datem", "alto", "loreto", "san", "martin", "juan", "pablo", "tomas", "victor"}


def nombre_proyecto(n):
    """«MEJORAMIENTO DE LA I.E. 60245 - DISTRITO DE SAN PABLO» -> «Mejoramiento de la I.E. 60245 - distrito de San Pablo»:
    en minúsculas con tildes, siglas en mayúsculas y nombres propios con mayúscula."""
    palabras = str(n).strip().split()
    out, propio = [], False
    for k, w in enumerate(palabras):
        b = _norm(w)
        nucleo = b.strip(",;:()-")
        if nucleo in _SIGLAS or (any(c.isdigit() for c in nucleo) and any(c.isalpha() for c in nucleo)):
            out.append(w.upper())
        else:
            x = b.replace(nucleo, _TILDES.get(nucleo, nucleo)) if nucleo else b
            if "-" in nucleo.strip("-"):              # «iquitos-nauta» -> «Iquitos-Nauta»
                x = "-".join(y[:1].upper() + y[1:] if y in _PROPIOS else y for y in x.split("-"))
            tras_guion = k > 0 and palabras[k - 1] == "-"
            if k == 0 or ((nucleo in _PROPIOS or propio or tras_guion) and nucleo not in _ANTES_DE_NOMBRE
                          and nucleo not in ("de", "del", "la", "las", "los", "y", "en", "-")):
                x = x[:1].upper() + x[1:] if x[:1].isalpha() else x[:1] + x[1:2].upper() + x[2:]
            out.append(x)
        # tras «distrito de», «provincia de»… lo que sigue es nombre propio hasta una coma, un guion o «, provincia…»
        if nucleo in _ANTES_DE_NOMBRE:
            propio = True
        elif nucleo in ("de", "del", "la"):
            pass
        elif w.endswith(",") or nucleo in ("-", "y") or not nucleo:
            propio = False
    return " ".join(out)


def responder_proyectos(j, region, nivel=None, sentido=None):
    """Los proyectos detrás de la variación de la inversión (salida de /v1/proyectos): la función que más explica la
    variación (de todos los niveles, o del nivel pedido) y sus proyectos con mayor devengado. sentido: «crecio» o «cayo»
    si la pregunta pide la mayor subida o la mayor caída; si no, la mayor variación en valor absoluto. Las listas van
    como párrafos cuyo primer trozo lleva «li» (la página los muestra como lista numerada o con viñetas)."""
    mill = lambda v: f"S/ {abs(v) / 1e6:,.1f} mill."
    firma = lambda v: ("+" if v >= 0 else "−") + mill(v)
    p = int(j["periodo"][:4]) * 100 + int(j["periodo"][5:])
    mes, a = MESES[p % 100 - 1].lower(), p // 100
    largo = {"GOBIERNO NACIONAL": "Gobierno Nacional", "GOBIERNO REGIONAL": "Gobierno Regional", "GOBIERNOS LOCALES": "Gobiernos locales"}
    niveles = [n for n in j["proyectos"] if not nivel or n["nivel"] == {"E": "GOBIERNO NACIONAL", "R": "GOBIERNO REGIONAL", "M": "GOBIERNOS LOCALES"}[nivel]]
    niveles = niveles or j["proyectos"]
    entendido = {"departamento": region, "sector": "Inversión pública", "periodo": f"{MESES[p % 100 - 1]} {a}", "comparar": str(a - 1),
                 "nivel": NIVELES.get(nivel) if nivel else None, "tema": "Proyectos"}
    par = [[{"t": f"Variación de la inversión de {region}, {mes} de {a} frente a {mes} de {a - 1}:"}]]
    par += [[{"t": f"{largo.get(n['nivel'], n['nivel'])}: ", "li": "ul"}, {"t": firma(n["diferencia"]), "b": True}] for n in j["proyectos"]]
    funciones = [(n, f) for n in niveles for f in n["funciones"]]
    if not funciones:
        par.append([{"t": "No hay funciones con proyectos consultados para ese nivel ("
                          + "; ".join(f"{largo.get(n['nivel'], n['nivel'])}: {(n.get('nota') or 'sin funciones').lower()}" for n in niveles) + ")."}])
        return {"parrafos": par, "entendido": entendido}
    if sentido in ("crecio", "cayo") and any((x[1]["diferencia"] > 0) == (sentido == "crecio") for x in funciones):
        funciones = [x for x in funciones if (x[1]["diferencia"] > 0) == (sentido == "crecio")]
    n, f = max(funciones, key=lambda x: abs(x[1]["diferencia"]))
    quien = largo.get(n["nivel"], n["nivel"])
    que = {"crecio": "El mayor aumento", "cayo": "La mayor caída"}.get(sentido, "La mayor variación")
    par.append([{"t": f"{que} la explica la función "}, {"t": _nombre_funcion(f["funcion"]), "b": True},
                {"t": f" ({quien.lower() if quien.startswith('Gobiernos') else quien}): {firma(f['diferencia'])}, de {mill(f['anterior'])} a {mill(f['actual'])}."}])
    if f["proyectos"]:
        cuando = "de este año" if f["diferencia"] >= 0 else "del año anterior, porque la función cayó"
        par.append([{"t": f"Sus proyectos con mayor devengado {cuando}:"}])
        for x in f["proyectos"][:3]:
            extra = " · ".join(filter(None, [f"{x['pct']:,.1f} % de la función" if x.get("pct") is not None else None, f"cód. {x['codigo']}"]))
            par.append([{"t": nombre_proyecto(x["proyecto"]), "li": "ol"}, {"t": " — "}, {"t": mill(x["devengado"]), "b": True}, {"t": f" ({extra})", "s": True}])
    else:
        par.append([{"t": f["nota"] or "No hay proyectos consultados para esa función."}])
    otras = sorted([x for x in funciones if x[1] is not f], key=lambda x: -abs(x[1]["diferencia"]))
    if otras:
        par.append([{"t": "Otras funciones que explican la variación:"}])
        par += [[{"t": f"{_nombre_funcion(x[1]['funcion'])} ({largo.get(x[0]['nivel'], x[0]['nivel']).lower()}): ", "li": "ul"},
                 {"t": firma(x[1]["diferencia"]), "b": True}] for x in otras[:3]]
    return {"parrafos": par, "entendido": {**entendido, "detalle": _nombre_funcion(f["funcion"])}}


def sugerencias(sector):
    return EJEMPLOS if sector != "gasto" else [EJEMPLOS[1], EJEMPLOS[5], EJEMPLOS[0], "Gasto en bienes y servicios de los gobiernos locales"]


__all__ = ["entender", "responder", "buscar_item", "sugerencias", "CORTO", "MESES"]
