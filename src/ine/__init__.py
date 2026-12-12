"""Cliente Python para a API JSON de indicadores do INE (Portugal)."""

from __future__ import annotations

# `main` continua a ser o nome exportado (``from ine import main``); a função
# chama-se agora `cli`, o alvo do comando ``ine``.
from ine.cli import cli as main

# Reexporta a superfície pública, para que se possa fazer
# `from ine import INEClient` sem ir aos submódulos.
from ine.client import (
    BASE_URL,
    CATALOGO_URL,
    DEFAULT_LANG,
    LIMITE_CATALOGO,
    LIMITE_INE,
    META_URL,
    INEClient,
)
from ine.models import Categoria, Dimensao, Metadados
from ine.parsing import sem_acentos, to_number
from ine.periods import parse_periodo

# Manter em sincronia com [project.version] no pyproject.toml e CITATION.cff.
__version__ = "0.6.0"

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
