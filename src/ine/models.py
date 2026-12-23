"""This module defines the data classes for an INE indicator's metadata."""

from __future__ import annotations  # For postponed evaluation of annotations

from dataclasses import dataclass  # For the metadata data classes
from typing import TYPE_CHECKING  # For imports needed only by the type checker

from ine.periods import parse_periodo  # For a category's period date

if TYPE_CHECKING:
    import pandas as pd  # For the Timestamp return type
    from pandas.api.typing import NaTType  # For the NaT return type


@dataclass(frozen=True)
class Categoria:
    """This class is one category of an indicator's dimension."""

    dim_num: int
    codigo: str
    descricao: str
    ordem: str | None = None
    nivel: str | None = None

    @property
    def data(self) -> pd.Timestamp | NaTType:
        """This method returns the category's date, when it stands for a period (dimension 1)."""
        return parse_periodo(self.codigo, self.ordem)


@dataclass
class Dimensao:
    """This class is one dimension of an indicator and its categories."""

    num: int
    descricao: str
    categorias: list[Categoria]

    @property
    def codigos(self) -> list[str]:
        """This method returns the category codes, in the order they are stored."""
        return [c.codigo for c in self.categorias]

    def por_codigo(self) -> dict[str, Categoria]:
        """
        This method returns a code -> category map.

        Returns:
            dict[str, Categoria]: Cada categoria indexada pelo seu código.
        """
        return {c.codigo: c for c in self.categorias}

    def por_descricao(self) -> dict[str, Categoria]:
        """
        This method returns a description -> category map (useful to link the ``Dados`` label).

        Returns:
            dict[str, Categoria]: Cada categoria indexada pela sua descrição.
        """
        return {c.descricao: c for c in self.categorias}


@dataclass
class Metadados:
    """This class is the metadata of an INE indicator."""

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

    @property
    def unidade_valores(self) -> str | None:
        """
        This method returns the unit the values are given in, with INE's power of ten.

        O INE publica os valores divididos por uma potência de dez
        (``potencia10``): com ``unidade`` ``"Euro (€)"`` e ``potencia10``
        ``"6"``, os valores vêm em milhões de euros.

        Returns:
            str | None: ``unidade`` seguida da potência (``"Euro (€) x 10^6"``;
                só ``"10^6"`` sem unidade), ou ``unidade`` tal e qual se a
                potência faltar, for 0 ou não for um número inteiro.
        """
        try:
            potencia = int(str(self.potencia10).strip())
        except ValueError:
            return self.unidade
        if potencia == 0:
            return self.unidade
        return f"{self.unidade} x 10^{potencia}" if self.unidade else f"10^{potencia}"

    def dimensao(self, num: int) -> Dimensao | None:
        """
        This method returns the dimension with the given number.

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
        """This method returns the time dimension (number 1), by INE's convention."""
        return self.dimensao(1)
