"""
This module tests the command-line interface (``ine.cli``) and the version consistency.

A CLI cria o seu próprio cliente, por isso a API simulada liga-se ao nível da
classe ``INEClient`` e as pausas entre pedidos anulam-se. Os subcomandos correm
pelo Fire, através de ``cli([...])`` ou de ``fire.Fire(_Cli, command=[...])``.
"""

from __future__ import annotations  # For postponed evaluation of annotations

import io  # For the fake console streams
import json  # For editing the fake metadata
from pathlib import Path  # For the repository root and output paths
from typing import Any, override  # For loose types and the overridden stream methods

import fire  # For running the CLI class through Fire
import pandas as pd  # For reading the written CSV files
import pytest  # For fixtures, output capture and monkeypatching
import requests  # For the HTTP error raised by the fake
from fire import decorators  # For reading the parse functions set on each subcommand

import ine  # For the package's version and main entry point
from ine import INEClient  # For patching the client's requests
from ine.cli import (
    _COMANDOS,  # For the list of known subcommands
    _PARAMETROS_CODIGO,  # For the parameters kept as text
    _Cli,  # For driving the subcommands through Fire
    _codigo_texto,  # For the quote-stripping code parser
    _literal_com_codigos,  # For the leading-zero aware literal parser
    _manter_codigos_em_texto,  # For installing the code-keeping parsers
    _normalizar_dims,  # For the --dims normaliser
    _saidas_utf8,  # For switching redirected outputs to UTF-8
    cli,  # For the command's entry point
)
from tests import test_client  # For patching the fake metadata
from tests.test_client import FakeAPI, FakeAPIErros  # For the simulated INE API
from tests.test_tidy import COLUNAS_TIDY  # For the expected tidy columns

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAPI:
    """This function connects every client to the simulated API and cancels the pauses."""
    api = FakeAPI()
    monkeypatch.setattr(
        INEClient, "_get", lambda self, url, params: api.get(url, params)
    )
    monkeypatch.setattr("ine.client.time.sleep", lambda _s: None)
    return api


def test_cli_metadados(fake: FakeAPI, capsys: pytest.CaptureFixture[str]) -> None:
    """This function checks that the old form without --dados shows only the metadata and requests no data."""
    cli(["0011889"])
    out = capsys.readouterr().out
    assert "varcd: 0011889" in out
    assert "periodicidade: Mensal" in out
    assert "dim 3: Atividade económica (CAE Rev. 3) (2 categorias)" in out
    assert "17: Pasta, papel e cartão" in out
    assert fake.chamadas == []


def test_cli_dados(fake: FakeAPI, capsys: pytest.CaptureFixture[str]) -> None:
    """This function checks that the old form with --dados and --inicio shows the already trimmed sample."""
    cli(["0011889", "--dados", "--inicio", "2005-02-01"])
    out = capsys.readouterr().out
    # 2 períodos (fev. e mar.) x 2 setores, num único pedido de dados.
    assert "4 observações" in out
    assert "S3A200502" in out
    assert "S3A200501" not in out
    assert len(fake.chamadas) == 1


def test_main_continua_exportado() -> None:
    """This function checks that ``ine.main`` is still the CLI function, ``ine.cli.cli``."""
    assert ine.main is cli


@pytest.mark.usefixtures("fake")
def test_metadados_mostra_a_potencia_de_dez(monkeypatch: pytest.MonkeyPatch) -> None:
    """This function checks that the unit printed by metadados names the power of ten."""
    meta = json.loads(test_client._meta_json())
    meta[0]["Potencia10"] = "6"
    monkeypatch.setattr(test_client, "_meta_json", lambda: json.dumps(meta))
    texto = fire.Fire(_Cli(), command=["metadados", "0011889"])
    assert "unidade: Índice x 10^6" in texto


