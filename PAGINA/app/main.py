"""Departamento de estudios BCRP-IQT: API para descargar las bases de los scrapers del MEF y de pesca (DIREPRO). Corre con `uvicorn app.main:app`."""
import asyncio
import io
import json
import os
import re
import secrets
import shutil
import tempfile
import unicodedata
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pandas as pd
import requests
from fastapi import Body, Depends, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.exception_handlers import http_exception_handler
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolLleno
from starlette.background import BackgroundTask

from . import almacen, archivos, asistente, bcrp_excel, carga, compartir, db
from .drae import drae
from .empleo import empleo
from .exportaciones import expo_cuadros, sunat_expo, sunat_impo
from .fiscal import consulta, controles, ejecucion, estad_fiscal, ipc, mef
from .hidrocarburos import hidrocarburos
from .hidrologia import hidrologia
from .manufactura import manufactura
from .pesca import pesca_cuadros
from .catalogo import BASES, DEPARTAMENTOS, GRUPOS, NIVELES

app = FastAPI(title="Departamento de estudios BCRP-IQT", version="1.0", docs_url="/docs", redoc_url=None)


@app.on_event("startup")
def _calentar_hidrologia():
    """Tras cada reinicio o despliegue, arma en segundo plano los archivos de hidrología y la lista de estaciones, para que la primera
    persona que abra la página no espere ese armado (con los datos desde 2020 tarda varios segundos)."""
    import threading

    def trabajo():
        try:
            if hidrologia.hay_datos():
                hidrologia.estado()
                hidrologia.estaciones_de("todos")
        except Exception:                                       # noqa: BLE001 — si falla, se arma con la primera consulta, como antes
            pass
    threading.Thread(target=trabajo, daemon=True).start()
db.TOPE_CONSULTA_S = 120             # en la página ninguna consulta pasa de 2 min (los scrapers de GitHub no tienen tope)
_basic = HTTPBasic(auto_error=False)
ESTATICOS = Path(__file__).parent / "static"

class Estaticos(StaticFiles):
    """Los estilos y scripts llevan su versión en la dirección (?v=…): el navegador los guarda un año y no los vuelve a
    pedir en cada visita; tras un despliegue cambia la versión y baja los nuevos. Logos y favicon: un día."""
    async def get_response(self, path, scope):
        respuesta = await super().get_response(path, scope)
        if respuesta.status_code == 200:
            con_version = b"v=" in scope.get("query_string", b"")
            respuesta.headers["Cache-Control"] = "public, max-age=31536000, immutable" if con_version else "public, max-age=86400"
        return respuesta


app.mount("/static", Estaticos(directory=ESTATICOS), name="static")   # solo estilos: los datos siempre piden clave
# la página (240 KB) y los JSON de los cuadros viajan comprimidos: unas 5 veces menos (nivel 5: casi no cuesta al servidor)
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)


SOLO_LECTURA_POST = {"/v1/bcrp/excel"}      # POST que no escriben en la base (arman un Excel con lo que la página ya mostró)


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
    _RUTAS = ("/v1/descargas", "/v1/cargas", "/v1/ejecucion/estad", "/v1/exportaciones/sunat/", "/v1/importaciones/base/", "/v1/hidrologia/reporte", "/v1/hidrologia/paquete",
              "/v1/hidrologia/descargar", "/v1/bcrp/excel", "/v1/hidrocarburos/archivos/descargar")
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
    """En la portada (un enlace vencido o revocado) se muestra una página legible; en lo demás, el JSON de siempre."""
    if request.url.path == "/" and exc.status_code == 403:
        return HTMLResponse(
            "<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            "<title>Enlace no válido</title></head><body style='font-family:system-ui,sans-serif;max-width:560px;margin:12vh auto;padding:0 20px;color:#181818'>"
            "<h1 style='color:#111149;font-size:22px'>Este enlace ya no es válido</h1>"
            f"<p style='color:#5A5A9E;line-height:1.5'>{exc.detail}</p></body></html>", status_code=403)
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
    """Usuario y contraseña del equipo (variables APP_USUARIO y APP_CLAVE) o, para un tercero, la cookie de un enlace de acceso
    (compartir.py), que solo deja pedir lo que se le dio. Sin APP_CLAVE no se pide nada (uso local)."""
    request.state.invitado = None
    clave = os.environ.get("APP_CLAVE")
    if not clave:
        return
    usuario = os.environ.get("APP_USUARIO", "fiscal")
    entrada = request.url.path == "/" and request.query_params.get("t")
    # el enlace de la dirección manda sobre la cookie: la ventana puede tener la de un enlace anterior ya revocado o vencido
    token = entrada or request.cookies.get(compartir.COOKIE)
    inv = compartir.validar(token, entrada=bool(entrada)) if token else None
    # un enlace de invitado vigente manda sobre el usuario y la clave: el navegador envía las credenciales guardadas o recordadas
    # en esa computadora (por ejemplo, las del equipo) y, si ganaran ellas, el enlace mostraría toda la página en lugar de lo compartido
    if inv:
        permitido, motivo = compartir.permitido(inv["permisos"], request.method, request.url.path, request.query_params, inv.get("descargas", False))
        if not permitido:
            raise HTTPException(403, motivo)
        request.state.invitado = inv
        return
    if cred is not None and secrets.compare_digest(cred.username, usuario) and secrets.compare_digest(cred.password, clave):
        return
    if entrada:
        raise HTTPException(403, "Este enlace venció o fue revocado. Pide uno nuevo al Departamento de Estudios Económicos.")
    raise HTTPException(401, "Usuario o contraseña incorrectos.", headers={"WWW-Authenticate": 'Basic realm="Departamento de estudios BCRP-IQT"'})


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
    """async: Render la consulta cada pocos segundos; así responde aunque los hilos estén ocupados con descargas largas
    (con «def» esperaba un hilo libre y, si tardaba, Render reiniciaba el servidor en medio de los trabajos)."""
    return {"ok": True}


