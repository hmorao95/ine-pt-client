"""Cliente Python reutilizável para a API JSON de indicadores do INE (Portugal).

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

from __future__ import annotations

import json
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, overload
from urllib.parse import urlsplit

import pandas as pd
import requests
from wrapkit.frames import as_polars, empty_tidy, tidy_frame
from wrapkit.http import RateLimit, RetryPolicy, Throttle, get_with_retries
from wrapkit.incremental import key_strings
from wrapkit.io import write_frame
from wrapkit.log import package_logger

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
    from datetime import date

    import polars as pl
    from pandas.api.typing import NaTType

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
# ``pd.Timestamp`` leria como AAMMDD (2020-05-02). Ver ``_inicio_do_periodo``.
_LIMITE_AAAAMM_RE = re.compile(r"^(\d{4})(\d{2})$")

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


# --------------------------------------------------------------------------- #
# Utilitários de texto e número
# --------------------------------------------------------------------------- #


def sem_acentos(texto: object) -> str:
    """Remove acentos e passa a minúsculas, para comparações robustas.

    Args:
        texto: Texto de entrada (convertido para str).

    Returns:
        str: Texto sem sinais diacríticos e em minúsculas.
    """
    # NFKD separa cada letra acentuada da respetiva marca combinante.
    norm = unicodedata.normalize("NFKD", str(texto))
    return "".join(c for c in norm if not unicodedata.combining(c)).lower()


# Cascata de interpretações por ordem de prioridade: os vários retornos são o desenho.
# ruff: ignore[complex-structure, too-many-return-statements, too-many-branches]
def parse_periodo(chave: object, ordem: str | None = None) -> pd.Timestamp | NaTType:
    """Converte uma chave temporal do INE numa data (primeiro dia do período).

    Usa primeiro ``categ_ord`` (AAAAMMDD), quando disponível, por ser inequívoco.
    Caso contrário interpreta o código ou o rótulo, aceitando dados anuais,
    semestrais, trimestrais (o código ``S5A20262`` e os rótulos
    «2.º Trimestre de 2026», «2nd Quarter 2026» e «Q2 2026» dão 2026-04-01) e
    mensais, com rótulos em português ou em inglês («June 2026»). Um intervalo de anos (``2014 / 2015``,
    como o ano letivo) fica por interpretar (``pd.NaT``): sem a ``categ_ord``
    (``20140901``) não se sabe em que mês começa.

    Args:
        chave: Código («S3A200501») ou rótulo («Janeiro de 2005») do período.
        ordem: Valor ``categ_ord`` da metainformação (AAAAMMDD), se conhecido.

    Returns:
        pd.Timestamp: Data correspondente, ou ``pd.NaT`` se nada coincidir.
    """
    # 1) categ_ord é a fonte mais fiável: AAAAMMDD já traz ano, mês e dia.
    if ordem:
        m = _ORD_RE.match(str(ordem).strip())
        if m:
            ano_o, mes_o, dia_o = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return pd.Timestamp(year=ano_o, month=max(mes_o, 1), day=max(dia_o, 1))

    texto = str(chave)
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


def _inicio_do_periodo(valor: str | date | int) -> pd.Timestamp:
    """Converte o limite ``inicio`` no primeiro dia do período que indica.

    É ``pd.Timestamp(valor)``, exceto para um mês em seis algarismos
    (``200502`` ou o inteiro que o Fire produz de ``--inicio 200502``), que o
    pandas leria como AAMMDD: aqui conta como 2005-02-01. Um inteiro conta
    como o seu texto, como em :func:`_fim_do_periodo`: ``2005`` (ex.
    ``obter(inicio=2005)``) é 2005-01-01, não 2005 nanossegundos depois
    de 1970.

    Args:
        valor: Limite de início: ano, trimestre, mês, dia ou ``date``.

    Returns:
        pd.Timestamp: O primeiro dia do período (à meia-noite).
    """
    texto = str(valor).strip()
    m = _LIMITE_AAAAMM_RE.match(texto)
    if m:
        return pd.Timestamp(year=int(m.group(1)), month=int(m.group(2)), day=1)
    if isinstance(valor, int):
        # pd.Timestamp(2005) leria nanossegundos desde 1970.
        return pd.Timestamp(texto)
    return pd.Timestamp(valor)


def _fim_do_periodo(valor: str | date | int) -> pd.Timestamp:
    """Converte o limite ``fim`` no último dia do período que indica (inclusive).

    Um limite é um período e os dois extremos são inclusivos: ``fim`` dado ao
    ano, trimestre ou mês cobre o período inteiro, até ao seu último dia
    (``2005`` -> 2005-12-31, ``2005-Q2``/``2005Q2`` -> 2005-06-30,
    ``2005-06``/``200506`` -> 2005-06-30). Um dia (ou ``date``) é esse dia,
    como antes. Aceita também o inteiro que o Fire produz de ``--fim 2005``.
    O ``inicio`` usa :func:`_inicio_do_periodo` (o primeiro dia do período).

    Args:
        valor: Limite final: ano, trimestre, mês, dia ou ``date``.

    Returns:
        pd.Timestamp: O último dia do período (à meia-noite, como as datas de
            ``periodo``), ou ``pd.Timestamp(valor)`` para um dia.
    """
    texto = str(valor).strip()
    m = _LIMITE_AAAAMM_RE.match(texto)
    if m:
        # AAAAMM é um mês, não AAMMDD.
        texto = f"{m.group(1)}-{m.group(2)}"
    if _LIMITE_PERIODO_RE.match(texto):
        # Period("2005").end_time é 2005-12-31 23:59:59.999...: fica o dia.
        return pd.Period(texto).end_time.normalize()
    return pd.Timestamp(valor)


def to_number(serie: pd.Series) -> pd.Series:
    """Converte uma série de texto em número, tolerando a notação europeia.

    Aceita vírgula como separador decimal e ponto como separador de milhares
    (ex. ``'1.234,5'``), tal como o campo ``ind_string`` do INE. O campo
    ``valor`` já vem com ponto decimal e passa sem alterações.

    Args:
        serie: Série com valores em texto.

    Returns:
        pd.Series: Série numérica; valores não convertíveis ficam NaN.
    """
    s = serie.astype("string").str.strip()
    # Com ponto e vírgula, o ponto é milhar (ex. '1.234,5'): remove-se.
    ambos = s.str.contains(".", regex=False) & s.str.contains(",", regex=False)
    s = s.mask(ambos, s.str.replace(".", "", regex=False))
    # A vírgula decimal passa a ponto para o pandas interpretar.
    s = s.str.replace(",", ".", regex=False)
    return pd.to_numeric(s, errors="coerce")


def _blocos[T](seq: Sequence[T], n: int) -> Iterator[list[T]]:
    """Divide uma sequência em blocos consecutivos de tamanho ``n``.

    Args:
        seq: Sequência a dividir.
        n: Número máximo de elementos por bloco.

    Yields:
        list: Sublistas com até ``n`` elementos, por ordem.
    """
    for i in range(0, len(seq), n):
        yield list(seq[i : i + n])


# --------------------------------------------------------------------------- #
# Metainformação: classes de dados
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Categoria:
    """Uma categoria de uma dimensão de um indicador."""

    dim_num: int
    codigo: str
    descricao: str
    ordem: str | None = None
    nivel: str | None = None

    @property
    def data(self) -> pd.Timestamp | NaTType:
        """Data da categoria, quando ela representa um período (dimensão 1)."""
        return parse_periodo(self.codigo, self.ordem)


@dataclass
class Dimensao:
    """Uma dimensão de um indicador e as suas categorias."""

    num: int
    descricao: str
    categorias: list[Categoria]

    @property
    def codigos(self) -> list[str]:
        """Códigos das categorias, pela ordem em que estão guardadas."""
        return [c.codigo for c in self.categorias]

    def por_codigo(self) -> dict[str, Categoria]:
        """Mapa código -> categoria.

        Returns:
            dict[str, Categoria]: Cada categoria indexada pelo seu código.
        """
        return {c.codigo: c for c in self.categorias}

    def por_descricao(self) -> dict[str, Categoria]:
        """Mapa descrição -> categoria (útil para ligar o rótulo de ``Dados``).

        Returns:
            dict[str, Categoria]: Cada categoria indexada pela sua descrição.
        """
        return {c.descricao: c for c in self.categorias}


@dataclass
class Metadados:
    """Metainformação de um indicador do INE."""

    varcd: str
    nome: str
    periodicidade: str | None
    primeiro: str | None
    ultimo: str | None
    unidade: str | None
    potencia10: str | None
    decimais: str | None
    atualizado: str | None
    dimensoes: list[Dimensao]
    # Idioma em que foi lida ('PT' ou 'EN'); None se desconhecido (ex. criada
    # à mão). Os rótulos dos períodos dependem dele (ver ``INEClient.obter``).
    lang: str | None = None

    def dimensao(self, num: int) -> Dimensao | None:
        """Devolve a dimensão com o número dado.

        Args:
            num: Número da dimensão (1 é sempre o tempo).

        Returns:
            Dimensao | None: A dimensão, ou None se não existir.
        """
        for d in self.dimensoes:
            if d.num == num:
                return d
        return None

    @property
    def dim_tempo(self) -> Dimensao | None:
        """A dimensão temporal (número 1), por convenção do INE."""
        return self.dimensao(1)


# --------------------------------------------------------------------------- #
# Cliente
# --------------------------------------------------------------------------- #


class INEClient:
    """Cliente HTTP para a API JSON de indicadores do INE.

    Reutilizável entre indicadores e projetos. Não guarda cache; mantém apenas
    uma sessão HTTP com retentativas.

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

    Raises:
        RateLimitError: Se ``intervalo_min`` pedir mais pedidos por segundo do
            que o limite do INE permite.
    """

    # Parâmetros HTTP independentes, todos com valor por omissão.
    # ruff: ignore[too-many-arguments, too-many-positional-arguments]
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
        """Guarda a configuração e cria (ou reutiliza) a sessão HTTP."""
        self.lang = lang
        self.timeout = timeout
        self.pausa = pausa
        self.pausa_lento = pausa_lento
        self.tam_bloco = tam_bloco
        self.intervalo_min = intervalo_min
        self.session = session or requests.Session()
        # Retenta 429 e 5xx com espera exponencial; cada tentativa passa pelo
        # limitador e um Retry-After do servidor é cumprido por inteiro.
        self.retry = RetryPolicy(
            max_retries=tentativas,
            statuses=frozenset({429, 500, 502, 503, 504}),
            backoff=backoff,
        )
        # Um limitador por servidor, com o servidor como chave: todos os clientes
        # do processo partilham o mesmo orçamento. Um intervalo mais rápido do
        # que o limite levanta RateLimitError aqui.
        por_segundo = 1.0 / intervalo_min if intervalo_min else None
        self._limitadores = {
            "www.ine.pt": Throttle(
                por_segundo, logger, limit=LIMITE_INE, key="www.ine.pt"
            ),
            # O catálogo só herda o intervalo_min quando este é mais lento.
            "dados.gov.pt": Throttle(
                por_segundo if por_segundo and por_segundo < 1 else None,
                logger,
                limit=LIMITE_CATALOGO,
                key="dados.gov.pt",
            ),
        }
        # Modo de pedido detetado no primeiro bloco de cada série (ver _pedir_blocos).
        self._modo_multi: bool | None = None

    # -- HTTP ------------------------------------------------------------- #

    def _get(self, url: str, params: dict[str, Any]) -> str:
        # O erro HTTP vem de `raise_for_status`, não de um `raise` explícito.
        # ruff: ignore[docstring-extraneous-exception]
        """Faz um GET e devolve o texto da resposta, forçando UTF-8.

        Args:
            url: Endpoint da API.
            params: Parâmetros do pedido.

        Returns:
            str: Corpo da resposta em UTF-8.

        Raises:
            requests.HTTPError: Se o servidor devolver um estado de erro.
        """
        # Regista o endpoint (último segmento não vazio do URL) e os parâmetros.
        endpoint = url.rstrip("/").rsplit("/", 1)[-1]
        logger.debug(
            "GET %s %s", endpoint, "&".join(f"{k}={v}" for k, v in params.items())
        )
        inicio = time.monotonic()
        # Cada tentativa (também as retentativas) espera pelo limitador do servidor.
        resp = get_with_retries(
            self.session,
            url,
            policy=self.retry,
            throttle=self._limitador(url),
            logger=logger,
            label=endpoint,
            params=params,
            timeout=self.timeout,
        )
        logger.debug(
            "HTTP %s de %s em %.2fs",
            resp.status_code,
            endpoint,
            time.monotonic() - inicio,
        )
        resp.raise_for_status()
        # A API nem sempre anuncia a codificação; força-se UTF-8 para preservar acentos.
        resp.encoding = "utf-8"
        return resp.text

    def _limitador(self, url: str) -> Throttle:
        """Devolve o limitador do servidor de ``url``.

        Args:
            url: Endereço do pedido.

        Returns:
            Throttle: O do dados.gov.pt para o catálogo; o do INE para o resto.
        """
        if urlsplit(url).hostname == "dados.gov.pt":
            return self._limitadores["dados.gov.pt"]
        return self._limitadores["www.ine.pt"]

    @staticmethod
    def _pausar(segundos: float) -> None:
        """Dorme entre pedidos, para não sobrecarregar a API, e regista a pausa.

        Args:
            segundos: Duração da pausa; zero ou menos não dorme.
        """
        if segundos > 0:
            logger.debug("Pausa de %.1fs entre pedidos", segundos)
            time.sleep(segundos)

    # -- Metainformação --------------------------------------------------- #

    def metadados(self, varcd: str, lang: str | None = None) -> Metadados:
        # O ValueError vem de `_node`, não de um `raise` explícito aqui.
        # ruff: ignore[docstring-extraneous-exception]
        """Lê e estrutura a metainformação de um indicador.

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
                    codigo=str(rec.get("categ_cod") or rec.get("cat_id") or ""),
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
        # ruff: ignore[docstring-extraneous-exception]
        """Devolve as categorias da dimensão temporal, por ordem cronológica.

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
        # ruff: ignore[docstring-extraneous-exception]
        """Devolve o nome do indicador (atalho sobre ``metadados``).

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
        """Procura indicadores do INE por texto e devolve os respetivos códigos.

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
        # ruff: ignore[docstring-extraneous-exception]
        """Faz um único pedido de dados e devolve o JSON já descodificado.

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
        dims: Mapping[int, str | Collection[str]] | None = ...,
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
        dims: Mapping[int, str | Collection[str]] | None = ...,
        inicio: str | date | None = ...,
        fim: str | date | None = ...,
        metadados: Metadados | None = ...,
        lang: str | None = ...,
        tam_bloco: int | None = ...,
        tidy: bool = ...,
        as_polars: Literal[True],
    ) -> pl.DataFrame: ...

    # Todos os argumentos depois de varcd são keyword-only e opcionais.
    # ruff: ignore[too-many-arguments]
    def obter(
        self,
        varcd: str,
        *,
        dims: Mapping[int, str | Collection[str]] | None = None,
        inicio: str | date | None = None,
        fim: str | date | None = None,
        metadados: Metadados | None = None,
        lang: str | None = None,
        tam_bloco: int | None = None,
        tidy: bool = False,
        as_polars: bool = False,
    ) -> pd.DataFrame | pl.DataFrame:
        # Os ValueError vêm de `_validar_dims` e `_node`, não de um `raise` aqui.
        # ruff: ignore[docstring-extraneous-exception]
        """Obtém a série de um indicador como DataFrame tidy.

        Enumera os períodos da metainformação (a menos que ``dims[1]`` os fixe),
        recorta a janela ``[inicio, fim]`` e pede os dados em blocos. Mantém
        constantes os filtros das outras dimensões.

        Com ``tidy=True`` devolve o formato comum a todos os wrappers do autor
        (colunas em inglês, para se poderem juntar): ``date`` (início do
        período, ``datetime64[ns]`` sem fuso), as dimensões ``indicator``
        (o ``varcd``), ``geo`` (o ``geocod``, se existir) e ``dim_N`` (os
        códigos das restantes dimensões, em texto), ``value`` (``float64``) e
        ``unit`` (a unidade de medida da metainformação, ``<NA>`` se não houver).
        Os rótulos e os sinais de convenção ficam de fora; as linhas vêm
        ordenadas pelas dimensões e depois pela data.

        Args:
            varcd: Código do indicador.
            dims: Filtros por dimensão: número da dimensão -> código ou lista de
                códigos (também tuplo ou conjunto; um conjunto vai ordenado).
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
            ValueError: Se uma dimensão de ``dims`` tiver uma lista vazia, ou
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
    # ruff: ignore[too-many-arguments]
    def _obter_pandas(
        self,
        varcd: str,
        *,
        dims: Mapping[int, str | Collection[str]] | None = None,
        inicio: str | date | None = None,
        fim: str | date | None = None,
        metadados: Metadados | None = None,
        lang: str | None = None,
        tam_bloco: int | None = None,
        tidy: bool = False,
    ) -> pd.DataFrame:
        """Implementa :meth:`obter` em pandas (ver os argumentos lá).

        Returns:
            pd.DataFrame: A série, no formato de sempre ou no tidy.
        """
        lang = lang or self.lang
        tam_bloco = tam_bloco or self.tam_bloco
        _validar_dims(dims)
        md = self._metadados_no_idioma(varcd, metadados, lang)
        dims = dict(dims or {})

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
            if inicio is not None:
                ini = _inicio_do_periodo(inicio)
                periodos = [c.codigo for c in cats if c.data >= ini]
            if fim is not None:
                f = _fim_do_periodo(fim)
                periodos = [
                    p for p in periodos if parse_periodo(p, ord_por_cod.get(p)) <= f
                ]

        if not periodos:
            logger.warning("varcd=%s: sem períodos para obter.", varcd)
            return _formato_tidy(pd.DataFrame(), md.unidade) if tidy else pd.DataFrame()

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
            if inicio is not None:
                df = df[df["periodo"] >= _inicio_do_periodo(inicio)]
            if fim is not None:
                df = df[df["periodo"] <= _fim_do_periodo(fim)]
            df = df.reset_index(drop=True)
        logger.info(
            "varcd=%s: obtidas %d linhas (%d período(s)) em %d pedido(s)",
            varcd,
            len(df),
            len(periodos),
            pedidos,
        )
        return _formato_tidy(df, md.unidade) if tidy else df

    def _metadados_no_idioma(
        self, varcd: str, metadados: Metadados | None, lang: str
    ) -> Metadados:
        """Devolve a metainformação no idioma dos dados, relendo-a se preciso.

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
        """Pede um bloco de períodos, adaptando-se ao modo aceite pela API.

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
        """Obtém a série de um indicador e escreve-a num ficheiro Parquet.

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
        """Obtém só as observações que faltam a uma extração já feita.

        Dado o que já foi obtido (um DataFrame ou o caminho de um CSV escrito
        por :meth:`obter`/:meth:`update_csv`), obtém a série atual e devolve só as
        linhas que faltam: períodos novos e combinações de dimensões nunca
        obtidas. Com ``include_revisions`` (por omissão) devolve também as
        linhas cujo valor (ou sinal de convenção) o INE entretanto reviu. É a
        peça sem ficheiro por detrás de :meth:`update_csv`.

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
        """Atualiza um CSV de forma incremental, com as linhas novas e revistas.

        Na primeira vez (o ficheiro ainda não existe) escreve a série toda; se
        o pedido não trouxer dados, não cria o ficheiro. Nas
        seguintes lê o que já está guardado, obtém a série atual e faz *upsert*
        na chave da linha (todas as colunas que não são valor, unidade, sinal de
        convenção, rótulo ou data derivada; no formato tidy, as dimensões e
        ``date``): acrescenta as observações novas, substitui os valores revistos
        e mantém o histórico que já não vem no pedido. Se nada mudou, ou se o
        pedido não trouxe dados (ex. uma janela ainda sem períodos publicados),
        o ficheiro fica intocado.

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

        # Primeira vez: nada em disco, escreve-se a extração inteira.
        if not destino.exists():
            if fresco.columns.empty:
                # Sem dados nem colunas: um CSV vazio não se podia reler depois.
                logger.warning("Sem dados: %s não foi criado", destino)
                return fresco
            fresco.to_csv(destino, index=False)
            logger.info("Criado %s com %d linhas", destino, len(fresco))
            return fresco

        if fresco.empty:
            # O pedido não trouxe dados (ex. uma janela ainda sem períodos
            # publicados): nada a acrescentar, o ficheiro fica intocado.
            logger.info("Sem dados novos: %s fica intocado", destino)
            return fresco

        chave = _colunas_chave(fresco)
        anterior = _ler_existente(destino, fresco, chave)
        mudadas = _selecionar_novas(fresco, anterior, chave)
        if mudadas.empty:
            logger.info("%s já está atualizado", destino)
            return mudadas

        # Upsert: junta o antigo e o fresco e, nas chaves repetidas, fica a linha
        # fresca (keep="last"), que traz os valores revistos.
        fresco_txt = _chave_em_texto(fresco, chave)
        junto = (
            pd.concat([anterior, fresco_txt], ignore_index=True)
            .drop_duplicates(subset=chave, keep="last")
            .sort_values(_ordem_chave(chave))
            .reset_index(drop=True)
        )
        # Uma coluna nova (ex. o primeiro sinal_conv) ou que deixou de vir fica
        # no seu lugar, antes do valor, e não no fim.
        junto = junto[_ordem_colunas(fresco.columns, anterior.columns)]
        junto.to_csv(destino, index=False)
        logger.info(
            "Upsert de %d linhas novas/revistas em %s (%d linhas no total)",
            len(mudadas),
            destino,
            len(junto),
        )
        return mudadas

    # -- Conversão -------------------------------------------------------- #

    @staticmethod
    def _tidy(node: dict[str, Any], md: Metadados) -> pd.DataFrame:
        """Converte um nó de dados (resposta pindica) num DataFrame tidy.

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
            bloco.insert(0, "periodo_cod", cat.codigo if cat else "")
            # Um NaT escalar é aceite em runtime; os stubs do pandas omitem NaTType.
            bloco.insert(
                1,
                "periodo",
                parse_periodo(rotulo, cat.ordem if cat else None),  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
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
        """Descodifica a resposta JSON e devolve o nó (desembrulha lista de 1).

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
    """Extrai o código e a descrição de um conjunto de dados do catálogo.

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
    """Normaliza para lista: o INE ora devolve um dict solto, ora uma lista.

    Serve também para os códigos de ``dims``: um tuplo ou um conjunto de
    códigos é uma lista de códigos (o conjunto, ordenado, para que o pedido
    seja sempre o mesmo), não um código só, que seguia como o seu ``repr``
    (``"('S3A202401', 'S3A202402')"``). Um dict (nó do INE) ou um texto
    continuam a ser um valor solto.

    Args:
        x: Valor solto, lista, tuplo, conjunto ou None.

    Returns:
        list[Any]: ``x`` se já for lista; os elementos de um tuplo, ou os de
            um conjunto por ordem; ``[x]``; ou vazia se ``x`` for None.
    """
    if x is None:
        return []
    if isinstance(x, list):
        return x
    if isinstance(x, (set, frozenset)):
        return sorted(x, key=str)
    if isinstance(x, tuple):
        return list(x)
    return [x]


def _mensagem_erro_ine(falso: object) -> str:
    """Monta a mensagem de um ``ValueError`` a partir de uma resposta de erro.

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
    """Diz se metainformação lida no idioma ``lido`` serve para ``pedido``.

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
    """Os períodos de um bloco que o pedido de teste não trouxe.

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


