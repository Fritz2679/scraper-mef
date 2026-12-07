"""Monitor de inversión pública: API para descargar las bases fiscales del MEF y sus cuadros de ejecución.
Corre con `uvicorn app.main:app`."""
import asyncio
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import requests
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolLleno

from . import archivos, carga, db
from .fiscal import controles, ejecucion, ipc, mef
from .catalogo import BASES, DEPARTAMENTOS, GRUPOS, NIVELES

app = FastAPI(title="Monitor de inversión pública", version="1.0", docs_url="/docs", redoc_url=None)
db.TOPE_CONSULTA_S = 120             # ninguna consulta del API pasa de 2 min (los scrapers de GitHub no tienen tope)
_basic = HTTPBasic(auto_error=False)

app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)

SOLO_LECTURA_POST: set[str] = set()      # POST que no escriben en la base (ninguno por ahora)


@app.middleware("http")
async def invalidar_cache_al_escribir(request: Request, call_next):
    """Cualquier petición que no sea de lectura (subir, cargar, corregir, borrar) vacía la caché de lecturas de db.py, por
    si escribió en la base por un camino que no pasa por db.guardar."""
    lectura = request.method in ("GET", "HEAD", "OPTIONS")
    marca = db.USAR_CACHE.set(lectura)                    # la caché solo sirve a las lecturas
    try:
        respuesta = await call_next(request)
    finally:
        db.USAR_CACHE.reset(marca)
    if not lectura and request.url.path not in SOLO_LECTURA_POST:
        db.invalidar()
    return respuesta


class TrabajosPesados:
    """A lo más MAX_PESADOS archivos grandes a la vez (Excel, CSV, ZIP, PPTX, cargas). El servidor tiene medio CPU y
    512 MB: cinco clics impacientes en «Descargar Excel» armaban cinco libros a la vez, se repartían el CPU (todo lo
    demás, incluso abrir una pestaña, quedaba esperando) y podían agotar la memoria y reiniciar el servidor. Los que
    sobran esperan su turno hasta ESPERA_S segundos; después reciben un 503 legible («el servidor está ocupado»)."""
    MAX_PESADOS, ESPERA_S = 2, 90
    _RUTAS = ("/v1/descargas", "/v1/cargas")
    _FORMATOS = re.compile(rb"(?:^|&)formato=(?:xlsx|csv|long|pptx|zip)(?:&|$)")

    _sem = (None, None)                                 # (bucle de eventos, semáforo): se crea con el primer trabajo pesado

    def __init__(self, app):
        self.app = app

    @classmethod
    def es_pesado(cls, ruta, consulta=b""):
        if ruta == "/v1/descargas/vista-previa":
            return False
        if ruta == "/v1/ejecucion/estad":                       # la vista en la página es liviana; el Excel no
            return bool(cls._FORMATOS.search(consulta))
        return ruta.startswith(cls._RUTAS) or ruta.endswith(".xlsx") or bool(cls._FORMATOS.search(consulta))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not self.es_pesado(scope["path"], scope.get("query_string", b"")):
            return await self.app(scope, receive, send)
        bucle = asyncio.get_running_loop()
        if TrabajosPesados._sem[0] is not bucle:
            TrabajosPesados._sem = (bucle, asyncio.Semaphore(self.MAX_PESADOS))
        sem = TrabajosPesados._sem[1]
        try:
            await asyncio.wait_for(sem.acquire(), self.ESPERA_S)
        except asyncio.TimeoutError:
            aviso = "El servidor está ocupado armando otros archivos. Intenta de nuevo en un minuto."
            navegador = any(k == b"accept" and b"text/html" in v for k, v in scope.get("headers", []))
            if navegador:      # las descargas se abren navegando: un JSON crudo sacaría al usuario de la página
                r = HTMLResponse("<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                                 "<title>Servidor ocupado</title></head><body style='font-family:system-ui,sans-serif;max-width:560px;margin:12vh auto;padding:0 20px;color:#181818'>"
                                 f"<h1 style='color:#111149;font-size:22px'>Un momento</h1><p style='color:#5A5A9E;line-height:1.5'>{aviso}</p>"
                                 "<p><a href='javascript:history.back()'>Volver a la página</a></p></body></html>", status_code=503, headers={"Retry-After": "60"})
            else:
                r = JSONResponse({"detail": aviso}, status_code=503, headers={"Retry-After": "60"})
            return await r(scope, receive, send)
        try:
            await self.app(scope, receive, send)
        finally:
            sem.release()


