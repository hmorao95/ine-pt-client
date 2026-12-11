"""Testes do formato tidy, do polars, do Parquet e da atualização incremental.

Usam a mesma API simulada de ``tests/test_client.py`` (nunca a rede) e escrevem
só em ``tmp_path``.
"""

from __future__ import annotations

import json
import sys
from typing import TYPE_CHECKING, Any

import fire
import pandas as pd
import polars as pl
import pytest

from ine import META_URL, INEClient
from ine.cli import _Cli, main
from ine.client import _ler_existente
from tests import test_client
from tests.test_client import FakeAPI, _ligar

if TYPE_CHECKING:
    from pathlib import Path

COLUNAS_TIDY = ["date", "indicator", "geo", "dim_3", "value", "unit"]


@pytest.fixture
def cliente() -> INEClient:
    """Cliente sem pausas, ligado à API simulada."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI())
    return c


# --------------------------------------------------------------------------- #
# tidy
# --------------------------------------------------------------------------- #


def test_tidy_colunas_tipos_e_ordem(cliente: INEClient) -> None:
    """tidy=True dá exatamente date, dimensões, value e unit, ordenados."""
    df = cliente.obter("0011889", tidy=True)
    assert list(df.columns) == COLUNAS_TIDY
    assert df["date"].dtype == "datetime64[ns]"
    for c in ("indicator", "geo", "dim_3", "unit"):
        assert isinstance(df[c].dtype, pd.StringDtype), c
    assert df["value"].dtype == "float64"
    # Ordenado pelas dimensões e depois pela data.
    assert df["dim_3"].tolist() == ["17"] * 3 + ["20"] * 3
    assert df["date"].tolist()[:3] == [
        pd.Timestamp("2005-01-01"),
        pd.Timestamp("2005-02-01"),
        pd.Timestamp("2005-03-01"),
    ]
    assert df["indicator"].unique().tolist() == ["0011889"]
    assert df["unit"].unique().tolist() == ["Índice"]
    assert df["value"].iloc[0] == pytest.approx(90.71)
    assert df.index.tolist() == list(range(6))


def test_tidy_omissao_nao_muda(cliente: INEClient) -> None:
    """Sem tidy, as colunas de sempre mantêm-se."""
    df = cliente.obter("0011889")
    assert "valor" in df.columns
    assert "value" not in df.columns


def test_tidy_unidade_em_falta_e_confidencial(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sem UnidadeMedida a unidade fica <NA>; valores confidenciais ficam NaN."""
    meta = json.loads(test_client._meta_json())
    del meta[0]["UnidadeMedida"]
    monkeypatch.setattr(test_client, "_meta_json", lambda: json.dumps(meta))
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI(confidencial=True))
    df = c.obter("0011889", tidy=True)
    assert list(df.columns) == COLUNAS_TIDY
    assert df["unit"].isna().all()
    assert df.loc[df["dim_3"] == "17", "value"].isna().all()
    assert len(df) == 6


def test_tidy_sem_periodos(cliente: INEClient) -> None:
    """Uma janela vazia dá um frame tidy vazio, mas com as colunas certas."""
    df = cliente.obter("0011889", inicio="2030-01-01", tidy=True)
    assert df.empty
    assert list(df.columns) == ["date", "indicator", "value", "unit"]


# --------------------------------------------------------------------------- #
# polars
# --------------------------------------------------------------------------- #


def test_as_polars(cliente: INEClient) -> None:
    """as_polars devolve um polars.DataFrame com as mesmas colunas."""
    df = cliente.obter("0011889", as_polars=True)
    assert isinstance(df, pl.DataFrame)
    assert df.columns == list(cliente.obter("0011889").columns)
    tidy = cliente.obter("0011889", tidy=True, as_polars=True)
    assert isinstance(tidy, pl.DataFrame)
    assert tidy.columns == COLUNAS_TIDY
    assert tidy.height == 6


