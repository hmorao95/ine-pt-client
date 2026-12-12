"""Formato tidy comum aos wrappers e conversão para polars, sem pedidos HTTP."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pandas as pd
from wrapkit.frames import as_polars, empty_tidy, tidy_frame

if TYPE_CHECKING:
    import polars as pl

# Colunas do formato tidy comum a todos os wrappers (em inglês, para se juntarem).
_TIDY_DATA = "date"
_TIDY_VALOR = "value"
_TIDY_UNIDADE = "unit"
_DIM_RE = re.compile(r"^dim_(\d+)$")


def _formato_tidy(df: pd.DataFrame, unidade: str | None) -> pd.DataFrame:
    """Converte o DataFrame de :meth:`INEClient.obter` no formato tidy comum.

    Fica com ``date``, as dimensões ``indicator`` (``varcd``), ``geo``
    (``geocod``, se existir) e ``dim_N`` (códigos, em texto), ``value`` e
    ``unit``, por esta ordem; descarta rótulos e sinais de convenção.

    Args:
        df: Resultado de ``obter`` no formato de sempre (pode vir vazio).
        unidade: Unidade de medida da metainformação, ou None.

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
    """Converte um DataFrame pandas em polars, importando o polars só agora.

    Args:
        df: O DataFrame a converter.

    Returns:
        pl.DataFrame: Os mesmos dados em polars; um ``ImportError`` que indica o
            extra ``polars`` se o polars não estiver instalado.
    """
    return as_polars(df, "ine-pt-client")