@app.get("/", include_in_schema=False, dependencies=[Depends(acceso)])
def inicio(request: Request):
    token = request.query_params.get("t")
    if token and getattr(request.state, "invitado", None):          # primer ingreso por el enlace: se guarda la cookie y se limpia la dirección
        inv = request.state.invitado
        resp = RedirectResponse("/", status_code=303)
        vence = datetime.fromisoformat(inv["vence"])
        resp.set_cookie(compartir.COOKIE, token, httponly=True, samesite="lax", secure=request.headers.get("x-forwarded-proto", request.url.scheme) == "https",
                        max_age=max(60, int((vence - datetime.now(timezone.utc)).total_seconds())))
        return resp
    # la hoja de estilos lleva su fecha de modificación: tras cada despliegue el navegador baja la nueva y no mezcla la
    # página nueva con estilos viejos guardados en caché
    html = (ESTATICOS / "index.html").read_text(encoding="utf-8")
    for archivo, atributo in (("estilo.css", "href"), ("bcrp.js", "src"), ("drae.js", "src"), ("hidrologia.js", "src")):
        version = int((ESTATICOS / archivo).stat().st_mtime)
        html = html.replace(f'{atributo}="/static/{archivo}"', f'{atributo}="/static/{archivo}?v={version}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/salir", include_in_schema=False)
def salir():
    """Quita la cookie de invitado de este navegador: la próxima vez la página vuelve a pedir usuario y clave."""
    resp = RedirectResponse("/", status_code=303)
    resp.delete_cookie(compartir.COOKIE)
    return resp


@app.get("/v1/acceso/yo", dependencies=[Depends(acceso)])
def acceso_yo(request: Request):
    """Quién entra: el equipo (todo) o un invitado (con sus permisos). La página oculta lo que no se le dio."""
    inv = getattr(request.state, "invitado", None)
    if inv is None:
        return {"equipo": True}
    return {"equipo": False, "nombre": inv["nombre"], "vence": inv["vence"], "permisos": inv["permisos"], "descargas": inv.get("descargas", False)}


@app.get("/v1/compartir", dependencies=[Depends(acceso)])
def compartir_listar():
    """Las invitaciones (enlaces de acceso) y lo que se puede compartir. Solo el equipo."""
    return {"invitaciones": compartir.listar(),
            "sectores": {"lor": compartir.SECTORES_REGION, "smn": compartir.SECTORES_REGION, "uca": compartir.SECTORES_REGION, "tres": compartir.SECTORES_PERU},
            "existen": {t: sorted(v) for t, v in compartir.EXISTEN.items()}, "pestañas": compartir.PESTAÑAS}


@app.post("/v1/compartir", dependencies=[Depends(acceso)])
def compartir_crear(request: Request, cuerpo: dict = Body(...)):
    """Crea una invitación: {nombre, dias, permisos: {lor: [sectores], smn: [...], uca: [...], tres: [...]}}. El enlace solo se muestra ahora."""
    try:
        ident, token = compartir.crear(cuerpo.get("nombre"), cuerpo.get("dias", 30), cuerpo.get("permisos"), bool(cuerpo.get("descargas")))
    except (ValueError, TypeError) as e:
        raise HTTPException(422, str(e))
    base = str(request.base_url).rstrip("/")
    if request.headers.get("x-forwarded-proto") == "https":
        base = base.replace("http://", "https://", 1)
    return {"id": ident, "enlace": f"{base}/?t={token}"}


@app.delete("/v1/compartir/{ident}", dependencies=[Depends(acceso)])
def compartir_revocar(ident: str):
    if not compartir.revocar(ident):
        raise HTTPException(404, "No hay esa invitación.")
    return {"revocada": ident}


@app.get("/v1/catalogo", dependencies=[Depends(acceso)])
def catalogo():
    return {"grupos": GRUPOS,
            "bases": [{"id": b.id, "grupo": b.grupo, "etiqueta": b.etiqueta, "nombre": b.nombre, "hoja": b.hoja,
                       "columnas": b.columnas, "anchos": b.anchos, "valor": b.valor, "periodicidad": b.periodicidad,
                       "usa_niveles": b.usa_niveles, "descripcion": b.descripcion, "departamentos": list(b.departamentos)}
                      for b in BASES.values()],
            "departamentos": [{"codigo": c, "nombre": n} for c, n in DEPARTAMENTOS.items()],
            "niveles": list(NIVELES),
            "empleo": {"regiones": empleo.REGIONES, "grupos": empleo.GRUPOS_REGIONES}}


@app.get("/v1/estado", dependencies=[Depends(acceso)])
def estado():
    return {"bases": db.disponibilidad(), "ultima_carga": db.ultima_carga(), "hidrologia": hidrologia.hay_datos()}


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
    """Carga los CSV del scraper (sueltos o la carpeta Scrapeo/output en un .zip), PIM_Funcion.xlsx o los Excel de pesca.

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


@app.get("/v1/drae", dependencies=[Depends(acceso)])
def drae_graficos(departamento: str = Query(..., pattern="^(16|22|25)$")):
    """Gráficos DRAE del departamento: los de sus SERIES (.xlsx subido en Actualizar), con sus datos y su formato."""
    return drae.leer(departamento)


@app.post("/v1/drae/titulo", dependencies=[Depends(acceso)])
def drae_titulo(departamento: str = Query(..., pattern="^(16|22|25)$"), orden: int = Query(..., ge=1), cuerpo: dict = Body(...)):
    """Corrige el título (y subtítulo) de un gráfico DRAE."""
    titulo, sub = str(cuerpo.get("titulo", ""))[:200], str(cuerpo.get("subtitulo", ""))[:120]
    if not drae.cambiar_titulo(departamento, orden, titulo, sub):
        raise HTTPException(404, "No existe ese gráfico.")
    return {"ok": True}


@app.post("/v1/drae/ocultar", dependencies=[Depends(acceso)])
def drae_ocultar(departamento: str = Query(..., pattern="^(16|22|25)$"), orden: int = Query(..., ge=1), oculto: bool = True):
    """Oculta (o vuelve a mostrar) un gráfico DRAE; se recuerda aunque se vuelvan a cargar las SERIES."""
    if not drae.ocultar(departamento, orden, oculto):
        raise HTTPException(404, "No existe ese gráfico.")
    return {"ok": True, "oculto": oculto}


@app.get("/v1/hidrocarburos/almacen", dependencies=[Depends(acceso)])
def hidro_almacen():
    """Lo que el flujo de hidrocarburos guarda en la página (archivos y MB de DATA y CONTROL), la última carga en las bases
    y las últimas corridas del flujo en GitHub."""
    salida = {"resumen": almacen.resumen(), "ultima": almacen.ultima(), "configurado": mef.configurado(), "corridas": []}
    if mef.configurado():
        try:
            salida["corridas"] = mef.corridas(nombre="hidrocarburos")
        except (mef.ErrorGitHub, OSError) as e:
            salida["error"] = str(e)
    return salida


@app.post("/v1/hidrocarburos/cargar", dependencies=[Depends(acceso)])
def hidro_cargar(todo: bool = False, origen: str = Query("botón de la página", max_length=60)):
    """Vuelve a cargar en las bases los CSV nuevos o modificados del almacén (todos, con todo=true) y el mapa."""
    try:
        return almacen.sincronizar(origen=origen, todo=todo)
    except almacen.SincronizacionEnCurso as e:
        raise HTTPException(409, str(e))


@app.post("/v1/hidrocarburos/actualizar", dependencies=[Depends(acceso)])
def hidro_actualizar(modo: str = Query("diario", pattern="^(diario|mensual)$")):
    """Lanza en GitHub Actions el flujo de hidrocarburos (PERUPETRO; mensual: también el canon municipal del MEF)."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
    try:
        mef.lanzar(nombre="hidrocarburos", inputs={"modo": modo})
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True, "modo": modo}


@app.get("/v1/hidrocarburos/archivos", dependencies=[Depends(acceso)])
def hidro_archivos():
    """Carpetas y archivos del almacén de hidrocarburos (sin el contenido)."""
    return {"archivos": almacen.arbol(), "raices": almacen.RAICES}


@app.get("/v1/hidrocarburos/archivos/descargar", dependencies=[Depends(acceso)])
def hidro_archivo(id: str = Query(..., max_length=80), formato: str = Query("original", pattern="^(original|xlsx)$")):
    """Un archivo del almacén tal cual, o un CSV convertido a Excel (formato=xlsx). Los CSV están en UTF-8, pero algunos
    visores (Google Sheets en el celular, Excel con doble clic) los leen como Latin-1 y muestran «AÃ‘O»: el Excel no tiene
    ese problema."""
    try:
        nombre, contenido = almacen.descargar(id)
    except FileNotFoundError:
        raise HTTPException(404, "No hay ese archivo en el almacén.")
    if nombre.lower().endswith(".csv") and formato == "xlsx":
        try:
            df = pd.read_csv(io.BytesIO(contenido), sep=None, engine="python", encoding="utf-8-sig")
        except Exception as e:
            raise HTTPException(422, f"No se pudo leer {nombre} como tabla: {e}")
        if len(df) > 1_000_000:
            raise HTTPException(422, f"{nombre} tiene {len(df):,} filas: pasa del límite de Excel. Bájalo en CSV.")
        buf = io.BytesIO()
        df.to_excel(buf, index=False, sheet_name=re.sub(r"[\\/*?:\[\]]", "", nombre[:-4])[:31] or "Hoja1")
        return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(nombre[:-4] + ".xlsx"))
    tipo = "text/csv; charset=utf-8" if nombre.lower().endswith(".csv") else "application/octet-stream"
    return Response(contenido, media_type=tipo, headers=_adjunto(nombre))


# ── Hidrología: nivel y caudal de los ríos (SENAMHI) ──
@app.get("/v1/hidrologia", dependencies=[Depends(acceso)])
def hidrologia_estado():
    """Qué hay guardado: día de la última recolección, última fecha con dato, filas y estaciones."""
    return hidrologia.estado()


@app.get("/v1/hidrologia/crudo/indice", dependencies=[Depends(acceso)])
def hidrologia_indice():
    """{pieza: huella} de lo ya guardado: la página lo compara con el archivo del navegador y sube solo lo que cambió."""
    return {"piezas": hidrologia.indice()}


@app.post("/v1/hidrologia/crudo", dependencies=[Depends(acceso)])
def hidrologia_subir(cuerpo: dict = Body(...)):
    """Guarda un lote de piezas del archivo «SENAMHI_crudo_….json» (la página lo parte y lo manda por lotes)."""
    piezas = cuerpo.get("piezas")
    if not isinstance(piezas, list) or len(piezas) > 5000 or not all(isinstance(p, dict) for p in piezas):
        raise HTTPException(422, "Se espera una lista de piezas (hasta 5 000 por envío).")
    try:
        return hidrologia.guardar(piezas, str(cuerpo.get("dia", "")))
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/v1/hidrologia/crudo/descargar", dependencies=[Depends(acceso)])
def hidrologia_crudo_descargar():
    """Todo lo guardado como un solo JSON del recolector (comprimido en .zip), para tener la copia o subirlo a otro lado."""
    if not hidrologia.hay_datos():
        raise HTTPException(404, "Todavía no hay datos de SENAMHI en la página.")
    nombre, ruta = hidrologia.crudo_completo()
    return FileResponse(ruta, media_type="application/zip", headers=_adjunto(nombre), background=BackgroundTask(os.remove, ruta))


@app.get("/v1/hidrologia/estaciones", dependencies=[Depends(acceso)])
def hidrologia_estaciones(departamento: str = Query(..., pattern="^(16|22|25|todos)$")):
    """Estaciones del departamento con datos, sus variables, años hidrológicos y el último dato."""
    if not hidrologia.hay_datos():
        return {"estaciones": [], "resumen": {"hay": False}}
    return {"estaciones": hidrologia.estaciones_de(departamento), "resumen": hidrologia.estado()}


@app.get("/v1/hidrologia/serie", dependencies=[Depends(acceso)])
def hidrologia_serie(estacion: str = Query(..., max_length=40, pattern="^[^:]+$"), variable: str = Query("NIVEL", pattern="^(NIVEL|CAUDAL)$"),
                     anio: int = Query(..., ge=2000, le=2100)):
    """El hidrograma de un año hidrológico (setiembre a agosto), como el gráfico de SENAMHI."""
    s = hidrologia.serie(estacion, variable, anio)
    if s is None:
        raise HTTPException(404, "No hay datos de esa estación, variable y año.")
    return s


@app.get("/v1/hidrologia/anios", dependencies=[Depends(acceso)])
def hidrologia_anios(estacion: str = Query(..., max_length=40, pattern="^[^:]+$"), variable: str = Query("NIVEL", pattern="^(NIVEL|CAUDAL)$")):
    """Todos los años hidrológicos de la estación sobre el mismo eje (setiembre a agosto), para compararlos."""
    s = hidrologia.anios(estacion, variable)
    if s is None:
        raise HTTPException(404, "No hay datos de esa estación y variable.")
    return s


