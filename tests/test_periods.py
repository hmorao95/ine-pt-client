"""Testes da interpretação dos períodos (``ine.periods``)."""

from __future__ import annotations

from datetime import date

import pandas as pd
import pytest

from ine import parse_periodo
from ine.periods import _fim_do_periodo, _inicio_do_periodo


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
    ],
)
def test_parse_periodo_ok(
    chave: str, ordem: str | None, esperado: pd.Timestamp
) -> None:
    """Interpreta códigos e rótulos mensais, trimestrais e anuais."""
    assert parse_periodo(chave, ordem) == pd.Timestamp(esperado)


def test_parse_periodo_invalido() -> None:
    """Devolve NaT quando não encontra nenhuma data."""
    assert pd.isna(parse_periodo("sem data aqui"))


def test_parse_periodo_prefere_ordem_ao_rotulo() -> None:
    """A categ_ord tem prioridade: mesmo com rótulo enganador, vence a ordem."""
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
    """Um rótulo semestral começa em janeiro ou em julho, não sempre em janeiro."""
    assert parse_periodo(chave) == pd.Timestamp(esperado)


@pytest.mark.parametrize("chave", ["2014 / 2015", "2023/2024", "2023-2024"])
def test_parse_periodo_intervalo_de_anos_fica_nat(chave: str) -> None:
    """Um intervalo de anos fica NaT, sem erro nem mês inventado; a ordem vence."""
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
        (date(2005, 6, 15), "2005-06-15"),
    ],
)
def test_fim_do_periodo(valor: str | int | date, esperado: str) -> None:
    """Um fim ao ano, trimestre ou mês vai até ao último dia; um dia fica igual."""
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
        ("2005", "2005-01-01"),
    ],
)
def test_inicio_do_periodo(valor: str | int, esperado: str) -> None:
    """Um inicio AAAAMM é o primeiro dia desse mês; o resto lê-se como antes."""
    assert _inicio_do_periodo(valor) == pd.Timestamp(esperado)
