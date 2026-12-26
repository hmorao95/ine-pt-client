"""
This module tests INE's generic client (``ine.client``).

Os testes principais não tocam na rede: simulam as respostas da API ao nível de
``INEClient._get``, com JSON no formato real (observado em ``pindica.jsp`` e
``pindicaMeta.jsp``). Há ainda um teste opcional contra a API real, marcado
``live`` e excluído por omissão (corre com ``uv run pytest -m live``).
"""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For building and reading the fake JSON answers
from typing import TYPE_CHECKING, Any  # For type-only imports and loose JSON types

import numpy as np  # For codes given as an array
import pandas as pd  # For the expected timestamps and frames
import pytest  # For fixtures, raises checks and parametrisation
import requests  # For the HTTP errors the fake responses raise
from wrapkit.http import (
    RateLimitError,  # For the too-fast interval error
    RetryPolicy,  # For disabling retries
    Throttle,  # For the shared per-host throttle state
)

from ine import (
    BASE_URL,  # For matching data requests
    CATALOGO_URL,  # For matching catalogue requests
    LIMITE_CATALOGO,  # For checking the catalogue's rate limit
    LIMITE_INE,  # For checking INE's rate limit
    META_URL,  # For matching metadata requests
    INEClient,  # For the client under test
)
from ine.client import (
    CATALOGO_ORG_INE,  # For checking the catalogue organisation filter
    _blocos,  # For the block splitter
    _como_lista,  # For the list normaliser
    _juntar,  # For the code joiner
    _linha_catalogo,  # For the catalogue row parser
    _mensagem_erro_ine,  # For the error message builder
    _por_pedir,  # For the periods-still-to-request helper
)

if TYPE_CHECKING:
    from collections.abc import Callable  # For the collection builders' type
    from pathlib import Path  # For the temporary Parquet path

    from ine import (
        Dimensao,  # For the dimension type in annotations
        Metadados,  # For the metadata type in annotations
    )

# --------------------------------------------------------------------------- #
# Dados de exemplo (formato real da API, em miniatura)
# --------------------------------------------------------------------------- #

# (código, rótulo, categ_ord) — de propósito fora de ordem, para testar a ordenação.
PERIODOS = [
    ("S3A200503", "Março de 2005", "20050301"),
    ("S3A200501", "Janeiro de 2005", "20050101"),
    ("S3A200502", "Fevereiro de 2005", "20050201"),
]
SETORES = [("17", "Pasta, papel e cartão"), ("20", "Produtos químicos")]
COD_PARA_ROTULO = {cod: rot for cod, rot, _ in PERIODOS}
COD_ORDENADO = ["S3A200501", "S3A200502", "S3A200503"]

# Valor determinístico por (período, setor), para verificações fáceis.
_VALORES = {
    ("S3A200501", "17"): 90.71,
    ("S3A200501", "20"): 100.00,
    ("S3A200502", "17"): 86.02,
    ("S3A200502", "20"): 101.50,
    ("S3A200503", "17"): 95.30,
    ("S3A200503", "20"): 99.10,
}


def _meta_json() -> str:
    """This function returns sample metadata: 3 dimensions (time, geography, CAE)."""
    categoria_dim = {}
    for cod, rot, ordem in PERIODOS:
        categoria_dim[f"Dim_Num1_{cod}"] = [
            {
                "dim_num": "1",
                "cat_id": cod,
                "categ_cod": cod,
                "categ_dsg": rot,
                "categ_ord": ordem,
                "categ_nivel": "1",
            }
        ]
    categoria_dim["Dim_Num2_PT"] = [
        {
            "dim_num": "2",
            "cat_id": "PT",
            "categ_cod": "PT",
            "categ_dsg": "Portugal",
            "categ_ord": "1",
        }
    ]
    for cod, nome in SETORES:
        categoria_dim[f"Dim_Num3_{cod}"] = [
            {
                "dim_num": "3",
                "cat_id": cod,
                "categ_cod": cod,
                "categ_dsg": nome,
                "categ_ord": cod,
                "categ_nivel": "1",
            }
        ]
    node = {
        "IndicadorCod": "0011889",
        "IndicadorNome": "Índice de produção industrial",
        "Periodic": "Mensal",
        "PrimeiroPeriodo": "Janeiro de 2005",
        "UltimoPeriodo": "Março de 2005",
        "UnidadeMedida": "Índice",
        "Potencia10": "0",
        "PrecisaoDecimal": "2",
        "DataUltimaAtualizacao": "2005-04-01",
        "Dimensoes": {
            "Descricao_Dim": [
                {"dim_num": "1", "abrv": "Período de referência (Mês)"},
                {"dim_num": "2", "abrv": "Localização geográfica"},
                {"dim_num": "3", "abrv": "Atividade económica (CAE Rev. 3)"},
            ],
            "Categoria_Dim": [categoria_dim],
        },
        "Sucesso": ["OK"],
    }
    return json.dumps([node], ensure_ascii=False)


def _conjunto(
    titulo: str,
    *,
    varcd: str | None = None,
    metax: str | None = None,
    descricao: str | None = None,
) -> dict[str, Any]:
    """This function returns an INE dataset in the format of the dados.gov.pt udata API."""
    recursos = []
    if varcd is not None:
        recursos = [
            {"format": "json", "url": f"{BASE_URL}?op=2&varcd={varcd}&lang=PT"},
            {"format": "json", "url": f"{META_URL}?varcd={varcd}&lang=PT"},
        ]
    extras: dict[str, str] = {
        "source_description": "INE, Índice de preços na produção (Base 2021)",
        "last_period_available": "S3A202609",
        "last_update_remote": "20-10-2026",
    }
    if metax is not None:
        extras["metainfo_url"] = f"https://www.ine.pt/xurl/metax/{metax}"
    conjunto: dict[str, Any] = {
        "title": titulo,
        "page": f"https://dados.gov.pt/datasets/{titulo.lower().replace(' ', '-')}",
        "resources": recursos,
        "extras": extras,
    }
    if descricao is not None:
        conjunto["description"] = descricao
    return conjunto


# Duas páginas do catálogo: um código nos recursos, um só no metainfo_url, um
# conjunto sem código (ignorado) e um código repetido (contado uma vez).
CATALOGO = {
    1: {
        "data": [
            _conjunto(
                "Precos bruto",
                varcd="0011991",
                descricao="Índices de preços - bruto por Agrupamento industrial; Mensal\nhttps://www.ine.pt/xurl/indx/0011991",
            ),
            _conjunto("Producao bruto", metax="0011884"),
            _conjunto("Sem codigo"),
            _conjunto("Precos repetido", varcd="0011991"),
        ],
        "next_page": "https://dados.gov.pt/api/1/datasets/?page=2",
    },
    2: {"data": [_conjunto("Precos total", varcd="0011988")], "next_page": None},
}


