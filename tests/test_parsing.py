"""Testes dos utilitários de texto e número (``ine.parsing``)."""

from __future__ import annotations

import pandas as pd
import pytest

from ine import sem_acentos, to_number


def test_sem_acentos() -> None:
    """Remove acentos e passa a minúsculas."""
    assert sem_acentos("Março") == "marco"
    assert sem_acentos("ÁÉÍ Ção") == "aei cao"


def test_to_number_notacao_europeia() -> None:
    """Aceita vírgula decimal e ponto de milhar; o resto fica NaN."""
    s = pd.Series(["90,71", "1.234,5", "100.00", "x", None])
    out = to_number(s)
    assert out[0] == pytest.approx(90.71)
    assert out[1] == pytest.approx(1234.5)  # ponto de milhar removido
    assert out[2] == pytest.approx(100.0)  # ponto decimal preservado
    assert pd.isna(out[3])
    assert pd.isna(out[4])
