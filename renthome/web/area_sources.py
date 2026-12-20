"""Datos públicos de la zona de un piso: OpenStreetMap (Nominatim y Overpass), Wikipedia y Commons.

Solo se envía el nombre del lugar o sus coordenadas, nunca datos de usuarios. Todas las fuentes
permiten consultas automáticas con un User-Agent que identifique la aplicación y un uso moderado
(los informes se guardan y se reutilizan).
"""
from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass

import requests
from bs4 import BeautifulSoup

from ..parse import norm
from . import territory

log = logging.getLogger("renthome.area")

USER_AGENT = "RentHome/1.0 (buscador personal de alquiler de larga duración; uso no comercial)"
TIMEOUT_SECONDS = 25
OVERPASS_TIMEOUT_SECONDS = 70
OVERPASS_ROUNDS = 2                  # los servidores públicos se saturan a ratos: una segunda vuelta
OVERPASS_RETRY_PAUSE_SECONDS = 20
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_URLS = (
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)
WIKIPEDIA_API = "https://es.wikipedia.org/w/api.php"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"
SAFE_IMAGE_PREFIXES = ("https://upload.wikimedia.org/", "https://thumb.wikimedia.org/")
SAFE_PAGE_PREFIXES = ("https://commons.wikimedia.org/", "https://es.wikipedia.org/")

