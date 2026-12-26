# Usage

## Finding an indicator code

INE's API only takes indicator codes (`varcd`); it has no search. INE does
publish every indicator as a dataset in the national open-data catalogue,
[dados.gov.pt](https://dados.gov.pt), with the code in the resource URLs.
{py:meth}`~ine.client.INEClient.procurar` searches that catalogue (INE's datasets
only), so finding a code costs INE nothing:

```python
codigos = cliente.procurar("preços na produção industrial base 2021")
print(codigos[["varcd", "ultimo_periodo", "nome"]])
```

| Column | Content |
|---|---|
| `varcd` | Indicator code, ready for `metadados` / `obter` |
| `nome` | INE's full indicator name, with the breakdown and frequency (e.g. `... por Agrupamento industrial; Mensal`) |
| `fonte` | Statistical operation (source description) |
| `ultimo_periodo` | Code of the latest published period, e.g. `S3A202609` |
| `atualizado` | Date INE last updated it |
| `url` | The dataset page on dados.gov.pt |

Rows follow the catalogue's relevance order; `max_resultados` (default 20) caps
them. Don't scan ranges of codes with `titulo` or `metadados` to find an
indicator: a fast loop over INE's API can get your address temporarily
blocked.

## Metadata, then data

Read an indicator's metadata with {py:meth}`~ine.client.INEClient.metadados`, list its
time periods with {py:meth}`~ine.client.INEClient.periodos`, then download the series
with {py:meth}`~ine.client.INEClient.obter`.

```python
from ine import INEClient

cliente = INEClient()  # lang="PT" by default; "EN" also works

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

`0011889` is the industrial production index by CAE Rev. 3 division (base
2021, monthly).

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

Lower-level helpers are also exported: {py:meth}`~ine.client.INEClient.obter_bruto`
(one raw request), {py:func}`~ine.periods.parse_periodo` (INE period code or label to a
date) and {py:func}`~ine.parsing.to_number` (text to number, accepting European
notation such as `1.234,5`).

## Tidy output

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

## Cumulative indicators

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

## Polars

`as_polars=True` returns a [polars](https://pola.rs/) DataFrame (also with
`tidy=True`). polars is an optional extra: see {doc}`installation`.

## Incremental updates

{py:meth}`~ine.client.INEClient.update_csv` keeps a CSV current: the first run writes
the whole series; later runs fetch it again, upsert on the row key (indicator,
period code and dimension codes; in tidy shape the dimensions and `date`),
overwrite values INE has revised, append new periods and keep older history. It
returns only the new or revised rows (empty, with the file untouched, when
nothing changed or when the fetch returns no data, for example a window with no
published period yet). A convention sign that INE adds to or removes from an
unchanged value counts as a revision, and the file then shows the new sign. The
update is wrapkit's `update_frame`: the file is sorted by the key with the
period last from the first run on, and the same data gives the same bytes on
every run. Use the same shape (`tidy` or not) on every run: a file with other
columns raises `wrapkit.incremental.SchemaChangeError` instead of mixing rows.
{py:meth}`~ine.client.INEClient.new_observations` is the file-free
version: it takes a DataFrame or a CSV path and returns what is missing from it.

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

## Parquet

```python
cliente.to_parquet("ipi.parquet", "0011889", inicio="2015-01-01", tidy=True)
```

`pyarrow` is a runtime dependency. On the command line, `obter --out x.parquet`
works as well.

## Request limits, retries and caching

INE asks for at most 15–20 requests per second per IP address
([API page](https://www.ine.pt/xportal/xmain?xpid=INE&xpgid=ine_api_db&INST=779839468&xlang=en),
read 5 December 2026); above that it answers HTTP 429 and may block the address
for hours or days. dados.gov.pt, used only by `procurar`, publishes no limit;
the client uses 1 request per second there.

Every request to INE (data and metadata) waits until at least `intervalo_min`
seconds (default 0.5) have passed since the start of the previous one, and
never less than 1/15 s ({py:data}`ine.LIMITE_INE`). Catalogue requests wait at
least 1 s ({py:data}`ine.LIMITE_CATALOGO`), or `intervalo_min` if longer. The
budget of each host is shared by every client in the process. The pauses
`obter` already makes between batches count towards it, so downloads are no
slower; what it stops is a tight loop of `metadados` or `titulo` calls.

```python
cliente = INEClient(intervalo_min=2.0)  # one request every 2 s
```

A value faster than INE's limit raises `wrapkit.http.RateLimitError`; `0` and
`None` mean "INE's limit" and no longer switch the spacing off. Separate
processes do not share the budget.

The client keeps one HTTP session that forces UTF-8 on responses (the API does
not always declare it) and retries transient errors (429, 5xx) with exponential
backoff. Every retry waits its turn too, and a numeric `Retry-After` up to 120 s
is waited out in full (a longer one is not retried). It keeps no cache:
incremental caching is the caller's job (see
{py:meth}`~ine.client.INEClient.update_csv`).

## Logging

The library logs to the `ine` logger and stays silent until you attach a
handler. Each request (endpoint, parameters, HTTP status and elapsed time), each
batch of periods and each pause between requests go out at `DEBUG`; one summary
line per series fetched goes out at `INFO`. Log messages are in Portuguese, like
the rest of the CLI output. The API is public, so there is no key to hide.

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
short error is printed and the full traceback goes to the log (visible with
`--log-level debug`, always kept in `--log-file`). Output redirected to a file
or a pipe is written in UTF-8, also on Windows.

## Command line

The `ine` command is generated with
[python-fire](https://github.com/google/python-fire); each subcommand mirrors a
client method:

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

A bare output filename is written under `outputs/`. `python -m ine ...` works
too.

Codes keep their leading zeros: `varcd` is passed on exactly as typed, and a
bare number with a leading zero in `--dims` stays text, so
`--dims '{3: [01, 02]}'` filters on the codes `01` and `02`. Put quotes around a
code that starts with a digit and has a letter, as in
`--dims '{2: ["16E0603"]}'` (Coimbra): without them it is read as a number (16
times a power of ten) or not at all, and the command fails.

The earlier form without a subcommand, `ine VARCD [--dados] [--inicio ...]
[--fim ...] [--lang ...]`, still works: it runs `inspecionar`.
