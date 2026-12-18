"""This module provides the fixtures shared by the tests."""

from __future__ import annotations  # For postponed evaluation of annotations

import logging  # For resetting the package logger's level
from typing import TYPE_CHECKING  # For imports needed only by the type checker

import pytest  # For the autouse fixtures

from ine.cli import _CLI_HANDLER_FLAG  # For spotting the handlers the CLI attached

if TYPE_CHECKING:
    from collections.abc import Iterator  # For the fixture's generator type

# Fixtures do wrapkit: limitadores com o estado partilhado reposto.
pytest_plugins = ["wrapkit.testing"]


@pytest.fixture(autouse=True)
def _repor_limitadores(wrapkit_fresh_throttles: None) -> None:
    """
    This function forgets the requests the shared rate limiters recorded.

    Os limitadores com a mesma chave partilham o último pedido em todo o
    processo; sem isto, um teste herdaria a espera (ou o relógio falso) do
    anterior. O ``wrapkit_fresh_throttles`` do wrapkit repõe esse estado.
    """


@pytest.fixture(autouse=True)
def _repor_logger_do_pacote() -> Iterator[None]:
    """
    This function undoes any logging setup a test (or the CLI) has done.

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