# (oeste, sur, este, norte) de cada zona: la búsqueda no puede caer fuera
AREA_BOUNDS: dict[str, tuple[float, float, float, float]] = {
    "ibiza": (1.15, 38.80, 1.65, 39.13),
    "formentera": (1.37, 38.63, 1.60, 38.77),
    "mallorca": (2.30, 39.25, 3.50, 39.97),
    "menorca": (3.78, 39.79, 4.33, 40.10),
    "barcelona": (2.05, 41.31, 2.23, 41.47),
    "barcelona_area": (1.70, 41.20, 2.50, 41.75),
    # provincias (caja de OpenStreetMap/Nominatim, consultada en diciembre de 2026)
    "araba": (-3.287, 42.471, -2.233, 43.217),  # Araba / Álava, Euskadi, España
    "albacete": (-2.882, 38.022, -0.916, 39.423),  # Albacete, Castilla-La Mancha, España
    "alicante": (-1.094, 37.844, 0.234, 38.887),  # Alacant / Alicante, Comunitat Valenciana, España
    "almeria": (-3.140, 35.938, -1.630, 37.917),  # Almería, Andalucía, España
    "avila": (-5.738, 40.082, -4.160, 41.164),  # Ávila, Castilla y León, España
    "badajoz": (-7.336, 37.941, -4.648, 39.451),  # Badajoz, Extremadura, España
    "barcelona_prov": (1.360, 41.193, 2.778, 42.323),  # Barcelona, Catalunya, España
    "burgos": (-4.335, 41.451, -2.518, 43.199),  # Burgos, Castilla y León, España
    "caceres": (-7.542, 39.032, -4.953, 40.487),  # Cáceres, Extremadura, España
    "cadiz": (-6.444, 36.000, -5.087, 37.052),  # Cádiz, Andalucía, España
    "castellon": (-0.846, 39.715, 0.690, 40.789),  # Castelló / Castellón, Comunitat Valenciana, España
    "ciudad_real": (-5.047, 38.343, -2.636, 39.577),  # Ciudad Real, Castilla-La Mancha, España
    "cordoba": (-5.586, 37.184, -4.001, 38.729),  # Córdoba, Andalucía, España
    "a_coruna": (-9.302, 42.463, -7.662, 43.790),  # A Coruña, Galicia, España
    "cuenca": (-3.170, 39.227, -1.142, 40.659),  # Cuenca, Castilla-La Mancha, España
    "girona": (1.724, 41.650, 3.322, 42.496),  # Girona, Catalunya, España
    "granada": (-4.328, 36.694, -2.208, 38.084),  # Granada, Andalucía, España
    "guadalajara": (-3.541, 40.152, -1.536, 41.328),  # Guadalajara, Castilla-La Mancha, España
    "gipuzkoa": (-2.603, 42.895, -1.729, 43.396),  # Gipuzkoa, Euskadi, España
    "huelva": (-7.523, 36.796, -6.122, 38.208),  # Huelva, Andalucía, España
    "huesca": (-0.934, 41.348, 0.771, 42.924),  # Huesca, Aragón, España
    "jaen": (-4.288, 37.378, -2.434, 38.533),  # Jaén, Andalucía, España
    "leon": (-7.077, 42.029, -4.732, 43.238),  # León, Castilla y León, España
    "lleida": (0.320, 41.274, 1.855, 42.861),  # Lleida, Catalunya, España
    "la_rioja": (-3.134, 41.919, -1.679, 42.644),  # La Rioja, España
    "lugo": (-8.000, 42.326, -6.814, 43.762),  # Lugo, Galicia, España
    "madrid": (-4.579, 39.885, -3.053, 41.166),  # Comunidad de Madrid, España
    "malaga": (-5.612, 36.310, -3.766, 37.282),  # Málaga, Andalucía, España
    "murcia": (-2.344, 37.374, -0.648, 38.755),  # Región de Murcia, España
    "navarra": (-2.500, 41.910, -0.723, 43.315),  # Navarra, Navarra / Nafarroa, España
    "ourense": (-8.366, 41.807, -6.734, 42.579),  # Ourense, Galicia, España
    "asturias": (-7.183, 42.883, -4.511, 43.667),  # Asturias / Asturies, España
    "palencia": (-5.032, 41.758, -3.890, 43.061),  # Palencia, Castilla y León, España
    "las_palmas": (-15.835, 27.735, -13.332, 29.416),  # Las Palmas, Canarias, España
    "pontevedra": (-8.950, 41.864, -7.861, 42.860),  # Pontevedra, Galicia, España
    "salamanca": (-6.932, 40.239, -5.090, 41.294),  # Salamanca, Castilla y León, España
    "santa_cruz_tenerife": (-18.161, 27.638, -16.119, 28.858),  # Santa Cruz de Tenerife, Canarias, España
    "cantabria": (-4.852, 42.758, -3.150, 43.514),  # Cantabria, España
    "segovia": (-4.725, 40.633, -3.207, 41.586),  # Segovia, Castilla y León, España
    "sevilla": (-6.539, 36.842, -4.653, 38.197),  # Sevilla, Andalucía, España
    "soria": (-3.550, 41.057, -1.775, 42.147),  # Soria, Castilla y León, España
    "tarragona": (0.159, 40.523, 1.653, 41.583),  # Tarragona, Catalunya, España
    "teruel": (-1.806, 39.847, 0.294, 41.354),  # Teruel, Aragón, España
    "toledo": (-5.406, 39.258, -2.908, 40.318),  # Toledo, Castilla-La Mancha, España
    "valencia": (-1.529, 38.687, -0.025, 40.212),  # València / Valencia, Comunitat Valenciana, España
    "valladolid": (-5.521, 41.094, -3.980, 42.312),  # Valladolid, Castilla y León, España
    "bizkaia": (-3.451, 42.982, -2.413, 43.457),  # Bizkaia, Euskadi, España
    "zamora": (-7.034, 41.117, -5.229, 42.254),  # Zamora, Castilla y León, España
    "zaragoza": (-2.174, 40.936, 0.386, 42.744),  # Zaragoza, Aragón, España
    "ceuta": (-5.423, 35.871, -5.278, 35.918),  # Ceuta, Plazas de Soberanía, España
    "melilla": (-2.970, 35.266, -2.923, 35.320),  # Melilla, 52001, España
}
AREA_REGION = {"ibiza": "Illes Balears", "formentera": "Illes Balears", "mallorca": "Illes Balears",
               "menorca": "Illes Balears", "barcelona": "Barcelona", "barcelona_area": "Barcelona",
               **{key: name for key, name, _region in territory.PROVINCES.values()}}
AREA_REGION["barcelona_prov"] = "Barcelona"
# radio de búsqueda de servicios: en ciudad todo está más cerca
RADIUS_M = {"barcelona": 700, "barcelona_area": 1000}
DEFAULT_RADIUS_M = 1500
BEACH_RADIUS_M = 3000
NEAREST_PER_CATEGORY = 3
MAX_PHOTOS = 6
_NOT_A_PHOTO = re.compile(r"\b(mapa?|map|plano|logo|escudo|coat of arms|flag|bandera|locator|situaci[oó]n)\b|\.svg$",
                          re.I)

