"""Buscar cerca de un punto: el GPS del móvil o un municipio elegido.

Las coordenadas de los municipios (su núcleo principal) salen de Wikidata (CC0, propiedad P625
de cada municipio con código INE P772) y están en `data/municipios_coordenadas.csv`. La distancia
a un piso es la del centro de su municipio: los anuncios no traen la dirección exacta.

Privacidad: la posición del usuario no se guarda. El navegador la redondea a dos decimales
(≈1 km) antes de enviarla y aquí se vuelve a redondear por si llega más precisa.
"""
from __future__ import annotations

import csv
import datetime as dt
import math
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, defer, joinedload

from . import catalog, coverage, programs, territory
from .matching import NEW_WINDOW_DAYS, Match, min_rent
from .models import Listing, Program, UserListing, utcnow, visible_listing

COORDS_FILE = Path(__file__).resolve().parent / "data" / "municipios_coordenadas.csv"
EARTH_KM = 6371.0
PRECISION = 2                       # decimales: ≈1 km, suficiente para buscar y sin señalar la casa
RADII = (5, 10, 25, 50, 100)        # km
DEFAULT_RADIUS = 25
# caja de España con Canarias, Ceuta y Melilla: fuera de ella no hay nada que buscar
LAT_RANGE, LON_RANGE = (27.4, 44.0), (-18.4, 4.6)
SORTS = {"distancia": "Más cerca", "precio": "Más baratos"}
MAX_TOWNS = 12


@lru_cache(maxsize=1)
def coordinates() -> dict[str, tuple[float, float]]:
    with COORDS_FILE.open(encoding="utf-8") as handle:
        return {row["ine"]: (float(row["lat"]), float(row["lon"])) for row in csv.DictReader(handle)}


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lat2 = math.radians(a[0]), math.radians(b[0])
    dlat, dlon = lat2 - lat1, math.radians(b[1] - a[1])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(h)))


def in_spain(point: tuple[float, float]) -> bool:
    return LAT_RANGE[0] <= point[0] <= LAT_RANGE[1] and LON_RANGE[0] <= point[1] <= LON_RANGE[1]


def nearest(point: tuple[float, float]) -> tuple[territory.Municipality, float] | None:
    best = min(((distance_km(point, xy), code) for code, xy in coordinates().items()), default=None)
    town = territory.get(best[1]) if best else None
    return (town, best[0]) if town else None


def within(point: tuple[float, float], radius: float) -> dict[str, float]:
    """{código INE: km} de los municipios a menos de `radius` km."""
    out = {}
    for code, xy in coordinates().items():
        # descarte rápido por latitud antes de la cuenta completa (1° de latitud ≈ 111 km)
        if abs(xy[0] - point[0]) * 111 > radius:
            continue
        km = distance_km(point, xy)
        if km <= radius:
            out[code] = km
    return out


# ---------- lo que llega en la URL ----------

@dataclass(frozen=True)
class NearQuery:
    point: tuple[float, float] | None = None
    origin: territory.Municipality | None = None    # municipio elegido en vez del GPS
    radius: int = DEFAULT_RADIUS
    property_type: str = ""
    max_price: int | None = None
    min_bedrooms: int = 0
    sort: str = "distancia"
    outside: bool = False                           # llegó una posición fuera de España
    mobile: bool = False                            # solo municipios con 4G o 5G
    mobile_default: bool = False                    # la persona lo exige en su búsqueda: va puesto salvo que lo quite

    def params(self, **changes) -> dict[str, str]:
        values = {"radio": str(self.radius), "tipo": self.property_type,
                  "precio": str(self.max_price or ""), "hab": str(self.min_bedrooms or ""),
                  "orden": self.sort if self.sort != "distancia" else "",
                  "cobertura": "" if self.mobile == self.mobile_default else ("1" if self.mobile else "0")}
        if self.origin is not None:
            values["desde"] = self.origin.code
        elif self.point is not None:
            values["lat"], values["lon"] = f"{self.point[0]:.{PRECISION}f}", f"{self.point[1]:.{PRECISION}f}"
        values.update({key: str(value) for key, value in changes.items()})
        return {key: value for key, value in values.items() if value}


