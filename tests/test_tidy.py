"""
This module tests the tidy format, polars and Parquet (``ine.tidy`` and ``INEClient``).

Usam a mesma API simulada de ``tests/test_client.py`` (nunca a rede) e escrevem
só em ``tmp_path``.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For editing the fake metadata
import sys  # For hiding polars from imports
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the expected dtypes and values
import polars as pl  # For checking the polars results
import pytest  # For fixtures, approx, raises and parametrisation

from ine import INEClient  # For the client under test
from tests import test_client  # For patching the fake metadata
from tests.test_client import (
    FakeAPI,  # For the simulated INE API
    FakeAPIAcumulado,  # For the simulated cumulative indicator
    _ligar,  # For connecting the client to them
)

if TYPE_CHECKING:
    from pathlib import Path  # For the temporary Parquet path

COLUNAS_TIDY = ["date", "indicator", "geo", "dim_3", "value", "unit"]


@pytest.fixture
def cliente() -> INEClient:
    """This function returns a client without pauses, connected to the simulated API."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI())
    return c


# --------------------------------------------------------------------------- #
# tidy
# --------------------------------------------------------------------------- #


def test_tidy_colunas_tipos_e_ordem(cliente: INEClient) -> None:
    """This function checks that tidy=True gives exactly date, dimensions, value and unit, in order."""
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
    """This function checks that without tidy the usual columns stay."""
    df = cliente.obter("0011889")
    assert "valor" in df.columns
    assert "value" not in df.columns


def test_tidy_unidade_em_falta_e_confidencial(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that without UnidadeMedida the unit is <NA> and confidential values are NaN."""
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


def test_tidy_unidade_com_potencia_de_dez(
    cliente: INEClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that the unit names the power of ten and the values stay as published."""
    antes = cliente.obter("0011889", tidy=True)
    meta = json.loads(test_client._meta_json())
    meta[0]["Potencia10"] = "6"
    monkeypatch.setattr(test_client, "_meta_json", lambda: json.dumps(meta))
    df = cliente.obter("0011889", tidy=True)
    assert df["unit"].unique().tolist() == ["Índice x 10^6"]
    assert df["value"].tolist() == antes["value"].tolist()


def test_tidy_acumulado(cliente: INEClient) -> None:
    """This function checks that cumulative periods have one date each and a unit that says so."""
    _ligar(cliente, FakeAPIAcumulado())
    df = cliente.obter("0002743", dims={2: ["ES"]}, tidy=True)
    assert df["date"].dt.strftime("%Y-%m-%d").tolist() == [
        "2005-10-01",
        "2005-11-01",
        "2005-12-01",
        "2006-01-01",
        "2006-02-01",
    ]
    assert df["value"].tolist() == [100, 200, 300, 400, 500]
    assert df["unit"].unique().tolist() == ["Euro (€), acumulado desde janeiro"]


def test_tidy_avisa_de_periodos_com_a_mesma_data(
    cliente: INEClient, caplog: pytest.LogCaptureFixture
) -> None:
    """This function checks that periods the tidy shape cannot tell apart give a warning that names them."""
    fake = FakeAPIAcumulado()
    _ligar(cliente, fake)
    with caplog.at_level("WARNING", logger="ine"):
        cliente.obter("0002743", tidy=True)
        assert not caplog.text
        # Uma frequência acumulada desconhecida: a categ_ord é a mesma no ano todo.
        fake.PERIODOS = (
            ("S99A20051", "Janeiro a Março de 2005"),
            ("S99A20052", "Janeiro a Junho de 2005"),
        )
        cliente.obter("0002743")
        assert not caplog.text
        df = cliente.obter("0002743", tidy=True)
    assert set(df["date"]) == {pd.Timestamp("2005-01-01")}
    assert "S99A20051, S99A20052" in caplog.text


def test_tidy_sem_periodos(cliente: INEClient) -> None:
    """This function checks that an empty window gives an empty tidy frame, but with the right columns."""
    df = cliente.obter("0011889", inicio="2030-01-01", tidy=True)
    assert df.empty
    assert list(df.columns) == ["date", "indicator", "value", "unit"]


# --------------------------------------------------------------------------- #
# polars
# --------------------------------------------------------------------------- #


def test_as_polars(cliente: INEClient) -> None:
    """This function checks that as_polars returns a polars.DataFrame with the same columns."""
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
    """This function checks that without polars installed the message says how to install the extra."""
    monkeypatch.setitem(sys.modules, "polars", None)
    with pytest.raises(ImportError, match=r"ine-pt-client\[polars\]"):
        cliente.obter("0011889", as_polars=True)


# --------------------------------------------------------------------------- #
# Parquet
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tidy", [False, True])
def test_to_parquet_ida_e_volta(cliente: INEClient, tmp_path: Path, tidy: bool) -> None:
    """This function checks that the Parquet read back equals the DataFrame fetched."""
    destino = cliente.to_parquet(tmp_path / "x.parquet", "0011889", tidy=tidy)
    esperado = cliente.obter("0011889", tidy=tidy)
    pd.testing.assert_frame_equal(pd.read_parquet(destino), esperado)
