"""Testes da interface de linha de comandos (``ine.cli``) e da coerência de versões.

A CLI cria o seu próprio cliente, por isso a API simulada liga-se ao nível da
classe ``INEClient`` e as pausas entre pedidos anulam-se. Os subcomandos correm
pelo Fire, através de ``main([...])`` ou de ``fire.Fire(_Cli, command=[...])``.
"""

from __future__ import annotations

from pathlib import Path

import fire
import pandas as pd
import pytest
import requests

import ine
from ine import INEClient
from ine.__main__ import main as main_antigo
from ine.cli import _Cli, _normalizar_dims, main
from tests.test_client import FakeAPI

RAIZ = Path(__file__).resolve().parents[1]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAPI:
    """Liga todos os clientes à API simulada e anula as pausas."""
    api = FakeAPI()
    monkeypatch.setattr(
        INEClient, "_get", lambda self, url, params: api.get(url, params)
    )
    monkeypatch.setattr("ine.client.time.sleep", lambda _s: None)
    return api


def test_cli_metadados(fake: FakeAPI, capsys: pytest.CaptureFixture[str]) -> None:
    """Forma antiga sem --dados: mostra só a metainformação e não pede dados."""
    main(["0011889"])
    out = capsys.readouterr().out
    assert "varcd: 0011889" in out
    assert "periodicidade: Mensal" in out
    assert "dim 3: Atividade económica (CAE Rev. 3) (2 categorias)" in out
    assert "17: Pasta, papel e cartão" in out
    assert fake.chamadas == []


def test_cli_dados(fake: FakeAPI, capsys: pytest.CaptureFixture[str]) -> None:
    """Forma antiga com --dados e --inicio: mostra a amostra já recortada."""
    main(["0011889", "--dados", "--inicio", "2005-02-01"])
    out = capsys.readouterr().out
    # 2 períodos (fev. e mar.) x 2 setores, num único pedido de dados.
    assert "4 observações" in out
    assert "S3A200502" in out
    assert "S3A200501" not in out
    assert len(fake.chamadas) == 1


def test_main_antigo_continua_importavel() -> None:
    """``ine.__main__.main`` e ``ine.main`` são a mesma função da CLI."""
    assert main_antigo is main
    assert ine.main is main


def test_subcomandos(fake: FakeAPI) -> None:
    """metadados, titulo, periodos e inspecionar devolvem o texto esperado."""
    cli = _Cli()
    assert "varcd: 0011889" in fire.Fire(cli, command=["metadados", "0011889"])
    titulo = fire.Fire(cli, command=["titulo", "0011889"])
    assert titulo == "Índice de produção industrial"
    periodos = fire.Fire(cli, command=["periodos", "0011889"])
    # Ordem cronológica, com a data vinda de categ_ord.
    assert periodos.index("S3A200501") < periodos.index("S3A200503")
    assert "2005-02-01" in periodos
    texto = fire.Fire(cli, command=["inspecionar", "0011889", "--dados"])
    assert "6 observações" in texto


def test_obter_filtra_e_escreve(
    fake: FakeAPI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O subcomando obter filtra por dimensão, mostra a tabela e escreve CSV/JSON em outputs/."""
    monkeypatch.chdir(tmp_path)
    cli = _Cli()
    texto = fire.Fire(
        cli, command=["obter", "0011889", "--dims", "{3: [17]}", "--fim", "2005-01-31"]
    )
    assert "Pasta, papel e cartão" in texto
    assert "Produtos químicos" not in texto
    assert fake.chamadas[-1]["Dim3"] == "17"

    estado = fire.Fire(cli, command=["obter", "0011889", "--out", "ipi.csv"])
    assert estado.startswith("Escritas 6 linhas")
    assert len(pd.read_csv(tmp_path / "outputs" / "ipi.csv")) == 6

    destino = tmp_path / "sub" / "ipi.json"
    destino.parent.mkdir()
    fire.Fire(cli, command=["obter", "0011889", "--out", str(destino)])
    assert destino.exists()


def test_normalizar_dims() -> None:
    """Códigos lidos pelo Fire como números passam a texto."""
    assert _normalizar_dims(None) is None
    assert _normalizar_dims({"3": 17, 4: ["A", 2]}) == {3: "17", 4: ["A", "2"]}


def test_erros_esperados_saem_com_codigo_1(
    fake: FakeAPI,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """Uma extensão inválida ou uma falha HTTP dão uma linha e código de saída 1."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["obter", "0011889", "--out", "x.txt"])
    assert exc.value.code == 1
    assert "extensão não suportada" in capsys.readouterr().err

    def falha(self: INEClient, url: str, params: object) -> str:
        msg = "503 Server Error"
        raise requests.HTTPError(msg)

    monkeypatch.setattr(INEClient, "_get", falha)
    with pytest.raises(SystemExit):
        main(["titulo", "0011889"])
    assert "503 Server Error" in capsys.readouterr().err


def test_versao_coincide_com_citation() -> None:
    """A versão do pyproject.toml, do CITATION.cff, do README e do pacote coincidem."""
    pyproject = (RAIZ / "pyproject.toml").read_text("utf-8")
    citation = (RAIZ / "CITATION.cff").read_text("utf-8")
    readme = (RAIZ / "README.md").read_text("utf-8")
    versao = pyproject.split('version = "', 1)[1].split('"', 1)[0]
    assert f'version: "{versao}"' in citation
    assert f"(version {versao})" in readme
    assert ine.__version__ == versao
