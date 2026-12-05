"""Cliente Python para a API JSON de indicadores do INE (Portugal)."""

from __future__ import annotations

from ine.cli import main

# Reexporta a superfície pública, para que se possa fazer
# `from ine import INEClient` sem ir aos submódulos.
from ine.client import (
    BASE_URL,
    CATALOGO_URL,
    DEFAULT_LANG,
    LIMITE_CATALOGO,
    LIMITE_INE,
    META_URL,
    Categoria,
    Dimensao,
    INEClient,
    Metadados,
    parse_periodo,
    sem_acentos,
    to_number,
)

# Manter em sincronia com [project.version] no pyproject.toml e CITATION.cff.
__version__ = "0.5.0"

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