class FakeAPI:
    """
    This class simulates ``pindica``/``pindicaMeta`` and the catalogue, recording the requests.

    Args:
        modo_lento: Se True, devolve só um período por pedido (força o modo
            período a período do cliente).
        confidencial: Se True, o setor 17 vem confidencial (sem valor).
    """

    def __init__(self, modo_lento: bool = False, confidencial: bool = False) -> None:
        """This method stores the simulation mode and starts with no recorded requests."""
        self.modo_lento = modo_lento
        self.confidencial = confidencial
        self.chamadas: list[dict[str, Any]] = []  # params de cada pedido a BASE_URL
        self.pesquisas: list[dict[str, Any]] = []  # params de cada pedido ao catálogo

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers a metadata or data request as the real API does."""
        if url == META_URL:
            return _meta_json()
        if url == CATALOGO_URL:
            self.pesquisas.append(dict(params))
            # O termo «nada» não encontra nenhum conjunto.
            if params["q"] == "nada":
                return json.dumps({"data": [], "next_page": None})
            return json.dumps(CATALOGO[params["page"]], ensure_ascii=False)
        assert url == BASE_URL
        self.chamadas.append(dict(params))

        dim1 = params.get("Dim1")
        codigos = (
            dim1.split(",") if dim1 else [COD_ORDENADO[-1]]
        )  # sem Dim1: só o último
        if self.modo_lento:
            codigos = codigos[:1]

        dim3 = params.get("Dim3")
        setores = dim3.split(",") if dim3 else [c for c, _ in SETORES]

        dados = {}
        for cod in codigos:
            rotulo = COD_PARA_ROTULO[cod]
            registos = []
            for scod, snome in SETORES:
                if scod not in setores:
                    continue
                rec: dict[str, Any] = {
                    "geocod": "PT",
                    "geodsg": "Portugal",
                    "dim_3": scod,
                    "dim_3_t": snome,
                }
                if self.confidencial and scod == "17":
                    rec.update(
                        {
                            "ind_string": "…",
                            "valor": None,
                            "sinal_conv": "…",
                            "sinal_conv_desc": "Dado confidencial",
                        }
                    )
                else:
                    v = _VALORES[cod, scod]
                    rec.update(
                        {
                            "ind_string": f"{v:.2f}".replace(".", ","),
                            "valor": f"{v:.2f}",
                        }
                    )
                registos.append(rec)
            dados[rotulo] = registos

        node = {
            "IndicadorCod": "0011889",
            "IndicadorDsg": "Índice de produção industrial",
            "Dados": dados,
            "Sucesso": ["OK"],
        }
        return json.dumps([node], ensure_ascii=False)


@pytest.fixture
def cliente() -> INEClient:
    """This function returns a client with zero pauses (it does not sleep in the tests)."""
    return INEClient(pausa=0, pausa_lento=0)


def _ligar(cliente: INEClient, fake: FakeAPI | FakeAPIAcumulado) -> None:
    """This function connects the client to the simulated API, replacing the HTTP access."""
    # Substituir o método na instância é o objetivo deste duplo de teste.
    cliente._get = fake.get  # type: ignore[method-assign]


class FakeAPIAcumulado:
    """
    This class simulates a monthly cumulative indicator (exports from January to a month).

    Como no INE: todos os períodos de um ano têm a mesma ``categ_ord`` (1 de
    janeiro), há um país com o código ``NA`` e a União Europeia tem um
    ``categ_cod`` diferente do ``cat_id``, que é o código dos filtros e dos
    dados. Um código que não seja um ``cat_id`` dá a resposta de erro do INE.
    """

    #: Código e rótulo de cada período; o valor em ES é a posição, vezes 100.
    PERIODOS: tuple[tuple[str, str], ...] = (
        ("S18A200510", "Janeiro a Outubro de 2005"),
        ("S18A200511", "Janeiro a Novembro de 2005"),
        ("S18A200512", "Janeiro a Dezembro de 2005"),
        ("S18A200601", "Janeiro de 2006"),
        ("S18A200602", "Janeiro a Fevereiro de 2006"),
    )
    #: ``cat_id``, ``categ_cod`` e nome de cada país de destino.
    PAISES = (
        ("ES", "ES", "Espanha"),
        ("NA", "NA", "Namíbia"),
        ("INTRA_UE", "INTRA_UE_2004", "União Europeia (2004 a 2006)"),
    )

    def __init__(self) -> None:
        """This method starts with no recorded requests."""
        self.chamadas: list[dict[str, Any]] = []

    def _meta(self) -> str:
        """This method returns the indicator's metadata."""
        categorias = {
            f"Dim_Num1_{cod}": [
                {
                    "dim_num": "1",
                    "cat_id": cod,
                    "categ_cod": cod,
                    "categ_dsg": rotulo,
                    "categ_ord": f"{cod[4:8]}0101",
                }
            ]
            for cod, rotulo in self.PERIODOS
        } | {
            f"Dim_Num2_{cat_id}": [
                {
                    "dim_num": "2",
                    "cat_id": cat_id,
                    "categ_cod": categ_cod,
                    "categ_dsg": nome,
                }
            ]
            for cat_id, categ_cod, nome in self.PAISES
        }
        node = {
            "IndicadorCod": "0002743",
            "IndicadorNome": "Exportações por país; Mensal acumulado",
            "Periodic": "Mensal acumulado",
            "UnidadeMedida": "Euro (€)",
            "Potencia10": "0",
            "Dimensoes": {
                "Descricao_Dim": [
                    {"dim_num": "1", "abrv": "Período (Mensal acumulado)"},
                    {"dim_num": "2", "abrv": "Local de destino"},
                ],
                "Categoria_Dim": [categorias],
            },
        }
        return json.dumps([node], ensure_ascii=False)

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers a metadata or data request as the real API does."""
        if url == META_URL:
            return self._meta()
        self.chamadas.append(dict(params))
        codigos = [cod for cod, _ in self.PERIODOS]
        paises = [cat_id for cat_id, _, _ in self.PAISES]
        # Um filtro vazio (Dim2=) devolve todas as categorias.
        pedidos = params["Dim1"].split(",")
        destinos = params["Dim2"].split(",") if params.get("Dim2") else paises
        if not {*pedidos, *destinos} <= {*codigos, *paises}:
            return _erro("(PT) Código(s) não válido(s) para o indicador")
        dados = {
            rotulo: [
                {
                    "geocod": pais,
                    "geodsg": nome,
                    "valor": str((codigos.index(cod) + 1) * 100 + paises.index(pais)),
                }
                for pais, _, nome in self.PAISES
                if pais in destinos
            ]
            for cod, rotulo in self.PERIODOS
            if cod in pedidos
        }
        return json.dumps(
            [{"IndicadorCod": "0002743", "Dados": dados}], ensure_ascii=False
        )


def _dim(md: Metadados, num: int) -> Dimensao:
    """This function returns dimension ``num``, failing the test if it does not exist."""
    dim = md.dimensao(num)
    assert dim is not None
    return dim


# --------------------------------------------------------------------------- #
# Utilitários puros
# --------------------------------------------------------------------------- #


def test_blocos() -> None:
    """This function checks that a sequence splits into consecutive blocks, the last possibly shorter."""
    assert list(_blocos([1, 2, 3, 4, 5], 2)) == [[1, 2], [3, 4], [5]]
    assert list(_blocos([], 3)) == []


def test_como_lista() -> None:
    """This function checks that None, a bare dict or a list normalise to a list."""
    assert _como_lista(None) == []
    assert _como_lista({"a": 1}) == [{"a": 1}]  # dict solto -> lista de um
    assert _como_lista([1, 2]) == [1, 2]
    # Um tuplo ou um conjunto de códigos é uma lista de códigos, não um código.
    assert _como_lista(("S3A200501", "S3A200502")) == ["S3A200501", "S3A200502"]
    assert _como_lista({"20", "17"}) == ["17", "20"]  # ordenado
    assert _como_lista(frozenset({"20", "17"})) == ["17", "20"]
    assert _como_lista("17") == ["17"]


def test_juntar() -> None:
    """This function checks that codes are joined with commas, as the API expects."""
    assert _juntar("17") == "17"
    assert _juntar(["17", "20"]) == "17,20"
    assert _juntar([17, 20]) == "17,20"
    assert _juntar(("17", "20")) == "17,20"
    assert _juntar({"20", "17"}) == "17,20"  # conjunto: sempre o mesmo pedido


# --------------------------------------------------------------------------- #
# Classes de dados
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Leitura da metainformação
# --------------------------------------------------------------------------- #


def test_metadados_parsing(cliente: INEClient) -> None:
    """This function checks that attributes and dimensions are read and time comes in chronological order."""
    _ligar(cliente, FakeAPI())
    md = cliente.metadados("0011889")
    assert md.varcd == "0011889"
    assert md.periodicidade == "Mensal"
    assert md.unidade == "Índice"
    nums = [d.num for d in md.dimensoes]
    assert nums == [1, 2, 3]
    assert _dim(md, 3).descricao.startswith("Atividade")
    # A dimensão temporal vem ordenada cronologicamente (apesar da ordem baralhada).
    assert [c.codigo for c in _dim(md, 1).categorias] == COD_ORDENADO
    assert _dim(md, 1).categorias[0].data == pd.Timestamp("2005-01-01")
    assert _dim(md, 3).codigos == ["17", "20"]


def test_metadados_aceita_blocos_soltos(
    cliente: INEClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that Descricao_Dim/Categoria_Dim are read when the API returns them as a dict, not a list."""
    node = json.loads(_meta_json())[0]
    node["Dimensoes"]["Descricao_Dim"] = node["Dimensoes"]["Descricao_Dim"][
        0
    ]  # dict solto
    node["Dimensoes"]["Categoria_Dim"] = node["Dimensoes"]["Categoria_Dim"][
        0
    ]  # dict solto
    resposta = json.dumps([node], ensure_ascii=False)
    monkeypatch.setattr(cliente, "_get", lambda url, params: resposta)
    md = cliente.metadados("0011889")
    # Só a dim 1 tem descrição agora, mas as categorias continuam a ser lidas.
    assert md.dim_tempo is not None
    assert len(md.dim_tempo.categorias) == 3