app.add_middleware(TrabajosPesados)
_RE_PERIODO = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
MAX_CARGA_MB = 200


@app.exception_handler(HTTPException)
async def _error_legible(request: Request, exc: HTTPException):
    return await http_exception_handler(request, exc)


@app.exception_handler(OperationalError)
@app.exception_handler(PoolLleno)
async def _base_no_responde(request: Request, exc: Exception):
    """Neon caído, dormido sin despertar, todas las conexiones ocupadas o una consulta cortada por el tope: un 503 que se
    entiende, no un 500."""
    texto = str(getattr(exc, "orig", None) or exc).lower()
    cortada = "statement timeout" in texto or "canceling statement" in texto
    aviso = ("La consulta tardó más de 2 minutos y se detuvo. Prueba con un periodo más corto o menos bases." if cortada else
             "La base de datos no responde (puede estar despertando). Intenta de nuevo en un minuto.")
    return JSONResponse({"detail": aviso}, status_code=503, headers={"Retry-After": "30"})


def acceso(request: Request, cred: HTTPBasicCredentials | None = Depends(_basic)):
    """Usuario y contraseña (variables APP_USUARIO y APP_CLAVE). Sin APP_CLAVE no se pide nada (uso local)."""
    clave = os.environ.get("APP_CLAVE")
    if not clave:
        return
    usuario = os.environ.get("APP_USUARIO", "monitor")
    if cred is not None and secrets.compare_digest(cred.username, usuario) and secrets.compare_digest(cred.password, clave):
        return
    raise HTTPException(401, "Usuario o contraseña incorrectos.", headers={"WWW-Authenticate": 'Basic realm="Monitor de inversion publica"'})


def _lista(valor, validos, nombre):
    elegidos = [v for v in (valor or "").split(",") if v]
    malos = [v for v in elegidos if v not in validos]
    if malos:
        raise HTTPException(422, f"{nombre} no válido: {', '.join(malos)}.")
    return elegidos


def _filtros(base, departamento, nivel, desde, hasta):
    bases = _lista(base, BASES, "base")
    deptos = _lista(departamento, DEPARTAMENTOS, "departamento")
    niveles = [NIVELES[n] for n in _lista(nivel, NIVELES, "nivel")]
    if not bases:
        raise HTTPException(422, "Marca al menos una base.")
    if not deptos:
        raise HTTPException(422, "Marca al menos un departamento.")
    if any(BASES[b].usa_niveles for b in bases) and not niveles:
        raise HTTPException(422, "Marca al menos un nivel de gobierno.")
    for p in (desde, hasta):
        if not _RE_PERIODO.match(p or ""):
            raise HTTPException(422, f"Periodo no válido: {p!r} (formato AAAA-MM).")
    if desde > hasta:
        raise HTTPException(422, f"El periodo está al revés: desde={desde} es posterior a hasta={hasta}.")
    orden = [b for b in BASES if b in bases]              # las hojas salen siempre en el orden del catálogo
    return orden, deptos, niveles


def _adjunto(nombre):
    """Encabezado de descarga; los nombres con tildes («San Martín») van también en UTF-8 (RFC 5987)."""
    plano = unicodedata.normalize("NFKD", nombre).encode("ascii", "ignore").decode()
    return {"Content-Disposition": f"attachment; filename=\"{plano}\"; filename*=UTF-8''{quote(nombre)}"}


def _registros(df):
    return json.loads(df.to_json(orient="records", force_ascii=False))


def _tablas(bases, deptos, niveles, desde, hasta):
    return {b: db.leer(b, deptos, niveles, desde, hasta) for b in bases}


