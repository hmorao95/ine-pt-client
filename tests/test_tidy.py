"""Testes do formato tidy, do polars e do Parquet (``ine.tidy`` e ``INEClient``).

Usam a mesma API simulada de ``tests/test_client.py`` (nunca a rede) e escrevem
só em ``tmp_path``.
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING

import pandas as pd
import polars as pl
import pytest

from ine import INEClient
from tests import test_client
from tests.test_client import FakeAPI, _ligar

if TYPE_CHECKING:
    from pathlib import Path

COLUNAS_TIDY = ["date", "indicator", "geo", "dim_3", "value", "unit"]


@pytest.fixture
def cliente() -> INEClient:
    """Cliente sem pausas, ligado à API simulada."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI())
    return c


# --------------------------------------------------------------------------- #
# tidy
# --------------------------------------------------------------------------- #


def test_tidy_colunas_tipos_e_ordem(cliente: INEClient) -> None:
    """tidy=True dá exatamente date, dimensões, value e unit, ordenados."""
    df = cliente.obter("0011889", tidy=True)
    assert list(df.columns) == COLUNAS_TIDY
    assert df["date"].dtype == "datetime64[ns]"
    for c in ("indicator", "geo", "dim_3", "unit"):
        assert isinstance(df[c].dtype, pd.StringDtype), c
    assert df["value"].dtype == "float64"
    # Ordenado pelas dimensões e depois pela data.
    assert df["dim_3"].tolist() == ["17"] * 3 + ["20"] * 3
    assert df["date"].tolist()[:3] == [
        pd.Timestamp("2005-01-01"),
        pd.Timestamp("2005-02-01"),
        pd.Timestamp("2005-03-01"),
    ]
    assert df["indicator"].unique().tolist() == ["0011889"]
    assert df["unit"].unique().tolist() == ["Índice"]
    assert df["value"].iloc[0] == pytest.approx(90.71)
    assert df.index.tolist() == list(range(6))


def test_tidy_omissao_nao_muda(cliente: INEClient) -> None:
    """Sem tidy, as colunas de sempre mantêm-se."""
    df = cliente.obter("0011889")
    assert "valor" in df.columns
    assert "value" not in df.columns


def test_tidy_unidade_em_falta_e_confidencial(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sem UnidadeMedida a unidade fica <NA>; valores confidenciais ficam NaN."""
    meta = json.loads(test_client._meta_json())
    del meta[0]["UnidadeMedida"]
    monkeypatch.setattr(test_client, "_meta_json", lambda: json.dumps(meta))
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI(confidencial=True))
    df = c.obter("0011889", tidy=True)
    assert list(df.columns) == COLUNAS_TIDY
    assert df["unit"].isna().all()
    assert df.loc[df["dim_3"] == "17", "value"].isna().all()
    assert len(df) == 6


def test_tidy_sem_periodos(cliente: INEClient) -> None:
    """Uma janela vazia dá um frame tidy vazio, mas com as colunas certas."""
    df = cliente.obter("0011889", inicio="2030-01-01", tidy=True)
    assert df.empty
    assert list(df.columns) == ["date", "indicator", "value", "unit"]


# --------------------------------------------------------------------------- #
# polars
# --------------------------------------------------------------------------- #


def test_as_polars(cliente: INEClient) -> None:
    """as_polars devolve um polars.DataFrame com as mesmas colunas."""
    df = cliente.obter("0011889", as_polars=True)
    assert isinstance(df, pl.DataFrame)
    assert df.columns == list(cliente.obter("0011889").columns)
    tidy = cliente.obter("0011889", tidy=True, as_polars=True)
    assert isinstance(tidy, pl.DataFrame)
    assert tidy.columns == COLUNAS_TIDY
    assert tidy.height == 6


def test_as_polars_sem_polars(
    cliente: INEClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem polars instalado, a mensagem diz como instalar o extra."""
    monkeypatch.setitem(sys.modules, "polars", None)
    with pytest.raises(ImportError, match=r"ine-pt-client\[polars\]"):
        cliente.obter("0011889", as_polars=True)


# --------------------------------------------------------------------------- #
# Parquet
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tidy", [False, True])
def test_to_parquet_ida_e_volta(cliente: INEClient, tmp_path: Path, tidy: bool) -> None:
    """O Parquet relido é igual ao DataFrame obtido."""
    destino = cliente.to_parquet(tmp_path / "x.parquet", "0011889", tidy=tidy)
    esperado = cliente.obter("0011889", tidy=tidy)
    pd.testing.assert_frame_equal(pd.read_parquet(destino), esperado)
