"""Testes da interface de linha de comandos (``ine.__main__``).

A CLI cria o seu próprio cliente, por isso a API simulada liga-se ao nível da
classe ``INEClient`` e as pausas entre pedidos anulam-se.
"""

from __future__ import annotations

import pytest

from ine import INEClient
from ine.__main__ import main
from tests.test_client import FakeAPI


@pytest.fixture
def fake(monkeypatch):
    """Liga todos os clientes à API simulada e anula as pausas."""
    api = FakeAPI()
    monkeypatch.setattr(
        INEClient, "_get", lambda self, url, params: api.get(url, params)
    )
    monkeypatch.setattr("ine.client.time.sleep", lambda _s: None)
    return api


def test_cli_metadados(fake, capsys):
    """Sem --dados, mostra só a metainformação e não pede dados."""
    main(["0011889"])
    out = capsys.readouterr().out
    assert "varcd: 0011889" in out
    assert "periodicidade: Mensal" in out
    assert "dim 3: Atividade económica (CAE Rev. 3) (2 categorias)" in out
    assert "17: Pasta, papel e cartão" in out
    assert fake.chamadas == []


def test_cli_dados(fake, capsys):
    """Com --dados e --inicio, mostra a amostra já recortada."""
    main(["0011889", "--dados", "--inicio", "2005-02-01"])
    out = capsys.readouterr().out
    # 2 períodos (fev. e mar.) x 2 setores, num único pedido de dados.
    assert "4 observações" in out
    assert "S3A200502" in out
    assert "S3A200501" not in out
    assert len(fake.chamadas) == 1
