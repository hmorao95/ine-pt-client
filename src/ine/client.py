"""
This module provides a reusable Python client for the JSON indicator API of INE (Portugal).

Trata qualquer indicador do INE (não apenas as indústrias intensivas em
eletricidade deste paper): lê a metainformação, enumera os períodos, obtém os
dados por qualquer combinação de dimensões e devolve um DataFrame tidy com a
data já convertida e o valor numérico.

Dois pontos de acesso (documentados em https://www.ine.pt, «API de indicadores»):

* ``pindica.jsp``     (op=2) devolve os dados de um indicador (``varcd``);
* ``pindicaMeta.jsp`` devolve a metainformação (dimensões e categorias).

Particularidades da API que este cliente esconde:

* Sem ``Dim1``, ``pindica`` devolve apenas o último período. Para obter a série
  completa enumeram-se os códigos de período (da metainformação) e pedem-se em
  blocos, com ``Dim1`` separado por vírgula. Se a API só devolver um período por
  pedido, passa-se automaticamente a pedir período a período.
* Um indicador tem N dimensões. A dimensão 1 é sempre o tempo. A geografia vem
  nos campos ``geocod``/``geodsg``; as restantes em ``dim_N``/``dim_N_t``.
* O rótulo do período em ``Dados`` é textual («Janeiro de 2025»); a metainformação
  liga rótulo, código (``S3A202501``) e ``categ_ord`` (``20250101``), a fonte
  mais fiável para a data.
* As respostas são UTF-8 (força-se, porque nem sempre é anunciado).

Exemplo::

    from ine import INEClient

    ine = INEClient()
    md = ine.metadados("0011889")  # produção industrial
    print(md.nome, md.periodicidade)
    df = ine.obter("0011889", dims={3: ["17", "20"]}, inicio="2015-01-01")

Este módulo não guarda estado nem cache; a cache incremental fica a cargo de
quem o usa (ver ``ine_eii.py``).
"""

from __future__ import annotations  # For postponed evaluation of annotations

import dataclasses  # For copying the retry policy with new values
import json  # For decoding the API's JSON answers
import re  # For the patterns that pick the varcd out of catalogue links
import time  # For timing each request
from collections.abc import (
    Iterable,  # For taking the codes of a dimension from any collection
    Mapping,  # For the dimension filters
)
from pathlib import Path  # For the Parquet and CSV paths
from types import MappingProxyType  # For the read-only per-host rate limit table
from typing import (
    TYPE_CHECKING,  # For imports needed only by the type checker
    Any,  # For loose JSON and keyword argument types
    Literal,  # For the as_polars overload flags
    overload,  # For the pandas and polars signatures of obter
    override,  # For marking the BaseClient hooks
)

import pandas as pd  # For the data frames returned
from wrapkit.client import BaseClient  # For the shared HTTP client base
from wrapkit.http import RateLimit, RetryPolicy  # For the rate limits and retry rules
from wrapkit.io import write_frame  # For writing the Parquet file
from wrapkit.log import package_logger  # For the package's logger

from ine.incremental import (
    _atualizar_csv,  # For the CSV update on wrapkit's update_frame
    _colunas_chave,  # For the columns that identify a row
    _corrigir_datas_acumuladas,  # For dating old cumulative rows in a CSV
    _datas_acumuladas_erradas,  # For spotting cumulative rows dated 1 January
    _ler_existente,  # For reading the earlier extraction
    _recusar_tidy_acumulado_antigo,  # For refusing a tidy file that lost months
    _selecionar_novas,  # For picking the new and revised rows
)
from ine.models import Categoria, Dimensao, Metadados  # For the metadata data classes
from ine.parsing import to_number  # For converting values to numbers
from ine.periods import (
    _e_acumulado,  # For recognising cumulative periods
    _fim_do_periodo,  # For the last day of the end limit
    _inicio_do_periodo,  # For the first day of the start limit
    parse_periodo,  # For turning period keys into dates
)
from ine.tidy import _formato_tidy, _para_polars  # For the tidy and polars outputs

if TYPE_CHECKING:
    from collections.abc import (
        Iterator,  # For the generators of blocks and rows
        Sequence,  # For the period lists cut into blocks
    )
    from datetime import date  # For date limits in annotations

    import polars as pl  # For the polars return type
    import requests  # For the session type in annotations

# Logger do pacote. Como biblioteca, só emite registos; o NullHandler mantém-nos
# silenciosos até uma aplicação (ou a CLI, ver ``ine.cli._configure_logging``)
# lhe ligar um handler, ex. ``logging.getLogger("ine").setLevel("DEBUG")``.
# DEBUG: cada pedido, o estado HTTP e o tempo, cada bloco e cada pausa; INFO: um
# resumo por série obtida. A API é pública: não há chave a esconder.
logger = package_logger("ine")

# --------------------------------------------------------------------------- #
# Constantes
# --------------------------------------------------------------------------- #

BASE_URL = "https://www.ine.pt/ine/json_indicador/pindica.jsp"
META_URL = "https://www.ine.pt/ine/json_indicador/pindicaMeta.jsp"
DEFAULT_LANG = "PT"

# Catálogo nacional de dados abertos (API udata). O INE publica aí cada indicador
# como conjunto de dados, com o varcd nos URLs dos recursos; é a pesquisa por
# texto que a API do INE não tem. Ver ``INEClient.procurar``.
CATALOGO_URL = "https://dados.gov.pt/api/1/datasets/"

# Limites de pedidos, um por servidor. O INE publica 15 a 20 pedidos por segundo
# por IP, responde 429 acima disso e pode bloquear o IP; o cliente usa o valor
# mais baixo. O dados.gov.pt não publica limite: o cliente fica-se por 1 por
# segundo. Nenhum cliente pode ir mais depressa (ver ``INEClient``).
LIMITE_INE = RateLimit(
    requests_per_second=15,
    source=(
        "https://www.ine.pt/xportal/xmain?xpid=INE&xpgid=ine_api_db"
        "&INST=779839468&xlang=en (lido 2026-12-05)"
    ),
)
LIMITE_CATALOGO = RateLimit(
    requests_per_second=1,
    source="dados.gov.pt: sem limite publicado; valor por omissão do cliente",
)
# Identificador da organização «Instituto Nacional de Estatística» no catálogo.
CATALOGO_ORG_INE = "5ae97fa2c8d8c915d5faa3c0"
# Colunas devolvidas por ``procurar``.
_COLUNAS_PROCURA = ["varcd", "nome", "fonte", "ultimo_periodo", "atualizado", "url"]
_VARCD_URL_RE = re.compile(r"varcd=(\d+)")  # pindica.jsp?...&varcd=0011991
_VARCD_METAX_RE = re.compile(r"/metax/(\d+)")  # https://www.ine.pt/xurl/metax/0011991