def test_periodos_e_titulo(cliente: INEClient) -> None:
    """This function checks that the periodos() and titulo() shortcuts rest on the metadata."""
    _ligar(cliente, FakeAPI())
    per = cliente.periodos("0011889")
    assert [c.codigo for c in per] == COD_ORDENADO
    assert cliente.titulo("0011889") == "Índice de produção industrial"


# --------------------------------------------------------------------------- #
# Obtenção dos dados e conversão para tidy
# --------------------------------------------------------------------------- #


def test_obter_multi_mode(cliente: INEClient) -> None:
    """This function checks that with several periods per request the series comes in a single request."""
    fake = FakeAPI(modo_lento=False)
    _ligar(cliente, fake)
    df = cliente.obter("0011889")
    # 3 períodos x 2 setores = 6 linhas, um só pedido de dados.
    assert len(df) == 6
    assert len(fake.chamadas) == 1
    assert list(df.columns) == [
        "varcd",
        "indicador",
        "periodo_cod",
        "periodo",
        "periodo_label",
        "geocod",
        "geodsg",
        "dim_3",
        "dim_3_t",
        "valor",
    ]
    linha = df[(df.periodo_cod == "S3A200501") & (df.dim_3 == "17")].iloc[0]
    assert linha["periodo"] == pd.Timestamp("2005-01-01")
    assert linha["valor"] == pytest.approx(90.71)
    assert linha["geocod"] == "PT"
    assert df["valor"].notna().all()


def test_obter_modo_lento(cliente: INEClient) -> None:
    """This function checks that the whole series is still fetched if the API gives only one period per request."""
    fake = FakeAPI(modo_lento=True)
    _ligar(cliente, fake)
    df = cliente.obter("0011889")
    assert sorted(df["periodo_cod"].unique()) == COD_ORDENADO
    assert len(df) == 6
    # 1 pedido de teste + 2 restantes, período a período.
    assert len(fake.chamadas) == 3


class FakeAPISoUltimo(FakeAPI):
    """This class is like ``FakeAPI`` (several periods per request), but only March has data."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers like ``FakeAPI``, without the periods before March."""
        txt = super().get(url, params)
        if url == META_URL:
            return txt
        node = json.loads(txt)
        node[0]["Dados"] = {
            k: v for k, v in node[0]["Dados"].items() if k == "Março de 2005"
        }
        return json.dumps(node, ensure_ascii=False)


def test_obter_so_ultimo_periodo_com_dados_nao_duplica(cliente: INEClient) -> None:
    """This function checks that a single period in the test, but not the first, means the API read the whole list."""
    fake = FakeAPISoUltimo()
    _ligar(cliente, fake)
    df = cliente.obter("0011889")
    # Março, 2 setores, sem linhas repetidas e sem pedidos período a período.
    assert len(df) == 2
    assert df["periodo_cod"].tolist() == ["S3A200503"] * 2
    assert len(fake.chamadas) == 1


_ROTULO_EN = {
    "Janeiro de 2005": "January 2005",
    "Fevereiro de 2005": "February 2005",
    "Março de 2005": "March 2005",
}


class FakeAPIBilingue(FakeAPI):
    """This class is like ``FakeAPI``, but with the period labels in English if lang=EN."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers like ``FakeAPI`` and translates the labels if ``lang`` is EN."""
        texto = super().get(url, params)
        if params.get("lang") != "EN":
            return texto
        for pt, en in _ROTULO_EN.items():
            texto = texto.replace(pt, en)
        return texto


def test_obter_lang_por_chamada_le_metadados_no_mesmo_idioma(
    cliente: INEClient,
) -> None:
    """This function checks that in a PT client, obter(lang='EN') links the EN labels to the right dates."""
    _ligar(cliente, FakeAPIBilingue())
    assert cliente.lang == "PT"
    df = cliente.obter("0011889", lang="EN")
    assert len(df) == 6
    assert sorted(df["periodo_cod"].unique()) == COD_ORDENADO
    assert sorted(df["periodo"].unique()) == [
        pd.Timestamp("2005-01-01"),
        pd.Timestamp("2005-02-01"),
        pd.Timestamp("2005-03-01"),
    ]
    linha = df[(df.periodo_cod == "S3A200502") & (df.dim_3 == "17")].iloc[0]
    assert linha["periodo_label"] == "February 2005"
    assert linha["valor"] == pytest.approx(86.02)
    # No formato tidy, cada (setor, data) aparece uma só vez.
    tidy = cliente.obter("0011889", lang="EN", tidy=True)
    assert not tidy.duplicated(subset=["dim_3", "date"]).any()


