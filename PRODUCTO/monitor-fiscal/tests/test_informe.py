"""app/informe.py: el Excel que se entrega cada semana sale de la base, igual que el del API."""
import io

import pytest
from openpyxl import load_workbook

from app import informe
from tests.test_ejecucion import datos  # noqa: F401  (base con datos de prueba)


def test_informe_de_inversion(datos, tmp_path):  # noqa: F811
    nombre, contenido = informe.generar("16", "inversion")
    assert nombre.startswith("Inversión pública Loreto 2026-09 vs 2025")
    assert "Cuadro" in load_workbook(io.BytesIO(contenido)).sheetnames
    informe.main(["--departamento", "16", "--salida", str(tmp_path)])
    assert len(list(tmp_path.glob("*.xlsx"))) == 1


def test_informe_sin_datos_y_argumentos_malos(cliente):
    assert informe.generar("22", "gasto") is None
    with pytest.raises(ValueError):
        informe.generar("77")
    with pytest.raises(ValueError):
        informe.generar("16", periodo="2026-13")
