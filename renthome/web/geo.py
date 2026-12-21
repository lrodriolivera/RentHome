"""Detección de zona (isla / Barcelona) y localidad a partir del texto de un anuncio."""
from __future__ import annotations

import re

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, defer

from ..parse import PLACES as IBIZA_PLACES
from ..parse import norm
from . import territory
from .models import Listing

# zona → [(nombre a mostrar, [variantes normalizadas])]
_PLACES: dict[str, list[tuple[str, list[str]]]] = {
    "ibiza": [("Can Escandell", ["can escandell"]), ("Sa Penya", ["sa penya"]), ("Es Cavallet", ["es cavallet"]),
              ("Sa Caleta", ["sa caleta"]), *((name, variants) for name, variants in IBIZA_PLACES)],
    "formentera": [
        ("Sant Francesc", ["sant francesc", "san francisco javier"]), ("Es Pujols", ["es pujols"]),
        ("La Savina", ["la savina", "la sabina"]), ("Sant Ferran", ["sant ferran", "san fernando de ses roques"]),
        ("Es Caló", ["es calo"]), ("La Mola", ["la mola", "el pilar de la mola"]),
        ("Formentera", ["formentera"]),
    ],
    "mallorca": [
        ("Palma", ["palma de mallorca", "palma", "santa catalina", "son armadams", "el terreno", "portixol",
                   "es molinar", "son espanyolet", "bonanova", "genova", "son vida", "son rapinya", "pere garau"]),
        ("Calvià", ["calvia", "santa ponsa", "santa ponca", "palmanova", "magaluf", "portals nous", "bendinat",
                    "paguera", "peguera", "el toro", "son ferrer", "costa de la calma", "illetas", "illetes",
                    "cas catala"]),
        ("Llucmajor", ["llucmajor", "s'arenal", "el arenal", "son veri", "cala blava", "puig de ros",
                       "sa torre", "bahia grande", "las palmeras"]),
        ("Marratxí", ["marratxi", "pont d'inca", "sa cabaneta", "portol", "es figueral de marratxi"]),
        ("Inca", ["inca"]), ("Manacor", ["manacor", "porto cristo", "cala millor", "s'illot"]),
        ("Alcúdia", ["alcudia", "port d'alcudia", "puerto de alcudia"]),
        ("Pollença", ["pollenca", "pollensa", "port de pollenca", "puerto pollensa", "cala sant vicenc"]),
        ("Sóller", ["soller", "port de soller", "fornalutx", "deia"]),
        ("Andratx", ["andratx", "port d'andratx", "puerto andratx", "camp de mar", "sant elm"]),
        ("Santanyí", ["santanyi", "cala d'or", "cala figuera", "portopetro"]),
        ("Felanitx", ["felanitx", "portocolom"]), ("Campos", ["campos", "sa rapita", "colonia de sant jordi"]),
        ("Binissalem", ["binissalem", "santa maria del cami", "consell", "alaro", "bunyola", "esporles",
                        "valldemossa"]),
        ("Capdepera", ["capdepera", "cala ratjada", "cala rajada", "arta", "canyamel"]),
        ("Sa Pobla", ["sa pobla", "muro", "can picafort", "santa margalida"]),
        ("Mallorca", ["mallorca"]),
    ],
    "menorca": [
        ("Maó", ["mao", "mahon", "es castell", "sant climent", "llucmacanes"]),
        ("Ciutadella", ["ciutadella", "ciudadela", "cala en blanes", "cala'n bosch", "cala en bosc", "cala morell"]),
        ("Alaior", ["alaior", "alayor", "cala en porter", "son bou"]), ("Es Mercadal", ["es mercadal", "fornells"]),
        ("Ferreries", ["ferreries", "ferrerias", "cala galdana"]), ("Sant Lluís", ["sant lluis", "san luis", "binibeca", "binibequer", "punta prima", "s'algar"]),
        ("Es Migjorn", ["es migjorn", "sant tomas"]), ("Menorca", ["menorca"]),
    ],
    "barcelona": [
        ("Eixample", ["eixample", "ensanche", "sant antoni", "sagrada familia", "fort pienc", "dreta de l'eixample",
                      "esquerra de l'eixample"]),
        ("Gràcia", ["gracia", "vila de gracia", "vallcarca", "el coll", "la salut", "camp d'en grassot"]),
        ("Ciutat Vella", ["ciutat vella", "el gotic", "gotico", "barri gotic", "el born", "el raval", "raval",
                          "barceloneta", "sant pere", "la ribera"]),
        ("Sants-Montjuïc", ["sants montjuic", "sants", "montjuic", "poble sec", "hostafrancs", "la bordeta",
                            "la marina del port", "font de la guatlla"]),
        ("Les Corts", ["les corts", "pedralbes", "la maternitat"]),
        ("Sarrià-Sant Gervasi", ["sarria sant gervasi", "sarria", "sant gervasi", "galvany", "el putxet", "bonanova",
                                 "tres torres", "vallvidrera"]),
        ("Horta-Guinardó", ["horta guinardo", "horta", "guinardo", "el carmel", "vall d'hebron", "la teixonera"]),
        ("Nou Barris", ["nou barris", "vilapicina", "prosperitat", "la guineueta", "roquetes", "verdun", "porta"]),
        ("Sant Andreu", ["sant andreu", "la sagrera", "navas", "bon pastor", "trinitat vella"]),
        ("Sant Martí", ["sant marti", "poblenou", "el clot", "diagonal mar", "vila olimpica", "la verneda",
                        "camp de l'arpa", "provencals", "glories"]),
        ("Barcelona", ["barcelona"]),
    ],
    "barcelona_area": [
        ("L'Hospitalet", ["l'hospitalet", "hospitalet de llobregat", "hospitalet"]),
        ("Badalona", ["badalona"]), ("Santa Coloma", ["santa coloma de gramenet", "santa coloma"]),
        ("Sant Cugat", ["sant cugat", "san cugat", "valldoreix", "mira sol"]),
        ("Cornellà", ["cornella"]), ("Esplugues", ["esplugues"]), ("Sant Just", ["sant just desvern"]),
        ("Sant Boi", ["sant boi"]), ("El Prat", ["el prat de llobregat"]), ("Viladecans", ["viladecans"]),
        ("Gavà", ["gava"]), ("Castelldefels", ["castelldefels"]), ("Sitges", ["sitges"]),
        ("Sabadell", ["sabadell"]), ("Terrassa", ["terrassa", "tarrasa"]), ("Cerdanyola", ["cerdanyola"]),
        ("Rubí", ["rubi"]), ("Mollet", ["mollet del valles"]), ("Granollers", ["granollers"]),
        ("Mataró", ["mataro"]), ("Sant Adrià", ["sant adria"]), ("Montgat", ["montgat", "el masnou", "premia"]),
        ("Sant Feliu", ["sant feliu de llobregat"]), ("Molins de Rei", ["molins de rei"]),
    ],
}

