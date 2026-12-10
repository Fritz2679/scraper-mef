"""Asistente por sectores, sin IA: responde con las cifras de los cuadros del sector que se mira (pesca, hidrocarburos,
manufactura, empleo, exportaciones, importaciones; el gasto y la inversión los responde `fiscal.consulta`).

La pregunta se lee con reglas fijas: el sector (por sus palabras: «petróleo», «exportaciones», «empleo»… o, si no las
dice, el de la página abierta), la región, el mes y el año, el acumulado y la fila del cuadro («Lote 95», «boquichico»,
«productos tradicionales»). Las cifras salen de las mismas funciones de la pestaña «Cuadros»: nunca se inventan.
Cada cuadro se pasa a una forma común (`filas`), así la redacción es una sola para todos los sectores.
"""
import re

from . import lexico
from .fiscal.consulta import _CONOCIDAS, _MES_PALABRA, EN_LETRAS, VARIACIONES, _palabras, corregir, ultimos_meses
from .fiscal.ejecucion import MESES, _norm

# orden de búsqueda: lo más específico primero («exportaciones de petróleo» es exportaciones; «inversión en pesca» es
# inversión; «empleo en manufactura» es empleo)
REGLAS = [("expo", r"\b(exportaciones?|exporta(do|dos|ron|mos)?|ventas al exterior|fob)\b"),
          ("impo", r"\b(importaciones?|importa(do|dos|ron)?|compras al exterior)\b"),
          ("fiscal", r"\b(inversion(es)?|gastos?( corriente)?|presupuesto|pim|devengado|ejecucion|obras|proyectos?)\b"),
          ("empleo", r"\b(empleos?|trabajadores|empleados|asalariados|puestos de trabajo|planilla electronica)\b"),
          ("manu", r"\b(manufactura|manufacturer[oa]s?|industrial|ivf|refinacion|fabricacion)\b"),
          ("hidro", r"\b(hidrocarburos?|petroleo|crudo|gas natural|gas|lgn|liquidos|lotes?|barriles|canon|sobrecanon)\b"),
          ("pesca", r"\b(pesca|pesquer[oa]s?|peces|pescados?|desembarques?|ornamentales?|acuicultura|especies?)\b")]
NOMBRE = {"pesca": "Pesca", "hidro": "Hidrocarburos", "manu": "Manufactura", "empleo": "Empleo", "expo": "Exportaciones",
          "impo": "Importaciones", "gasto": "Gasto corriente no financiero", "inversion": "Inversión pública"}
SECTORES = tuple(NOMBRE)
DE = {"pesca": "la pesca", "hidro": "los hidrocarburos", "manu": "la manufactura", "empleo": "el empleo",
      "expo": "las exportaciones", "impo": "las importaciones"}
# lo que dice el saludo de cada sector: «Puedo darte …»
QUE = {"pesca": "el valor bruto de la producción pesquera, el desembarque por estado y especie y los peces ornamentales",
       "hidro": "la producción fiscalizada de petróleo, gas natural y LGN por lote, y el canon y sobrecanon transferido",
       "manu": "el índice de volumen físico manufacturero: el sector, la manufactura primaria y no primaria y cada rama",
       "empleo": "el empleo formal privado (trabajadores en planilla) por rama de actividad",
       "expo": "las exportaciones FOB por grupo de productos (tradicionales y no tradicionales)",
       "impo": "las importaciones FOB por uso o destino económico"}
# palabras que nombran el sector o el cuadro entero: valen poco al buscar la fila («exportaciones de petróleo» es la
# fila del petróleo, no la del total de exportaciones)
_DEBILES = {"total", "sector", "produccion", "productos", "valor", "bruto", "desembarque", "estado", "otros", "otras", "bienes", "lote"}
# palabras que solo nombran el sector de la pregunta: no se usan para buscar la fila («empleo en manufactura» busca
# «manufactura» en el cuadro de empleo; «manufactura» sola, en su propio cuadro, es el total)
_DEL_SECTOR = {"pesca": {"pesca", "pesquera", "pesquero", "pesqueros", "produccion"},
               "hidro": {"hidrocarburos", "hidrocarburo", "produccion", "fiscalizada"},
               "manu": {"manufactura", "manufacturera", "manufacturero", "industria", "industrial", "ivf", "indice", "produccion", "sector"},
               "empleo": {"empleo", "empleos", "formal", "privado", "trabajadores", "empleados", "asalariados", "planilla"},
               "expo": {"exportaciones", "exportacion", "exporta", "exportado", "exportados", "exportaron", "fob", "ventas", "exterior"},
               "impo": {"importaciones", "importacion", "importa", "importado", "importados", "importaron", "fob", "compras", "exterior"}}
