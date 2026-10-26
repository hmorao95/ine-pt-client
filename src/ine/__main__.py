"""Ponto de entrada do módulo, que permite ``python -m ine``.

Delega em :func:`ine.cli.main`, que lança a interface de linha de comandos gerada
pelo Fire, tal como o comando ``ine`` instalado pelo pacote.
"""

from __future__ import annotations

# `main` continua importável daqui (``from ine.__main__ import main``), como antes.
from ine.cli import main

__all__ = ["main"]

if __name__ == "__main__":
    main()
