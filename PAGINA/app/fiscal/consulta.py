"""Consulta fiscal sin IA: lee una pregunta escrita en palabras sencillas («inversión de Loreto en octubre de 2026»,
«gasto en personal del gobierno regional, acumulado») y responde con las mismas cifras de los cuadros de ejecución.

No hay modelo de lenguaje: el texto se recorre con reglas fijas (departamento, gasto o inversión, mes y año, año de
comparación, nivel de gobierno, función o genérica, avance del PIM, principales variaciones). Lo que no se reconoce se
deja de lado y la respuesta dice qué se entendió, así la persona ve si la pregunta se leyó bien. Las cifras salen de
`ejecucion.cuadros` y `ejecucion.variaciones`, las mismas funciones de la pestaña «Cuadros»: nunca se inventan.
"""
import re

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
_INVERSION = r"\b(inversion(es)?|obras?|proyectos?|pim|avance|funcion(es)?|capital)\b"
_GASTO = r"\b(gasto( corriente)?|corriente|planillas?|remuneraciones?|sueldos?|pensiones?|bienes y servicios|generica)\b"
_VARIACIONES = r"\b(variacion(es)? principales?|principales variaciones|aumentos?|caidas?|subio|subieron|bajo|bajaron|cayo|cayeron|explica|explican|mayores|top)\b"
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
EJEMPLOS = ["Inversión de Loreto en octubre de 2026", "Gasto en personal del gobierno regional, acumulado",
            "Avance del PIM de los gobiernos locales", "Inversión en transporte 2026 vs 2024",
            "Principales variaciones de la inversión", "Gasto corriente de Ucayali en junio"]


def _palabras(t):
    return re.findall(r"[a-z0-9ñ]+", t)


def _departamento(t):
    for cod, nombre in sorted(DEPARTAMENTOS.items(), key=lambda x: -len(x[1])):     # «SAN MARTÍN» antes que «MARTÍN»…
        if cod in ("98", "99"):
            continue
        if re.search(rf"\b{re.escape(_norm(nombre))}\b", t):
            return cod
    return None


def entender(texto, departamento=None, sector=None):
    """Lo que pide la pregunta. departamento y sector: los de la página abierta (se usan si la pregunta no los dice)."""
    t = _norm(texto).replace("–", "-")
    q = {"texto": (texto or "").strip(), "departamento": _departamento(t) or departamento, "sector": None, "mes": None,
         "anio": None, "comparar": None, "nivel": None, "item": None, "tema": None, "vista": None}
    inv, gas = re.search(_INVERSION, t), re.search(_GASTO, t)
    q["sector"] = "inversion" if inv and not gas else "gasto" if gas and not inv else sector if not inv else "inversion"
    for k, regla in _NIVEL_REGLAS:
        if re.search(regla, t):
            q["nivel"] = k
            break
    meses = [_MES_PALABRA[w] for w in _palabras(t) if w in _MES_PALABRA]
    if meses:
        q["mes"] = meses[-1]                         # «de enero a octubre»: el último mes nombrado, en acumulado
        if len(meses) > 1:
            q["vista"] = "acumulado"
    anios = [int(a) for a in re.findall(r"\b(20\d{2}|19\d{2})\b", t)]
    if anios:
        # «2026 vs 2024», «2024 contra 2026», «comparado con 2024»: el año mayor es el que se mira; el menor, la comparación
        if len(anios) >= 2:
            q["anio"], q["comparar"] = max(anios), min(anios)
        else:
            q["anio"] = anios[0]
            m = re.search(r"\b(vs\.?|versus|contra|comparad[oa] con|respecto (a|al|de)|frente a)\s+(?:el\s+)?(?:ano\s+)?(\d{4})", t)
            if m:
                q["comparar"], q["anio"] = int(m.group(3)), None
    if re.search(_VARIACIONES, t):
        q["tema"] = "variaciones"
        q["sector"] = "inversion"
    elif re.search(_AVANCE, t):
        q["tema"] = "avance"
        q["sector"] = "inversion"
    if re.search(_ACUMULADO, t) or q["vista"]:
        q["vista"] = "acumulado"
    elif re.search(r"\b(en el mes|del mes|mensual|solo el mes)\b", t):
        q["vista"] = "mes"
    vistas = [_SINONIMOS.get(w, w) for w in _palabras(t)]
    q["item"] = [w for w in vistas if any(w == v or (len(w) >= 5 and v.startswith(w)) or w.startswith(v) for v in _VOCABULARIO)] or None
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