# El nombre genérico de la zona ("Mallorca", "Barcelona") solo se usa si no hay nada más concreto
_GENERIC = {"formentera", "mallorca", "menorca", "barcelona", "eivissa"}
_COMPILED: list[tuple[str, str, bool, re.Pattern[str]]] = [
    (area, name, variant in _GENERIC, re.compile(rf"(?<![a-z]){re.escape(variant)}(?![a-z])"))
    for area, places in _PLACES.items() for name, variants in places for variant in variants
]


def _best(zone: str, areas: set[str] | None) -> tuple[str, str] | None:
    best: tuple[int, int, str, str] | None = None
    for area, name, generic, pattern in _COMPILED:
        if areas is not None and area not in areas:
            continue
        match = pattern.search(zone)
        if match is None:
            continue
        candidate = (1 if generic else 0, match.start(), area, name)
        if best is None or candidate < best:
            best = candidate
    return (best[2], best[3]) if best else None


def detect(texts: list[str], agency_areas: list[str]) -> tuple[str, str]:
    """Devuelve (zona, localidad). Se prueban los textos en orden (título, URL, descripción).

    Primero se buscan localidades de las zonas donde trabaja la inmobiliaria (hay nombres
    repetidos: «Sant Antoni» es un pueblo de Ibiza y un barrio de Barcelona). Si no aparece
    ninguna, se mira el resto: algunas agencias anuncian algún piso fuera de su zona.
    """
    zones = [norm(text).replace("-", " ").replace("_", " ") for text in texts]
    for scope in (set(agency_areas), None):
        for zone in zones:
            found = _best(zone, scope)
            if found is not None:
                return found
    return (agency_areas[0] if agency_areas else ""), ""


# ---------- de localidad a municipio oficial ----------
# Las zonas de origen (islas y Barcelona) detectan barrios y núcleos («Talamanca», «Santa Ponsa»)
# que no son municipios. Aquí se dice a qué municipio del INE pertenece cada uno, para que el
# anuncio aparezca en la ficha de su municipio.

