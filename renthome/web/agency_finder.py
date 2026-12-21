"""Dónde encontrar webs de inmobiliarias reales de una ciudad o zona.

- OpenStreetMap: negocios registrados como inmobiliaria (`office`/`shop` = `estate_agent`) con su web.
- Geoapify Places (con clave, gratis sin tarjeta): negocios con categoría `office.estate_agent` dentro
  de la zona. La búsqueda no trae la web: hace falta pedir el detalle de cada lugar encontrado.
  Un contador diario en la base de datos impide pasar del cupo gratuito (3.000 créditos al día).
- Google Places (Text Search, con clave): negocios de Google Maps; solo se pide su web (`websiteUri`).
  Un contador mensual en la base de datos impide pasar del cupo gratuito (1.000 consultas al mes).
- Brave Search (API oficial, con clave): resultados web de búsquedas como «inmobiliaria X alquiler anual».

Las sugerencias del modelo de IA se descartaron como fuente: en la prueba real inventaba dominios.
Lo encontrado aquí solo son candidatas; cada web se analiza y prueba antes de proponerla.
"""
from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

import requests

from ..netguard import normalise_site
from . import catalog
from .area_sources import AREA_BOUNDS, AreaSources, SourceError
from .discovery import is_portal, site_key
from .models import AppState

log = logging.getLogger("renthome.discovery")

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_RESULTS_PER_QUERY = 20
GOOGLE_URL = "https://places.googleapis.com/v1/places:searchText"
GOOGLE_FREE_MONTHLY = 1000       # cupo gratuito del SKU «Text Search Enterprise» (incluye websiteUri)
GOOGLE_DEFAULT_MONTHLY = 900     # margen bajo el cupo por si la clave se usa en otra parte
GOOGLE_RESULTS_PER_QUERY = 20
GEOAPIFY_PLACES_URL = "https://api.geoapify.com/v2/places"
GEOAPIFY_DETAILS_URL = "https://api.geoapify.com/v2/place-details"
GEOAPIFY_CATEGORY = "office.estate_agent"
GEOAPIFY_FREE_DAILY = 3000       # cupo gratuito diario, sin tarjeta
GEOAPIFY_DEFAULT_DAILY = 2500    # margen bajo el cupo por si la clave se usa en otra parte
GEOAPIFY_RESULTS_PER_QUERY = 20  # hasta 20 lugares cuesta 1 crédito; cada detalle pedido cuesta 1 más
TOWN_RADIUS_M = 6000
AROUND_WIDE_M = 50_000           # si a 25 km no hay ninguna, se amplía
AROUND_RADIUS_M = 25_000         # desde la ficha de un municipio: los pueblos pequeños dependen de la cabecera de comarca
WEBSITE_TAGS = ("website", "contact:website", "url")


@dataclass(frozen=True)
class FoundSites:
    sites: list[str]      # «https://dominio», sin repetir, primero las de OpenStreetMap
    osm: int              # cuántas vinieron de OpenStreetMap
    web: int              # cuántas nuevas aportó la búsqueda web
    notes: str = ""       # avisos legibles (fuente sin configurar o que falló)


class BraveSearch:
    """API web de Brave Search. https://api.search.brave.com (clave en RENTHOME_BRAVE_API_KEY)."""

    def __init__(self, key: str, http=None) -> None:
        self.key, self.http = key, http or requests.Session()

    @classmethod
    def from_env(cls) -> "BraveSearch | None":
        key = os.environ.get("RENTHOME_BRAVE_API_KEY", "").strip()
        return cls(key) if key else None

    def search(self, query: str) -> list[str]:
        try:
            response = self.http.get(BRAVE_URL, timeout=20, params={
                "q": query, "country": "ES", "search_lang": "es", "count": BRAVE_RESULTS_PER_QUERY,
                "safesearch": "moderate"}, headers={"X-Subscription-Token": self.key, "Accept": "application/json"})
        except requests.RequestException as exc:
            raise SourceError(f"Brave: {exc.__class__.__name__}") from exc
        if response.status_code != 200:
            raise SourceError(f"Brave: HTTP {response.status_code}")
        try:
            results = (response.json().get("web") or {}).get("results") or []
        except ValueError as exc:
            raise SourceError("Brave: respuesta no válida") from exc
        return [str(item.get("url") or "") for item in results if isinstance(item, dict)]


