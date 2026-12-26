"""
This module tests the incremental update (``ine.incremental``).

``new_observations`` e ``update_csv`` correm contra a mesma API simulada de
``tests/test_client.py`` (nunca a rede) e escrevem só em ``tmp_path``.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import json  # For editing the fake API's JSON answers
from typing import TYPE_CHECKING, Any  # For type-only imports and loose request types

import pandas as pd  # For reading the CSV and building frames
import pytest  # For fixtures and parametrisation
from wrapkit.incremental import SchemaChangeError  # For the refused change of columns

from ine import META_URL, INEClient  # For matching metadata requests and the client
from ine.incremental import _ler_existente  # For reading an earlier CSV extraction
from tests import test_client  # For the sample values and metadata of the fake API
from tests.test_client import (
    FakeAPI,  # For the simulated INE API
    FakeAPIAcumulado,  # For the simulated cumulative indicator
    _ligar,  # For connecting the client to them
)

if TYPE_CHECKING:
    from pathlib import Path  # For the temporary CSV paths


@pytest.fixture
def cliente() -> INEClient:
    """This function returns a client without pauses, connected to the simulated API."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI())
    return c


@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_ciclo_completo(
    cliente: INEClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    tidy: bool,
) -> None:
    """This function checks that a first write, new rows only, a replaced revision and an idempotent second run all work."""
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


