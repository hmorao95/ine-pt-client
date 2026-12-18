"""Fixtures partilhadas pelos testes."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest

from ine.cli import _CLI_HANDLER_FLAG

if TYPE_CHECKING:
    from collections.abc import Iterator

# Fixtures do wrapkit: limitadores com o estado partilhado reposto.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def _repor_limitadores(wrapkit_fresh_throttles: None) -> None:
    """Esquece os pedidos que os limitadores partilhados registaram.

    Os limitadores com a mesma chave partilham o último pedido em todo o
    processo; sem isto, um teste herdaria a espera (ou o relógio falso) do
    anterior. O ``wrapkit_fresh_throttles`` do wrapkit repõe esse estado.
    """


@pytest.fixture(autouse=True)
def _repor_logger_do_pacote() -> Iterator[None]:
    """Desfaz a configuração de registos que um teste (ou a CLI) tenha feito.

    A CLI liga handlers ao logger ``ine``; sem isto, ficariam presos ao stderr
    capturado de um teste anterior e os testes deixariam de ser independentes.
    """
    yield
    log = logging.getLogger("ine")
    for handler in list(log.handlers):
        if getattr(handler, _CLI_HANDLER_FLAG, False):
            log.removeHandler(handler)
            handler.close()
    log.setLevel(logging.NOTSET)
