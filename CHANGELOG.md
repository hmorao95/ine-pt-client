# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.9.0] - 2026-12-26

### Fixed

- Monthly cumulative indicators (INE's *Mensal acumulado*: each value runs from
  January to a month) have one date per period. INE's metadata dates all twelve
  periods of a year 1 January, and the client used that date. Now a period is
  dated by its last month: `S18A202503`, January to March 2025, is 2025-03-01 in
  `periodo`, in `date` (tidy shape), in `Categoria.data` and in `parse_periodo`.
  In INE's catalogue these are ten indicators of imports and exports of goods:
  `0002740`, `0002741`, `0002743`, `0002744`, `0004170`, `0004173`, `0005717`,
  `0005718`, `0008150` and `0008151`. Two faults end with this:
  - `update_csv(tidy=True)` (`ine update-csv --tidy`) kept only one row a year,
    the last period, without a warning (since 0.2.0), and
    `new_observations(tidy=True)` returned unchanged rows as revised;
  - `inicio` and `fim` cut these indicators by calendar year (since 0.1.0):
    `inicio="2025-03"` dropped all of 2025 and `fim="2025-06"` kept the periods
    up to December.

  In the tidy shape, `unit` now says that the values are cumulative
  (`Euro (€), acumulado desde janeiro`, or `Euro (€), year to date` with
  `lang="EN"`), as do `Metadados.unidade_valores` and the unit that
  `ine metadados` prints, so that the values do not pass for monthly ones.

  **Stored files of these ten indicators:**
  - tidy CSVs written by `update_csv` lack months: delete them and fetch the
    series again, without `inicio` or `fim`. `update_csv` and
    `new_observations` refuse such a file with a `ValueError` that says so;
  - tidy extracts (CSV, JSON or Parquet from `obter` or `to_parquet`) have every
    row but not its month: fetch them again;
  - CSVs in the default shape have the right rows and period codes. The next
    `update_csv` that brings data corrects their `periodo` column, which does
    not count as a revision. A file first fetched with `inicio` or `fim` may
    lack periods: run `update_csv` once without them;
  - other extracts in the default shape (JSON, Parquet, or a CSV that is not
    updated) have 1 January in `periodo`: fetch them again, or use `periodo_cod`.

  Other indicators are unchanged. If INE gives several periods of one of them the
  same date, `tidy=True` now logs a warning, since `update_csv` would keep only one.
- `metadados()` and `ine metadados` give the category codes that INE accepts in
  a filter and writes in the data (`cat_id`, no longer `categ_cod`). In the
  indicators by country of destination (two were checked) the two differ for the
  aggregates of the 27 member states of 2007 to 2013: `INTRA_UE27` and
  `EXTRA_UE27` were shown as `INTRA_UE27_2007` and `EXTRA_UE27_2007`, and INE
  refused a request with those codes or with the full list from the metadata. The
  union of 27 states since 2020 has codes of its own, `INTRA_UE27_2020` and
  `EXTRA_UE27_2020`, before and after this change.
- `new_observations` with a CSV path read the code `NA` (Namibia) as a missing
  value and returned its rows as new on every run (since 0.2.0). `update_csv` was
  right. If you appended those rows to a file, it holds them more than once:
  remove the repeated rows.
- An empty selection in `dims` raises `ValueError` whatever its type. An empty
  pandas Series or Index, NumPy array, `dict` view or generator used to download
  every category of a dimension, as an empty list did before 0.4.0. These types
  now also work for dimension 1 (time), where they were sent as their printed
  text and INE refused the request.
- `inicio` given as a NumPy integer, such as `df["periodo"].dt.year.max()`, means
  that year. It was read as 1970, so the whole series came back; 0.6.0 had
  corrected this for `int` only.
