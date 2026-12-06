# CLAUDE.md

This project's agent instructions live in [AGENTS.md](AGENTS.md). Read and follow
them.

@AGENTS.md

Key reminders for this repo:

- Run the full quality gate before committing (see AGENTS.md): version check,
  ruff, ruff-format, codespell, deptry, interrogate, mypy, ty, pytest.
- Branch, open a PR, squash-merge when CI is green.
- Commit as the repository owner.
- Tests never call the INE API; the one live test is marked `live` and
  deselected by default.
- Keep code identifiers, docstrings and CLI output in Portuguese (INE's naming).
- Releases bump the version in `pyproject.toml`, `CITATION.cff`, the README
  citation, `ine.__version__` and `uv.lock` together.
- Citation and data terms: keep `CITATION.cff`, the README citation and the README
  "Data and terms" section up to date; commit or ship nothing that INE's terms forbid redistributing.
