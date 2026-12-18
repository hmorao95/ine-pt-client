"""This module tests the text and number helpers (``ine.parsing``)."""

from __future__ import annotations  # For postponed evaluation of annotations

import pandas as pd  # For the input Series and NaN checks
import pytest  # For approximate float comparisons

from ine import sem_acentos, to_number  # For the helpers under test


def test_sem_acentos() -> None:
    """This function checks that accents are removed and the text lowercased."""
    assert sem_acentos("Março") == "marco"
    assert sem_acentos("ÁÉÍ Ção") == "aei cao"


def test_to_number_notacao_europeia() -> None:
    """This function checks that a decimal comma and a thousands dot are accepted and the rest becomes NaN."""
    s = pd.Series(["90,71", "1.234,5", "100.00", "x", None])
    out = to_number(s)
    assert out[0] == pytest.approx(90.71)
    assert out[1] == pytest.approx(1234.5)  # ponto de milhar removido
    assert out[2] == pytest.approx(100.0)  # ponto decimal preservado
    assert pd.isna(out[3])
    assert pd.isna(out[4])
