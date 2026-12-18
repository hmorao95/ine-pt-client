"""
This module holds an optional test against INE's real API.

Marcado ``live`` e excluído por omissão (corre com ``uv run pytest -m live``).
"""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the expected first period
import pytest  # For the live marker

from ine import INEClient  # For the client under test


@pytest.mark.live
def test_live_producao_industrial() -> None:
    """This function checks that one year of sector 17's industrial production comes from the real API."""
    cliente = INEClient()
    md = cliente.metadados("0011889")
    assert md.periodicidade == "Mensal"
    assert md.dim_tempo is not None
    assert len(md.dim_tempo.categorias) > 200
    df = cliente.obter(
        "0011889", dims={3: ["17"]}, inicio="2019-01-01", fim="2019-12-31"
    )
    assert len(df) == 12
    assert set(df["dim_3"].unique()) == {"17"}
    assert df["periodo"].min() == pd.Timestamp("2019-01-01")