def _validar_dims(dims: Mapping[int, str | Collection[str]] | None) -> None:
    """Recusa uma dimensão de ``dims`` sem nenhum código.

    Uma lista vazia seguia como ``Dim3=`` e o servidor devolvia todas as
    categorias (na dimensão 1, não se pedia nenhum período).

    Args:
        dims: Filtros por dimensão, como em :meth:`INEClient.obter`.

    Raises:
        ValueError: Se uma dimensão tiver uma lista (ou texto) vazia.
    """
    for num, cods in (dims or {}).items():
        if isinstance(cods, (str, list, tuple, set, frozenset)) and not cods:
            msg = (
                f"dims[{num}] está vazio; indique pelo menos um código "
                "ou omita a dimensão"
            )
            raise ValueError(msg)


def _juntar(cods: str | Iterable[object]) -> str:
    """Junta um código ou vários (separados por vírgula), como a API espera.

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


# --------------------------------------------------------------------------- #
# Formato tidy e polars
# --------------------------------------------------------------------------- #

# Colunas do formato tidy comum a todos os wrappers (em inglês, para se juntarem).
_TIDY_DATA = "date"
_TIDY_VALOR = "value"
_TIDY_UNIDADE = "unit"
_DIM_RE = re.compile(r"^dim_(\d+)$")


def _formato_tidy(df: pd.DataFrame, unidade: str | None) -> pd.DataFrame:
    """Converte o DataFrame de :meth:`INEClient.obter` no formato tidy comum.

    Fica com ``date``, as dimensões ``indicator`` (``varcd``), ``geo``
    (``geocod``, se existir) e ``dim_N`` (códigos, em texto), ``value`` e
    ``unit``, por esta ordem; descarta rótulos e sinais de convenção.

    Args:
        df: Resultado de ``obter`` no formato de sempre (pode vir vazio).
        unidade: Unidade de medida da metainformação, ou None.

    Returns:
        pd.DataFrame: O formato tidy, ordenado pelas dimensões e pela data.
    """
    # (coluna de origem, nome tidy) de cada dimensão; indicator existe sempre.
    origem: list[tuple[str, str]] = [("varcd", "indicator")]
    if "geocod" in df.columns:
        origem.append(("geocod", "geo"))
    outras = [str(c) for c in df.columns if _DIM_RE.match(str(c))]
    origem += [(c, c) for c in sorted(outras, key=lambda c: int(c.split("_")[1]))]
    dims = [nome for _, nome in origem]
    if df.empty:
        return empty_tidy(dims)
    # O wrapkit dá a ordem das colunas, os tipos e a ordenação comuns; uma
    # unidade em falta (ou vazia) fica <NA>.
    tidy = pd.DataFrame(
        {
            _TIDY_DATA: df["periodo"],
            **{nome: df[col] for col, nome in origem},
            _TIDY_VALOR: df["valor"],
            _TIDY_UNIDADE: unidade,
        }
    )
    return tidy_frame(tidy, dims)


def _para_polars(df: pd.DataFrame) -> pl.DataFrame:
    """Converte um DataFrame pandas em polars, importando o polars só agora.

    Args:
        df: O DataFrame a converter.

    Returns:
        pl.DataFrame: Os mesmos dados em polars; um ``ImportError`` que indica o
            extra ``polars`` se o polars não estiver instalado.
    """
    return as_polars(df, "ine-pt-client")


# --------------------------------------------------------------------------- #
# Atualização incremental
# --------------------------------------------------------------------------- #

# Colunas que são medidas (comparadas para detetar revisões), não chave.
_COLUNAS_VALOR = ("valor", "sinal_conv", "sinal_conv_desc", _TIDY_VALOR, _TIDY_UNIDADE)
# As medidas numéricas; as outras (sinais de convenção, unidade) são texto.
_COLUNAS_NUMERICAS = frozenset({"valor", _TIDY_VALOR})
# Colunas derivadas da chave (data e rótulos): nem chave, nem comparadas.
_COLUNAS_DERIVADAS = frozenset({"periodo", "indicador", "periodo_label", "geodsg"})
# Colunas temporais da chave: vão para o fim da ordenação.
_COLUNAS_TEMPO = ("periodo_cod", _TIDY_DATA)


def _colunas_chave(df: pd.DataFrame) -> list[str]:
    """Devolve as colunas que identificam uma linha (a chave do upsert).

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
    """Ordena as colunas da chave com as temporais no fim (dimensões, depois data).

    Args:
        chave: As colunas da chave.

    Returns:
        list[str]: As mesmas colunas, com ``periodo_cod``/``date`` no fim.
    """
    tempo = [c for c in chave if c in _COLUNAS_TEMPO]
    return [c for c in chave if c not in _COLUNAS_TEMPO] + tempo


def _chave_em_texto(df: pd.DataFrame, chave: list[str]) -> pd.DataFrame:
    """Copia ``df`` com as colunas da chave em texto (``date`` fica data).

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
    """Normaliza a extração anterior (DataFrame ou CSV) para comparar com a fresca.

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
    """Ordem das colunas do CSV atualizado: a da extração fresca, mais as antigas.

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
    """Compara duas colunas elemento a elemento; dois vazios contam como iguais.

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
    """Devolve as linhas de ``fresco`` novas (ou revistas) face a ``anterior``.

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