# Campos de cada registo de dados que não são dimensões (tratados à parte).
_CAMPOS_NAO_DIM = {"valor", "ind_string", "sinal_conv", "sinal_conv_desc"}


def _blocos[T](seq: Sequence[T], n: int) -> Iterator[list[T]]:
    """
    This function splits a sequence into consecutive blocks of size ``n``.

    Args:
        seq: Sequência a dividir.
        n: Número máximo de elementos por bloco.

    Yields:
        list: Sublistas com até ``n`` elementos, por ordem.
    """
    for i in range(0, len(seq), n):
        yield list(seq[i : i + n])


# --------------------------------------------------------------------------- #
# Cliente
# --------------------------------------------------------------------------- #


class INEClient(BaseClient):
    """
    This class is an HTTP client for INE's JSON indicator API.

    Reutilizável entre indicadores e projetos. Não guarda cache; mantém apenas
    uma sessão HTTP com retentativas. A sessão, o User-Agent, os tempos de
    espera, as retentativas e os limitadores vêm de
    :class:`wrapkit.client.BaseClient`.

    Args:
        lang: Idioma das respostas ('PT' ou 'EN').
        timeout: Par (ligação, leitura) em segundos.
        pausa: Segundos entre pedidos no modo rápido (vários períodos por pedido).
        pausa_lento: Segundos entre pedidos no modo lento (período a período).
        tam_bloco: Períodos por pedido (Dim1 separados por vírgula).
        tentativas: Número de retentativas em erros transitórios (429, 5xx).
        backoff: Primeira espera, em segundos, entre retentativas; duplica a
            cada nova tentativa. Um ``Retry-After`` do servidor manda.
        session: Sessão ``requests`` a reutilizar; se None, cria uma.
        intervalo_min: Mínimo de segundos entre o início de dois pedidos ao INE
            (dados e metainformação). Protege a API de ciclos rápidos, por
            exemplo ``titulo`` sobre muitos códigos. Pode ser maior, nunca
            menor do que o limite do INE (``LIMITE_INE``, 1/15 s); ``0`` ou
            ``None`` usam esse limite e já não desligam o espaçamento. O
            catálogo (dados.gov.pt) espera pelo menos 1 s (``LIMITE_CATALOGO``),
            ou ``intervalo_min`` se for maior. Todos os clientes do mesmo
            processo partilham o orçamento de cada servidor.

    Attributes:
        retry: As regras de retentativa de cada pedido; pode ser substituído.

    Raises:
        RateLimitError: Se ``intervalo_min`` pedir mais pedidos por segundo do
            que o limite do INE permite.
    """

    distribution = "ine-pt-client"
    project_url = "https://github.com/hmorao95/ine-pt-client"
    default_timeout = 120.0
    # O limite do INE, com o servidor como chave: todos os clientes do processo
    # partilham o mesmo orçamento. O catálogo tem o seu (rate_limits).
    rate_limit = LIMITE_INE
    throttle_key = "www.ine.pt"
    # Os pedidos ao dados.gov.pt (o catálogo), escolhidos pelo endereço, têm o
    # orçamento do servidor, com a chave ``dados.gov.pt`` (o nome do servidor).
    # Só herdam o intervalo_min quando este é mais lento do que o limite.
    rate_limits = MappingProxyType({"https://dados.gov.pt/": LIMITE_CATALOGO})
    # Retenta 429 e 5xx com espera exponencial; cada tentativa passa pelo
    # limitador e um Retry-After do servidor é cumprido por inteiro.
    retry_policy = RetryPolicy(statuses=frozenset({429, 500, 502, 503, 504}))
    logger = logger

    # Parâmetros HTTP independentes, todos com valor por omissão.
    # ruff: ignore[too-many-parameters, too-many-positional-parameters]
    def __init__(
        self,
        lang: str = DEFAULT_LANG,
        timeout: tuple[float, float] = (20, 120),
        pausa: float = 0.7,
        pausa_lento: float = 1.5,
        tam_bloco: int = 36,
        tentativas: int = 4,
        backoff: float = 2.0,
        session: requests.Session | None = None,
        *,
        intervalo_min: float | None = 0.5,
    ) -> None:
        """This method stores the settings and creates (or reuses) the HTTP session."""
        self.lang = lang
        self.pausa = pausa
        self.pausa_lento = pausa_lento
        self.tam_bloco = tam_bloco
        self.intervalo_min = intervalo_min
        # Lidos por _retry_policy enquanto a classe base se configura.
        self._tentativas = tentativas
        self._backoff = backoff
        # Um intervalo mais rápido do que o limite levanta RateLimitError aqui.
        por_segundo = 1.0 / intervalo_min if intervalo_min else None
        ligacao, leitura = timeout if isinstance(timeout, tuple) else (None, timeout)
        super().__init__(
            timeout=leitura,
            connect_timeout=ligacao,
            session=session,
            requests_per_second=por_segundo,
        )
        self.retry: RetryPolicy = self._policy
        # Modo de pedido detetado no primeiro bloco de cada série (ver _pedir_blocos).
        self._modo_multi: bool | None = None

    @property
    def timeout(self) -> float:
        """
        This method returns the seconds to wait for the answer (read).

        A ligação tem :attr:`connect_timeout`. Pode atribuir-se um par
        (ligação, leitura), que passa a valer para os dois, ou um número,
        que vale para ambos (e deixa ``connect_timeout`` a ``None``).

        Returns:
            float: O tempo de leitura.
        """
        return self._leitura

    @timeout.setter
    def timeout(self, valor: float | tuple[float, float]) -> None:
        """
        This method changes the timeouts of the next requests.

        Args:
            valor: Um par (ligação, leitura) ou um número para ambos.
        """
        if isinstance(valor, tuple):
            self.connect_timeout, self._leitura = valor
        else:
            self.connect_timeout, self._leitura = None, valor

    @override
    def _retry_policy(self) -> RetryPolicy:
        """
        This method returns the retry rules with ``tentativas`` and ``backoff``.

        Returns:
            RetryPolicy: :attr:`retry_policy` com o número de retentativas e
            a primeira espera deste cliente.
        """
        return dataclasses.replace(
            self.retry_policy, max_retries=self._tentativas, backoff=self._backoff
        )

    @override
    def _repr_fields(self) -> dict[str, object]:
        """
        This method returns what ``repr`` shows: the language and the timeouts.

        Returns:
            dict[str, object]: ``lang``, ``timeout`` e ``connect_timeout``.
        """
        return {"lang": self.lang, **super()._repr_fields()}

    @override
    def _check(self, resp: requests.Response, label: str) -> None:
        """
        This method checks nothing: the status is left to :meth:`_get`.

        :meth:`_get` regista primeiro o estado e o tempo da resposta e só
        depois levanta o erro HTTP.

        Args:
            resp: A resposta.
            label: O endpoint.
        """
        del resp, label

    # -- HTTP ------------------------------------------------------------- #

    def _get(self, url: str, params: dict[str, Any]) -> str:
        # O erro HTTP vem de `raise_for_status`, não de um `raise` explícito.
        # ruff: ignore[extraneous-docstring-exception]
        """
        This method sends a GET and returns the answer's text, forcing UTF-8.

        Args:
            url: Endpoint da API.
            params: Parâmetros do pedido.

        Returns:
            str: Corpo da resposta em UTF-8.

        Raises:
            requests.HTTPError: Se o servidor devolver um estado de erro.
        """
        # O endpoint (último segmento não vazio do URL) nomeia o pedido nos
        # registos; a classe base regista o GET com os parâmetros.
        endpoint = url.rstrip("/").rsplit("/", 1)[-1]
        inicio = time.monotonic()
        # Cada tentativa (também as retentativas) espera pelo limitador do
        # servidor; a API nem sempre anuncia a codificação, e a classe base
        # força UTF-8 para preservar acentos.
        resp = self._send(
            "GET", url, params=params, label=endpoint, retry_policy=self.retry
        )
        logger.debug(
            "HTTP %s de %s em %.2fs",
            resp.status_code,
            endpoint,
            time.monotonic() - inicio,
        )
        resp.raise_for_status()
        return resp.text

    @staticmethod
    def _pausar(segundos: float) -> None:
        """
        This method sleeps between requests, so as not to overload the API, and logs the pause.

        Args:
            segundos: Duração da pausa; zero ou menos não dorme.
        """
        if segundos > 0:
            logger.debug("Pausa de %.1fs entre pedidos", segundos)
            time.sleep(segundos)

    # -- Metainformação --------------------------------------------------- #

    def metadados(self, varcd: str, lang: str | None = None) -> Metadados:
        # O ValueError vem de `_node`, não de um `raise` explícito aqui.
        # ruff: ignore[extraneous-docstring-exception]
        """
        This method reads and structures an indicator's metadata.

        Args:
            varcd: Código do indicador (``varcd`` do INE).
            lang: Idioma; se None, usa o do cliente.

        Returns:
            Metadados: Dimensões (com categorias) e atributos do indicador.

        Raises:
            ValueError: Se a resposta não contiver metainformação utilizável,
                ou se o INE responder com um erro (ex. o código do indicador
                não existe); a mensagem traz o texto do INE.
        """
        lang = lang or self.lang
        node = self._node(self._get(META_URL, {"varcd": varcd, "lang": lang}))
        dims_raw = node.get("Dimensoes", {}) or {}

        # Descricao_Dim: nome de cada dimensão, por número.
        nomes: dict[int, str] = {}
        for d in _como_lista(dims_raw.get("Descricao_Dim")):
            if isinstance(d, dict) and d.get("dim_num") is not None:
                nomes[int(d["dim_num"])] = d.get("abrv") or d.get("descricao") or ""

        # Categoria_Dim: dicionário {Dim_NumX_...: [registo]} agrupado por dim_num.
        por_dim: dict[int, list[Categoria]] = {}
        for bloco in _como_lista(dims_raw.get("Categoria_Dim")):
            if not isinstance(bloco, dict):
                continue
            for valor in bloco.values():
                rec = valor[0] if isinstance(valor, list) and valor else valor
                if not isinstance(rec, dict) or rec.get("dim_num") is None:
                    continue
                num = int(rec["dim_num"])
                cat = Categoria(
                    dim_num=num,
                    # O código dos filtros e dos dados é o cat_id; o categ_cod
                    # difere em poucas categorias (INTRA_UE27_2007) e o INE
                    # recusa-o num filtro.
                    codigo=str(rec.get("cat_id") or rec.get("categ_cod") or ""),
                    descricao=str(rec.get("categ_dsg") or ""),
                    ordem=(
                        str(rec["categ_ord"])
                        if rec.get("categ_ord") is not None
                        else None
                    ),
                    nivel=(
                        str(rec["categ_nivel"])
                        if rec.get("categ_nivel") is not None
                        else None
                    ),
                )
                por_dim.setdefault(num, []).append(cat)

        # A dimensão 1 (tempo) ordena-se cronologicamente por categ_ord.
        dimensoes = []
        for num in sorted(set(nomes) | set(por_dim)):
            cats = por_dim.get(num, [])
            if num == 1:
                cats = sorted(cats, key=lambda c: c.ordem or c.codigo)
            dimensoes.append(
                Dimensao(num=num, descricao=nomes.get(num, ""), categorias=cats)
            )

        return Metadados(
            varcd=str(node.get("IndicadorCod") or varcd),
            nome=str(node.get("IndicadorNome") or node.get("IndicadorDsg") or ""),
            periodicidade=node.get("Periodic"),
            primeiro=node.get("PrimeiroPeriodo"),
            ultimo=node.get("UltimoPeriodo"),
            unidade=node.get("UnidadeMedida"),
            potencia10=node.get("Potencia10"),
            decimais=node.get("PrecisaoDecimal"),
            atualizado=node.get("DataUltimaAtualizacao"),
            dimensoes=dimensoes,
            lang=lang,
        )

    def periodos(
        self, varcd: str, metadados: Metadados | None = None
    ) -> list[Categoria]:
        # O ValueError vem de `metadados`, não de um `raise` explícito aqui.
        # ruff: ignore[extraneous-docstring-exception]
        """
        This method returns the categories of the time dimension, in chronological order.

        Args:
            varcd: Código do indicador.
            metadados: Metainformação já lida (evita novo pedido); opcional.

        Returns:
            list[Categoria]: Períodos ordenados; vazio se não houver dimensão
                temporal.

        Raises:
            ValueError: Se o INE responder com um erro (ex. código inexistente).
        """
        md = metadados or self.metadados(varcd)
        dim = md.dim_tempo
        return list(dim.categorias) if dim else []

    def titulo(self, varcd: str) -> str:
        # O ValueError vem de `metadados`, não de um `raise` explícito aqui.
        # ruff: ignore[extraneous-docstring-exception]
        """
        This method returns the indicator's name (a shortcut over ``metadados``).

        Args:
            varcd: Código do indicador.

        Returns:
            str: O nome do indicador.

        Raises:
            ValueError: Se o INE responder com um erro (ex. código inexistente).
        """
        return self.metadados(varcd).nome

    # -- Pesquisa --------------------------------------------------------- #

    def procurar(
        self, termo: str, max_resultados: int = 20, tam_pagina: int = 50
    ) -> pd.DataFrame:
        """
        This method searches INE indicators by text and returns their codes.

        A API do INE só aceita códigos (``varcd``) e não tem pesquisa. O INE
        publica, porém, cada indicador como conjunto de dados no catálogo
        nacional de dados abertos (dados.gov.pt), com o ``varcd`` nos URLs dos
        recursos. Esta função pesquisa esse catálogo, só entre os conjuntos do
        INE, por isso não faz nenhum pedido ao INE: é a forma de encontrar um
        código sem percorrer códigos um a um.

        Args:
            termo: Texto a procurar, ex. «preços na produção industrial base 2021».
            max_resultados: Número máximo de indicadores a devolver.
            tam_pagina: Conjuntos pedidos por página ao catálogo.

        Returns:
            pd.DataFrame: Um indicador por linha, pela ordem de relevância do
                catálogo, com as colunas ``varcd``, ``nome`` (o nome completo
                no INE, com a desagregação e a periodicidade), ``fonte``
                (operação estatística), ``ultimo_periodo`` (código do último
                período publicado), ``atualizado`` (data da última atualização
                no INE) e ``url`` (página no catálogo). Vazio, com estas
                colunas, se nada for encontrado.

        Raises:
            ValueError: Se a resposta do catálogo não tiver o formato esperado.
        """
        linhas: dict[str, dict[str, str]] = {}
        pagina = 1
        while len(linhas) < max_resultados:
            texto = self._get(
                CATALOGO_URL,
                {
                    "q": str(termo),
                    "organization": CATALOGO_ORG_INE,
                    "page_size": tam_pagina,
                    "page": pagina,
                },
            )
            try:
                resposta = json.loads(texto)
            except json.JSONDecodeError as exc:
                msg = f"Resposta do catálogo dados.gov.pt não é JSON: {texto[:200]!r}"
                raise ValueError(msg) from exc
            if not isinstance(resposta, dict) or not isinstance(
                resposta.get("data"), list
            ):
                msg = "Resposta do catálogo dados.gov.pt sem a lista «data»."
                # Uma resposta malformada é ValueError, como em todo o pacote.
                raise ValueError(msg)  # ruff: ignore[type-check-without-type-error]
            for conjunto in resposta["data"]:
                linha = _linha_catalogo(conjunto)
                # O mesmo indicador pode surgir em mais do que um conjunto.
                if linha is not None and linha["varcd"] not in linhas:
                    linhas[linha["varcd"]] = linha
            if not resposta["data"] or not resposta.get("next_page"):
                break
            pagina += 1
        df = pd.DataFrame(
            list(linhas.values())[:max_resultados], columns=_COLUNAS_PROCURA
        )
        logger.info("%d indicadores encontrados para %r", len(df), termo)
        return df

    # -- Dados ------------------------------------------------------------ #

    def obter_bruto(
        self, varcd: str, lang: str | None = None, **filtros: str
    ) -> dict[str, Any]:
        # O ValueError vem de `_node`, não de um `raise` explícito aqui.
        # ruff: ignore[extraneous-docstring-exception]
        """
        This method makes a single data request and returns the decoded JSON.

        Args:
            varcd: Código do indicador.
            lang: Idioma; se None, usa o do cliente.
            **filtros: Filtros de dimensão, ex. ``Dim1='S3A202501'``,
                ``Dim3='17,20'``.

        Returns:
            dict: Nó de dados (com chaves ``Dados``, ``IndicadorDsg``, ...).

        Raises:
            ValueError: Se o INE responder com um erro (``Sucesso``/``Falso``,
                ex. um código inválido); a mensagem traz o texto do INE.
        """
        params = {"op": 2, "varcd": varcd, "lang": lang or self.lang, **filtros}
        return self._node(self._get(BASE_URL, params))

    # Os overloads só afinam o tipo devolvido conforme ``as_polars``.
    @overload
    def obter(
        self,
        varcd: str,
        *,
        dims: Mapping[int, str | Iterable[str]] | None = ...,
        inicio: str | date | None = ...,
        fim: str | date | None = ...,
        metadados: Metadados | None = ...,
        lang: str | None = ...,
        tam_bloco: int | None = ...,
        tidy: bool = ...,
        as_polars: Literal[False] = ...,
    ) -> pd.DataFrame: ...

    @overload
    def obter(
        self,
        varcd: str,
        *,
        dims: Mapping[int, str | Iterable[str]] | None = ...,
        inicio: str | date | None = ...,
        fim: str | date | None = ...,
        metadados: Metadados | None = ...,
        lang: str | None = ...,
        tam_bloco: int | None = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    # Todos os argumentos depois de varcd são keyword-only e opcionais.
    # ruff: ignore[too-many-parameters]
    def obter(
        self,
        varcd: str,
        *,
        dims: Mapping[int, str | Iterable[str]] | None = None,
        inicio: str | date | None = None,
        fim: str | date | None = None,
        metadados: Metadados | None = None,
        lang: str | None = None,
        tam_bloco: int | None = None,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        # Os ValueError vêm de `_validar_dims` e `_node`, não de um `raise` aqui.
        # ruff: ignore[extraneous-docstring-exception]
        """
        This method fetches an indicator's series as a tidy DataFrame.

        Enumera os períodos da metainformação (a menos que ``dims[1]`` os fixe),
        recorta a janela ``[inicio, fim]`` e pede os dados em blocos. Mantém
        constantes os filtros das outras dimensões.

        Com ``tidy=True`` devolve o formato comum a todos os wrappers do autor
        (colunas em inglês, para se poderem juntar): ``date`` (início do
        período, ``datetime64[ns]`` sem fuso), as dimensões ``indicator``
        (o ``varcd``), ``geo`` (o ``geocod``, se existir) e ``dim_N`` (os
        códigos das restantes dimensões, em texto), ``value`` (``float64``) e
        ``unit`` (a unidade de medida da metainformação com a potência de dez
        dos valores, como ``Euro (€) x 10^6``; ``<NA>`` se não houver). Os
        valores vêm como o INE os publica, sem os multiplicar pela potência.
        Os rótulos e os sinais de convenção ficam de fora; as linhas vêm
        ordenadas pelas dimensões e depois pela data.

        Um período mensal acumulado («Janeiro a Março de 2025») conta pelo seu
        último mês (2025-03-01) em ``periodo``, em ``date`` e nos limites
        ``inicio`` e ``fim``; no formato tidy, a unidade termina em
        ``acumulado desde janeiro`` (``year to date`` com ``lang="EN"``).

        Args:
            varcd: Código do indicador.
            dims: Filtros por dimensão: número da dimensão -> código ou lista de
                códigos (também tuplo, conjunto, Series ou Index do pandas,
                array do numpy ou outro iterável; um conjunto vai ordenado).
                A dimensão 1 (tempo), se dada, fixa os períodos a obter;
                as restantes filtram o pedido no servidor. Se None, obtém tudo.
            inicio: Data mínima (inclusive) para recortar os períodos; um ano,
                trimestre ou mês conta desde o primeiro dia (``2005`` ->
                2005-01-01); opcional.
            fim: Data máxima (inclusive); um ano, trimestre ou mês cobre o
                período inteiro, até ao último dia (``2005`` -> 2005-12-31,
                ``2005-06`` -> 2005-06-30); opcional.
            metadados: Metainformação já lida; opcional (evita novo pedido).
                Só se usa se tiver sido lida no idioma do pedido (os rótulos
                dos períodos ligam-se por texto); noutro idioma relê-se.
            lang: Idioma; se None, usa o do cliente.
            tam_bloco: Períodos por pedido; se None, usa o do cliente.
            tidy: Se True, devolve o formato comum ``date``, dimensões,
                ``value``, ``unit`` (ver acima). Por omissão, o formato de sempre.
            as_polars: Se True, devolve um ``polars.DataFrame`` (requer o extra
                ``polars``); combina com ``tidy``.

        Returns:
            pd.DataFrame | pl.DataFrame: Uma linha por período e combinação de
                dimensões, com colunas ``varcd``, ``indicador``, ``periodo_cod``,
                ``periodo`` (Timestamp), ``periodo_label``, os campos de dimensão
                originais (``geocod``/``geodsg``, ``dim_N``/``dim_N_t``),
                ``sinal_conv`` (se existir) e ``valor`` (numérico); ou o formato
                tidy acima. Vazio se o pedido for válido mas não houver dados.

        Raises:
            ValueError: Se uma dimensão de ``dims`` não tiver códigos, ou
                se o INE responder com um erro (ex. um código de indicador,
                de período ou de categoria inválido); a mensagem traz o texto
                do INE.
        """
        df = self._obter_pandas(
            varcd,
            dims=dims,
            inicio=inicio,
            fim=fim,
            metadados=metadados,
            lang=lang,
            tam_bloco=tam_bloco,
            tidy=tidy,
        )
        return _para_polars(df) if as_polars else df

    # Os mesmos argumentos de ``obter``, sem ``as_polars``.
    # ruff: ignore[too-many-parameters]
    def _obter_pandas(
        self,
        varcd: str,
        *,
        dims: Mapping[int, str | Iterable[str]] | None = None,
        inicio: str | date | None = None,
        fim: str | date | None = None,
        metadados: Metadados | None = None,
        lang: str | None = None,
        tam_bloco: int | None = None,
        tidy: bool = False,
    ) -> pd.DataFrame:
        """
        This method implements :meth:`obter` in pandas (see the arguments there).

        Returns:
            pd.DataFrame: A série, no formato de sempre ou no tidy.
        """
        lang = lang or self.lang
        tam_bloco = tam_bloco or self.tam_bloco
        dims = _validar_dims(dims)
        # Lidos antes de qualquer pedido, para que uma data ambígua falhe já.
        primeiro = None if inicio is None else _inicio_do_periodo(inicio)
        ultimo = None if fim is None else _fim_do_periodo(fim)
        md = self._metadados_no_idioma(varcd, metadados, lang)

        # Filtros das dimensões não temporais aplicam-se a todos os pedidos.
        filtros_fixos = {
            f"Dim{num}": _juntar(cods) for num, cods in dims.items() if num != 1
        }

        # Períodos a obter: os dados por dims[1], ou todos os da metainformação.
        cats = md.dim_tempo.categorias if md.dim_tempo else []
        ord_por_cod = {c.codigo: c.ordem for c in cats}
        rotulo_por_cod = {c.codigo: c.descricao for c in cats}
        if 1 in dims:
            periodos = [str(c) for c in _como_lista(dims[1])]
        else:
            periodos = [c.codigo for c in cats]
            if primeiro is not None:
                periodos = [c.codigo for c in cats if c.data >= primeiro]
            if ultimo is not None:
                periodos = [
                    p
                    for p in periodos
                    if parse_periodo(p, ord_por_cod.get(p)) <= ultimo
                ]

        if not periodos:
            logger.warning("varcd=%s: sem períodos para obter.", varcd)
            vazio = pd.DataFrame()
            return _formato_tidy(vazio, md.unidade_valores) if tidy else vazio

        frames: list[pd.DataFrame] = []
        pedidos = 0
        for i, bloco in enumerate(_blocos(periodos, tam_bloco)):
            logger.debug(
                "varcd=%s: bloco %d, %d período(s) (%s a %s)",
                varcd,
                i + 1,
                len(bloco),
                bloco[0],
                bloco[-1],
            )
            for node in self._pedir_blocos(
                varcd, lang, bloco, filtros_fixos, i, rotulo_por_cod
            ):
                pedidos += 1
                frames.append(self._tidy(node, md))

        # Um pedido sem dados dá um DataFrame sem colunas (nem «periodo»):
        # sem nenhum com linhas, o resultado é vazio (e não KeyError adiante).
        frames = [f for f in frames if not f.empty]
        df = pd.DataFrame()
        if frames:
            df = pd.concat(frames, ignore_index=True)
            # Recorta a janela também no resultado (o modo dims[1] não a aplicou).
            if primeiro is not None:
                df = df[df["periodo"] >= primeiro]
            if ultimo is not None:
                df = df[df["periodo"] <= ultimo]
            df = df.reset_index(drop=True)
        logger.info(
            "varcd=%s: obtidas %d linhas (%d período(s)) em %d pedido(s)",
            varcd,
            len(df),
            len(periodos),
            pedidos,
        )
        return _formato_tidy(df, md.unidade_valores) if tidy else df

    def _metadados_no_idioma(
        self, varcd: str, metadados: Metadados | None, lang: str
    ) -> Metadados:
        """
        This method returns the metadata in the data's language, reading it again if needed.

        Os rótulos dos períodos em ``Dados`` ('Janeiro de 2005' / 'January
        2005') ligam-se aos da metainformação por texto: a passada só serve se
        tiver sido lida no mesmo idioma (ou se o idioma for desconhecido).
        Noutro idioma as datas colapsavam todas em 1 de janeiro.

        Args:
            varcd: Código do indicador.
            metadados: Metainformação passada a ``obter``, ou None.
            lang: Idioma dos pedidos de dados.

        Returns:
            Metadados: ``metadados``, se servir; senão, a lida em ``lang``.
        """
        if metadados is not None and _mesmo_idioma(metadados.lang, lang):
            return metadados
        if metadados is not None:
            logger.debug(
                "varcd=%s: metainformação em %s, dados em %s: relê-se",
                varcd,
                metadados.lang,
                lang,
            )
        return self.metadados(varcd, lang=lang)

    def _pedir_blocos(
        self,
        varcd: str,
        lang: str,
        bloco: list[str],
        filtros_fixos: dict[str, str],
        indice_bloco: int,
        rotulo_por_cod: Mapping[str, str],
    ) -> Iterator[dict[str, Any]]:
        """
        This method requests a block of periods, adapting to the mode the API accepts.

        No primeiro bloco deteta se a API devolve vários períodos por pedido
        (Dim1 por vírgula). Se não, passa a pedir período a período. O modo
        detetado guarda-se em ``self._modo_multi`` durante a chamada a ``obter``.
        Um bloco de teste sem dados não decide o modo: os seus períodos pedem-se
        um a um (nenhum fica por pedir) e o bloco seguinte volta a testar.

        Args:
            varcd: Código do indicador.
            lang: Idioma dos pedidos.
            bloco: Códigos dos períodos do bloco.
            filtros_fixos: Filtros das outras dimensões (``Dim2``, ...).
            indice_bloco: Posição do bloco na série (0 = o primeiro).
            rotulo_por_cod: Rótulo de cada período na metainformação, para
                saber que período veio no pedido de teste.

        Yields:
            dict: Nós de dados de cada pedido feito para o bloco.
        """
        # Reinicia a deteção no primeiro bloco de cada série.
        if indice_bloco == 0:
            self._modo_multi = None

        if self._modo_multi is None:
            node = self.obter_bruto(
                varcd, lang=lang, Dim1=_juntar(bloco), **filtros_fixos
            )
            recebidos = set(node.get("Dados") or {})
            primeiro = rotulo_por_cod.get(bloco[0])
            # Sem suporte a vários períodos a API só devolve o primeiro pedido.
            # Um único período que não seja esse (ex. só o último tem dados)
            # mostra que a lista foi lida; pedir os restantes um a um duplicaria
            # as linhas desse período. (Uma resposta de erro do INE já levantou
            # ValueError em obter_bruto: não chega aqui.)
            multi = len(recebidos) > 1 or (
                len(recebidos) == 1
                and primeiro is not None
                and primeiro not in recebidos
            )
            if recebidos:
                self._modo_multi = multi
                logger.info(
                    "     vários períodos por pedido: %s",
                    "sim" if multi else "não (mais lento)",
                )
            else:
                # Um bloco válido sem dados nada diz do modo: volta-se a testar
                # no bloco seguinte, em vez de passar a série toda ao modo lento.
                logger.debug("     bloco sem dados: modo por decidir")
            yield node
            self._pausar(self.pausa if multi else self.pausa_lento)
            if multi:
                return
            # Pede-se um a um cada período que o teste não trouxe, sem saltar
            # nenhum (incluindo o primeiro, se não veio).
            for cod in _por_pedir(bloco, recebidos, rotulo_por_cod):
                yield self.obter_bruto(varcd, lang=lang, Dim1=cod, **filtros_fixos)
                self._pausar(self.pausa_lento)
            return

        if self._modo_multi:
            yield self.obter_bruto(
                varcd, lang=lang, Dim1=_juntar(bloco), **filtros_fixos
            )
            self._pausar(self.pausa)
        else:
            for cod in bloco:
                yield self.obter_bruto(varcd, lang=lang, Dim1=cod, **filtros_fixos)
                self._pausar(self.pausa_lento)

    # -- Ficheiros e atualização incremental ------------------------------ #

    def to_parquet(self, path: str | Path, varcd: str, **kwargs: Any) -> Path:
        """
        This method fetches an indicator's series and writes it to a Parquet file.

        Args:
            path: Ficheiro ``.parquet`` de destino.
            varcd: Código do indicador.
            **kwargs: Passados tal e qual a :meth:`obter` (``dims``, ``inicio``,
                ``fim``, ``tidy``, ...).

        Returns:
            Path: O caminho escrito.
        """
        df = self._obter_pandas(varcd, **kwargs)
        destino = write_frame(df, path, "parquet")
        logger.info("Escritas %d linhas em %s", len(df), destino)
        return destino

    def new_observations(
        self,
        existing: pd.DataFrame | str | Path,
        varcd: str,
        *,
        include_revisions: bool = True,
        **kwargs: Any,
    ) -> pd.DataFrame:
        """
        This method fetches only the observations missing from an earlier extraction.

        Dado o que já foi obtido (um DataFrame ou o caminho de um CSV escrito
        por :meth:`obter`/:meth:`update_csv`), obtém a série atual e devolve só as
        linhas que faltam: períodos novos e combinações de dimensões nunca
        obtidas. Com ``include_revisions`` (por omissão) devolve também as
        linhas cujo valor (ou sinal de convenção) o INE entretanto reviu. É a
        peça sem ficheiro por detrás de :meth:`update_csv`, e recusa como ela
        uma extração tidy de um indicador acumulado feita pela versão 0.8.0 ou
        anterior.

        Args:
            existing: A extração anterior (DataFrame) ou o caminho de um CSV.
            varcd: Código do indicador.
            include_revisions: Se True, inclui também os valores revistos.
            **kwargs: Passados a :meth:`obter` (``dims``, ``inicio``, ``fim``,
                ``tidy``, ...). Use o mesmo formato (``tidy`` ou não) da
                extração anterior.

        Returns:
            pd.DataFrame: Só as linhas novas (e, se pedido, revistas); vazio se
                a extração já estiver atualizada ou se o pedido não trouxer
                dados.
        """
        fresco = self._obter_pandas(varcd, **kwargs)
        if fresco.empty:
            # Nada obtido (ex. uma janela ainda sem períodos publicados): não
            # há linhas novas, e sem colunas não haveria chave para comparar.
            logger.info("varcd=%s: o pedido não trouxe dados", varcd)
            return fresco
        chave = _colunas_chave(fresco)
        anterior = _ler_existente(existing, fresco, chave)
        _recusar_tidy_acumulado_antigo(anterior, fresco, existing)
        if _datas_acumuladas_erradas(anterior).any():
            logger.warning(
                "varcd=%s: a extração anterior tem períodos acumulados com a data "
                "1 de janeiro (versão 0.8.0 ou anterior) e as linhas novas têm a "
                "do último mês; obtenha-a de novo antes de as juntar",
                varcd,
            )
        novas = _selecionar_novas(
            fresco, anterior, chave, include_revisions=include_revisions
        )
        logger.info(
            "varcd=%s: %d linhas novas/revistas face à extração anterior",
            varcd,
            len(novas),
        )
        return novas

    def update_csv(self, path: str | Path, varcd: str, **kwargs: Any) -> pd.DataFrame:
        """
        This method updates a CSV incrementally, with the new and revised rows.

        Na primeira vez (o ficheiro ainda não existe) escreve a série toda; se
        o pedido não trouxer dados, não cria o ficheiro. Nas
        seguintes lê o que já está guardado, obtém a série atual e faz *upsert*
        na chave da linha (todas as colunas que não são valor, unidade, sinal de
        convenção, rótulo ou data derivada; no formato tidy, as dimensões e
        ``date``): acrescenta as observações novas, substitui os valores revistos
        e mantém o histórico que já não vem no pedido. Se nada mudou, ou se o
        pedido não trouxe dados (ex. uma janela ainda sem períodos publicados),
        o ficheiro fica intocado. A atualização é o ``update_frame`` do
        wrapkit: as linhas ficam ordenadas pela chave, com o período no fim, e
        os mesmos dados dão os mesmos bytes em todas as corridas. Um ficheiro
        com outras colunas (outro formato; os sinais de convenção à parte)
        levanta ``wrapkit.incremental.SchemaChangeError``.

        Até à versão 0.8.0, os períodos mensais acumulados de um ano tinham
        todos a data 1 de janeiro. Num ficheiro desses, a coluna ``periodo`` é
        corrigida; no formato tidy, em que se perderam meses, o ficheiro é
        recusado com ``ValueError`` e tem de ser apagado e obtido de novo.

        Args:
            path: CSV a criar ou atualizar.
            varcd: Código do indicador.
            **kwargs: Passados a :meth:`obter` (``dims``, ``inicio``, ``fim``,
                ``tidy``, ...). Use sempre o mesmo formato no mesmo ficheiro.

        Returns:
            pd.DataFrame: As linhas acrescentadas ou revistas; vazio se o
                ficheiro já estava atualizado ou o pedido não trouxe dados.
        """
        destino = Path(path)
        fresco = self._obter_pandas(varcd, **kwargs)

        if not destino.exists() and fresco.columns.empty:
            # Sem dados nem colunas: um CSV vazio não se podia reler depois.
            logger.warning("Sem dados: %s não foi criado", destino)
            return fresco
        if destino.exists() and fresco.empty:
            # O pedido não trouxe dados (ex. uma janela ainda sem períodos
            # publicados): nada a acrescentar, o ficheiro fica intocado.
            logger.info("Sem dados novos: %s fica intocado", destino)
            return fresco

        resultado = _atualizar_csv(destino, fresco)
        if resultado.created:
            logger.info("Criado %s com %d linhas", destino, resultado.rows)
        elif not resultado.written:
            logger.info("%s já está atualizado", destino)
        else:
            logger.info(
                "Upsert de %d linhas novas/revistas em %s (%d linhas no total)",
                len(resultado.changes),
                destino,
                resultado.rows,
            )
        corrigidas = _corrigir_datas_acumuladas(destino, fresco)
        if corrigidas:
            logger.info(
                "Data (periodo) corrigida em %d linhas acumuladas de %s",
                corrigidas,
                destino,
            )
        return resultado.changes

    # -- Conversão -------------------------------------------------------- #

    @staticmethod
    def _tidy(node: dict[str, Any], md: Metadados) -> pd.DataFrame:
        """
        This method converts a data node (a pindica answer) into a tidy DataFrame.

        Args:
            node: Nó com chave ``Dados`` (um pedido).
            md: Metainformação, para ligar rótulo, código e data do período.

        Returns:
            pd.DataFrame: Linhas tidy; vazio se o nó não tiver dados.
        """
        dados = node.get("Dados")
        if not dados:
            return pd.DataFrame()
        indicador = node.get("IndicadorDsg") or md.nome
        varcd = str(node.get("IndicadorCod") or md.varcd)

        # Liga o rótulo do período ('Janeiro de 2025') ao código e à ordem.
        cat_por_desc = md.dim_tempo.por_descricao() if md.dim_tempo else {}

        frames = []
        for rotulo, registos in dados.items():
            bloco = pd.DataFrame(registos)
            cat = cat_por_desc.get(rotulo)
            # Só o código distingue os períodos acumulados de um ano.
            chave = cat.codigo if cat and _e_acumulado(cat.codigo) else rotulo
            bloco.insert(0, "periodo_cod", cat.codigo if cat else "")
            # Um NaT escalar é aceite em runtime; os stubs do pandas omitem NaTType.
            bloco.insert(
                1,
                "periodo",
                parse_periodo(chave, cat.ordem if cat else None),  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
            )
            bloco.insert(2, "periodo_label", rotulo)
            frames.append(bloco)
        df = pd.concat(frames, ignore_index=True)

        # Valor numérico: prefere 'valor' (ponto decimal); recorre a 'ind_string'.
        col = (
            "valor"
            if "valor" in df.columns
            else ("ind_string" if "ind_string" in df.columns else None)
        )
        df["valor"] = to_number(df[col]) if col else pd.NA

        df.insert(0, "varcd", varcd)
        df.insert(1, "indicador", indicador)

        # Ordena as colunas: chaves, dimensões, sinais de convenção, valor.
        dim_cols = [
            c
            for c in df.columns
            if c
            not in {
                "varcd",
                "indicador",
                "periodo_cod",
                "periodo",
                "periodo_label",
                "valor",
                "ind_string",
                "sinal_conv",
                "sinal_conv_desc",
            }
        ]
        sinais = [c for c in ("sinal_conv", "sinal_conv_desc") if c in df.columns]
        ordem = [
            "varcd",
            "indicador",
            "periodo_cod",
            "periodo",
            "periodo_label",
            *dim_cols,
            *sinais,
            "valor",
        ]
        return df[ordem]

    # -- Auxiliares privados ---------------------------------------------- #

    @staticmethod
    def _node(txt: str) -> dict[str, Any]:
        """
        This method decodes the JSON answer and returns the node (unwrapping a one-item list).

        O INE responde aos erros com HTTP 200 e um nó
        ``{"Sucesso": {"Falso": [{"Msg": ..., "Cod": ...}]}}``, sem dados (ex.
        um indicador que não existe, ou um código inválido em ``Dim1``). Essa
        resposta levanta ``ValueError`` com a mensagem do INE, em vez de passar
        por «sem dados». Um pedido válido sem dados vem com ``Verdadeiro`` (ou
        sem ``Sucesso``) e passa.

        Args:
            txt: Corpo da resposta da API.

        Returns:
            dict[str, Any]: O objeto JSON da resposta.

        Raises:
            ValueError: Se a resposta não contiver um objeto JSON, ou se for
                uma resposta de erro do INE (``Sucesso``/``Falso``).
        """
        raw = json.loads(txt)
        node = raw[0] if isinstance(raw, list) and raw else raw
        if not isinstance(node, dict):
            msg = "resposta da API do INE sem objeto utilizável"
            # Contrato documentado (e testado): resposta malformada é ValueError.
            raise ValueError(msg)  # ruff: ignore[type-check-without-type-error]
        sucesso = node.get("Sucesso")
        if isinstance(sucesso, dict) and "Falso" in sucesso:
            msg = _mensagem_erro_ine(sucesso["Falso"])
            raise ValueError(msg)
        return node


# --------------------------------------------------------------------------- #
# Auxiliares de módulo
# --------------------------------------------------------------------------- #


def _linha_catalogo(conjunto: object) -> dict[str, str] | None:
    """
    This function extracts the code and description of a catalogue dataset.

    O ``varcd`` vem dos URLs dos recursos (``pindica.jsp?...&varcd=...``) e, na
    falta deles, do ``metainfo_url`` dos campos extra (``.../metax/<varcd>``).

    Args:
        conjunto: Um registo da lista ``data`` da API udata de dados.gov.pt.

    Returns:
        dict[str, str] | None: A linha para ``INEClient.procurar``, ou None se
            o registo não for um conjunto com ``varcd`` reconhecível.
    """
    if not isinstance(conjunto, dict):
        return None
    extras = conjunto.get("extras") or {}
    if not isinstance(extras, dict):
        extras = {}
    urls = [
        str(r.get("url") or "")
        for r in conjunto.get("resources") or []
        if isinstance(r, dict)
    ]
    varcd = None
    for url in urls:
        if m := _VARCD_URL_RE.search(url):
            varcd = m.group(1)
            break
    if varcd is None and (
        m := _VARCD_METAX_RE.search(str(extras.get("metainfo_url") or ""))
    ):
        varcd = m.group(1)
    if varcd is None:
        return None
    # A 1.ª linha da descrição é o nome completo do indicador no INE (com a
    # desagregação e a periodicidade, ex. «... por Agrupamento industrial; Mensal»),
    # que o título do conjunto omite; usa-se o título só na falta dela.
    descricao = str(conjunto.get("description") or "").strip()
    nome = descricao.splitlines()[0].strip() if descricao else ""
    return {
        "varcd": varcd,
        "nome": nome or str(conjunto.get("title") or ""),
        "fonte": str(extras.get("source_description") or ""),
        "ultimo_periodo": str(extras.get("last_period_available") or ""),
        "atualizado": str(extras.get("last_update_remote") or ""),
        "url": str(conjunto.get("page") or ""),
    }


def _como_lista(x: object) -> list[Any]:
    """
    This function normalises to a list: INE returns either a bare dict or a list.

    Serve também para os códigos de ``dims``: qualquer iterável de códigos
    (tuplo, conjunto, Series, array, gerador, ...) é uma lista de códigos (o
    conjunto, ordenado, para que o pedido seja sempre o mesmo), não um código
    só, que seguia como o seu ``repr`` (``"('S3A202401', 'S3A202402')"``). Um
    dict (nó do INE) ou um texto continuam a ser um valor solto.

    Args:
        x: Valor solto, lista ou outro iterável, ou None.

    Returns:
        list[Any]: ``x`` se já for lista; os elementos de outro iterável, os de
            um conjunto por ordem; ``[x]``; ou vazia se ``x`` for None.
    """
    if x is None:
        return []
    if isinstance(x, list):
        return x
    if isinstance(x, (set, frozenset)):
        return sorted(x, key=str)
    if isinstance(x, Iterable) and not isinstance(x, (str, Mapping)):
        return list(x)
    return [x]


def _mensagem_erro_ine(falso: object) -> str:
    """
    This function builds the message of a ``ValueError`` from an error answer.

    Args:
        falso: O valor de ``Sucesso.Falso`` (lista de registos com ``Msg`` e
            ``Cod``, ou um registo solto).

    Returns:
        str: «o INE recusou o pedido» seguido da ``Msg`` (e do ``Cod``) de cada
            registo.
    """
    partes = []
    for registo in _como_lista(falso):
        if not isinstance(registo, dict):
            continue
        texto = str(registo.get("Msg") or "").strip() or "sem mensagem"
        cod = registo.get("Cod")
        partes.append(f"{texto} (Cod {cod})" if cod is not None else texto)
    return "o INE recusou o pedido: " + ("; ".join(partes) or "sem mensagem")


def _mesmo_idioma(lido: str | None, pedido: str) -> bool:
    """
    This function tells whether metadata read in language ``lido`` serves ``pedido``.

    Args:
        lido: Idioma da metainformação (``Metadados.lang``); None se
            desconhecido (criada à mão), caso em que se confia nela.
        pedido: Idioma dos dados a pedir.

    Returns:
        bool: True se os idiomas coincidirem (sem distinguir maiúsculas) ou
            ``lido`` for desconhecido.
    """
    return lido is None or lido.strip().upper() == pedido.strip().upper()


def _por_pedir(
    bloco: Sequence[str], recebidos: set[str], rotulo_por_cod: Mapping[str, str]
) -> list[str]:
    """
    This function returns the periods of a block that the test request did not bring.

    São os que faltam pedir um a um, por ordem; nenhum período fica de fora.
    Um período sem rótulo na metainformação só se dá por recebido se for o
    primeiro do bloco e o teste tiver trazido algum período (a API sem vários
    períodos por pedido devolve o primeiro). Um bloco de um só período já foi
    pedido sozinho: nada fica por pedir.

    Args:
        bloco: Códigos dos períodos do bloco.
        recebidos: Rótulos dos períodos que vieram no pedido de teste.
        rotulo_por_cod: Rótulo de cada período na metainformação.

    Returns:
        list[str]: Os códigos a pedir um a um.
    """
    if len(bloco) <= 1:
        return []
    faltam = []
    for i, cod in enumerate(bloco):
        rotulo = rotulo_por_cod.get(cod)
        if rotulo is None:
            if not (i == 0 and recebidos):
                faltam.append(cod)
        elif rotulo not in recebidos:
            faltam.append(cod)
    return faltam


def _validar_dims(
    dims: Mapping[int, str | Iterable[str]] | None,
) -> dict[int, str | list[Any]]:
    """
    This function returns the codes of ``dims`` as text or lists, and rejects a dimension without any.

    Uma seleção vazia, de qualquer tipo, seguia como ``Dim3=`` e o servidor
    devolvia todas as categorias (na dimensão 1, não se pedia nenhum período).
    Um gerador só se lê uma vez: daqui para a frente é uma lista.

    Args:
        dims: Filtros por dimensão, como em :meth:`INEClient.obter`.

    Returns:
        dict[int, str | list[Any]]: O código ou a lista de códigos de cada
            dimensão (de um dicionário, as chaves).

    Raises:
        ValueError: Se uma dimensão tiver uma lista (ou texto) vazia.
    """
    listas: dict[int, str | list[Any]] = {}
    for num, cods in (dims or {}).items():
        codigos = (
            cods
            if isinstance(cods, str)
            else _como_lista(cods.keys() if isinstance(cods, Mapping) else cods)
        )
        if not codigos:
            msg = (
                f"dims[{num}] está vazio; indique pelo menos um código "
                "ou omita a dimensão"
            )
            raise ValueError(msg)
        listas[num] = codigos
    return listas


def _juntar(cods: str | Iterable[object]) -> str:
    """
    This function joins one code or several (comma-separated), as the API expects.

    Args:
        cods: Um código, ou um iterável de códigos (um conjunto vai ordenado,
            para que o pedido seja sempre o mesmo).

    Returns:
        str: Os códigos separados por vírgula.
    """
    if isinstance(cods, str):
        return cods
    if isinstance(cods, (set, frozenset)):
        return ",".join(sorted(str(c) for c in cods))
    return ",".join(str(c) for c in cods)
