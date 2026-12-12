"""Teste opcional contra a API real do INE.

Marcado ``live`` e excluído por omissão (corre com ``uv run pytest -m live``).
"""

from __future__ import annotations

import pandas as pd
import pytest

from ine import INEClient


@pytest.mark.live
def test_live_producao_industrial() -> None:
    """Obtém um ano da produção industrial do setor 17 na API real."""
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