- A date in `inicio` or `fim` that can be read two ways raises `ValueError`,
  before any request. `01/09/2025` was read as 9 January without a warning, while
  `30/09/2025` was, and still is, 30 September. A year in two digits
  (`30/09/25`) and a number that is not whole (`2025.0`, read as 1970) are
  refused too. Some other spellings were read wrongly and are now right:
  - `3T2025` and `2025T3` are the third quarter; they were read as March.
    `fim="3Q2025"` runs to the end of September; it stopped at 1 July;
  - `fim=20250930`, as a number, is that day; it was read as 1970;
  - on the command line, `--inicio 2025.10` is October; it was read as January.

  **Extracts made with such dates** may cover other months than meant: fetch them
  again with the date written year first.
- `inicio` after `fim` raises `ValueError`, before any request. It gave an empty
  result, with which `ine obter --out`, `ine to-parquet` and `to_parquet` replaced
  an earlier good file of the same name. `inicio="2025-03"` with `fim="2025"` is
  still March to December. A window with no published period still gives an empty
  result.
- `ine obter --out` writes the file under a temporary name and renames it when it
  is complete. A write that failed halfway (a full disk, a stopped program) used
  to leave a cut file in place of an earlier good one. On Windows, the lines of
  its CSV now end in `\n`, as in the files of `update_csv`.

### Changed

- The README says that a code with digits and letters needs quotes in `--dims`
  (`'{2: ["16E0603"]}'`).

## [0.8.0] - 2026-12-24

### Fixed

- The `unit` column of the tidy output (`tidy=True`) and the unit printed by
  `ine metadados` now show the power of ten in which INE gives the values
  (`Potencia10`). Quarterly GDP (`0013428`) is 82862.388 for the third quarter
  of 2026 and was labelled `Euro (€)`; it is now labelled `Euro (€) x 10^6`.
  Values are unchanged, and so is the unit of indicators without a power of ten.
  **Stored tidy CSVs:** for indicators with a power of ten, the next
  `update_csv()` rewrites the unit of the rows it fetches and reports them as
  revised once, although no value changed. A window (`inicio`, `fim`) or a
  dimension filter leaves the unit of the other stored rows as it was, so run
  that update once without the window. `new_observations()` also returns those
  rows once.

### Added

- `Metadados.unidade_valores`: the unit with the power of ten of the values,
  for use with the default output, which has no unit column.

### Changed

- `update_csv` runs on wrapkit's shared update, `wrapkit.incremental.update_frame`,
  instead of this package's own read, merge and write steps. What it adds,
  keeps and returns is unchanged (a convention sign added or removed is still
  a revision, and a sign column the file gains keeps its place before the
  value), but:
  - the CSV is written through `wrapkit.io.write_frame` instead of
    `DataFrame.to_csv`, so the same data has the same bytes on every run and
    operating system (`\n` line endings);
  - the first run sorts the rows by the key with the period last, as later
    runs already did (it used to keep the fetch order);
  - a stored file with other columns than the fresh extraction (the tidy shape
    against the default one, or another dimension), sign columns aside, raises
    `wrapkit.incremental.SchemaChangeError` instead of being merged into a
    mixed file.
- Require wrapkit 0.11 (`wrapkit>=0.11,<0.12`). Nothing changes for users of this package: 0.11 adds a shared update engine (`wrapkit.incremental.update_frame`) that a later release may use.
- Require wrapkit 0.10 (`wrapkit>=0.10,<0.11`). `INEClient` subclasses
  `BaseClient`, so every answer is now recorded with its time and hashes and
  the client can record and replay snapshots. Files it writes through
  `wrapkit.io.write_frame` are now the same bytes on every run and operating
  system (CSV with `\n` line endings).

## [0.7.0] - 2026-12-19

The first release on PyPI (`pip install ine-pt-client`). Versions 0.5.0 and
0.6.0 were never published, so their changes, listed below, also ship first
in this release.

### Changed