def _avisos(bases, deptos):
    disp, avisos = db.disponibilidad(), []
    for b in bases:
        propios = [d for d in deptos if not BASES[b].departamentos or d in BASES[b].departamentos]
        if not propios:
            avisos.append(f"{BASES[b].nombre}: solo tiene datos de {', '.join(DEPARTAMENTOS[d].title() for d in BASES[b].departamentos)}.")
            continue
        sin = [d for d in propios if d not in disp[b]["departamentos"]]
        if sin:
            nombres = f"{len(sin)} departamentos" if len(sin) > 6 else ", ".join(DEPARTAMENTOS[d].title() for d in sin)
            avisos.append(f"{BASES[b].nombre}: sin datos para {nombres}.")
    return avisos


def _prefijo(bases):
    sectores = {{"inversion": "fiscal", "gasto": "fiscal"}.get(BASES[b].grupo, BASES[b].grupo) for b in bases}
    return f"bases_{sectores.pop()}" if len(sectores) == 1 else "bases"


def _sufijo(deptos):
    return "todos" if len(deptos) >= 25 else "-".join(deptos)


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.get("/salud", include_in_schema=False)
async def salud():
    """async: el hosting la consulta cada pocos segundos; así responde aunque los hilos estén ocupados con descargas largas
    (con «def» esperaba un hilo libre y, si tardaba, el hosting reiniciaba el servidor en medio de los trabajos)."""
    return {"ok": True}


@app.get("/", include_in_schema=False, dependencies=[Depends(acceso)])
def inicio():
    return HTMLResponse("<!doctype html><html lang='es'><head><meta charset='utf-8'><title>Monitor de inversión pública</title></head>"
                        "<body style='font-family:system-ui,sans-serif;max-width:560px;margin:12vh auto;padding:0 20px'>"
                        "<h1>Monitor de inversión pública</h1><p>API de datos fiscales del MEF. Documentación: <a href='/docs'>/docs</a>.</p></body></html>")


@app.get("/v1/catalogo", dependencies=[Depends(acceso)])
def catalogo():
    return {"grupos": GRUPOS,
            "bases": [{"id": b.id, "grupo": b.grupo, "etiqueta": b.etiqueta, "nombre": b.nombre, "hoja": b.hoja,
                       "columnas": b.columnas, "anchos": b.anchos, "valor": b.valor, "periodicidad": b.periodicidad,
                       "usa_niveles": b.usa_niveles, "descripcion": b.descripcion, "departamentos": list(b.departamentos)}
                      for b in BASES.values()],
            "departamentos": [{"codigo": c, "nombre": n} for c, n in DEPARTAMENTOS.items()],
            "niveles": list(NIVELES)}


@app.get("/v1/estado", dependencies=[Depends(acceso)])
def estado():
    return {"bases": db.disponibilidad(), "ultima_carga": db.ultima_carga()}


@app.get("/v1/estado/cache", dependencies=[Depends(acceso)])
def estado_cache():
    """Caché de lecturas del servidor (db.py): aciertos (sin ir a Neon), lecturas a Neon y memoria usada."""
    return db.estado_cache()


@app.get("/v1/estado/espacio", dependencies=[Depends(acceso)])
def estado_espacio():
    """Cuánto ocupa la base de datos y cada tabla (MB), para cuidar el límite del plan gratuito de Neon (0,5 GB)."""
    from sqlalchemy import text as _t
    with db.motor().connect() as cx:
        if db.motor().dialect.name != "postgresql":
            return {"total_mb": None, "tablas": []}
        total = cx.execute(_t("SELECT pg_database_size(current_database())")).scalar()
        filas = cx.execute(_t("SELECT relname, pg_total_relation_size(relid), n_live_tup FROM pg_catalog.pg_stat_user_tables "
                              "ORDER BY 2 DESC")).all()
    return {"total_mb": round(total / 2**20, 1), "tablas": [{"tabla": n, "mb": round(t / 2**20, 1), "filas": int(f or 0)} for n, t, f in filas]}


