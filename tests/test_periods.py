"""This module tests the period interpretation (``ine.periods``)."""

from __future__ import annotations  # For postponed evaluation of annotations

from datetime import date  # For date limits in the cases
from typing import TYPE_CHECKING, Any  # For type-only imports and loose values

import numpy as np  # For limits given as numpy integers
import pandas as pd  # For the expected Timestamps
import pytest  # For parametrised cases

from ine import parse_periodo  # For the period parser under test
from ine.periods import _fim_do_periodo, _inicio_do_periodo  # For the limit helpers

if TYPE_CHECKING:
    from collections.abc import Callable  # For the limit helpers' type


@pytest.mark.parametrize(
    ("chave", "ordem", "esperado"),
    [
        ("S3A200501", "20050101", "2005-01-01"),  # mensal via categ_ord
        ("Janeiro de 2005", None, "2005-01-01"),  # mensal via rótulo
        ("Marco de 2026", None, "2026-03-01"),  # rótulo sem acento
        ("S7M2019-03", None, "2019-03-01"),  # AAAA-MM no código
        ("S3A200512", None, "2005-12-01"),  # AAAAMM colado
        ("1.º Trimestre de 2020", None, "2020-01-01"),  # trimestral
        ("4º Trimestre de 2021", None, "2021-10-01"),
        ("2018", "20180101", "2018-01-01"),  # anual via categ_ord
        ("2018", None, "2018-01-01"),  # anual via rótulo
        ("S5A20111", None, "2011-01-01"),  # código trimestral: 1.º dia do trimestre
        ("S5A20262", None, "2026-04-01"),
        ("S5A20263", None, "2026-07-01"),
        ("S5A20264", None, "2026-10-01"),
        ("2nd Quarter 2026", None, "2026-04-01"),  # rótulos trimestrais em inglês
        ("4th Quarter 2025", None, "2025-10-01"),
        ("Q2 2026", None, "2026-04-01"),
        ("June 2026", None, "2026-06-01"),  # rótulos mensais em inglês
        ("May 2024", None, "2024-05-01"),
        ("December 2005", None, "2005-12-01"),
        # Mensal acumulado: a categ_ord é 1 de janeiro em todos os meses do ano.
        ("S18A202501", "20250101", "2025-01-01"),
        ("S18A202503", "20250101", "2025-03-01"),
        ("S18A202512", "20250101", "2025-12-01"),
        ("S18A202503", None, "2025-03-01"),
    ],
)
def test_parse_periodo_ok(
    chave: str, ordem: str | None, esperado: pd.Timestamp
) -> None:
    """This function checks that monthly, quarterly and yearly codes and labels are interpreted."""
    assert parse_periodo(chave, ordem) == pd.Timestamp(esperado)


def test_parse_periodo_invalido() -> None:
    """This function checks that NaT is returned when no date is found."""
    assert pd.isna(parse_periodo("sem data aqui"))


def test_parse_periodo_prefere_ordem_ao_rotulo() -> None:
    """This function checks that categ_ord takes priority: even with a misleading label, the order wins."""
    assert parse_periodo("Dezembro de 1999", "20200101") == pd.Timestamp("2020-01-01")


@pytest.mark.parametrize(
    ("chave", "esperado"),
    [
        ("1.º Semestre de 2024", "2024-01-01"),
        ("2º Semestre de 2024", "2024-07-01"),
        ("2nd Semester 2024", "2024-07-01"),
    ],
)
def test_parse_periodo_semestre(chave: str, esperado: str) -> None:
    """This function checks that a half-year label starts in January or July, not always in January."""
    assert parse_periodo(chave) == pd.Timestamp(esperado)


