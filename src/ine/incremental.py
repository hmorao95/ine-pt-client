"""
This module updates an extraction incrementally (``new_observations``, ``update_csv``).

Auxiliares sem pedidos HTTP: a chave de cada linha, a leitura da extração
anterior e a seleção das linhas novas ou revistas.
"""

from __future__ import annotations  # For postponed evaluation of annotations

from pathlib import Path  # For telling a CSV path from a DataFrame
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For reading and comparing the extractions
from wrapkit.incremental import key_strings  # For turning key columns into text

from ine.tidy import _TIDY_DATA, _TIDY_UNIDADE, _TIDY_VALOR  # For the tidy column names

if TYPE_CHECKING:
    from collections.abc import Iterable  # For the column lists in annotations

# Colunas que são medidas (comparadas para detetar revisões), não chave.
_COLUNAS_VALOR = ("valor", "sinal_conv", "sinal_conv_desc", _TIDY_VALOR, _TIDY_UNIDADE)
# As medidas numéricas; as outras (sinais de convenção, unidade) são texto.
_COLUNAS_NUMERICAS = frozenset({"valor", _TIDY_VALOR})
# Colunas derivadas da chave (data e rótulos): nem chave, nem comparadas.
_COLUNAS_DERIVADAS = frozenset({"periodo", "indicador", "periodo_label", "geodsg"})
# Colunas temporais da chave: vão para o fim da ordenação.
_COLUNAS_TEMPO = ("periodo_cod", _TIDY_DATA)


def _colunas_chave(df: pd.DataFrame) -> list[str]:
    """
    This function returns the columns that identify a row (the upsert key).

    Tudo o que não é medida, rótulo (``*_t``, ``indicador``, ...) nem a data
    derivada ``periodo``. No formato tidy, as dimensões e ``date``.

    Args:
        df: Um DataFrame de :meth:`INEClient.obter` (qualquer formato).

    Returns:
        list[str]: As colunas da chave presentes em ``df``.
    """
    return [
        str(c)
        for c in df.columns
        if c not in _COLUNAS_VALOR
        and c not in _COLUNAS_DERIVADAS
        and not str(c).endswith("_t")
    ]


def _ordem_chave(chave: list[str]) -> list[str]:
    """
    This function orders the key columns with the time ones last (dimensions, then date).

    Args:
        chave: As colunas da chave.

    Returns:
        list[str]: As mesmas colunas, com ``periodo_cod``/``date`` no fim.
    """
    tempo = [c for c in chave if c in _COLUNAS_TEMPO]
    return [c for c in chave if c not in _COLUNAS_TEMPO] + tempo


def _chave_em_texto(df: pd.DataFrame, chave: list[str]) -> pd.DataFrame:
    """
    This function copies ``df`` with the key columns as text (``date`` stays a date).

    Um CSV relido muda os tipos (``"01"`` passa a ``1``); comparar a chave em
    texto dos dois lados evita falsas diferenças.

    Args:
        df: O DataFrame a normalizar.
        chave: As colunas da chave.

    Returns:
        pd.DataFrame: Uma cópia com a chave normalizada.
    """
    out = df.copy()
    texto = [c for c in chave if c != _TIDY_DATA]
    if _TIDY_DATA in chave:
        out[_TIDY_DATA] = pd.to_datetime(out[_TIDY_DATA]).astype("datetime64[ns]")
    if texto:
        # O wrapkit dá a mesma forma a um valor em falta (""), seja NaN (CSV,
        # formato de sempre) ou <NA> (formato tidy): astype(str) dava "nan" e
        # "<NA>", e as linhas repetiam-se a cada atualização.
        out[texto] = key_strings(out, texto, date_cols=())
    return out


def _ler_existente(
    existing: pd.DataFrame | str | Path, fresco: pd.DataFrame, chave: list[str]
) -> pd.DataFrame:
    """
    This function normalises the earlier extraction (DataFrame or CSV) to compare it with the fresh one.

    Lê a chave como texto (para não perder zeros à esquerda) e volta a dar às
    colunas de datas, números e texto os tipos da extração fresca.

    Args:
        existing: A extração anterior ou o caminho de um CSV.
        fresco: A extração fresca (dá os tipos e as colunas).
        chave: As colunas da chave.

    Returns:
        pd.DataFrame: Uma cópia comparável; vazia (com as colunas de ``fresco``)
            se não houver extração anterior: o ficheiro não existe ou não tem
            colunas (um CSV vazio, como as versões antigas escreviam quando o
            primeiro pedido não trazia dados).
    """
    if isinstance(existing, (str, Path)):
        caminho = Path(existing)
        if not caminho.exists():
            return fresco.iloc[0:0].copy()
        try:
            df = pd.read_csv(caminho, dtype=dict.fromkeys(chave, str))
        except pd.errors.EmptyDataError:
            return fresco.iloc[0:0].copy()
    else:
        df = existing.copy()
    if df.columns.empty:
        return fresco.iloc[0:0].copy()
    for c in fresco.columns:
        if c not in df.columns or c in chave:
            continue
        if pd.api.types.is_datetime64_any_dtype(fresco[c]):
            df[c] = pd.to_datetime(df[c]).astype("datetime64[ns]")
        elif pd.api.types.is_numeric_dtype(fresco[c]) and c in _COLUNAS_NUMERICAS:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        elif isinstance(fresco[c].dtype, pd.StringDtype):
            df[c] = df[c].astype(pd.StringDtype())
    return _chave_em_texto(df, [c for c in chave if c in df.columns])