def test_subcomandos(fake: FakeAPI) -> None:
    """This function checks that metadados, titulo, periodos and inspecionar return the expected text."""
    app = _Cli()
    assert "varcd: 0011889" in fire.Fire(app, command=["metadados", "0011889"])
    titulo = fire.Fire(app, command=["titulo", "0011889"])
    assert titulo == "Índice de produção industrial"
    periodos = fire.Fire(app, command=["periodos", "0011889"])
    # Ordem cronológica, com a data vinda de categ_ord.
    assert periodos.index("S3A200501") < periodos.index("S3A200503")
    assert "2005-02-01" in periodos
    texto = fire.Fire(app, command=["inspecionar", "0011889", "--dados"])
    assert "6 observações" in texto


def test_cli_procurar(fake: FakeAPI) -> None:
    """This function checks that the procurar subcommand shows codes and names, or says there were no results."""
    app = _Cli()
    texto = fire.Fire(
        app, command=["procurar", "preços na produção", "--max_resultados", "5"]
    )
    assert "0011991" in texto
    assert "0011988" in texto
    assert "S3A202609" in texto
    assert fake.chamadas == []  # nenhum pedido à API de dados do INE
    assert fire.Fire(app, command=["procurar", "nada"]) == "Sem resultados para 'nada'."
    # A forma antiga (``ine VARCD``) não engole o novo subcomando.
    assert "procurar" in _COMANDOS


