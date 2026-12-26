# ine-pt-client
*This project is independent and not affiliated with or endorsed by Statistics Portugal (INE).*
*It was built to make research data extraction from Statistics Portugal (INE) less burdensome and more reproducible: every request is rate-limited, logged and recorded with its provenance.*

[![Tests](https://github.com/hmorao95/ine-pt-client/actions/workflows/ci.yml/badge.svg)](https://github.com/hmorao95/ine-pt-client/actions/workflows/ci.yml)
[![Docs](https://github.com/hmorao95/ine-pt-client/actions/workflows/docs.yml/badge.svg)](https://github.com/hmorao95/ine-pt-client/actions/workflows/docs.yml)
[![PyPI](https://img.shields.io/pypi/v/ine-pt-client.svg)](https://pypi.org/project/ine-pt-client/)
[![Downloads](https://static.pepy.tech/badge/ine-pt-client/month)](https://pepy.tech/projects/ine-pt-client)
[![GitHub release](https://img.shields.io/github/v/release/hmorao95/ine-pt-client)](https://github.com/hmorao95/ine-pt-client/releases)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/downloads/)
[![uv](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/uv/main/assets/badge/v0.json)](https://github.com/astral-sh/uv)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2.svg)](https://mypy-lang.org/)
[![pre-commit](https://img.shields.io/badge/pre--commit-enabled-brightgreen?logo=pre-commit)](https://github.com/pre-commit/pre-commit)
![Keep a Changelog](https://img.shields.io/badge/changelog-Keep%20a%20Changelog-orange.svg)
![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)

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
  (`AAAAMMDD`), with the textual label as a fallback, and from the period code
  for cumulative periods (see Cumulative indicators).
- Keeps INE's confidential cells as `NaN`, with the reason in `sinal_conv_desc`
  (for example "Dado confidencial").
- Forces UTF-8 on responses (the API does not always declare it) and retries
  transient errors (429, 5xx) with exponential backoff.
- Keeps within INE's published request limit, and spaces requests at least
  `intervalo_min` seconds apart (0.5 by default), so a loop of metadata calls
  cannot hammer INE's API (see Request limits).
- Finds indicator codes by text (`procurar`) through the national open-data
  catalogue, [dados.gov.pt](https://dados.gov.pt), where INE publishes each
  indicator with its code. INE's own API has no search.

No API key required; the data is public. The client is stateless: incremental
caching is left to the caller.

Code identifiers, docstrings and output columns are in Portuguese, following
INE's own naming (`obter` = fetch, `periodo` = period, `valor` = value).

## Installation

```bash
uv add ine-pt-client
# or
pip install ine-pt-client
```

The distribution is `ine-pt-client`; the import name is `ine`. Requires Python
3.12 or newer. No API key or other secret is needed.

## Usage

```python
from ine import INEClient

cliente = INEClient()  # lang="PT" by default; "EN" also works

# Find codes by text (searches dados.gov.pt, not INE's API):
print(cliente.procurar("produção industrial base 2021")[["varcd", "nome"]])

md = cliente.metadados("0011889")  # name, frequency, dimensions
print(md.nome, md.periodicidade, md.unidade_valores)
for d in md.dimensoes:
    print(d.num, d.descricao, len(d.categorias))

periodos = cliente.periodos("0011889", md)  # time categories, in chronological order

# Tidy series, filtered on dimension 3 (CAE) and clipped to a window:
df = cliente.obter(
    "0011889",
    dims={3: ["17", "20"]},
    inicio="2015-01-01",
    fim="2019-12-31",
    metadados=md,  # optional: saves a metadata request
)
```

`obter` returns one row per period and dimension combination, with columns:

| Column | Content |
|---|---|
| `varcd`, `indicador` | Indicator code and name |
| `periodo_cod` | Period code, e.g. `S3A201501` |
| `periodo` | Period start date (`pd.Timestamp`); for a cumulative period, the first day of its last month |
| `periodo_label` | Period label, e.g. `Janeiro de 2015` |
| `geocod`, `geodsg` | Geography code and name |
| `dim_N`, `dim_N_t` | Code and label of every other dimension |
| `sinal_conv`, `sinal_conv_desc` | Convention sign and its meaning, when present |
| `valor` | Numeric value (`NaN` for confidential cells) |

`dims` maps a dimension number to one code or a list of codes (a tuple, a set, a
pandas Series or Index, a NumPy array or a generator works too; a set is sent
sorted). An empty one raises `ValueError`, because INE would answer with every
category. Dimension 1 is
always time: if you pass `dims={1: [...]}` those periods are fetched as given;
otherwise all periods from the metadata are used, clipped to `inicio`/`fim`.
The other dimensions are filtered on the server.

INE answers a request it rejects with HTTP 200 and an error body
(`{"Sucesso": {"Falso": [{"Msg": ..., "Cod": ...}]}}`) instead of data: an
indicator code that does not exist, or a period or category code that is not
valid for the indicator. `metadados`, `titulo`, `periodos`, `obter` and
`obter_bruto` raise `ValueError` with INE's message for it (for example
"(PT) O código do indicador não existe."); on the command line that is one
`Erro: ...` line and exit status 1. A valid query that has no data still
returns an empty DataFrame.

`metadados=` is used only when it was read in the language of the request
(`lang`); metadata read in another language is fetched again in the right one,
since period labels are matched as text.

`inicio` and `fim` are periods, and both are inclusive. A start given as a year,
quarter or month counts from its first day (`inicio="2005"` is 2005-01-01,
`"2005-06"` is 2005-06-01); an end given that way covers the whole period,
through its last day (`fim="2005"` keeps all of 2005, `"2005-Q2"` and
`"2005-06"` run through 2005-06-30). A day (`"2005-06-15"`) is that day. The
same holds on the CLI, where `--fim 2005` keeps the whole of 2005. Write the year
first: a day that can be read two ways (`"01/09/2005"`) raises `ValueError`, and
so does an `inicio` after `fim`.

Lower-level helpers are also exported: `obter_bruto` (one raw request),
`parse_periodo` (INE period code or label to a date) and `to_number` (text to
number, accepting European notation such as `1.234,5`).

### Tidy output

Pass `tidy=True` to get the long shape shared by all of the author's API
wrappers, so INE series can be stacked with other sources. The default output
above is unchanged.

```python
df = cliente.obter("0011889", dims={3: ["17", "20"]}, tidy=True)
```

| Column | Content |
|---|---|
| `date` | Period start, `datetime64[ns]` (year → 1 Jan, quarter → first month, month → 1st; cumulative period → 1st of its last month) |
| `indicator` | Indicator code (`varcd`) |
| `geo` | Geography code (`geocod`), when the indicator has one |
| `dim_N` | Code of every other dimension (string) |
| `value` | `float64` (`NaN` for confidential cells) |
| `unit` | Unit of measure from the metadata, with the power of ten of the values (`Euro (€) x 10^6` for millions of euros; `<NA>` when absent), ending in `, acumulado desde janeiro` (`, year to date` with `lang="EN"`) for cumulative values |

These column names are in English (unlike the default output) so they line up
with the other wrappers. Labels and convention signs are dropped; rows are
sorted by the dimension columns, then `date`.

INE publishes some indicators divided by a power of ten (`Potencia10` in its
metadata), such as quarterly GDP in millions of euros. Values are returned as
INE publishes them, never multiplied out. The default output has no unit
column: read `cliente.metadados(varcd).unidade_valores`, which gives the same
text as `unit` (`md.unidade` and `md.potencia10` hold the two parts).

### Cumulative indicators

Some indicators of trade in goods, such as `0002743` (exports by country), give
each value accumulated from January (INE's frequency *Mensal acumulado*): the
period `S18A202503` is January to March 2025. INE's metadata gives all twelve
periods of a year the same date, 1 January, so the client dates each one by its
last month: `periodo` (and `date` in the tidy shape) is 2025-03-01, and `inicio`
and `fim` compare with that month. The figure for March includes January and
February. The default output says so in `periodo_label` (`Janeiro a Março de
2025`). In the tidy shape the unit says so, in the language of the answers:
`Euro (€), acumulado desde janeiro`, or `Euro (€), year to date` with
`lang="EN"`.

These indicators are recognised by their period codes (`S18A`, year, month), so a
new one of this kind is dated the same way. If INE gives several periods of any
other indicator one date, `tidy=True` logs a warning, since `update_csv` would keep
only one of them; use the default shape then.

### Polars

`as_polars=True` returns a `polars.DataFrame` (also with `tidy=True`). polars is
an optional extra:

```bash
uv add "ine-pt-client[polars]"
# or
pip install "ine-pt-client[polars]"
```

### Incremental updates

`update_csv` keeps a CSV current: the first run writes the whole series; later
runs fetch it again, upsert on the row key (indicator, period code and
dimension codes; in tidy shape the dimensions and `date`), overwrite values INE
has revised, append new periods and keep older history. It returns only the new
or revised rows (empty, with the file untouched, when nothing changed or when
the fetch returns no data, for example a window with no published period yet).
A convention sign that INE adds to or removes from an unchanged value counts as
a revision, and the file then shows the new sign. The update is wrapkit's
`update_frame`: the file is sorted by the key with the period last from the
first run on, and the same data gives the same bytes on every run. Use the same
shape (`tidy` or not) on every run: a file with other columns raises
`wrapkit.incremental.SchemaChangeError` instead of mixing rows.
`new_observations` is the file-free version: it takes a DataFrame or a CSV path
and returns what is missing from it.

```python
novas = cliente.update_csv("ipi.csv", "0011889", dims={3: ["17", "20"]})
delta = cliente.new_observations(df_antigo, "0011889", include_revisions=True)
```

For a series by country, give `new_observations` the CSV path rather than a frame
read with pandas' defaults: `pandas.read_csv` turns the code `NA` (Namibia) into a
missing value.

Use the same shape (`tidy` or not) for a given file.

Version 0.8.0 and earlier dated every cumulative period of a year 1 January, so a
tidy file of a cumulative indicator kept only the last one. Such a file raises
`ValueError`: delete it and fetch the series again. In a file of the default
shape no row was lost, and the next `update_csv` corrects its `periodo` column.

### Parquet

```python
cliente.to_parquet("ipi.parquet", "0011889", inicio="2015-01-01", tidy=True)
```

`pyarrow` is a runtime dependency. On the command line, `obter --out x.parquet`
works as well.

## Command line

The `ine` command is generated with [python-fire](https://github.com/google/python-fire);
each subcommand mirrors a client method:

```bash
uv run ine procurar "produção industrial base 2021"   # find codes (searches dados.gov.pt)
uv run ine metadados 0011889                     # dimensions, categories, frequency
uv run ine periodos 0011889                      # time periods, in chronological order
uv run ine titulo 0011889                        # indicator name
uv run ine obter 0011889 --dims '{3: ["17", "20"]}' --inicio 2015-01-01
uv run ine obter 0011889 --inicio 2015-01-01 --out ipi.csv   # or .json
uv run ine inspecionar 0011889 --dados --inicio 2015-01-01   # metadata plus a data sample
uv run ine obter 0011889 --tidy --out ipi.parquet             # tidy shape; .csv, .json or .parquet
uv run ine update-csv ipi.csv 0011889 --dims '{3: ["17"]}'   # incremental update
uv run ine to-parquet ipi.parquet 0011889 --tidy
uv run ine metadados 0011889 --lang EN
uv run ine --help
```

`0011889` is the industrial production index by CAE Rev. 3 division (base
2021, monthly). A bare output filename is written under `outputs/`.
`python -m ine ...` works too.

Codes keep their leading zeros: `varcd` is passed on exactly as typed, and a
bare number with a leading zero in `--dims` stays text, so
`--dims '{3: [01, 02]}'` filters on the codes `01` and `02` (other bare numbers,
like `17`, are turned into text as before). This works with `--dims X`,
`--dims=X` and positionally. Put quotes around a code that starts with a digit
and has a letter, as in `--dims '{2: ["16E0603"]}'` (Coimbra): without them it is
read as a number (16 times a power of ten) or not at all, and the command fails.

The earlier form without a subcommand, `ine VARCD [--dados] [--inicio ...]
[--fim ...] [--lang ...]`, still works: it runs `inspecionar`.

## Request limits

INE asks for at most 15–20 requests per second per IP address
([API page](https://www.ine.pt/xportal/xmain?xpid=INE&xpgid=ine_api_db&INST=779839468&xlang=en),
read 5 December 2026). Above that it answers HTTP 429, and it may block the
address for hours or days until a manual unblock. dados.gov.pt, used only by
`procurar`, publishes no limit; this client uses 1 request per second there.

The client enforces both limits with spacing between requests, one budget per
host shared by every `INEClient` in the process:

- INE: at least `intervalo_min` seconds between requests (0.5 by default, so
  2 per second), never less than 1/15 s (`LIMITE_INE`).
- dados.gov.pt: at least 1 s (`LIMITE_CATALOGO`), or `intervalo_min` if that
  is longer.

Every attempt waits its turn, retries included. Retries cover 429 and 5xx with
exponential backoff; a numeric `Retry-After` up to 120 s is waited out in full,
and a longer one is not retried. Neither API has a daily quota.

To slow down, raise `intervalo_min`:

```python
cliente = INEClient(intervalo_min=2.0)  # one request every 2 s
```

A value faster than INE's limit (`intervalo_min` below 1/15 s) raises
`wrapkit.http.RateLimitError`. `0` and `None` mean "INE's limit" and no longer
switch the spacing off. The limits are counted per IP address by the servers,
but enforced here per process: separate processes do not coordinate.

## Logging

The library logs to the `ine` logger and stays silent until you attach a
handler. Each request (endpoint, parameters, HTTP status and elapsed time), each
batch of periods and each pause between requests go out at `DEBUG`; one summary
line per series fetched (`varcd=…: obtidas N linhas (…) em K pedido(s)`) goes out
at `INFO`. Log messages are in Portuguese, like the rest of the CLI output. The
API is public, so there is no key to hide.

```python
import logging

logging.basicConfig(format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("ine").setLevel(logging.INFO)
```

On the command line, two flags work with any subcommand (before or after it):

```bash
# Colored log lines on stderr; stdout keeps only the command's output
uv run ine obter 0011889 --inicio 2015-01-01 --log-level debug

# Also append a full DEBUG log with timestamps (bare names go to outputs/)
uv run ine obter 0011889 --out ipi.csv --log-file ine.log
```

`--log-level` takes `debug`, `info` (the default, which keeps the progress lines
the CLI already printed), `warning` (quiet) or `error`. When a command fails, the
short error is printed as before and the full traceback goes to the log (visible
with `--log-level debug`, always kept in `--log-file`). Output redirected to a
file or a pipe is written in UTF-8, also on Windows.

## Documentation

A [Sphinx](https://www.sphinx-doc.org/) site (installation, usage, glossary,
API reference and changelog) lives in `docs/`. Build it locally with
`uv run --group docs sphinx-build docs docs/_build/html` (Python 3.12 or
newer), then open `docs/_build/html/index.html`. CI builds it on every push and pull request
(warnings are errors) and publishes it to
<https://hmorao95.github.io/ine-pt-client/> from `main`.

## Layout

<!-- docs-layout-start -->

The package follows the [layout shared by every wrapkit-based
wrapper](https://github.com/hmorao95/wrapkit#wrapper-layout): `client.py` is
the only module that makes HTTP requests and `cli.py` holds the command line
and its entry point `ine.cli:cli`.

```text
src/ine/
  __init__.py          The package's public API: INEClient, its errors and
                       constants.
  __main__.py          Run the `ine` command line with `python -m ine`.
  cli.py               Command-line interface, built with python-fire.
  client.py            HTTP client for INE's JSON indicator API (and the
                       dados.gov.pt catalogue search).
  incremental.py       Incremental extraction: `new_observations`,
                       `update_csv`.
  models.py            Data classes for an indicator's metadata.
  parsing.py           Text and number helpers, no HTTP requests.
  periods.py           INE's periods (codes, labels and limits), no HTTP
                       requests.
  tidy.py              The tidy format shared by the wrappers and the polars
                       conversion, no HTTP requests.
tests/
  __init__.py          Test suite for the ine package.
  conftest.py          Fixtures shared by the tests.
  test_cli.py          Tests for the command line and version consistency.
  test_client.py       Tests for `ine.client`.
  test_incremental.py  Tests for the incremental update (`ine.incremental`).
  test_live.py         One optional test against INE's real API (`-m live`).
  test_logging.py      Tests for the client's and the CLI's logging.
  test_models.py       Tests for the metadata data classes (`ine.models`).
  test_parsing.py      Tests for the text and number helpers (`ine.parsing`).
  test_periods.py      Tests for period interpretation (`ine.periods`).
  test_tidy.py         Tests for the tidy format, polars and Parquet.
docs/                  Sphinx site.
```

<!-- docs-layout-end -->

## Development

See AGENTS.md for the quality gate (ruff, codespell, deptry,
interrogate, strict mypy, ty, pytest and the docs build), which CI runs on
every push. The tests replace `INEClient._get` with a fake API that serves JSON
in the real `pindica` / `pindicaMeta` format, so they never call the API. One
optional test, marked `live`, runs against the real API and is excluded by
default:

```bash
uv run pytest -m live
```

## Origin

Extracted from the data pipeline of the paper on carbon pricing and
electricity-intensive industries, where it feeds the composite indices of
industrial production, turnover, employment, hours, wages and producer prices
by CAE division.

## Citation

If you use this package, please cite it (see CITATION.cff):

> Morão, H. (2026). *ine-pt-client* (version 0.9.0). https://pypi.org/project/ine-pt-client/

## Data and terms

The MIT License covers this code only, not the data. The statistics are
published by Statistics Portugal (INE). INE lists its datasets on the national
open-data portal under CC BY 4.0
(<https://dados.gov.pt/pt/organizations/instituto-nacional-de-estatistica/>,
checked 5 December 2026). Credit the source clearly, for example "Source:
Statistics Portugal (INE), www.ine.pt", and state any changes you make. INE's
own copyright page
(<https://www.ine.pt/xportal/xmain?xpid=INE&xpgid=ine_direitos_autor>) was down
for maintenance on that date; check it for the current conditions. This
repository ships no data. Not affiliated with or endorsed by INE.
