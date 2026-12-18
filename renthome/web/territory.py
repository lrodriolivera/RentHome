"""Territorio de España: comunidades, provincias y municipios (padrón del INE).

Los municipios salen de `data/municipios.csv` (INE, tabla 29005, padrón a 1 de enero; se
regenera con `python -m renthome.web.cli actualizar-municipios`). Cada municipio pertenece a
una «zona» de búsqueda (clave de catalog.AREAS): su provincia, salvo en Baleares (cada isla)
y en Barcelona (ciudad, área metropolitana y resto de la provincia), que se conservan de la
versión anterior de la plataforma.
"""
from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path

from ..parse import norm

DATA_FILE = Path(__file__).resolve().parent / "data" / "municipios.csv"

# clave → nombre
REGIONS: dict[str, str] = {
    "andalucia": "Andalucía", "aragon": "Aragón", "asturias": "Asturias", "baleares": "Illes Balears",
    "canarias": "Canarias", "cantabria": "Cantabria", "castilla_leon": "Castilla y León",
    "castilla_mancha": "Castilla-La Mancha", "cataluna": "Cataluña", "valencia": "Comunitat Valenciana",
    "extremadura": "Extremadura", "galicia": "Galicia", "madrid": "Comunidad de Madrid", "murcia": "Región de Murcia",
    "navarra": "Navarra", "pais_vasco": "País Vasco", "rioja": "La Rioja", "ceuta": "Ceuta", "melilla": "Melilla",
}

# código INE de provincia → (clave de zona, nombre, comunidad)
PROVINCES: dict[str, tuple[str, str, str]] = {
    "01": ("araba", "Araba/Álava", "pais_vasco"), "02": ("albacete", "Albacete", "castilla_mancha"),
    "03": ("alicante", "Alicante", "valencia"), "04": ("almeria", "Almería", "andalucia"),
    "05": ("avila", "Ávila", "castilla_leon"), "06": ("badajoz", "Badajoz", "extremadura"),
    "07": ("baleares", "Illes Balears", "baleares"), "08": ("barcelona_prov", "Barcelona (resto de la provincia)", "cataluna"),
    "09": ("burgos", "Burgos", "castilla_leon"), "10": ("caceres", "Cáceres", "extremadura"),
    "11": ("cadiz", "Cádiz", "andalucia"), "12": ("castellon", "Castellón", "valencia"),
    "13": ("ciudad_real", "Ciudad Real", "castilla_mancha"), "14": ("cordoba", "Córdoba", "andalucia"),
    "15": ("a_coruna", "A Coruña", "galicia"), "16": ("cuenca", "Cuenca", "castilla_mancha"),
    "17": ("girona", "Girona", "cataluna"), "18": ("granada", "Granada", "andalucia"),
    "19": ("guadalajara", "Guadalajara", "castilla_mancha"), "20": ("gipuzkoa", "Gipuzkoa", "pais_vasco"),
    "21": ("huelva", "Huelva", "andalucia"), "22": ("huesca", "Huesca", "aragon"),
    "23": ("jaen", "Jaén", "andalucia"), "24": ("leon", "León", "castilla_leon"),
    "25": ("lleida", "Lleida", "cataluna"), "26": ("la_rioja", "La Rioja", "rioja"),
    "27": ("lugo", "Lugo", "galicia"), "28": ("madrid", "Madrid", "madrid"),
    "29": ("malaga", "Málaga", "andalucia"), "30": ("murcia", "Murcia", "murcia"),
    "31": ("navarra", "Navarra", "navarra"), "32": ("ourense", "Ourense", "galicia"),
    "33": ("asturias", "Asturias", "asturias"), "34": ("palencia", "Palencia", "castilla_leon"),
    "35": ("las_palmas", "Las Palmas", "canarias"), "36": ("pontevedra", "Pontevedra", "galicia"),
    "37": ("salamanca", "Salamanca", "castilla_leon"), "38": ("santa_cruz_tenerife", "Santa Cruz de Tenerife", "canarias"),
    "39": ("cantabria", "Cantabria", "cantabria"), "40": ("segovia", "Segovia", "castilla_leon"),
    "41": ("sevilla", "Sevilla", "andalucia"), "42": ("soria", "Soria", "castilla_leon"),
    "43": ("tarragona", "Tarragona", "cataluna"), "44": ("teruel", "Teruel", "aragon"),
    "45": ("toledo", "Toledo", "castilla_mancha"), "46": ("valencia", "Valencia", "valencia"),
    "47": ("valladolid", "Valladolid", "castilla_leon"), "48": ("bizkaia", "Bizkaia", "pais_vasco"),
    "49": ("zamora", "Zamora", "castilla_leon"), "50": ("zaragoza", "Zaragoza", "aragon"),
    "51": ("ceuta", "Ceuta", "ceuta"), "52": ("melilla", "Melilla", "melilla"),
}

