"""Cobertura 4G/5G por municipio: dato oficial, filtro del buscador y requisito de la búsqueda."""
from __future__ import annotations

import re

from renthome.web import coverage, criteria, matching, territory, town_search
from renthome.web.models import SearchPreference

from .conftest import add_agency, add_listing, add_user, csrf, db_session, login

ALLEPUZ, TERUEL, SIN_RED = "44021", "44216", "44060"      # el último tiene 4G en el 1 % de los hogares


def test_every_municipality_has_coverage_data():
    table = coverage.table()
    assert set(territory.municipalities()) <= set(table)
    assert all(0 <= value <= 100 for c in table.values() for value in (c.g4, c.g5, c.fibre))
    assert coverage.get(ALLEPUZ).best == "5G" and coverage.mobile_ok(TERUEL)
    assert not coverage.mobile_ok(SIN_RED) and coverage.get(SIN_RED).best == "" and not coverage.mobile_ok("99999")


def test_town_finder_filters_by_mobile_coverage():
    everything = town_search.find(town_search.read({"provincia": "44"}), {}, {})
    covered = town_search.find(town_search.read({"provincia": "44", "cobertura": "1"}), {}, {})
    assert SIN_RED in {r.town.code for r in everything} and SIN_RED not in {r.town.code for r in covered}
    assert 0 < len(covered) < len(everything) and all(r.coverage.mobile_ok for r in covered)
    assert town_search.read({"cobertura": "1"}).searched and not town_search.read({}, True).searched


def test_requirement_is_on_by_default_and_can_be_switched_off():
    query = town_search.read({"provincia": "44"}, mobile_default=True)
    assert query.mobile and "cobertura" not in query.params()
    assert dict(town_search.summary(query))["Con 4G o 5G"]["cobertura"] == "0"      # quitar el filtro
    off = town_search.read({"provincia": "44", "cobertura": "0"}, mobile_default=True)
    assert not off.mobile and off.params()["cobertura"] == "0"
    assert "Con 4G o 5G" not in dict(town_search.summary(off))
    assert town_search.read({"provincia": "44", "cobertura": "1"}).params()["cobertura"] == "1"


def test_town_pages_show_the_coverage(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    page = client.get(f"/municipios/{ALLEPUZ}").text
    assert "5G · 100 %" in page and "4G · 100 %" in page and "fibra · 72 %" in page and "junio de 2025" in page
    assert "cobertura móvil escasa" in client.get(f"/municipios/{SIN_RED}").text
    rows = client.get("/municipios?provincia=44").text
    assert 'class="badge net"' in rows and "poca cobertura" in rows and "Solo con 4G o 5G" in rows
    assert "poca cobertura" not in client.get("/municipios?provincia=44&cobertura=1").text


def test_nomad_sees_only_covered_towns_and_listings(app):
    add_user(app, "n@example.org", areas="teruel", needs_mobile=True)
    client = login(app, "n@example.org")
    agency = add_agency(app, areas="teruel")
    add_listing(app, agency, "ok", title="Casa con buena red", area="teruel", municipality=ALLEPUZ, price=400)
    add_listing(app, agency, "mal", title="Casa sin cobertura", area="teruel", municipality=SIN_RED, price=300)
    add_listing(app, agency, "nose", title="Casa sin municipio", area="teruel", price=350)

    rows = client.get("/municipios?provincia=44").text
    assert "poca cobertura" not in rows and "Con 4G o 5G" in rows and 'name="cobertura" value="0"' in rows
    assert "poca cobertura" in client.get("/municipios?provincia=44&cobertura=0").text
    assert "no cumple tu mínimo de 4G o 5G" in client.get(f"/municipios/{SIN_RED}").text
    zone = client.get("/municipios/pisos?provincia=44").text
    assert "Casa con buena red" in zone and "Casa sin cobertura" not in zone

    results = client.get("/pisos").text
    assert "Casa con buena red" in results and "Casa sin cobertura" not in results
    assert "Casa sin municipio" in results and "cobertura 4G/5G sin confirmar" in results
    with db_session(app) as db:
        pref = db.get(SearchPreference, 1)
        assert "con 4G o 5G" in criteria.summary(pref)
        pref.needs_mobile = None
        assert len(matching.find(db, pref, 1)) == 3


def test_requirement_is_saved_from_the_search_form(app):
    add_user(app, "a@example.org", areas="teruel")
    client = login(app, "a@example.org")
    assert 'name="needs_mobile"' in client.get("/busqueda").text
    response = client.post("/busqueda", data={"csrf_token": csrf(client, "/busqueda"), "areas": "teruel",
                                              "min_bedrooms": "1", "needs_mobile": "1"}, follow_redirects=False)
    assert response.status_code == 303
    with db_session(app) as db:
        assert db.get(SearchPreference, 1).needs_mobile is True


def test_near_me_applies_the_coverage_requirement(app):
    from renthome.web import nearby

    add_user(app, "g@example.org", areas="teruel", needs_mobile=True)
    add_user(app, "h@example.org", areas="teruel")
    agency = add_agency(app, areas="teruel")
    add_listing(app, agency, "ok", title="Casa con buena red", area="teruel", municipality=ALLEPUZ, price=400)
    add_listing(app, agency, "mal", title="Casa sin cobertura", area="teruel", municipality=SIN_RED, price=300)
    url = "/cerca?lat=40.49&lon=-0.76&radio=50"

    nomad = login(app, "g@example.org")
    page = nomad.get(url).text
    assert "Casa con buena red" in page and "Casa sin cobertura" not in page
    assert "poca cobertura" not in page and "solo en municipios con 4G o 5G" in page
    assert re.search(r'name="cobertura" value="1" checked', page)
    off = nomad.get(url + "&cobertura=0").text
    assert "Casa sin cobertura" in off and not re.search(r'name="cobertura" value="1" checked', off)

    other = login(app, "h@example.org")
    assert "Casa sin cobertura" in other.get(url).text
    assert "Casa sin cobertura" not in other.get(url + "&cobertura=1").text

    on = nearby.read({"lat": "40.49", "lon": "-0.76"}, mobile_default=True)
    assert on.mobile and "cobertura" not in on.params()
    assert nearby.read({"lat": "40.49", "lon": "-0.76", "cobertura": "0"}, True).params()["cobertura"] == "0"
    assert nearby.read({"lat": "40.49", "lon": "-0.76", "cobertura": "1"}).params()["cobertura"] == "1"