# palabras de la pregunta que no nombran una fila (para avisar «no encontré …» solo con las que sí parecían nombrarla)
_NO_FILA = {"de", "del", "la", "las", "los", "el", "en", "y", "o", "a", "al", "que", "cuanto", "cuanta", "cuantos", "como", "cual",
            "fue", "es", "son", "por", "para", "con", "mes", "ano", "anos", "ultimo", "dame", "quiero", "saber", "ver", "hay", "cuando",
            "mas", "menos", "region", "departamento", "acumulado", "acumulada", "mensual", "vs", "versus", "contra", "frente",
            "comparado", "respecto", "variacion", "variaciones", "principales", "mayores", "aumentos", "caidas", "subio", "bajo",
            "cayo", "crecio", "creció", "datos", "dato", "cifra", "cifras", "lo", "va", "hasta", "desde", "entre", "su", "sus",
            "muestrame", "dime", "explica", "explican", "nivel", "niveles", "cuadro", "cuadros", "volumen", "fisico", "indice",
            "millones", "miles", "toneladas", "barriles", "trabajadores", "fob", "us", "soles", "ventas", "exterior", "ultimos",
            "ultimas", "ultimo", "meses", "trimestre", "semestre", "tres", "cuatro", "cinco", "seis"}


def sector_de(texto):
    """El sector que nombra la pregunta («fiscal» para gasto o inversión) o None."""
    t, _ = corregir(texto)
    return next((s for s, r in REGLAS if re.search(r, t)), None)


def _bonito(nombre):
    """«PRODUCTOS TRADICIONALES» -> «Productos tradicionales»; deja los nombres ya escritos con mayúsculas propias."""
    n = re.sub(r"\s*\d/\s*$", "", str(nombre)).strip()
    return n[:1] + n[1:].lower() if n.isupper() else n


def _minus(n):
    return n if n[:2].isupper() else n[:1].lower() + n[1:]


