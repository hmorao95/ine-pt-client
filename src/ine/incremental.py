"""
This module updates an extraction incrementally (``new_observations``, ``update_csv``).

Auxiliares sem pedidos HTTP: a chave de cada linha, a leitura da extração
anterior e a seleção das linhas novas ou revistas (para ``new_observations``),
e a atualização de um CSV, que corre no ``update_frame`` do wrapkit (para
``update_csv``).
"""

from __future__ import annotations  # For postponed evaluation of annotations

from dataclasses import replace  # For dropping the added columns from the result
from pathlib import Path  # For telling a CSV path from a DataFrame
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pandas as pd  # For reading and comparing the extractions
from wrapkit.incremental import (
    key_strings,  # For turning key columns into text
    update_frame,  # For the shared CSV update
)
from wrapkit.io import write_frame  # For rewriting the CSV in the column order

from ine.periods import (
    _ACUMULADO_EN,  # For recognising cumulative rows with an English unit
    _ACUMULADO_PT,  # For recognising cumulative rows with a Portuguese unit
    _e_acumulado,  # For recognising cumulative period codes
    parse_periodo,  # For the date of a cumulative period
)
from ine.tidy import _TIDY_DATA, _TIDY_UNIDADE, _TIDY_VALOR  # For the tidy column names

if TYPE_CHECKING:
    from collections.abc import Iterable  # For the column lists in annotations

    from wrapkit.incremental import UpdateResult  # For the update's outcome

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
            # Só um campo vazio é um valor em falta: "NA" é o código da Namíbia.
            df = pd.read_csv(
                caminho,
                dtype=dict.fromkeys(chave, str),
                keep_default_na=False,
                na_values=[""],
            )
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


def _linhas_acumuladas(df: pd.DataFrame) -> pd.Series:
    """
    This function tells which tidy rows say in the unit that they are cumulative.

    Args:
        df: Linhas no formato tidy.

    Returns:
        pd.Series: True onde a unidade termina em ``acumulado desde janeiro``
            ou ``year to date``.
    """
    unidade = df[_TIDY_UNIDADE].astype("string")
    notas = (_ACUMULADO_PT, _ACUMULADO_EN)
    return unidade.str.endswith(notas).fillna(value=False).astype(bool)


def _recusar_tidy_acumulado_antigo(
    anterior: pd.DataFrame, fresco: pd.DataFrame, origem: object
) -> None:
    """
    This function refuses tidy rows of a cumulative indicator stored by version 0.8.0 or earlier.

    Essas versões davam a data 1 de janeiro a todos os períodos acumulados de
    um ano: num CSV atualizado só ficava o último, que passaria agora por
    janeiro. Reconhecem-se pela unidade, que não dizia que o valor é acumulado.

    Args:
        anterior: As linhas guardadas.
        fresco: A extração fresca; só os seus indicadores acumulados contam.
        origem: O caminho do ficheiro (ou a extração), para a mensagem.

    Raises:
        ValueError: Se houver linhas dessas.
    """
    tidy = {"indicator", _TIDY_UNIDADE}
    if not (tidy <= set(fresco.columns) and tidy <= set(anterior.columns)):
        return
    acumulados = set(fresco.loc[_linhas_acumuladas(fresco), "indicator"])
    antigas = anterior["indicator"].isin(acumulados) & ~_linhas_acumuladas(anterior)
    if antigas.any():
        nome = origem if isinstance(origem, (str, Path)) else "a extração anterior"
        varcd = ", ".join(sorted(set(anterior.loc[antigas, "indicator"])))
        msg = (
            f"{nome}: {int(antigas.sum())} linhas do indicador acumulado {varcd} "
            "foram guardadas pela versão 0.8.0 ou anterior, que dava a data 1 de "
            "janeiro a todos os meses do ano, e podem faltar meses. Apague-as (ou "
            "apague o ficheiro) e obtenha a série toda de novo, sem inicio nem fim"
        )
        raise ValueError(msg)


def _datas_acumuladas_erradas(df: pd.DataFrame) -> pd.Series:
    """
    This function finds default-shape rows whose ``periodo`` is not the cumulative period's month.

    Args:
        df: Linhas guardadas; sem ``periodo_cod`` ou ``periodo`` (formato
            tidy), nenhuma conta.

    Returns:
        pd.Series: True nas linhas acumuladas com outra data (até à versão
            0.8.0, 1 de janeiro).
    """
    if not {"periodo_cod", "periodo"} <= set(df.columns):
        return pd.Series(data=False, index=df.index)
    meses = {
        cod: parse_periodo(cod)
        for cod in df["periodo_cod"].unique()
        if _e_acumulado(cod)
    }
    # NaT nas linhas que não são acumuladas.
    certas = pd.to_datetime(df["periodo_cod"].map(meses))
    guardadas = pd.to_datetime(df["periodo"], errors="coerce")
    return certas.notna() & (guardadas != certas)


