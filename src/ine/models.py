"""Classes de dados da metainformação de um indicador do INE."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ine.periods import parse_periodo

if TYPE_CHECKING:
    import pandas as pd
    from pandas.api.typing import NaTType


@dataclass(frozen=True)
class Categoria:
    """Uma categoria de uma dimensão de um indicador."""

    dim_num: int
    codigo: str
    descricao: str
    ordem: str | None = None
    nivel: str | None = None

    @property
    def data(self) -> pd.Timestamp | NaTType:
        """Data da categoria, quando ela representa um período (dimensão 1)."""
        return parse_periodo(self.codigo, self.ordem)


@dataclass
class Dimensao:
    """Uma dimensão de um indicador e as suas categorias."""

    num: int
    descricao: str
    categorias: list[Categoria]

    @property
    def codigos(self) -> list[str]:
        """Códigos das categorias, pela ordem em que estão guardadas."""
        return [c.codigo for c in self.categorias]

    def por_codigo(self) -> dict[str, Categoria]:
        """Mapa código -> categoria.

        Returns:
            dict[str, Categoria]: Cada categoria indexada pelo seu código.
        """
        return {c.codigo: c for c in self.categorias}

    def por_descricao(self) -> dict[str, Categoria]:
        """Mapa descrição -> categoria (útil para ligar o rótulo de ``Dados``).

        Returns:
            dict[str, Categoria]: Cada categoria indexada pela sua descrição.
        """
        return {c.descricao: c for c in self.categorias}


@dataclass
class Metadados:
    """Metainformação de um indicador do INE."""

    varcd: str
    nome: str
    periodicidade: str | None
    primeiro: str | None
    ultimo: str | None
    unidade: str | None
    potencia10: str | None
    decimais: str | None
    atualizado: str | None
    dimensoes: list[Dimensao]
    # Idioma em que foi lida ('PT' ou 'EN'); None se desconhecido (ex. criada
    # à mão). Os rótulos dos períodos dependem dele (ver ``INEClient.obter``).
    lang: str | None = None

    def dimensao(self, num: int) -> Dimensao | None:
        """Devolve a dimensão com o número dado.

        Args:
            num: Número da dimensão (1 é sempre o tempo).

        Returns:
            Dimensao | None: A dimensão, ou None se não existir.
        """
        for d in self.dimensoes:
            if d.num == num:
                return d
        return None

    @property
    def dim_tempo(self) -> Dimensao | None:
        """A dimensão temporal (número 1), por convenção do INE."""
        return self.dimensao(1)
