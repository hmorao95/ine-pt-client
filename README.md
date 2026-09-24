# ine

[![CI](https://github.com/hmorao95/fetch_ine_pt/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/fetch_ine_pt/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](https://github.com/pre-commit/pre-commit)
[![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)](CHANGELOG.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

A typed Python client for the **Statistics Portugal (INE, Instituto Nacional
de Estatística)** JSON indicator API.

INE publishes its indicators through two JSON endpoints, `pindica.jsp` (data)
and `pindicaMeta.jsp` (metadata). They work, but have quirks that make a full
time series awkward to download. This client hides them:

- Works for **any** INE indicator (`varcd`), with any number of dimensions and
  any frequency (annual, quarterly, monthly).
- Reads the metadata into typed dataclasses (`Metadados`, `Dimensao`,
  `Categoria`): name, frequency, unit, dimensions and their categories.
- Downloads the **full** series. Without a `Dim1` filter the API returns only
  the latest period, so the client enumerates the period codes from the
  metadata and requests them in batches (comma-separated `Dim1`). If the API
  answers only one period per request, it falls back to period-by-period
  requests automatically.
- Returns a tidy `pandas` DataFrame with a parsed date (`periodo`) and a
  numeric value (`valor`). Dates come from the metadata's `categ_ord`
  (`AAAAMMDD`), with the textual label as a fallback.
- Keeps INE's confidential cells as `NaN`, with the reason in `sinal_conv_desc`
  (for example "Dado confidencial").
- Forces UTF-8 on responses (the API does not always declare it) and retries
  transient errors (429, 5xx) with exponential backoff.

No API key required; the data is public. The client is stateless: incremental
caching is left to the caller.

Code identifiers, docstrings and output columns are in Portuguese, following
INE's own naming (`obter` = fetch, `periodo` = period, `valor` = value).

## Quickstart

You need [git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/) installed.

```bash
# 1. Get the code
git clone https://github.com/hmorao95/fetch_ine_pt.git
cd fetch_ine_pt

# 2. Install it (uv creates a .venv and pulls dependencies)
uv sync

# 3. Inspect an indicator: dimensions, categories, frequency
uv run ine 0011889

# 4. Also print a sample of the data from 2015 onwards
uv run ine 0011889 --dados --inicio 2015-01-01
```

`0011889` is the industrial production index by CAE Rev. 3 division (base
2021, monthly).

To install it into another project instead:

```bash
pip install "ine @ git+https://github.com/hmorao95/fetch_ine_pt.git"
```

Requires Python 3.10 or newer.

## Usage from Python

```python
from ine import INEClient

cliente = INEClient()                        # lang="PT" by default; "EN" also works

md = cliente.metadados("0011889")            # name, frequency, dimensions
print(md.nome, md.periodicidade, md.unidade)
for d in md.dimensoes:
    print(d.num, d.descricao, len(d.categorias))

periodos = cliente.periodos("0011889", md)   # time categories, in chronological order

# Tidy series, filtered on dimension 3 (CAE) and clipped to a window:
df = cliente.obter(
    "0011889",
    dims={3: ["17", "20"]},
    inicio="2015-01-01",
    fim="2019-12-31",
    metadados=md,                            # optional: saves a metadata request
)
```

`obter` returns one row per period and dimension combination, with columns:

| Column | Content |
|---|---|
| `varcd`, `indicador` | Indicator code and name |
| `periodo_cod` | Period code, e.g. `S3A201501` |
| `periodo` | Period start date (`pd.Timestamp`) |
| `periodo_label` | Period label, e.g. `Janeiro de 2015` |
| `geocod`, `geodsg` | Geography code and name |
| `dim_N`, `dim_N_t` | Code and label of every other dimension |
| `sinal_conv`, `sinal_conv_desc` | Convention sign and its meaning, when present |
| `valor` | Numeric value (`NaN` for confidential cells) |

`dims` maps a dimension number to one code or a list of codes. Dimension 1 is
always time: if you pass `dims={1: [...]}` those periods are fetched as given;
otherwise all periods from the metadata are used, clipped to `inicio`/`fim`.
The other dimensions are filtered on the server.

Lower-level helpers are also exported: `obter_bruto` (one raw request),
`parse_periodo` (INE period code or label to a date) and `to_number` (text to
number, accepting European notation such as `1.234,5`).

## Command line

```bash
ine VARCD [--lang PT|EN] [--dados] [--inicio AAAA-MM-DD] [--fim AAAA-MM-DD]
```

`python -m ine ...` works too.

## Development

```bash
uv sync                        # install with the dev group
uv run pre-commit install      # optional: run the hooks on every commit
uv run ruff check .
uv run ruff format --check src tests examples
uv run mypy
uv run pytest
```

The test suite does not touch the network: it replaces `INEClient._get` with a
fake API that serves JSON in the real `pindica` / `pindicaMeta` format. One
optional test runs against the live API:

```bash
INE_LIVE_TESTS=1 uv run pytest tests/test_client.py::test_live_producao_industrial
```

## Origin

Extracted from the data pipeline of the paper on carbon pricing and
electricity-intensive industries, where it feeds the composite indices of
industrial production, turnover, employment, hours, wages and producer prices
by CAE division.

## License

MIT. See [LICENSE](LICENSE).