@app.get("/v1/hidrologia/rango", dependencies=[Depends(acceso)])
def hidrologia_rango(estacion: str = Query(..., max_length=40, pattern="^[^:]+$"), variable: str = Query("NIVEL", pattern="^(NIVEL|CAUDAL)$"),
                     desde: date = Query(...), hasta: date = Query(...)):
    """La serie continua entre dos fechas, con el promedio histórico, el mínimo y máximo, los umbrales y el año anterior."""
    try:
        s = hidrologia.rango(estacion, variable, desde, hasta)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if s is None:
        raise HTTPException(404, "No hay datos de esa estación y variable entre esas fechas.")
    return s


@app.get("/v1/hidrologia/reporte", dependencies=[Depends(acceso)])
def hidrologia_reporte(formato: str = Query("pptx", pattern="^(pptx|xlsx)$")):
    """Reporte de situación hídrica de la zona Oriente (Loreto, San Martín, Ucayali): el PowerPoint, o el Excel con sus datos y gráficos."""
    from .hidrologia import reporte_hidrico
    D = reporte_hidrico.datos()
    if D is None:
        raise HTTPException(404, "Todavía no hay datos de SENAMHI en la página: súbelos en «Actualizar».")
    nombre = f"Reporte situación hídrica - Oriente - {D['fecha']:%Y-%m-%d}"
    if formato == "xlsx":
        return Response(reporte_hidrico.excel(D), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers=_adjunto(nombre + ".xlsx"))
    return Response(reporte_hidrico.powerpoint(D), media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation", headers=_adjunto(nombre + ".pptx"))


@app.get("/v1/hidrologia/paquete", dependencies=[Depends(acceso)])
def hidrologia_paquete():
    """El zip para compartir: todos los datos de los ríos en Excel con nombres claros, un LEEME.txt y el diccionario de variables.
    Se arma aparte: mientras tanto responde 202 y la página vuelve a preguntar."""
    if not hidrologia.hay_datos():
        raise HTTPException(404, "Todavía no hay datos de SENAMHI en la página: súbelos en «Actualizar».")
    estado, ruta = hidrologia.paquete_legible()
    if estado == "armando":
        return JSONResponse({"estado": "armando"}, status_code=202)
    if estado == "error":
        raise HTTPException(500, "No se pudo armar el paquete: " + hidrologia._paquete["error"])
    dia = str(hidrologia.estado().get("recolectado") or date.today().isoformat())[:10]
    return FileResponse(ruta, media_type="application/zip", headers=_adjunto(f"SENAMHI_Rios_del_Peru_{dia}.zip"))


@app.get("/v1/hidrologia/descargar", dependencies=[Depends(acceso)])
def hidrologia_descargar(archivo: str = Query("diario", pattern="^(diario|no-publicado|info-diaria|mensual|estaciones|control|control-info|control-mensual|log|todo)$"),
                         departamento: str = Query("", pattern="^(16|22|25)?$"), formato: str = Query("csv", pattern="^(csv|xlsx)$")):
    """Los CSV del scraper (los mismos que arma el notebook), de todo el país o de un departamento; en CSV o en Excel."""
    if not hidrologia.hay_datos():
        raise HTTPException(404, "Todavía no hay datos de SENAMHI en la página: súbelos en «Actualizar».")
    if archivo == "todo":
        sufijo = "_" + hidrologia.DEPTOS[departamento].replace(" ", "_") if departamento else ""
        return Response(hidrologia.paquete(departamento), media_type="application/zip", headers=_adjunto(f"SENAMHI_rios{sufijo}.zip"))
    nombre, ruta = hidrologia.filtrar(archivo, departamento)
    if formato == "csv":
        return FileResponse(ruta, media_type="text/csv; charset=utf-8", headers=_adjunto(nombre))
    with open(ruta, "rb") as fh:                                   # se cuentan las filas antes de cargar nada en memoria
        n_filas = max(0, sum(1 for _ in fh) - 1)
    if n_filas > 150_000:
        raise HTTPException(422, f"{nombre} tiene {n_filas:,} filas: es mucho para armar el Excel aquí. Bájalo en CSV, o elige un departamento.")
    df = pd.read_csv(ruta, encoding="utf-8-sig", dtype={"COD_ESTACION": str})
    buf = io.BytesIO()
    df.to_excel(buf, index=False, sheet_name="Datos")
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers=_adjunto(nombre[:-4] + ".xlsx"))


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
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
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
    """Cancela una corrida en curso de un scraper de la página (MEF, 3 archivos, empleo, hidrocarburos, …) en GitHub Actions.
    La carga en la base se hace al final de cada corrida: lo cancelado no deja nada a medias."""
    if not mef.configurado():
        raise HTTPException(503, "Falta GITHUB_ACCIONES_TOKEN en Render para hablar con GitHub.")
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
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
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
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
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


@app.get("/v1/empleo", dependencies=[Depends(acceso)])
def empleo_estado():
    """Si el botón «Actualizar empleo» está configurado y las últimas corridas del scraper de empleo en GitHub."""
    if not mef.configurado():
        return {"configurado": False, "corridas": []}
    try:
        return {"configurado": True, "corridas": _con_progreso(mef.corridas(nombre="empleo"))}
    except (mef.ErrorGitHub, OSError) as e:
        return {"configurado": True, "corridas": [], "error": str(e)}


