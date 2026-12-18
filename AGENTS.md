# Agent guide

Instructions for AI coding agents working in this repository. Human contributors
may find it useful too.

## What this is

`ine-pt-client` (import name `ine`, repository `ine-pt-client`) is a small, typed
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
way; the README is in English. The one exception is each docstring's summary
line, which is in English and starts with "This module", "This class", "This
method" or "This function", as in every wrapper; the rest of the docstring
stays in Portuguese. Every import line ends with an English "For ..." comment.

Layout:

- `src/ine/`: the package, in the standard wrapper layout:
  - `client.py`: the client (`INEClient`) with its request helpers and
    constants; the only module that makes HTTP requests;
  - `models.py`: the metadata dataclasses (`Metadados`, `Dimensao`, `Categoria`);
  - `periods.py`: period parsing (`parse_periodo`) and the `inicio`/`fim` bounds;
  - `parsing.py`: text and number helpers (`sem_acentos`, `to_number`);
  - `tidy.py`: the common tidy shape and the polars conversion;
  - `incremental.py`: the helpers behind `new_observations` and `update_csv`;
  - `cli.py`: the Fire CLI (`_Cli`, `cli`); the console script targets
    `ine.cli:cli`, and `cli` is also exported as `ine.main`;
  - `__init__.py` re-exports the public API and defines `__version__`;
    `__main__.py` enables `python -m ine`.

  There is no `exceptions.py`: the package raises `ValueError` and the
  `requests` exceptions, and defines no exception classes of its own.
- `tests/`: network-mocked pytest suite, one `test_<module>.py` per module
  (plus `test_logging.py` for logging across the client and the CLI), and
  `test_live.py`, one test marked `live`.
- `examples/`: runnable scripts (not part of the package).
- `docs/`: the Sphinx documentation site (MyST Markdown pages in English, an
  autodoc API reference that renders the Portuguese docstrings as they are).
  CI builds it (`.github/workflows/docs.yml`) and keeps the HTML as a run
  artifact; it is not deployed.
- `outputs/`: default destination for CLI extracts (gitignored).

