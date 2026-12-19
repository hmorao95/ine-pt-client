# ine-pt-client

A typed Python client for the **Statistics Portugal (INE, Instituto Nacional de
Estatística)** JSON indicator API.

INE publishes its indicators through two JSON endpoints, `pindica.jsp` (data)
and `pindicaMeta.jsp` (metadata). They work, but have quirks that make a full
time series awkward to download. This client hides them:

- Works for **any** INE indicator (`varcd`), with any number of dimensions and
  any frequency (annual, quarterly, monthly).
- Reads the metadata into typed dataclasses ({py:class}`~ine.models.Metadados`,
  {py:class}`~ine.models.Dimensao`, {py:class}`~ine.models.Categoria`): name, frequency,
  unit, dimensions and their categories.
- Downloads the **full** series. Without a `Dim1` filter the API returns only
  the latest period, so the client enumerates the period codes from the
  metadata and requests them in batches (comma-separated `Dim1`). If the API
  answers only one period per request, it falls back to period-by-period
  requests automatically.
- Returns a tidy [pandas](https://pandas.pydata.org/) DataFrame with a parsed
  date (`periodo`) and a numeric value (`valor`), or, opt-in, the long shape
  shared by the author's other wrappers (`tidy=True`) and a polars DataFrame
  (`as_polars=True`).
- Keeps INE's confidential cells as `NaN`, with the reason in `sinal_conv_desc`.
- Forces UTF-8 on responses, retries transient errors (429, 5xx) with
  exponential backoff, and keeps within INE's published request limit.
- Exports to CSV, JSON and Parquet, updates CSV files incrementally, and has a
  [python-fire](https://github.com/google/python-fire) command-line interface.

No API key is required; the data is public. The client is stateless: it keeps
no cache, so incremental caching is left to the caller.

Code identifiers, docstrings and output columns are in Portuguese, following
INE's own naming (`obter` = fetch, `periodo` = period, `valor` = value). The
API reference renders the docstrings as they are.

```python
from ine import INEClient

cliente = INEClient()  # lang="PT" by default; "EN" also works

md = cliente.metadados("0011889")  # name, frequency, dimensions
df = cliente.obter("0011889", dims={3: ["17", "20"]}, inicio="2015-01-01")
```

```{toctree}
:maxdepth: 2
:caption: Guide

installation
usage
```

```{toctree}
:maxdepth: 2
:caption: Reference

layout
api
glossary
changelog
```
