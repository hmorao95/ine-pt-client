# Installation

Requires Python 3.12 or newer. The distribution is `ine-client`; the import
name is `ine`.

Install it from PyPI:

```bash
uv add ine-client
# or
pip install ine-client
```

`as_polars=True` needs the optional `polars` extra:

```bash
uv add "ine-client[polars]"
# or
pip install "ine-client[polars]"
```

## No API key

The INE API is public: there is no API key or other secret to configure.