def _this_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


class PeriodBudget:
    """Cuántas consultas de pago se han hecho en el periodo actual; se niega a pasar de `limit`.

    `period` da la clave del periodo (mes para Google, día para Geoapify).
    """

    def __init__(self, factory, name: str, limit: int, period: Callable[[], str] = _this_month) -> None:
        self.factory, self.name, self.limit, self.period = factory, name, limit, period
        self._lock = threading.Lock()

    def _key(self) -> str:
        return f"{self.name}:{self.period()}"

    def used(self) -> int:
        with self.factory() as db:
            state = db.get(AppState, self._key())
            return int(state.value) if state and state.value.isdigit() else 0

    def take(self) -> bool:
        with self._lock, self.factory() as db:
            key = self._key()
            state = db.get(AppState, key)
            used = int(state.value) if state and state.value.isdigit() else 0
            if used >= self.limit:
                return False
            if state is None:
                state = AppState(key=key)
                db.add(state)
            state.value = str(used + 1)
            db.commit()
            return True


class GooglePlaces:
    """Text Search (New) de Google Places. Clave en RENTHOME_GOOGLE_PLACES_KEY.

    Solo se pide `websiteUri`: no se guarda nada de Google, la web se analiza después por su cuenta.
    """

    def __init__(self, key: str, budget, http=None) -> None:
        self.key, self.budget, self.http = key, budget, http or requests.Session()

    @classmethod
    def from_env(cls, factory) -> "GooglePlaces | None":
        key = os.environ.get("RENTHOME_GOOGLE_PLACES_KEY", "").strip()
        if not key:
            return None
        try:
            limit = int(os.environ.get("RENTHOME_GOOGLE_PLACES_MONTHLY", "") or GOOGLE_DEFAULT_MONTHLY)
        except ValueError:
            limit = GOOGLE_DEFAULT_MONTHLY
        limit = max(0, min(limit, GOOGLE_FREE_MONTHLY))
        return cls(key, PeriodBudget(factory, "gplaces", limit))

    def search(self, query: str, area: str) -> list[str]:
        if not self.budget.take():
            raise SourceError("Google Places: cupo gratuito del mes agotado")
        west, south, east, north = AREA_BOUNDS[area]
        body = {"textQuery": query, "languageCode": "es", "regionCode": "ES", "pageSize": GOOGLE_RESULTS_PER_QUERY,
                "locationRestriction": {"rectangle": {"low": {"latitude": south, "longitude": west},
                                                      "high": {"latitude": north, "longitude": east}}}}
        try:
            response = self.http.post(GOOGLE_URL, json=body, timeout=20, headers={
                "X-Goog-Api-Key": self.key, "X-Goog-FieldMask": "places.websiteUri"})
        except requests.RequestException as exc:
            raise SourceError(f"Google Places: {exc.__class__.__name__}") from exc
        if response.status_code != 200:
            raise SourceError(f"Google Places: HTTP {response.status_code}")
        try:
            places = response.json().get("places") or []
        except ValueError as exc:
            raise SourceError("Google Places: respuesta no válida") from exc
        return [str(p["websiteUri"]) for p in places if isinstance(p, dict) and p.get("websiteUri")]