def test_obter_filtra_e_escreve(
    fake: FakeAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that the obter subcommand filters by dimension, shows the table and writes CSV/JSON in outputs/."""
    monkeypatch.chdir(tmp_path)
    app = _Cli()
    texto = fire.Fire(
        app, command=["obter", "0011889", "--dims", "{3: [17]}", "--fim", "2005-01-31"]
    )
    assert "Pasta, papel e cartão" in texto
    assert "Produtos químicos" not in texto
    assert fake.chamadas[-1]["Dim3"] == "17"

    estado = fire.Fire(app, command=["obter", "0011889", "--out", "ipi.csv"])
    assert estado.startswith("Escritas 6 linhas")
    assert len(pd.read_csv(tmp_path / "outputs" / "ipi.csv")) == 6

    destino = tmp_path / "sub" / "ipi.json"
    destino.parent.mkdir()
    fire.Fire(app, command=["obter", "0011889", "--out", str(destino)])
    assert destino.exists()


def test_obter_fim_ano_simples_cobre_o_ano(
    fake: FakeAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that ``--fim 2005`` (which Fire passes as an int) includes the whole year."""
    monkeypatch.chdir(tmp_path)
    fire.Fire(_Cli(), command=["obter", "0011889", "--fim", "2005", "--out", "a.csv"])
    df = pd.read_csv(tmp_path / "outputs" / "a.csv")
    assert set(df["periodo_cod"]) == {"S3A200501", "S3A200502", "S3A200503"}


def test_limites_chegam_como_foram_escritos(
    pedidos: list[dict[str, Any]], capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that Fire does not turn the month ``2005.10`` into January."""
    cli(["obter", "0011889", "--inicio", "2005.10", "--fim", "200511"])
    assert (pedidos[-1]["inicio"], pedidos[-1]["fim"]) == ("2005.10", "200511")
    capsys.readouterr()


def test_data_ambigua_sai_com_erro(
    fake: FakeAPI, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that a day-first date gives an ``Erro:`` line, no request and no file."""
    destino = tmp_path / "ipi.csv"
    with pytest.raises(SystemExit) as saida:
        cli(["obter", "0011889", "--fim", "01/03/2005", "--out", str(destino)])
    assert saida.value.code == 1
    assert "Erro: data ambígua: '01/03/2005'" in capsys.readouterr().err
    assert fake.chamadas == []
    assert not destino.exists()


def test_normalizar_dims() -> None:
    """This function checks that codes read by Fire as numbers become text."""
    assert _normalizar_dims(None) is None
    assert _normalizar_dims({"3": 17, 4: ["A", 2]}) == {3: "17", 4: ["A", "2"]}
    # Tuplo e conjunto são listas de códigos (o conjunto, ordenado), não texto.
    assert _normalizar_dims({3: (17, 20), 4: {"B", "A"}}) == {
        3: ["17", "20"],
        4: ["A", "B"],
    }
    assert _normalizar_dims({1: frozenset({"S3A200502", "S3A200501"})}) == {
        1: ["S3A200501", "S3A200502"]
    }


@pytest.mark.parametrize("extensao", ["csv", "json", "parquet"])
def test_obter_escrita_falhada_mantem_o_ficheiro(
    fake: FakeAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extensao: str
) -> None:
    """This function checks that a write that fails halfway leaves the earlier file as it was, and nothing else."""
    destino = tmp_path / f"ipi.{extensao}"
    comando = ["obter", "0011889", "--out", str(destino)]
    fire.Fire(_Cli(), command=comando)
    antes = destino.read_bytes()

    def falhar(_df: pd.DataFrame, caminho: Path, **_k: object) -> None:
        Path(caminho).write_text("metade", encoding="utf-8")
        msg = "disco cheio"
        raise OSError(msg)

    monkeypatch.setattr(pd.DataFrame, f"to_{extensao}", falhar)
    with pytest.raises(OSError, match="disco cheio"):
        fire.Fire(_Cli(), command=comando)
    assert destino.read_bytes() == antes
    assert [p.name for p in tmp_path.iterdir()] == [destino.name]


@pytest.mark.parametrize("dims", ["{3: [17,", "3"])
def test_dims_invalido_sai_com_erro(
    fake: FakeAPI, capsys: pytest.CaptureFixture[str], dims: str
) -> None:
    """This function checks that a --dims that is not a dictionary gives ``Erro: ...`` and exit code 1, without a traceback."""
    with pytest.raises(SystemExit) as exc:
        cli(["obter", "0011889", "--dims", dims])
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "Erro: --dims deve ser um dicionário" in err
    assert "Traceback" not in err
    assert not fake.chamadas


@pytest.fixture
def pedidos(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """This function replaces ``INEClient.obter`` with a record of what the CLI passes to it."""
    registo: list[dict[str, Any]] = []

    def obter(self: INEClient, varcd: str, **kwargs: Any) -> pd.DataFrame:
        registo.append({"varcd": varcd, **kwargs})
        return pd.DataFrame()

    monkeypatch.setattr(INEClient, "obter", obter)
    return registo


@pytest.mark.parametrize(
    ("comando", "dims"),
    [
        # Um código com zero à esquerda fazia o Fire desistir do dicionário.
        (["obter", "0011889", "--dims", "{2: 0101}"], {2: "0101"}),
        (["obter", "0011889", "--dims", "{3: [01, 02]}"], {3: ["01", "02"]}),
        # Um código só de zeros virava o inteiro 0.
        (["obter", "0011889", "--dims", "{3: 00}"], {3: "00"}),
        # O resto lê-se como antes.
        (["obter", "0011889", "--dims", "{3: [17, 20]}"], {3: ["17", "20"]}),
        (["obter", "0011889", "--dims", '{3: ["01", "1.10"]}'], {3: ["01", "1.10"]}),
        (
            ["obter", "0011889", "--dims", "{1: S7A2020, 3: 011}"],
            {1: "S7A2020", 3: "011"},
        ),
        # A forma --opção=valor, a opção antes do posicional e a forma posicional.
        (["obter", "0011889", "--dims={2: 0101}"], {2: "0101"}),
        (["obter", "--dims", "{2: 0101}", "0011889"], {2: "0101"}),
        (["obter", "0011889", "{2: 0101}"], {2: "0101"}),
        # Um conjunto ou um tuplo do Fire é uma lista de códigos, não "{17, 20}".
        (["obter", "0011889", "--dims", "{3: {20, 17}}"], {3: ["17", "20"]}),
        (["obter", "0011889", "--dims", "{3: (17, 20)}"], {3: ["17", "20"]}),
    ],
)
def test_cli_mantem_zeros_a_esquerda_em_dims(
    comando: list[str], dims: dict[int, Any], pedidos: list[dict[str, Any]]
) -> None:
    """This function checks that the ``--dims`` codes reach the client with their leading zeros."""
    _manter_codigos_em_texto()
    fire.Fire(_Cli(), command=comando)
    assert pedidos[-1] == {
        "varcd": "0011889",
        "dims": dims,
        "inicio": None,
        "fim": None,
        "tidy": False,
    }


@pytest.mark.parametrize("varcd", ["0011889", '"0011889"', "'0011889'"])
def test_cli_mantem_varcd_em_texto(varcd: str, pedidos: list[dict[str, Any]]) -> None:
    """This function checks that the ``varcd`` arrives as it was written, even when already in quotes."""
    _manter_codigos_em_texto()
    fire.Fire(_Cli(), command=["obter", varcd])
    assert pedidos[-1]["varcd"] == "0011889"


def test_main_mantem_codigos(pedidos: list[dict[str, Any]]) -> None:
    """This function checks that the entry point applies the code handling itself."""
    cli(["--log-level", "warning", "obter", "0011889", "--dims", "{3: [01, 02]}"])
    assert pedidos[-1]["dims"] == {3: ["01", "02"]}


def test_todos_os_subcomandos_com_codigos_os_mantem() -> None:
    """This function checks that every subcommand with a code or a date gets the parsing function."""
    _manter_codigos_em_texto()
    for nome in ("metadados", "periodos", "titulo"):
        nomeados = decorators.GetParseFns(getattr(_Cli, nome))["named"]
        assert nomeados == {"varcd": _codigo_texto}
    nomeados = decorators.GetParseFns(_Cli.inspecionar)["named"]
    assert nomeados == dict.fromkeys(("varcd", "inicio", "fim"), _codigo_texto)
    nomeados = decorators.GetParseFns(_Cli.obter)["named"]
    assert nomeados == _PARAMETROS_CODIGO


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("{2: 0101}", {2: "0101"}),
        ('{2: \'0101\', 3: "0x\\" 01"}', {2: "0101", 3: '0x" 01'}),
        ("{3: [17, 1.5]}", {3: [17, 1.5]}),
        ("0101", "0101"),
        ("00", "00"),
    ],
)
def test_literal_com_codigos(texto: str, esperado: object) -> None:
    """This function checks that only numeric words with a leading zero outside quotes become text."""
    assert _literal_com_codigos(texto) == esperado


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("0011889", "0011889"),
        ('"0011889"', "0011889"),
        ("\"x'", "\"x'"),
        ('"', '"'),
        ("", ""),
    ],
)
def test_codigo_texto(texto: str, esperado: str) -> None:
    """This function checks that only one pair of matching quotes around the whole value is removed."""
    assert _codigo_texto(texto) == esperado