def responder(q, c, region, v=None):
    """Texto de la respuesta: lista de párrafos (cada uno, lista de trozos {t, b?} para poner en negrita las cifras),
    más lo que se entendió. c: salida de ejecucion.cuadros (ya con el nivel pedido). v: de ejecucion.variaciones."""
    inv = c["sector"] == "inversion"
    real = c["real"]
    a, b, mes = c["anio"], c["comparar"], c["titulo_mes"].lower()
    m3 = MESES_CORTOS[int(c["periodo"][5:]) - 1]
    quien = c["nivel_nombre"].lower() if c["nivel"] else "los tres niveles de gobierno"
    sujeto = "La inversión pública" if inv else "El gasto corriente no financiero"
    fila, item = None, None
    if q.get("item"):
        item = buscar_item(q["item"], c["detalle"])
        fila = item
    if fila is None:
        fila = next((f for f in c["niveles"] if f["nombre"] == c["nivel_nombre"]), None) if c["nivel"] else c["niveles"][-1]
    va = fila["var_acum"] if real else fila["var_acum_nominal"]
    vm = fila["var_mes"] if real else fila["var_mes_nominal"]
    que = f"{sujeto} de {region} en {_nombre_item(item, c['sector'])}" if item else f"{sujeto} de {region}"
    parrafos = []
    mes_p = [{"t": f"{que} ({quien}) sumó "}, {"t": f"S/ {_num(fila['mes_a'])} millones", "b": True},
             {"t": f" en {mes} de {a}, {_var(vm, real)} respecto a {mes} de {b} (S/ {_num(fila['mes_b'])} millones)."}]
    acum_p = [{"t": f"En el acumulado de enero a {mes} de {a} suma "}, {"t": f"S/ {_num(fila['acum_a'])} millones", "b": True},
              {"t": f", {_var(va, real)} frente al mismo periodo de {b} (S/ {_num(fila['acum_b'])} millones)."}]
    if q.get("vista") == "acumulado":
        acum_p[0]["t"] = f"{que} ({quien}) suma "
        acum_p[-1]["t"] = f" de enero a {mes} de {a}, {_var(va, real)} frente a Ene.-{m3} de {b} (S/ {_num(fila['acum_b'])} millones)."
        parrafos += [acum_p, [{"t": f"Solo en {mes} de {a}: S/ {_num(fila['mes_a'])} millones ({_var(vm, real)})."}]]
    else:
        parrafos += [mes_p, acum_p]
    if inv and fila.get("pim") is not None:
        parejo = round(int(c["periodo"][5:]) / 12 * 100, 1)
        av = fila.get("avance")
        juicio = "" if av is None else " por encima del" if av > parejo + 2 else " por debajo del" if av < parejo - 2 else " cerca del"
        parrafos.append([{"t": f"El PIM de {a} es S/ {_num(fila['pim'])} millones y su avance a {mes} es de "},
                         {"t": f"{_num(av)} %", "b": True},
                         {"t": f",{juicio} ritmo parejo ({_num(parejo)} %)" if juicio else ""},
                         {"t": f"; a {mes} de {b} era {_num(fila.get('avance_b'))} %." if fila.get("avance_b") is not None else "."}])
    if not inv and not c["nivel"] and not item:
        partes = ", ".join(f"{p['nivel']} {_num(p['pct'])} %" for p in c["participacion"])
        parrafos.append([{"t": f"Participación de cada nivel en el acumulado: {partes}."}])
    if item is None and q.get("item") and q["tema"] is None:
        parrafos.append([{"t": "No encontré la " + ("función" if inv else "genérica") + f" «{' '.join(q['item'])}» en los datos: muestro el total."}])
    if v and q.get("tema") == "variaciones":
        parrafos += _variaciones(v, q.get("vista"), c["nivel"])
    if not real:
        parrafos.append([{"t": "Variación nominal: falta el IPC de Lima de algún mes para deflactar."}])
    entendido = {"departamento": region, "sector": "Inversión pública" if inv else "Gasto corriente no financiero",
                 "periodo": f"{c['titulo_mes']} {a}", "comparar": str(b), "nivel": c["nivel_nombre"] if c["nivel"] else "Los tres niveles",
                 "detalle": (_nombre_funcion(item["nombre"]) if inv else _sin_codigo(item["nombre"])) if item else None, "tema": {"variaciones": "Principales variaciones", "avance": "Avance del PIM"}.get(q.get("tema"))}
    return {"parrafos": parrafos, "entendido": entendido}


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


def sugerencias(sector):
    return EJEMPLOS if sector != "gasto" else [EJEMPLOS[1], EJEMPLOS[5], EJEMPLOS[0], "Gasto en bienes y servicios de los gobiernos locales"]


__all__ = ["entender", "responder", "buscar_item", "sugerencias", "CORTO", "MESES"]