Shared plumbing comes from [`wrapkit`](https://github.com/hmorao95/wrapkit),
from PyPI (`wrapkit>=0.9,<0.10` in `pyproject.toml`): CLI logging and the `main()` runner
(given the Portuguese `Erro` / `Comando falhou` texts), the HTTP client base
class (`wrapkit.client.BaseClient`: the session, User-Agent, timeouts,
retries and throttle), Fire's code parsing, the tidy shape, polars
conversion and Parquet writing. Fix shared bugs there, release it to PyPI,
then raise the bound here. The end-of-period rule (`fim` is the last day,
inclusive) and the incremental helpers stay here.

## Setup

Managed with [uv](https://docs.astral.sh/uv/). One command:

```bash
uv sync
```

`.python-version` pins the local environment to 3.12, the supported floor. CI
runs the lint and type jobs on 3.12 and the tests on 3.12 and 3.13; each job
sets `UV_PYTHON` to stay on its version. Keep that variable: a `--python` flag
on `uv sync` lasts only until the next plain `uv run`, which reads
`.python-version` and rebuilds `.venv` on 3.12.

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

`uvx pre-commit run --all-files` runs the hooks in `.pre-commit-config.yaml`
(install them once with `uvx pre-commit install`). Besides ruff, codespell,
mypy and ty they check `pyproject.toml` (validate-pyproject), that `uv.lock`
matches it (uv-lock), and the workflows (zizmor, actionlint,
check-github-workflows). mypy and ty run through `uv run`, at the locked
versions; every other hook is pinned to a commit SHA. Update them with
`uvx pre-commit autoupdate --freeze`, then set ruff and codespell back to the
versions in `uv.lock` if it moved them past those.

## Conventions

- **Docstrings**: Google style: a summary line, an explanatory paragraph when
  useful, then `Args:` / `Returns:` / `Raises:`. `interrogate` and the ruff
  `D`/`DOC` rules enforce this. Comment non-obvious lines.
- **Typing**: `mypy --strict` and `ty` must pass, on `src` and `tests`; annotate
  everything. `from __future__ import annotations` is on.
- **Exceptions**: assign the message to a `msg` variable, then `raise` (ruff
  `EM`). A malformed API response is a `ValueError` (documented and tested).
- **HTTP**: `INEClient` subclasses wrapkit's `BaseClient`, which owns the
  session (an assignable `session`; a caller's session keeps its own
  User-Agent, `force_user_agent` is off), the User-Agent, the timeouts, the
  retries and the throttle, and forces UTF-8 (`response_encoding`). Every
  request goes through the single `INEClient._get` choke point, which calls
  `BaseClient._send` with the public, assignable `retry` policy (429/5xx,
  exponential backoff from `backoff`, `tentativas` retries, `Retry-After`
  honoured; built by the `_retry_policy` hook), logs the Portuguese
  `HTTP <estado> de <endpoint> em <s>` line and only then raises the HTTP
  error (so the `_check` hook does nothing). The `timeout` property takes a
  `(ligação, leitura)` pair or one number and splits it into
  `connect_timeout` and `timeout`. One throttle per host: `LIMITE_INE`
  (15 req/s, INE's published minimum; the base class's own throttle, key
  `www.ine.pt`) and `LIMITE_CATALOGO` (1 req/s, no published limit), keyed
  by host so clients share the budget. The catalogue's is the
  `https://dados.gov.pt/` entry of `rate_limits` (wrapkit derives the key
  `dados.gov.pt` and picks it by URL in its default `_throttle_for`; it
  applies `intervalo_min` there only when slower than the limit).
  `intervalo_min` may only slow INE down. The catalogue
  search (`procurar`, dados.gov.pt) goes through it too. Tests reset the
  shared throttle state (`tests/conftest.py`, with `wrapkit.testing`'s
  `wrapkit_fresh_throttles`).
  Tests replace `_get`; never hit the network in the default test run.
- **Statelessness**: the client keeps no cache; incremental caching is the
  caller's job.
- **Line length**: formatter targets 88; `E501` allows up to 150.
- **Imports**: fire is imported lazily (inside wrapkit's CLI helpers) on purpose.

## Tests

- Tests never call the INE API. The one exception, `tests/test_live.py`, is
  marked `live` and deselected by default (`-m 'not live'` in `addopts`).
- Feed the fake API in `tests/test_client.py` (`FakeAPI.get`, which serves JSON
  in the real `pindica` / `pindicaMeta` format) by replacing `INEClient._get`
  (see `_ligar`, and the `fake` fixture in `tests/test_cli.py`).
- CLI tests drive fire directly: `fire.Fire(_Cli(), command=[...])` or
  `cli([...])`.
- Add tests for every new behavior; keep coverage healthy.

## Dependencies

- Add runtime deps with `uv add <pkg>`; dev and typing deps go in the `dev` /
  `typing` groups in `pyproject.toml`. Sphinx, the PyData theme and MyST live
  in the `docs` group (not installed by default: `uv sync --group docs`). That
  group installs only on Python 3.12+, so that the lock never holds a
  vulnerable soupsieve (see the comment in `pyproject.toml`).

## Citation and data terms

Keep `CITATION.cff` and the README citation in step with each release (the
author e-mail is the GitHub no-reply address), and keep the README "Data and
terms" section true: the MIT License covers the code only, INE's CC BY 4.0
credit line is stated, and nothing that INE's terms forbid redistributing is
committed or shipped in the package.

## Writing for human readers

- Code comments, docstrings, docs, changelog entries, commit messages and PR
  descriptions are read later by someone who was not in the session that
  wrote them. Write for that person.
- Describe the final code and what you verified, not what you tried. Start
  with the behaviour a user sees, or the problem being fixed, then the
  implementation. Name functions, files and parameters as they are spelled
  in the code.
- Leave out rejected approaches, intermediate edits, the tools and local
  commands you used, branch or draft status and the history of the session,
  unless the reader needs them to understand the change.
- A PR description says what changed and why. It does not list the checks CI
  runs; it does mention what a reviewer cannot see from CI, such as a run
  against a live API or a decision about a source's data terms.
- Keep existing comments that are still useful; change them only when the
  change makes them wrong.
- Before you finish, reread each text you changed as a reader who has none of
  the session's context.

## Code review

- Review thoroughly: report bugs, regressions, missing or weak tests, unclear
  code, needless complexity and anything that departs from this guide.
- Number the findings and order them from most to least severe. Give the file
  and line for each, and say whether it blocks the merge.
- Review the change itself: leave pre-existing problems in code it does not
  touch out of the review, and do not hold human authors to rules meant only
  for agents (committing as the repo owner, for example).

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
- Releases publish to PyPI as `ine-pt-client`: publishing a GitHub release runs
  `.github/workflows/publish.yml` (release only, no manual trigger), which
  checks that the tag, `pyproject`, `CITATION` and `__version__` agree, then runs
  `uv build` and `uv publish` through PyPI Trusted Publishing (needs the Trusted
  Publisher and the `pypi` environment).