def test_erros_esperados_saem_com_codigo_1(
    fake: FakeAPI,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """This function checks that an invalid extension or an HTTP failure gives one line and exit code 1."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli(["obter", "0011889", "--out", "x.txt"])
    assert exc.value.code == 1
    assert "extensão não suportada" in capsys.readouterr().err

    def falha(self: INEClient, url: str, params: object) -> str:
        msg = "503 Server Error"
        raise requests.HTTPError(msg)

    monkeypatch.setattr(INEClient, "_get", falha)
    with pytest.raises(SystemExit):
        cli(["titulo", "0011889"])
    assert "503 Server Error" in capsys.readouterr().err


def test_versao_coincide_com_citation() -> None:
    """This function checks that the versions in pyproject.toml, CITATION.cff, the README and the package match."""
    pyproject = (RAIZ / "pyproject.toml").read_text("utf-8")
    citation = (RAIZ / "CITATION.cff").read_text("utf-8")
    readme = (RAIZ / "README.md").read_text("utf-8")
    versao = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{versao}"' in citation
    assert f"(version {versao})" in readme
    assert ine.__version__ == versao


def test_resposta_de_erro_do_ine_sai_com_codigo_1(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """This function checks that a missing indicator or an invalid category gives ``Erro: <msg do INE>`` and exit code 1."""
    api = FakeAPIErros()
    monkeypatch.setattr(
        INEClient, "_get", lambda self, url, params: api.get(url, params)
    )
    monkeypatch.setattr("ine.client.time.sleep", lambda _s: None)
    for comando in (
        ["titulo", "9999999"],
        ["metadados", "9999999"],
        ["periodos", "9999999"],
        ["obter", "0011889", "--dims", '{3: ["99"]}', "--inicio", "2005-01"],
    ):
        with pytest.raises(SystemExit) as exc:
            cli(comando)
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "Erro: o INE recusou o pedido" in err
        assert "Traceback" not in err
    # A categoria inválida falha ao 1.º pedido de dados, sem ir período a período.
    assert len(api.chamadas) == 1


class _Consola(io.TextIOWrapper):
    """This class is a cp1252 stream that claims to be an interactive console."""

    @override
    def isatty(self) -> bool:
        """This method says it is a console."""
        return True


class _Teimoso(io.TextIOWrapper):
    """This class is a cp1252 stream that refuses to change its encoding."""

    @override
    def reconfigure(self, **_kwargs: Any) -> None:
        """This method refuses, as a stream with data still to write could refuse."""
        msg = "não pode mudar"
        raise ValueError(msg)


def test_saidas_utf8_em_ficheiros_e_pipes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """This function checks that redirected stdout/stderr switch to UTF-8 while the console stays as it is."""
    with (
        (tmp_path / "out.txt").open("w", encoding="cp1252") as out,
        (tmp_path / "err.txt").open("w", encoding="cp1252") as err,
        _Consola(io.BytesIO(), encoding="cp1252") as consola,
        _Teimoso(io.BytesIO(), encoding="cp1252") as teimoso,
    ):
        # O colorama pode embrulhar sys.stdout: muda-se também o original.
        monkeypatch.setattr("sys.stdout", object())
        monkeypatch.setattr("sys.__stdout__", out)
        monkeypatch.setattr("sys.stderr", err)
        monkeypatch.setattr("sys.__stderr__", None)
        _saidas_utf8()
        assert out.encoding == "utf-8"
        assert err.encoding == "utf-8"
        out.write("CO\u2082 \u2265 1")  # fora do cp1252: já não falha

        monkeypatch.setattr("sys.stdout", consola)
        monkeypatch.setattr("sys.__stdout__", teimoso)
        _saidas_utf8()
        assert consola.encoding == "cp1252"
        assert teimoso.encoding == "cp1252"
    assert (tmp_path / "out.txt").read_text("utf-8") == "CO\u2082 \u2265 1"


def test_cli_tidy_parquet_e_update_csv(
    fake: FakeAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """This function checks that --tidy, to-parquet, update-csv and obter --out .parquet work through the CLI."""
    monkeypatch.chdir(tmp_path)
    app = _Cli()
    texto = fire.Fire(app, command=["obter", "0011889", "--tidy"])
    assert "unit" in texto
    assert "periodo_label" not in texto

    estado = fire.Fire(app, command=["to-parquet", "x.parquet", "0011889", "--tidy"])
    assert "x.parquet" in estado
    lido = pd.read_parquet(tmp_path / "outputs" / "x.parquet")
    assert list(lido.columns) == COLUNAS_TIDY

    fire.Fire(app, command=["obter", "0011889", "--out", "y.parquet"])
    assert len(pd.read_parquet(tmp_path / "outputs" / "y.parquet")) == 6

    estado = fire.Fire(
        app, command=["update-csv", "u.csv", "0011889", "--dims", "{3: [17]}"]
    )
    assert estado.startswith("3 linhas novas/revistas")
    fire.Fire(app, command=["update_csv", "t.csv", "0011889", "--tidy"])
    assert list(pd.read_csv(tmp_path / "outputs" / "t.csv").columns) == COLUNAS_TIDY


def test_main_reconhece_comandos_novos(
    fake: FakeAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """This function checks that cli() does not mistake the new commands for the old ``ine VARCD`` form."""
    monkeypatch.chdir(tmp_path)
    cli(["update-csv", "m.csv", "0011889"])
    assert "6 linhas novas/revistas" in capsys.readouterr().out
