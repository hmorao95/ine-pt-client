"""Minimal example: industrial production for two CAE divisions since 2015.

Run with::

    uv run python examples/quickstart.py
"""

from __future__ import annotations

from ine import INEClient

VARCD = "0011889"  # industrial production index, by CAE Rev. 3 division, monthly
SECTORS = ["17", "20"]  # pulp and paper; chemicals


def main() -> None:
    """Fetch the series and print one yearly average per sector."""
    cliente = INEClient()
    md = cliente.metadados(VARCD)
    print(f"{md.nome} ({md.periodicidade}, {md.unidade})")

    df = cliente.obter(VARCD, dims={3: SECTORS}, inicio="2015-01-01", metadados=md)
    df["ano"] = df["periodo"].dt.year
    print(
        df.pivot_table(
            index="ano", columns="dim_3", values="valor", aggfunc="mean"
        ).round(1)
    )


if __name__ == "__main__":
    main()
