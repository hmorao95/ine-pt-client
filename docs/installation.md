# Installation

Requires Python 3.12 or newer. The distribution is `ine-pt-api`; the import
name is `ine`.

Install it from PyPI:

```bash
uv add ine-pt-api
# or
pip install ine-pt-api
```

`as_polars=True` needs the optional `polars` extra:

```bash
uv add "ine-pt-api[polars]"
# or
pip install "ine-pt-api[polars]"
```

## No API key

The INE API is public: there is no API key or other secret to configure.
