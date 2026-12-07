import os

import pytest
from sqlalchemy import text

from app import db
from app.fiscal import ipc, mef


@pytest.fixture(autouse=True)
def sin_internet_para_el_ipc(monkeypatch):
    """Las pruebas no consultan al BCRP: la API del IPC «no responde» salvo que una prueba la reemplace."""
    def falla(*a, **k):
        raise ConnectionError("sin red en las pruebas")
    monkeypatch.setattr(ipc, "de_bcrp", falla)


@pytest.fixture()
def cliente(tmp_path, monkeypatch):
    """Cliente HTTP con una base vacía por prueba (SQLite, o Postgres si se define PRUEBA_DATABASE_URL)."""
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


@pytest.fixture(autouse=True)
def repositorio_de_prueba(monkeypatch):
    """Los flujos de GitHub se piden a un repositorio ficticio (en producción sale de GITHUB_REPO)."""
    monkeypatch.setattr(mef, "REPO", "dueno/monitor-fiscal")