# clave → (etiqueta, nombre para un elemento sin nombre)
CATEGORIES: dict[str, tuple[str, str]] = {
    "super": ("Supermercados", "Supermercado"),
    "farmacia": ("Farmacias", "Farmacia"),
    "salud": ("Centros de salud y clínicas", "Centro de salud"),
    "educacion": ("Colegios y guarderías", "Colegio"),
    "bus": ("Paradas de autobús", "Parada de autobús"),
    "tren": ("Tren, metro y tranvía", "Estación"),
    "ferri": ("Barco y ferri", "Embarcadero"),
    "restaurantes": ("Restaurantes, cafés y bares", "Restaurante"),
    "ocio": ("Ocio y cultura", "Ocio"),
    "deporte": ("Deporte", "Instalación deportiva"),
    "parques": ("Parques", "Parque"),
    "playas": ("Playas", "Playa"),
}
_RULES: tuple[tuple[str, str, frozenset[str]], ...] = (
    ("super", "shop", frozenset({"supermarket", "convenience"})),
    ("farmacia", "amenity", frozenset({"pharmacy"})),
    ("salud", "amenity", frozenset({"clinic", "doctors", "hospital"})),
    ("salud", "healthcare", frozenset({"centre", "clinic", "hospital"})),
    ("educacion", "amenity", frozenset({"school", "kindergarten"})),
    ("bus", "highway", frozenset({"bus_stop"})),
    ("tren", "railway", frozenset({"station", "halt", "tram_stop"})),
    ("ferri", "amenity", frozenset({"ferry_terminal"})),
    ("restaurantes", "amenity", frozenset({"restaurant", "cafe", "bar"})),
    ("ocio", "amenity", frozenset({"cinema", "theatre", "library", "arts_centre"})),
    ("deporte", "leisure", frozenset({"sports_centre", "fitness_centre"})),
    ("parques", "leisure", frozenset({"park"})),
    ("playas", "natural", frozenset({"beach"})),
)


class SourceError(Exception):
    """Una fuente externa no respondió como se esperaba."""


@dataclass(frozen=True)
class Location:
    lat: float
    lon: float
    label: str


def classify(tags: dict) -> str | None:
    for category, key, values in _RULES:
        if tags.get(key) in values:
            return category
    return None


def distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> int:
    """Distancia en línea recta (haversine), en metros."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * 6_371_000 * math.asin(math.sqrt(a)))


def _coords(element: dict) -> tuple[float, float] | None:
    point = element if "lat" in element else element.get("center") or {}
    try:
        return float(point["lat"]), float(point["lon"])
    except (KeyError, TypeError, ValueError):
        return None


def summarise_pois(elements: list[dict], lat: float, lon: float) -> dict[str, dict]:
    """Por categoría: cuántos hay y los más cercanos (nombre y distancia)."""
    found: dict[str, list[dict]] = {key: [] for key in CATEGORIES}
    for element in elements:
        tags = element.get("tags") or {}
        category, point = classify(tags), _coords(element)
        if category is None or point is None:
            continue
        name = " ".join(str(tags.get("name") or "").split())[:80] or CATEGORIES[category][1]
        found[category].append({"name": name, "distance_m": distance_m(lat, lon, *point)})
    summary = {}
    for category, items in found.items():
        items.sort(key=lambda item: item["distance_m"])
        summary[category] = {"label": CATEGORIES[category][0], "count": len(items),
                             "nearest": items[:NEAREST_PER_CATEGORY]}
    return summary


def overpass_query(lat: float, lon: float, radius: int) -> str:
    around = f"(around:{radius},{lat:.5f},{lon:.5f})"
    beach = f"(around:{BEACH_RADIUS_M},{lat:.5f},{lon:.5f})"
    selectors = [
        f'nwr["shop"~"^(supermarket|convenience)$"]{around};', f'nwr["amenity"="pharmacy"]{around};',
        f'nwr["amenity"~"^(clinic|doctors|hospital)$"]{around};', f'nwr["healthcare"~"^(centre|clinic|hospital)$"]{around};',
        f'nwr["amenity"~"^(school|kindergarten)$"]{around};', f'node["highway"="bus_stop"]{around};',
        f'nwr["railway"~"^(station|halt|tram_stop)$"]{around};', f'nwr["amenity"="ferry_terminal"]{beach};',
        f'nwr["amenity"~"^(restaurant|cafe|bar)$"]{around};',
        f'nwr["amenity"~"^(cinema|theatre|library|arts_centre)$"]{around};',
        f'nwr["leisure"~"^(sports_centre|fitness_centre|park)$"]{around};',
        f'nwr["natural"="beach"]{beach};',
    ]
    return f"[out:json][timeout:60];({''.join(selectors)});out center tags 400;"


# Lo imprescindible del día a día: si no está en el pueblo, se busca en la comarca.
ESSENTIALS = ("super", "farmacia", "salud", "educacion", "tren")
FURTHER_RADII_M = (10_000, 30_000)
_ESSENTIAL_SELECTORS = {
    "super": ('nwr["shop"="supermarket"]',),
    "farmacia": ('nwr["amenity"="pharmacy"]',),
    "salud": ('nwr["amenity"~"^(clinic|doctors|hospital)$"]', 'nwr["healthcare"~"^(centre|clinic|hospital)$"]'),
    "educacion": ('nwr["amenity"~"^(school|kindergarten)$"]',),
    "tren": ('nwr["railway"~"^(station|halt)$"]',),
}


def further_query(lat: float, lon: float, radius: int, categories: list[str]) -> str:
    around = f"(around:{radius},{lat:.5f},{lon:.5f})"
    selectors = "".join(f"{selector}{around};" for key in categories for selector in _ESSENTIAL_SELECTORS[key])
    return f"[out:json][timeout:60];({selectors});out center tags 1000;"


def _series(title: str) -> str:
    """Nombre de un archivo sin números, extensión ni sufijos: «Puerto 1.jpg» y «Puerto 2.jpg» son la misma serie."""
    base = norm(title.removeprefix("File:").rsplit(".", 1)[0])
    return re.sub(r"[\d\W_]+", " ", base).strip()[:24]


def _clean_html(value: str, limit: int) -> str:
    return " ".join(BeautifulSoup(value or "", "lxml").get_text(" ", strip=True).split())[:limit]


class AreaSources:
    """Consultas a las fuentes públicas. `http` es un objeto con get/post al estilo de requests."""

    def __init__(self, http=None, retry_pause: float | None = None) -> None:
        self.http = http or requests.Session()
        # con un cliente inyectado (pruebas) no se espera entre vueltas
        self.retry_pause = retry_pause if retry_pause is not None else (OVERPASS_RETRY_PAUSE_SECONDS if http is None else 0)
        self.headers = {"User-Agent": USER_AGENT, "Accept-Language": "es"}

    def _json(self, method: str, url: str, timeout: int = TIMEOUT_SECONDS, **kwargs):
        try:
            response = getattr(self.http, method)(url, headers=self.headers, timeout=timeout, **kwargs)
        except requests.RequestException as exc:
            raise SourceError(f"{url.split('/')[2]}: {exc.__class__.__name__}") from exc
        if response.status_code != 200:
            raise SourceError(f"{url.split('/')[2]}: HTTP {response.status_code}")
        try:
            return response.json()
        except ValueError as exc:
            raise SourceError(f"{url.split('/')[2]}: respuesta no válida") from exc

    def geocode(self, query: str, area: str) -> Location | None:
        west, south, east, north = AREA_BOUNDS[area]
        params = {"q": f"{query}, {AREA_REGION[area]}, España", "format": "jsonv2", "limit": 1, "countrycodes": "es",
                  "viewbox": f"{west},{north},{east},{south}", "bounded": 1}
        results = self._json("get", NOMINATIM_URL, params=params)
        if not results:
            return None
        first = results[0]
        try:
            return Location(float(first["lat"]), float(first["lon"]), str(first.get("display_name") or query)[:200])
        except (KeyError, TypeError, ValueError):
            return None

    def overpass(self, query: str) -> dict:
        """Consulta Overpass probando los servidores espejo; si todos fallan, otra vuelta tras una pausa."""
        last_error: SourceError | None = None
        for round_number in range(OVERPASS_ROUNDS):
            if round_number and self.retry_pause:
                time.sleep(self.retry_pause)
            for url in OVERPASS_URLS:
                try:
                    return self._json("post", url, timeout=OVERPASS_TIMEOUT_SECONDS, data={"data": query})
                except SourceError as exc:
                    log.info("Overpass no disponible (%s); se prueba otro servidor", exc)
                    last_error = exc
        raise last_error or SourceError("Overpass: sin servidores")

    def nearby(self, lat: float, lon: float, area: str) -> dict[str, dict]:
        payload = self.overpass(overpass_query(lat, lon, RADIUS_M.get(area, DEFAULT_RADIUS_M)))
        return summarise_pois(payload.get("elements") or [], lat, lon)

    def further(self, lat: float, lon: float, categories: list[str]) -> dict[str, dict]:
        """Lo más cercano de cada categoría que falta, ampliando el radio hasta encontrarlo."""
        found: dict[str, dict] = {}
        for radius in FURTHER_RADII_M:
            missing = [key for key in categories if key in _ESSENTIAL_SELECTORS and key not in found]
            if not missing:
                break
            payload = self.overpass(further_query(lat, lon, radius, missing))
            summary = summarise_pois(payload.get("elements") or [], lat, lon)
            found.update({key: summary[key] for key in missing if summary[key]["count"]})
        return found

    def wikipedia(self, lat: float, lon: float, names: list[str]) -> dict | None:
        found = self._json("get", WIKIPEDIA_API, params={
            "action": "query", "list": "geosearch", "gscoord": f"{lat}|{lon}", "gsradius": 5000, "gslimit": 10,
            "format": "json"})
        articles = (found.get("query") or {}).get("geosearch") or []
        if not articles:
            return None
        wanted = [norm(n) for n in names if n]
        chosen = next((a for w in wanted for a in articles if norm(a.get("title", "")) == w), None) or \
            next((a for w in wanted for a in articles if w and w in norm(a.get("title", ""))), None) or articles[0]
        pages = self._json("get", WIKIPEDIA_API, params={
            "action": "query", "pageids": chosen["pageid"], "prop": "extracts|info", "exintro": 1, "explaintext": 1,
            "exchars": 1200, "inprop": "url", "format": "json"})
        page = next(iter(((pages.get("query") or {}).get("pages") or {}).values()), None)
        if not page or not page.get("extract"):
            return None
        url = str(page.get("fullurl") or "")
        return {"title": str(page.get("title") or "")[:120], "extract": " ".join(str(page["extract"]).split())[:1200],
                "url": url if url.startswith(SAFE_PAGE_PREFIXES) else ""}

    def photos(self, lat: float, lon: float, area: str) -> list[dict]:
        found = self._json("get", COMMONS_API, params={
            "action": "query", "generator": "geosearch", "ggscoord": f"{lat}|{lon}",
            "ggsradius": RADIUS_M.get(area, DEFAULT_RADIUS_M), "ggsnamespace": 6, "ggslimit": 25,
            "prop": "imageinfo", "iiprop": "url|extmetadata", "iiurlwidth": 640, "format": "json"})
        photos, series = [], set()
        for page in ((found.get("query") or {}).get("pages") or {}).values():
            title = str(page.get("title") or "")
            info = (page.get("imageinfo") or [{}])[0]
            src, link = str(info.get("thumburl") or ""), str(info.get("descriptionurl") or "")
            if _NOT_A_PHOTO.search(title) or not src.startswith(SAFE_IMAGE_PREFIXES) or \
                    not link.startswith(SAFE_PAGE_PREFIXES):
                continue
            serie = _series(title)
            if serie in series:  # varias fotos de la misma serie: basta con una
                continue
            series.add(serie)
            meta = info.get("extmetadata") or {}
            photos.append({
                "src": src, "page": link,
                "title": title.removeprefix("File:").rsplit(".", 1)[0][:100],
                "author": _clean_html((meta.get("Artist") or {}).get("value", ""), 80) or "autor en Commons",
                "license": _clean_html((meta.get("LicenseShortName") or {}).get("value", ""), 40),
            })
            if len(photos) >= MAX_PHOTOS:
                break
        return photos