# Zonas heredadas (más finas que la provincia): Baleares por islas y Barcelona en tres partes
LEGACY_AREAS: dict[str, tuple[str, str]] = {   # clave → (nombre, comunidad)
    "ibiza": ("Ibiza", "baleares"), "formentera": ("Formentera", "baleares"),
    "mallorca": ("Mallorca", "baleares"), "menorca": ("Menorca", "baleares"),
    "barcelona": ("Barcelona ciudad", "cataluna"), "barcelona_area": ("Área metropolitana de Barcelona", "cataluna"),
}
_IBIZA = {"07026", "07046", "07048", "07050", "07054"}
_FORMENTERA = {"07024"}
_MENORCA = {"07002", "07015", "07023", "07032", "07037", "07052", "07064", "07065"}
# Área Metropolitana de Barcelona (36 municipios) y las ciudades cercanas que ya cubría la plataforma
_BCN_AREA_NAMES = {
    "badalona", "badia del valles", "barbera del valles", "begues", "castellbisbal", "castelldefels",
    "cerdanyola del valles", "cervello", "corbera de llobregat", "cornella de llobregat", "esplugues de llobregat",
    "gava", "hospitalet de llobregat, l'", "molins de rei", "montcada i reixac", "montgat", "pallejà", "palleja",
    "papiol, el", "prat de llobregat, el", "ripollet", "sant adria de besos", "sant andreu de la barca",
    "sant boi de llobregat", "sant climent de llobregat", "sant cugat del valles", "sant feliu de llobregat",
    "sant joan despi", "sant just desvern", "sant vicenc dels horts", "santa coloma de cervello",
    "santa coloma de gramenet", "tiana", "torrelles de llobregat", "viladecans",
    "sabadell", "terrassa", "rubi", "mollet del valles", "granollers", "mataro", "sitges", "masnou, el",
}
SMALL_TOWN = 5_000   # por debajo, «pueblo pequeño» en los textos
TOWN_SIZES = ((500, "aldea"), (SMALL_TOWN, "pueblo"), (20_000, "villa"))


@dataclass(frozen=True)
class Municipality:
    code: str          # INE, 5 dígitos
    name: str          # nombre para mostrar («Las Rozas de Madrid»)
    population: int
    province: str      # código INE de provincia
    area: str          # clave de catalog.AREAS

    @property
    def region(self) -> str:
        return PROVINCES[self.province][2]

    @property
    def province_name(self) -> str:
        if self.province == "08":
            return "Barcelona"
        return PROVINCES[self.province][1]

    @property
    def label(self) -> str:
        return f"{self.name} ({self.province_name})"

    @property
    def size(self) -> str:
        """Tamaño en palabras, para leer de un vistazo la población."""
        for limit, word in TOWN_SIZES:
            if self.population < limit:
                return word
        return "ciudad"


_ARTICLE_RE = re.compile(r"^(.*), (el|la|los|las|l'|els|les|es|sa|ses|os|as|o|a|lo)$", re.I)


def display_name(ine_name: str) -> str:
    """«Rozas de Madrid, Las» → «Las Rozas de Madrid»; «Nucia, la» → «La Nucia»; en los nombres
    bilingües se reordena cada parte («Vila Joiosa, la/Villajoyosa» → «La Vila Joiosa/Villajoyosa»)."""
    return "/".join(_reorder(part.strip()) for part in ine_name.split("/"))


