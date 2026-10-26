"""Interface de linha de comandos do pacote :mod:`ine`, gerada com python-fire.

Cada método público de :class:`_Cli` é um subcomando. As tabelas são devolvidas
como texto (o Fire imprime-as); a escrita para ficheiro devolve uma linha de
estado. Um nome de ficheiro sem pasta é escrito em ``outputs/``.

Exemplos::

    ine metadados 0011889
    ine periodos 0011889
    ine obter 0011889 --dims '{3: ["17", "20"]}' --inicio 2015-01-01
    ine obter 0011889 --inicio 2015-01-01 --out ipi.csv
    ine inspecionar 0011889 --dados --inicio 2015-01-01 --lang EN
    python -m ine --help

A forma antiga (sem subcomando), ``ine 0011889 [--dados] [--inicio ...]``,
continua a funcionar: é encaminhada para ``inspecionar``.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import requests

from ine.client import DEFAULT_LANG, INEClient

if TYPE_CHECKING:
    from ine.client import Metadados

# Quantas categorias mostrar por dimensão não temporal antes de abreviar.
_MAX_CATEGORIAS = 8
# Quantas linhas de dados mostrar em ``inspecionar --dados``.
_AMOSTRA = 12
# Subcomandos conhecidos (para reconhecer a forma antiga ``ine VARCD``).
_COMANDOS = frozenset({"metadados", "periodos", "titulo", "obter", "inspecionar"})


def _resumo(md: Metadados) -> str:
    """Formata a metainformação de um indicador como texto legível.

    Args:
        md (Metadados): Metainformação já lida.

    Returns:
        str: Nome, periodicidade, unidade e dimensões (com as primeiras
            categorias das dimensões não temporais).
    """
    linhas = [
        f"varcd: {md.varcd} | {md.nome}",
        f"periodicidade: {md.periodicidade} | {md.primeiro} a {md.ultimo} | unidade: {md.unidade}",
    ]
    for d in md.dimensoes:
        linhas.append(f"  dim {d.num}: {d.descricao} ({len(d.categorias)} categorias)")
        if d.num != 1:
            linhas.extend(
                f"      {c.codigo}: {c.descricao}"
                for c in d.categorias[:_MAX_CATEGORIAS]
            )
            if len(d.categorias) > _MAX_CATEGORIAS:
                linhas.append(f"      ... (+{len(d.categorias) - _MAX_CATEGORIAS})")
    return "\n".join(linhas)


def _normalizar_dims(dims: dict[Any, Any] | None) -> dict[int, str | list[str]] | None:
    """Converte os filtros de dimensão vindos do Fire para o formato do cliente.

    O Fire interpreta valores como literais Python, por isso um código como
    ``17`` chega como inteiro. O cliente espera códigos em texto.

    Args:
        dims (dict | None): Número da dimensão -> código ou lista de códigos.

    Returns:
        dict[int, str | list[str]] | None: Os mesmos filtros, com chaves inteiras
            e códigos em texto; None se ``dims`` for None.
    """
    if dims is None:
        return None
    return {
        int(num): [str(c) for c in cods]
        if isinstance(cods, (list, tuple))
        else str(cods)
        for num, cods in dims.items()
    }


def _texto_ou_none(valor: object) -> str | None:
    """Converte um argumento opcional do Fire em texto (None mantém-se None).

    Args:
        valor (object): Valor recebido da linha de comandos.

    Returns:
        str | None: ``str(valor)``, ou None.
    """
    return None if valor is None else str(valor)


class _Cli:
    """Fachada de linha de comandos sobre :class:`INEClient`, exposta pelo Fire.

    Args:
        lang (str): Idioma das respostas ('PT' ou 'EN'); ``--lang`` em qualquer
            subcomando.
    """

    def __init__(self, lang: str = DEFAULT_LANG) -> None:
        """Cria o cliente; os testes substituem ``_ine`` por um cliente simulado."""
        self._ine = INEClient(lang=str(lang))

    @staticmethod
    def _resolve_out(path: str) -> Path:
        """Encaminha um nome de ficheiro sem pasta para ``outputs/``.

        Args:
            path (str): Caminho indicado pelo utilizador.

        Returns:
            Path: O caminho onde escrever.
        """
        candidato = Path(path)
        if candidato.parent == Path():
            outputs = Path("outputs")
            outputs.mkdir(exist_ok=True)
            return outputs / candidato.name
        return candidato

    def metadados(self, varcd: str) -> str:
        """Mostra a metainformação de um indicador (dimensões e categorias).

        Args:
            varcd (str): Código do indicador (ex. 0011889).

        Returns:
            str: O resumo da metainformação.
        """
        return _resumo(self._ine.metadados(str(varcd)))

    def periodos(self, varcd: str) -> str:
        """Lista os períodos do indicador, por ordem cronológica.

        Args:
            varcd (str): Código do indicador.

        Returns:
            str: Tabela com o código, a data e o rótulo de cada período.
        """
        cats = self._ine.periodos(str(varcd))
        tabela = pd.DataFrame(
            {
                "codigo": [c.codigo for c in cats],
                "data": [c.data for c in cats],
                "descricao": [c.descricao for c in cats],
            }
        )
        return tabela.to_string(index=False)

    def titulo(self, varcd: str) -> str:
        """Mostra o nome do indicador.

        Args:
            varcd (str): Código do indicador.

        Returns:
            str: O nome do indicador.
        """
        return self._ine.titulo(str(varcd))

    def obter(
        self,
        varcd: str,
        dims: dict[Any, Any] | None = None,
        inicio: str | None = None,
        fim: str | None = None,
        out: str | None = None,
    ) -> str:
        """Obtém a série de um indicador; mostra-a ou escreve-a em CSV/JSON.

        Args:
            varcd (str): Código do indicador.
            dims (dict | None): Filtros por dimensão, ex. ``'{3: ["17", "20"]}'``.
            inicio (str | None): Data mínima (ex. 2015-01-01).
            fim (str | None): Data máxima (ex. 2019-12-01).
            out (str | None): Ficheiro de saída ``.csv`` ou ``.json``; se None,
                devolve a tabela como texto.

        Returns:
            str: A tabela como texto, ou uma linha de estado se escreveu ficheiro.
        """
        df = self._ine.obter(
            str(varcd),
            dims=_normalizar_dims(dims),
            inicio=_texto_ou_none(inicio),
            fim=_texto_ou_none(fim),
        )
        if out is None:
            return df.to_string(index=False)
        return _escrever(df, self._resolve_out(str(out)))

    def inspecionar(
        self,
        varcd: str,
        dados: bool = False,
        inicio: str | None = None,
        fim: str | None = None,
    ) -> str:
        """Mostra a metainformação e, se pedido, uma amostra dos dados.

        É o comportamento da CLI anterior (``ine VARCD [--dados] ...``).

        Args:
            varcd (str): Código do indicador.
            dados (bool): Se True, obtém os dados e mostra as primeiras linhas.
            inicio (str | None): Data mínima (ex. 2015-01-01).
            fim (str | None): Data máxima (ex. 2019-12-01).

        Returns:
            str: O resumo e, opcionalmente, o número de observações e a amostra.
        """
        md = self._ine.metadados(str(varcd))
        texto = _resumo(md)
        if dados:
            df = self._ine.obter(
                str(varcd),
                inicio=_texto_ou_none(inicio),
                fim=_texto_ou_none(fim),
                metadados=md,
            )
            amostra = df.head(_AMOSTRA).to_string(index=False)
            texto += f"\n\n{len(df)} observações\n{amostra}"
        return texto


def _escrever(df: pd.DataFrame, destino: Path) -> str:
    """Escreve um DataFrame em CSV ou JSON, conforme a extensão.

    Args:
        df (pd.DataFrame): Os dados a escrever.
        destino (Path): Ficheiro de saída (``.csv`` ou ``.json``).

    Returns:
        str: Linha de estado com o número de linhas e o caminho.

    Raises:
        ValueError: Se a extensão não for ``.csv`` nem ``.json``.
    """
    sufixo = destino.suffix.lower()
    if sufixo == ".csv":
        df.to_csv(destino, index=False)
    elif sufixo == ".json":
        df.to_json(destino, orient="records", date_format="iso", force_ascii=False)
    else:
        msg = f"extensão não suportada: {destino.suffix!r} (use .csv ou .json)"
        raise ValueError(msg)
    return f"Escritas {len(df)} linhas em {destino}"


def main(argv: list[str] | None = None) -> None:
    """Ponto de entrada do comando ``ine`` (CLI gerada pelo Fire).

    Args:
        argv (list[str] | None): Argumentos; se None, usa ``sys.argv[1:]``.
            Passar uma lista permite correr a CLI nos testes.

    Raises:
        SystemExit: Com código 1, depois de escrever uma mensagem curta, num erro
            esperado (resposta inválida, falha HTTP, extensão não suportada).
    """
    import fire

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = list(sys.argv[1:] if argv is None else argv)
    # Compatibilidade: ``ine VARCD [--dados] ...`` (sem subcomando) -> inspecionar.
    if args and not args[0].startswith("-") and args[0] not in _COMANDOS:
        args.insert(0, "inspecionar")
    try:
        fire.Fire(_Cli, command=args, name="ine")
    except (ValueError, requests.RequestException) as exc:
        sys.stderr.write(f"Erro: {exc}\n")
        raise SystemExit(1) from exc