def test_obter_filtra_dimensao(cliente: INEClient) -> None:
    """This function checks that the filter on a non-time dimension is sent to the server."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.obter("0011889", dims={3: ["17"]})
    assert set(df["dim_3"].unique()) == {"17"}
    assert all(c.get("Dim3") == "17" for c in fake.chamadas)


def test_obter_fixa_periodos_com_dim1(cliente: INEClient) -> None:
    """This function checks that with dims[1] exactly the requested periods are fetched."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.obter("0011889", dims={1: ["S3A200501"]})
    assert df["periodo_cod"].unique().tolist() == ["S3A200501"]


@pytest.mark.parametrize("dims", [{3: []}, {1: []}, {3: ""}])
def test_obter_dims_vazio_recusa(cliente: INEClient, dims: dict[int, Any]) -> None:
    """This function checks that an empty code list gives ValueError, without requesting every category."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    with pytest.raises(ValueError, match=r"dims\[\d\] está vazio"):
        cliente.obter("0011889", dims=dims)
    assert fake.chamadas == []


def test_obter_recorta_janela(cliente: INEClient) -> None:
    """This function checks that the inicio and fim arguments trim the window of periods."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.obter("0011889", inicio="2005-02-01")
    assert df["periodo"].min() == pd.Timestamp("2005-02-01")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}

    df2 = cliente.obter("0011889", fim="2005-01-31")
    assert df2["periodo_cod"].unique().tolist() == ["S3A200501"]


@pytest.mark.parametrize(
    ("fim", "esperados"),
    [
        ("2005", {"S3A200501", "S3A200502", "S3A200503"}),
        ("2005-02", {"S3A200501", "S3A200502"}),
        ("2005-Q1", {"S3A200501", "S3A200502", "S3A200503"}),
        ("2005-02-15", {"S3A200501", "S3A200502"}),  # um dia: como antes
        ("2004", set()),
    ],
)
def test_obter_fim_cobre_o_periodo_inteiro(
    cliente: INEClient, fim: str, esperados: set[str]
) -> None:
    """This function checks that an end given as a year, quarter or month includes the whole period."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", fim=fim)
    assert set(df["periodo_cod"].unique()) == esperados if esperados else df.empty


def test_obter_fim_ano_com_dims_tempo(cliente: INEClient) -> None:
    """This function checks that with dims[1] the final trim of the result also covers the whole year."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", dims={1: ["S3A200502", "S3A200503"]}, fim="2005")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}


def test_obter_inicio_e_o_primeiro_dia_do_periodo(cliente: INEClient) -> None:
    """This function checks that a start given as a year or month counts from the first day (unchanged)."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", inicio="2005-02")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}
    assert len(cliente.obter("0011889", inicio="2005")["periodo_cod"].unique()) == 3


def test_inicio_depois_de_fim_nao_apaga_o_ficheiro(
    cliente: INEClient, tmp_path: Path
) -> None:
    """This function checks that exchanged dates are refused before any request and leave an earlier file as it was."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    destino = cliente.to_parquet(
        tmp_path / "ipi.parquet", "0011889", inicio="2005-02", fim="2005"
    )
    antes, pedidos = destino.read_bytes(), len(fake.chamadas)
    assert set(pd.read_parquet(destino)["periodo_cod"]) == {"S3A200502", "S3A200503"}
    with pytest.raises(ValueError, match=r"inicio \(2005-03\) é posterior a fim"):
        cliente.to_parquet(destino, "0011889", inicio="2005-03", fim="2005-02")
    assert destino.read_bytes() == antes
    assert len(fake.chamadas) == pedidos
    # O mesmo mês nos dois limites é uma janela de um mês.
    df = cliente.obter("0011889", inicio="2005-02", fim="2005-02")
    assert df["periodo_cod"].unique().tolist() == ["S3A200502"]


def test_obter_limites_aaaamm(cliente: INEClient) -> None:
    """This function checks that six-digit ``inicio``/``fim`` trim the month, not an AAMMDD day."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", fim="200502")
    assert set(df["periodo_cod"].unique()) == {"S3A200501", "S3A200502"}
    df = cliente.obter("0011889", inicio="200502")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}
    # Com dims[1], o recorte do resultado também lê o mês.
    df = cliente.obter("0011889", dims={1: ["S3A200501", "S3A200503"]}, inicio="200502")
    assert df["periodo_cod"].unique().tolist() == ["S3A200503"]


@pytest.mark.parametrize(
    ("janela", "esperados"),
    [
        ({"inicio": "2005-11", "fim": "2006-01"}, ["200511", "200512", "200601"]),
        ({"inicio": "2005-11", "fim": "2005-11"}, ["200511"]),
        ({"inicio": "2006-02"}, ["200602"]),
        ({"fim": "2005-10"}, ["200510"]),
        ({"inicio": "2005", "fim": "2005"}, ["200510", "200511", "200512"]),
        # Com dims[1], a janela recorta o resultado.
        (
            {"dims": {1: ["S18A200510", "S18A200512"]}, "inicio": "2005-11"},
            ["200512"],
        ),
    ],
)
def test_obter_acumulado_recorta_pelo_ultimo_mes(
    cliente: INEClient, janela: dict[str, Any], esperados: list[str]
) -> None:
    """This function checks that a window picks cumulative periods by their last month, not by the year."""
    _ligar(cliente, FakeAPIAcumulado())
    df = cliente.obter("0002743", **janela)
    assert df["periodo_cod"].unique().tolist() == [f"S18A{m}" for m in esperados]
    assert df["periodo"].dt.strftime("%Y%m").unique().tolist() == esperados


def test_metadados_dao_os_codigos_dos_filtros(cliente: INEClient) -> None:
    """This function checks that the metadata's codes are those of the filters and the rows (``cat_id``)."""
    _ligar(cliente, FakeAPIAcumulado())
    md = cliente.metadados("0002743")
    assert _dim(md, 2).codigos == ["ES", "NA", "INTRA_UE"]
    df = cliente.obter("0002743", dims={2: _dim(md, 2).codigos}, metadados=md)
    assert set(df["geocod"]) == set(_dim(md, 2).por_codigo())


def test_obter_confidencial(cliente: INEClient) -> None:
    """This function checks that confidential cells become NaN, with the reason in sinal_conv_desc."""
    fake = FakeAPI(confidencial=True)
    _ligar(cliente, fake)
    df = cliente.obter("0011889")
    assert "sinal_conv_desc" in df.columns
    conf = df[df.dim_3 == "17"]
    assert conf["valor"].isna().all()
    assert (conf["sinal_conv_desc"] == "Dado confidencial").all()
    # O outro setor mantém-se numérico.
    assert df[df.dim_3 == "20"]["valor"].notna().all()