@app.get("/v1/descargas/vista-previa", dependencies=[Depends(acceso)])
def vista_previa(base: str = "", departamento: str = "", nivel: str = "", desde: str = "", hasta: str = "", filas: int = Query(12, ge=1, le=100)):
    bases, deptos, niveles = _filtros(base, departamento, nivel, desde, hasta)
    tablas = {b: db.muestra(b, deptos, niveles, desde, hasta, filas) for b in bases}
    return {"archivos": [{"base": b, "hoja": BASES[b].hoja, "filas": n, "columnas": BASES[b].columnas,
                          "muestra": _registros(df)} for b, (n, df) in tablas.items()],
            "filas_total": sum(n for n, _ in tablas.values()),
            "descarga": f"{_prefijo(bases)}_{desde}_{hasta}.xlsx", "avisos": _avisos(bases, deptos)}


@app.get("/v1/descargas", dependencies=[Depends(acceso)])
def descargas(base: str = "", departamento: str = "", nivel: str = "", desde: str = "", hasta: str = "",
              formato: str = Query("xlsx", pattern="^(xlsx|csv|json)$"), pagina: int = Query(1, ge=1), tamano: int = Query(1000, ge=1, le=10000)):
    bases, deptos, niveles = _filtros(base, departamento, nivel, desde, hasta)
    if formato != "xlsx":
        tablas = _tablas(bases, deptos, niveles, desde, hasta)
    if formato == "json":
        ini = (pagina - 1) * tamano
        return JSONResponse({b: {"filas": len(df), "pagina": pagina, "datos": _registros(df.iloc[ini:ini + tamano])}
                             for b, df in tablas.items()})
    if formato == "xlsx":
        # por partes, ordenadas en la base: el detalle municipal entero no cabe en la memoria del servidor
        nombre = f"{_prefijo(bases)}_{desde}_{hasta}.xlsx"
        partes = {b: db.iterar(b, deptos, niveles, desde, hasta) for b in bases}
        contenido, tipo = archivos.excel(partes), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    elif len(tablas) == 1:
        b = bases[0]
        nombre, contenido, tipo = f"{BASES[b].hoja} {desde}_{hasta} - {_sufijo(deptos)}.csv", archivos.csv(tablas[b]), "text/csv"
    else:
        nombre = f"{_prefijo(bases)}_{desde}_{hasta}.zip"
        contenido = archivos.zip_csv(tablas, lambda b: f"{BASES[b].hoja} {desde}_{hasta} - {_sufijo(deptos)}.csv")
        tipo = "application/zip"
    return Response(contenido, media_type=tipo, headers=_adjunto(nombre))



@app.post("/v1/cargas", dependencies=[Depends(acceso)])
def cargas(archivos_subidos: list[UploadFile] = File(..., alias="archivos")):
    """Carga los CSV del scraper (sueltos o la carpeta Scrapeo/output en un .zip), o PIM_Funcion.xlsx.

    Sin `async`: FastAPI la corre en un hilo aparte, así la página (y /salud) sigue respondiendo mientras se procesa una
    carga larga. Cada archivo va de la subida a un archivo temporal, sin copiarse entero en la memoria."""
    total = sum(a.size or 0 for a in archivos_subidos)
    if total > MAX_CARGA_MB * 1024 * 1024:
        raise HTTPException(413, f"Lo subido pesa {total / 2**20:,.0f} MB y el máximo por carga es {MAX_CARGA_MB} MB: súbelo en dos partes.")
    with tempfile.TemporaryDirectory() as tmp:
        contenido = []
        for i, a in enumerate(archivos_subidos):
            ruta = Path(tmp) / f"{i:03d}"
            with open(ruta, "wb") as salida:
                shutil.copyfileobj(a.file, salida, 1 << 20)
            a.file.close()
            contenido.append((a.filename or "archivo", ruta))
        return carga.cargar(f"subida del {date.today().isoformat()}: {', '.join(n for n, _ in contenido)[:200]}", contenido)



