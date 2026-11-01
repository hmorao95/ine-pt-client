"""Interface de linha de comandos do pacote :mod:`ine`, gerada com python-fire.

Cada método público de :class:`_Cli` é um subcomando. As tabelas são devolvidas
como texto (o Fire imprime-as); a escrita para ficheiro devolve uma linha de
estado. Um nome de ficheiro sem pasta é escrito em ``outputs/``.

Exemplos::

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

from __future__ import annotations

import logging
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import requests

from ine.client import DEFAULT_LANG, INEClient

if TYPE_CHECKING:
    from ine.client import Metadados

# Quantas categorias mostrar por dimensão não temporal antes de abreviar.
_MAX_CATEGORIAS = 8
# Quantas linhas de dados mostrar em ``inspecionar --dados``.
_AMOSTRA = 12
# Subcomandos conhecidos (para reconhecer a forma antiga ``ine VARCD``).
_COMANDOS = frozenset(
    {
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
_log = logging.getLogger("ine")

# Níveis aceites pela opção ``--log-level``.
_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")

# Marca os handlers que a CLI instala, para que reconfigurar os substitua em vez
# de os acumular.
_CLI_HANDLER_FLAG = "_ine_cli_handler"


class _PlainFormatter(logging.Formatter):
    """Formatador do ficheiro de registo que escreve sempre tracebacks sem cor.

    O ``logging`` guarda em ``exc_text`` o traceback já formatado de um registo,
    para o handler seguinte. O formatador colorido da consola (em Python 3.13+)
    formata-o com códigos de cor ANSI, que passariam para o ficheiro; este
    formatador não usa essa cópia e formata o traceback de novo.
    """

    def format(self, record: logging.LogRecord) -> str:
        """Formata um registo, voltando a escrever o traceback em texto simples.

        Args:
            record (logging.LogRecord): O registo a formatar.

        Returns:
            str: A(s) linha(s) formatada(s).
        """
        cached, record.exc_text = record.exc_text, None
        try:
            return super().format(record)
        finally:
            record.exc_text = cached


def _configure_logging(level: str = "INFO", log_file: str | None = None) -> None:
    """Liga ao logger do pacote o handler da consola (e, se pedido, o de ficheiro).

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
    # Importado só aqui, como o fire: só a CLI precisa de cores.
    import colorlog

    nome = str(level).upper()
    if nome not in _LOG_LEVELS:
        msg = (
            f"log_level tem de ser um de {', '.join(_LOG_LEVELS)}; recebido {level!r}."
        )
        raise ValueError(msg)
    nivel_consola = getattr(logging, nome)

    # Retira os handlers que uma chamada anterior instalou; mantém os restantes.
    for handler in list(_log.handlers):
        if getattr(handler, _CLI_HANDLER_FLAG, False):
            _log.removeHandler(handler)
            handler.close()

    consola = colorlog.StreamHandler(sys.stderr)
    consola.setLevel(nivel_consola)
    consola.setFormatter(
        colorlog.ColoredFormatter(
            "%(log_color)s%(asctime)s - %(levelname)s%(reset)s %(message)s",
            datefmt="%H:%M:%S",
            log_colors={
                "DEBUG": "cyan",
                "INFO": "green",
                "WARNING": "yellow",
                "ERROR": "red",
                "CRITICAL": "red,bg_white",
            },
        )
    )
    handlers: list[logging.Handler] = [consola]

    if log_file:
        ficheiro = logging.FileHandler(log_file, mode="a", encoding="utf-8")
        ficheiro.setLevel(logging.DEBUG)
        ficheiro.setFormatter(
            _PlainFormatter("%(asctime)s - %(name)s - %(levelname)s - %(message)s")
        )
        handlers.append(ficheiro)

    for handler in handlers:
        setattr(handler, _CLI_HANDLER_FLAG, True)
        _log.addHandler(handler)
    # O logger tem de deixar passar o nível mais detalhado que algum handler quer.
    _log.setLevel(logging.DEBUG if log_file else nivel_consola)


