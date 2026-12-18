"""This module tests the metadata data classes (``ine.models``)."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the expected period date

from ine import Categoria, Dimensao, Metadados  # For the data classes under test
from tests.test_client import _dim  # For looking up a dimension by number


def test_categoria_data() -> None:
    """This function checks that a time category converts to the period's date."""
    c = Categoria(
        dim_num=1, codigo="S3A200501", descricao="Janeiro de 2005", ordem="20050101"
    )
    assert c.data == pd.Timestamp("2005-01-01")


def test_dimensao_helpers() -> None:
    """This function checks that the maps by code and by description return the right category."""
    cats = [Categoria(3, "17", "Pasta"), Categoria(3, "20", "Químicos")]
    d = Dimensao(num=3, descricao="CAE", categorias=cats)
    assert d.codigos == ["17", "20"]
    assert d.por_codigo()["20"].descricao == "Químicos"
    assert d.por_descricao()["Pasta"].codigo == "17"


def test_metadados_dimensao_e_dim_tempo() -> None:
    """This function checks that dimensions are found by number and the time one by convention (1)."""
    md = Metadados(
        varcd="X",
        nome="n",
        periodicidade=None,
        primeiro=None,
        ultimo=None,
        unidade=None,
        potencia10=None,
        decimais=None,
        atualizado=None,
        dimensoes=[Dimensao(1, "tempo", []), Dimensao(3, "cae", [])],
    )
    assert _dim(md, 1).descricao == "tempo"
    assert _dim(md, 3).descricao == "cae"
    assert md.dimensao(99) is None
