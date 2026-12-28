"""Buscador de municipios: lee los filtros de la URL, los hace coherentes entre sí y ordena y pagina.

La provincia manda sobre la comunidad: si llegan las dos y no casan (Aragón + Barcelona), se
corrige la comunidad, para que el formulario muestre siempre lo que de verdad se está filtrando.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from . import catalog, coverage, territory

PAGE_SIZE = 40
SORTS: dict[str, str] = {
    "actividad": "Más ofertas primero",
    "pequenos": "Más pequeños",
    "grandes": "Más grandes",
    "nombre": "Nombre (A-Z)",
}
DEFAULT_SORT = "actividad"
MIN_QUERY = 2


@dataclass(frozen=True)
class TownQuery:
    region: str = ""
    province: str = ""
    text: str = ""
    max_population: int | None = None
    with_offers: bool = False
    sort: str = DEFAULT_SORT
    page: int = 1
    mobile: bool = False            # solo municipios con 4G o 5G
    mobile_default: bool = False    # la persona lo exige en su búsqueda: va marcado si no dice otra cosa
    mobile_asked: bool = False      # lo ha marcado en este buscador (no viene solo de su búsqueda)

    @property
    def searched(self) -> bool:
        return bool(self.region or self.province or self.text or self.max_population or self.with_offers
                    or self.mobile_asked)

    @property
    def text_too_short(self) -> bool:
        return 0 < len(self.text.strip()) < MIN_QUERY

    def provinces(self) -> set[str] | None:
        if self.province:
            return {self.province}
        if self.region:
            return {code for code, (_k, _n, region) in territory.PROVINCES.items() if region == self.region}
        return None

    def params(self, **changes) -> dict[str, str]:
        """Parámetros de URL de esta búsqueda con algún cambio (quitar un filtro, otra página)."""
        query = replace(self, **changes)
        values = {"q": query.text, "comunidad": query.region, "provincia": query.province,
                  "habitantes": str(query.max_population or ""), "con_oferta": "1" if query.with_offers else "",
                  "cobertura": "1" if query.mobile and (query.mobile_asked or not query.mobile_default)
                  else ("0" if query.mobile_default and not query.mobile else ""),
                  "orden": query.sort if query.sort != DEFAULT_SORT else "",
                  "pagina": str(query.page) if query.page > 1 else ""}
        return {key: value for key, value in values.items() if value}


def _clean(params: Mapping[str, str], name: str, limit: int) -> str:
    return " ".join(str(params.get(name) or "").split())[:limit]


def read(params: Mapping[str, str], mobile_default: bool = False) -> TownQuery:
    """`mobile_default`: la persona exige 4G o 5G; el filtro va puesto salvo que lo quite (cobertura=0)."""
    asked = _clean(params, "cobertura", 1)
    region, province = _clean(params, "comunidad", 40), _clean(params, "provincia", 4)
    region = region if region in catalog.REGIONS else ""
    province = province if province in territory.PROVINCES else ""
    if province:
        region = territory.PROVINCES[province][2]
    limit = _clean(params, "habitantes", 8)
    sort = _clean(params, "orden", 20)
    page = _clean(params, "pagina", 5)
    return TownQuery(
        region=region, province=province, text=_clean(params, "q", 80),
        max_population=int(limit) if limit and limit in catalog.POPULATION_LIMITS else None,
        with_offers=params.get("con_oferta") == "1",
        mobile=asked == "1" or (mobile_default and asked != "0"), mobile_default=mobile_default,
        mobile_asked=asked == "1",
        sort=sort if sort in SORTS else DEFAULT_SORT,
        page=max(1, int(page)) if page.isdigit() else 1,
    )


@dataclass(frozen=True)
class TownRow:
    town: territory.Municipality
    listings: int
    programs: int
    nearby: int = 0       # pisos en otros municipios a menos de 25 km

    @property
    def coverage(self) -> coverage.Coverage | None:
        return coverage.get(self.town.code)

    @property
    def offers(self) -> int:
        return self.listings + self.programs


_SORT_KEYS = {
    "actividad": lambda r: (-r.offers, -r.town.population, r.town.name),
    "pequenos": lambda r: (r.town.population, r.town.name),
    "grandes": lambda r: (-r.town.population, r.town.name),
}


def find(query: TownQuery, listing_counts: Mapping[str, int], program_counts: Mapping[str, int]) -> list[TownRow]:
    """Todos los municipios que cumplen los filtros, ya ordenados."""
    if not query.searched or query.text_too_short:
        return []
    provinces = query.provinces()
    candidates = (territory.search(query.text, None, provinces) if query.text
                  else [t for t in territory.municipalities().values() if provinces is None or t.province in provinces])
    rows = []
    for town in candidates:
        if query.max_population and town.population >= query.max_population:
            continue
        if query.mobile and not coverage.mobile_ok(town.code):
            continue
        row = TownRow(town, listing_counts.get(town.code, 0), program_counts.get(town.code, 0))
        if query.with_offers and not row.offers:
            continue
        rows.append(row)
    if query.text and query.sort == DEFAULT_SORT:
        return rows                        # el buscador ya pone primero el nombre exacto
    if query.sort == "nombre":
        return sorted(rows, key=lambda r: territory.norm(r.town.name))
    return sorted(rows, key=_SORT_KEYS[query.sort])


def town_province(query: TownQuery) -> str:
    """Provincia cuyos municipios se ofrecen en el desplegable: la elegida o la única de la comunidad."""
    provinces = query.provinces() or set()
    return next(iter(provinces)) if len(provinces) == 1 else ""


def town_options(query: TownQuery, listing_counts: Mapping[str, int],
                 program_counts: Mapping[str, int]) -> list[TownRow]:
    """Municipios del desplegable: los de la provincia que cumplen los filtros (tamaño, 4G o 5G, con
    ofertas), por orden alfabético. Vacío mientras no haya una sola provincia."""
    province = town_province(query)
    if not province:
        return []
    return find(replace(query, province=province, text="", sort="nombre"), listing_counts, program_counts)


def page(rows: list[TownRow], number: int) -> tuple[list[TownRow], int, int]:
    """(filas de la página, página corregida, número de páginas)."""
    pages = max(1, -(-len(rows) // PAGE_SIZE))
    number = min(number, pages)
    start = (number - 1) * PAGE_SIZE
    return rows[start:start + PAGE_SIZE], number, pages


def summary(query: TownQuery) -> list[tuple[str, dict[str, str]]]:
    """Filtros activos como («texto», parámetros sin ese filtro), para poder quitarlos uno a uno."""
    chips = []
    if query.text:
        chips.append((f"«{query.text}»", query.params(text="", page=1)))
    if query.province:
        chips.append((province_label(query.province), query.params(province="", page=1)))
    elif query.region:
        chips.append((catalog.REGIONS[query.region], query.params(region="", page=1)))
    if query.max_population:
        chips.append((catalog.POPULATION_LIMITS[str(query.max_population)], query.params(max_population=None, page=1)))
    if query.with_offers:
        chips.append(("Con pisos u oportunidades", query.params(with_offers=False, page=1)))
    if query.mobile:
        chips.append(("Con 4G o 5G", query.params(mobile=False, mobile_asked=False, page=1)))
    return chips


def zone_areas(query: TownQuery) -> list[str]:
    """Zonas de búsqueda que cubren la provincia o la comunidad filtrada (vacío sin ninguna de las dos)."""
    if query.province:
        return [area for area in territory.area_options() if territory.province_of_area(area) == query.province]
    return territory.region_areas(query.region) if query.region else []


def zone_label(query: TownQuery) -> str:
    """«Teruel», «Aragón» o «tu selección» si solo hay filtros de nombre o tamaño."""
    if query.province:
        return province_label(query.province)
    return catalog.REGIONS[query.region] if query.region else "tu selección"


def province_label(code: str) -> str:
    return "Barcelona" if code == "08" else territory.PROVINCES[code][1]


def province_options() -> list[tuple[str, str, str]]:
    """[(código, nombre, comunidad)] por orden alfabético, para el desplegable dependiente."""
    rows = [(code, province_label(code), region) for code, (_k, _n, region) in territory.PROVINCES.items()]
    return sorted(rows, key=lambda r: territory.norm(r[1]))


def regions_with_activity(rows: list[TownRow]) -> list[tuple[str, str, int]]:
    """[(clave, nombre, municipios con algo)] de todas las comunidades, por orden alfabético."""
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.town.region] = counts.get(row.town.region, 0) + 1
    return [(key, name, counts.get(key, 0))
            for key, name in sorted(catalog.REGIONS.items(), key=lambda item: territory.norm(item[1]))]