def _reorder(name: str) -> str:
    match = _ARTICLE_RE.match(name)
    if not match:
        return name
    article = match.group(2)[0].upper() + match.group(2)[1:].lower()
    return f"{article}{match.group(1)}" if article.endswith("'") else f"{article} {match.group(1)}"


def _variants(ine_name: str) -> set[str]:
    """Formas en que puede aparecer el nombre en un anuncio (normalizadas)."""
    out = set()
    for part in ine_name.split("/"):
        part = part.strip()
        if not part:
            continue
        out.add(norm(display_name(part)))
        match = re.match(r"^(.*), [^,]+$", part)
        out.add(norm(match.group(1) if match else part))
    return {v.replace("-", " ") for v in out if len(v) >= 3}


def _area_for(code: str, key_name: str) -> str:
    province = code[:2]
    if province == "07":
        if code in _IBIZA:
            return "ibiza"
        if code in _FORMENTERA:
            return "formentera"
        return "menorca" if code in _MENORCA else "mallorca"
    if province == "08":
        if code == "08019":
            return "barcelona"
        return "barcelona_area" if key_name in _BCN_AREA_NAMES else "barcelona_prov"
    return PROVINCES[province][0]


@lru_cache(maxsize=1)
def municipalities() -> dict[str, Municipality]:
    out: dict[str, Municipality] = {}
    with DATA_FILE.open(encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            code = row["ine"].strip()
            if len(code) != 5 or code[:2] not in PROVINCES:
                continue
            out[code] = Municipality(code=code, name=display_name(row["nombre"]), population=int(row["habitantes"]),
                                     province=code[:2], area=_area_for(code, norm(row["nombre"])))
    return out


def get(code: str | None) -> Municipality | None:
    return municipalities().get(code or "")


def area_options() -> dict[str, str]:
    """Todas las zonas de búsqueda: las heredadas y una por provincia (Baleares va por islas)."""
    out = {key: name for key, (name, _region) in LEGACY_AREAS.items()}
    for code, (key, name, _region) in PROVINCES.items():
        if code != "07":
            out[key] = name
    return out


def area_region(area: str) -> str:
    if area in LEGACY_AREAS:
        return LEGACY_AREAS[area][1]
    for key, _name, region in PROVINCES.values():
        if key == area:
            return region
    return ""


def region_areas(region: str) -> list[str]:
    return [key for key in area_options() if area_region(key) == region]


def areas_by_region() -> list[tuple[str, str, list[tuple[str, str]]]]:
    """[(clave comunidad, nombre, [(clave zona, nombre zona)])] en orden alfabético."""
    options = area_options()
    groups = []
    for region, label in sorted(REGIONS.items(), key=lambda item: norm(item[1])):
        zones = [(key, options[key]) for key in options if area_region(key) == region]
        groups.append((region, label, sorted(zones, key=lambda item: norm(item[1]))))
    return groups


def province_of_area(area: str) -> str:
    """Código INE de la provincia de una zona."""
    if area in ("ibiza", "formentera", "mallorca", "menorca"):
        return "07"
    if area in ("barcelona", "barcelona_area"):
        return "08"
    for code, (key, _name, _region) in PROVINCES.items():
        if key == area:
            return code
    return ""


@lru_cache(maxsize=64)
def _gazetteer(provinces: frozenset[str]) -> list[tuple[re.Pattern[str], str, int]]:
    """Patrones de nombres de municipio de esas provincias, los más largos primero."""
    entries = []
    for town in municipalities().values():
        if provinces and town.province not in provinces:
            continue
        for variant in _variants_cached(town.code):
            entries.append((variant, town.code))
    entries.sort(key=lambda item: -len(item[0]))
    return [(re.compile(rf"(?<![a-z0-9]){re.escape(v)}(?![a-z0-9])"), code, len(v)) for v, code in entries]


@lru_cache(maxsize=1)
def _ine_names() -> dict[str, str]:
    with DATA_FILE.open(encoding="utf-8") as handle:
        return {row["ine"].strip(): row["nombre"] for row in csv.DictReader(handle)}


def _variants_cached(code: str) -> frozenset[str]:
    name = _ine_names().get(code)
    return frozenset(_variants(name)) if name else frozenset()


# nombres de municipio que son también palabras corrientes en un anuncio
_AMBIGUOUS = {"real", "porto", "mata", "pinar", "campo", "rio", "villa", "torre", "puerto", "sierra", "valle",
              "centro", "alameda", "cabanas", "riba", "olivar", "llano", "mesas", "arroyo", "barco", "castillo",
              "pozo", "monte", "fuente", "huerta", "molinos", "nava", "oliva", "palma", "parra", "pueblo", "salas",
              "vega", "vera", "venta", "ventas", "caserio", "casas", "piedras", "tejado", "torres", "cuevas", "sotos",
              "sant joan", "san juan", "santa maria", "san martin", "sant pere", "san pedro", "bueu", "a estrada",
              # «la antigua Casa Escuela», «la Unión Europea», «la granja escuela», «la Guardia Civil», «aldea»
              "antigua", "la antigua", "union", "la union", "granja", "la granja", "guardia", "aldea"}


def detect(texts: list[str], provinces: set[str] | None = None) -> Municipality | None:
    """Primer municipio que aparece en los textos (título, URL, descripción), de esas provincias."""
    patterns = _gazetteer(frozenset(provinces or ()))
    for text in texts:
        haystack = norm(text).replace("-", " ").replace("_", " ")
        best: tuple[int, int, str] | None = None
        for pattern, code, length in patterns:
            match = pattern.search(haystack)
            if match is None or match.group(0) in _AMBIGUOUS:
                continue
            candidate = (match.start(), -length, code)
            if best is None or candidate < best:
                best = candidate
        if best is not None:
            return get(best[2])
    return None


def names(town: Municipality) -> frozenset[str]:
    """Nombres normalizados con que se puede escribir el municipio: el que se muestra, el del INE
    («Nucia, la») y cada lengua de los bilingües («Castellón de la Plana»)."""
    return _names_cached(town.code)


@cache
def _names_cached(code: str) -> frozenset[str]:
    town, ine = get(code), _ine_names().get(code, "")
    out = {norm(town.name), norm(ine)} if town else set()
    out |= {norm(_reorder(part.strip())) for part in ine.split("/") if part.strip()}
    return frozenset(n for n in out if n)


def split_label(text: str) -> tuple[str, str]:
    """«Allepuz (Teruel)» → («Allepuz», «Teruel»); sin paréntesis, la provincia queda vacía."""
    match = re.match(r"^(.*?)\s*\(([^)]+)\)\s*$", text.strip())
    return (match.group(1), match.group(2)) if match else (text.strip(), "")


def search(query: str, limit: int | None = 12, provinces: set[str] | None = None) -> list[Municipality]:
    """Municipios cuyo nombre contiene todas las palabras buscadas, en cualquier orden: primero los
    que se llaman así, luego los que empiezan por el texto y después el resto; dentro, los más
    poblados. Acepta la etiqueta del autocompletado («Allepuz (Teruel)»)."""
    name, province = split_label(query)
    term, wanted_province = norm(name).strip(), norm(province)
    if len(term) < 2:
        return []
    words = term.split()
    ranked = []
    for town in municipalities().values():
        if provinces and town.province not in provinces:
            continue
        if wanted_province and norm(town.province_name) != wanted_province:
            continue
        known = names(town)
        if not any(all(w in n for w in words) for n in known):
            continue
        rank = 0 if term in known else (1 if any(n.startswith(term) for n in known) else 2)
        ranked.append((rank, -town.population, town.name, town))
    ranked.sort(key=lambda item: item[:3])
    found = [item[3] for item in ranked]
    return found if limit is None else found[:limit]


def resolve(text: str) -> Municipality | None:
    """«Allepuz», «Allepuz (Teruel)», «Nucia, la», «Castellón de la Plana» o un código INE → municipio.
    Si hay varios con ese nombre, el más poblado."""
    value = text.strip()
    if re.fullmatch(r"\d{5}", value):
        return get(value)
    name, province = split_label(value)
    wanted, wanted_province = norm(name), norm(province)
    found = [t for t in municipalities().values()
             if wanted in names(t) and (not wanted_province or norm(t.province_name) == wanted_province)]
    return max(found, key=lambda t: t.population) if found else None