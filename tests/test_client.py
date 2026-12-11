"""Testes do cliente genérico do INE (``ine.client``).

Os testes principais não tocam na rede: simulam as respostas da API ao nível de
``INEClient._get``, com JSON no formato real (observado em ``pindica.jsp`` e
``pindicaMeta.jsp``). Há ainda um teste opcional contra a API real, marcado
``live`` e excluído por omissão (corre com ``uv run pytest -m live``).
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

import pandas as pd
import pytest
import requests
from wrapkit.http import RateLimitError

from ine import (
    BASE_URL,
    CATALOGO_URL,
    LIMITE_CATALOGO,
    LIMITE_INE,
    META_URL,
    Categoria,
    Dimensao,
    INEClient,
    Metadados,
    parse_periodo,
    sem_acentos,
    to_number,
)
from ine.client import (
    CATALOGO_ORG_INE,
    _blocos,
    _como_lista,
    _fim_do_periodo,
    _inicio_do_periodo,
    _juntar,
    _linha_catalogo,
    _mensagem_erro_ine,
    _por_pedir,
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
    """Metainformação de exemplo: 3 dimensões (tempo, geografia, CAE)."""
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
    """Um conjunto de dados do INE no formato da API udata de dados.gov.pt."""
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
    """Simula ``pindica``/``pindicaMeta`` e o catálogo, registando os pedidos.

    Args:
        modo_lento: Se True, devolve só um período por pedido (força o modo
            período a período do cliente).
        confidencial: Se True, o setor 17 vem confidencial (sem valor).
    """

    def __init__(self, modo_lento: bool = False, confidencial: bool = False) -> None:
        """Guarda o modo de simulação e começa sem pedidos registados."""
        self.modo_lento = modo_lento
        self.confidencial = confidencial
        self.chamadas: list[dict[str, Any]] = []  # params de cada pedido a BASE_URL
        self.pesquisas: list[dict[str, Any]] = []  # params de cada pedido ao catálogo

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde como a API real a um pedido de metainformação ou de dados."""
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
    """Cliente com pausas a zero (não dorme nos testes)."""
    return INEClient(pausa=0, pausa_lento=0)


def _ligar(cliente: INEClient, fake: FakeAPI) -> None:
    """Liga o cliente à API simulada, substituindo o acesso HTTP."""
    # Substituir o método na instância é o objetivo deste duplo de teste.
    cliente._get = fake.get  # type: ignore[method-assign]


def _dim(md: Metadados, num: int) -> Dimensao:
    """Devolve a dimensão ``num``, falhando o teste se não existir."""
    dim = md.dimensao(num)
    assert dim is not None
    return dim


# --------------------------------------------------------------------------- #
# Utilitários puros
# --------------------------------------------------------------------------- #


def test_sem_acentos() -> None:
    """Remove acentos e passa a minúsculas."""
    assert sem_acentos("Março") == "marco"
    assert sem_acentos("ÁÉÍ Ção") == "aei cao"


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


def test_to_number_notacao_europeia() -> None:
    """Aceita vírgula decimal e ponto de milhar; o resto fica NaN."""
    s = pd.Series(["90,71", "1.234,5", "100.00", "x", None])
    out = to_number(s)
    assert out[0] == pytest.approx(90.71)
    assert out[1] == pytest.approx(1234.5)  # ponto de milhar removido
    assert out[2] == pytest.approx(100.0)  # ponto decimal preservado
    assert pd.isna(out[3])
    assert pd.isna(out[4])


def test_blocos() -> None:
    """Divide em blocos consecutivos, com o último possivelmente mais curto."""
    assert list(_blocos([1, 2, 3, 4, 5], 2)) == [[1, 2], [3, 4], [5]]
    assert list(_blocos([], 3)) == []


def test_como_lista() -> None:
    """Normaliza None, um dict solto ou uma lista para lista."""
    assert _como_lista(None) == []
    assert _como_lista({"a": 1}) == [{"a": 1}]  # dict solto -> lista de um
    assert _como_lista([1, 2]) == [1, 2]
    # Um tuplo ou um conjunto de códigos é uma lista de códigos, não um código.
    assert _como_lista(("S3A200501", "S3A200502")) == ["S3A200501", "S3A200502"]
    assert _como_lista({"20", "17"}) == ["17", "20"]  # ordenado
    assert _como_lista(frozenset({"20", "17"})) == ["17", "20"]
    assert _como_lista("17") == ["17"]