@pytest.mark.parametrize("chave", ["2014 / 2015", "2023/2024", "2023-2024"])
def test_parse_periodo_intervalo_de_anos_fica_nat(chave: str) -> None:
    """This function checks that a range of years stays NaT, with no error or invented month; the order wins."""
    assert pd.isna(parse_periodo(chave))
    assert parse_periodo(chave, "20140901") == pd.Timestamp("2014-09-01")


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        ("2005", "2005-12-31"),
        (2005, "2005-12-31"),  # o Fire entrega --fim 2005 como int
        ("2005-06", "2005-06-30"),
        ("2005-6", "2005-06-30"),
        ("2005-02", "2005-02-28"),
        ("200502", "2005-02-28"),  # AAAAMM é um mês, não AAMMDD (2020-05-02)
        (200506, "2005-06-30"),  # o Fire entrega --fim 200506 como int
        ("2005-Q2", "2005-06-30"),
        ("2005Q4", "2005-12-31"),
        ("2005-q1", "2005-03-31"),
        ("2005-06-15", "2005-06-15"),
        ("20050615", "2005-06-15"),
        (20050615, "2005-06-15"),  # inteiro: como o texto, não 1970
        (np.int64(2005), "2005-12-31"),
        ("3T2005", "2005-09-30"),  # o pandas lia março
        ("2005T3", "2005-09-30"),
        ("3Q2005", "2005-09-30"),  # o pandas lia 1 de julho
        ("30/09/2005", "2005-09-30"),  # só tem uma leitura
        (date(2005, 6, 15), "2005-06-15"),
        (pd.Timestamp("2005-06-15"), "2005-06-15"),
    ],
)
def test_fim_do_periodo(valor: str | int | date, esperado: str) -> None:
    """This function checks that an end given as a year, quarter or month runs to the last day; a day stays the same."""
    assert _fim_do_periodo(valor) == pd.Timestamp(esperado)


@pytest.mark.parametrize(
    ("valor", "esperado"),
    [
        ("200502", "2005-02-01"),
        (200506, "2005-06-01"),
        ("2005-06", "2005-06-01"),
        ("2005Q2", "2005-04-01"),
        ("2005-06-15", "2005-06-15"),
        (2005, "2005-01-01"),  # inteiro (Fire): como o texto, não 1970
        (np.int32(2005), "2005-01-01"),  # ano de uma coluna de datas do pandas
        (np.int64(2005), "2005-01-01"),
        (np.int64(200506), "2005-06-01"),
        ("2005", "2005-01-01"),
        ("20050615", "2005-06-15"),
        ("2005/06/15", "2005-06-15"),
        ("2005-06-15T10:30", "2005-06-15 10:30"),
        ("3T2005", "2005-07-01"),  # o pandas lia março
        ("2005-T3", "2005-07-01"),
        ("3Q2005", "2005-07-01"),
        ("06/2005", "2005-06-01"),
        ("30/09/2005", "2005-09-30"),  # só tem uma leitura
        ("09/09/2005", "2005-09-09"),
        (date(2005, 6, 15), "2005-06-15"),
        (pd.Timestamp("2005-06-15"), "2005-06-15"),
    ],
)
def test_inicio_do_periodo(valor: str | int | date, esperado: str) -> None:
    """This function checks that a start is the first day of the year, quarter or month it names, or the day itself."""
    assert _inicio_do_periodo(valor) == pd.Timestamp(esperado)


@pytest.mark.parametrize("ler", [_inicio_do_periodo, _fim_do_periodo])
@pytest.mark.parametrize(
    "valor",
    [
        "01/09/2025",  # 1 de setembro; o pandas lia 9 de janeiro
        "01-09-2025",
        "1.9.2025",
        "01/09/2025 10:00",
        "30/09/25",  # o ano pode ser o 30
        "25-09-01",
        2025.0,  # um ano de uma coluna com datas em falta; o pandas lia 1970
        np.float64(2025),
    ],
)
def test_limite_ambiguo_recusado(
    ler: Callable[[Any], pd.Timestamp], valor: object
) -> None:
    """This function checks that a limit that can be read as two dates is refused, with the forms to use."""
    with pytest.raises(ValueError, match=r"data ambígua: .*2025-09-01"):
        ler(valor)
