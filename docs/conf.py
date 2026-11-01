"""Sphinx configuration for the ine-pt-api documentation site."""

from __future__ import annotations

import sys
from importlib import metadata
from pathlib import Path

# Import the package from src/ for autodoc. The editable install alone is not
# enough everywhere: Python 3.10 decodes .pth files with the locale encoding, so
# on Windows a checkout path with non-ASCII characters breaks it.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

project = "ine-pt-api"
author = "Hugo Morão"
copyright = "2026, Hugo Morão"  # noqa: A001 - Sphinx requires this global name

try:
    release = metadata.version("ine-pt-api")
except metadata.PackageNotFoundError:  # pragma: no cover - not installed
    release = "0.0.0"
version = release

extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.napoleon",  # Google-style docstrings
    "sphinx.ext.viewcode",
    "sphinx.ext.intersphinx",
    "myst_parser",  # Markdown pages
]

templates_path = ["_templates"]
exclude_patterns = ["_build", "Thumbs.db", ".DS_Store"]

# Autodoc: render type hints in the description, document members in source order.
# The package's docstrings are in Portuguese (like its identifiers) and are
# rendered as they are; the prose pages are in English.
autodoc_typehints = "description"
autodoc_member_order = "bysource"
autoclass_content = "both"
napoleon_google_docstring = True
napoleon_numpy_docstring = False

intersphinx_mapping = {
    "python": ("https://docs.python.org/3", None),
    "pandas": ("https://pandas.pydata.org/docs/", None),
}

html_theme = "pydata_sphinx_theme"
html_title = "ine-pt-api"
html_theme_options = {
    "github_url": "https://github.com/hmorao95/ine-pt-api",
    "navigation_with_keys": True,
}
