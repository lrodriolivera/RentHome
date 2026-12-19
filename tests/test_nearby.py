"""Cerca de mí (GPS o municipio) y app instalable."""
from __future__ import annotations

import re

from renthome.web import nearby, routes_pwa, territory

from .conftest import add_agency, add_listing, add_user, login

ALLEPUZ = (40.4912, -0.7623)


def test_every_municipality_has_coordinates_inside_spain():
    coords = nearby.coordinates()
    assert set(coords) == set(territory.municipalities())
    assert all(nearby.in_spain(point) for point in coords.values())


def test_distance_and_nearest_town():
    assert round(nearby.distance_km((40.4168, -3.7038), (41.3874, 2.1686))) == 505   # Madrid-Barcelona
    town, km = nearby.nearest(ALLEPUZ)
    assert town.code == "44021" and km < 3
    around = nearby.within(ALLEPUZ, 10)
    assert "44021" in around and all(km <= 10 for km in around.values())


def test_query_rounds_position_and_rejects_outside_or_bad_values():
    query = nearby.read({"lat": "40.491234", "lon": "-0.762345", "radio": "50"})
    assert query.point == (40.49, -0.76) and query.radius == 50
    assert query.params()["lat"] == "40.49"
    assert nearby.read({"lat": "48.85", "lon": "2.35"}).outside            # París
    assert nearby.read({"lat": "nan", "lon": "1"}).point is None
    assert nearby.read({"lat": "40", "lon": "-1", "radio": "7"}).radius == nearby.DEFAULT_RADIUS
    origin = nearby.read({"desde": "Allepuz (Teruel)"})
    assert origin.origin.code == "44021" and origin.point == nearby.coordinates()["44021"]


def test_near_page_lists_listings_by_distance(app):
    add_user(app, "c@example.org", areas="teruel")
    agency = add_agency(app, "Agencia Teruel", areas="teruel")
    add_listing(app, agency, "cerca", title="Casa en Allepuz", area="teruel", municipality="44021", price=380)
    add_listing(app, agency, "lejos", title="Piso en Teruel", area="teruel", municipality="44216", price=450)
    add_listing(app, agency, "fuera", title="Piso en Ibiza", area="ibiza", municipality="07026", price=1500)
    client = login(app, "c@example.org")
    page = client.get("/cerca?lat=40.49&lon=-0.76&radio=50").text
    assert "Estás en" in page and "Allepuz" in page
    assert page.index("Casa en Allepuz") < page.index("Piso en Teruel") and "Piso en Ibiza" not in page
    assert "a 3 km" in page or "aquí" in page
    small = client.get("/cerca?lat=40.49&lon=-0.76&radio=10").text
    assert "Casa en Allepuz" in small and "Piso en Teruel" not in small
    cheap = client.get("/cerca?lat=40.49&lon=-0.76&radio=50&precio=400").text
    assert "Piso en Teruel" not in cheap
    assert "Usar mi ubicación" in client.get("/cerca").text
    assert "fuera de España" in client.get("/cerca?lat=48.85&lon=2.35").text


def test_app_is_installable_and_allows_geolocation(app):
    add_user(app, "p@example.org")
    client = login(app, "p@example.org")
    manifest = client.get("/manifest.webmanifest")
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    data = manifest.json()
    assert data["display"] == "standalone" and any(i["purpose"] == "maskable" for i in data["icons"])
    for icon in data["icons"]:
        assert client.get(icon["src"]).status_code == 200
    worker = client.get("/sw.js")
    assert worker.status_code == 200 and routes_pwa.asset_version() in worker.text and "__VERSION__" not in worker.text
    assert client.get("/static/offline.html").status_code == 200
    page = client.get("/")
    assert 'rel="manifest"' in page.text and "geolocation=(self)" in page.headers["permissions-policy"]
    assert re.search(r'app\.css\?v=[0-9a-f]{12}', page.text)
    assert 'class="tabbar"' in page.text