def filas(sector, c):
    """El cuadro del sector en forma común: lista de filas {nombre, sujeto, palabras, unidad, fmt, mes_a, mes_b, var_mes,
    acum_a, acum_b, var_acum, contrib_mes, contrib_acum, total, hoja} y los datos del periodo {anio, comparar, mes}."""
    out = []
    a, b = c["anio"], c.get("comparar") or c["anio"] - 1

    def fila(nombre, sujeto, palabras, unidad, f, total=False, hoja=True, **k):
        out.append({"nombre": nombre, "sujeto": sujeto, "palabras": set(_palabras(_norm(palabras))), "unidad": unidad,
                    "mes_a": f.get("mes_a"), "mes_b": f.get("mes_b"), "var_mes": f.get("var_mes"), "acum_a": f.get("acum_a"),
                    "acum_b": f.get("acum_b"), "var_acum": f.get("var_acum"), "contrib_mes": f.get("contrib_mes"),
                    "contrib_acum": f.get("contrib_acum"), "total": total, "hoja": hoja and not total, **k})

    if sector == "pesca":
        for i, f in enumerate(c["filas"]):
            n = _bonito(f["nombre"])
            u = f.get("unidad") or ""
            sujeto = "El valor bruto de la producción pesquera" if i == 0 else n
            fila(n, sujeto, n, u, f, total=i == 0, hoja=f.get("nivel", 0) > 0 and u == "t")
    elif sector == "hidro":
        for k, bl in enumerate(c["bloques"]):
            prod = bl["producto"]
            for f in bl["filas"]:
                g = {"mes_a": f["mes"], "mes_b": f["mes_anterior"], "acum_a": f["acum"], "acum_b": f["acum_anterior"],
                     "var_mes": f["var_mes"], "var_acum": f["var_acum"]}
                if f["lote"] == "Total":
                    fila(f"{prod}: total", f"La producción de {_minus(prod)}", f"{prod} total", bl["unidad"], g, total=k == 0, hoja=False,
                         principal=True)
                else:
                    fila(f"{prod}: {f['lote']}", f"La producción de {_minus(prod)} del {f['lote']}", f"{prod} {f['lote']}", bl["unidad"], g)
        cn = c.get("canon")
        if cn:
            g = {"acum_a": cn["acum"], "acum_b": cn["acum_anterior"] or None, "var_acum": cn["var_acum"]}
            if cn["ultimo"] == c["periodo"] and cn["meses"]:
                g["mes_a"] = cn["meses"][-1]["valor"]
            fila("Canon y sobrecanon petrolero", "El canon y sobrecanon petrolero transferido a {r}", "canon sobrecanon petrolero transferido",
                 "millones de S/", g, hoja=False, canon=cn)
    elif sector == "manu":
        for f in c["cuadro"]:
            n = _bonito(f["nombre"])
            total = bool(f.get("total")) or _norm(n) == "sector manufactura"
            sujeto = "La producción manufacturera" if total else f"La rama {n}" if f.get("nivel", 0) > 0 else f"La {_minus(n)}"
            fila(n, sujeto, n, "índice", f, total=total, hoja=f.get("nivel", 0) > 0)
    elif sector in ("expo", "impo"):
        que = "exportaciones" if sector == "expo" else "importaciones"
        for f in c["sintesis"]:
            n = _bonito(f["nombre"])
            total = bool(f.get("total"))
            sujeto = f"Las {que}" if total else f"Las {que} de {_minus(n)}"
            fila(n, sujeto, n, "millones de US$", f, total=total, hoja=f.get("nivel", 0) > 0)
    elif sector == "empleo":
        for f in c["cuadro"]:
            n = f["rama"]
            total = n == "Total"
            g = {"mes_a": f["mes"], "mes_b": f["mes_anterior"], "var_mes": f["var_mes"]}
            fila(n, "El empleo formal privado" if total else f"El empleo formal privado en {_minus(n)}", n, "trabajadores", g,
                 total=total, diciembre=f.get("diciembre"), var_dic=f.get("var_dic"))
    return out, {"anio": a, "comparar": b, "mes": int(c["periodo"][5:]), "dec": c.get("dec")}


def buscar(palabras, lista):
    """La fila que nombra la pregunta, o None. Cada palabra que coincide suma 1 (½ si es de las que nombran el cuadro
    entero); cada palabra de la fila que la pregunta no dice resta un poco, para preferir la fila más justa
    («manufactura primaria» no es «manufactura no primaria»)."""
    mejor, puntos = None, 0.0
    for f in lista:
        p = 0.0
        for w in palabras:
            if any(w == n or (len(w) >= 5 and n.startswith(w)) or (len(n) >= 5 and len(w) >= 4 and w.startswith(n)) for n in f["palabras"]):
                p += 0.5 if w in _DEBILES else 1
        if p <= 0:
            continue
        p -= 0.1 * len([n for n in f["palabras"] if n not in palabras])
        if p > puntos:
            mejor, puntos = f, p
    return mejor


def vocabulario(lista):
    """Las palabras de las filas, para corregir errores de escritura en sus nombres («boquichco», «tradicinales»)."""
    return {w for f in lista for w in f["palabras"] if len(w) >= 4 and not w.isdigit()}


# ── redacción ──
def _n(v, dec):
    return "n.d." if v is None else f"{v:,.{dec}f}"


def _valor(v, f, dec):
    u = f["unidad"]
    if u == "índice":
        return f"índice {_n(v, 1)}"
    if u == "millones de US$":
        return f"US$ {_n(v, dec if dec is not None else 1)} millones"
    if u == "millones de S/":
        return f"S/ {_n(v, 1)} millones"
    if u == "trabajadores":
        return f"{_n(v, 0)} trabajadores"
    if u == "unidades":
        return f"{_n(v, 0)} unidades"
    return f"{_n(v, 1)} {u}".strip()


def _var(v):
    if v is None:
        return "sin variación calculable"
    if abs(v) < 0.05:
        return "sin variación"
    return f"{'un aumento' if v > 0 else 'una caída'} de {abs(v):,.1f} %"