- The docs are published to <https://hmorao95.github.io/ine-pt-client/> from
  `main`, instead of only being built in CI. The README has a Docs badge and
  a Layout section (the package's files, one line each), also shown in the
  docs as a Layout page.
- The coverage floor is 95% (was 94%), as in the other wrappers.

- Every import carries a comment on what the module uses it for, and every
  docstring summary starts with "This module", "This class", "This method" or
  "This function".
- The catalogue's (dados.gov.pt) request budget is declared as a host entry
  of wrapkit 0.9's `rate_limits` table, picked by each request's URL,
  instead of a throttle built in the constructor and chosen by a
  `_throttle_for` override. Its limit, its throttle key (`dados.gov.pt`,
  shared by every client in the process) and `intervalo_min` applying there
  only when slower are unchanged; the throttle is now built on the first
  catalogue request, and the host is matched for `https` URLs only (the
  catalogue's).
- Require wrapkit 0.9 (`wrapkit>=0.9,<0.10`).
- Require wrapkit 0.8 (`wrapkit>=0.8,<0.9`).
- `INEClient` is built on wrapkit's `BaseClient`, which now provides the
  session handling (`close`, `with`), the User-Agent, the timeouts, the
  retries and the throttles. The constructor and its defaults, methods,
  return values, exceptions and their messages, log lines (the Portuguese
  ones included), the rate limits and the CLI are unchanged; `session`,
  `retry` and `timeout` can still be assigned. Small differences:
  - reading `client.timeout` gives the read timeout (`120`), and the new
    `client.connect_timeout` the connect one (`20`); assigning a
    `(connect, read)` pair or one number works as before;
  - requests carry a User-Agent naming `ine-pt-client` and its version
    instead of `requests`' default one; a session with a User-Agent of its
    own keeps it;
  - `repr(client)` shows the language and the timeouts
    (`INEClient(lang='PT', timeout=120, connect_timeout=20)`), and the
    client gains `user_agent` and `retries` attributes;
  - a transport error (`requests.ConnectionError`, ...) is re-raised as the
    same type without the original chained to it.
- Require wrapkit 0.7 (`wrapkit>=0.7,<0.8`).
- Require wrapkit 0.6 (`wrapkit>=0.6,<0.7`).
- Code moved to the standard wrapper layout (`cli.py`, `client.py`,
  `models.py`, `periods.py`, `parsing.py`, `tidy.py`, `incremental.py`): the
  metadata dataclasses moved to `models.py`, `parse_periodo` and the period
  bounds to `periods.py`, `sem_acentos` and `to_number` to `parsing.py`, the
  tidy shape to `tidy.py` and the incremental-update helpers to
  `incremental.py`; `client.py` keeps `INEClient`. The CLI entry point `main`
  in `cli.py` is renamed `cli`, and the console script now targets
  `ine.cli:cli`; `ine.__main__` no longer re-exports it. Public imports from
  `ine` are unchanged (`ine.main` is still the CLI entry point).
- Pre-commit hooks are pinned to commit SHAs, with ruff and codespell at the
  versions in `uv.lock`. New hooks check `pyproject.toml`
  (validate-pyproject), that `uv.lock` is current (uv-lock) and the GitHub
  workflows (zizmor, actionlint, check-github-workflows).
- `.gitattributes` keeps line endings LF in the repository; `.editorconfig`
  and a pull-request template are added.

### Security

- Requires wrapkit 0.5 (was 0.4.0 or later), which carries wrapkit 0.4.1's
  security fixes. A secret logged by a child logger reached the console and
  `--log-file` unmasked. An unexpected CLI error printed its traceback, with
  any secret in a URL, in clear; it is now masked and exits 1. (This package
  writes no Excel files, so wrapkit's Excel fix does not apply here.)
- The CI and docs workflows pin their actions to commits instead of tags
  (`actions/checkout` v7.0.1, `astral-sh/setup-uv` v10.4.2,
  `actions/upload-artifact` v7.0.2), as the publish workflow already did; a
  tag can be moved to other code. The publish workflow moves to setup-uv
  v10.4.2.
- The workflows' `actions/checkout` steps no longer leave the job's GitHub
  token in the checkout (`persist-credentials: false`); no job pushes. CI's
  token is read-only (`permissions: contents: read`).
- Dependabot proposes only releases at least seven days old (`cooldown`);
  security updates are not delayed.

## [0.6.0] - 2026-12-11

### Security

- The publish workflow runs only for a published release: the manual trigger,
  which could upload from any branch and skipped the version check, is gone.
  The check now also covers `__version__`, and its actions are pinned to
  commits.

### Changed

- Renamed to `ine-pt-client` (was `ine-pt-api`): the PyPI distribution and the repository. The `ine-client` name used in 0.5.0 was never published to PyPI. The import package (`ine`) and the `ine` command are unchanged.

### Fixed

- **Behaviour change:** INE's error answers now raise `ValueError` with INE's
  message. INE rejects a request with HTTP 200 and
  `{"Sucesso": {"Falso": [{"Msg": ..., "Cod": ...}]}}`, for example for an
  indicator code that does not exist or a period or category code that is
  not valid. `metadados`, `titulo`, `periodos`, `obter` and `obter_bruto`
  used to treat these as "no data": they returned empty results and the CLI
  exited 0. Now the CLI prints one `Erro: ...` line and exits 1. A wrong
  category code also fails at the first request. Before, it sent `obter` down
  the period-by-period path for the whole series, which took more than 5
  minutes on a live run. A valid query with no data still returns an empty
  DataFrame.
- The period-by-period fallback no longer skips the first period of a block.
  It used to request only `bloco[1:]` when the first multi-period request
  came back empty. A block with no data now requests every one of its
  periods, and the next block tests the request mode again instead of
  switching the whole series to the slow mode.
- `obter(..., inicio=..., fim=...)` returns an empty DataFrame when no request
  returns rows. Before, it raised `KeyError: 'periodo'`.
- `update_csv` and `new_observations` no longer crash with `IndexError` when
  the fresh fetch is empty in the default (non-tidy) shape, for example for a
  window with no published period yet. They return an empty frame and leave
  the file untouched.
- Revisions to convention signs are no longer missed when the sign column is
  missing from one side. A `sinal_conv` that INE removes (a `Po` dropped from
  an unchanged value) or adds to an unchanged value now counts as a revision,
  and the CSV then shows the new state.
- Codes given as a tuple or a set (in `dims`, and in `--dims '{3: {17, 20}}'`
  on the CLI) are sent as a list of codes, sets in sorted order. Before, they
  were sent as their Python repr and matched nothing.
- On Windows, CLI output redirected to a file or a pipe is now UTF-8. It used
  to be cp1252, which failed with `'charmap' codec can't encode` on labels
  such as `CO₂`.
- `parse_periodo` maps quarter codes (`S5A20262`) to the quarter's first day
  instead of 1 January. It also reads English month labels ("June 2026") and
  quarter labels ("2nd Quarter 2026", "Q2 2026").
- `obter(..., metadados=md, lang=...)` uses `md` only if it was read in the
  same language (`Metadados.lang`, new). Otherwise it reads the metadata in
  the language of the request. Before, PT metadata with `lang="EN"` collapsed
  every date to 1 January.
- An integer start bound (`obter(..., inicio=2005)`) now means 2005-01-01,
  like `"2005"` and like an integer `fim`. It used to mean 1970-01-01. The
  CLI already passed text and was not affected.

## [0.5.0] - 2026-12-06

### Changed

- Published to PyPI as `ine-client`; wrapkit now comes from PyPI (`wrapkit>=0.4,<0.5`).
- **Breaking:** Python 3.12 is now the minimum supported version (3.10
  reached end of life in October 2026); 3.10 and 3.11 users keep the last
  release that supports them.
- Lock refreshed; soupsieve 4.x (security fixes).
- The client now enforces the providers' request limits, stated in the README
  under "Request limits". INE publishes 15–20 requests per second per IP
  (`LIMITE_INE`, 15 per second); dados.gov.pt publishes none, so `procurar`
  keeps to 1 per second (`LIMITE_CATALOGO`). Each host has one budget shared by
  every `INEClient` in the process.
- `intervalo_min` may only slow INE down: a value below 1/15 s raises
  `wrapkit.http.RateLimitError`, and `0` or `None` now mean INE's limit instead
  of switching the spacing off. The default (0.5 s) is unchanged. The
  catalogue waits at least 1 s between requests (it used to share the 0.5 s).
- Retries use wrapkit's `get_with_retries` instead of a urllib3 `Retry` on the
  session: each attempt waits its turn at the throttle (urllib3 retried
  outside it, the first retry at once), and a numeric `Retry-After` up to 120 s
  is honoured in full; a longer one is not retried. They now also apply to a
  `session` passed in. `backoff` is the first wait in seconds, doubled per
  retry. `urllib3` is no longer a direct dependency.
- README: the "License" section is now "Data and terms". The MIT License
  covers the code only; INE's datasets are CC BY 4.0 on dados.gov.pt (checked
  2026-12-05), with the credit line to use.

## [0.4.0] - 2026-12-01

### Added

- `INEClient.procurar(termo)` and `ine procurar "..."` find indicator codes
  by text. INE's API has no search, so they query the national open-data
  catalogue, dados.gov.pt, where INE publishes every indicator with its
  `varcd`, and they make no request to INE. Each row has the code, INE's full
  indicator name (with the breakdown and frequency), the statistical
  operation, the latest period published and the last update date.
- `INEClient(intervalo_min=0.5)`: every request now starts at least this many
  seconds after the previous one, on all endpoints (data, metadata and the
  catalogue). A tight loop of `metadados` or `titulo` calls (for example to
  look for a code by scanning a range) could get the address temporarily
  blocked by INE; the existing pauses inside `obter` count towards the
  interval, so downloads are no slower. `0` switches it off.

### Changed

- wrapkit is now pinned at
  [v0.2.10](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.10) (was
  v0.2.9). Nothing changes here: its only fix is in `DiskCache`, and the
  client keeps no cache.

### Fixed

- An empty code list in `dims` (`dims={3: []}`, `--dims '{3: []}'`) was sent
  as `Dim3=` and the server returned every category (for dimension 1, no
  period was fetched). It now raises `ValueError` before any request.
- `parse_periodo` without `categ_ord` read every semester label
  (`2.º Semestre de 2024`, `2nd Semester 2024`) as January; the second
  semester now starts in July. A span of years such as the school year
  `2014 / 2015` or `2023/2024` crashed (`2023/20` was read as month 20) or
  became January of the first year; it is now left unparsed (`NaT`), since only
  `categ_ord` says in which month it starts.

## [0.3.4] - 2026-11-18

### Fixed

- The README said `PYTHONUTF8=1` works around a clone path with non-ASCII
  characters on Python 3.10 and 3.11. It helps on 3.10 only: 3.11 opens `.pth`
  files with `encoding="locale"`, which ignores UTF-8 mode. For 3.11 the
  README now gives an ASCII-only path or `PYTHONPATH=src`.
- wrapkit is now pinned at
  [v0.2.9](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.9) (was
  v0.2.6). Its v0.2.9 security fixes (key masking in more HTTP loggers and
  in the CLI's error line, safer cache writes) are in parts this package
  does not use: the INE API needs no key and the client keeps no cache.
  From v0.2.7 and v0.2.8 it brings these fixes:
  - Dates and times inside `--dims` arrive as typed: `2024-01-15` used to be
    turned into `2024-'01'-15`. Codes such as `01` are still kept as text.
  - `--out ./data.csv` now writes to the current directory, as a path with a
    folder should; it used to land in `outputs/data.csv`.

### Security

- The `docs` dependency group no longer locks soupsieve 2.10, which has
  three denial-of-service advisories in its CSS selector parser
  (GHSA-6655-6qjp-jx7x, GHSA-7g44-g9rc-x53w, GHSA-mmhr-3c5m-f64f). The patched
  releases (4.0 and later) need Python 3.11.5 or newer, so the group now
  installs only on Python 3.12+, where the docs are built. soupsieve only
  reaches the docs build (through the PyData theme), not the package's
  runtime dependencies.

## [0.3.3] - 2026-11-14

### Fixed

- A `--dims` value that is not a dictionary (one Fire cannot parse, such as
  `--dims "{3: [17,"`, or a bare number such as `--dims 3`) crashed the CLI
  with an `AttributeError` traceback. It now prints a short
  `Erro: --dims deve ser um dicionário ...` line and exits with code 1.
- `update_csv` whose first run returned no data (for example an `inicio`
  after the last period) wrote a CSV with no columns, and every later run
  failed with `EmptyDataError`. An empty first run no longer creates the
  file, and an existing CSV with no columns (written by earlier versions)
  now counts as no previous extract, so the next run fills it.
- `update_csv` and `new_observations` missed a revision when a convention
  sign appeared in a `sinal_conv` column that was stored empty: read back
  from the CSV, the empty column was numeric, so a new `"Pe"` was compared
  as a number, became NaN and matched. `sinal_conv`, `sinal_conv_desc` and
  `unit` are now always compared as text, and such a row counts as revised.
- A six-digit month bound such as `fim="200502"` (or `--fim 200502`) was
  read by pandas as YYMMDD (2020-05-02), so the window was wrong or empty.
  `inicio` and `fim` in `AAAAMM` form now mean that month (2005-02-01 and
  2005-02-28 here).
- On Windows, `uv sync` in a clone whose path has non-ASCII characters (such
  as `C:\Users\João\...`) left `ine` unimportable on Python 3.10 and 3.11,
  which read the editable install's `.pth` file in the ANSI code page. The
  development environment now defaults to Python 3.12 (`.python-version`),
  which reads it as UTF-8. CI still runs the lint and type checks on 3.10.
  The README gives a workaround for 3.10 and 3.11.
- CI's test matrix ran every job on the `.python-version` Python (3.10), not
  on 3.11, 3.12 and 3.13: each job installed the matrix Python with
  `uv sync --python`, but the plain `uv run` that followed rebuilt `.venv` on
  the pin. The CI jobs now set `UV_PYTHON`, and a new step fails the job if
  the interpreter is not the one asked for.

## [0.3.2] - 2026-11-04

### Fixed

- `obter(lang="EN")` on a client built with another language (the default
  is PT) read the metadata in the client's language but the data in EN. The
  period labels then matched no period, so every row got an empty
  `periodo_cod`, every month was dated 1 January of its year and, in the
  tidy format, the keys collided. The metadata is now read in the same language as the data.
- `obter` asks for several periods per request and, if the API answers with
  a single period, falls back to one request per period. When only the
  last period of the first block had data, that one answer was taken as a
  sign of the period-by-period mode, so the remaining periods were asked
  again one by one and that period's rows came out twice. A single period
  other than the first one asked for now counts as the API reading the
  whole list.
- `update_csv(tidy=True)` and `new_observations(tidy=True)` wrote a missing
  dimension (for example a row without `geocod`) into the key as `<NA>`
  when it came from the API but as `nan` when it was read back from the
  CSV. Those rows never matched, so every unchanged rerun appended them
  again. A missing key value is now compared as empty on both sides. When
  a file is next rewritten, such keys are stored as empty fields instead
  of the text `nan` or `<NA>` (pandas reads all three as missing). Files
  that already hold the duplicates keep them until the next update that
  changes something, which drops them.
- wrapkit is now pinned at v0.2.6 (was v0.2.1), which brings these fixes:
  - A numeric key matches whether it reads `110` or `110.0`, so a revised row
    replaces the stored one instead of being added next to it.

## [0.3.1] - 2026-11-03

### Changed

- `.gitignore` now also ignores LaTeX build files (`*.aux`, `*.log`,
  `*.synctex.gz`, `*.fdb_latexmk` and the like) and Jupyter checkpoints
  (`.ipynb_checkpoints/`). No change to the package.

## [0.3.0] - 2026-11-03

### Changed

- wrapkit pin moved from v0.2.0 to [v0.2.1](https://github.com/hmorao95/wrapkit/releases/tag/v0.2.1):
  log lines mask registered secrets longest first, so a secret that
  contains another is never masked in pieces. No other change here.
- The shared plumbing now comes from
  [`wrapkit`](https://github.com/hmorao95/wrapkit) v0.2.0, a new runtime
  dependency installed from GitHub by tag: CLI logging, the `main()` runner,
  Fire's code parsing, the tidy shape, polars conversion and Parquet writing.
  `fire` and `colorlog` arrive through it. The public API, outputs and the
  Portuguese messages are unchanged.
- `--tidy` and `--dados` now work in any position, including right before a
  positional argument (`ine obter --tidy 0011889`).
- `pre-commit` is no longer a dev dependency: run the hooks with
  `uvx pre-commit` (for example `uvx pre-commit install`). This drops
  `virtualenv` and `filelock` from `uv.lock`; filelock has no patched release
  for Python 3.10.
- The manual Publish workflow's version check (tag = pyproject = CITATION) now runs
  when the workflow is started from a release tag; it was tied to release events,
  which no longer trigger the workflow.

## [0.2.0] - 2026-11-01

### Added

- Documentation site (Sphinx + PyData theme + MyST) in `docs/`: installation,
  usage, glossary, an autodoc API reference (docstrings in Portuguese, as in
  the code) and the changelog. `.github/workflows/docs.yml` builds it on every
  push and pull request with warnings as errors and uploads the HTML as a
  `docs-html` artifact; it is not deployed. A `docs` dependency group provides
  Sphinx, the theme and MyST; build locally with
  `uv run --group docs sphinx-build docs docs/_build/html`.
- `obter(..., tidy=True)`: opt-in long shape shared with the author's other
  wrappers, with columns `date`, `indicator`, `geo`, `dim_N`, `value`, `unit`
  (English names, so the outputs combine). The default output is unchanged.
- `obter(..., as_polars=True)`: return a `polars.DataFrame`; polars is an
  optional extra (`ine-pt-api[polars]`).
- `update_csv` and `new_observations`: incremental updates that upsert new and
  revised rows on the row key, in either shape.
- `to_parquet`, plus `.parquet` support in `obter --out`; `pyarrow` is now a
  runtime dependency.
- CLI: `--tidy` on `obter`, and the `update-csv` and `to-parquet` subcommands.

- Logging: the library logs to the `ine` logger (silent by default via a
  `NullHandler`). Each request, its HTTP status and elapsed time, each batch of
  periods and each pause are logged at DEBUG; one summary per series fetched at
  INFO. Messages stay in Portuguese.
- CLI flags `--log-level` (colored console output on stderr, via `colorlog`;
  default `info`, so the CLI shows the same progress lines as before) and
  `--log-file` (appends a full DEBUG log with timestamps; a bare name goes under
  `outputs/`), accepted with any subcommand. On a failed command the traceback
  goes to the log. This replaces the CLI's `logging.basicConfig` call, so the
  CLI no longer configures the root logger.

### Changed

- The repository was renamed from `fetch_ine_pt` to `ine-pt-api`, and the
  distribution from `ine` to `ine-pt-api`. The import name (`import ine`) and
  the `ine` CLI command are unchanged, and GitHub redirects the old URLs. The
  `v0.1.0` tag is unaffected, but a dependency on a newer version must now be
  written as `ine-pt-api @ git+https://github.com/hmorao95/ine-pt-api.git`.
- **CLI (breaking for the argument syntax only):** the `ine` command is now a
  python-fire interface (`ine.cli`) with subcommands `metadados`, `periodos`,
  `titulo`, `obter` (prints the table, or writes `.csv`/`.json` with `--out`;
  a bare filename goes under `outputs/`) and `inspecionar`. The earlier form
  `ine VARCD [--dados] [--inicio ...] [--fim ...] [--lang ...]` still works and
  runs `inspecionar`, with the same output. Expected errors (HTTP failure,
  unusable response, unsupported extension) print one line and exit with
  code 1. The console script now points to `ine.cli:main`;
  `from ine.__main__ import main` still works and `main` is also exported as
  `ine.main`.
- Tooling aligned with the owner's reference wrapper (`eia-api`): the ruff rule
  set adds `DOC`, `PT` and `T10` (and uses `TC`); codespell, deptry and
  interrogate are configured in `pyproject.toml`; mypy is strict on the tests
  too and no longer pins `python_version`; `ty` runs alongside mypy. Typing stubs
  and `ty` moved to a `typing` dependency group (installed by default).
- The live API test is marked `live` and deselected by default
  (`uv run pytest -m live`) instead of being gated by `INE_LIVE_TESTS=1`.
- CI runs ruff (lint and format), codespell, deptry, interrogate, mypy, ty and
  pytest; pre-commit uses the upstream hooks plus local mypy and ty.
- Docstrings document `Returns`/`Raises` throughout (no behaviour change).
  `_juntar` accepts any iterable of codes and converts each to text, as it
  already did at runtime.
- CI fails when test coverage drops below 94%: `fail_under = 94` in
  `[tool.coverage.report]`, which `uv run pytest` enforces (coverage was
  96.44% when the threshold was set).

### Added

- `py.typed` marker (PEP 561), so type checkers use the package's annotations.
- `fire` runtime dependency.
- `AGENTS.md` and `CLAUDE.md` (contributor and agent guide), a
  `publish.yml` release workflow, and a Citation section in the README.
- A test that the version agrees across `pyproject.toml`, `CITATION.cff`, the
  README citation and `ine.__version__`.

### Fixed

- CLI: codes keep their leading zeros. python-fire reads arguments as Python
  literals, and a code such as `0101` (a CAE or parish code) is not a valid
  literal, so `--dims '{2: 0101}'` reached the client as raw text and failed
  with `AttributeError`; `{3: 00}` became `0`. Bare numbers with a leading zero
  in `--dims` are now kept as text, and `varcd` is passed on exactly as typed.
- `fim` given as a year, quarter or month now covers the whole period, through
  its last day. **Behaviour change:** `fim="2005"` (or `ine obter ... --fim
  2005`) used to keep only January 2005, because the end was read as
  2005-01-01; it now keeps all of 2005. Likewise `fim="2005-06"` and
  `fim="2005-Q2"` now run through 2005-06-30. `inicio` (the first day of its
  period) and day-precision bounds such as `fim="2005-06-15"` are unchanged.

## [0.1.0] - 2026-09-25

### Added

- First standalone release, extracted from the `data_extraction` pipeline of
  the carbon / electricity-intensive industries paper, where it was the flat
  module `ine.py`.
- `INEClient` for the INE JSON indicator API (`pindica.jsp`,
  `pindicaMeta.jsp`): `metadados`, `periodos`, `titulo`, `obter_bruto` and
  `obter` (tidy DataFrame with parsed dates and numeric values).
- Typed metadata dataclasses `Metadados`, `Dimensao`, `Categoria`, and the
  helpers `parse_periodo`, `to_number` and `sem_acentos`.
- `ine` console script (also `python -m ine`) to inspect an indicator.
- Offline test suite against a fake API in the real response format, plus an
  opt-in live test (`INE_LIVE_TESTS=1`); CLI tests.

### Changed (relative to the flat module)

- Package layout `src/ine/` (`client.py`, `__main__.py`); `from ine import
  INEClient, sem_acentos, to_number` keeps working.
- Full type annotations (strict `mypy`) and the house `ruff` rule set. No
  behaviour change: `_tidy` became a `staticmethod`, the request-mode flag is
  initialised in `__init__`, and the CLI `main` accepts an optional `argv`.

[Unreleased]: https://github.com/hmorao95/ine-pt-client/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.8.0...v0.9.0
[0.8.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.3.4...v0.4.0
[0.3.4]: https://github.com/hmorao95/ine-pt-client/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/hmorao95/ine-pt-client/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/hmorao95/ine-pt-client/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/hmorao95/ine-pt-client/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/hmorao95/ine-pt-client/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/hmorao95/ine-pt-client/releases/tag/v0.1.0
