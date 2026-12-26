"""This module provides the tidy format shared by the wrappers and the polars conversion, with no HTTP requests."""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For the dim_N column pattern
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the data frames reshaped
from wrapkit.frames import (
    as_polars,  # For the polars conversion
    empty_tidy,  # For the empty tidy frame
    tidy_frame,  # For the shared tidy layout
)
from wrapkit.log import package_logger  # For the package's logger

if TYPE_CHECKING:
    import polars as pl  # For the polars return type

# O mesmo logger do cliente (``ine``).
logger = package_logger("ine")

# Colunas do formato tidy comum a todos os wrappers (em inglês, para se juntarem).
_TIDY_DATA = "date"
_TIDY_VALOR = "value"
_TIDY_UNIDADE = "unit"
_DIM_RE = re.compile(r"^dim_(\d+)$")


def _formato_tidy(df: pd.DataFrame, unidade: str | None) -> pd.DataFrame:
    """
    This function converts the DataFrame of :meth:`INEClient.obter` into the shared tidy format.

    Fica com ``date``, as dimensões ``indicator`` (``varcd``), ``geo``
    (``geocod``, se existir) e ``dim_N`` (códigos, em texto), ``value`` e
    ``unit``, por esta ordem; descarta rótulos e sinais de convenção. Avisa se
    períodos diferentes tiverem a mesma data: sem o código do período, nada os
    distingue neste formato, e um CSV atualizado só guarda um deles.

    Args:
        df: Resultado de ``obter`` no formato de sempre (pode vir vazio).
        unidade: Unidade dos valores (``Metadados.unidade_valores``), ou None.

    Returns:
        pd.DataFrame: O formato tidy, ordenado pelas dimensões e pela data.
    """
    # (coluna de origem, nome tidy) de cada dimensão; indicator existe sempre.
    origem: list[tuple[str, str]] = [("varcd", "indicator")]
    if "geocod" in df.columns:
        origem.append(("geocod", "geo"))
    outras = [str(c) for c in df.columns if _DIM_RE.match(str(c))]
    origem += [(c, c) for c in sorted(outras, key=lambda c: int(c.split("_")[1]))]
    dims = [nome for _, nome in origem]
    if df.empty:
        return empty_tidy(dims)
    por_data = df.groupby("periodo", dropna=False)["periodo_cod"].unique()
    repetidos = [cods for cods in por_data if len(cods) > 1]
    if repetidos:
        logger.warning(
            "varcd=%s: períodos diferentes com a mesma data (%s); o formato tidy "
            "não os distingue e o update_csv só guarda um: use o formato de sempre",
            df["varcd"].iloc[0],
            ", ".join(repetidos[0]),
        )
    # O wrapkit dá a ordem das colunas, os tipos e a ordenação comuns; uma
    # unidade em falta (ou vazia) fica <NA>.
    tidy = pd.DataFrame(
        {
            _TIDY_DATA: df["periodo"],
            **{nome: df[col] for col, nome in origem},
            _TIDY_VALOR: df["valor"],
            _TIDY_UNIDADE: unidade,
        }
    )
    return tidy_frame(tidy, dims)


def _para_polars(df: pd.DataFrame) -> pl.DataFrame:
    """
    This function converts a pandas DataFrame to polars, importing polars only then.

    Args:
        df: O DataFrame a converter.

    Returns:
        pl.DataFrame: Os mesmos dados em polars; um ``ImportError`` que indica o
            extra ``polars`` se o polars não estiver instalado.
    """
    return as_polars(df, "ine-pt-client")