def test_tidy_sem_dados_devolve_vazio(cliente: INEClient) -> None:
    """This function checks that a node without 'Dados' gives an empty DataFrame."""
    _ligar(cliente, FakeAPI())
    meta = cliente.metadados("0011889")
    assert cliente._tidy({"Dados": {}}, meta).empty
    assert cliente._tidy({}, meta).empty


def test_node_desembrulha_lista() -> None:
    """This function checks that a one-object list is unwrapped and answers without an object are rejected."""
    assert INEClient._node('{"a": 1}') == {"a": 1}
    assert INEClient._node('[{"a": 1}]') == {"a": 1}
    with pytest.raises(ValueError, match="sem objeto"):
        INEClient._node("[]")


# --------------------------------------------------------------------------- #
# Pesquisa no catálogo dados.gov.pt
# --------------------------------------------------------------------------- #


def test_procurar_extrai_codigos_e_pagina(cliente: INEClient) -> None:
    """This function checks that the varcd is read from the resources or metainfo_url, repeats are skipped and pages followed."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.procurar("preços na produção")
    assert list(df.columns) == [
        "varcd",
        "nome",
        "fonte",
        "ultimo_periodo",
        "atualizado",
        "url",
    ]
    assert df["varcd"].tolist() == ["0011991", "0011884", "0011988"]
    # Nome: 1.ª linha da descrição; sem descrição, o título do conjunto.
    assert (
        df["nome"].iloc[0]
        == "Índices de preços - bruto por Agrupamento industrial; Mensal"
    )
    assert df["nome"].iloc[1] == "Producao bruto"
    assert df["ultimo_periodo"].iloc[0] == "S3A202609"
    assert df["url"].iloc[2].startswith("https://dados.gov.pt/datasets/")
    # Só conjuntos do INE, duas páginas pedidas e nenhum pedido à API do INE.
    assert [p["page"] for p in fake.pesquisas] == [1, 2]
    assert all(p["organization"] == CATALOGO_ORG_INE for p in fake.pesquisas)
    assert fake.chamadas == []


def test_procurar_para_no_maximo(cliente: INEClient) -> None:
    """This function checks that with max_resultados reached on the 1st page the next one is not requested."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.procurar("preços", max_resultados=2)
    assert df["varcd"].tolist() == ["0011991", "0011884"]
    assert len(fake.pesquisas) == 1


def test_procurar_sem_resultados(cliente: INEClient) -> None:
    """This function checks that no results give an empty DataFrame, already with the columns."""
    _ligar(cliente, FakeAPI())
    df = cliente.procurar("nada")
    assert df.empty
    assert "varcd" in df.columns


@pytest.mark.parametrize(
    ("resposta", "padrao"),
    [
        ("<html>erro</html>", "não é JSON"),
        ('{"total": 0}', "sem a lista"),
        ("[]", "sem a lista"),
    ],
)
def test_procurar_resposta_invalida(
    cliente: INEClient, resposta: str, padrao: str
) -> None:
    """This function checks that a catalogue answer outside the udata format is a ValueError."""
    cliente._get = lambda url, params: resposta  # type: ignore[method-assign]
    with pytest.raises(ValueError, match=padrao):
        cliente.procurar("x")


def test_linha_catalogo_ignora_registos_estranhos() -> None:
    """This function checks that records that are not datasets, or with invalid extras/resources, do not fail."""
    assert _linha_catalogo("texto") is None
    assert _linha_catalogo({"title": "x", "extras": "?", "resources": ["?"]}) is None


# --------------------------------------------------------------------------- #
# Limites de pedidos e retentativas
# --------------------------------------------------------------------------- #


class _Resposta:
    """This class is a minimal HTTP response, with what ``INEClient._get`` uses."""

    encoding: str | None = None

    def __init__(
        self,
        estado: int = 200,
        texto: str = "{}",
        cabecalhos: dict[str, str] | None = None,
    ) -> None:
        """This method stores the status, the body and the headers."""
        self.status_code = estado
        self.text = texto
        self.headers = cabecalhos or {}

    def raise_for_status(self) -> None:
        """This method fails on error statuses, as requests does."""
        if self.status_code >= 400:
            msg = f"HTTP {self.status_code}"
            raise requests.HTTPError(msg)


class _Sessao:
    """This class is a fake session that counts the requests without touching the network."""

    def __init__(self, respostas: list[_Resposta] | None = None) -> None:
        """This method starts with no requests; it serves ``respostas`` in order, then 200."""
        self.registo: list[tuple[str, dict[str, Any], object]] = []
        self.cabecalhos: list[dict[str, str] | None] = []
        self.respostas = list(respostas or [])
        self.headers: dict[str, str] = {}

    @property
    def pedidos(self) -> int:
        """This method returns the number of requests made."""
        return len(self.registo)

    def get(
        self,
        url: str,
        params: dict[str, Any],
        timeout: object,
        headers: dict[str, str] | None = None,
    ) -> _Resposta:
        """This method records the request and returns the next response."""
        self.registo.append((url, params, timeout))
        self.cabecalhos.append(headers)
        return self.respostas.pop(0) if self.respostas else _Resposta()


class _Relogio:
    """This class is a fake clock: ``time.sleep`` advances ``time.monotonic`` and is recorded."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """This method replaces the clock (the client's and wrapkit's, which are the same)."""
        self.agora = 100.0
        self.dormidas: list[float] = []
        monkeypatch.setattr("ine.client.time.monotonic", lambda: self.agora)
        monkeypatch.setattr("ine.client.time.sleep", self.dormir)
        # Esperas exatas nas retentativas, sem a variação aleatória.
        monkeypatch.setattr("wrapkit.http._jitter", lambda: 1.0)

    def dormir(self, segundos: float) -> None:
        """This method advances the clock and records the pause."""
        self.dormidas.append(segundos)
        self.agora += max(segundos, 0.0)


def _cliente(sessao: _Sessao, **kwargs: Any) -> INEClient:
    """This function returns a client over the fake session (which has only the get the client uses)."""
    return INEClient(session=sessao, **kwargs)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]


def test_limites_publicados() -> None:
    """This function checks that INE allows 15 requests per second (the published minimum) and the catalogue 1."""
    assert LIMITE_INE.requests_per_second == 15
    assert LIMITE_INE.interval == pytest.approx(1 / 15)
    assert "ine_api_db" in LIMITE_INE.source
    assert LIMITE_CATALOGO.interval == pytest.approx(1.0)
    assert "sem limite publicado" in LIMITE_CATALOGO.source


@pytest.mark.parametrize(
    ("intervalo", "ine", "catalogo"),
    [
        (0.5, 0.5, 1.0),  # por omissão: mais lento do que o limite do INE
        (None, 1 / 15, 1.0),  # None usa o limite, não o desliga
        (0.0, 1 / 15, 1.0),  # 0 também já não desliga
        (1 / 15, 1 / 15, 1.0),  # exatamente o limite
        (2.0, 2.0, 2.0),  # mais lento: vale também para o catálogo
    ],
)
def test_intervalo_respeita_os_limites(
    intervalo: float | None, ine: float, catalogo: float
) -> None:
    """This function checks that the interval can slow down, never speed up or switch off the limit."""
    cliente = INEClient(intervalo_min=intervalo)
    assert cliente._throttle_for(META_URL).interval == pytest.approx(ine)
    assert cliente._throttle_for(BASE_URL).interval == pytest.approx(ine)
    assert cliente._throttle_for(CATALOGO_URL).interval == pytest.approx(catalogo)


def test_um_limitador_por_servidor_com_a_sua_chave() -> None:
    """This function checks that each server has its own budget, keyed by the server's name."""
    cliente = INEClient()
    ine = cliente._throttle_for(META_URL)
    catalogo = cliente._throttle_for(CATALOGO_URL)
    assert ine is cliente._throttle
    assert ine is cliente._throttle_for(BASE_URL)
    assert catalogo is not ine
    assert catalogo is cliente._throttle_for(f"{CATALOGO_URL}?page=2")  # um só
    assert ine._state is Throttle(key="www.ine.pt")._state
    assert catalogo._state is Throttle(key="dados.gov.pt")._state
    assert catalogo.limit is LIMITE_CATALOGO
    assert catalogo.within is None  # o catálogo não conta no orçamento do INE
    # Dois clientes partilham o orçamento do catálogo.
    assert INEClient()._throttle_for(CATALOGO_URL)._state is catalogo._state