class GeoapifyPlaces:
    """Places + Place Details de Geoapify. Clave en RENTHOME_GEOAPIFY_KEY.

    La búsqueda por categoría (`office.estate_agent`) no trae la web del negocio: hace falta pedir
    el detalle de cada lugar encontrado (una llamada más por lugar) para conseguir `website`. Cada
    llamada, sea de búsqueda o de detalle, gasta un crédito del cupo gratuito diario.
    """

    def __init__(self, key: str, budget, http=None) -> None:
        self.key, self.budget, self.http = key, budget, http or requests.Session()

    @classmethod
    def from_env(cls, factory) -> "GeoapifyPlaces | None":
        key = os.environ.get("RENTHOME_GEOAPIFY_KEY", "").strip()
        if not key:
            return None
        try:
            limit = int(os.environ.get("RENTHOME_GEOAPIFY_DAILY", "") or GEOAPIFY_DEFAULT_DAILY)
        except ValueError:
            limit = GEOAPIFY_DEFAULT_DAILY
        limit = max(0, min(limit, GEOAPIFY_FREE_DAILY))
        return cls(key, PeriodBudget(factory, "geoapify", limit, _today))

    def _request(self, url: str, params: dict) -> dict:
        if not self.budget.take():
            raise SourceError("Geoapify: cupo gratuito del día agotado")
        try:
            response = self.http.get(url, params={**params, "apiKey": self.key}, timeout=20)
        except requests.RequestException as exc:
            raise SourceError(f"Geoapify: {exc.__class__.__name__}") from exc
        if response.status_code != 200:
            raise SourceError(f"Geoapify: HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError("Geoapify: respuesta no válida") from exc

    def search(self, area: str, center: tuple[float, float] | None = None, radius: int = AROUND_RADIUS_M) -> list[str]:
        if center is not None:      # alrededor de un punto, primero lo más cercano
            lat, lon = center
            where = {"filter": f"circle:{lon:.5f},{lat:.5f},{radius}", "bias": f"proximity:{lon:.5f},{lat:.5f}"}
        else:
            west, south, east, north = AREA_BOUNDS[area]
            where = {"filter": f"rect:{west},{south},{east},{north}"}
        payload = self._request(GEOAPIFY_PLACES_URL, {
            "categories": GEOAPIFY_CATEGORY, **where, "limit": GEOAPIFY_RESULTS_PER_QUERY})
        place_ids: list[str] = []
        for feature in payload.get("features") or []:
            place_id = (feature.get("properties") or {}).get("place_id") if isinstance(feature, dict) else None
            if place_id:
                place_ids.append(str(place_id))
        sites: list[str] = []
        for place_id in place_ids:
            try:
                details = self._request(GEOAPIFY_DETAILS_URL, {"id": place_id})
            except SourceError as exc:
                if "agotado" in str(exc):
                    break
                log.warning("Geoapify (detalle): %s", exc)
                continue
            features = details.get("features") or []
            website = (features[0].get("properties") or {}).get("website") if features else None
            if website:
                sites.append(str(website))
        return sites


def _google_query(area: str, town: str) -> str:
    region = catalog.AREAS.get(area, area)
    return f"inmobiliaria en {town}, {region}" if town else f"inmobiliaria alquiler {region}"


def _queries(area: str, town: str) -> list[str]:
    region = catalog.AREAS.get(area, area)
    place = town or region
    return [f"inmobiliaria {place} alquiler anual", f"inmobiliaria {place} {region} alquiler larga duración"]


def _osm_query(area: str, center: tuple[float, float] | None, radius: int = TOWN_RADIUS_M) -> str:
    if center is not None:
        scope = f"(around:{radius},{center[0]:.5f},{center[1]:.5f})"
    else:
        west, south, east, north = AREA_BOUNDS[area]
        scope = f"({south},{west},{north},{east})"
    return f'[out:json][timeout:60];(nwr["office"="estate_agent"]{scope};nwr["shop"="estate_agent"]{scope};);out tags 300;'


class AgencyFinder:
    def __init__(self, sources: AreaSources | None = None, brave: BraveSearch | None = None,
                 google: GooglePlaces | None = None, geoapify: GeoapifyPlaces | None = None) -> None:
        self.sources = sources or AreaSources()
        self.brave, self.google, self.geoapify = brave, google, geoapify

    @classmethod
    def from_env(cls, factory=None) -> "AgencyFinder":
        return cls(AreaSources(), BraveSearch.from_env(), GooglePlaces.from_env(factory),
                   GeoapifyPlaces.from_env(factory))

    @property
    def web_search_ready(self) -> bool:
        return self.google is not None or self.geoapify is not None or self.brave is not None

    @property
    def web_sources(self) -> str:
        """Nombre legible de las fuentes web activas («Geoapify, Google Maps y Brave Search»)."""
        names = [n for n, s in (("Geoapify", self.geoapify), ("Google Maps", self.google),
                                 ("Brave Search", self.brave)) if s is not None]
        return " y ".join(names) if len(names) <= 2 else ", ".join(names[:-1]) + " y " + names[-1]

    def _osm(self, area: str, town: str, notes: list[str], point: tuple[float, float] | None = None,
             around: int = AROUND_RADIUS_M) -> list[str]:
        center, radius = point, around if point else TOWN_RADIUS_M
        if town and point is None:
            location = self.sources.geocode(town, area)
            if location is None:
                notes.append(f"{town} no se encontró en OpenStreetMap")
                return []
            center = (location.lat, location.lon)
        try:
            payload = self.sources.overpass(_osm_query(area, center, radius))
        except SourceError:
            notes.append("OpenStreetMap no respondió")
            return []
        return [next((t[k] for k in WEBSITE_TAGS if t.get(k)), "")
                for t in ((e.get("tags") or {}) for e in payload.get("elements") or [])]

    def _web(self, area: str, town: str, notes: list[str], point: tuple[float, float] | None = None,
             around: int = AROUND_RADIUS_M) -> list[str]:
        if not self.web_search_ready:
            notes.append("búsqueda web desactivada (sin clave de Geoapify, Google Places ni Brave Search)")
            return []
        urls: list[str] = []
        if self.geoapify is not None:
            try:
                urls += self.geoapify.search(area, point, around)
            except SourceError as exc:
                log.warning("Geoapify: %s", exc)
                notes.append("cupo gratuito de Geoapify agotado hoy" if "agotado" in str(exc)
                             else "Geoapify no respondió")
        if self.google is not None:
            try:
                urls += self.google.search(_google_query(area, town), area)
            except SourceError as exc:
                log.warning("Google Places: %s", exc)
                notes.append("cupo gratuito de Google Maps agotado este mes" if "cupo" in str(exc)
                             else "Google Maps no respondió")
        if self.brave is None:
            return urls
        for query in _queries(area, town):
            try:
                urls += self.brave.search(query)
            except SourceError as exc:
                log.warning("Búsqueda web fallida: %s", exc)
                notes.append("la búsqueda web no respondió")
                break
        return urls

    def find(self, area: str, town: str, point: tuple[float, float] | None = None) -> FoundSites:
        """Webs de inmobiliarias de una ciudad (o de toda la zona si `town` está vacío). Con `point`
        (latitud, longitud del municipio) se busca en 25 km a la redonda, sin geocodificar el nombre."""
        notes: list[str] = []
        sites: dict[str, str] = {}
        counts = {"osm": 0, "web": 0}
        for around in ((AROUND_RADIUS_M, AROUND_WIDE_M) if point else (AROUND_RADIUS_M,)):
            for origin, raw_urls in (("osm", self._osm(area, town, notes, point, around)),
                                     ("web", self._web(area, town, notes, point, around))):
                for raw in raw_urls:
                    site = normalise_site(raw[:200]) if raw else None
                    if site is None or is_portal(site) or site_key(site) in sites:
                        continue
                    sites[site_key(site)] = site
                    counts[origin] += 1
            if sites:
                break
            if point and around != AROUND_WIDE_M:
                notes[:] = [f"nada a {AROUND_RADIUS_M // 1000} km: ampliado a {AROUND_WIDE_M // 1000} km"]
        return FoundSites(sites=list(sites.values()), osm=counts["osm"], web=counts["web"], notes="; ".join(notes))