def test_update_csv_unidade_com_potencia_revista_uma_vez(
    cliente: INEClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that a tidy file whose unit lacks the power of ten is revised once."""
    csv = tmp_path / "ipi.csv"
    cliente.update_csv(csv, "0011889", tidy=True)
    meta = json.loads(test_client._meta_json())
    meta[0]["Potencia10"] = "6"
    monkeypatch.setattr(test_client, "_meta_json", lambda: json.dumps(meta))
    assert len(cliente.update_csv(csv, "0011889", tidy=True)) == 6
    assert pd.read_csv(csv)["unit"].unique().tolist() == ["Índice x 10^6"]
    assert cliente.update_csv(csv, "0011889", tidy=True).empty


def test_update_csv_confidencial_e_idempotente(tmp_path: Path) -> None:
    """This function checks that confidential cells (NaN) do not count as revised on every run."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPI(confidencial=True))
    csv = tmp_path / "conf.csv"
    c.update_csv(csv, "0011889")
    assert c.update_csv(csv, "0011889").empty
    # Quando o INE publica o valor, a linha conta como revista.
    _ligar(c, FakeAPI())
    assert len(c.update_csv(csv, "0011889")) == 3


class FakeAPISemGeo(FakeAPI):
    """This class is like ``FakeAPI``, but the rows of sector 20 come without ``geocod``."""

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers like ``FakeAPI``, without sector 20's geography."""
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
    """This function checks that a missing dimension has the same key in the CSV and in the fresh extraction."""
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
    """This function checks that no data on the first run creates no CSV, and the next run writes everything."""
    csv = tmp_path / "vazio.csv"
    assert cliente.update_csv(csv, "0011889", inicio="2006-01-01").empty
    assert not csv.exists()
    assert len(cliente.update_csv(csv, "0011889")) == 6
    assert len(pd.read_csv(csv)) == 6


def test_update_csv_le_csv_vazio_como_sem_extracao(
    cliente: INEClient, tmp_path: Path
) -> None:
    """This function checks that a CSV without columns (written by old versions) counts as an empty extraction."""
    csv = tmp_path / "antigo.csv"
    pd.DataFrame().to_csv(csv, index=False)
    assert len(cliente.new_observations(csv, "0011889")) == 6
    assert len(cliente.new_observations(pd.DataFrame(), "0011889")) == 6
    assert len(cliente.update_csv(csv, "0011889")) == 6
    assert len(pd.read_csv(csv)) == 6
    assert cliente.update_csv(csv, "0011889").empty


class FakeAPISinal(FakeAPI):
    """This class is like ``FakeAPI``, with ``sinal_conv`` empty or, if asked, "Pe" in March."""

    def __init__(self, marcar: bool) -> None:
        """This method stores whether March 2005 is flagged as a preliminary value."""
        super().__init__()
        self.marcar = marcar

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers like ``FakeAPI``, adding the convention signs."""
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
    """This function checks that a convention sign appearing in a column stored empty is a revision."""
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
    """
    This class is like ``FakeAPI``, with ``sinal_conv`` only in the cells of ``sinais``.

    Como no INE, sem nenhum sinal no pedido as colunas ``sinal_conv`` e
    ``sinal_conv_desc`` nem aparecem na extração.
    """

    def __init__(self, sinais: dict[str, tuple[str, str]]) -> None:
        """This method stores the sign (code, description) of each period label."""
        super().__init__()
        self.sinais = sinais

    def get(self, url: str, params: dict[str, Any]) -> str:
        """This method answers like ``FakeAPI`` and flags the periods of ``sinais``."""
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
    """
    This function checks that a «Po» that INE removes with the same value is a revision.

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
    """This function checks that a new sign on an unchanged value is a revision, and the file shows it."""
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
    """This function checks that a window still without data returns empty, without IndexError and without writing."""
    csv = tmp_path / "ipi.csv"
    assert len(cliente.update_csv(csv, "0011889", tidy=tidy)) == 6
    antes = csv.read_bytes()
    assert cliente.update_csv(csv, "0011889", inicio="2006-01", tidy=tidy).empty
    assert csv.read_bytes() == antes
    assert cliente.new_observations(csv, "0011889", inicio="2006-01", tidy=tidy).empty
    tudo = cliente.obter("0011889", tidy=tidy)
    assert cliente.new_observations(tudo, "0011889", inicio="2006-01", tidy=tidy).empty


def test_new_observations(cliente: INEClient, tmp_path: Path) -> None:
    """This function checks that only what is missing from a DataFrame or a CSV is returned."""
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
    """This function checks that include_revisions=False ignores revised values."""
    tudo = cliente.obter("0011889")
    valores = dict(test_client._VALORES)
    valores["S3A200502", "20"] = 1.0
    monkeypatch.setattr(test_client, "_VALORES", valores)
    assert len(cliente.new_observations(tudo, "0011889")) == 1
    assert cliente.new_observations(tudo, "0011889", include_revisions=False).empty


def test_ler_existente_mantem_codigos_em_texto(tmp_path: Path) -> None:
    """This function checks that a code with a leading zero survives the round trip through the CSV."""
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


def test_update_csv_recusa_outro_formato(cliente: INEClient, tmp_path: Path) -> None:
    """This function checks that another format in the same file raises SchemaChangeError and leaves the file alone."""
    csv = tmp_path / "ipi.csv"
    cliente.update_csv(csv, "0011889")
    antes = csv.read_bytes()
    with pytest.raises(SchemaChangeError, match="lack"):
        cliente.update_csv(csv, "0011889", tidy=True)
    assert csv.read_bytes() == antes


def test_update_csv_mesmos_bytes(cliente: INEClient, tmp_path: Path) -> None:
    """This function checks that the file is written with LF line endings and the same bytes as a one-shot extraction."""
    aos_poucos = tmp_path / "aos_poucos.csv"
    cliente.update_csv(aos_poucos, "0011889", fim="2005-02-28")
    cliente.update_csv(aos_poucos, "0011889")
    de_uma_vez = tmp_path / "de_uma_vez.csv"
    cliente.update_csv(de_uma_vez, "0011889")
    assert b"\r\n" not in aos_poucos.read_bytes()
    assert aos_poucos.read_bytes() == de_uma_vez.read_bytes()


@pytest.fixture
def acumulado() -> INEClient:
    """This function returns a client connected to the simulated cumulative indicator."""
    c = INEClient(pausa=0, pausa_lento=0)
    _ligar(c, FakeAPIAcumulado())
    return c


@pytest.mark.parametrize("lang", ["PT", "EN"])
@pytest.mark.parametrize("tidy", [False, True])
def test_update_csv_acumulado_guarda_todos_os_meses(
    acumulado: INEClient, tmp_path: Path, tidy: bool, lang: str
) -> None:
    """This function checks that the cumulative periods of a year are stored one by one, month after month."""
    csv = tmp_path / "exp.csv"
    acumulado.lang = lang
    # O ficheiro cresce um mês de cada vez, como num uso mensal.
    for i, mes in enumerate(["2005-10", "2005-11", "2005-12", "2006-01", "2006-02"], 1):
        novas = acumulado.update_csv(csv, "0002743", fim=mes, tidy=tidy)
        assert len(novas) == 3
        assert len(pd.read_csv(csv)) == 3 * i
    data = "date" if tidy else "periodo"
    assert pd.read_csv(csv)[data].nunique() == 5
    antes = csv.read_bytes()
    assert acumulado.update_csv(csv, "0002743", tidy=tidy).empty
    assert acumulado.new_observations(csv, "0002743", tidy=tidy).empty
    assert csv.read_bytes() == antes


def test_update_csv_recusa_tidy_acumulado_antigo(
    acumulado: INEClient, tmp_path: Path
) -> None:
    """
    This function checks that a tidy file with one cumulative row a year is refused, not completed.

    Até à versão 0.8.0, os períodos acumulados de um ano tinham todos a data 1
    de janeiro e o ficheiro só guardava o último.
    """
    csv = tmp_path / "exp.csv"
    csv.write_text(
        "date,indicator,geo,value,unit\n"
        "2005-01-01,0002743,ES,300.0,Euro (€)\n"
        "2006-01-01,0002743,ES,500.0,Euro (€)\n",
        encoding="utf-8",
    )
    antes = csv.read_bytes()
    antigo = pd.read_csv(csv, dtype={"indicator": str})
    with pytest.raises(ValueError, match=r"exp\.csv.*0002743.*obtenha"):
        acumulado.update_csv(csv, "0002743", inicio="2006-02", tidy=True)
    with pytest.raises(ValueError, match=r"exp\.csv.*0002743.*obtenha"):
        acumulado.new_observations(csv, "0002743", tidy=True)
    with pytest.raises(ValueError, match=r"0002743.*obtenha"):
        acumulado.new_observations(antigo, "0002743", tidy=True)
    assert csv.read_bytes() == antes


def test_update_csv_tidy_com_outro_indicador_e_acumulado(
    cliente: INEClient, acumulado: INEClient, tmp_path: Path
) -> None:
    """This function checks that rows of another indicator do not make a cumulative update fail."""
    csv = tmp_path / "dois.csv"
    mensal = cliente.obter("0011889", dims={3: ["17"]}, tidy=True)
    mensal.drop(columns="dim_3").to_csv(csv, index=False)
    assert len(acumulado.update_csv(csv, "0002743", tidy=True)) == 15
    assert acumulado.update_csv(csv, "0002743", tidy=True).empty
    assert len(pd.read_csv(csv)) == 18


def test_update_csv_corrige_a_data_dos_acumulados_antigos(
    acumulado: INEClient, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """
    This function checks that an old default-shape file ends with one date per period.

    Até à versão 0.8.0, ``periodo`` era 1 de janeiro em todos os períodos
    acumulados do ano; ``periodo_cod`` sempre esteve certo.
    """
    csv = tmp_path / "exp.csv"
    antigo = acumulado.obter("0002743", fim="2006-01")
    antigo["periodo"] = pd.to_datetime(antigo["periodo"].dt.strftime("%Y-01-01"))
    antigo.to_csv(csv, index=False)
    with caplog.at_level("WARNING", logger="ine"):
        assert len(acumulado.new_observations(csv, "0002743")) == 3
        assert len(acumulado.new_observations(antigo, "0002743")) == 3
    assert caplog.text.count("1 de janeiro") == 2
    # Mesmo com uma janela, todas as linhas guardadas ficam com a sua data.
    novas = acumulado.update_csv(csv, "0002743", inicio="2006-02")
    assert novas["periodo_cod"].unique().tolist() == ["S18A200602"]
    novo = tmp_path / "novo.csv"
    acumulado.update_csv(novo, "0002743")
    assert csv.read_bytes() == novo.read_bytes()
    # Sem linhas novas, a data é corrigida na mesma e nada conta como revisto.
    antigo = acumulado.obter("0002743")
    antigo["periodo"] = pd.to_datetime(antigo["periodo"].dt.strftime("%Y-01-01"))
    antigo.to_csv(csv, index=False)
    assert acumulado.update_csv(csv, "0002743").empty
    assert pd.read_csv(csv)["periodo"].nunique() == 5


@pytest.mark.parametrize("tidy", [False, True])
def test_new_observations_codigo_na_nao_e_valor_em_falta(
    acumulado: INEClient, tmp_path: Path, tidy: bool
) -> None:
    """This function checks that the country code ``NA`` read from a CSV stays a code."""
    csv = tmp_path / "exp.csv"
    acumulado.update_csv(csv, "0002743", dims={2: ["ES", "NA"]}, tidy=tidy)
    novas = acumulado.new_observations(
        csv, "0002743", dims={2: ["ES", "NA"]}, tidy=tidy
    )
    assert novas.empty