@app.post("/v1/empleo/actualizar", dependencies=[Depends(acceso)])
def empleo_actualizar(regiones: str = Query("TODAS", pattern=r"^[A-Za-zÁÉÍÓÚáéíóúÑñ ,]{3,300}$"),
                      desde: str = Query("", pattern=r"^(|20\d\d)$"), sectores: bool = False):
    """Lanza el scraper de empleo (Power BI del MTPE) en GitHub Actions; al terminar carga los datos en la base."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
    try:
        mef.lanzar(nombre="empleo", inputs={"regiones": regiones, "desde": desde, "sectores": sectores})
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True, "regiones": regiones}


def _empleo_todo(deptos, desde, hasta):
    """El total de cada región (base «empleo») y los sectores (base «empleo-sectores») juntos, como el Excel del scraper.
    Donde hay fila «Total» manda esa; si una región solo tiene sectores, el total es su suma."""
    return pd.concat([db.leer("empleo", deptos, [], desde, hasta), db.leer("empleo-sectores", deptos, [], desde, hasta)], ignore_index=True)


@app.get("/v1/empleo/totales", dependencies=[Depends(acceso)])
def empleo_totales(desde: int = Query(2025, ge=2000, le=2100), formato: str = Query("json", pattern="^(json|xlsx|long|csv)$")):
    """El total de trabajadores asalariados privados formales de cada región por mes (desde enero de «desde»), con la
    variación % respecto al mismo mes del año anterior. xlsx: regiones en filas y meses en columnas; long (Excel) y csv:
    una fila por región y mes (AÑO, MES, REGIÓN, EMPLEO, VAR_%)."""
    deptos = sorted({empleo.depto_de(r) for r in empleo.REGIONES})
    x = empleo.totales(_empleo_todo(deptos, f"{desde - 1}-01", "2100-12"), desde)
    hasta = (x["ultimo"] or "")[:4]
    if formato in ("long", "csv"):
        df = empleo.long_totales(x)
        nombre = f"Empleo total por región LONG {desde}-{hasta}"
        if formato == "csv":
            return Response(archivos.csv(df), media_type="text/csv", headers=_adjunto(nombre + ".csv"))
        buf = io.BytesIO()
        df.to_excel(buf, index=False, sheet_name="Empleo")
        return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(nombre + ".xlsx"))
    if formato == "xlsx":
        return Response(empleo.excel_totales(x), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"Empleo total por región {desde}-{(x['ultimo'] or '')[:4]}.xlsx"))
    return x


@app.get("/v1/empleo/sectores", dependencies=[Depends(acceso)])
def empleo_sectores(desde: int = Query(2016, ge=2000, le=2100), actividad: str = "Agrícola",
                    formato: str = Query("json", pattern="^(json|xlsx|long|csv)$")):
    """Trabajadores de cada región por mes en una actividad económica (base aparte «empleo-sectores»), con la var. %
    interanual. long/csv: todas las actividades, una fila por región, actividad y mes."""
    if actividad not in empleo.ACTIVIDADES and actividad != "Todos":
        raise HTTPException(422, f"Actividad no válida: {actividad}. Usa «Todos» o una de: {', '.join(empleo.ACTIVIDADES)}.")
    deptos = sorted({empleo.depto_de(r) for r in empleo.REGIONES})
    df = db.leer("empleo-sectores", deptos, [], f"{desde - 1}-01", "2100-12")
    if formato in ("long", "csv"):
        out = empleo.long_sectores(df, desde)
        nombre = f"Empleo por sectores LONG {desde}"
        if formato == "csv":
            return Response(archivos.csv(out), media_type="text/csv", headers=_adjunto(nombre + ".csv"))
        buf = io.BytesIO()
        out.to_excel(buf, index=False, sheet_name="Empleo sectores")
        return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(nombre + ".xlsx"))
    x = empleo.todos_sectores(df, desde) if actividad == "Todos" else empleo.totales(empleo.de_actividad(df, actividad), desde)
    if formato == "xlsx":
        sector = "POR SECTORES" if actividad == "Todos" else actividad.upper()
        return Response(empleo.excel_totales(x, f"TRABAJADORES ASALARIADOS PRIVADOS FORMALES · {sector} · POR REGIÓN"),
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"Empleo {'todos los sectores' if actividad == 'Todos' else actividad} por región {desde}.xlsx"))
    return {**x, "actividad": actividad, "actividades": empleo.ACTIVIDADES}


@app.get("/v1/descargas/empleo", dependencies=[Depends(acceso)])
def descarga_empleo(regiones: str = "todas", desde: str = "", hasta: str = "",
                    formato: str = Query("xlsx", pattern="^(xlsx|csv|json)$"), filas: int = Query(10, ge=0, le=100)):
    """Empleo en el formato LONG del scraper (AÑO, MES, REGIÓN, ACTIVIDAD_ECONOMICA, EMPLEO), una hoja.

    regiones: nombres separados por comas (con o sin tildes: «Loreto,San Martin,Lima Metropolitana») o «todas».
    desde/hasta AAAA-MM opcionales (vacío = todo lo cargado). formato=json da el conteo y una muestra de `filas` filas.
    """
    if regiones.strip().lower() == "todas":
        pedidas = list(empleo.REGIONES)
    else:
        pedidas, malas = [], []
        for r in (x.strip() for x in regiones.split(",") if x.strip()):
            (pedidas.append(empleo.region_de(r)) if empleo.region_de(r) else malas.append(r))
        if malas or not pedidas:
            raise HTTPException(422, f"Región no válida: {', '.join(malas) or '(ninguna)'}. Usa los nombres de /v1/catalogo (empleo.regiones) o «todas».")
    for p in (desde, hasta):
        if p and not _RE_PERIODO.match(p):
            raise HTTPException(422, f"Periodo no válido: {p!r} (formato AAAA-MM).")
    if desde and hasta and desde > hasta:
        raise HTTPException(422, f"El periodo está al revés: desde={desde} es posterior a hasta={hasta}.")
    deptos = sorted({empleo.depto_de(r) for r in pedidas})
    df = empleo.long(_empleo_todo(deptos, desde or "1990-01", hasta or "2100-12"), pedidas)
    nombre = empleo.nombre_long(pedidas)
    if formato == "json":
        con_datos, p = set(df["REGIÓN"].map(empleo.region_de)), df["AÑO"] * 100 + df["MES"]
        mes = lambda x: f"{x // 100}-{x % 100:02d}" if len(df) else None
        return {"archivo": nombre, "filas": len(df), "columnas": empleo.COLUMNAS, "muestra": _registros(df.head(filas)),
                "desde": mes(p.min()), "hasta": mes(p.max()), "sin_datos": [r for r in pedidas if r not in con_datos]}
    if formato == "csv":
        return Response(archivos.csv(df), media_type="text/csv",
                        headers=_adjunto(nombre[:-5] + ".csv"))
    buf = io.BytesIO()
    df.to_excel(buf, index=False)                      # igual que el notebook: una hoja, sin formato
    return Response(buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers=_adjunto(nombre))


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


@app.get("/v1/cuadros/ejecucion", dependencies=[Depends(acceso)])
def cuadro_ejecucion(departamento: str = Query(..., pattern=r"^\d{2}$"), sector: str = Query("gasto", pattern="^(gasto|inversion)$"),
                     periodo: str = "", comparar: str = "", formato: str = Query("json", pattern="^(json|xlsx)$"), anexos: bool = False,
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
    if anexos:          # los anexos de la síntesis (13 meses por nivel de gobierno), para «Cuadros y gráficos BCRP»
        base = ejecucion.panel_no_financiero(db.leer("gasto-dev-generica", [departamento], niveles, "1990-01", "2100-12")) if sector == "gasto" else panel
        c["anexos"] = ejecucion.anexos(sector, base, int(c["periodo"].replace("-", "")))
    if formato == "xlsx":
        v = None
        if sector == "inversion":
            v = ejecucion.variaciones(panel, _panel_muni(departamento), c["periodo"], str(c["comparar"]))
        nombre = f"{'Gasto corriente' if sector == 'gasto' else 'Inversión pública'} {region}{' ' + ejecucion.CORTO[nivel] if nivel else ''} {c['periodo']} vs {c['comparar']}.xlsx"
        return Response(ejecucion.excel(region, c, v), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(nombre))
    return {"region": region, "cuadros": c, "ipc": ipc.estado()}


@app.post("/v1/bcrp/excel", dependencies=[Depends(acceso)])
def bcrp_excel_(cuerpo: dict = Body(...)):
    """Excel de un cuadro de «Cuadros y gráficos BCRP» con el formato de la síntesis: {tipo: cuadro|anexo|barras|barraslinea|circular|hbarras, spec, nombre}."""
    tipo, spec = cuerpo.get("tipo"), cuerpo.get("spec")
    if tipo not in ("cuadro", "anexo", "barras", "barraslinea", "circular", "hbarras") or not isinstance(spec, dict):
        raise HTTPException(422, "Falta el tipo (cuadro, anexo, barras, barraslinea, circular o hbarras) o los datos del cuadro.")
    try:
        contenido = bcrp_excel.libro(tipo, spec)
    except (KeyError, TypeError, ValueError) as e:
        raise HTTPException(422, f"No se pudo armar el Excel: {e}")
    nombre = re.sub(r"[^\w\- .°]+", "", str(cuerpo.get("nombre") or "Cuadro BCRP"))[:100] or "Cuadro BCRP"
    return Response(contenido, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers=_adjunto(f"{nombre}.xlsx"))


@app.get("/v1/contraste/ejecucion", dependencies=[Depends(acceso)])
def contraste_ejecucion(departamento: str = Query(..., pattern=r"^\d{2}$"), sector: str = Query("gasto", pattern="^(gasto|inversion)$")):
    """Lo que tiene la página contra lo publicado por el MEF en la vista anual de Consulta Amigable (los CSV de CONTROL
    del scraper), por bloque, nivel de gobierno y año."""
    _ejecucion(departamento, "", "")
    return {"contraste": controles.contraste(departamento, sector)}


@app.get("/v1/ejecucion/estad", dependencies=[Depends(acceso)])
def ejecucion_estad(departamento: str = Query(..., pattern=r"^(16|22|25)$"), desde: str = Query("", pattern=r"^(\d{4}-\d{2})?$"),
                    hasta: str = Query("", pattern=r"^(\d{4}-\d{2})?$"), formato: str = Query("json", pattern="^(json|xlsx)$"),
                    sector: str = Query("", pattern="^(gasto|inversion)?$")):
    """Las hojas de gasto e inversión del ESTAD (G.N., G.R. y G.L.) armadas con los datos del MEF de la página, mes a mes,
    con las diferencias contra el último ESTAD subido. Por defecto, de enero al último mes con datos."""
    if desde and hasta and desde > hasta:
        raise HTTPException(422, "«Desde» no puede ser posterior a «hasta».")
    if formato == "xlsx":                       # el Excel lleva todos los años que tiene la página, hasta «hasta» (se arma una sola vez)
        hasta = hasta or estad_fiscal.ultimo_mes(departamento)
        e = estad_fiscal.armar(departamento, f"{estad_fiscal.primer_anio(departamento)}-01", hasta, sector or None) if hasta else None
        if e is None:
            raise HTTPException(404, "Todavía no hay gasto del MEF en la página para esta región.")
        return Response(estad_fiscal.excel(e, departamento), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"ESTAD gasto e inversion {estad_fiscal.CORTO[departamento]} hasta {e['hasta']}.xlsx"))
    e = estad_fiscal.armar(departamento, desde or None, hasta or None, sector or None)
    if e is None:
        raise HTTPException(404, "Todavía no hay gasto del MEF en la página para esta región.")
    return {**e, "diferencias": estad_fiscal.diferencias(e)}


@app.get("/v1/fiscal/consulta", dependencies=[Depends(acceso)])
def consulta_fiscal(request: Request, q: str = Query("", max_length=300), departamento: str = Query("16", pattern=r"^\d{2}$"),
                    sector: str = Query("inversion", pattern="^(gasto|inversion)$")):
    """Consulta en palabras sencillas, sin IA («inversión de Loreto en octubre de 2026»): reglas fijas leen la pregunta y
    la respuesta sale de los mismos cuadros de ejecución. departamento y sector: los de la página abierta, por si la
    pregunta no los dice. Un invitado solo recibe respuestas de los sectores y regiones que se le compartieron."""
    return _consulta_fiscal(getattr(request.state, "invitado", None), q, departamento, sector)


def _consulta_fiscal(inv, q, departamento, sector):
    if not q.strip():
        return {"respuesta": None, "sugerencias": consulta.sugerencias(sector)}
    charla = consulta.charla(q)
    if charla:
        return {"respuesta": None, "mensaje": charla, "sugerencias": consulta.sugerencias(sector)}
    p = consulta.entender(q, departamento, sector)
    if not p["reconocido"]:
        return {"respuesta": None, "mensaje": "No reconocí la pregunta. " + consulta.AYUDA, "sugerencias": consulta.sugerencias(sector)}
    d, sec = p["departamento"], p["sector"]
    corr = [{"escrito": a, "entendido": b} for a, b in p["correcciones"]]
    if inv and not compartir.depto_ok(inv["permisos"], sec, d):
        raise HTTPException(403, "Esa consulta no está incluida en el acceso que recibiste.")
    region = _ejecucion(d, "", "")
    if p["tema"] == "proyectos":
        j = proyectos(d, "")
        if not j.get("proyectos"):
            return {"respuesta": None, "aviso": f"Todavía no se consultaron los proyectos de {region}: se consultan solos al terminar cada corrida del scraper del MEF.",
                    "correcciones": corr, "sugerencias": consulta.sugerencias("inversion")}
        t_q, _ = consulta.corregir(q)
        sentido = "cayo" if re.search(r"\bcayo\b", t_q) else "crecio" if re.search(r"\bcrecio\b", t_q) else None
        r = consulta.responder_proyectos(j, region, p["nivel"], sentido)
        return {"respuesta": r, "correcciones": corr, "sugerencias": consulta.sugerencias("inversion"),
                "ir": {"departamento": d, "sector": "inversion", "periodo": j["periodo"], "comparar": "", "nivel": p["nivel"] or "", "pestana": "Proyectos"}}
    niveles = list(NIVELES.values())
    ipc.refrescar()
    if sec == "gasto":
        panel, pim = ejecucion.panel_gasto(db.leer("gasto-dev-generica", [d], niveles, "1990-01", "2100-12")), None
    else:
        panel = _panel_inversion(d)
        pim = ejecucion.panel_pim(db.leer("inv-pim-funcion", [d], niveles, "1990-01", "2100-12"))
    if panel.empty:
        return {"respuesta": None, "aviso": f"Todavía no hay datos del MEF de {region} para {'la inversión' if sec == 'inversion' else 'el gasto'}.",
                "correcciones": corr, "sugerencias": consulta.sugerencias(sec)}
    hay = sorted(set(panel["P"]))
    ultimo = hay[-1]
    if p.get("por_anio") and p["tema"] in (None, "niveles") and not p["item"]:
        # «en cada año», «por año», «desde 2020»: los años del panel
        anios = [a for a in re.findall(r"\b(20\d{2}|19\d{2})\b", consulta.corregir(q)[0])]
        desde = int(min(anios)) if anios else None
        hasta = int(max(anios)) if len(anios) > 1 else None
        r = consulta.responder_anual(p, panel, sec, region, desde, hasta)
        return {"respuesta": r, "correcciones": corr, "sugerencias": consulta.sugerencias(sec),
                "ir": {"departamento": d, "sector": sec, "periodo": f"{ultimo // 100}-{ultimo % 100:02d}", "comparar": "", "nivel": p["nivel"] or ""}}
    consulta.aplicar_tiempo(p, ultimo)
    anio = p["anio"] or (ultimo // 100 if not p["mes"] or p["mes"] <= ultimo % 100 else ultimo // 100 - 1)
    mes = p["mes"] or (12 if anio < ultimo // 100 else ultimo % 100)
    periodo = anio * 100 + mes
    if periodo not in hay:
        del_anio = [x for x in hay if x // 100 == anio]
        if p["mes"] or not del_anio:
            return {"respuesta": None, "aviso": f"No hay datos de {ejecucion.etiqueta(periodo)} para {region}. El último mes con datos es {ejecucion.etiqueta(ultimo)}.",
                    "correcciones": corr, "sugerencias": consulta.sugerencias(sec)}
        periodo = del_anio[-1]
    comparar = p["comparar"] if p["comparar"] and p["comparar"] < periodo // 100 else None
    try:
        c = ejecucion.cuadros(sec, panel, pim, ipc.serie(), f"{periodo // 100}-{periodo % 100:02d}", str(comparar) if comparar else None, p["nivel"])
    except ValueError as e:
        return {"respuesta": None, "aviso": str(e), "correcciones": corr, "sugerencias": consulta.sugerencias(sec)}
    t_q, _ = consulta.corregir(q)
    eje = asistente._eje(t_q)
    if eje:
        # «¿qué región invierte más?»: el mismo periodo en cada región; «¿en qué mes se invirtió más?»: cada mes del año
        p["sentido"] = "menos" if re.search(r"\b(menos|menor|peor|minimo)\b", t_q) and not re.search(r"\b(mas|mayor|mejor)\b", t_q) else "mas"
        p["por_var"] = bool(re.search(r"\b(crecio|cayo|vario|variacion|aumento|subio)\b", t_q))
        datos = []
        if eje == "region":
            for dx in ("16", "22", "25"):
                if inv and not compartir.depto_ok(inv["permisos"], sec, dx):
                    continue
                try:
                    px = panel if dx == d else (ejecucion.panel_gasto(db.leer("gasto-dev-generica", [dx], niveles, "1990-01", "2100-12"))
                                                if sec == "gasto" else _panel_inversion(dx))
                    if px.empty or periodo not in set(px["P"]):
                        continue
                    pimx = pim if dx == d or sec == "gasto" else ejecucion.panel_pim(db.leer("inv-pim-funcion", [dx], niveles, "1990-01", "2100-12"))
                    cx = c if dx == d else ejecucion.cuadros(sec, px, pimx, ipc.serie(), c["periodo"], str(c["comparar"]), p["nivel"])
                except (ValueError, KeyError):
                    continue
                datos.append((_ejecucion(dx, "", ""), cx))
            r = consulta.responder_regiones(p, datos, c)
        else:
            anio = periodo // 100
            for x in [y for y in hay if y // 100 == anio]:
                try:
                    cx = c if x == periodo else ejecucion.cuadros(sec, panel, pim, ipc.serie(), f"{anio}-{x % 100:02d}", None, p["nivel"])
                except ValueError:
                    continue
                datos.append((x % 100, cx))
            r = consulta.responder_meses(p, datos, region, anio)
        return {"respuesta": r, "correcciones": corr, "sugerencias": consulta.sugerencias(sec),
                "ir": {"departamento": d, "sector": sec, "periodo": c["periodo"], "comparar": str(c["comparar"]), "nivel": c["nivel"] or ""}}
    v = ejecucion.variaciones(panel, _panel_muni(d), c["periodo"], str(c["comparar"])) if p["tema"] == "variaciones" else None
    serie = None
    if p["ultimos"] and p["tema"] is None:
        # «los últimos N meses»: el cuadro de cada mes (con su comparación con el mismo mes del año anterior)
        meses = [x for x in hay if x <= periodo][-p["ultimos"]:]
        serie = []
        for x in meses:
            try:
                cx = c if x == periodo else ejecucion.cuadros(sec, panel, pim, ipc.serie(), f"{x // 100}-{x % 100:02d}", None, p["nivel"])
            except ValueError:
                continue
            serie.append((cx, consulta.fila_de(p, cx)[0]))
    r = consulta.responder(p, c, region, v, serie)
    return {"respuesta": r, "correcciones": corr, "ir": {"departamento": d, "sector": sec, "periodo": c["periodo"], "comparar": str(c["comparar"]), "nivel": c["nivel"] or ""},
            "sugerencias": consulta.sugerencias(sec)}


MESES_NOMBRE = ejecucion.MESES
_CUADRO_SECTOR = {"pesca": lambda d, per, comp: cuadro_pesca(d, per, comp, "json"),
                  "hidro": lambda d, per, comp: cuadro_hidrocarburos(d, per, "json"),
                  "manu": lambda d, per, comp: cuadro_manufactura(d, per, "json"),
                  "empleo": lambda d, per, comp: cuadro_empleo(d, per, "json"),
                  "expo": lambda d, per, comp: cuadro_exportaciones(d, per, "expo", "json"),
                  "impo": lambda d, per, comp: cuadro_exportaciones(d, per, "impo", "json")}


@app.get("/v1/consulta", dependencies=[Depends(acceso)])
def consulta_sector(request: Request, q: str = Query("", max_length=300), departamento: str = Query("16", pattern=r"^\d{2}$"),
                    sector: str = Query("", pattern="^(|pesca|hidro|manu|empleo|expo|impo|gasto|inversion)$")):
    """El asistente de la página, sin IA: responde con los cuadros del sector que nombra la pregunta o, si no nombra
    ninguno, del sector de la página abierta (departamento y sector). Gasto e inversión van a la consulta fiscal; el
    resto, a `asistente`. Un invitado solo recibe respuestas de lo que se le compartió."""
    inv = getattr(request.state, "invitado", None)
    if not q.strip():
        if sector in ("gasto", "inversion"):
            return _consulta_fiscal(inv, q, departamento, sector)
        return {"respuesta": None, "sugerencias": _sugerencias_sector(sector, departamento, inv)}
    dicho = asistente.sector_de(q, sector)
    if dicho == "fiscal" or (dicho is None and sector in ("gasto", "inversion")):
        r = _consulta_fiscal(inv, q, departamento, sector if sector in ("gasto", "inversion") else "inversion")
        if r.get("mensaje") and r["mensaje"].startswith("No reconocí") and dicho is None:
            r["mensaje"] = "No reconocí la pregunta. " + consulta.AYUDA
        return r
    charla = consulta.charla(q)
    if charla:
        return {"respuesta": None, "mensaje": charla if "presupuesto" not in charla and "inversión" not in charla else asistente.ayuda(sector or None),
                "sugerencias": _sugerencias_sector(sector, departamento, inv)}
    sec = dicho or (sector if sector in asistente.QUE else None)
    t_norm, _ = consulta.corregir(q)
    d = consulta._departamento(t_norm) or departamento
    if sec is None:
        return {"respuesta": None, "mensaje": "¿De qué sector? " + asistente.ayuda(), "sugerencias": []}
    if inv and not compartir.depto_ok(inv["permisos"], sec, d):
        raise HTTPException(403, "Esa consulta no está incluida en el acceso que recibiste.")
    region = DEPARTAMENTOS[d].title().replace(" De ", " de ") if d in DEPARTAMENTOS else d
    que = asistente.NOMBRE[sec].lower()
    try:
        base = _CUADRO_SECTOR[sec](d, "", "")
    except (HTTPException, KeyError, ValueError):
        base = {"cuadros": None}
    c0 = base.get("cuadros")
    if not c0:
        return {"respuesta": None, "aviso": f"No hay datos de {que} de {region} en la página.", "sugerencias": []}
    lista0, _ = asistente.filas(sec, c0)
    p = asistente.entender(q, asistente.vocabulario(lista0))
    corr = [{"escrito": a, "entendido": b} for a, b in p["correcciones"]]
    sug = asistente.sugerencias(sec, lista0)
    ultimo = int(c0["ultimo"].replace("-", ""))
    consulta.aplicar_tiempo(p, ultimo)
    c = c0
    if p["mes"] or p["anio"]:
        anio = p["anio"] or (ultimo // 100 if not p["mes"] or p["mes"] <= ultimo % 100 else ultimo // 100 - 1)
        mes = p["mes"] or (12 if anio < ultimo // 100 else ultimo % 100)
        periodo = anio * 100 + mes
        etq = f"{MESES_NOMBRE[mes - 1]} {anio}"
        if periodo > ultimo:
            return {"respuesta": None, "aviso": f"No hay datos de {que} de {MESES_NOMBRE[mes - 1].lower()} {anio} para {region}. El último mes con datos es {MESES_NOMBRE[ultimo % 100 - 1].lower()} {ultimo // 100}.",
                    "correcciones": corr, "sugerencias": sug}
        comp = str(p["comparar"]) if sec == "pesca" and p["comparar"] and p["comparar"] < anio else ""
        try:
            c = _CUADRO_SECTOR[sec](d, f"{anio}-{mes:02d}", comp).get("cuadros")
        except (HTTPException, KeyError, ValueError):
            c = None
        if not c:
            return {"respuesta": None, "aviso": f"No hay datos de {que} de {etq.lower()} para {region}.", "correcciones": corr, "sugerencias": sug}
    if p["tema"] == "region":
        # «¿qué región exporta más?»: el mismo mes en cada región (las que el invitado puede ver)
        datos = []
        for dx in ("16", "22", "25"):
            if inv and not compartir.depto_ok(inv["permisos"], sec, dx):
                continue
            try:
                cx = c if dx == d else _CUADRO_SECTOR[sec](dx, c["periodo"], "").get("cuadros")
            except (HTTPException, KeyError, ValueError):
                cx = None
            if cx and cx.get("periodo") == c["periodo"]:
                datos.append((DEPARTAMENTOS[dx].title().replace(" De ", " de "), cx))
        datos.sort(key=lambda x: x[0] != region)
        r = asistente.responder_regiones(p, sec, datos, c.get("dec"))
        return {"respuesta": r, "correcciones": corr, "sugerencias": sug,
                "ir": {"departamento": d, "sector": sec, "periodo": c["periodo"], "comparar": str(c.get("comparar") or "")}}
    if p["tema"] == "meses":
        # «¿en qué mes se exportó más?»: cada mes del año pedido (o del último con datos)
        anio = int(c["periodo"][:4])
        hasta = int(c["periodo"][5:]) if p["mes"] or anio == ultimo // 100 else 12
        serie = []
        for m in range(1, hasta + 1):
            try:
                cx = c if m == int(c["periodo"][5:]) else _CUADRO_SECTOR[sec](d, f"{anio}-{m:02d}", "").get("cuadros")
            except (HTTPException, KeyError, ValueError):
                cx = None
            if cx and cx.get("periodo") == f"{anio}-{m:02d}":
                serie.append((m, cx))
        r = asistente.responder_meses(p, sec, region, serie, anio, c.get("dec"))
        return {"respuesta": r, "correcciones": corr, "sugerencias": sug,
                "ir": {"departamento": d, "sector": sec, "periodo": c["periodo"], "comparar": str(c.get("comparar") or "")}}
    serie = None
    if p["ultimos"] and p["tema"] is None:
        # «los últimos N meses»: el cuadro de cada mes y, en él, la misma fila
        nombre = asistente.fila_de(p, sec, c)
        hasta = int(c["periodo"].replace("-", ""))
        meses, x = [], hasta
        while len(meses) < p["ultimos"]:
            meses.insert(0, x)
            x = x - 1 if x % 100 > 1 else x - 89
        serie = []
        for x in meses:
            try:
                cx = c if x == hasta else _CUADRO_SECTOR[sec](d, f"{x // 100}-{x % 100:02d}", "").get("cuadros")
            except (HTTPException, KeyError, ValueError):
                cx = None
            fx = next((f for f in asistente.filas(sec, cx)[0] if f["nombre"] == nombre), None) if cx else None
            if fx and fx.get("mes_a") is not None:
                serie.append((f"{ejecucion.MESES_CORTOS[x % 100 - 1]} {x // 100}", fx))
    r = asistente.responder(p, sec, c, region, serie)
    if p["comparar"] and sec != "pesca":
        r["parrafos"].append([{"t": f"Este cuadro compara siempre con el año anterior ({c['anio'] - 1}), no con {p['comparar']}."}])
    return {"respuesta": r, "correcciones": corr, "sugerencias": sug,
            "ir": {"departamento": d, "sector": sec, "periodo": c["periodo"], "comparar": str(c.get("comparar") or "")}}


def _sugerencias_sector(sector, departamento, inv):
    if sector not in asistente.QUE or (inv and not compartir.depto_ok(inv["permisos"], sector, departamento)):
        return []
    try:
        c = _CUADRO_SECTOR[sector](departamento, "", "").get("cuadros")
    except (HTTPException, KeyError, ValueError):
        c = None
    return asistente.sugerencias(sector, asistente.filas(sector, c)[0] if c else None)


def _panel_muni(departamento):
    return ejecucion.panel_municipalidad(db.leer("inv-dev-municipalidad", [departamento], [], "1990-01", "2100-12"))


_BASE_PESCA = {"16": "pesca-loreto", "22": "pesca-san-martin", "25": "pesca-ucayali"}


@app.get("/v1/cuadros/pesca", dependencies=[Depends(acceso)])
def cuadro_pesca(departamento: str = Query(..., pattern=r"^(16|22|25)$"), periodo: str = "", comparar: str = "",
                 formato: str = Query("json", pattern="^(json|xlsx)$")):
    """Producción pesquera de la región (VBP y volúmenes), mes y acumulado contra otro año, series del VBP y, en Loreto,
    el Cuadro Nº 07."""
    region = _ejecucion(departamento, periodo, comparar)
    base_id = _BASE_PESCA[departamento]
    df = db.leer(base_id, [departamento], [], "1990-01", "2100-12")
    try:
        c = pesca_cuadros.cuadros(base_id, df, periodo or None, comparar or None)
    except ValueError as e:
        raise HTTPException(422, str(e))
    if c is None:
        return {"region": region, "cuadros": None}
    if formato == "xlsx":
        return Response(pesca_cuadros.excel(region, c), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"Pesca {region} {c['periodo']} vs {c['comparar']}.xlsx"))
    c.pop("_formato", None)
    return {"region": region, "cuadros": c}


@app.get("/v1/cuadros/exportaciones", dependencies=[Depends(acceso)])
def cuadro_exportaciones(departamento: str = Query(..., pattern=r"^(16|22|25)$"), periodo: str = Query("", pattern=r"^(\d{4}-\d{2})?$"),
                         flujo: str = Query("expo", pattern="^(expo|impo)$"), formato: str = Query("json", pattern="^(json|xlsx)$")):
    """Exportaciones (o importaciones de Loreto) desde el ESTAD: cuadro de la síntesis, anexo y gráficos."""
    if flujo == "impo" and departamento != "16":
        raise HTTPException(422, "Las importaciones (aduana de Iquitos) solo están en el ESTAD de Loreto.")
    region = _ejecucion(departamento, periodo, "")
    df = db.leer(f"{flujo}-estad", [departamento], [], "1990-01", "2100-12")
    c = expo_cuadros.cuadros(departamento, df, periodo or None, flujo)
    if c is None:
        return {"region": region, "cuadros": None}
    if formato == "xlsx":
        return Response(expo_cuadros.excel(region, c), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"{'Exportaciones' if flujo == 'expo' else 'Importaciones'} {region} {c['periodo']}.xlsx"))
    return {"region": region, "cuadros": c}


# ── Base mensual de SUNAT (sunat_expo.py): revisión, correcciones y paso al ESTAD ──
def _depto_expo(departamento):
    if departamento not in sunat_expo.CORTO:
        raise HTTPException(422, "departamento: 16, 22 o 25.")


def _periodo_expo(periodo):
    if not _RE_PERIODO.match(periodo or ""):
        raise HTTPException(422, f"Periodo no válido: {periodo!r} (formato AAAA-MM).")
    return int(periodo[:4]), int(periodo[5:7])


@app.get("/v1/exportaciones/sunat", dependencies=[Depends(acceso)])
def sunat_revision(departamento: str, periodo: str = ""):
    """Estado de la base de SUNAT de la región: filas por estado, empresas por verificar, partidas sin clasificar,
    productos que van a «Resto», el ESTAD propuesto contra el cargado, y destinos, aduanas y empresas del mes."""
    _depto_expo(departamento)
    return _json({"revision": sunat_expo.revision(departamento, periodo or None)})


# ── Importaciones por la aduana de Iquitos (sunat_impo.py): base mensual, revisión, paso al ESTAD y resumen ──
def _json(x):
    """A JSON: los números de numpy como números y los NaN (celdas vacías) como null."""
    def limpio(v):
        if isinstance(v, dict):
            return {k: limpio(w) for k, w in v.items()}
        if isinstance(v, (list, tuple)):
            return [limpio(w) for w in v]
        if hasattr(v, "item"):
            v = v.item()
        return None if isinstance(v, float) and v != v else v
    return json.loads(json.dumps(limpio(x), default=str))


@app.get("/v1/importaciones/base", dependencies=[Depends(acceso)])
def impo_revision(periodo: str = ""):
    return _json({"revision": sunat_impo.revision(periodo or None)})


@app.post("/v1/importaciones/base/{tabla}", dependencies=[Depends(acceso)])
def impo_corregir(tabla: str, cuerpo: dict = Body(...)):
    """Correcciones: empresas (razón social) o partidas (categoría manual y nombre común). Luego se reprocesa la base."""
    filas = cuerpo.get("filas")
    if not isinstance(filas, list):
        raise HTTPException(422, "Falta la lista «filas».")
    # solo se reprocesan las filas que la corrección toca (los RUC o las partidas): antes, la base entera cada vez
    if tabla == "empresas":
        sunat_impo.actualizar_empresas(filas)
        return {"filas": sunat_impo.reprocesar("RUC", [re.sub(r"\D", "", str(f.get("RUC") or "")) for f in filas]), "parcial": True}
    if tabla == "partidas":
        sunat_impo.actualizar_partidas(filas)
        return {"filas": sunat_impo.reprocesar("PARTIDA", [re.sub(r"\D", "", str(f.get("PARTIDA") or "")).zfill(10) for f in filas]), "parcial": True}
    if tabla == "nombres":
        sunat_impo.asignar_nombres(filas)
        originales = {f.get("original") for f in filas if f.get("original")}
        part = sunat_impo.leer_tabla("partidas")
        return {"filas": sunat_impo.reprocesar("PARTIDA", part.loc[part["PRODUCTO"].isin(originales), "PARTIDA"].astype(str)), "parcial": True}
    raise HTTPException(404, f"No hay tabla {tabla!r}.")


@app.post("/v1/importaciones/estad", dependencies=[Depends(acceso)])
def impo_pasar(periodo: str):
    a, m = _periodo_expo(periodo)
    try:
        return {"filas": sunat_impo.pasar_al_estad(a, m)}
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/v1/importaciones/estad.xlsx", dependencies=[Depends(acceso)])
def impo_propuesta_excel(periodo: str):
    a, m = _periodo_expo(periodo)
    return Response(sunat_impo.excel_propuesta(a, m), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers=_adjunto(f"ESTAD propuesto importaciones {periodo}.xlsx"))


@app.get("/v1/exportaciones/diccionarios.xlsx", dependencies=[Depends(acceso)])
def expo_diccionarios():
    """Los diccionarios de exportaciones (PARTIDA, PROD_UNICOS, EMPRESAS, PAISES, ADUANA, reglas, equivalencias y
    condiciones) en un Excel para editarlos en bloque; se vuelve a subir en «Base mensual»."""
    return Response(sunat_expo.diccionarios_excel(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers=_adjunto("Diccionarios exportaciones.xlsx"))


@app.get("/v1/importaciones/diccionarios.xlsx", dependencies=[Depends(acceso)])
def impo_diccionarios():
    return Response(sunat_impo.diccionarios_excel(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers=_adjunto("Diccionarios importaciones.xlsx"))


@app.get("/v1/importaciones/resumen", dependencies=[Depends(acceso)])
def impo_resumen(periodo: str = ""):
    return _json({"resumen": sunat_impo.resumen(periodo or None)})


@app.get("/v1/exportaciones/resumen", dependencies=[Depends(acceso)])
def sunat_resumen(departamento: str, periodo: str = ""):
    """Resumen de la base de SUNAT para la síntesis: total, productos, destinos, aduanas y empresas del mes y de
    enero-mes (filas ok), y el borrador de los párrafos de mercados y aduanas."""
    _depto_expo(departamento)
    return _json({"resumen": sunat_expo.resumen(departamento, periodo or None)})


@app.post("/v1/exportaciones/sunat/{tabla}", dependencies=[Depends(acceso)])
def sunat_corregir(tabla: str, cuerpo: dict = Body(...)):
    """Correcciones de la revisión: empresas (BORRAR PARA, nota), partidas (tipo, categoría, producto), equivalencias
    (producto -> fila del ESTAD) o reglas de limpieza (la lista completa). Luego se vuelve a procesar toda la base."""
    filas = cuerpo.get("filas")
    if not isinstance(filas, list):
        raise HTTPException(422, "Falta la lista «filas».")
    # solo se reprocesan las filas que la corrección toca (empresas, partidas, descripciones); el resto, toda la base
    solo = None
    try:
        if tabla == "empresas":
            sunat_expo.actualizar_empresas(filas)
            solo = ("RUC", [re.sub(r"\D", "", str(f.get("RUC") or "")) for f in filas])
        elif tabla == "partidas":
            sunat_expo.actualizar_partidas(filas)
            solo = ("PARTIDA", [re.sub(r"\D", "", str(f.get("PARTIDA") or "")).zfill(10) for f in filas])
        elif tabla == "equivalencias":
            sunat_expo.actualizar_equivalencias(filas)
        elif tabla == "reglas":
            sunat_expo.guardar_tabla("reglas", pd.DataFrame([f for f in filas if str(f.get("valor") or "").strip()], columns=sunat_expo.TABLAS["reglas"]))
        elif tabla == "condiciones":
            sunat_expo.guardar_tabla("condiciones", pd.DataFrame([f for f in filas if str(f.get("contiene") or "").strip()], columns=sunat_expo.TABLAS["condiciones"]))
        elif tabla == "nombres":
            sunat_expo.asignar_nombres(filas)
            solo = ("DESCRIPCION", [d for f in filas if str(f.get("nombre") or "").strip() for d in (f.get("descripciones") or [])])
        elif tabla == "unificar":
            descs = []
            for f in filas:
                descs += sunat_expo.unificar(f.get("contiene"), f.get("nombre"))
            solo = ("DESCRIPCION", descs)
        elif tabla == "terminos":
            sunat_expo.guardar_tabla("terminos", pd.DataFrame([f for f in filas if str(f.get("contiene") or "").strip() and str(f.get("nombre") or "").strip()],
                                                              columns=sunat_expo.TABLAS["terminos"]))
        else:
            raise HTTPException(404, f"No hay tabla {tabla!r}.")
    except ValueError as e:
        raise HTTPException(422, str(e))
    if solo is not None:
        return {"filas": sunat_expo.reprocesar(*solo), "parcial": True}
    return {"filas": sunat_expo.reprocesar()}


@app.post("/v1/exportaciones/sunat-estad", dependencies=[Depends(acceso)])
def sunat_pasar(departamento: str, periodo: str):
    """Pasa el ESTAD propuesto (desde las filas ok de SUNAT) del mes a la base del ESTAD de la región."""
    _depto_expo(departamento)
    a, m = _periodo_expo(periodo)
    try:
        return {"filas": sunat_expo.pasar_al_estad(departamento, a, m)}
    except ValueError as e:
        raise HTTPException(422, str(e))


@app.get("/v1/exportaciones/sunat-estad.xlsx", dependencies=[Depends(acceso)])
def sunat_propuesta_excel(departamento: str, periodo: str):
    _depto_expo(departamento)
    a, m = _periodo_expo(periodo)
    return Response(sunat_expo.excel_propuesta(departamento, a, m), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers=_adjunto(f"ESTAD propuesto {sunat_expo.CORTO[departamento]} {periodo}.xlsx"))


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
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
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
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
    try:
        mef.lanzar(nombre="procesamiento", inputs={})
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True}


@app.post("/v1/exportaciones/padron", dependencies=[Depends(acceso)])
def expo_padron():
    """Lanza en GitHub Actions la búsqueda de razón social de los RUC nuevos en el padrón reducido de SUNAT
    (EXPORT/automatizacion/padron_ruc.py: baja el padrón, unos 300 MB, y completa la tabla de empresas)."""
    if not mef.configurado():
        raise HTTPException(503, "Falta el token de GitHub (variable GITHUB_ACCIONES_TOKEN en Render).")
    try:
        mef.lanzar(nombre="padron", inputs={})
    except (mef.ErrorGitHub, OSError) as e:
        raise HTTPException(502, str(e))
    return {"lanzado": True, "pendientes": len(set(sunat_expo.pendientes_ruc()) | set(sunat_impo.pendientes_ruc()))}


@app.get("/v1/exportaciones/padron", dependencies=[Depends(acceso)])
def expo_padron_corridas():
    corr = []
    if mef.configurado():
        try:
            corr = mef.corridas(3, nombre="padron")
        except (mef.ErrorGitHub, OSError):
            corr = []
    return {"configurado": mef.configurado(), "pendientes": sorted(set(sunat_expo.pendientes_ruc()) | set(sunat_impo.pendientes_ruc())), "corridas": corr}


@app.get("/v1/ipc", dependencies=[Depends(acceso)])
def ipc_estado():
    """El IPC de Lima cargado (para las variaciones reales): meses, desde, hasta y fuente."""
    return ipc.estado()


@app.post("/v1/ipc/actualizar", dependencies=[Depends(acceso)])
def ipc_actualizar():
    """Trae el IPC de Lima del BCRP, solo de respaldo: si el cargado es el del INEI (la fuente oficial), no lo reemplaza."""
    try:
        return {"mensaje": ipc.actualizar_bcrp(), **ipc.estado()}
    except Exception as e:
        raise HTTPException(502, f"No se pudo traer el IPC del BCRP: {e}. Sube el Excel del IPC del INEI (n01_indice-precios_al_consumidor-lm_….xlsx) en «Actualizar».")


@app.get("/v1/hidrocarburos/mapa", dependencies=[Depends(acceso)])
def mapa_hidrocarburos(descargar: bool = False):
    """El mapa de lotes de PERUPETRO (DATA/MAPA/PP_mapa_lotes_plus.html, del flujo de hidrocarburos), tal como lo arma su
    notebook; se toma de Drive en cada sincronización."""
    doc = db.documento("mapa-hidrocarburos")
    if doc is None:
        return HTMLResponse("<p style='font-family:sans-serif;color:#5A5A9E;padding:24px'>Todavía no se cargó el mapa: "
                            "sincroniza Drive (el flujo de hidrocarburos lo deja en DATA/MAPA).</p>", status_code=404)
    extra = _adjunto("Mapa de Hidrocarburos - Perú.html") if descargar else {}
    html = doc[0]
    if not descargar:                                   # el archivo descargado queda tal como lo arma el notebook
        html = html.replace("</body>", _MAPA_CELULAR + "</body>", 1) if "</body>" in html else html + _MAPA_CELULAR
    return HTMLResponse(html, headers={**extra, "X-Mapa-Modificado": doc[1] or ""})


# El mapa lo arma PP_Mapa_Lotes_Plus.ipynb con el selector de capas siempre abierto: en el celular tapa casi todo el mapa.
# Al mostrarlo en la página se le agrega esto: en pantallas angostas el selector empieza cerrado (botón de capas arriba a
# la izquierda, que lo abre y lo cierra; tocar el mapa lo cierra), con letra y casillas más chicas y alto limitado, y los
# botones de abajo se achican para no tapar los lotes. En la computadora no cambia nada.
_MAPA_CELULAR = """<style id="mapa-celular">
@media (max-width: 700px) {
  .leaflet-control-layers-expanded { max-height: 62vh; max-width: min(78vw, 300px); overflow: auto; font-size: 12px; padding: 6px 8px 6px 6px; }
  .leaflet-control-layers-expanded label { margin: 1px 0; }
  .leaflet-control-layers-expanded input { transform: scale(.85); margin: 0 3px 0 0; }
  .leaflet-control-layers-expanded button { font-size: 12px !important; padding: 5px 8px !important; }
  .leaflet-control-layers-toggle { width: 40px !important; height: 40px !important; }
  .leaflet-bottom .leaflet-control, .leaflet-bottom button { font-size: 12px !important; }
  .leaflet-bottom button { padding: 5px 9px !important; }
  .leaflet-control-scale { display: none; }
}
</style>
<script id="mapa-celular-js">(function () {
  if (!window.matchMedia || !matchMedia("(max-width: 700px)").matches) return;
  var intentos = 0;
  (function esperar() {
    var c = document.querySelector(".leaflet-control-layers");
    if (!c) { if (intentos++ < 60) setTimeout(esperar, 250); return; }
    c.classList.remove("leaflet-control-layers-expanded");
    var b = c.querySelector(".leaflet-control-layers-toggle");
    if (b) {
      b.setAttribute("title", "Capas y productos"); b.setAttribute("role", "button"); b.setAttribute("aria-label", "Capas y productos");
      // Leaflet abre el selector al recibir el foco, que llega entre el toque y el clic: se decide con el estado de antes
      var estaba = false;
      b.addEventListener("pointerdown", function () { estaba = c.classList.contains("leaflet-control-layers-expanded"); });
      b.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); c.classList.toggle("leaflet-control-layers-expanded", !estaba); if (estaba) b.blur(); });
    }
    c.addEventListener("click", function (e) { e.stopPropagation(); });
    var mapa = document.querySelector(".leaflet-container");
    if (mapa) mapa.addEventListener("click", function () { c.classList.remove("leaflet-control-layers-expanded"); });
  })();
})();</script>"""


@app.get("/v1/cuadros/hidrocarburos", dependencies=[Depends(acceso)])
def cuadro_hidrocarburos(departamento: str = Query(..., pattern=r"^\d{2}$"), periodo: str = "",
                         formato: str = Query("json", pattern="^(json|xlsx)$")):
    """Producción por producto y lote (mes y acumulado contra el año anterior), promedio diario, anexo por lote y canon
    de un departamento (periodo AAAA-MM; vacío = último mes con producción)."""
    if departamento not in DEPARTAMENTOS:
        raise HTTPException(422, f"departamento no válido: {departamento}.")
    if periodo and not _RE_PERIODO.match(periodo):
        raise HTTPException(422, f"Periodo no válido: {periodo!r} (formato AAAA-MM).")
    prod = db.leer("hidro-produccion", [departamento], [], "1990-01", "2100-12")
    canon = db.leer("hidro-canon", [departamento], [], "1990-01", "2100-12")
    try:
        c = hidrocarburos.cuadros(prod, canon, periodo or None)
    except ValueError as e:
        raise HTTPException(422, str(e))
    region = DEPARTAMENTOS[departamento].title().replace(" De ", " de ")
    if c is None:
        return {"region": region, "cuadros": None}
    if formato == "xlsx":
        return Response(hidrocarburos.excel(region, c), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"Hidrocarburos {region} {c['periodo']}.xlsx"))
    return {"region": region, "cuadros": c}


@app.get("/v1/cuadros/hidrocarburos/empresas", dependencies=[Depends(acceso)])
def hidrocarburos_empresas(departamento: str = Query(..., pattern=r"^(\d{2}|todos)$"),
                           producto: str = Query("PETROLEO", pattern="^(PETROLEO|LIQUIDOS|GAS NATURAL)$"),
                           formato: str = Query("json", pattern="^(json|xlsx)$")):
    """Producción anual por empresa operadora de un departamento o de todo el Perú (`departamento=todos`), para el
    gráfico de barras apiladas del sector hidrocarburos."""
    if departamento != "todos" and departamento not in DEPARTAMENTOS:
        raise HTTPException(422, f"departamento no válido: {departamento}.")
    deptos = list(DEPARTAMENTOS) if departamento == "todos" else [departamento]
    prod = db.leer("hidro-produccion", deptos, [], "1990-01", "2100-12")
    e = hidrocarburos.empresas(prod, producto)
    region = "Perú" if departamento == "todos" else DEPARTAMENTOS[departamento].title().replace(" De ", " de ")
    if e is not None and formato == "xlsx":
        return Response(hidrocarburos.excel_empresas(region, e), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"Hidrocarburos por empresa {region}.xlsx"))
    return {"region": region, "empresas": e}


@app.get("/v1/cuadros/hidrocarburos/exportaciones", dependencies=[Depends(acceso)])
def hidrocarburos_exportaciones(departamento: str = Query(..., pattern=r"^\d{2}$"), sin_lote: bool = False,
                                lote: str = Query("", max_length=20), formato: str = Query("json", pattern="^(json|xlsx)$")):
    """Exportaciones de petróleo crudo por empresa y el lote que operaba cada una (cruce con la producción de PERUPETRO).
    sin_lote=true incluye a Petroperú y Perupetro, que exportan crudo sin operar lotes con producción."""
    if departamento not in DEPARTAMENTOS:
        raise HTTPException(422, f"departamento no válido: {departamento}.")
    expo = db.leer("hidro-expo-empresa", [departamento], [], "1990-01", "2100-12")
    prod = db.leer("hidro-produccion", [departamento], [], "1990-01", "2100-12")
    e = hidrocarburos.exportaciones_crudo(expo, prod, sin_lote, lote or None)
    region = DEPARTAMENTOS[departamento].title().replace(" De ", " de ")
    if e is not None and formato == "xlsx":
        return Response(hidrocarburos.excel_exportaciones(region, e), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"Exportaciones de crudo por empresa {region}.xlsx"))
    return {"region": region, "exportaciones": e}


@app.get("/v1/cuadros/manufactura", dependencies=[Depends(acceso)])
def cuadro_manufactura(departamento: str = Query(..., pattern="^(16|22|25)$"), periodo: str = "",
                       formato: str = Query("json", pattern="^(json|xlsx)$")):
    """Cuadro de la síntesis del IVF manufacturero (mes y enero-mes, var. %, contribución y estructura) y su serie."""
    if periodo and not _RE_PERIODO.match(periodo):
        raise HTTPException(422, f"Periodo no válido: {periodo!r} (formato AAAA-MM).")
    df = db.leer("manu-ivf", [departamento], [], "1990-01", "2100-12")
    try:
        c = manufactura.cuadros(departamento, df, periodo or None)
    except ValueError as e:
        raise HTTPException(422, str(e))
    region = DEPARTAMENTOS[departamento].title().replace(" De ", " de ")
    if c is None:
        return {"region": region, "cuadros": None}
    if formato == "xlsx":
        return Response(manufactura.excel(region, c), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(f"Manufactura {region} {c['periodo']}.xlsx"))
    return {"region": region, "cuadros": c}


@app.get("/v1/cuadros/empleo", dependencies=[Depends(acceso)])
def cuadro_empleo(departamento: str = Query(..., pattern=r"^\d{2}$"), periodo: str = "",
                  formato: str = Query("json", pattern="^(json|xlsx)$")):
    """Cuadro, gráfico y anexo de empleo de la síntesis de una región (periodo AAAA-MM; vacío = último mes con datos)."""
    if departamento not in DEPARTAMENTOS:
        raise HTTPException(422, f"departamento no válido: {departamento}.")
    if periodo and not _RE_PERIODO.match(periodo):
        raise HTTPException(422, f"Periodo no válido: {periodo!r} (formato AAAA-MM).")
    # el total de la región (base «empleo») y, si los hay, los sectores (base aparte «empleo-sectores»)
    df = _empleo_todo([departamento], "1990-01", "2100-12")
    try:
        c = empleo.cuadros(df, periodo or None)
    except ValueError as e:
        raise HTTPException(422, str(e))
    region = DEPARTAMENTOS[departamento].title().replace(" De ", " de ")
    if c is None:
        return {"region": region, "cuadros": None}
    if formato == "xlsx":
        nombre = f"Empleo {region} {c['periodo']}.xlsx"
        return Response(empleo.excel(region, c), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers=_adjunto(nombre))
    return {"region": region, "cuadros": c}