@app.get("/v1/mef", dependencies=[Depends(acceso)])
def mef_estado():
    """Si el botón «Actualizar desde el MEF» está configurado y las últimas corridas del scraper en GitHub."""
    if not mef.configurado():
        return {"configurado": False, "corridas": []}
    try:
        return {"configurado": True, "corridas": _con_progreso(mef.corridas())}
    except (mef.ErrorGitHub, OSError) as e:
        return {"configurado": True, "corridas": [], "error": str(e)}


def _con_progreso(corridas):
    """Agrega a las corridas en curso el avance que el scraper deja en la base (barra de carga de la página)."""
    activas = [c["id"] for c in corridas if c["estado"] != "completed"]
    try:
        avance = db.progreso(activas)
    except Exception:          # sin base de datos la tabla de corridas igual se muestra
        avance = {}
    for c in corridas:
        c["progreso"] = avance.get(str(c["id"]), [])
    return corridas


@app.post("/v1/mef/actualizar", dependencies=[Depends(acceso)])
def mef_actualizar(desde: str = "", hasta: str = "", prueba: bool = False, niveles: str = "", bloques: str = "", regiones: str = ""):
    """Lanza el scraper del MEF en GitHub Actions; al terminar (unos minutos) carga los datos en la base. Con niveles, bloques
    o regiones es una corrección dirigida: baja solo eso (sin PIM) y la carga reemplaza solo eso."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN).")
    try:
        d = mef.dirigida(niveles, bloques, regiones)
        entradas = None
        if d:
            entradas = {"desde": desde, "hasta": hasta, "prueba": bool(prueba), **d}
        mef.lanzar(desde, hasta, prueba, inputs=entradas)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True, "desde": desde or None, "hasta": hasta or None, "prueba": prueba, "dirigida": d}


ARCHIVOS_MEF = {"dev-municipalidad": "inv-dev-municipalidad", "pim-funcion": "inv-pim-funcion", "pim-municipalidad": "inv-pim-municipalidad"}

@app.post("/v1/corridas/cancelar", dependencies=[Depends(acceso)])
def corridas_cancelar(id: int = Query(..., ge=1)):
    """Cancela una corrida en curso de un scraper de la página (MEF, 3 archivos, proyectos, …) en GitHub Actions.
    La carga en la base se hace al final de cada corrida: lo cancelado no deja nada a medias."""
    if not mef.configurado():
        raise HTTPException(503, "Falta GITHUB_ACCIONES_TOKEN para hablar con GitHub.")
    try:
        return mef.cancelar(id)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except (mef.ErrorGitHub, requests.RequestException) as e:
        raise HTTPException(502, str(e))


@app.get("/v1/mef/archivos/control", dependencies=[Depends(acceso)])
def mef_archivos_control(archivo: str = Query(..., pattern="^(dev-municipalidad|pim-funcion|pim-municipalidad)$")):
    """Control de un archivo de los 25 departamentos: lo publicado por el MEF (vista anual, de los CSV de CONTROL que deja
    cada corrida) contra lo que tiene la página, por departamento y año, con las funciones que no cuadran."""
    filas = controles.control_archivo(archivo)
    for f in filas:
        f["nombre"] = DEPARTAMENTOS.get(f["depto"], f["depto"]).title().replace(" De ", " de ")
    return {"control": filas}


@app.get("/v1/mef/archivos", dependencies=[Depends(acceso)])
def mef_archivos():
    """Los tres archivos de los 25 departamentos con scraper propio: qué hay cargado y las últimas corridas."""
    disp = db.disponibilidad()
    salida = {"archivos": {a: disp[b] for a, b in ARCHIVOS_MEF.items()}, "configurado": mef.configurado(), "corridas": []}
    if mef.configurado():
        try:
            salida["corridas"] = _con_progreso(mef.corridas(6, nombre="archivos"))
        except (mef.ErrorGitHub, OSError) as e:
            salida["error"] = str(e)
    return salida


@app.post("/v1/mef/archivos/actualizar", dependencies=[Depends(acceso)])
def mef_archivos_actualizar(archivo: str = Query(..., pattern="^(dev-municipalidad|pim-funcion|pim-municipalidad)$"),
                            desde: str = "", hasta: str = "", departamentos: str = "TODOS", prueba: bool = False):
    """Lanza el scraper de un solo archivo (fiscal_archivos.yml): no toca el resto de la base fiscal."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN).")
    deps = "TODOS" if departamentos.strip().upper() in ("", "TODOS") else departamentos
    if deps != "TODOS":
        cods = [c.strip() for c in deps.split(",") if c.strip()]
        if not cods or any(c not in DEPARTAMENTOS or c in ("98", "99") for c in cods):
            raise HTTPException(422, f"Departamentos no válidos: {departamentos!r}.")
        deps = "TODOS" if len(set(cods)) == 25 else ",".join(sorted(set(cods)))
    try:
        mef.lanzar(desde, hasta, nombre="archivos",
                   inputs={"archivo": archivo, "desde": desde, "hasta": hasta, "departamentos": deps, "prueba": bool(prueba)})
    except ValueError as e:
        raise HTTPException(422, str(e))
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True, "archivo": archivo, "desde": desde or None, "hasta": hasta or None, "departamentos": deps}