_IBIZA_TOWNS: dict[str, tuple[str, ...]] = {
    "Eivissa": ("Eivissa", "Can Escandell", "Sa Penya", "Talamanca", "Marina Botafoch", "Figueretes", "Dalt Vila", "Can Misses", "Es Vivé",
                "Ses Figueres"),
    "Santa Eulària des Riu": ("Santa Eulària", "Sant Carles", "Santa Gertrudis", "Jesús", "Puig d'en Valls",
                              "Es Canar", "Cala Llonga", "Cala Pada", "Siesta", "Roca Llisa", "Es Figueral"),
    "Sant Antoni de Portmany": ("Sant Antoni", "Sant Rafel", "Sant Mateu", "Santa Agnès", "Cala Gració",
                                "Buscastell"),
    "Sant Josep de sa Talaia": ("Sant Josep", "Sant Jordi", "Sant Agustí", "Playa d'en Bossa", "Cala de Bou",
                                "Cala Vadella", "Cala Tarida", "Es Cubells", "Cala Conta", "Es Cavallet", "Sa Caleta"),
    "Sant Joan de Labritja": ("Sant Joan", "Sant Llorenç", "Sant Miquel", "Portinatx", "Sant Vicent"),
}
_TOWN_NAMES: dict[tuple[str, str], str] = {
    **{("ibiza", place): town for town, places in _IBIZA_TOWNS.items() for place in places},
    **{("formentera", name): "Formentera" for name, _ in _PLACES["formentera"]},
    **{("mallorca", name): name for name, _ in _PLACES["mallorca"] if name != "Mallorca"},
    **{("barcelona", name): "Barcelona" for name, _ in _PLACES["barcelona"]},
    ("menorca", "Maó"): "Maó", ("menorca", "Ciutadella"): "Ciutadella de Menorca", ("menorca", "Alaior"): "Alaior",
    ("menorca", "Es Mercadal"): "Es Mercadal", ("menorca", "Ferreries"): "Ferreries",
    ("menorca", "Sant Lluís"): "Sant Lluís", ("menorca", "Es Migjorn"): "Es Migjorn Gran",
    ("barcelona_area", "L'Hospitalet"): "L'Hospitalet de Llobregat", ("barcelona_area", "Badalona"): "Badalona",
    ("barcelona_area", "Santa Coloma"): "Santa Coloma de Gramenet",
    ("barcelona_area", "Sant Cugat"): "Sant Cugat del Vallès", ("barcelona_area", "Cornellà"): "Cornellà de Llobregat",
    ("barcelona_area", "Esplugues"): "Esplugues de Llobregat", ("barcelona_area", "Sant Just"): "Sant Just Desvern",
    ("barcelona_area", "Sant Boi"): "Sant Boi de Llobregat", ("barcelona_area", "El Prat"): "El Prat de Llobregat",
    ("barcelona_area", "Viladecans"): "Viladecans", ("barcelona_area", "Gavà"): "Gavà",
    ("barcelona_area", "Castelldefels"): "Castelldefels", ("barcelona_area", "Sitges"): "Sitges",
    ("barcelona_area", "Sabadell"): "Sabadell", ("barcelona_area", "Terrassa"): "Terrassa",
    ("barcelona_area", "Cerdanyola"): "Cerdanyola del Vallès", ("barcelona_area", "Rubí"): "Rubí",
    ("barcelona_area", "Mollet"): "Mollet del Vallès", ("barcelona_area", "Granollers"): "Granollers",
    ("barcelona_area", "Mataró"): "Mataró", ("barcelona_area", "Sant Adrià"): "Sant Adrià de Besòs",
    ("barcelona_area", "Montgat"): "Montgat", ("barcelona_area", "Sant Feliu"): "Sant Feliu de Llobregat",
    ("barcelona_area", "Molins de Rei"): "Molins de Rei",
}
# núcleos que la lista agrupa bajo un vecino más conocido, pero que son de otro municipio
_TOWN_EXCEPTIONS: dict[str, list[tuple[str, str]]] = {
    "mallorca": [("can picafort", "Santa Margalida"), ("cala millor", "Son Servera"),
                 ("colonia de sant jordi", "Ses Salines")],
}
_PROVINCE_LABEL = {"barcelona": "Barcelona", "barcelona_area": "Barcelona"}


def town_of(area: str, place: str, texts: list[str]) -> territory.Municipality | None:
    """Municipio oficial de una localidad detectada por `detect`. None si la localidad es genérica."""
    name = _TOWN_NAMES.get((area, place))
    if name is None:
        return None
    zones = " | ".join(norm(text).replace("-", " ") for text in texts)
    for variant, other in _TOWN_EXCEPTIONS.get(area, []):
        if re.search(rf"(?<![a-z]){re.escape(variant)}(?![a-z])", zones):
            name = other
            break
    return territory.resolve(f"{name} ({_PROVINCE_LABEL.get(area, 'Illes Balears')})")


def backfill(db: Session) -> int:
    """Asigna municipio a los anuncios antiguos que solo tienen localidad. Devuelve cuántos cambió."""
    changed = 0
    rows = db.scalars(select(Listing).options(defer(Listing.text)).where(
        or_(Listing.municipality.is_(None), Listing.municipality == ""), Listing.place != ""))
    for listing in rows:
        town = town_of(listing.area, listing.place, [listing.title])
        if town is not None:
            listing.municipality = town.code
            changed += 1
    return changed