def test_juntar() -> None:
    """Junta códigos separados por vírgula, como a API espera."""
    assert _juntar("17") == "17"
    assert _juntar(["17", "20"]) == "17,20"
    assert _juntar([17, 20]) == "17,20"
    assert _juntar(("17", "20")) == "17,20"
    assert _juntar({"20", "17"}) == "17,20"  # conjunto: sempre o mesmo pedido


# --------------------------------------------------------------------------- #
# Classes de dados
# --------------------------------------------------------------------------- #


def test_categoria_data() -> None:
    """Uma categoria temporal converte-se na data do período."""
    c = Categoria(
        dim_num=1, codigo="S3A200501", descricao="Janeiro de 2005", ordem="20050101"
    )
    assert c.data == pd.Timestamp("2005-01-01")


def test_dimensao_helpers() -> None:
    """Os mapas por código e por descrição devolvem a categoria certa."""
    cats = [Categoria(3, "17", "Pasta"), Categoria(3, "20", "Químicos")]
    d = Dimensao(num=3, descricao="CAE", categorias=cats)
    assert d.codigos == ["17", "20"]
    assert d.por_codigo()["20"].descricao == "Químicos"
    assert d.por_descricao()["Pasta"].codigo == "17"


def test_metadados_dimensao_e_dim_tempo() -> None:
    """Encontra dimensões pelo número e a temporal pela convenção (1)."""
    md = Metadados(
        varcd="X",
        nome="n",
        periodicidade=None,
        primeiro=None,
        ultimo=None,
        unidade=None,
        potencia10=None,
        decimais=None,
        atualizado=None,
        dimensoes=[Dimensao(1, "tempo", []), Dimensao(3, "cae", [])],
    )
    assert _dim(md, 1).descricao == "tempo"
    assert _dim(md, 3).descricao == "cae"
    assert md.dimensao(99) is None


# --------------------------------------------------------------------------- #
# Leitura da metainformação
# --------------------------------------------------------------------------- #


def test_metadados_parsing(cliente: INEClient) -> None:
    """Lê atributos e dimensões; o tempo vem ordenado cronologicamente."""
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
    """A API por vezes devolve Descricao_Dim/Categoria_Dim como dict e não lista."""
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
    """Os atalhos periodos() e titulo() assentam na metainformação."""
    _ligar(cliente, FakeAPI())
    per = cliente.periodos("0011889")
    assert [c.codigo for c in per] == COD_ORDENADO
    assert cliente.titulo("0011889") == "Índice de produção industrial"


# --------------------------------------------------------------------------- #
# Obtenção dos dados e conversão para tidy
# --------------------------------------------------------------------------- #


def test_obter_multi_mode(cliente: INEClient) -> None:
    """Com vários períodos por pedido, a série vem num só pedido."""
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
    """Se a API só der um período por pedido, obtém-se a série toda na mesma."""
    fake = FakeAPI(modo_lento=True)
    _ligar(cliente, fake)
    df = cliente.obter("0011889")
    assert sorted(df["periodo_cod"].unique()) == COD_ORDENADO
    assert len(df) == 6
    # 1 pedido de teste + 2 restantes, período a período.
    assert len(fake.chamadas) == 3


class FakeAPISoUltimo(FakeAPI):
    """Como ``FakeAPI`` (vários períodos por pedido), mas só março tem dados."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde como ``FakeAPI``, sem os períodos anteriores a março."""
        txt = super().get(url, params)
        if url == META_URL:
            return txt
        node = json.loads(txt)
        node[0]["Dados"] = {
            k: v for k, v in node[0]["Dados"].items() if k == "Março de 2005"
        }
        return json.dumps(node, ensure_ascii=False)


def test_obter_so_ultimo_periodo_com_dados_nao_duplica(cliente: INEClient) -> None:
    """Um só período no teste, mas não o primeiro: a API leu a lista inteira."""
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
    """Como ``FakeAPI``, mas com os rótulos dos períodos em inglês se lang=EN."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde como ``FakeAPI`` e traduz os rótulos se ``lang`` for EN."""
        texto = super().get(url, params)
        if params.get("lang") != "EN":
            return texto
        for pt, en in _ROTULO_EN.items():
            texto = texto.replace(pt, en)
        return texto