def test_intervalo_mais_rapido_que_o_limite_falha() -> None:
    """This function checks that asking INE for more than 15 requests per second raises RateLimitError."""
    with pytest.raises(RateLimitError, match="exceeds the provider's limit"):
        INEClient(intervalo_min=0.05)


@pytest.mark.parametrize(
    ("intervalo", "passos", "esperas"),
    [
        # 0,2 s depois do 1.º pedido faltam 0,3 s; 1 s depois não falta nada.
        (0.5, [0.2, 1.0], [0.3]),
        # Com 0 vale o limite do INE: 1/15 s entre pedidos.
        (0.0, [0.0, 0.0], [1 / 15, 1 / 15]),
    ],
)
def test_intervalo_minimo_entre_pedidos(
    monkeypatch: pytest.MonkeyPatch,
    intervalo: float,
    passos: list[float],
    esperas: list[float],
) -> None:
    """This function checks that each request waits what is left of the minimum interval since the previous one."""
    relogio = _Relogio(monkeypatch)
    sessao = _Sessao()
    cliente = _cliente(sessao, intervalo_min=intervalo)
    cliente._get(META_URL, {"varcd": "1"})
    for passo in passos:
        relogio.agora += passo
        cliente._get(META_URL, {"varcd": "1"})
    assert sessao.pedidos == 1 + len(passos)
    assert relogio.dormidas == pytest.approx(esperas)


def test_clientes_partilham_o_orcamento_do_servidor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that two clients in the same process count against the same INE limit."""
    relogio = _Relogio(monkeypatch)
    _cliente(_Sessao())._get(META_URL, {"varcd": "1"})
    _cliente(_Sessao())._get(BASE_URL, {"varcd": "1"})
    assert relogio.dormidas == pytest.approx([0.5])


def test_catalogo_tem_limite_proprio(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that dados.gov.pt waits 1 s between requests, apart from INE."""
    relogio = _Relogio(monkeypatch)
    cliente = _cliente(_Sessao())
    cliente._get(CATALOGO_URL, {"q": "x"})
    cliente._get(META_URL, {"varcd": "1"})  # outro servidor: não espera
    cliente._get(CATALOGO_URL, {"q": "x"})
    assert relogio.dormidas == pytest.approx([1.0])


def test_paginas_do_catalogo_esperam_pelo_limite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """This function checks that each page of ``procurar`` goes through the catalogue's rate limiter."""
    relogio = _Relogio(monkeypatch)
    conjunto = {
        "title": "x",
        "resources": [{"url": f"{BASE_URL}?op=2&varcd=0000001"}],
    }
    outro = {
        "title": "y",
        "resources": [{"url": f"{BASE_URL}?op=2&varcd=0000002"}],
    }
    paginas = [
        _Resposta(texto=json.dumps({"data": [conjunto], "next_page": "p2"})),
        _Resposta(texto=json.dumps({"data": [outro], "next_page": None})),
    ]
    sessao = _Sessao(paginas)
    df = _cliente(sessao).procurar("x")
    assert list(df["varcd"]) == ["0000001", "0000002"]
    assert sessao.pedidos == 2
    assert relogio.dormidas == pytest.approx([1.0])


