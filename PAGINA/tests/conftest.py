import os

import pytest
from sqlalchemy import text

from app import db
from app.fiscal import ipc


@pytest.fixture(autouse=True)
def sin_internet_para_el_ipc(monkeypatch):
    """Las pruebas no consultan al BCRP: la API del IPC «no responde» salvo que una prueba la reemplace."""
    def falla(*a, **k):
        raise ConnectionError("sin red en las pruebas")
    monkeypatch.setattr(ipc, "de_bcrp", falla)


@pytest.fixture()
def cliente(tmp_path, monkeypatch):
    """Una base vacía por prueba, sin clave (SQLite, o PRUEBA_DATABASE_URL si apunta a Postgres). Los módulos que
    necesitan otra cosa definen su propio «cliente», que tiene prioridad sobre este."""
    from tests.test_api import cliente_http
    monkeypatch.setenv("DATABASE_URL", os.environ.get("PRUEBA_DATABASE_URL") or f"sqlite:///{tmp_path / 'prueba.db'}")
    monkeypatch.delenv("APP_CLAVE", raising=False)
    db.reiniciar_motor()
    if db.motor().dialect.name == "postgresql":
        with db.motor().begin() as cx:
            cx.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
        db.reiniciar_motor()
    yield cliente_http()
    db.reiniciar_motor()


@pytest.fixture()
def datos(cliente):
    """La base con el scraper del MEF y el IPC de prueba de test_ejecucion.py cargados."""
    from tests.test_api import zip_de
    from tests.test_ejecucion import ipc_xlsx, scraper
    r = cliente.post("/v1/cargas", files=[("archivos", ("output.zip", zip_de(scraper()), "application/zip")),
                                          ("archivos", ("IPC.xlsx", ipc_xlsx(), "application/octet-stream"))])
    assert r.status_code == 200, r.text
    assert any("IPC de Lima" in a for a in r.json()["avisos"])
    return cliente
