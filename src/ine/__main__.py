"""Interface de linha de comandos do pacote :mod:`ine` (inspeção rápida).

Mostra a metainformação de um indicador e, se pedido, uma amostra dos dados.

Exemplos::

    ine 0011889
    ine 0011889 --dados --inicio 2015-01-01
    python -m ine 0011889 --lang EN
"""

from __future__ import annotations

import argparse
import logging

from ine.client import DEFAULT_LANG, INEClient

# Quantas categorias mostrar por dimensão não temporal antes de abreviar.
_MAX_CATEGORIAS = 8


def main(argv: list[str] | None = None) -> None:
    """Ponto de entrada do comando ``ine``.

    Args:
        argv: Lista de argumentos; se None, usa ``sys.argv``. Passar uma lista
            permite correr a CLI nos testes sem mexer em ``sys.argv``.
    """
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    p = argparse.ArgumentParser(
        prog="ine", description="Inspecionar um indicador do INE."
    )
    p.add_argument("varcd", help="código do indicador (ex. 0011889)")
    p.add_argument("--lang", default=DEFAULT_LANG, help="idioma (PT/EN)")
    p.add_argument("--dados", action="store_true", help="obter e mostrar uma amostra")
    p.add_argument("--inicio", help="data mínima (ex. 2015-01-01)")
    p.add_argument("--fim", help="data máxima (ex. 2019-12-01)")
    args = p.parse_args(argv)

    ine = INEClient(lang=args.lang)
    md = ine.metadados(args.varcd)
    print(f"varcd: {md.varcd} | {md.nome}")
    print(
        f"periodicidade: {md.periodicidade} | {md.primeiro} a {md.ultimo} | unidade: {md.unidade}"
    )
    for d in md.dimensoes:
        print(f"  dim {d.num}: {d.descricao} ({len(d.categorias)} categorias)")
        if d.num != 1:
            for c in d.categorias[:_MAX_CATEGORIAS]:
                print(f"      {c.codigo}: {c.descricao}")
            if len(d.categorias) > _MAX_CATEGORIAS:
                print(f"      ... (+{len(d.categorias) - _MAX_CATEGORIAS})")

    if args.dados:
        df = ine.obter(args.varcd, inicio=args.inicio, fim=args.fim, metadados=md)
        print(f"\n{len(df)} observações")
        print(df.head(12).to_string(index=False))


if __name__ == "__main__":
    main()