def test_obter_lang_por_chamada_le_metadados_no_mesmo_idioma(
    cliente: INEClient,
) -> None:
    """Num cliente PT, obter(lang='EN') liga os rótulos EN às datas certas."""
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
    """O filtro de uma dimensão não temporal é enviado ao servidor."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.obter("0011889", dims={3: ["17"]})
    assert set(df["dim_3"].unique()) == {"17"}
    assert all(c.get("Dim3") == "17" for c in fake.chamadas)


def test_obter_fixa_periodos_com_dim1(cliente: INEClient) -> None:
    """Com dims[1], obtém exatamente os períodos pedidos."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.obter("0011889", dims={1: ["S3A200501"]})
    assert df["periodo_cod"].unique().tolist() == ["S3A200501"]


@pytest.mark.parametrize("dims", [{3: []}, {1: []}, {3: ""}])
def test_obter_dims_vazio_recusa(cliente: INEClient, dims: dict[int, Any]) -> None:
    """Uma lista de códigos vazia dá ValueError, sem pedir todas as categorias."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    with pytest.raises(ValueError, match=r"dims\[\d\] está vazio"):
        cliente.obter("0011889", dims=dims)
    assert fake.chamadas == []


def test_obter_recorta_janela(cliente: INEClient) -> None:
    """Os argumentos inicio e fim recortam a janela de períodos."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.obter("0011889", inicio="2005-02-01")
    assert df["periodo"].min() == pd.Timestamp("2005-02-01")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}

    df2 = cliente.obter("0011889", fim="2005-01-31")
    assert df2["periodo_cod"].unique().tolist() == ["S3A200501"]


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
    """Um fim dado ao ano, trimestre ou mês inclui o período inteiro."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", fim=fim)
    assert set(df["periodo_cod"].unique()) == esperados if esperados else df.empty


def test_obter_fim_ano_com_dims_tempo(cliente: INEClient) -> None:
    """Com dims[1], o recorte final do resultado também cobre o ano inteiro."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", dims={1: ["S3A200502", "S3A200503"]}, fim="2005")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}