def _number(params: Mapping[str, str], name: str) -> float | None:
    try:
        value = float(str(params.get(name) or "")[:20])
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _int(params: Mapping[str, str], name: str, low: int, high: int) -> int | None:
    value = _number(params, name)
    return int(value) if value is not None and low <= value <= high else None


def read(params: Mapping[str, str], mobile_default: bool = False) -> NearQuery:
    """`mobile_default`: la persona exige 4G o 5G; el filtro va puesto salvo que lo quite (cobertura=0)."""
    radius = _int(params, "radio", 1, 500)
    asked = str(params.get("cobertura") or "")[:1]
    options = {
        "radius": radius if radius in RADII else DEFAULT_RADIUS,
        "property_type": str(params.get("tipo") or "") if params.get("tipo") in catalog.PROPERTY_TYPES else "",
        "max_price": _int(params, "precio", 100, 100_000),
        "min_bedrooms": _int(params, "hab", 0, 10) or 0,
        "sort": str(params.get("orden")) if params.get("orden") in SORTS else "distancia",
        "mobile": asked == "1" or (mobile_default and asked != "0"),
        "mobile_default": mobile_default,
    }
    origin_text = " ".join(str(params.get("desde") or "").split())[:120]
    origin = territory.resolve(origin_text) if origin_text else None    # código INE o «Allepuz (Teruel)»
    if origin is not None and origin.code in coordinates():
        return NearQuery(point=coordinates()[origin.code], origin=origin, **options)
    lat, lon = _number(params, "lat"), _number(params, "lon")
    if lat is None or lon is None:
        return NearQuery(**options)
    point = (round(lat, PRECISION), round(lon, PRECISION))
    if not in_spain(point):
        return NearQuery(outside=True, **options)
    return NearQuery(point=point, **options)


# ---------- resultados ----------

@dataclass(frozen=True)
class NearTown:
    town: territory.Municipality
    km: float
    listings: int
    programs: int

    @property
    def coverage(self) -> coverage.Coverage | None:
        return coverage.get(self.town.code)

    @property
    def offers(self) -> int:
        return self.listings + self.programs


@dataclass(frozen=True)
class NearProgram:
    program: Program
    town: territory.Municipality
    km: float


@dataclass(frozen=True)
class NearResults:
    here: territory.Municipality
    here_km: float
    listings: list[Match]
    programs: list[NearProgram]
    towns: list[NearTown]
    towns_in_radius: int


def find(db: Session, query: NearQuery, user_id: int) -> NearResults | None:
    if query.point is None:
        return None
    found = nearest(query.point)
    if found is None:
        return None
    here, here_km = found
    distances = within(query.point, query.radius)
    if query.mobile:        # sin 4G ni 5G no se enseña ni el pueblo ni lo que hay en él
        distances = {code: km for code, km in distances.items() if coverage.mobile_ok(code)}
    listings = _listings(db, query, distances, user_id)
    near_programs = _programs(db, distances)
    listing_counts: dict[str, int] = {}
    for match in listings:
        listing_counts[match.listing.municipality] = listing_counts.get(match.listing.municipality, 0) + 1
    program_counts: dict[str, int] = {}
    for item in near_programs:
        program_counts[item.town.code] = program_counts.get(item.town.code, 0) + 1
    towns = [NearTown(t, km, listing_counts.get(code, 0), program_counts.get(code, 0))
             for code, km in distances.items() if (t := territory.get(code))]
    towns.sort(key=lambda r: (-min(r.offers, 1), r.km))
    return NearResults(here, here_km, listings, near_programs, towns[:MAX_TOWNS], len(towns))


