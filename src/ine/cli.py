"""
This module provides the command-line interface of the :mod:`ine` package, built with python-fire.

Cada método público de :class:`_Cli` é um subcomando. As tabelas são devolvidas
como texto (o Fire imprime-as); a escrita para ficheiro devolve uma linha de
estado. Um nome de ficheiro sem pasta é escrito em ``outputs/``.

Exemplos::

    ine procurar "preços na produção industrial base 2021"
    ine metadados 0011889
    ine periodos 0011889
    ine obter 0011889 --dims '{3: ["17", "20"]}' --inicio 2015-01-01
    ine obter 0011889 --inicio 2015-01-01 --out ipi.csv
    ine obter 0011889 --tidy --out ipi.parquet
    ine update-csv ipi.csv 0011889 --dims '{3: ["17"]}'
    ine to-parquet ipi.parquet 0011889 --tidy
    ine inspecionar 0011889 --dados --inicio 2015-01-01 --lang EN
    ine obter 0011889 --log-level debug --log-file ine.log
    python -m ine --help

A forma antiga (sem subcomando), ``ine 0011889 [--dados] [--inicio ...]``,
continua a funcionar: é encaminhada para ``inspecionar``.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import sys  # For the standard streams and the command-line arguments
from collections.abc import Mapping  # For checking that --dims is a mapping
from pathlib import Path  # For the output file paths
from typing import TYPE_CHECKING, Any  # For type-only imports and loose Fire values

import pandas as pd  # For the tables shown and written
import requests  # For the HTTP errors the CLI reports
from wrapkit.cli import (
    as_text,  # For the text-or-None argument parser
    literal_keeping_codes,  # For parsing Fire arguments with leading-zero codes kept
    resolve_out,  # For sending bare file names to outputs/
    run,  # For running the Fire CLI with one-line errors
    set_parse_fns,  # For keeping codes as text in the subcommands
)
from wrapkit.io import write_frame  # For writing CSV and Parquet files whole
from wrapkit.log import (
    LOG_LEVELS,  # For the accepted log level names
    PlainFormatter,  # For the colourless log file formatter
    configure_logging,  # For attaching the console and file handlers
    package_logger,  # For the package's logger
)

from ine.client import DEFAULT_LANG, INEClient  # For the default language and client

if TYPE_CHECKING:
    from ine.models import Metadados  # For the metadata type in annotations

# Quantas categorias mostrar por dimensão não temporal antes de abreviar.
_MAX_CATEGORIAS = 8
# Quantas linhas de dados mostrar em ``inspecionar --dados``.
_AMOSTRA = 12
# Subcomandos conhecidos (para reconhecer a forma antiga ``ine VARCD``).
_COMANDOS = frozenset(
    {
        "procurar",
        "metadados",
        "periodos",
        "titulo",
        "obter",
        "inspecionar",
        "to_parquet",
        "to-parquet",
        "update_csv",
        "update-csv",
    }
)

# O mesmo logger do cliente (``ine``): a CLI liga-lhe os seus handlers.
_log = package_logger("ine")

# Níveis aceites pela opção ``--log-level``.
_LOG_LEVELS = LOG_LEVELS

# Marca os handlers que a CLI instala, para que reconfigurar os substitua em vez
# de os acumular.
_CLI_HANDLER_FLAG = "_ine_cli_handler"

# Formatador do ficheiro de registo: escreve sempre os tracebacks sem cor.
_PlainFormatter = PlainFormatter


def _configure_logging(level: str = "INFO", log_file: str | None = None) -> None:
    """
    This function attaches the console handler (and, if asked, the file handler) to the package logger.

    Só a linha de comandos chama esta função; a biblioteca nunca configura o
    logging. A consola recebe registos coloridos em stderr, para que stdout fique
    só com o resultado do comando. O ficheiro, se indicado, acumula todos os
    registos até DEBUG, com data e hora, qualquer que seja o nível da consola.
    Chamá-la de novo substitui os handlers que instalou antes.

    Args:
        level (str): Nível mínimo na consola: ``DEBUG``, ``INFO`` (por omissão,
            como a CLI anterior), ``WARNING`` ou ``ERROR`` (sem distinguir
            maiúsculas).
        log_file (str | None): Ficheiro de registo a acrescentar, ou None para
            registar só na consola.

    Raises:
        ValueError: Se ``level`` não for um dos níveis aceites.
    """
    # Valida aqui, para que a mensagem de erro saia em português.
    nome = str(level).upper()
    if nome not in _LOG_LEVELS:
        msg = (
            f"log_level tem de ser um de {', '.join(_LOG_LEVELS)}; recebido {level!r}."
        )
        raise ValueError(msg)
    configure_logging(_log, nome, log_file, flag=_CLI_HANDLER_FLAG)


def _resumo(md: Metadados) -> str:
    """
    This function formats an indicator's metadata as readable text.

    Args:
        md (Metadados): Metainformação já lida.

    Returns:
        str: Nome, periodicidade, unidade (com a potência de dez dos valores)
            e dimensões (com as primeiras categorias das dimensões não temporais).
    """
    linhas = [
        f"varcd: {md.varcd} | {md.nome}",
        f"periodicidade: {md.periodicidade} | {md.primeiro} a {md.ultimo} | unidade: {md.unidade_valores}",
    ]
    for d in md.dimensoes:
        linhas.append(f"  dim {d.num}: {d.descricao} ({len(d.categorias)} categorias)")
        if d.num != 1:
            linhas.extend(
                f"      {c.codigo}: {c.descricao}"
                for c in d.categorias[:_MAX_CATEGORIAS]
            )
            if len(d.categorias) > _MAX_CATEGORIAS:
                linhas.append(f"      ... (+{len(d.categorias) - _MAX_CATEGORIAS})")
    return "\n".join(linhas)


def _normalizar_dims(dims: dict[Any, Any] | None) -> dict[int, str | list[str]] | None:
    """
    This function converts the dimension filters coming from Fire to the client's format.

    O Fire interpreta valores como literais Python, por isso um código como
    ``17`` chega como inteiro. O cliente espera códigos em texto. Uma lista,
    um tuplo (``'{3: (17, 20)}'``) ou um conjunto (``'{3: {17, 20}}'``) são
    listas de códigos; o conjunto vai ordenado, para que o pedido seja sempre
    o mesmo (antes seguia como o texto ``"{17, 20}"``).

    Args:
        dims (dict | None): Número da dimensão -> código ou lista de códigos.

    Returns:
        dict[int, str | list[str]] | None: Os mesmos filtros, com chaves inteiras
            e códigos em texto; None se ``dims`` for None.

    Raises:
        ValueError: Se ``dims`` não for um dicionário (por exemplo, texto que o
            Fire não conseguiu interpretar, como ``'{3: [17,'``, ou um número).
    """
    if dims is None:
        return None
    if not isinstance(dims, Mapping):
        msg = (
            f'--dims deve ser um dicionário, ex. \'{{3: ["17", "20"]}}\'; '
            f"recebido: {dims!r}"
        )
        # ValueError, não TypeError: é um erro de utilização que cli() mostra
        # como "Erro: ..." (código 1), em vez de um traceback.
        raise ValueError(msg)  # ruff: ignore[type-check-without-type-error]
    return {int(num): _codigos_em_texto(cods) for num, cods in dims.items()}


def _codigos_em_texto(cods: object) -> str | list[str]:
    """
    This function turns a code, or each code in a collection, into text.

    Args:
        cods (object): Um código, ou uma lista, tuplo ou conjunto de códigos.

    Returns:
        str | list[str]: O código em texto, ou a lista dos códigos em texto
            (de um conjunto, ordenados).
    """
    if isinstance(cods, (set, frozenset)):
        return sorted(str(c) for c in cods)
    if isinstance(cods, (list, tuple)):
        return [str(c) for c in cods]
    return str(cods)


# Converte um argumento opcional do Fire em texto (None mantém-se None).
_texto_ou_none = as_text


class _Cli:
    """
    This class is the command-line facade over :class:`INEClient`, exposed through Fire.

    Os parâmetros de ``__init__`` são opções globais, aceites com qualquer
    subcomando (antes ou depois dele): ``--lang``, ``--log-level`` e
    ``--log-file``.

    Args:
        lang (str): Idioma das respostas ('PT' ou 'EN').
        log_level (str): Nível dos registos na consola: ``DEBUG``, ``INFO`` (por
            omissão), ``WARNING`` ou ``ERROR``. Vão para stderr, por isso o
            resultado em stdout fica limpo.
        log_file (str | None): Acrescenta a este ficheiro um registo completo
            (até DEBUG, com data e hora). Um nome sem pasta é escrito em ``outputs/``.
    """

    def __init__(
        self,
        lang: str = DEFAULT_LANG,
        log_level: str = "INFO",
        log_file: str | None = None,
    ) -> None:
        """
        This method configures logging and creates the client.

        Os testes substituem ``_ine`` por um cliente simulado.
        """
        _configure_logging(
            str(log_level), str(self._resolve_out(str(log_file))) if log_file else None
        )
        self._ine = INEClient(lang=str(lang))

    @staticmethod
    def _resolve_out(path: str) -> Path:
        """
        This method sends a file name without a folder to ``outputs/``.

        Args:
            path (str): Caminho indicado pelo utilizador.

        Returns:
            Path: O caminho onde escrever.
        """
        return Path(resolve_out(path))

    def procurar(self, termo: str, max_resultados: int = 20) -> str:
        """
        This method searches indicators by text and shows their codes (via dados.gov.pt).

        Não faz pedidos ao INE: pesquisa o catálogo nacional de dados abertos,
        onde o INE publica cada indicador. Use aspas à volta de um termo com
        espaços.

        Args:
            termo (str): Texto a procurar (ex. "produção industrial base 2021").
            max_resultados (int): Número máximo de indicadores a mostrar.

        Returns:
            str: Tabela com o código, o último período e o nome de cada
                indicador, ou uma linha a dizer que não houve resultados.
        """
        df = self._ine.procurar(str(termo), max_resultados=int(max_resultados))
        if df.empty:
            return f"Sem resultados para {str(termo)!r}."
        return df[["varcd", "ultimo_periodo", "nome"]].to_string(index=False)

    def metadados(self, varcd: str) -> str:
        """
        This method shows an indicator's metadata (dimensions and categories).

        Args:
            varcd (str): Código do indicador (ex. 0011889).

        Returns:
            str: O resumo da metainformação.
        """
        return _resumo(self._ine.metadados(str(varcd)))

    def periodos(self, varcd: str) -> str:
        """
        This method lists the indicator's periods in chronological order.

        Args:
            varcd (str): Código do indicador.

        Returns:
            str: Tabela com o código, a data e o rótulo de cada período.
        """
        cats = self._ine.periodos(str(varcd))
        tabela = pd.DataFrame(
            {
                "codigo": [c.codigo for c in cats],
                "data": [c.data for c in cats],
                "descricao": [c.descricao for c in cats],
            }
        )
        return tabela.to_string(index=False)

    def titulo(self, varcd: str) -> str:
        """
        This method shows the indicator's name.

        Args:
            varcd (str): Código do indicador.

        Returns:
            str: O nome do indicador.
        """
        return self._ine.titulo(str(varcd))

    def obter(
        self,
        varcd: str,
        dims: dict[Any, Any] | None = None,
        inicio: str | None = None,
        fim: str | None = None,
        out: str | None = None,
        tidy: bool = False,
    ) -> str:
        """
        This method fetches an indicator's series; it shows it or writes it to CSV/JSON/Parquet.

        Args:
            varcd (str): Código do indicador.
            dims (dict | None): Filtros por dimensão, ex. ``'{3: ["17", "20"]}'``.
            inicio (str | None): Data mínima (ex. 2015-01-01).
            fim (str | None): Data máxima, inclusive (ex. 2019-12-01); um
                ano ou mês cobre o período inteiro (2019 -> até 2019-12-31).
            out (str | None): Ficheiro de saída ``.csv``, ``.json`` ou
                ``.parquet``; se None, devolve a tabela como texto.
            tidy (bool): Se True, usa o formato tidy comum (``date``, dimensões,
                ``value``, ``unit``).

        Returns:
            str: A tabela como texto, ou uma linha de estado se escreveu ficheiro.
        """
        df = self._ine.obter(
            str(varcd),
            dims=_normalizar_dims(dims),
            inicio=_texto_ou_none(inicio),
            fim=_texto_ou_none(fim),
            tidy=bool(tidy),
        )
        if out is None:
            return df.to_string(index=False)
        return _escrever(df, self._resolve_out(str(out)))

    def to_parquet(
        self,
        path: str,
        varcd: str,
        dims: dict[Any, Any] | None = None,
        inicio: str | None = None,
        fim: str | None = None,
        tidy: bool = False,
    ) -> str:
        """
        This method fetches an indicator's series and writes it to a Parquet file.

        Args:
            path (str): Ficheiro ``.parquet``; um nome sem pasta vai para ``outputs/``.
            varcd (str): Código do indicador.
            dims (dict | None): Filtros por dimensão, ex. ``'{3: ["17", "20"]}'``.
            inicio (str | None): Data mínima (ex. 2015-01-01).
            fim (str | None): Data máxima, inclusive (ex. 2019-12-01); um
                ano ou mês cobre o período inteiro (2019 -> até 2019-12-31).
            tidy (bool): Se True, usa o formato tidy comum.

        Returns:
            str: Linha de estado com o caminho escrito.
        """
        destino = self._ine.to_parquet(
            self._resolve_out(str(path)),
            str(varcd),
            dims=_normalizar_dims(dims),
            inicio=_texto_ou_none(inicio),
            fim=_texto_ou_none(fim),
            tidy=bool(tidy),
        )
        return f"Escrito {destino}"

    def update_csv(
        self,
        path: str,
        varcd: str,
        dims: dict[Any, Any] | None = None,
        inicio: str | None = None,
        fim: str | None = None,
        tidy: bool = False,
    ) -> str:
        """
        This method updates a CSV incrementally (new and revised rows).

        Args:
            path (str): CSV a criar ou atualizar; um nome sem pasta vai para
                ``outputs/``.
            varcd (str): Código do indicador.
            dims (dict | None): Filtros por dimensão, ex. ``'{3: ["17", "20"]}'``.
            inicio (str | None): Data mínima (ex. 2015-01-01).
            fim (str | None): Data máxima, inclusive (ex. 2019-12-01); um
                ano ou mês cobre o período inteiro (2019 -> até 2019-12-31).
            tidy (bool): Se True, usa o formato tidy comum (use sempre o mesmo
                formato no mesmo ficheiro).

        Returns:
            str: Linha de estado com o número de linhas novas ou revistas.
        """
        destino = self._resolve_out(str(path))
        mudadas = self._ine.update_csv(
            destino,
            str(varcd),
            dims=_normalizar_dims(dims),
            inicio=_texto_ou_none(inicio),
            fim=_texto_ou_none(fim),
            tidy=bool(tidy),
        )
        return f"{len(mudadas)} linhas novas/revistas -> {destino}"

    def inspecionar(
        self,
        varcd: str,
        dados: bool = False,
        inicio: str | None = None,
        fim: str | None = None,
    ) -> str:
        """
        This method shows the metadata and, if asked, a sample of the data.

        É o comportamento da CLI anterior (``ine VARCD [--dados] ...``).

        Args:
            varcd (str): Código do indicador.
            dados (bool): Se True, obtém os dados e mostra as primeiras linhas.
            inicio (str | None): Data mínima (ex. 2015-01-01).
            fim (str | None): Data máxima, inclusive (ex. 2019-12-01); um
                ano ou mês cobre o período inteiro (2019 -> até 2019-12-31).

        Returns:
            str: O resumo e, opcionalmente, o número de observações e a amostra.
        """
        md = self._ine.metadados(str(varcd))
        texto = _resumo(md)
        if dados:
            df = self._ine.obter(
                str(varcd),
                inicio=_texto_ou_none(inicio),
                fim=_texto_ou_none(fim),
                metadados=md,
            )
            amostra = df.head(_AMOSTRA).to_string(index=False)
            texto += f"\n\n{len(df)} observações\n{amostra}"
        return texto


def _escrever(df: pd.DataFrame, destino: Path) -> str:
    """
    This function writes a DataFrame to CSV, JSON or Parquet, according to the extension.

    O ficheiro só toma o nome final depois de completo: se a escrita falhar a
    meio, um ficheiro anterior com o mesmo nome fica como estava.

    Args:
        df (pd.DataFrame): Os dados a escrever.
        destino (Path): Ficheiro de saída (``.csv``, ``.json`` ou ``.parquet``).

    Returns:
        str: Linha de estado com o número de linhas e o caminho.

    Raises:
        ValueError: Se a extensão não for ``.csv``, ``.json`` nem ``.parquet``.
    """
    sufixo = destino.suffix.lower()
    if sufixo in {".csv", ".parquet"}:
        write_frame(df, destino)
    elif sufixo == ".json":
        # O write_frame escaparia os acentos do JSON (``\u00e7``).
        provisorio = destino.with_name(f".{destino.name}.tmp")
        try:
            df.to_json(
                provisorio, orient="records", date_format="iso", force_ascii=False
            )
            provisorio.replace(destino)
        finally:
            provisorio.unlink(missing_ok=True)
    else:
        msg = (
            f"extensão não suportada: {destino.suffix!r} (use .csv, .json ou .parquet)"
        )
        raise ValueError(msg)
    # Em DEBUG: em INFO (o nível por omissão) repetiria a linha de estado abaixo.
    _log.debug("Escritas %d linhas em %s", len(df), destino)
    return f"Escritas {len(df)} linhas em {destino}"


def _codigo_texto(valor: str) -> str:
    """
    This function returns a code or a date as it was written, without a pair of quotes around it.

    É a função de interpretação do Fire para ``varcd``, ``inicio`` e ``fim``. O interpretador do Fire
    converteria o texto num literal Python; esta mantém-no como texto. A forma
    habitual de contornar o Fire, pôr o valor entre aspas (``'"0011889"'``),
    continua a funcionar: retira-se um par de aspas iguais à volta do valor.

    Args:
        valor (str): O texto do argumento na linha de comandos.

    Returns:
        str: O código em texto.
    """
    if len(valor) > 1 and valor[0] == valor[-1] and valor[0] in "\"'":
        return valor[1:-1]
    return valor


# Interpreta ``--dims`` como o Fire, mas guarda códigos com zero à esquerda.
# O Fire lê ``{3: [17, 20]}`` como um dicionário Python. Um código como ``0101``
# (CAE, freguesia) não é um literal Python válido, por isso o Fire desistiria do
# dicionário inteiro; e ``00`` viraria o inteiro ``0``. Cada palavra numérica com
# zero à esquerda fora de aspas passa a texto antes de o Fire interpretar o
# valor: ``{2: 0101}`` dá ``{2: '0101'}``.
_literal_com_codigos = literal_keeping_codes


#: Parâmetros da CLI que levam códigos ou datas e a função do Fire que os
#: interpreta. O Fire lê cada argumento como literal Python quando pode; estas
#: funções garantem que os zeros à esquerda chegam ao cliente, e que o mês
#: ``2025.10`` não passa ao número ``2025.1``, que era janeiro.
_PARAMETROS_CODIGO = {
    "varcd": _codigo_texto,
    "dims": _literal_com_codigos,
    "inicio": _codigo_texto,
    "fim": _codigo_texto,
}


def _manter_codigos_em_texto() -> None:
    """
    This function makes the CLI pass the codes on as they were written.

    Regista no Fire (``fire.decorators.SetParseFns``) a função de
    :data:`_PARAMETROS_CODIGO` para cada parâmetro de código, em todos os
    subcomandos que o têm. Vale para ``--dims X``, ``--dims=X`` e para a forma
    posicional, antes ou depois de outras opções. O Fire guarda isto no próprio
    método, por isso chamar outra vez não faz mal. :func:`cli` chama-a; os testes
    que usam o Fire diretamente também.
    """
    set_parse_fns(_Cli, _PARAMETROS_CODIGO)


def _saidas_utf8() -> None:
    """
    This function writes UTF-8 to stdout and stderr when they are a file or a pipe.

    No Windows, o Python escreve num pipe ou num ficheiro na página de código
    ANSI (cp1252): um rótulo fora dela (``CO₂``) dava ``'charmap' codec can't
    encode`` e a saída redirecionada falhava. Uma consola interativa fica como
    está (o Python já lhe escreve Unicode). Muda-se também o fluxo original
    (``sys.__stdout__``): o colorama (importado com o colorlog) pode embrulhar
    ``sys.stdout`` no Windows e escreve através dele.
    """
    vistos: set[int] = set()
    for fluxo in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
        if fluxo is None or id(fluxo) in vistos:
            continue
        vistos.add(id(fluxo))
        reconfigure = getattr(fluxo, "reconfigure", None)
        if reconfigure is None or fluxo.isatty():
            continue
        try:
            reconfigure(encoding="utf-8")
        except (ValueError, OSError):
            # Um fluxo fechado ou que não aceita a mudança fica como está.
            continue


def cli(argv: list[str] | None = None) -> None:
    """
    This function is the entry point of the ``ine`` command (the CLI built by Fire).

    Args:
        argv (list[str] | None): Argumentos; se None, usa ``sys.argv[1:]``.
            Passar uma lista permite correr a CLI nos testes.

    Num erro esperado (resposta inválida, falha HTTP, extensão não suportada)
    escreve uma linha curta ``Erro: ...`` e sai com código 1; o traceback segue
    para o registo (visível com ``--log-level debug`` e sempre escrito em
    ``--log-file``). ``--tidy`` e ``--dados`` funcionam em qualquer posição.
    Uma resposta de erro do INE (ex. indicador inexistente) é um desses erros.
    A saída redirecionada para ficheiro ou pipe é sempre UTF-8.
    """
    _saidas_utf8()
    args = list(sys.argv[1:] if argv is None else argv)
    # Compatibilidade: ``ine VARCD [--dados] ...`` (sem subcomando) -> inspecionar.
    if args and not args[0].startswith("-") and args[0] not in _COMANDOS:
        args.insert(0, "inspecionar")
    _manter_codigos_em_texto()
    run(
        _Cli,
        name="ine",
        logger=_log,
        expected=(ValueError, requests.RequestException),
        argv=args,
        bool_flags=("tidy", "dados"),
        error_prefix="Erro",
        failure_message="Comando falhou",
    )
