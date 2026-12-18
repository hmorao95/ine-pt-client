"""This module provides the text and number helpers of the :mod:`ine` package, with no HTTP requests."""

from __future__ import annotations  # For postponed evaluation of annotations

import unicodedata  # For stripping accents

import pandas as pd  # For the Series converted to numbers


def sem_acentos(texto: object) -> str:
    """
    This function removes accents and lowercases, for robust comparisons.

    Args:
        texto: Texto de entrada (convertido para str).

    Returns:
        str: Texto sem sinais diacríticos e em minúsculas.
    """
    # NFKD separa cada letra acentuada da respetiva marca combinante.
    norm = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in norm if not unicodedata.combining(c)).lower()


def to_number(serie: pd.Series) -> pd.Series:
    """
    This function converts a text series to numbers, tolerating the European notation.

    Aceita vírgula como separador decimal e ponto como separador de milhares
    (ex. ``'1.234,5'``), tal como o campo ``ind_string`` do INE. O campo
    ``valor`` já vem com ponto decimal e passa sem alterações.

    Args:
        serie: Série com valores em texto.

    Returns:
        pd.Series: Série numérica; valores não convertíveis ficam NaN.
    """
    s = serie.astype("string").str.strip()
    # Com ponto e vírgula, o ponto é milhar (ex. '1.234,5'): remove-se.
    ambos = s.str.contains(".", regex=False) & s.str.contains(",", regex=False)
    s = s.mask(ambos, s.str.replace(".", "", regex=False))
    # A vírgula decimal passa a ponto para o pandas interpretar.
    s = s.str.replace(",", ".", regex=False)
    return pd.to_numeric(s, errors="coerce")