def _listings(db: Session, query: NearQuery, distances: dict[str, float], user_id: int) -> list[Match]:
    if not distances:
        return []
    states = dict(db.execute(select(UserListing.listing_id, UserListing.state).where(UserListing.user_id == user_id)).all())
    hidden = {listing_id for listing_id, state in states.items() if state == "hidden"}
    sql = select(Listing).options(joinedload(Listing.agency), defer(Listing.text)).where(
        visible_listing(), Listing.municipality.in_(list(distances)))
    if query.max_price:
        sql = sql.where(or_(Listing.price.is_(None), Listing.price <= query.max_price))
    if query.property_type:
        sql = sql.where(Listing.property_type == query.property_type)
    if query.min_bedrooms:
        sql = sql.where(or_(Listing.bedrooms.is_(None), Listing.bedrooms >= query.min_bedrooms))
    since = utcnow() - dt.timedelta(days=NEW_WINDOW_DAYS)
    out = []
    for listing in db.scalars(sql):
        if listing.id in hidden or (listing.price is not None and listing.price < min_rent(listing)):
            continue
        km = distances[listing.municipality]
        out.append(Match(listing=listing, score=0, is_new=listing.first_seen > since, is_preferred=False,
                         state=states.get(listing.id, ""), highlights=(), town=territory.get(listing.municipality),
                         distance_km=km))
    if query.sort == "precio":
        return sorted(out, key=lambda m: (m.listing.price or 10**9, m.distance_km))
    return sorted(out, key=lambda m: (m.distance_km, m.listing.price or 10**9))


def _programs(db: Session, distances: dict[str, float]) -> list[NearProgram]:
    """Oportunidades de los ayuntamientos de alrededor (las provinciales y autonómicas, en /pueblos)."""
    if not distances:
        return []
    rows = db.scalars(select(Program).where(Program.municipality.in_(list(distances)),
                                            Program.status.in_(programs.VISIBLE_STATUS)))
    out = [NearProgram(p, t, distances[p.municipality]) for p in rows if (t := territory.get(p.municipality))]
    order = {"abierto": 0, "vigente": 1, "recurrente": 2, "no_verificado": 3}
    return sorted(out, key=lambda r: (order.get(r.program.status, 9), r.km))


# ---------- alrededor de un municipio ----------

AROUND_RADII = (25, 50)             # km: primero cerca; si no hay nada, se amplía
AROUND_LIMIT = 12


@dataclass(frozen=True)
class Around:
    radius: int
    total: int
    items: list[tuple[Listing, territory.Municipality, float]]   # anuncio, su municipio, km


def around_town(db: Session, town: territory.Municipality) -> Around | None:
    """Pisos de los municipios vecinos, del más cercano al más lejano. None si no hay coordenadas."""
    centre = coordinates().get(town.code)
    if centre is None:
        return None
    for radius in AROUND_RADII:
        distances = {code: km for code, km in within(centre, radius).items() if code != town.code}
        rows = db.scalars(select(Listing).options(joinedload(Listing.agency), defer(Listing.text)).where(
            visible_listing(), Listing.municipality.in_(list(distances)))).all() if distances else []
        if rows:
            rows.sort(key=lambda l: (distances[l.municipality], l.price or 10**9))
            items = [(l, t, distances[l.municipality]) for l in rows[:AROUND_LIMIT]
                     if (t := territory.get(l.municipality))]
            return Around(radius, len(rows), items)
    return Around(AROUND_RADII[-1], 0, [])


def counts_around(codes: list[str], listing_counts: Mapping[str, int], radius: int = AROUND_RADII[0]) -> dict[str, int]:
    """{código: pisos en otros municipios a menos de `radius` km}, para una página de la lista."""
    points = coordinates()
    sources = [(points[c], n, c) for c, n in listing_counts.items() if n and c in points]
    out = {}
    for code in codes:
        here = points.get(code)
        if here is None:
            continue
        total = sum(n for xy, n, other in sources
                    if other != code and abs(xy[0] - here[0]) * 111 <= radius and distance_km(here, xy) <= radius)
        if total:
            out[code] = total
    return out
