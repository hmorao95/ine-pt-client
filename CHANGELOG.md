# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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
