"""Todos los boletines que se leen. Cada grupo de adaptadores vive en su módulo;
aquí solo se juntan (así `opportunity_sources` no depende de cuántos módulos haya)."""
from __future__ import annotations

from . import (
    bulletins_andalucia,
    bulletins_cataluna_canarias,
    bulletins_norte,
    bulletins_uniprovinciales,
    bulletins_valencia,
)
from .bulletins import BULLETINS as _CORE
from .bulletins import Bulletin

BULLETINS: tuple[Bulletin, ...] = (*_CORE, *bulletins_andalucia.BULLETINS, *bulletins_uniprovinciales.BULLETINS,
                                   *bulletins_norte.BULLETINS, *bulletins_valencia.BULLETINS,
                                   *bulletins_cataluna_canarias.BULLETINS)
