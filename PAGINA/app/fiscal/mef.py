"""Scrapers lanzados desde la página: «Actualizar desde el MEF» (.github/workflows/fiscal_scraper.yml) y «Actualizar
empleo» (empleo_scraper.yml) piden una corrida a GitHub Actions y muestran sus últimas corridas. Los scrapers no corren
en Render: duran varios minutos y GitHub lo hace gratis; al terminar cargan los datos en la misma base de datos
(FISCAL/automatizacion/consulta_amigable/scraper_servidor.py y EMPLEO/automatizacion/empleo_servidor.py).

Necesita GITHUB_ACCIONES_TOKEN: un token de GitHub (fine-grained) con acceso solo a este repositorio y permiso
Actions: lectura y escritura. Pasos en PAGINA/README.md.
"""
import os
import re

import requests

REPO = os.environ.get("GITHUB_REPO", "adriansivina-droid/scraper-mef")
FLUJOS = {"mef": "fiscal_scraper.yml", "empleo": "empleo_scraper.yml", "proyectos": "fiscal_proyectos.yml",
          "procesamiento": "fiscal_procesamiento.yml",
          "hidrocarburos": "hidrocarburos_actualizar.yml",
          "padron": "expo_padron_ruc.yml",
          "archivos": "fiscal_archivos.yml"}   # scrapers que se lanzan desde la página


def _api(nombre):
    return f"https://api.github.com/repos/{REPO}/actions/workflows/{FLUJOS[nombre]}"


_PERIODO = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class ErrorGitHub(Exception):
    pass


def configurado():
    return bool(os.environ.get("GITHUB_ACCIONES_TOKEN", "").strip())


def _encabezados():
    return {"Authorization": f"Bearer {os.environ['GITHUB_ACCIONES_TOKEN'].strip()}",
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


def _fallo(r):
    motivo = {401: "el token no es válido o venció", 403: "el token no tiene permiso de Actions (lectura y escritura)",
              404: "el token no tiene acceso al repositorio o no existe el flujo"}.get(r.status_code, f"HTTP {r.status_code}")
    return ErrorGitHub(f"GitHub rechazó la solicitud: {motivo}.")


# corrección dirigida del scraper del MEF: niveles, bloques mensuales y regiones que se pueden pedir por separado
NIVELES_DIRIGIDA = ["E", "R", "M"]
BLOQUES_DIRIGIDA = ["Funcion", "Generica", "Fuente", "InvFuente", "Deuda"]
REGIONES_DIRIGIDA = ["16", "22", "25"]


def dirigida(niveles="", bloques="", regiones=""):
    """Valida la corrección dirigida y la devuelve normalizada (texto separado por comas, en orden fijo); todo vacío = None."""
    lista = lambda t: [x.strip() for x in (t or "").split(",") if x.strip()]
    niv, blq, reg = [x.upper() for x in lista(niveles)], lista(bloques), [x.zfill(2) for x in lista(regiones)]
    if not (niv or blq or reg):
        return None
    for vals, validos, que in ((niv, NIVELES_DIRIGIDA, "niveles"), (blq, BLOQUES_DIRIGIDA, "bloques"), (reg, REGIONES_DIRIGIDA, "regiones")):
        if not set(vals) <= set(validos):
            raise ValueError(f"{que.capitalize()} no válidos: {', '.join(sorted(set(vals) - set(validos)))} (se aceptan {', '.join(validos)}).")
    orden = lambda vals, validos: ",".join(v for v in validos if v in vals)
    return {"niveles": orden(niv, NIVELES_DIRIGIDA), "bloques": orden(blq, BLOQUES_DIRIGIDA), "regiones": orden(reg, REGIONES_DIRIGIDA)}


def lanzar(desde="", hasta="", prueba=False, nombre="mef", inputs=None):
    """Pide a GitHub una corrida del scraper. MEF: desde/hasta vacíos = año en curso hasta el último mes cerrado."""
    for p in (desde, hasta):
        if p and not _PERIODO.match(p):
            raise ValueError(f"Periodo no válido: {p!r} (formato AAAA-MM).")
    if desde and hasta and desde > hasta:
        raise ValueError(f"El periodo está al revés: {desde} es posterior a {hasta}.")
    entradas = inputs if inputs is not None else {"desde": desde, "hasta": hasta, "prueba": bool(prueba)}
    r = requests.post(f"{_api(nombre)}/dispatches", headers=_encabezados(), timeout=30, json={"ref": "main", "inputs": entradas})
    if r.status_code != 204:
        raise _fallo(r)


def corridas(cuantas=5, nombre="mef"):
    """Últimas corridas: estado, resultado, quién la lanzó (programada o a mano) y enlace."""
    r = requests.get(f"{_api(nombre)}/runs", headers=_encabezados(), params={"per_page": cuantas}, timeout=30)
    if r.status_code != 200:
        raise _fallo(r)
    return [{"id": c["id"], "estado": c["status"], "resultado": c.get("conclusion"), "origen": c["event"], "inicio": c["created_at"],
             "actualizado": c["updated_at"], "enlace": c["html_url"], "titulo": c.get("display_title", "")}
            for c in r.json().get("workflow_runs", [])]


def cancelar(corrida):
    """Cancela una corrida en curso de uno de los flujos de la página (no cualquier corrida del repositorio)."""
    url = f"https://api.github.com/repos/{REPO}/actions/runs/{int(corrida)}"
    r = requests.get(url, headers=_encabezados(), timeout=30)
    if r.status_code == 404:
        raise ValueError("No existe esa corrida.")
    if r.status_code != 200:
        raise _fallo(r)
    c = r.json()
    if c.get("path", "").split("/")[-1].split("@")[0] not in FLUJOS.values():
        raise ValueError("Esa corrida no es de un scraper de la página.")
    if c.get("status") == "completed":
        raise ValueError("Esa corrida ya terminó.")
    r = requests.post(f"{url}/cancel", headers=_encabezados(), timeout=30)
    if r.status_code not in (202, 409):          # 409: ya se estaba cancelando
        raise _fallo(r)
    return {"titulo": c.get("display_title", ""), "estado": "cancelando"}
