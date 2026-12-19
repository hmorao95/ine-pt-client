"""This module exposes the Python client for the JSON indicator API of INE (Portugal)."""

from __future__ import annotations  # For postponed evaluation of annotations

# `main` continua a ser o nome exportado (``from ine import main``); a função
# chama-se agora `cli`, o alvo do comando ``ine``.
from ine.cli import cli as main  # For re-exporting the CLI entry point as main

# Reexporta a superfície pública, para que se possa fazer
# `from ine import INEClient` sem ir aos submódulos.
from ine.client import (
    BASE_URL,  # For re-exporting the data endpoint URL
    CATALOGO_URL,  # For re-exporting the catalogue search URL
    DEFAULT_LANG,  # For re-exporting the default language
    LIMITE_CATALOGO,  # For re-exporting the catalogue's rate limit
    LIMITE_INE,  # For re-exporting INE's rate limit
    META_URL,  # For re-exporting the metadata endpoint URL
    INEClient,  # For re-exporting the client class
)
from ine.models import Categoria, Dimensao, Metadados  # For re-exporting the models
from ine.parsing import sem_acentos, to_number  # For re-exporting the parsing helpers
from ine.periods import parse_periodo  # For re-exporting the period parser

# Manter em sincronia com [project.version] no pyproject.toml e CITATION.cff.
__version__ = "0.7.0"

# __all__ define a API suportada e o que `from ine import *` expõe.
__all__ = [
    "BASE_URL",
    "CATALOGO_URL",
    "DEFAULT_LANG",
    "LIMITE_CATALOGO",
    "LIMITE_INE",
    "META_URL",
    "Categoria",
    "Dimensao",
    "INEClient",
    "Metadados",
    "__version__",
    "main",
    "parse_periodo",
    "sem_acentos",
    "to_number",
]