def _resumo(md: Metadados) -> str:
    """Formata a metainformação de um indicador como texto legível.

    Args:
        md (Metadados): Metainformação já lida.

    Returns:
        str: Nome, periodicidade, unidade e dimensões (com as primeiras
            categorias das dimensões não temporais).
    """
    linhas = [
        f"varcd: {md.varcd} | {md.nome}",
        f"periodicidade: {md.periodicidade} | {md.primeiro} a {md.ultimo} | unidade: {md.unidade}",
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
    """Converte os filtros de dimensão vindos do Fire para o formato do cliente.

    O Fire interpreta valores como literais Python, por isso um código como
    ``17`` chega como inteiro. O cliente espera códigos em texto.

    Args:
        dims (dict | None): Número da dimensão -> código ou lista de códigos.

    Returns:
        dict[int, str | list[str]] | None: Os mesmos filtros, com chaves inteiras
            e códigos em texto; None se ``dims`` for None.
    """
    if dims is None:
        return None
    return {
        int(num): [str(c) for c in cods]
        if isinstance(cods, (list, tuple))
        else str(cods)
        for num, cods in dims.items()
    }


def _texto_ou_none(valor: object) -> str | None:
    """Converte um argumento opcional do Fire em texto (None mantém-se None).

    Args:
        valor (object): Valor recebido da linha de comandos.

    Returns:
        str | None: ``str(valor)``, ou None.
    """
    return None if valor is None else str(valor)


class _Cli:
    """Fachada de linha de comandos sobre :class:`INEClient`, exposta pelo Fire.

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
        """Configura os registos e cria o cliente.

        Os testes substituem ``_ine`` por um cliente simulado.
        """
        _configure_logging(
            str(log_level), str(self._resolve_out(str(log_file))) if log_file else None
        )
        self._ine = INEClient(lang=str(lang))

    @staticmethod
    def _resolve_out(path: str) -> Path:
        """Encaminha um nome de ficheiro sem pasta para ``outputs/``.

        Args:
            path (str): Caminho indicado pelo utilizador.

        Returns:
            Path: O caminho onde escrever.
        """
        candidato = Path(path)
        if candidato.parent == Path():
            outputs = Path("outputs")
            outputs.mkdir(exist_ok=True)
            return outputs / candidato.name
        return candidato

    def metadados(self, varcd: str) -> str:
        """Mostra a metainformação de um indicador (dimensões e categorias).

        Args:
            varcd (str): Código do indicador (ex. 0011889).

        Returns:
            str: O resumo da metainformação.
        """
        return _resumo(self._ine.metadados(str(varcd)))

    def periodos(self, varcd: str) -> str:
        """Lista os períodos do indicador, por ordem cronológica.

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
        """Mostra o nome do indicador.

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
        """Obtém a série de um indicador; mostra-a ou escreve-a em CSV/JSON/Parquet.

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
        """Obtém a série de um indicador e escreve-a num ficheiro Parquet.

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
        """Atualiza um CSV de forma incremental (linhas novas e revistas).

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
        """Mostra a metainformação e, se pedido, uma amostra dos dados.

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
    """Escreve um DataFrame em CSV, JSON ou Parquet, conforme a extensão.

    Args:
        df (pd.DataFrame): Os dados a escrever.
        destino (Path): Ficheiro de saída (``.csv``, ``.json`` ou ``.parquet``).

    Returns:
        str: Linha de estado com o número de linhas e o caminho.

    Raises:
        ValueError: Se a extensão não for ``.csv``, ``.json`` nem ``.parquet``.
    """
    sufixo = destino.suffix.lower()
    if sufixo == ".csv":
        df.to_csv(destino, index=False)
    elif sufixo == ".json":
        df.to_json(destino, orient="records", date_format="iso", force_ascii=False)
    elif sufixo == ".parquet":
        df.to_parquet(destino, index=False)
    else:
        msg = (
            f"extensão não suportada: {destino.suffix!r} (use .csv, .json ou .parquet)"
        )
        raise ValueError(msg)
    # Em DEBUG: em INFO (o nível por omissão) repetiria a linha de estado abaixo.
    _log.debug("Escritas %d linhas em %s", len(df), destino)
    return f"Escritas {len(df)} linhas em {destino}"


# Um texto entre aspas (deixado como está) ou uma palavra numérica com zero à
# esquerda fora de aspas, como ``0101`` ou ``00``.
_ZERO_A_ESQUERDA = re.compile(
    r"""("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')|(?<![\w.])(0\d[\w.]*)"""
)


def _codigo_texto(valor: str) -> str:
    """Devolve um código tal como foi escrito, sem um par de aspas à volta.

    É a função de interpretação do Fire para ``varcd``. O interpretador do Fire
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


def _literal_com_codigos(valor: str) -> object:
    """Interpreta ``--dims`` como o Fire, mas guarda códigos com zero à esquerda.

    O Fire lê ``{3: [17, 20]}`` como um dicionário Python. Um código como
    ``0101`` (CAE, freguesia) não é um literal Python válido, por isso o Fire
    desistia do dicionário inteiro e passava o texto em bruto (``dims`` deixava de
    ser um dicionário); e ``00`` virava o inteiro ``0``. Aqui, cada palavra
    numérica com zero à esquerda fora de aspas passa a texto entre aspas antes de
    o Fire interpretar o valor: ``{2: 0101}`` dá ``{2: '0101'}``. O resto é lido
    como antes.

    Args:
        valor (str): O texto do argumento na linha de comandos.

    Returns:
        object: O valor interpretado (normalmente um dicionário).
    """
    from fire import parser  # Importado só aqui: a biblioteca não carrega o Fire.

    citado = _ZERO_A_ESQUERDA.sub(lambda m: m.group(1) or repr(m.group(2)), valor)
    return parser.DefaultParseValue(citado)


#: Parâmetros da CLI que levam códigos e a função do Fire que os interpreta.
#: O Fire lê cada argumento como literal Python quando pode; estas funções
#: garantem que os zeros à esquerda chegam ao cliente.
_PARAMETROS_CODIGO = {"varcd": _codigo_texto, "dims": _literal_com_codigos}


def _manter_codigos_em_texto() -> None:
    """Faz a CLI passar os códigos tal como foram escritos.

    Regista no Fire (``fire.decorators.SetParseFns``) a função de
    :data:`_PARAMETROS_CODIGO` para cada parâmetro de código, em todos os
    subcomandos que o têm. Vale para ``--dims X``, ``--dims=X`` e para a forma
    posicional, antes ou depois de outras opções. O Fire guarda isto no próprio
    método, por isso chamar outra vez não faz mal. :func:`main` chama-a; os testes
    que usam o Fire diretamente também.
    """
    import inspect  # Encontra os subcomandos que têm um parâmetro de código.

    from fire import decorators  # Importado só aqui: a biblioteca não carrega o Fire.

    for nome in dir(_Cli):
        comando = getattr(_Cli, nome)
        if nome.startswith("_") or not inspect.isfunction(comando):
            continue
        params = inspect.signature(comando).parameters
        if funcoes := {p: f for p, f in _PARAMETROS_CODIGO.items() if p in params}:
            decorators.SetParseFns(**funcoes)(comando)


def main(argv: list[str] | None = None) -> None:
    """Ponto de entrada do comando ``ine`` (CLI gerada pelo Fire).

    Args:
        argv (list[str] | None): Argumentos; se None, usa ``sys.argv[1:]``.
            Passar uma lista permite correr a CLI nos testes.

    Raises:
        SystemExit: Com código 1, depois de escrever uma mensagem curta, num erro
            esperado (resposta inválida, falha HTTP, extensão não suportada).
    """
    import fire

    args = list(sys.argv[1:] if argv is None else argv)
    # Compatibilidade: ``ine VARCD [--dados] ...`` (sem subcomando) -> inspecionar.
    if args and not args[0].startswith("-") and args[0] not in _COMANDOS:
        args.insert(0, "inspecionar")
    _manter_codigos_em_texto()
    try:
        fire.Fire(_Cli, command=args, name="ine")
    except (ValueError, requests.RequestException) as exc:
        # O traceback segue para o registo (visível com --log-level debug e sempre
        # escrito em --log-file); a consola mostra só a linha curta.
        _log.debug("Comando falhou", exc_info=True)
        sys.stderr.write(f"Erro: {exc}\n")
        raise SystemExit(1) from exc