@app.post("/v1/mef/archivos/corregir", dependencies=[Depends(acceso)])
def mef_archivos_corregir(archivo: str = Query("dev-municipalidad", pattern="^(dev-municipalidad|pim-funcion|pim-municipalidad)$"),
                          umbral: float = Query(200, ge=0),
                          departamento: str = Query(None, pattern=r"^\d{2}$"), anio: int = Query(None, ge=2000, le=2100)):
    """Remiendo desde el control: vuelve a raspar solo los departamentos con diferencia mayor que `umbral` soles. En DEV
    Función·Municipalidad, solo sus funciones que no cuadran (la carga reemplaza solo esas y deja las demás); en los PIM,
    el departamento y año enteros, también los que no tienen control guardado o no tienen datos."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN).")
    plan = controles.remiendo(archivo, umbral, departamento, anio)
    if plan is None:
        return {"lanzado": False, "motivo": f"No hay departamentos con una diferencia mayor que S/ {umbral:,.0f} por corregir"
                + (" con funciones que no cuadren." if archivo == "dev-municipalidad" else " ni sin control.")}
    deps = "TODOS" if plan["departamentos"].count(",") == 24 else plan["departamentos"]
    inputs = {"archivo": archivo, "desde": plan["desde"], "hasta": plan["hasta"], "departamentos": deps, "prueba": False}
    if plan["funciones"]:
        inputs["funciones"] = plan["funciones"]
    try:
        mef.lanzar(plan["desde"], plan["hasta"], nombre="archivos", inputs=inputs)
    except ValueError as e:
        raise HTTPException(422, str(e))
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    for c in plan["casos"]:
        c["nombre"] = DEPARTAMENTOS.get(c["depto"], c["depto"]).title().replace(" De ", " de ")
    return {"lanzado": True, **plan}


def _ejecucion(departamento, periodo, comparar):
    if departamento not in DEPARTAMENTOS:
        raise HTTPException(422, f"departamento no válido: {departamento}.")
    if periodo and not _RE_PERIODO.match(periodo):
        raise HTTPException(422, f"Periodo no válido: {periodo!r} (formato AAAA-MM).")
    if comparar and not re.match(r"^\d{4}$", comparar):
        raise HTTPException(422, f"Año de comparación no válido: {comparar!r}.")
    return DEPARTAMENTOS[departamento].title().replace(" De ", " de ")


def _panel_inversion(departamento):
    return ejecucion.panel_inversion(db.leer("inv-dev-funcion", [departamento], list(NIVELES.values()), "1990-01", "2100-12"))


def _panel_muni(departamento):
    return ejecucion.panel_municipalidad(db.leer("inv-dev-municipalidad", [departamento], [], "1990-01", "2100-12"))




@app.get("/v1/cuadros/ejecucion", dependencies=[Depends(acceso)])
def cuadro_ejecucion(departamento: str = Query(..., pattern=r"^\d{2}$"), sector: str = Query("gasto", pattern="^(gasto|inversion)$"),
                     periodo: str = "", comparar: str = "", formato: str = Query("json", pattern="^(json|xlsx)$"),
                     nivel: str = Query("", pattern="^[ERM]?$")):
    """Gasto corriente no financiero o inversión pública de un departamento: mes y acumulado de un año contra otro
    (comparar = año; por defecto el anterior), por nivel y por genérica o función, con variación real (IPC de Lima),
    avance del PIM (inversión) y series para los gráficos. formato=xlsx incluye las principales variaciones (inversión)."""
    region = _ejecucion(departamento, periodo, comparar)
    ipc.refrescar()
    niveles = list(NIVELES.values())
    if sector == "gasto":
        panel, pim = ejecucion.panel_gasto(db.leer("gasto-dev-generica", [departamento], niveles, "1990-01", "2100-12")), None
    else:
        panel = _panel_inversion(departamento)
        pim = ejecucion.panel_pim(db.leer("inv-pim-funcion", [departamento], niveles, "1990-01", "2100-12"))
    serie_ipc = ipc.serie()
    try:
        c = ejecucion.cuadros(sector, panel, pim, serie_ipc, periodo or None, comparar or None, nivel or None)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if c is None:
        return {"region": region, "cuadros": None, "ipc": ipc.estado()}
    if formato == "xlsx":
        v = None
        if sector == "inversion":
            v = ejecucion.variaciones(panel, _panel_muni(departamento), c["periodo"], str(c["comparar"]))
        nombre = f"{'Gasto corriente' if sector == 'gasto' else 'Inversión pública'} {region}{' ' + ejecucion.CORTO[nivel] if nivel else ''} {c['periodo']} vs {c['comparar']}.xlsx"
        return Response(ejecucion.excel(region, c, v), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(nombre))
    return {"region": region, "cuadros": c, "ipc": ipc.estado()}


@app.get("/v1/contraste/ejecucion", dependencies=[Depends(acceso)])
def contraste_ejecucion(departamento: str = Query(..., pattern=r"^\d{2}$"), sector: str = Query("gasto", pattern="^(gasto|inversion)$")):
    """Lo que tiene la base contra lo publicado por el MEF en la vista anual de Consulta Amigable (los CSV de CONTROL
    del scraper), por bloque, nivel de gobierno y año."""
    _ejecucion(departamento, "", "")
    return {"contraste": controles.contraste(departamento, sector)}


@app.get("/v1/variaciones", dependencies=[Depends(acceso)])
def variaciones_inversion(departamento: str = Query(..., pattern=r"^\d{2}$"), periodo: str = "", comparar: str = ""):
    """Principales variaciones de la inversión: 5 mayores aumentos y caídas en soles (mes y acumulado), por todos los
    niveles, por nivel y función y por municipalidad."""
    region = _ejecucion(departamento, periodo, comparar)
    v = ejecucion.variaciones(_panel_inversion(departamento), _panel_muni(departamento), periodo or None, comparar or None)
    return {"region": region, "variaciones": v}

@app.get("/v1/proyectos", dependencies=[Depends(acceso)])
def proyectos(departamento: str = Query(..., pattern=r"^\d{2}$"), periodo: str = ""):
    """Proyectos detrás de las variaciones de la inversión (mes vs mismo mes del año anterior), del último mes calculado
    hasta `periodo`: por nivel, las funciones elegidas y sus proyectos con mayor devengado."""
    region = _ejecucion(departamento, periodo, "")
    df = db.leer("inv-proyectos", [departamento], list(NIVELES.values()), "1990-01", periodo or "2100-12")
    if df.empty:
        return {"region": region, "proyectos": None, "meses": []}
    df["P"] = df["AÑO"].astype(int) * 100 + df["MES"].astype(int)
    meses = sorted({f"{q // 100}-{q % 100:02d}" for q in df["P"]}, reverse=True)
    q = int(df["P"].max())
    d = df[df["P"] == q]
    niveles = []
    for nivel, g in d.groupby("NIVEL_GOBIERNO", sort=False):
        funciones = []
        for (n, funcion), h in g[g["N_FUNCION"] > 0].groupby(["N_FUNCION", "FUNCION"], sort=True):
            x = h.iloc[0]
            funciones.append({"funcion": funcion, "anterior": float(x["ANTERIOR"]), "actual": float(x["ACTUAL"]), "diferencia": float(x["DIFERENCIA_FUNCION"]),
                              "proyectos": [{"codigo": r.CODIGO, "proyecto": r.PROYECTO, "devengado": float(r.DEVENGADO),
                                             "pct": None if pd.isna(r.PCT_FUNCION) else float(r.PCT_FUNCION)}
                                            for r in h.sort_values("N_PROYECTO").itertuples() if r.N_PROYECTO > 0],
                              "nota": None if (h["N_PROYECTO"] > 0).any() else h.iloc[0]["PROYECTO"]})
        x = g.iloc[0]
        niveles.append({"nivel": nivel, "diferencia": float(x["DIFERENCIA_NIVEL"]), "consultado": x["MES_CONSULTADO"], "funciones": funciones,
                        "nota": None if funciones else g.iloc[0]["PROYECTO"]})
    orden = {"GOBIERNO NACIONAL": 0, "GOBIERNO REGIONAL": 1, "GOBIERNOS LOCALES": 2}
    niveles.sort(key=lambda n: orden.get(n["nivel"], 9))
    return {"region": region, "periodo": f"{q // 100}-{q % 100:02d}", "meses": meses, "proyectos": niveles}


@app.post("/v1/proyectos/actualizar", dependencies=[Depends(acceso)])
def proyectos_actualizar(mes: str = Query("", pattern=r"^(\d{4}-(0[1-9]|1[0-2]))?$")):
    """Lanza en GitHub Actions la consulta de proyectos (también corre sola al terminar el scraper del MEF)."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN).")
    try:
        mef.lanzar(nombre="proyectos", inputs={"mes": mes})
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True, "mes": mes or None}


