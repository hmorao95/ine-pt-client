# Installation

Requires Python 3.12 or newer. The distribution is `ine-pt-client`; the import
name is `ine`.

Install it from PyPI:

```bash
uv add ine-pt-client
# or
pip install ine-pt-client
```

`as_polars=True` needs the optional `polars` extra:

```bash
uv add "ine-pt-client[polars]"
# or
pip install "ine-pt-client[polars]"
```

## No API key

The INE API is public: there is no API key or other secret to configure.
