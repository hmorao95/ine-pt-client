"""
This module is the package's entry point, which allows ``python -m ine``.

Delega em :func:`ine.cli.cli`, que lança a interface de linha de comandos gerada
pelo Fire, tal como o comando ``ine`` instalado pelo pacote.
"""

from ine.cli import cli  # For the CLI entry point

if __name__ == "__main__":
    cli()
