"""
This module is a minimal example: industrial production for two CAE divisions since 2015.

Run with::

    uv run python examples/quickstart.py
"""

from __future__ import annotations  # For postponed evaluation of annotations

from ine import INEClient  # For the INE indicator client

VARCD = "0011889"  # industrial production index, by CAE Rev. 3 division, monthly
SECTORS = ["17", "20"]  # pulp and paper; chemicals


def main() -> None:
    """This function fetches the series and prints one yearly average per sector."""
    cliente = INEClient()
    md = cliente.metadados(VARCD)
    print(f"{md.nome} ({md.periodicidade}, {md.unidade_valores})")

    df = cliente.obter(VARCD, dims={3: SECTORS}, inicio="2015-01-01", metadados=md)
    df["ano"] = df["periodo"].dt.year
    print(
        df.pivot_table(
            index="ano", columns="dim_3", values="valor", aggfunc="mean"
        ).round(1)
    )


if __name__ == "__main__":
    main()