def test_retentativas_esperam_pelo_limitador(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a retry without its own wait still waits for the minimum interval."""
    relogio = _Relogio(monkeypatch)
    sessao = _Sessao([_Resposta(503), _Resposta(503)])
    texto = _cliente(sessao, backoff=0.0)._get(META_URL, {"varcd": "1"})
    assert texto == "{}"
    assert sessao.pedidos == 3
    # Cada retentativa: a espera da política (0 s) e o resto do intervalo (0,5 s).
    assert relogio.dormidas == pytest.approx([0.0, 0.5, 0.0, 0.5])


def test_retry_after_e_cumprido(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that a 429 with Retry-After waits what the server asks, in full."""
    relogio = _Relogio(monkeypatch)
    sessao = _Sessao([_Resposta(429, cabecalhos={"Retry-After": "45"})])
    _cliente(sessao)._get(META_URL, {"varcd": "1"})
    assert sessao.pedidos == 2
    assert relogio.dormidas == pytest.approx([45.0])


def test_erro_persistente_falha(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that once the retries run out the HTTP error reaches the caller."""
    relogio = _Relogio(monkeypatch)
    sessao = _Sessao([_Resposta(500) for _ in range(3)])
    with pytest.raises(requests.HTTPError, match="500"):
        _cliente(sessao, tentativas=2, backoff=1.0)._get(META_URL, {"varcd": "1"})
    assert sessao.pedidos == 3
    assert relogio.dormidas == pytest.approx([1.0, 2.0])


def test_tempos_de_espera() -> None:
    """This function checks that the (connect, read) pair reaches requests and can be changed later."""
    sessao = _Sessao()
    cliente = _cliente(sessao)
    assert (cliente.connect_timeout, cliente.timeout) == (20, 120)
    cliente._get(META_URL, {"varcd": "1"})
    cliente.timeout = (5, 30)
    assert (cliente.connect_timeout, cliente.timeout) == (5, 30)
    cliente._get(META_URL, {"varcd": "1"})
    cliente.timeout = 60
    assert (cliente.connect_timeout, cliente.timeout) == (None, 60)
    cliente._get(META_URL, {"varcd": "1"})
    assert [r[2] for r in sessao.registo] == [(20, 120), (5, 30), 60]


def test_retry_pode_ser_substituido(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the ``retry`` rules apply to the next requests."""
    _Relogio(monkeypatch)
    cliente = _cliente(_Sessao(), tentativas=3, backoff=0.5)
    assert cliente.retry.max_retries == 3
    assert cliente.retry.backoff == pytest.approx(0.5)
    assert cliente.retry.statuses == frozenset({429, 500, 502, 503, 504})
    sessao = _Sessao([_Resposta(503), _Resposta(503)])
    cliente.session = sessao  # type: ignore[assignment]  # ty: ignore[invalid-assignment]
    cliente.retry = RetryPolicy(max_retries=0)
    with pytest.raises(requests.HTTPError, match="503"):
        cliente._get(META_URL, {"varcd": "1"})
    assert sessao.pedidos == 1


def test_user_agent_do_pacote() -> None:
    """This function checks that a session without its own User-Agent sends the package's."""
    sessao = _Sessao()
    cliente = _cliente(sessao)
    cliente._get(META_URL, {"varcd": "1"})
    assert sessao.cabecalhos == [{"User-Agent": cliente.user_agent}]
    assert "ine-pt-client/" in cliente.user_agent


def test_sessao_com_user_agent_proprio_mantem_o() -> None:
    """This function checks that a session with its own User-Agent keeps it (force_user_agent off)."""
    sessao = _Sessao()
    sessao.headers["User-Agent"] = "a-minha-app/1.0"
    _cliente(sessao)._get(META_URL, {"varcd": "1"})
    assert sessao.cabecalhos == [None]


def test_repr() -> None:
    """This function checks that ``repr`` shows the language and the timeouts."""
    assert repr(INEClient()) == "INEClient(lang='PT', timeout=120, connect_timeout=20)"


# --------------------------------------------------------------------------- #
# Teste opcional contra a API real (desmarcado por omissão; -m live)
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# Respostas de erro do INE (Sucesso/Falso) e pedidos sem dados
# --------------------------------------------------------------------------- #

# Resposta real do INE a um indicador inexistente (HTTP 200, sondada em 2026-12-11).
_ERRO_INDICADOR = json.dumps(
    [
        {
            "Sucesso": {
                "Falso": [
                    {
                        "IndicadorCod": "9999999",
                        "Lingua": "PT",
                        "DataExtracao": "2026-12-11T15:13:24.950Z",
                        "Msg": "(PT) O código do indicador não existe. / (EN) The indicator code does not exist.",
                        "Cod": "1",
                    }
                ]
            }
        }
    ],
    ensure_ascii=False,
)


def _erro(msg: str, cod: str = "4") -> str:
    """This function returns an INE error answer (``Sucesso``/``Falso``) with ``Msg`` and ``Cod``."""
    return json.dumps(
        [{"Sucesso": {"Falso": [{"IndicadorCod": "0011889", "Msg": msg, "Cod": cod}]}}],
        ensure_ascii=False,
    )


class FakeAPIErros(FakeAPI):
    """
    This class is like ``FakeAPI``, but answers invalid codes as INE does.

    O indicador 9999999 não existe; um período fora da metainformação em
    ``Dim1`` ou o setor 99 em ``Dim3`` dão a resposta de erro do INE.
    """

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers invalid codes with INE's error; the rest like ``FakeAPI``."""
        if params.get("varcd") == "9999999":
            return _ERRO_INDICADOR
        if url == BASE_URL:
            dim1 = str(params.get("Dim1") or "")
            if dim1 and not set(dim1.split(",")) <= set(COD_PARA_ROTULO):
                self.chamadas.append(dict(params))
                return _erro("(PT) Código(s) em Dim1 não válido(s)")
            if params.get("Dim3") == "99":
                self.chamadas.append(dict(params))
                return _erro("(PT) Código(s) em Dim3 não válido(s)")
        return super().get(url, params)


def test_node_resposta_de_erro_levanta() -> None:
    """This function checks that a Sucesso/Falso answer is a ValueError with INE's message."""
    with pytest.raises(ValueError, match="O código do indicador não existe") as exc:
        INEClient._node(_ERRO_INDICADOR)
    assert "Cod 1" in str(exc.value)
    # Um pedido válido (Verdadeiro, ou sem Sucesso) passa, com ou sem dados.
    ok = '[{"Dados": {}, "Sucesso": {"Verdadeiro": [{"Msg": "OK"}]}}]'
    assert INEClient._node(ok)["Dados"] == {}


def test_mensagem_erro_ine() -> None:
    """This function checks that each record's Msg and Cod are joined and odd records tolerated."""
    assert _mensagem_erro_ine([{"Msg": "A", "Cod": "4"}, {"Msg": "B"}, "x"]) == (
        "o INE recusou o pedido: A (Cod 4); B"
    )
    assert _mensagem_erro_ine([]) == "o INE recusou o pedido: sem mensagem"


def test_indicador_inexistente_levanta(cliente: INEClient) -> None:
    """This function checks that metadados, titulo, periodos and obter raise instead of returning empty."""
    fake = FakeAPIErros()
    _ligar(cliente, fake)
    for chamar in (
        lambda: cliente.metadados("9999999"),
        lambda: cliente.titulo("9999999"),
        lambda: cliente.periodos("9999999"),
        lambda: cliente.obter("9999999"),
    ):
        with pytest.raises(ValueError, match="O código do indicador não existe"):
            chamar()
    assert fake.chamadas == []


def test_obter_periodo_invalido_no_bloco_levanta(cliente: INEClient) -> None:
    """This function checks that an invalid period in a block raises at once, without switching to slow mode."""
    fake = FakeAPIErros()
    _ligar(cliente, fake)
    with pytest.raises(ValueError, match=r"Dim1 não válido"):
        cliente.obter("0011889", dims={1: ["S3A200501", "S3A209901"]})
    assert [c["Dim1"] for c in fake.chamadas] == ["S3A200501,S3A209901"]


def test_obter_categoria_invalida_falha_logo(cliente: INEClient) -> None:
    """
    This function checks that a wrong category code fails on the 1st request, not period by period.

    Antes, a resposta de erro passava por «sem dados» e o cliente pedia a série
    toda período a período (mais de 5 minutos no INE real).
    """
    fake = FakeAPIErros()
    _ligar(cliente, fake)
    with pytest.raises(ValueError, match=r"Dim3 não válido"):
        cliente.obter("0011889", dims={3: ["99"]}, inicio="2005-01")
    assert len(fake.chamadas) == 1


class FakeAPIVazia(FakeAPI):
    """This class simulates a valid request without data: ``Verdadeiro`` and an empty ``Dados``."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers the metadata like ``FakeAPI`` and the data with no data."""
        if url == META_URL:
            return super().get(url, params)
        self.chamadas.append(dict(params))
        return json.dumps(
            [{"IndicadorCod": "0011889", "Dados": {}, "Sucesso": {"Verdadeiro": []}}]
        )


@pytest.mark.parametrize(
    ("inicio", "fim"),
    [("2005-01", None), (None, "2005-03"), ("2005", "2005")],
)
def test_obter_sem_dados_com_janela_devolve_vazio(
    cliente: INEClient, inicio: str | None, fim: str | None
) -> None:
    """This function checks that with no rows in any request, inicio/fim give an empty result, not KeyError 'periodo'."""
    _ligar(cliente, FakeAPIVazia())
    assert cliente.obter("0011889", inicio=inicio, fim=fim).empty
    df = cliente.obter("0011889", dims={1: ["S3A200501"]}, inicio=inicio, fim=fim)
    assert df.empty
    tidy = cliente.obter("0011889", tidy=True, inicio=inicio, fim=fim)
    assert tidy.empty
    assert {"date", "value", "unit"} <= set(tidy.columns)


class FakeAPIMultiVazio(FakeAPI):
    """This class simulates a multi-period request that comes back empty while a single period brings data."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method empties ``Dados`` when ``Dim1`` has more than one period."""
        txt = super().get(url, params)
        if url == META_URL or "," not in str(params.get("Dim1") or ""):
            return txt
        node = json.loads(txt)
        node[0]["Dados"] = {}
        return json.dumps(node, ensure_ascii=False)


def test_obter_bloco_vazio_nao_salta_periodos(cliente: INEClient) -> None:
    """
    This function checks that a 1st block without data requests all its periods, including the first.

    Antes pedia só ``bloco[1:]`` e janeiro perdia-se.
    """
    fake = FakeAPIMultiVazio()
    _ligar(cliente, fake)
    df = cliente.obter("0011889")
    assert sorted(df["periodo_cod"].unique()) == COD_ORDENADO
    assert len(df) == 6
    assert [c["Dim1"] for c in fake.chamadas] == [
        "S3A200501,S3A200502,S3A200503",
        *COD_ORDENADO,
    ]


def test_obter_bloco_vazio_volta_a_testar_o_modo(cliente: INEClient) -> None:
    """This function checks that a block without data does not fix the slow mode: the next block tests again."""
    fake = FakeAPISoUltimo()  # janeiro e fevereiro sem dados; março com dados
    _ligar(cliente, fake)
    df = cliente.obter("0011889", tam_bloco=2)
    assert df["periodo_cod"].unique().tolist() == ["S3A200503"]
    # Bloco 1 (vazio): o teste e os seus 2 períodos; bloco 2: um só pedido.
    assert [c["Dim1"] for c in fake.chamadas] == [
        "S3A200501,S3A200502",
        "S3A200501",
        "S3A200502",
        "S3A200503",
    ]


def test_por_pedir_nunca_salta_um_periodo() -> None:
    """This function checks that the periods the test did not bring come in order, the first included."""
    rotulos = {"a": "A", "b": "B", "c": "C"}
    # Só o primeiro veio (API sem vários períodos por pedido): os restantes.
    assert _por_pedir(["a", "b", "c"], {"A"}, rotulos) == ["b", "c"]
    # Nada veio: todos, incluindo o primeiro.
    assert _por_pedir(["a", "b", "c"], set(), rotulos) == ["a", "b", "c"]
    # Um bloco de um período já foi pedido sozinho.
    assert _por_pedir(["a"], set(), rotulos) == []
    # Sem rótulo conhecido: o primeiro conta como recebido se veio algum período.
    assert _por_pedir(["x", "y"], {"X"}, {}) == ["y"]
    assert _por_pedir(["x", "y"], set(), {}) == ["x", "y"]


def test_obter_aceita_tuplo_e_conjunto(cliente: INEClient) -> None:
    """This function checks that codes in a tuple or set are sent as a list, not as their repr."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.obter("0011889", dims={1: ("S3A200501", "S3A200502"), 3: {"20", "17"}})
    assert sorted(df["periodo_cod"].unique()) == ["S3A200501", "S3A200502"]
    assert [(c["Dim1"], c["Dim3"]) for c in fake.chamadas] == [
        ("S3A200501,S3A200502", "17,20")
    ]
    fake.chamadas.clear()
    df = cliente.obter("0011889", dims={1: {"S3A200503", "S3A200501"}})
    assert fake.chamadas[0]["Dim1"] == "S3A200501,S3A200503"
    assert sorted(df["periodo_cod"].unique()) == ["S3A200501", "S3A200503"]
    with pytest.raises(ValueError, match="está vazio"):
        cliente.obter("0011889", dims={3: frozenset()})


@pytest.mark.parametrize(
    "criar",
    [
        pd.Series,
        pd.Index,
        np.array,
        dict.fromkeys,
        lambda cods: dict.fromkeys(cods).keys(),
        lambda cods: (c for c in cods),
    ],
    ids=["Series", "Index", "array", "dict", "dict_keys", "gerador"],
)
def test_obter_aceita_qualquer_colecao_de_codigos(
    cliente: INEClient, criar: Callable[[list[str]], Any]
) -> None:
    """This function checks that any collection is a list of codes, and an empty one is refused in any dimension."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    dims = {1: criar(["S3A200501", "S3A200502"]), 3: criar(["20", "17"])}
    assert len(cliente.obter("0011889", dims=dims)) == 4
    assert [(c["Dim1"], c["Dim3"]) for c in fake.chamadas] == [
        ("S3A200501,S3A200502", "20,17")
    ]
    for num in (1, 3):
        with pytest.raises(ValueError, match=rf"dims\[{num}\] está vazio"):
            cliente.obter("0011889", dims={num: criar([])})
    assert len(fake.chamadas) == 1


def test_obter_metadados_de_outro_idioma_sao_relidos(cliente: INEClient) -> None:
    """This function checks that with PT metadata and lang="EN" the metadata is read again, giving the right dates."""
    fake = FakeAPIBilingue()
    _ligar(cliente, fake)
    md_pt = cliente.metadados("0011889")
    assert md_pt.lang == "PT"
    df = cliente.obter("0011889", metadados=md_pt, lang="EN")
    assert sorted(df["periodo_cod"].unique()) == COD_ORDENADO
    assert sorted(df["periodo"].unique()) == [
        pd.Timestamp("2005-01-01"),
        pd.Timestamp("2005-02-01"),
        pd.Timestamp("2005-03-01"),
    ]
    assert len(fake.chamadas) == 1  # vários períodos por pedido, com os rótulos EN


def test_obter_metadados_no_mesmo_idioma_nao_sao_relidos(
    cliente: INEClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that in the same language (or with no known language) the given metadata is used."""
    _ligar(cliente, FakeAPIBilingue())
    md_en = cliente.metadados("0011889", lang="en")
    md_sem = cliente.metadados("0011889")
    md_sem.lang = None

    def proibido(*_a: object, **_k: object) -> Metadados:
        pytest.fail("não devia reler a metainformação")

    monkeypatch.setattr(cliente, "metadados", proibido)
    assert len(cliente.obter("0011889", metadados=md_en, lang="EN")) == 6
    assert len(cliente.obter("0011889", metadados=md_sem)) == 6


@pytest.mark.parametrize("modo_lento", [False, True])
def test_obter_blocos_seguintes_usam_o_modo_detetado(
    cliente: INEClient, modo_lento: bool
) -> None:
    """This function checks that after the 1st block the next ones follow the detected mode, without a new test."""
    fake = FakeAPI(modo_lento=modo_lento)
    _ligar(cliente, fake)
    df = cliente.obter("0011889", tam_bloco=2)
    assert sorted(df["periodo_cod"].unique()) == COD_ORDENADO
    assert len(df) == 6
    esperado = (
        ["S3A200501,S3A200502", "S3A200502", "S3A200503"]
        if modo_lento
        else ["S3A200501,S3A200502", "S3A200503"]
    )
    assert [c["Dim1"] for c in fake.chamadas] == esperado