def test_obter_inicio_e_o_primeiro_dia_do_periodo(cliente: INEClient) -> None:
    """Um inicio ao ano ou mês conta desde o primeiro dia (sem mudança)."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", inicio="2005-02")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}
    assert len(cliente.obter("0011889", inicio="2005")["periodo_cod"].unique()) == 3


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


def test_obter_limites_aaaamm(cliente: INEClient) -> None:
    """``inicio``/``fim`` em seis algarismos recortam o mês, não um dia AAMMDD."""
    _ligar(cliente, FakeAPI())
    df = cliente.obter("0011889", fim="200502")
    assert set(df["periodo_cod"].unique()) == {"S3A200501", "S3A200502"}
    df = cliente.obter("0011889", inicio="200502")
    assert set(df["periodo_cod"].unique()) == {"S3A200502", "S3A200503"}
    # Com dims[1], o recorte do resultado também lê o mês.
    df = cliente.obter("0011889", dims={1: ["S3A200501", "S3A200503"]}, inicio="200502")
    assert df["periodo_cod"].unique().tolist() == ["S3A200503"]


def test_obter_confidencial(cliente: INEClient) -> None:
    """Células confidenciais ficam NaN, com o motivo em sinal_conv_desc."""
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
    """Um nó sem 'Dados' dá um DataFrame vazio."""
    _ligar(cliente, FakeAPI())
    meta = cliente.metadados("0011889")
    assert cliente._tidy({"Dados": {}}, meta).empty
    assert cliente._tidy({}, meta).empty


def test_node_desembrulha_lista() -> None:
    """Desembrulha uma lista de um objeto; rejeita respostas sem objeto."""
    assert INEClient._node('{"a": 1}') == {"a": 1}
    assert INEClient._node('[{"a": 1}]') == {"a": 1}
    with pytest.raises(ValueError, match="sem objeto"):
        INEClient._node("[]")


# --------------------------------------------------------------------------- #
# Pesquisa no catálogo dados.gov.pt
# --------------------------------------------------------------------------- #


def test_procurar_extrai_codigos_e_pagina(cliente: INEClient) -> None:
    """Lê o varcd dos recursos ou do metainfo_url, ignora repetidos e segue páginas."""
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
    """Com max_resultados atingido na 1.ª página, não pede a seguinte."""
    fake = FakeAPI()
    _ligar(cliente, fake)
    df = cliente.procurar("preços", max_resultados=2)
    assert df["varcd"].tolist() == ["0011991", "0011884"]
    assert len(fake.pesquisas) == 1


def test_procurar_sem_resultados(cliente: INEClient) -> None:
    """Sem resultados devolve um DataFrame vazio, já com as colunas."""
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
    """Uma resposta do catálogo fora do formato udata é um ValueError."""
    cliente._get = lambda url, params: resposta  # type: ignore[method-assign]
    with pytest.raises(ValueError, match=padrao):
        cliente.procurar("x")


def test_linha_catalogo_ignora_registos_estranhos() -> None:
    """Registos que não são conjuntos, ou com extras/recursos inválidos, não falham."""
    assert _linha_catalogo("texto") is None
    assert _linha_catalogo({"title": "x", "extras": "?", "resources": ["?"]}) is None


# --------------------------------------------------------------------------- #
# Limites de pedidos e retentativas
# --------------------------------------------------------------------------- #


class _Resposta:
    """Resposta HTTP mínima, com o que ``INEClient._get`` usa."""

    encoding: str | None = None

    def __init__(
        self,
        estado: int = 200,
        texto: str = "{}",
        cabecalhos: dict[str, str] | None = None,
    ) -> None:
        """Guarda o estado, o corpo e os cabeçalhos."""
        self.status_code = estado
        self.text = texto
        self.headers = cabecalhos or {}

    def raise_for_status(self) -> None:
        """Falha, como o requests, em estados de erro."""
        if self.status_code >= 400:
            msg = f"HTTP {self.status_code}"
            raise requests.HTTPError(msg)


class _Sessao:
    """Sessão falsa que conta os pedidos sem tocar na rede."""

    def __init__(self, respostas: list[_Resposta] | None = None) -> None:
        """Começa sem pedidos; serve ``respostas`` por ordem, depois 200."""
        self.registo: list[tuple[str, dict[str, Any], object]] = []
        self.respostas = list(respostas or [])

    @property
    def pedidos(self) -> int:
        """Número de pedidos feitos."""
        return len(self.registo)

    def get(self, url: str, params: dict[str, Any], timeout: object) -> _Resposta:
        """Regista o pedido e devolve a próxima resposta."""
        self.registo.append((url, params, timeout))
        return self.respostas.pop(0) if self.respostas else _Resposta()


class _Relogio:
    """Relógio falso: ``time.sleep`` avança ``time.monotonic`` e fica registado."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Substitui o relógio (o do cliente e o do wrapkit, que é o mesmo)."""
        self.agora = 100.0
        self.dormidas: list[float] = []
        monkeypatch.setattr("ine.client.time.monotonic", lambda: self.agora)
        monkeypatch.setattr("ine.client.time.sleep", self.dormir)
        # Esperas exatas nas retentativas, sem a variação aleatória.
        monkeypatch.setattr("wrapkit.http._jitter", lambda: 1.0)

    def dormir(self, segundos: float) -> None:
        """Avança o relógio e regista a pausa."""
        self.dormidas.append(segundos)
        self.agora += max(segundos, 0.0)


def _cliente(sessao: _Sessao, **kwargs: Any) -> INEClient:
    """Cliente sobre a sessão falsa (que só tem o get que o cliente usa)."""
    return INEClient(session=sessao, **kwargs)  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]


def test_limites_publicados() -> None:
    """O INE: 15 pedidos por segundo (o mínimo publicado); o catálogo: 1."""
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
    """O intervalo pode abrandar, nunca acelerar nem desligar o limite."""
    cliente = INEClient(intervalo_min=intervalo)
    assert cliente._limitador(META_URL).interval == pytest.approx(ine)
    assert cliente._limitador(BASE_URL).interval == pytest.approx(ine)
    assert cliente._limitador(CATALOGO_URL).interval == pytest.approx(catalogo)