def _ordem_colunas(fresca: Iterable[object], guardada: Iterable[object]) -> list[str]:
    """
    This function returns the updated CSV's column order: the fresh extraction's, plus the old ones.

    Uma coluna que só a extração guardada tem (ex. um ``sinal_conv`` que o INE
    deixou de enviar) entra antes da primeira medida numérica (``valor`` ou
    ``value``), como numa extração que a tivesse; na falta dela, no fim.

    Args:
        fresca: As colunas da extração fresca, pela sua ordem.
        guardada: As colunas da extração guardada.

    Returns:
        list[str]: Todas as colunas, cada uma uma vez.
    """
    ordem = [str(c) for c in fresca]
    so_antigas = [str(c) for c in guardada if str(c) not in ordem]
    pos = next((i for i, c in enumerate(ordem) if c in _COLUNAS_NUMERICAS), len(ordem))
    return [*ordem[:pos], *so_antigas, *ordem[pos:]]


def _iguais(a: pd.Series, b: pd.Series, *, numerico: bool = True) -> pd.Series:
    """
    This function compares two columns element by element; two blanks count as equal.

    Args:
        a: Valores frescos.
        b: Valores guardados (alinhados com ``a``).
        numerico: Se True, compara como números quando um dos lados for
            numérico; se False (sinais de convenção, unidade), compara sempre
            como texto. Uma coluna de texto sem valores volta de um CSV como
            ``float`` (só NaN): compará-la como número fazia de ``"Pe"`` um NaN
            e a revisão perdia-se.

    Returns:
        pd.Series: True onde os valores coincidem (ou ambos faltam).
    """
    if numerico and (
        pd.api.types.is_numeric_dtype(a) or pd.api.types.is_numeric_dtype(b)
    ):
        a = pd.to_numeric(a, errors="coerce")
        b = pd.to_numeric(b, errors="coerce")
    else:
        a = a.astype(pd.StringDtype())
        b = b.astype(pd.StringDtype())
    ambos_vazios = a.isna() & b.isna()
    return (a == b).fillna(value=False).astype(bool) | ambos_vazios


def _selecionar_novas(
    fresco: pd.DataFrame,
    anterior: pd.DataFrame,
    chave: list[str],
    *,
    include_revisions: bool = True,
) -> pd.DataFrame:
    """
    This function returns the rows of ``fresco`` that are new (or revised) against ``anterior``.

    Uma linha é nova se a sua chave não estiver em ``anterior``; é revista se a
    chave existir mas alguma medida (valor, sinal de convenção, unidade) for
    diferente. Dois valores em falta (ex. um dado confidencial) contam como iguais.
    Comparam-se as medidas de qualquer dos lados: uma coluna que só existe de
    um lado conta como vazia do outro. Assim, um sinal de convenção que o INE
    retira (o ``Po`` de um valor que passa a definitivo) ou acrescenta a um
    valor inalterado conta como revisão, mesmo que a coluna inteira desapareça
    ou apareça na extração fresca.

    Args:
        fresco: A extração fresca.
        anterior: A extração anterior, já normalizada por :func:`_ler_existente`.
        chave: As colunas da chave.
        include_revisions: Se True, inclui também as linhas revistas.

    Returns:
        pd.DataFrame: O subconjunto de ``fresco`` a acrescentar ou substituir.
    """
    if anterior.empty or fresco.empty:
        return fresco.reset_index(drop=True)
    medidas = [
        c for c in _COLUNAS_VALOR if c in fresco.columns or c in anterior.columns
    ]
    # Uma medida que falta de um lado conta como toda vazia desse lado.
    antes = anterior.reindex(columns=[*chave, *medidas])
    antes = antes.drop_duplicates(subset=chave, keep="last")
    antes = antes.rename(columns={c: f"_antes_{c}" for c in medidas})
    juntos = _chave_em_texto(fresco.reindex(columns=[*chave, *medidas]), chave).merge(
        antes, on=chave, how="left", indicator=True
    )
    escolhidas = juntos["_merge"] == "left_only"
    if include_revisions:
        existe = ~escolhidas
        for c in medidas:
            escolhidas |= existe & ~_iguais(
                juntos[c], juntos[f"_antes_{c}"], numerico=c in _COLUNAS_NUMERICAS
            )
    return fresco[escolhidas.to_numpy()].reset_index(drop=True)
