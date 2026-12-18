"""Testes dos registos (logging) do cliente e da CLI.

Nada aqui toca na rede: os pedidos HTTP são servidos por uma sessão simulada ou
pela API simulada de ``tests.test_client``, e os ficheiros de registo vão para
``tmp_path``.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, ClassVar

import colorlog
import fire
import pytest

from ine import META_URL, INEClient
from ine.cli import _CLI_HANDLER_FLAG, _Cli, _configure_logging, cli
from tests.test_client import FakeAPI, _ligar, _meta_json

if TYPE_CHECKING:
    from pathlib import Path


class _RespostaFalsa:
    """Substituto mínimo de :class:`requests.Response`."""

    status_code = 200
    encoding: str | None = None

    def __init__(self, texto: str) -> None:
        """Guarda o corpo da resposta."""
        self.text = texto

    def raise_for_status(self) -> None:
        """Não falha: a resposta simulada é sempre um sucesso."""


class _SessaoFalsa:
    """Substituto mínimo de :class:`requests.Session` que serve a metainformação."""

    headers: ClassVar[dict[str, str]] = {}

    @staticmethod
    def get(url: str, **_kwargs: Any) -> _RespostaFalsa:
        """Devolve a metainformação de exemplo para qualquer pedido."""
        assert url == META_URL
        return _RespostaFalsa(_meta_json())


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAPI:
    """Liga todos os clientes à API simulada e anula as pausas."""
    api = FakeAPI()
    monkeypatch.setattr(
        INEClient, "_get", lambda self, url, params: api.get(url, params)
    )
    monkeypatch.setattr("ine.client.time.sleep", lambda _s: None)
    return api


# --------------------------------------------------------------------------- #
# Biblioteca
# --------------------------------------------------------------------------- #


def test_biblioteca_silenciosa_por_omissao() -> None:
    """Importar o pacote só liga um NullHandler ao logger ``ine``."""
    log = logging.getLogger("ine")
    assert any(isinstance(h, logging.NullHandler) for h in log.handlers)


def test_pedido_e_estado_http_registados(caplog: pytest.LogCaptureFixture) -> None:
    """Cada GET regista o endpoint, os parâmetros, o estado HTTP e o tempo."""
    sessao: Any = _SessaoFalsa()
    cliente = INEClient(session=sessao)
    with caplog.at_level(logging.DEBUG, logger="ine"):
        cliente.metadados("0011889")
    assert "GET pindicaMeta.jsp varcd=0011889&lang=PT" in caplog.text
    assert "HTTP 200 de pindicaMeta.jsp em" in caplog.text


def test_obter_regista_blocos_e_resumo(caplog: pytest.LogCaptureFixture) -> None:
    """``obter`` regista cada bloco em DEBUG e um resumo em INFO."""
    cliente = INEClient(pausa=0, pausa_lento=0)
    _ligar(cliente, FakeAPI())
    with caplog.at_level(logging.DEBUG, logger="ine"):
        cliente.obter("0011889")
    assert "varcd=0011889: bloco 1, 3 período(s) (S3A200501 a S3A200503)" in caplog.text
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert "varcd=0011889: obtidas 6 linhas (3 período(s)) em 1 pedido(s)" in info


def test_obter_modo_lento_conta_pedidos(caplog: pytest.LogCaptureFixture) -> None:
    """No modo período a período, o resumo conta todos os pedidos feitos."""
    cliente = INEClient(pausa=0, pausa_lento=0)
    _ligar(cliente, FakeAPI(modo_lento=True))
    with caplog.at_level(logging.INFO, logger="ine"):
        cliente.obter("0011889")
    assert "obtidas 6 linhas (3 período(s)) em 3 pedido(s)" in caplog.text
    # A mensagem que já existia mantém-se.
    assert "vários períodos por pedido: não (mais lento)" in caplog.text


def test_pausas_registadas(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """As pausas entre pedidos aparecem em DEBUG (e não se dorme no teste)."""
    pausas: list[float] = []
    monkeypatch.setattr("ine.client.time.sleep", pausas.append)
    cliente = INEClient(pausa=0.5, pausa_lento=1.5)
    _ligar(cliente, FakeAPI())
    with caplog.at_level(logging.DEBUG, logger="ine"):
        cliente.obter("0011889")
    assert pausas == [0.5]
    assert "Pausa de 0.5s entre pedidos" in caplog.text


# --------------------------------------------------------------------------- #
# _configure_logging
# --------------------------------------------------------------------------- #


def test_configure_logging_rejeita_nivel_desconhecido() -> None:
    """Um nível mal escrito é um erro claro, não um valor por omissão silencioso."""
    with pytest.raises(ValueError, match="log_level tem de ser um de"):
        _configure_logging("alto")


def test_configure_logging_nao_acumula_handlers() -> None:
    """Reconfigurar substitui os handlers da CLI em vez de juntar mais."""
    _configure_logging("INFO")
    _configure_logging("DEBUG")
    log = logging.getLogger("ine")
    nossos = [h for h in log.handlers if getattr(h, _CLI_HANDLER_FLAG, False)]
    assert len(nossos) == 1
    assert log.level == logging.DEBUG


def test_configure_logging_consola_vai_para_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Os registos da consola vão para stderr, para que stdout se possa encadear."""
    _configure_logging("INFO")
    logging.getLogger("ine").info("olá do registo")
    capturado = capsys.readouterr()
    assert "olá do registo" in capturado.err
    assert "olá do registo" not in capturado.out


