"""
This module interprets INE's periods (codes, labels and limits), with no HTTP requests.

:func:`parse_periodo` converte um código ou rótulo de período numa data; os
auxiliares ``_inicio_do_periodo`` e ``_fim_do_periodo`` convertem os limites
``inicio`` e ``fim`` de :meth:`ine.client.INEClient.obter`.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import re  # For the period code and label patterns
from numbers import (
    Integral,  # For recognising numpy integers as years
    Number,  # For refusing any other number as a limit
)
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For the period dates as Timestamps

from ine.parsing import sem_acentos  # For matching month names without accents

if TYPE_CHECKING:
    from datetime import date  # For date limits in annotations

    from pandas.api.typing import NaTType  # For the NaT return type

_ORD_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})$")  # categ_ord: AAAAMMDD
_CODIGO_MES_RE = re.compile(r"(\d{4})\D(\d{2})")  # ex. 2019-03
_CODIGO_AAAAMM_RE = re.compile(r"(\d{4})(\d{2})(?!\d)")  # ex. S3A200501 -> 2005,01
# Rótulo trimestral: '1.º Trimestre de 2020' (PT), '2nd Quarter 2026' ou
# 'Q2 2026' (EN). O texto chega já sem acentos e em minúsculas.
_TRIMESTRE_RE = re.compile(
    r"(\d)\s*\.?\s*(?:º|o|st|nd|rd|th)?\s*(?:trimestre|quarter)|\bq([1-4])\b"  # codespell:ignore nd (sufixo de 2nd)
)
# Código trimestral do INE: S5A + ano + trimestre (ex. S5A20262, 2.º de 2026).
_CODIGO_TRIMESTRE_RE = re.compile(r"^S5A(\d{4})([1-4])$")
# Código mensal acumulado do INE: S18A + ano + último mês (S18A202503, de janeiro
# a março de 2025). A categ_ord é 1 de janeiro em todos os períodos do ano.
_CODIGO_ACUMULADO_RE = re.compile(r"S18A\d{4}(?:0[1-9]|1[0-2])")
# O que a unidade diz dos valores acumulados, em português e em inglês, a língua
# da unidade que o INE dá (ver ``Metadados.unidade_valores``).
_ACUMULADO_PT = "acumulado desde janeiro"
_ACUMULADO_EN = "year to date"
# Rótulo semestral: '1.º Semestre de 2024' (PT) ou '2nd Semester 2024' (EN).
_SEMESTRE_RE = re.compile(r"(\d)\s*\.?\s*[a-z]{0,2}\s*semest(?:re|er)")
# Rótulo de um intervalo de anos ('2014 / 2015', '2023/2024', '2023-2024'), como
# o ano letivo: o mês de início só vem na categ_ord. Ver ``parse_periodo``.
_INTERVALO_ANOS_RE = re.compile(r"^\s*(\d{4})\s*[/-]\s*(\d{4})\s*$")
_ANO_RE = re.compile(r"(\d{4})")
# Limite dado só ao ano, trimestre ou mês: AAAA, AAAA-Qn/AAAAQn (como no
# pandas) ou AAAA-MM. Ver ``_fim_do_periodo``.
_LIMITE_PERIODO_RE = re.compile(r"^\d{4}(?:-?[Qq][1-4]|-\d{1,2})?$")
# Limite dado ao mês em seis algarismos (AAAAMM, ex. 200502), que o
# ``pd.Timestamp`` leria como AAMMDD (2020-05-02). Ver ``_texto_do_limite``.
_LIMITE_AAAAMM_RE = re.compile(r"^(\d{4})(\d{2})$")
# Limite dado ao trimestre de outra forma (3T2025, 2025T3, 3Q2025): com um T, o
# ``pd.Timestamp`` leria março (3T2025) e não julho.
_LIMITE_TRIMESTRE_RE = re.compile(
    r"([1-4])\s*[QT]\s*(\d{4})|(\d{4})-?T([1-4])", re.IGNORECASE
)
# Limite dado a um dia com o ano no fim (01/09/2025, 1.9.25).
_LIMITE_ANO_NO_FIM_RE = re.compile(
    r"(\d{1,2})[-/. ]+(\d{1,2})[-/. ]+(\d{4}|\d{2})(?!\d)"
)

_MESES = {
    "janeiro": 1,
    "fevereiro": 2,
    "marco": 3,
    "abril": 4,
    "maio": 5,
    "junho": 6,
    "julho": 7,
    "agosto": 8,
    "setembro": 9,
    "outubro": 10,
    "novembro": 11,
    "dezembro": 12,
}
# Os mesmos meses em inglês (rótulos com lang="EN", ex. 'June 2026').
_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
_TRIMESTRES_ANO = 4
_SEMESTRES_ANO = 2
_MESES_ANO = 12
_ALGARISMOS_ANO = 4


def _e_acumulado(codigo: object) -> bool:
    """
    This function tells whether a period code is cumulative (from January to a month).

    Args:
        codigo: Código do período, ex. «S18A202503».

    Returns:
        bool: True para um código mensal acumulado do INE.
    """
    return _CODIGO_ACUMULADO_RE.fullmatch(str(codigo)) is not None


# Cascata de interpretações por ordem de prioridade: os vários retornos são o desenho.
# ruff: ignore[complex-structure, too-many-return-statements, too-many-branches]
def parse_periodo(chave: object, ordem: str | None = None) -> pd.Timestamp | NaTType:
    """
    This function converts an INE time key into a date (the period's first day).

    Usa primeiro ``categ_ord`` (AAAAMMDD), quando disponível, por ser inequívoco.
    Caso contrário interpreta o código ou o rótulo, aceitando dados anuais,
    semestrais, trimestrais (o código ``S5A20262`` e os rótulos
    «2.º Trimestre de 2026», «2nd Quarter 2026» e «Q2 2026» dão 2026-04-01) e
    mensais, com rótulos em português ou em inglês («June 2026»). Um intervalo de anos (``2014 / 2015``,
    como o ano letivo) fica por interpretar (``pd.NaT``): sem a ``categ_ord``
    (``20140901``) não se sabe em que mês começa.

    Um período mensal acumulado (o código ``S18A202503``, de janeiro a março de
    2025) é a exceção: conta pelo seu último mês (2025-03-01), mesmo com
    ``categ_ord``, que é 1 de janeiro em todos os períodos do ano.

    Args:
        chave: Código («S3A200501») ou rótulo («Janeiro de 2005») do período.
        ordem: Valor ``categ_ord`` da metainformação (AAAAMMDD), se conhecido.

    Returns:
        pd.Timestamp: Data correspondente, ou ``pd.NaT`` se nada coincidir.
    """
    texto = str(chave)
    # Mensal acumulado: só o código distingue os meses, a categ_ord não.
    if _e_acumulado(texto):
        return pd.Timestamp(year=int(texto[4:8]), month=int(texto[8:]), day=1)
    # 1) categ_ord é a fonte mais fiável: AAAAMMDD já traz ano, mês e dia.
    if ordem:
        m = _ORD_RE.match(str(ordem).strip())
        if m:
            ano_o, mes_o, dia_o = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return pd.Timestamp(year=ano_o, month=max(mes_o, 1), day=max(dia_o, 1))

    # Um intervalo de anos não é AAAA-MM ('2023/20' dava o mês 20) nem o ano
    # 2023 em janeiro: o mês de início é desconhecido, fica NaT.
    if _INTERVALO_ANOS_RE.match(texto):
        return pd.NaT
    # Código trimestral (S5A20262): o 1.º dia do trimestre, não 1 de janeiro.
    mq = _CODIGO_TRIMESTRE_RE.match(texto.strip())
    if mq:
        return pd.Timestamp(
            year=int(mq.group(1)), month=(int(mq.group(2)) - 1) * 3 + 1, day=1
        )
    # 2) AAAA<sep>MM (ex. o '2019-03' em 'S7M2019-03').
    m = _CODIGO_MES_RE.search(texto)
    if m and 1 <= int(m.group(2)) <= _MESES_ANO:
        return pd.Timestamp(year=int(m.group(1)), month=int(m.group(2)), day=1)

    sa = sem_acentos(texto)
    # 3) Rótulo trimestral (ex. '1.º Trimestre de 2020', '2nd Quarter 2026',
    # 'Q2 2026').
    mt = _TRIMESTRE_RE.search(sa)
    ano = _ANO_RE.search(sa)
    if mt and ano:
        trimestre = int(mt.group(1) or mt.group(2))
        if 1 <= trimestre <= _TRIMESTRES_ANO:
            return pd.Timestamp(
                year=int(ano.group(1)), month=(trimestre - 1) * 3 + 1, day=1
            )
    # Rótulo semestral (ex. '2.º Semestre de 2024'): janeiro ou julho.
    ms = _SEMESTRE_RE.search(sa)
    if ms and ano:
        semestre = int(ms.group(1))
        if 1 <= semestre <= _SEMESTRES_ANO:
            return pd.Timestamp(
                year=int(ano.group(1)), month=(semestre - 1) * 6 + 1, day=1
            )
    # 4) Rótulo mensal em português (ex. 'Maio de 2026') ou em inglês
    # ('June 2026'); o português primeiro.
    if ano:
        for nome, mes in (*_MESES.items(), *_MONTHS.items()):
            if nome in sa:
                return pd.Timestamp(year=int(ano.group(1)), month=mes, day=1)
    # 5) Código com AAAAMM colado (ex. o '200501' em 'S3A200501').
    m6 = _CODIGO_AAAAMM_RE.search(texto)
    if m6:
        ano6, mes6 = int(m6.group(1)), int(m6.group(2))
        if 1 <= mes6 <= _MESES_ANO:
            return pd.Timestamp(year=ano6, month=mes6, day=1)
    # 6) Só ano (dados anuais): primeiro dia do ano.
    if ano:
        return pd.Timestamp(year=int(ano.group(1)), month=1, day=1)
    return pd.NaT


def _texto_do_limite(valor: str | date | int) -> str:
    """
    This function returns a limit as text, and refuses one that can be read as two dates.

    Um mês em seis algarismos (``200502``), que o pandas leria como AAMMDD,
    passa a ``2005-02``, e um trimestre como ``3T2025`` a ``2025-Q3``. Um dia
    com o ano no fim só serve se tiver uma leitura: o pandas põe o mês
    primeiro quando pode (``01/09/2025`` era 9 de janeiro) e o dia quando não
    pode (``30/09/2025``). Um número que não seja inteiro (``2025.0``) contaria
    nanossegundos desde 1970.

    Args:
        valor: O limite ``inicio`` ou ``fim``.

    Returns:
        str: O texto do limite, sem espaços à volta.

    Raises:
        ValueError: Se o dia e o mês puderem trocar de lugar, se o ano tiver só
            dois algarismos, ou se for um número que não seja inteiro.
    """
    texto = str(valor).strip()
    if m := _LIMITE_AAAAMM_RE.match(texto):
        return f"{m[1]}-{m[2]}"
    if m := _LIMITE_TRIMESTRE_RE.fullmatch(texto):
        return f"{m[2] or m[3]}-Q{m[1] or m[4]}"
    ambiguo = isinstance(valor, Number) and not isinstance(valor, Integral)
    if m := _LIMITE_ANO_NO_FIM_RE.match(texto):
        dia_mes = {int(m[1]), int(m[2])}
        trocaveis = len(dia_mes) > 1 and max(dia_mes) <= _MESES_ANO
        ambiguo = trocaveis or len(m[3]) < _ALGARISMOS_ANO
    if ambiguo:
        msg = (
            f"data ambígua: {valor!r}; escreva-a a começar pelo ano: 2025-09-01 "
            "(dia), 2025-09 (mês), 2025-Q3 (trimestre) ou 2025 (ano)"
        )
        raise ValueError(msg)
    return texto


def _inicio_do_periodo(valor: str | date | int) -> pd.Timestamp:
    """
    This function converts the ``inicio`` limit into the first day of the period it names.

    Um inteiro conta como o seu texto, como em :func:`_fim_do_periodo`:
    ``2005`` (ex. ``obter(inicio=2005)``) é 2005-01-01, não 2005 nanossegundos
    depois de 1970; um inteiro do numpy (``df["periodo"].dt.year.max()``)
    também. As formas aceites são as de :func:`_texto_do_limite`, que recusa
    com ``ValueError`` uma data ambígua (``01/09/2025``).

    Args:
        valor: Limite de início: ano, trimestre, mês, dia ou ``date``.

    Returns:
        pd.Timestamp: O primeiro dia do período (à meia-noite).
    """
    texto = _texto_do_limite(valor)
    return pd.Timestamp(texto if isinstance(valor, (str, Integral)) else valor)


def _fim_do_periodo(valor: str | date | int) -> pd.Timestamp:
    """
    This function converts the ``fim`` limit into the last day of the period it names (inclusive).

    Um limite é um período e os dois extremos são inclusivos: ``fim`` dado ao
    ano, trimestre ou mês cobre o período inteiro, até ao seu último dia
    (``2005`` -> 2005-12-31, ``2005-Q2``/``2005Q2`` -> 2005-06-30,
    ``2005-06``/``200506`` -> 2005-06-30). Um dia (ou ``date``) é esse dia,
    como antes. Um inteiro (``2005``, ``20050615``) conta como o seu texto.
    O ``inicio`` usa :func:`_inicio_do_periodo` (o primeiro dia do período).
    Uma data ambígua é recusada (:func:`_texto_do_limite`).

    Args:
        valor: Limite final: ano, trimestre, mês, dia ou ``date``.

    Returns:
        pd.Timestamp: O último dia do período (à meia-noite, como as datas de
            ``periodo``), ou ``pd.Timestamp(valor)`` para um dia.
    """
    texto = _texto_do_limite(valor)
    if _LIMITE_PERIODO_RE.match(texto):
        # Period("2005").end_time é 2005-12-31 23:59:59.999...: fica o dia.
        return pd.Period(texto).end_time.normalize()
    return pd.Timestamp(texto if isinstance(valor, (str, Integral)) else valor)


def _ler_limites(
    inicio: str | date | int | None, fim: str | date | int | None
) -> tuple[pd.Timestamp | None, pd.Timestamp | None]:
    """
    This function converts both limits of a window into its first and last day.

    Args:
        inicio: O limite de início (:func:`_inicio_do_periodo`), ou None.
        fim: O limite final (:func:`_fim_do_periodo`), ou None.

    Returns:
        tuple[pd.Timestamp | None, pd.Timestamp | None]: O primeiro e o último
            dia; None onde não houver limite.

    Raises:
        ValueError: Se ``inicio`` for posterior ao último dia de ``fim`` (datas
            trocadas: o resultado vazio substituía um ficheiro bom).
    """
    primeiro = None if inicio is None else _inicio_do_periodo(inicio)
    ultimo = None if fim is None else _fim_do_periodo(fim)
    if primeiro is not None and ultimo is not None and primeiro > ultimo:
        msg = f"inicio ({inicio}) é posterior a fim ({fim})"
        raise ValueError(msg)
    return primeiro, ultimo
