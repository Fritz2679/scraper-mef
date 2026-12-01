"""Caché de lecturas (db.py): la página no vuelve a bajar de Neon una tabla que no cambió, y nunca sirve datos viejos."""
import pandas as pd

from app import db
from tests.test_api import zip_de
from tests.test_ejecucion import scraper
from tests.test_hidrocarburos import cliente  # noqa: F401  (base vacía por prueba)


def _contar_lecturas(monkeypatch):
    lecturas = []
    original = db.pd.read_sql

    def contar(*a, **k):
        lecturas.append(1)
        return original(*a, **k)
    monkeypatch.setattr(db.pd, "read_sql", contar)
    return lecturas


def test_cache_solo_vuelve_a_la_base_si_la_tabla_cambia(cliente, monkeypatch):  # noqa: F811
    cliente.post("/v1/cargas", files=[("archivos", ("output.zip", zip_de(scraper()), "application/zip"))])
    version = {"v": ("1",)}
    monkeypatch.setattr(db, "_version", lambda tabla: version["v"])         # en SQLite no hay versión: se simula la de Postgres
    db.invalidar()
    lecturas = _contar_lecturas(monkeypatch)
    url = "/v1/cuadros/ejecucion?departamento=16&sector=gasto"
    primera = cliente.get(url).json()
    n = len(lecturas)
    assert n > 0
    assert cliente.get(url).json() == primera and len(lecturas) == n        # segunda vez: de memoria, sin ir a la base
    version["v"] = ("2",)                                                   # otra carga escribió en la tabla
    cliente.get(url)
    assert len(lecturas) > n                                                # vuelve a leer


def test_cache_no_sirve_a_escrituras_ni_fuera_de_la_pagina(cliente, monkeypatch):  # noqa: F811
    monkeypatch.setattr(db, "_version", lambda tabla: ("1",))
    db.invalidar()
    lecturas = _contar_lecturas(monkeypatch)
    db.leer("gasto-dev-generica", ["16"], ["E"], "2025-01", "2025-12")      # fuera de una petición GET (scripts, cargas)
    db.leer("gasto-dev-generica", ["16"], ["E"], "2025-01", "2025-12")
    assert db.estado_cache()["entradas"] == 0
    marca = db.USAR_CACHE.set(True)
    try:
        a = db.leer("gasto-dev-generica", ["16"], ["E"], "2025-01", "2025-12")
        n = len(lecturas)
        b = db.leer("gasto-dev-generica", ["16"], ["E"], "2025-01", "2025-12")
        assert len(lecturas) == n and a.equals(b)
        b["DEVENGADO"] = -1                                                  # quien recibe una copia no ensucia la caché
        assert db.leer("gasto-dev-generica", ["16"], ["E"], "2025-01", "2025-12").equals(a)
        db.guardar("gasto-dev-generica", pd.DataFrame(columns=db.BASES["gasto-dev-generica"].columnas + db.INTERNAS))
        db.invalidar()                                                       # lo que escribe la página la vacía en el acto
        assert db.estado_cache()["entradas"] == 0
    finally:
        db.USAR_CACHE.reset(marca)


def test_cache_respeta_su_tope_de_memoria(monkeypatch):
    monkeypatch.setattr(db, "_version", lambda tabla: ("1",))
    monkeypatch.setattr(db, "CACHE_MAX", 3000)
    monkeypatch.setattr(db, "CACHE_ITEM_MAX", 2000)
    db.invalidar()
    marca = db.USAR_CACHE.set(True)
    try:
        for i in range(5):
            db._con_cache("t", i, lambda: pd.DataFrame({"x": range(100)}))     # ~1 KB cada una
        e = db.estado_cache()
        assert e["entradas"] < 5 and e["mb"] * 2**20 <= 3000
        db._con_cache("t", "grande", lambda: pd.DataFrame({"x": range(10_000)}))   # más que el tope por lectura: no se guarda
        assert ("t", "grande") not in db._cache
    finally:
        db.USAR_CACHE.reset(marca)
        db.invalidar()