def test_configure_logging_ficheiro_recebe_debug(tmp_path: Path) -> None:
    """O ficheiro recebe DEBUG mesmo quando a consola está mais calada."""
    ficheiro = tmp_path / "ine.log"
    _configure_logging("WARNING", str(ficheiro))
    logging.getLogger("ine").debug("pormenor para o ficheiro")
    texto = ficheiro.read_text(encoding="utf-8")
    assert "ine - DEBUG - pormenor para o ficheiro" in texto


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def test_cli_mostra_info_por_omissao(
    fake: FakeAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    """Por omissão (INFO, como antes) o resumo aparece em stderr, não em stdout."""
    cli(["obter", "0011889"])
    capturado = capsys.readouterr()
    assert "obtidas 6 linhas" in capturado.err
    assert "vários períodos por pedido: sim" in capturado.err
    assert "obtidas" not in capturado.out
    assert logging.getLogger("ine").level == logging.INFO


def test_cli_log_level_warning_cala_a_consola(
    fake: FakeAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--log-level warning`` cala as linhas INFO."""
    cli(["obter", "0011889", "--log-level", "warning"])
    assert "obtidas" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "comando",
    [
        ["--log-level", "debug", "titulo", "0011889"],
        ["titulo", "0011889", "--log-level", "debug"],
    ],
)
def test_cli_log_level_antes_ou_depois(comando: list[str], fake: FakeAPI) -> None:
    """``--log-level`` funciona antes ou depois do subcomando."""
    saida = fire.Fire(_Cli, command=comando)
    assert saida == "Índice de produção industrial"
    assert logging.getLogger("ine").level == logging.DEBUG


def test_cli_forma_antiga_aceita_log_level(
    fake: FakeAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    """A forma antiga ``ine VARCD ...`` também aceita as opções de registo."""
    cli(["0011889", "--log-level", "error"])
    assert "varcd: 0011889" in capsys.readouterr().out
    assert logging.getLogger("ine").level == logging.ERROR


def test_cli_log_file_recebe_debug(fake: FakeAPI, tmp_path: Path) -> None:
    """``--log-file`` acumula o registo completo, incluindo a escrita do ficheiro."""
    ficheiro = tmp_path / "ine.log"
    saida = tmp_path / "ipi.csv"
    cli(["obter", "0011889", "--out", str(saida), "--log-file", str(ficheiro)])
    texto = ficheiro.read_text(encoding="utf-8")
    assert "ine - INFO - varcd=0011889: obtidas 6 linhas" in texto
    assert f"ine - DEBUG - Escritas 6 linhas em {saida}" in texto


def test_cli_log_file_sem_pasta_vai_para_outputs(
    fake: FakeAPI, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Um nome de ficheiro de registo sem pasta é escrito em ``outputs/``."""
    monkeypatch.chdir(tmp_path)
    cli(["titulo", "0011889", "--log-file", "ine.log"])
    assert (tmp_path / "outputs" / "ine.log").exists()


def test_main_escreve_traceback_no_log_file(
    fake: FakeAPI, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Num erro esperado, a consola mostra uma linha e o ficheiro o traceback."""
    ficheiro = tmp_path / "ine.log"
    destino = str(tmp_path / "x.txt")
    with pytest.raises(SystemExit):
        cli(["obter", "0011889", "--out", destino, "--log-file", str(ficheiro)])
    assert "Erro: extensão não suportada" in capsys.readouterr().err
    texto = ficheiro.read_text(encoding="utf-8")
    assert "Comando falhou" in texto
    assert "Traceback" in texto


def test_main_rejeita_nivel_desconhecido(capsys: pytest.CaptureFixture[str]) -> None:
    """Um ``--log-level`` inválido dá uma linha de erro e código de saída 1."""
    with pytest.raises(SystemExit) as exc:
        cli(["titulo", "0011889", "--log-level", "alto"])
    assert exc.value.code == 1
    assert "log_level tem de ser um de" in capsys.readouterr().err


def test_ficheiro_de_registo_sem_cores(tmp_path: Path) -> None:
    """Um traceback colorido na consola chega sem códigos ANSI ao ficheiro."""
    ficheiro = tmp_path / "cor.log"
    _configure_logging("DEBUG", str(ficheiro))
    log = logging.getLogger("ine")
    for handler in log.handlers:
        if isinstance(handler.formatter, colorlog.ColoredFormatter):
            handler.formatter.force_color = True

    def falha() -> None:
        msg = "falha de teste"
        raise RuntimeError(msg)

    try:
        falha()
    except RuntimeError as exc:
        log.debug("com traceback", exc_info=exc)
    texto = ficheiro.read_text(encoding="utf-8")
    assert "RuntimeError: falha de teste" in texto
    assert "\x1b[" not in texto
