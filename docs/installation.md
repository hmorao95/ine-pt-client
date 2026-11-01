# Installation

Requires Python 3.10 or newer. The distribution is `ine-pt-api`; the import
name is `ine`.

The package is not on PyPI yet. You need [git](https://git-scm.com/downloads)
and [uv](https://docs.astral.sh/uv/) installed. To work on a clone:

```bash
git clone https://github.com/hmorao95/ine-pt-api.git
cd ine-pt-api
uv sync
```

To use it from another uv project instead:

```bash
uv add "ine-pt-api @ git+https://github.com/hmorao95/ine-pt-api.git"
```

`as_polars=True` needs the optional `polars` extra:

```bash
uv add "ine-pt-api[polars] @ git+https://github.com/hmorao95/ine-pt-api.git"
```

## No API key

The INE API is public: there is no API key or other secret to configure.