def responder(q, sector, c, region, serie=None):
    """Párrafos de la respuesta (listas de trozos {t, b?}) y lo que se entendió. q: salida de `entender`."""
    lista, per = filas(sector, c)
    a, b, m = per["anio"], per["comparar"], per["mes"]
    mes, dec = MESES[m - 1].lower(), per["dec"]
    palabras = [w for w in q["palabras"] if w not in _DEL_SECTOR.get(sector, ())]
    f = buscar(palabras, lista)
    no_hallado = None
    if f is None:
        sueltas = [w for w in palabras if w not in _NO_FILA and w not in _CONOCIDAS and len(w) >= 4 and not w.isdigit()]
        f = next((x for x in lista if x["total"]), lista[0])
        if sueltas and q["tema"] != "variaciones":
            no_hallado = " ".join(sueltas)
    par = []
    if q["tema"] == "variaciones":
        par += _variaciones(lista, q["vista"], per, region, sector)
    elif serie and len(serie) > 1:
        par += _ultimos(f, serie, region, dec)
    else:
        par += _parrafos(f, per, region, q["vista"], dec)
        if f["total"] and sector == "hidro":                        # los otros productos (gas natural, LGN)
            for x in lista:
                if x.get("principal") and x is not f:
                    par.append([{"t": f"{x['sujeto']}: "}, {"t": _valor(x["acum_a"], x, dec), "b": True},
                                {"t": f" de enero a {mes} de {a} ({_var(x['var_acum'])})."}])
    if q.get("ultimos") and q["tema"] is None and len(serie or []) < q["ultimos"]:
        par.append([{"t": f"Solo hay datos de {len(serie or [])} de los últimos {EN_LETRAS.get(q['ultimos'], q['ultimos'])} meses en el cuadro"
                          + (": muestro el último mes." if len(serie or []) <= 1 else ".")}])
    if no_hallado:
        par.append([{"t": f"No encontré «{no_hallado}» en el cuadro: muestro {'el total' if f['total'] else f['nombre']}."}])
    if sector == "hidro" and c.get("parcial"):
        par.append([{"t": "El último mes es parcial: la suma de la producción diaria aún no cubre el mes entero."}])
    entendido = {"departamento": region, "sector": NOMBRE[sector], "periodo": f"{MESES[m - 1]} {a}", "comparar": str(b),
                 "detalle": None if f["total"] or q["tema"] == "variaciones" else f["nombre"], "tema": "Principales variaciones" if q["tema"] == "variaciones" else None}
    return {"parrafos": par, "entendido": entendido}


def fila_de(q, sector, c):
    """El nombre de la fila que pide la pregunta en el cuadro c (para buscar la misma en los cuadros de otros meses)."""
    lista, _ = filas(sector, c)
    f = buscar([w for w in q["palabras"] if w not in _DEL_SECTOR.get(sector, ())], lista) or next((x for x in lista if x["total"]), lista[0])
    return f["nombre"]


def _ultimos(f, serie, region, dec):
    """«Los últimos N meses»: serie = [(etiqueta del mes, fila de ese mes)]. Producción, valores y montos se suman;
    el índice manufacturero y el número de trabajadores se promedian (no se suman)."""
    n = len(serie)
    suma = f["unidad"] not in ("índice", "trabajadores")
    a = [x["mes_a"] for _, x in serie]
    b = [x["mes_b"] for _, x in serie]
    junta = (lambda v: sum(v)) if suma else (lambda v: sum(v) / len(v))
    va = junta(a) if None not in a else None
    vb = junta(b) if None not in b and b else None
    var = (va / vb - 1) * 100 if va is not None and vb else None
    suj = f["sujeto"].format(r=region) if "{r}" in f["sujeto"] else f"{f['sujeto']} de {region}"
    cuanto = "" if suma else "en promedio, "
    cola = f", {_var(var)} frente a los mismos meses del año anterior ({_valor(vb, f, dec)})." if vb is not None else " (no hay datos del año anterior para comparar)."
    return [[{"t": f"{suj} en los últimos {EN_LETRAS.get(n, n)} meses ({serie[0][0]} a {serie[-1][0]}): {cuanto}"}, {"t": _valor(va, f, dec), "b": True},
             {"t": cola}],
            [{"t": "Mes a mes: " + "; ".join(f"{e} {_valor(x['mes_a'], f, dec)}" for e, x in serie) + "."}]]