def test_intervalo_mais_rapido_que_o_limite_falha() -> None:
    """Pedir mais de 15 pedidos por segundo ao INE levanta RateLimitError."""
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
    """Cada pedido espera o que faltar do intervalo mínimo desde o anterior."""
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
    """Dois clientes no mesmo processo contam para o mesmo limite do INE."""
    relogio = _Relogio(monkeypatch)
    _cliente(_Sessao())._get(META_URL, {"varcd": "1"})
    _cliente(_Sessao())._get(BASE_URL, {"varcd": "1"})
    assert relogio.dormidas == pytest.approx([0.5])


def test_catalogo_tem_limite_proprio(monkeypatch: pytest.MonkeyPatch) -> None:
    """O dados.gov.pt espera 1 s entre pedidos, à parte do INE."""
    relogio = _Relogio(monkeypatch)
    cliente = _cliente(_Sessao())
    cliente._get(CATALOGO_URL, {"q": "x"})
    cliente._get(META_URL, {"varcd": "1"})  # outro servidor: não espera
    cliente._get(CATALOGO_URL, {"q": "x"})
    assert relogio.dormidas == pytest.approx([1.0])


def test_paginas_do_catalogo_esperam_pelo_limite(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cada página de ``procurar`` passa pelo limitador do catálogo."""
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
    """Uma retentativa sem espera própria espera ainda pelo intervalo mínimo."""
    relogio = _Relogio(monkeypatch)
    sessao = _Sessao([_Resposta(503), _Resposta(503)])
    texto = _cliente(sessao, backoff=0.0)._get(META_URL, {"varcd": "1"})
    assert texto == "{}"
    assert sessao.pedidos == 3
    # Cada retentativa: a espera da política (0 s) e o resto do intervalo (0,5 s).
    assert relogio.dormidas == pytest.approx([0.0, 0.5, 0.0, 0.5])


def test_retry_after_e_cumprido(monkeypatch: pytest.MonkeyPatch) -> None:
    """Um 429 com Retry-After espera o que o servidor pede, por inteiro."""
    relogio = _Relogio(monkeypatch)
    sessao = _Sessao([_Resposta(429, cabecalhos={"Retry-After": "45"})])
    _cliente(sessao)._get(META_URL, {"varcd": "1"})
    assert sessao.pedidos == 2
    assert relogio.dormidas == pytest.approx([45.0])


def test_erro_persistente_falha(monkeypatch: pytest.MonkeyPatch) -> None:
    """Esgotadas as retentativas, o erro HTTP chega ao chamador."""
    relogio = _Relogio(monkeypatch)
    sessao = _Sessao([_Resposta(500) for _ in range(3)])
    with pytest.raises(requests.HTTPError, match="500"):
        _cliente(sessao, tentativas=2, backoff=1.0)._get(META_URL, {"varcd": "1"})
    assert sessao.pedidos == 3
    assert relogio.dormidas == pytest.approx([1.0, 2.0])


# --------------------------------------------------------------------------- #
# Teste opcional contra a API real (desmarcado por omissão; -m live)
# --------------------------------------------------------------------------- #


@pytest.mark.live
def test_live_producao_industrial() -> None:
    """Obtém um ano da produção industrial do setor 17 na API real."""
    cliente = INEClient()
    md = cliente.metadados("0011889")
    assert md.periodicidade == "Mensal"
    assert md.dim_tempo is not None
    assert len(md.dim_tempo.categorias) > 200
    df = cliente.obter(
        "0011889", dims={3: ["17"]}, inicio="2019-01-01", fim="2019-12-31"
    )
    assert len(df) == 12
    assert set(df["dim_3"].unique()) == {"17"}
    assert df["periodo"].min() == pd.Timestamp("2019-01-01")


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
    """Uma resposta de erro do INE (``Sucesso``/``Falso``) com ``Msg`` e ``Cod``."""
    return json.dumps(
        [{"Sucesso": {"Falso": [{"IndicadorCod": "0011889", "Msg": msg, "Cod": cod}]}}],
        ensure_ascii=False,
    )


class FakeAPIErros(FakeAPI):
    """Como ``FakeAPI``, mas responde como o INE a códigos inválidos.

    O indicador 9999999 não existe; um período fora da metainformação em
    ``Dim1`` ou o setor 99 em ``Dim3`` dão a resposta de erro do INE.
    """

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde com o erro do INE a códigos inválidos; o resto como ``FakeAPI``."""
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
    """Uma resposta Sucesso/Falso é ValueError com a mensagem do INE."""
    with pytest.raises(ValueError, match="O código do indicador não existe") as exc:
        INEClient._node(_ERRO_INDICADOR)
    assert "Cod 1" in str(exc.value)
    # Um pedido válido (Verdadeiro, ou sem Sucesso) passa, com ou sem dados.
    ok = '[{"Dados": {}, "Sucesso": {"Verdadeiro": [{"Msg": "OK"}]}}]'
    assert INEClient._node(ok)["Dados"] == {}


def test_mensagem_erro_ine() -> None:
    """Junta a Msg e o Cod de cada registo; tolera registos estranhos."""
    assert _mensagem_erro_ine([{"Msg": "A", "Cod": "4"}, {"Msg": "B"}, "x"]) == (
        "o INE recusou o pedido: A (Cod 4); B"
    )
    assert _mensagem_erro_ine([]) == "o INE recusou o pedido: sem mensagem"


def test_indicador_inexistente_levanta(cliente: INEClient) -> None:
    """metadados, titulo, periodos e obter levantam em vez de devolver vazio."""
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
    """Um período inválido num bloco levanta logo, sem passar ao modo lento."""
    fake = FakeAPIErros()
    _ligar(cliente, fake)
    with pytest.raises(ValueError, match=r"Dim1 não válido"):
        cliente.obter("0011889", dims={1: ["S3A200501", "S3A209901"]})
    assert [c["Dim1"] for c in fake.chamadas] == ["S3A200501,S3A209901"]


def test_obter_categoria_invalida_falha_logo(cliente: INEClient) -> None:
    """Um código de categoria errado falha ao 1.º pedido, não período a período.

    Antes, a resposta de erro passava por «sem dados» e o cliente pedia a série
    toda período a período (mais de 5 minutos no INE real).
    """
    fake = FakeAPIErros()
    _ligar(cliente, fake)
    with pytest.raises(ValueError, match=r"Dim3 não válido"):
        cliente.obter("0011889", dims={3: ["99"]}, inicio="2005-01")
    assert len(fake.chamadas) == 1


class FakeAPIVazia(FakeAPI):
    """Pedido válido sem dados: ``Verdadeiro`` e ``Dados`` vazio."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde à metainformação como ``FakeAPI``; aos dados, sem dados."""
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
    """Sem linhas em nenhum pedido, inicio/fim dão vazio, não KeyError 'periodo'."""
    _ligar(cliente, FakeAPIVazia())
    assert cliente.obter("0011889", inicio=inicio, fim=fim).empty
    df = cliente.obter("0011889", dims={1: ["S3A200501"]}, inicio=inicio, fim=fim)
    assert df.empty
    tidy = cliente.obter("0011889", tidy=True, inicio=inicio, fim=fim)
    assert tidy.empty
    assert {"date", "value", "unit"} <= set(tidy.columns)


class FakeAPIMultiVazio(FakeAPI):
    """Um pedido de vários períodos vem sem dados; um período só traz dados."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Esvazia ``Dados`` quando ``Dim1`` tem mais do que um período."""
        txt = super().get(url, params)
        if url == META_URL or "," not in str(params.get("Dim1") or ""):
            return txt
        node = json.loads(txt)
        node[0]["Dados"] = {}
        return json.dumps(node, ensure_ascii=False)


def test_obter_bloco_vazio_nao_salta_periodos(cliente: INEClient) -> None:
    """Um 1.º bloco sem dados pede todos os seus períodos, incluindo o primeiro.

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
    """Um bloco sem dados não fixa o modo lento: o bloco seguinte volta a testar."""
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
    """Os períodos que o teste não trouxe, por ordem; o primeiro também."""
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
    """Códigos em tuplo ou conjunto seguem como lista, não como o seu repr."""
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


def test_obter_metadados_de_outro_idioma_sao_relidos(cliente: INEClient) -> None:
    """Com metadados em PT e lang="EN" relê-se a metainformação: as datas certas."""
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
    """No mesmo idioma (ou sem idioma conhecido) usa a metainformação passada."""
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
    """Depois do 1.º bloco, os seguintes seguem o modo detetado, sem novo teste."""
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