def _corrigir_datas_acumuladas(destino: Path, fresco: pd.DataFrame) -> int:
    """
    This function rewrites the wrong ``periodo`` dates of cumulative rows in a CSV.

    A coluna ``periodo`` não é chave nem é comparada: sem isto, um ficheiro da
    versão 0.8.0 ou anterior ficava com 1 de janeiro nas linhas antigas e o
    mês nas novas.

    Args:
        destino: O CSV, já atualizado.
        fresco: A extração fresca: sem períodos acumulados, o ficheiro nem se lê.

    Returns:
        int: O número de linhas corrigidas; se 0, o ficheiro fica intocado.
    """
    if "periodo_cod" not in fresco.columns or not any(
        _e_acumulado(cod) for cod in fresco["periodo_cod"].unique()
    ):
        return 0
    texto = pd.read_csv(destino, dtype=str, keep_default_na=False)
    erradas = _datas_acumuladas_erradas(texto)
    if erradas.any():
        texto.loc[erradas, "periodo"] = [
            f"{parse_periodo(cod):%Y-%m-%d}"
            for cod in texto.loc[erradas, "periodo_cod"]
        ]
        write_frame(texto, destino, "csv")
    return int(erradas.sum())


def _colunas_guardadas(caminho: Path) -> list[str]:
    """
    This function returns the column names of a stored CSV, without reading its rows.

    Args:
        caminho: O CSV.

    Returns:
        list[str]: As colunas do cabeçalho; vazia se o ficheiro não existir,
            tiver zero bytes ou não tiver colunas (só linhas em branco).
    """
    if not caminho.exists() or caminho.stat().st_size == 0:
        return []
    try:
        return [str(c) for c in pd.read_csv(caminho, nrows=0, dtype=str).columns]
    except pd.errors.EmptyDataError:
        return []


def _atualizar_csv(destino: Path, fresco: pd.DataFrame) -> UpdateResult:
    # O SchemaChangeError vem do update_frame do wrapkit, não de um `raise` aqui.
    # ruff: ignore[extraneous-docstring-exception]
    """
    This function creates or upserts a CSV from a fresh extraction with wrapkit's ``update_frame``.

    A chave é a de :func:`_colunas_chave`, ordenada com o tempo no fim
    (:func:`_ordem_chave`); uma linha é revista quando muda uma medida (valor,
    sinal de convenção, unidade). O ``update_frame`` escreve o ficheiro com
    os mesmos bytes em todas as corridas. Antes, trata dois casos do INE: um
    ficheiro sem colunas (só linhas em branco, como as versões antigas
    escreviam quando o primeiro pedido não trazia dados) conta como primeira
    corrida, e uma coluna de sinal de convenção que o ficheiro tem e o
    pedido já não traz entra vazia, para que o sinal retirado conte como
    revisão. Um sinal de convenção que aparece pela primeira vez é aceite;
    qualquer outra mudança de colunas (outro formato, outra dimensão) levanta
    ``wrapkit.incremental.SchemaChangeError``. Depois de escrito, o ficheiro
    fica com as colunas pela ordem da extração fresca, as que só ele tinha
    antes da primeira medida numérica (:func:`_ordem_colunas`).

    Args:
        destino: O CSV a criar ou atualizar.
        fresco: A extração fresca, com colunas.

    Returns:
        UpdateResult: O resultado do ``update_frame``; ``changes`` são as
            linhas novas ou revistas, só com as colunas de ``fresco``.

    Raises:
        SchemaChangeError: Se o ficheiro tiver outras colunas além dos sinais
            de convenção (ex. o formato tidy num ficheiro do formato de sempre).
        ValueError: Se o ficheiro, no formato tidy, tiver linhas de um indicador
            acumulado guardadas pela versão 0.8.0 ou anterior.
    """
    guardadas = _colunas_guardadas(destino)
    if not guardadas and destino.exists() and destino.stat().st_size:
        # Só linhas em branco: não é extração, e o wrapkit lê um ficheiro de
        # zero bytes como primeira corrida.
        destino.write_bytes(b"")
    if guardadas and _TIDY_UNIDADE in fresco and _linhas_acumuladas(fresco).any():
        _recusar_tidy_acumulado_antigo(
            pd.read_csv(destino, dtype=str, keep_default_na=False), fresco, destino
        )
    medidas = set(_COLUNAS_VALOR)
    perdidas = [c for c in guardadas if c not in fresco.columns]
    ganhas = [c for c in fresco.columns if guardadas and c not in guardadas]
    so_medidas = all(c in medidas for c in (*perdidas, *ganhas))
    completo = fresco
    if so_medidas and perdidas:
        completo = fresco.assign(
            **{c: pd.Series(None, index=fresco.index, dtype=object) for c in perdidas}
        )
        completo = completo[_ordem_colunas(fresco.columns, perdidas)]
    chave = _colunas_chave(fresco)
    resultado = update_frame(
        destino,
        completo,
        chave,
        _ordem_chave(chave),
        value_cols=[c for c in _COLUNAS_VALOR if c in completo.columns],
        number_cols=[c for c in completo.columns if c in _COLUNAS_NUMERICAS],
        date_cols=[
            c
            for c in completo.columns
            if pd.api.types.is_datetime64_any_dtype(completo[c])
        ],
        allow_schema_change=so_medidas and bool(ganhas),
    )
    ordem = _ordem_colunas(fresco.columns, guardadas)
    escritas = [*guardadas, *ganhas] if guardadas else list(completo.columns)
    if resultado.written and escritas != ordem:
        # Uma coluna nova (ex. o primeiro sinal_conv) fica no seu lugar, antes
        # do valor, e não no fim. Relido como texto, o resto não muda.
        texto = pd.read_csv(destino, dtype=str, keep_default_na=False)
        write_frame(texto[ordem], destino, "csv")
    if perdidas and so_medidas:
        resultado = replace(resultado, changes=resultado.changes[list(fresco.columns)])
    return resultado