def _parrafos(f, per, region, vista, dec):
    a, b, m = per["anio"], per["comparar"], per["mes"]
    mes = MESES[m - 1].lower()
    suj = f["sujeto"].format(r=region) if "{r}" in f["sujeto"] else f"{f['sujeto']} de {region}"
    if f.get("canon"):
        cn = f["canon"]
        out = [[{"t": f"{suj} suma "}, {"t": _valor(cn["acum"], f, dec), "b": True},
                {"t": f" de enero a {cn['titulo_mes'].lower()} de {cn['anio']}" + (f", {_var(cn['var_acum'])} frente al mismo periodo de {cn['anio'] - 1}." if cn["var_acum"] is not None else ".")}]]
        if f.get("mes_a") is not None:
            out.append([{"t": f"Solo en {cn['titulo_mes'].lower()}: {_valor(f['mes_a'], f, dec)}."}])
        return out
    p_mes = [{"t": f"{suj} en {mes} de {a}: "}, {"t": _valor(f["mes_a"], f, dec), "b": True},
             {"t": f", {_var(f['var_mes'])} frente a {mes} de {b} ({_valor(f['mes_b'], f, dec)})." if f["mes_b"] is not None
              else f" (no hay dato de {mes} de {b} para comparar)."}]
    p_acum = None
    if f.get("acum_a") is not None:
        p_acum = [{"t": f"De enero a {mes} de {a}: "}, {"t": _valor(f["acum_a"], f, dec), "b": True},
                  {"t": f", {_var(f['var_acum'])} frente al mismo periodo de {b} ({_valor(f['acum_b'], f, dec)})." if f["acum_b"] is not None
                   else f" (no hay dato del mismo periodo de {b} para comparar)."}]
        if f["unidad"] == "índice":          # el acumulado de un índice es su promedio
            p_acum[0]["t"] = f"En promedio, de enero a {mes} de {a}: "
    out = []
    if vista == "acumulado" and p_acum:
        p_acum[0]["t"] = f"{suj} de enero a {mes} de {a}: " if f["unidad"] != "índice" else f"{suj}, en promedio de enero a {mes} de {a}: "
        out += [p_acum, [{"t": f"Solo en {mes}: {_valor(f['mes_a'], f, dec)} ({_var(f['var_mes'])})."}]]
    else:
        out.append(p_mes)
        if p_acum:
            out.append(p_acum)
    if f.get("diciembre") is not None:
        out.append([{"t": f"Frente a diciembre de {a - 1} ({_valor(f['diciembre'], f, dec)}): {_var(f.get('var_dic'))}."}])
    contrib = f.get("contrib_acum" if vista == "acumulado" else "contrib_mes")
    if contrib is not None and not f["total"]:
        out.append([{"t": f"Aportó {contrib:+,.1f} puntos porcentuales a la variación del total."}])
    return out


def _variaciones(lista, vista, per, region, sector):
    acum = vista != "mes" and any(f.get("acum_a") is not None for f in lista)
    k = "acum" if acum else "mes"
    a, m = per["anio"], per["mes"]
    titulo = f"de enero a {MESES[m - 1].lower()} de {a}" if acum else f"{MESES[m - 1].lower()} de {a}"
    hojas = [f for f in lista if f["hoja"] and f.get(f"{k}_a") is not None and f.get(f"{k}_b") is not None]
    if not hojas:
        return [[{"t": "Este cuadro no tiene suficientes filas para las principales variaciones."}]]
    con_contrib = all(f.get(f"contrib_{k}") is not None for f in hojas)
    peso = (lambda f: f[f"contrib_{k}"]) if con_contrib else (lambda f: f[f"{k}_a"] - f[f"{k}_b"])
    sube = sorted([f for f in hojas if peso(f) > 0], key=lambda f: -peso(f))[:3]
    baja = sorted([f for f in hojas if peso(f) < 0], key=peso)[:3]

    def lista_de(fs):
        if not fs:
            return "ninguna."
        return "; ".join(f"{f['nombre']} ({_var(f[f'var_{k}'])}" + (f", {peso(f):+,.1f} p.p." if con_contrib else "") + ")" for f in fs) + "."
    out = [[{"t": f"Principales variaciones de {DE[sector]} de {region}, {titulo}"
                  + (" (por su aporte a la variación del total):" if con_contrib else ":")}],
           [{"t": "Mayores aumentos: ", "b": True}, {"t": lista_de(sube)}],
           [{"t": "Mayores caídas: ", "b": True}, {"t": lista_de(baja)}]]
    tot = next((f for f in lista if f["total"]), None)
    if tot and tot.get(f"var_{k}") is not None:
        out.insert(1, [{"t": f"El total tuvo {_var(tot[f'var_{k}'])}."}])
    return out