def test_as_polars_sem_polars(
    cliente: INEClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem polars instalado, a mensagem diz como instalar o extra."""
    monkeypatch.setitem(sys.modules, "polars", None)
    with pytest.raises(ImportError, match=r"ine-pt-client\[polars\]"):
        cliente.obter("0011889", as_polars=True)


# --------------------------------------------------------------------------- #
# Parquet
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tidy", [False, True])
def test_to_parquet_ida_e_volta(cliente: INEClient, tmp_path: Path, tidy: bool) -> None:
    """O Parquet relido é igual ao DataFrame obtido."""
    destino = cliente.to_parquet(tmp_path / "x.parquet", "0011889", tidy=tidy)
    esperado = cliente.obter("0011889", tidy=tidy)
    pd.testing.assert_frame_equal(pd.read_parquet(destino), esperado)


# --------------------------------------------------------------------------- #
# update_csv / new_observations
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_ciclo_completo(
    cliente: INEClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tidy: bool,
) -> None:
    """Primeira escrita, só novas, revisão substituída e segunda corrida idempotente."""
    csv = tmp_path / "ipi.csv"
    # 1) Primeira vez: escreve tudo até fevereiro.
    primeiro = cliente.update_csv(csv, "0011889", fim="2005-02-28", tidy=tidy)
    assert len(primeiro) == 4
    assert len(pd.read_csv(csv)) == 4

    # 2) Só acrescenta março (2 linhas novas), mantendo o histórico.
    novas = cliente.update_csv(csv, "0011889", tidy=tidy)
    assert len(novas) == 2
    assert len(pd.read_csv(csv)) == 6

    # 3) Sem mudanças: devolve vazio e não toca no ficheiro.
    antes = csv.read_bytes()
    assert cliente.update_csv(csv, "0011889", tidy=tidy).empty
    assert csv.read_bytes() == antes

    # 4) Uma revisão (jan., setor 17) substitui o valor guardado.
    valores = dict(test_client._VALORES)
    valores["S3A200501", "17"] = 91.0
    monkeypatch.setattr(test_client, "_VALORES", valores)
    revistas = cliente.update_csv(csv, "0011889", tidy=tidy)
    assert len(revistas) == 1
    guardado = pd.read_csv(csv)
    assert len(guardado) == 6
    coluna = "value" if tidy else "valor"
    assert guardado[coluna].sub(91.0).abs().lt(1e-9).sum() == 1

    # 5) Mantém a ordem (dimensões e depois o tempo) e a forma das colunas.
    assert list(guardado.columns) == list(cliente.obter("0011889", tidy=tidy).columns)
    assert guardado["dim_3"].tolist() == [17] * 3 + [20] * 3


def test_update_csv_confidencial_e_idempotente(tmp_path: Path) -> None:
    """Células confidenciais (NaN) não contam como revistas a cada corrida."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI(confidencial=True))
    csv = tmp_path / "conf.csv"
    c.update_csv(csv, "0011889")
    assert c.update_csv(csv, "0011889").empty
    # Quando o INE publica o valor, a linha conta como revista.
    _ligar(c, FakeAPI())
    assert len(c.update_csv(csv, "0011889")) == 3


class FakeAPISemGeo(FakeAPI):
    """Como ``FakeAPI``, mas as linhas do setor 20 vêm sem ``geocod``."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde como ``FakeAPI``, sem a geografia do setor 20."""
        txt = super().get(url, params)
        if url == META_URL:
            return txt
        node = json.loads(txt)
        for registos in node[0]["Dados"].values():
            for r in registos:
                if r["dim_3"] == "20":
                    del r["geocod"]
        return json.dumps(node, ensure_ascii=False)


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_dimensao_em_falta_idempotente(tmp_path: Path, tidy: bool) -> None:
    """Uma dimensão em falta tem a mesma chave no CSV e na extração fresca."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPISemGeo())
    csv = tmp_path / "semgeo.csv"
    c.update_csv(csv, "0011889", fim="2005-02-28", tidy=tidy)
    # Março entra sem repetir janeiro e fevereiro; depois nada muda.
    assert len(c.update_csv(csv, "0011889", tidy=tidy)) == 2
    assert len(pd.read_csv(csv)) == 6
    antes = csv.read_bytes()
    assert c.update_csv(csv, "0011889", tidy=tidy).empty
    assert csv.read_bytes() == antes


def test_update_csv_primeira_corrida_sem_dados(
    cliente: INEClient, tmp_path: Path
) -> None:
    """Sem dados na primeira corrida não se cria o CSV; a seguinte escreve tudo."""
    csv = tmp_path / "vazio.csv"
    assert cliente.update_csv(csv, "0011889", inicio="2006-01-01").empty
    assert not csv.exists()
    assert len(cliente.update_csv(csv, "0011889")) == 6
    assert len(pd.read_csv(csv)) == 6


def test_update_csv_le_csv_vazio_como_sem_extracao(
    cliente: INEClient, tmp_path: Path
) -> None:
    """Um CSV sem colunas (escrito por versões antigas) conta como extração vazia."""
    csv = tmp_path / "antigo.csv"
    pd.DataFrame().to_csv(csv, index=False)
    assert len(cliente.new_observations(csv, "0011889")) == 6
    assert len(cliente.new_observations(pd.DataFrame(), "0011889")) == 6
    assert len(cliente.update_csv(csv, "0011889")) == 6
    assert len(pd.read_csv(csv)) == 6
    assert cliente.update_csv(csv, "0011889").empty


class FakeAPISinal(FakeAPI):
    """Como ``FakeAPI``, com ``sinal_conv`` vazio ou, se pedido, "Pe" em março."""

    def __init__(self, marcar: bool) -> None:
        """Guarda se março de 2005 vem marcado como valor preliminar."""
        super().__init__()
        self.marcar = marcar

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde como ``FakeAPI``, acrescentando os sinais de convenção."""
        txt = super().get(url, params)
        if url == META_URL:
            return txt
        node = json.loads(txt)
        for rotulo, registos in node[0]["Dados"].items():
            marcar = self.marcar and rotulo == "Março de 2005"
            for r in registos:
                r["sinal_conv"] = "Pe" if marcar else None
                r["sinal_conv_desc"] = "Valor preliminar" if marcar else None
        return json.dumps(node, ensure_ascii=False)


def test_update_csv_sinal_conv_novo_conta_como_revisao(tmp_path: Path) -> None:
    """Um sinal de convenção que aparece numa coluna guardada vazia é uma revisão."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPISinal(marcar=False))
    csv = tmp_path / "sinal.csv"
    c.update_csv(csv, "0011889")
    # A coluna sem valores volta do CSV como float (só NaN).
    assert pd.read_csv(csv)["sinal_conv"].isna().all()
    _ligar(c, FakeAPISinal(marcar=True))
    assert len(c.new_observations(csv, "0011889")) == 2
    revistas = c.update_csv(csv, "0011889")
    assert revistas["periodo_cod"].unique().tolist() == ["S3A200503"]
    guardado = pd.read_csv(csv)
    assert (guardado["sinal_conv"] == "Pe").sum() == 2
    assert c.update_csv(csv, "0011889").empty


class FakeAPISinalSoAlguns(FakeAPI):
    """Como ``FakeAPI``, com ``sinal_conv`` só nas células de ``sinais``.

    Como no INE, sem nenhum sinal no pedido as colunas ``sinal_conv`` e
    ``sinal_conv_desc`` nem aparecem na extração.
    """

    def __init__(self, sinais: dict[str, tuple[str, str]]) -> None:
        """Guarda o sinal (código, descrição) de cada rótulo de período."""
        super().__init__()
        self.sinais = sinais

    def get(self, url: str, params: dict[str, Any]) -> str:
        """Responde como ``FakeAPI`` e marca os períodos de ``sinais``."""
        txt = super().get(url, params)
        if url == META_URL:
            return txt
        node = json.loads(txt)
        for rotulo, registos in node[0]["Dados"].items():
            if rotulo in self.sinais:
                for r in registos:
                    r["sinal_conv"], r["sinal_conv_desc"] = self.sinais[rotulo]
        return json.dumps(node, ensure_ascii=False)


def test_update_csv_sinal_retirado_conta_como_revisao(tmp_path: Path) -> None:
    """Um «Po» que o INE retira com o mesmo valor é uma revisão.

    Antes, a coluna desaparecia da extração fresca e não era comparada: o
    ficheiro guardava o «Po» para sempre.
    """
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPISinalSoAlguns({"Março de 2005": ("Po", "Valor provisório")}))
    csv = tmp_path / "po.csv"
    c.update_csv(csv, "0011889")
    assert (pd.read_csv(csv)["sinal_conv"] == "Po").sum() == 2
    _ligar(c, FakeAPISinalSoAlguns({}))  # março passa a definitivo
    assert "sinal_conv" not in c.obter("0011889").columns
    assert len(c.new_observations(csv, "0011889")) == 2
    revistas = c.update_csv(csv, "0011889")
    assert revistas["periodo_cod"].unique().tolist() == ["S3A200503"]
    guardado = pd.read_csv(csv)
    assert guardado["sinal_conv"].isna().all()
    assert guardado["sinal_conv_desc"].isna().all()
    assert len(guardado) == 6
    # A coluna antiga fica no seu lugar, antes do valor.
    assert list(guardado.columns)[-3:] == ["sinal_conv", "sinal_conv_desc", "valor"]
    assert c.update_csv(csv, "0011889").empty


def test_update_csv_sinal_acrescentado_conta_como_revisao(tmp_path: Path) -> None:
    """Um sinal novo num valor inalterado é uma revisão, e o ficheiro mostra-o."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPISinalSoAlguns({}))
    csv = tmp_path / "rv.csv"
    c.update_csv(csv, "0011889")
    assert "sinal_conv" not in pd.read_csv(csv).columns
    _ligar(c, FakeAPISinalSoAlguns({"Fevereiro de 2005": ("Rv", "Valor revisto")}))
    assert len(c.new_observations(csv, "0011889")) == 2
    revistas = c.update_csv(csv, "0011889")
    assert revistas["periodo_cod"].unique().tolist() == ["S3A200502"]
    guardado = pd.read_csv(csv)
    assert (
        guardado.loc[guardado["periodo_cod"] == "S3A200502", "sinal_conv"]
        .eq("Rv")
        .all()
    )
    assert guardado["sinal_conv"].notna().sum() == 2
    assert list(guardado.columns) == list(c.obter("0011889").columns)
    assert c.update_csv(csv, "0011889").empty


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_fresco_vazio_nao_toca_no_ficheiro(
    cliente: INEClient, tmp_path: Path, tidy: bool
) -> None:
    """Uma janela ainda sem dados devolve vazio, sem IndexError e sem escrever."""
    csv = tmp_path / "ipi.csv"
    assert len(cliente.update_csv(csv, "0011889", tidy=tidy)) == 6
    antes = csv.read_bytes()
    assert cliente.update_csv(csv, "0011889", inicio="2006-01", tidy=tidy).empty
    assert csv.read_bytes() == antes
    assert cliente.new_observations(csv, "0011889", inicio="2006-01", tidy=tidy).empty
    tudo = cliente.obter("0011889", tidy=tidy)
    assert cliente.new_observations(tudo, "0011889", inicio="2006-01", tidy=tidy).empty


def test_new_observations(cliente: INEClient, tmp_path: Path) -> None:
    """Devolve só o que falta a um DataFrame ou a um CSV."""
    parcial = cliente.obter("0011889", fim="2005-01-31")
    novas = cliente.new_observations(parcial, "0011889")
    assert sorted(novas["periodo_cod"].unique()) == ["S3A200502", "S3A200503"]

    csv = tmp_path / "p.csv"
    parcial.to_csv(csv, index=False)
    assert len(cliente.new_observations(csv, "0011889")) == 4
    # Um ficheiro inexistente conta como extração vazia.
    assert len(cliente.new_observations(tmp_path / "nao.csv", "0011889")) == 6
    tudo = cliente.obter("0011889", tidy=True)
    assert cliente.new_observations(tudo, "0011889", tidy=True).empty


def test_new_observations_sem_revisoes(
    cliente: INEClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """include_revisions=False ignora valores revistos."""
    tudo = cliente.obter("0011889")
    valores = dict(test_client._VALORES)
    valores["S3A200502", "20"] = 1.0
    monkeypatch.setattr(test_client, "_VALORES", valores)
    assert len(cliente.new_observations(tudo, "0011889")) == 1
    assert cliente.new_observations(tudo, "0011889", include_revisions=False).empty


def test_ler_existente_mantem_codigos_em_texto(tmp_path: Path) -> None:
    """Um código com zero à esquerda sobrevive à ida e volta pelo CSV."""
    fresco = pd.DataFrame(
        {
            "varcd": ["0011889"],
            "periodo_cod": ["S3A200501"],
            "periodo": [pd.Timestamp("2005-01-01")],
            "dim_3": ["01"],
            "valor": [1.5],
        }
    )
    csv = tmp_path / "z.csv"
    fresco.to_csv(csv, index=False)
    lido = _ler_existente(csv, fresco, ["varcd", "periodo_cod", "dim_3"])
    assert lido["dim_3"].tolist() == ["01"]
    assert lido["varcd"].tolist() == ["0011889"]
    assert lido["periodo"].dtype == "datetime64[ns]"
    assert lido["valor"].dtype == "float64"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAPI:
    """Liga todos os clientes à API simulada e anula as pausas."""
    api = FakeAPI()
    monkeypatch.setattr(
        INEClient, "_get", lambda self, url, params: api.get(url, params)
    )
    monkeypatch.setattr("ine.client.time.sleep", lambda _s: None)
    return api


def test_cli_tidy_parquet_e_update_csv(
    fake: FakeAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--tidy, to-parquet, update-csv e obter --out .parquet pela CLI."""
    monkeypatch.chdir(tmp_path)
    cli = _Cli()
    texto = fire.Fire(cli, command=["obter", "0011889", "--tidy"])
    assert "unit" in texto
    assert "periodo_label" not in texto

    estado = fire.Fire(cli, command=["to-parquet", "x.parquet", "0011889", "--tidy"])
    assert "x.parquet" in estado
    lido = pd.read_parquet(tmp_path / "outputs" / "x.parquet")
    assert list(lido.columns) == COLUNAS_TIDY

    fire.Fire(cli, command=["obter", "0011889", "--out", "y.parquet"])
    assert len(pd.read_parquet(tmp_path / "outputs" / "y.parquet")) == 6

    estado = fire.Fire(
        cli, command=["update-csv", "u.csv", "0011889", "--dims", "{3: [17]}"]
    )
    assert estado.startswith("3 linhas novas/revistas")
    fire.Fire(cli, command=["update_csv", "t.csv", "0011889", "--tidy"])
    assert list(pd.read_csv(tmp_path / "outputs" / "t.csv").columns) == COLUNAS_TIDY


def test_main_reconhece_comandos_novos(
    fake: FakeAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """main() não confunde os comandos novos com a forma antiga ``ine VARCD``."""
    monkeypatch.chdir(tmp_path)
    main(["update-csv", "m.csv", "0011889"])
    assert "6 linhas novas/revistas" in capsys.readouterr().out
