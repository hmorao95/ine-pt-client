# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`ine-pt-api` (import name `ine`, repository `ine-pt-api`) is a small, typed
Python client for the Statistics Portugal (INE, Instituto Nacional de
Estatística) JSON indicator API.
It reads an indicator's metadata (`pindicaMeta.jsp`) into typed dataclasses,
downloads its full time series from `pindica.jsp` in batches of periods (falling
back to period-by-period requests when the API answers one period at a time),
and returns tidy pandas DataFrames with parsed dates and numeric values. It has
a python-fire CLI. It mirrors the conventions of
[`eia-api`](https://github.com/hmorao95/eia-api).

Code identifiers, docstrings and CLI output are in Portuguese, following INE's
own naming (`obter` = fetch, `periodo` = period, `valor` = value). Keep it that
way; the README is in English.

Layout:

- `src/ine/`: the package. `client.py` is the whole client (`INEClient`, the
  metadata dataclasses and helpers); `cli.py` is the Fire CLI (`_Cli`, `main`);
  `__init__.py` re-exports the public API; `__main__.py` enables `python -m ine`.
- `tests/`: network-mocked pytest suite, plus one test marked `live`.
- `examples/`: runnable scripts (not part of the package).
- `docs/`: the Sphinx documentation site (MyST Markdown pages in English, an
  autodoc API reference that renders the Portuguese docstrings as they are).
  CI builds it (`.github/workflows/docs.yml`) and keeps the HTML as a run
  artifact; it is not deployed.
- `outputs/`: default destination for CLI extracts (gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
pinned by git tag in `pyproject.toml`: CLI logging and the `main()` runner
(given the Portuguese `Erro` / `Comando falhou` texts), Fire's code parsing,
the tidy shape, polars conversion and Parquet writing. Fix shared bugs there,
release a tag, then bump the pin here. The HTTP session, the end-of-period rule
(`fim` is the last day, inclusive) and the incremental helpers stay here.

## Setup

Managed with [uv](https://docs.astral.sh/uv/). One command:

```bash
uv sync
```

`.python-version` pins the local environment to 3.12, the oldest Python that
reads `.pth` files as UTF-8. On Windows, 3.10 and 3.11 read them in the ANSI
code page, so the editable install breaks when the clone's path has non-ASCII
characters. The supported floor is still 3.10, and CI keeps it covered: the
lint and type jobs run on 3.10 and the tests on 3.10 to 3.13. Each job sets
`UV_PYTHON` to stay on its version. Keep that variable: a `--python` flag on
`uv sync` lasts only until the next plain `uv run`, which reads
`.python-version` and rebuilds `.venv` on 3.12. The lock picks pandas 2.3 on
3.10 and pandas 3 from 3.11, so a local run checks pandas 3 and CI checks both.

Run anything through `uv run` (the console script lives in `.venv`):

```bash
uv run ine metadados 0011889
uv run python -m ine --help
```

The INE API is public: there is no API key or other secret.

## Quality gate (must pass before every commit)

CI runs exactly these; run them locally first:

```bash
uv run ruff check .
uv run ruff format --check .
uv run codespell src tests docs README.md CHANGELOG.md
uv run deptry src
uv run interrogate -c pyproject.toml src tests         # docstring coverage >= 95%
uv run mypy                                             # strict
uv run ty check
uv run pytest                                           # also checks pyproject == CITATION == README
uv run --group docs sphinx-build -W --keep-going -b html docs docs/_build/html   # docs build, warnings are errors
```

`uv run pytest` also enforces test coverage >= 94% (`fail_under` in
`[tool.coverage.report]`).

`uv run pytest -m live` runs one smoke test against the real API; CI does not.

Do not weaken the gate to make it pass. Fix the code, or if a rule is genuinely
wrong for a case, add a narrowly-scoped ignore with a comment explaining why.
Portuguese words that codespell mistakes for English typos go in
`[tool.codespell] ignore-words-list`.

## Conventions

- **Docstrings**: Google style: a summary line, an explanatory paragraph when
  useful, then `Args:` / `Returns:` / `Raises:`. `interrogate` and the ruff
  `D`/`DOC` rules enforce this. Comment non-obvious lines.
- **Typing**: `mypy --strict` and `ty` must pass, on `src` and `tests`; annotate
  everything. `from __future__ import annotations` is on.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff
  `EM`). A malformed API response is a `ValueError` (documented and tested).
- **HTTP**: every request goes through the single `INEClient._get` choke point,
  which forces UTF-8 and calls wrapkit's `get_with_retries` (429/5xx, exponential
  backoff, `Retry-After` honoured) with one wrapkit `Throttle` per host:
  `LIMITE_INE` (15 req/s, INE's published minimum) and `LIMITE_CATALOGO`
  (1 req/s, no published limit), keyed by host so clients share the budget.
  `intervalo_min` may only slow INE down. The catalogue search (`procurar`,
  dados.gov.pt) goes through it too. Tests reset the shared throttle state
  (`tests/conftest.py`).
  Tests replace that method; never hit the network in the default test run.
- **Statelessness**: the client keeps no cache; incremental caching is the
  caller's job.
- **Line length**: formatter targets 88; `E501` allows up to 150.
- **Imports**: fire is imported lazily (inside wrapkit's CLI helpers) on purpose.

## Tests

- Feed the fake API in `tests/test_client.py` (`FakeAPI.get`, which serves JSON
  in the real `pindica` / `pindicaMeta` format) by replacing `INEClient._get`
  (see `_ligar`, and the `fake` fixture in `tests/test_cli.py`).
- CLI tests drive fire directly: `fire.Fire(_Cli(), command=[...])` or
  `main([...])`.
- Add tests for every new behavior; keep coverage healthy.

## Dependencies

- Add runtime deps with `uv add <pkg>`; dev and typing deps go in the `dev` /
  `typing` groups in `pyproject.toml`. Sphinx, the PyData theme and MyST live
  in the `docs` group (not installed by default: `uv sync --group docs`). That
  group installs only on Python 3.12+, so that the lock never holds a
  vulnerable soupsieve (see the comment in `pyproject.toml`).

## Git and releases

- Work on a branch (`feature/…`, `fix/…`, `chore/…`), open a PR, and squash-merge
  once CI is green. Reference issues with `Closes #N`.
- **Commit as the repo owner.** Do not skip hooks or bypass signing.
- **Releasing** (SemVer): after merging to `main`,
  1. move the `[Unreleased]` changelog items under a new `## [X.Y.Z] - <date>`
     section and update the compare links at the bottom;
  2. bump the version in **`pyproject.toml`**, **`CITATION.cff`**, the README
     citation line, `src/ine/__init__.py` (`__version__`) and **`uv.lock`**
     (`uv lock`);
  3. commit, push, wait for CI;
  4. `git tag -a vX.Y.Z` and `gh release create vX.Y.Z`.
- Publishing is manual: a published GitHub release no longer publishes to PyPI
  (the package is not on PyPI yet). Run the Publish workflow
  (`.github/workflows/publish.yml`: uv build + `uv publish` via PyPI Trusted
  Publishing, no token) by hand once a Trusted Publisher exists.
  The name `ine-pt-api` may not be available on PyPI: settle the PyPI name
  first.