_VARIACIONES = VARIACIONES
_ACUMULADO = r"\b(acumulad[oa]|en lo que va del ano|al mes de|ene(ro)?\s*-|hasta|enero a)\b"


def entender(texto, extra=()):
    """Mes, año, comparación, acumulado o mes, tema y las palabras con que se busca la fila. extra: vocabulario de las
    filas del cuadro, para corregir errores de escritura en sus nombres."""
    t, cambios = corregir(texto, extra)
    q = {"mes": None, "anio": None, "comparar": None, "vista": None, "tema": None, "correcciones": cambios, **lexico.tiempo(t)}
    meses = [_MES_PALABRA[w] for w in _palabras(t) if w in _MES_PALABRA]
    if meses:
        q["mes"] = meses[-1]
        if len(meses) > 1:
            q["vista"] = "acumulado"
    anios = [int(x) for x in re.findall(r"\b(20\d{2}|19\d{2})\b", t)]
    if len(anios) >= 2:
        q["anio"], q["comparar"] = max(anios), min(anios)
    elif anios:
        q["anio"] = anios[0]
    if re.search(_VARIACIONES, t):
        q["tema"] = "variaciones"
    if re.search(_ACUMULADO, t) or q["vista"]:
        q["vista"] = "acumulado"
    elif re.search(r"\b(en el mes|del mes|mensual|solo el mes)\b", t):
        q["vista"] = "mes"
    sin_meses = re.sub(r"\b(" + "|".join(_MES_PALABRA) + r")\b", " ", t)
    q["ultimos"] = ultimos_meses(t)
    q["palabras"] = [w for w in _palabras(re.sub(r"\b(19|20)\d{2}\b", " ", sin_meses)) if w not in ("de", "del", "la", "el", "en", "y", "a")]
    return q


def sugerencias(sector, lista=None):
    """Ejemplos para el saludo de cada sector; con las filas del cuadro, nombran una fila que existe."""
    item = next((f for f in (lista or []) if f["hoja"]), None)
    nombre = item["nombre"] if item else None
    if sector == "hidro":
        lote = nombre.split(": ")[-1] if nombre else "Lote 95"
        return ["Producción de petróleo del último mes", f"{lote}, acumulado del año", "Canon y sobrecanon petrolero",
                "Producción de gas natural", "Principales variaciones"]
    if sector == "pesca":
        return ["Valor bruto pesquero del último mes", "Desembarque total, acumulado", f"{nombre or 'Boquichico'} en el mes",
                "Peces ornamentales", "Principales variaciones de la pesca"]
    if sector == "manu":
        return ["Manufactura del último mes", "Manufactura primaria, acumulado", f"{nombre or 'Refinación de petróleo'}",
                "Principales variaciones de la manufactura"]
    if sector == "empleo":
        return ["Empleo formal del último mes", f"Empleo en {(nombre or 'comercio').lower()}", "Empleo en servicios",
                "Principales variaciones del empleo"]
    if sector in ("expo", "impo"):
        que = "Exportaciones" if sector == "expo" else "Importaciones"
        return [f"{que} del último mes", f"{que}, acumulado del año", f"{que} de {(nombre or 'productos tradicionales').lower()}",
                f"Principales variaciones de las {que.lower()}"]
    return []


def ayuda(sector=None):
    if sector in QUE:
        return (f"En {NOMBRE[sector].lower()} puedo darte {QUE[sector]}: un mes o el acumulado del año frente al año anterior, "
                "una fila del cuadro o las principales variaciones. También respondo por otros sectores si los nombras "
                "(pesca, hidrocarburos, manufactura, empleo, exportaciones, inversión, gasto). Si no dices la región o el mes, "
                "uso los de la página y el último mes con datos.")
    return ("Puedo responder con las cifras de los cuadros de la página: pesca, hidrocarburos, manufactura, empleo, "
            "exportaciones e importaciones, inversión pública y gasto corriente. Nombra el sector y, si quieres, la región, "
            "el mes o una fila del cuadro: por ejemplo, «producción del Lote 95 en octubre» o «exportaciones de Loreto, acumulado».")
