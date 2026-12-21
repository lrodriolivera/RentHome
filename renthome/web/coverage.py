"""Cobertura de internet de cada municipio: 4G, 5G y fibra hasta el hogar.

Datos del Informe de Cobertura de Banda Ancha de la Secretaría de Estado de Telecomunicaciones
(situación a 30 de junio de 2025): porcentaje de hogares del municipio con cada tecnología.
Fichero «Cobertura Banda Ancha España 2021-2025», hoja «Municipio_%hogar», publicado en
https://digital.gob.es/telecomunicaciones-infraestructuras-digitales/areas-interes/banda-ancha/informacion-cobertura
"""
from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / "data" / "municipios_cobertura.csv"
DATA_DATE = "junio de 2025"
MIN_MOBILE = 90          # % de hogares con 4G o 5G para dar el municipio por bien cubierto


@dataclass(frozen=True)
class Coverage:
    g4: int              # % de hogares con 4G
    g5: int              # % de hogares con 5G
    fibre: int           # % de hogares con fibra hasta el hogar (FTTH)

    @property
    def mobile(self) -> int:
        return max(self.g4, self.g5)

    @property
    def mobile_ok(self) -> bool:
        return self.mobile >= MIN_MOBILE

    @property
    def best(self) -> str:
        """«5G», «4G» o «» según la mejor red que llega a casi todos los hogares."""
        if self.g5 >= MIN_MOBILE:
            return "5G"
        return "4G" if self.g4 >= MIN_MOBILE else ""


def _percent(value: str) -> int:
    return int(value) if value.strip().isdigit() else 0


@lru_cache(maxsize=1)
def table() -> dict[str, Coverage]:
    with DATA_FILE.open(encoding="utf-8") as handle:
        return {row["ine"]: Coverage(_percent(row["g4"]), _percent(row["g5"]), _percent(row["fibra"]))
                for row in csv.DictReader(handle)}


def get(code: str | None) -> Coverage | None:
    return table().get(code or "")


def mobile_ok(code: str | None) -> bool:
    """True si casi todos los hogares del municipio tienen 4G o 5G. Sin dato, False."""
    found = get(code)
    return found is not None and found.mobile_ok