@app.get("/v1/fiscal/archivos", dependencies=[Depends(acceso)])
def fiscal_archivos():
    """Los Excel de los notebooks fiscales guardados en la base: Fiscal-<Depto>_AUTO.xlsx y Principales variaciones
    (Fiscal_Procesamiento) y Proyectos variaciones (Fiscal_Proyectos), el más reciente primero."""
    return {"archivos": db.archivos("fiscal"), "configurado": mef.configurado()}


@app.get("/v1/fiscal/archivos/descargar", dependencies=[Depends(acceso)])
def fiscal_archivo(nombre: str = Query(..., max_length=120)):
    contenido = db.archivo("fiscal", nombre)
    if contenido is None:
        raise HTTPException(404, f"No hay ningún archivo «{nombre}»: corre el procesamiento.")
    return Response(contenido, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers=_adjunto(nombre))


@app.post("/v1/fiscal/procesar", dependencies=[Depends(acceso)])
def fiscal_procesar():
    """Lanza en GitHub Actions Fiscal_Procesamiento (también corre solo al terminar el scraper del MEF)."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN).")
    try:
        mef.lanzar(nombre="procesamiento", inputs={})
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True}


@app.get("/v1/ipc", dependencies=[Depends(acceso)])
def ipc_estado():
    """El IPC de Lima cargado (para las variaciones reales): meses, desde, hasta y fuente."""
    return ipc.estado()


@app.post("/v1/ipc/actualizar", dependencies=[Depends(acceso)])
def ipc_actualizar():
    """Trae el IPC de Lima de la API pública de estadísticas del BCRP, solo de respaldo: si el cargado es el del INEI (la fuente oficial), no lo reemplaza."""
    try:
        return {"mensaje": ipc.actualizar_bcrp(), **ipc.estado()}
    except Exception as e:
        raise HTTPException(502, f"No se pudo traer el IPC del BCRP: {e}. Sube el Excel del IPC del INEI (n01_indice-precios_al_consumidor-lm_….xlsx) en «Actualizar».")
