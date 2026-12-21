"""Más pisos en la ficha de un municipio: municipio de los anuncios antiguos, pisos cercanos,
búsqueda de inmobiliarias alrededor y el enlace «Volver»."""
from __future__ import annotations

from sqlalchemy import select

from renthome.web import discovery, geo, nearby, territory
from renthome.web.agency_finder import AROUND_RADIUS_M, AgencyFinder, _osm_query
from renthome.web.crawl_service import build_fields
from renthome.web.models import Listing, TownSearch

from .conftest import add_agency, add_listing, add_user, csrf, db_session, login
from .test_ai import FakeLLM
from .test_geoapify_places import http_with, places
from .test_town_discovery import RecordingWorker

EIVISSA, SANTA_EULARIA, SANT_JOSEP = "07026", "07054", "07048"
ALLEPUZ, TERUEL = "44021", "44216"


# ---------- de localidad a municipio ----------

def test_every_mapped_place_resolves_to_a_real_town():
    assert [key for key in geo._TOWN_NAMES if geo.town_of(*key, []) is None] == []
    assert [name for name, _ in geo._PLACES["ibiza"] if ("ibiza", name) not in geo._TOWN_NAMES] == []


def test_neighbourhoods_belong_to_their_official_town():
    assert geo.town_of("ibiza", "Talamanca", []).code == EIVISSA
    assert geo.town_of("ibiza", "Santa Gertrudis", []).code == SANTA_EULARIA
    assert geo.town_of("barcelona", "Gràcia", []).name == "Barcelona"
    assert geo.town_of("mallorca", "Sa Pobla", ["Piso en Can Picafort"]).name == "Santa Margalida"
    assert geo.town_of("mallorca", "Mallorca", []) is None and geo.town_of("ibiza", "", []) is None


def test_crawled_listing_in_a_neighbourhood_gets_its_town():
    html = ("<html><head><title>Piso en Talamanca alquiler anual</title></head><body><h1>Piso en Talamanca alquiler anual"
            "</h1><p>Alquiler de larga temporada, 1.500 € al mes, 2 dormitorios.</p></body></html>")
    fields = build_fields(html, "https://agencia.test/piso/talamanca-1", "Agencia", ["ibiza"], True, None)
    assert fields["place"] == "Talamanca" and fields["municipality"] == EIVISSA


def test_backfill_gives_old_listings_their_town(app):
    agency = add_agency(app)
    with_place = add_listing(app, agency, "a", place="Santa Eulària", title="Santa Eulalia del Río: ALQUILER ANUAL")
    generic = add_listing(app, agency, "b", place="")
    known = add_listing(app, agency, "c", place="Talamanca", municipality=SANT_JOSEP)
    with db_session(app) as db:
        assert geo.backfill(db) == 1
        db.commit()
        assert db.get(Listing, with_place).municipality == SANTA_EULARIA
        assert db.get(Listing, generic).municipality is None and db.get(Listing, known).municipality == SANT_JOSEP
        assert geo.backfill(db) == 0


# ---------- pisos cerca de un municipio ----------

def test_town_without_listings_shows_the_nearest_ones(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    agency = add_agency(app, areas="teruel")
    add_listing(app, agency, "teruel", title="Piso en Teruel centro", area="teruel", municipality=TERUEL, price=450)
    add_listing(app, agency, "lejos", title="Piso en Eivissa", municipality=EIVISSA)

    page = client.get(f"/municipios/{ALLEPUZ}").text
    assert "Ahora mismo no hay ningún anuncio de alquiler en Allepuz" in page
    assert "Pisos cerca de Allepuz" in page and "Piso en Teruel centro" in page and "Piso en Eivissa" not in page
    assert "a menos de 50 km" in page and "Teruel, a " in page     # no hay nada a 25 km: se amplía

    with db_session(app) as db:
        around = nearby.around_town(db, territory.get(ALLEPUZ))
    assert around.radius == 50 and around.total == 1 and 25 < around.items[0][2] < 50


def test_own_listings_are_not_repeated_as_nearby(app):
    agency = add_agency(app)
    add_listing(app, agency, "a", municipality=EIVISSA)
    add_listing(app, agency, "b", municipality=SANTA_EULARIA)
    with db_session(app) as db:
        around = nearby.around_town(db, territory.get(EIVISSA))
    assert around.radius == 25 and [l.municipality for l, _town, _km in around.items] == [SANTA_EULARIA]


def test_town_list_counts_listings_nearby(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    agency = add_agency(app)
    add_listing(app, agency, "a", municipality=EIVISSA)
    add_listing(app, agency, "b", municipality=EIVISSA)
    assert nearby.counts_around([SANTA_EULARIA, EIVISSA, ALLEPUZ], {EIVISSA: 2}) == {SANTA_EULARIA: 2}
    page = client.get("/municipios?q=santa+eularia").text
    assert "2 pisos cerca" in page and "sin ofertas ahora" not in page


# ---------- buscar inmobiliarias alrededor del municipio ----------

def admin_client(app):
    add_user(app, "admin@example.org", role="admin")
    app.state.llm = FakeLLM()
    app.state.worker = RecordingWorker(app.state.worker)
    return login(app, "admin@example.org")


def launch(client, code: str = ALLEPUZ):
    return client.post(f"/municipios/{code}/buscar-inmobiliarias",
                       data={"csrf_token": csrf(client, "/municipios")}, follow_redirects=False)


def test_admin_launches_a_search_around_the_town(app):
    client = admin_client(app)
    assert "Buscar inmobiliarias a 25 km" in client.get(f"/municipios/{ALLEPUZ}").text
    response = launch(client)
    assert response.status_code == 303 and response.headers["location"] == f"/municipios/{ALLEPUZ}"
    with db_session(app) as db:
        search = db.scalars(select(TownSearch)).one()
        assert (search.area, search.town, search.town_code, search.status) == ("teruel", "Allepuz", ALLEPUZ, "queued")
    assert app.state.worker.towns == [search.id]
    page = client.get(f"/municipios/{ALLEPUZ}").text
    assert "Buscando inmobiliarias…" in page and 'http-equiv="refresh"' in page and "Buscar otra vez" not in page

    launch(client)                      # ya hay una en marcha: no se duplica
    with db_session(app) as db:
        assert db.query(TownSearch).count() == 1


def test_search_result_links_to_the_candidates(app):
    client = admin_client(app)
    launch(client)
    with db_session(app) as db:
        search = db.scalars(select(TownSearch)).one()
        search.status, search.suggested, search.analysed, search.viable = "done", 9, 6, 2
        db.commit()
    page = client.get(f"/municipios/{ALLEPUZ}").text
    assert "9 webs encontradas, 6 nuevas analizadas, 2 se pueden rastrear" in page
    assert 'href="/admin/candidatas"' in page and "Buscar otra vez" in page


def test_search_is_admin_only_and_needs_csrf_and_ai(app):
    add_user(app, "a@example.org")
    user = login(app, "a@example.org")
    assert "Buscar más inmobiliarias aquí" not in user.get(f"/municipios/{ALLEPUZ}").text
    assert launch(user).status_code == 404
    client = admin_client(app)
    assert client.post(f"/municipios/{ALLEPUZ}/buscar-inmobiliarias", data={}, follow_redirects=False).status_code == 403
    assert launch(client, "99999").status_code == 404
    app.state.llm = None
    launch(client)
    assert "necesita el modelo de IA" in client.get(f"/municipios/{ALLEPUZ}").text
    with db_session(app) as db:
        assert db.query(TownSearch).count() == 0


def test_worker_searches_around_the_town_coordinates(app, monkeypatch):
    with db_session(app) as db:
        search = TownSearch(area="teruel", town="Allepuz", town_code=ALLEPUZ)
        db.add(search)
        db.commit()
        sid = search.id
    seen = {}

    def fake_run(factory, llm, fetcher, area, town, finder, limit=discovery.TOWN_LIMIT, point=None):
        seen.update(area=area, town=town, point=point)
        return discovery.TownResult(suggested=3, analysed=3, viable=1)

    monkeypatch.setattr(discovery, "run_town", fake_run)
    app.state.worker.llm = FakeLLM()
    app.state.worker._discover_town(sid, fetcher=None)
    assert seen["area"] == "teruel" and seen["point"] == nearby.coordinates()[ALLEPUZ]


def test_finder_uses_the_point_without_geocoding():
    class Sources:
        def __init__(self):
            self.queries = []

        def geocode(self, *args):
            raise AssertionError("con coordenadas no se geocodifica el nombre")

        def overpass(self, query):
            self.queries.append(query)
            return {"elements": [{"tags": {"website": "https://www.inmoteruel.es"}}]}

    sources, http = Sources(), http_with()
    found = AgencyFinder(sources, geoapify=places(http)).find("teruel", "Allepuz", (40.49, -0.73))
    assert f"around:{AROUND_RADIUS_M},40.49000,-0.73000" in sources.queries[0]
    params = next(kwargs["params"] for url, kwargs in http.calls if url.endswith("v2/places"))
    assert params["filter"] == f"circle:-0.73000,40.49000,{AROUND_RADIUS_M}" and params["bias"] == "proximity:-0.73000,40.49000"
    assert found.sites[0] == "https://www.inmoteruel.es" and found.osm == 1 and found.web == 2
    assert "around:6000" in _osm_query("ibiza", (38.9, 1.4))


# ---------- volver ----------

def test_detail_pages_have_a_back_link_and_sections_do_not(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    listing = add_listing(app, add_agency(app), "a", municipality=EIVISSA)
    for path, parent in ((f"/municipios/{ALLEPUZ}", "/municipios"), (f"/municipios/{ALLEPUZ}/zona", "/municipios"),
                         (f"/pisos/{listing}/contactar", "/pisos"), (f"/pisos/{listing}/zona", "/pisos")):
        assert f'<a class="back-link" href="{parent}" data-back>' in client.get(path).text, path
    for path in ("/", "/pisos", "/municipios", "/favoritos", "/pueblos"):
        assert "data-back" not in client.get(path).text, path
    script = client.get("/static/js/app.js").text
    assert "renthome-recorrido" in script and "data-back" in script


def test_finder_widens_the_radius_when_nothing_is_near():
    class Sources:
        def __init__(self):
            self.queries = []

        def overpass(self, query):
            self.queries.append(query)
            return {"elements": [{"tags": {"website": "https://www.inmoteruel.es"}}] if "around:50000" in query else []}

    sources = Sources()
    found = AgencyFinder(sources).find("teruel", "Allepuz", (40.49, -0.73))
    assert len(sources.queries) == 2 and found.sites == ["https://www.inmoteruel.es"] and "ampliado a 50 km" in found.notes


# ---------- toda la comunidad o provincia de una vez ----------

HUESCA = "22125"


def test_zone_page_lists_every_listing_of_the_filtered_towns(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    agency = add_agency(app, areas="teruel")
    add_listing(app, agency, "caro", title="Piso caro en Teruel", area="teruel", municipality=TERUEL, price=700)
    add_listing(app, agency, "barato", title="Casa en Allepuz", area="teruel", municipality=ALLEPUZ, price=300)
    add_listing(app, agency, "fuera", title="Piso en Eivissa", municipality=EIVISSA)

    towns = client.get("/municipios?comunidad=aragon").text
    assert 'href="/municipios/pisos?comunidad=aragon"' in towns and "Ver los pisos de Aragón" in towns
    assert "Buscar inmobiliarias en Aragón" not in towns          # eso es solo del administrador

    page = client.get("/municipios/pisos?comunidad=aragon").text
    assert "Pisos en Aragón" in page and "Piso en Eivissa" not in page
    assert page.index("Casa en Allepuz") < page.index("Piso caro en Teruel")       # del más barato al más caro
    assert f'href="/municipios/{ALLEPUZ}"' in page and 'data-back' in page

    small = client.get("/municipios/pisos?provincia=44&habitantes=1000").text       # respeta el filtro de tamaño
    assert "Casa en Allepuz" in small and "Piso caro en Teruel" not in small
    empty = client.get("/municipios/pisos?provincia=22").text
    assert "todavía no hay anuncios" in empty
    assert client.get("/municipios/pisos", follow_redirects=False).headers["location"] == "/municipios"


def launch_zone(client, **filters):
    return client.post("/municipios/buscar-inmobiliarias",
                       data={"csrf_token": csrf(client, "/municipios"), **filters}, follow_redirects=False)


def test_admin_searches_agencies_in_the_whole_region(app):
    client = admin_client(app)
    assert "Buscar inmobiliarias en Aragón" in client.get("/municipios?comunidad=aragon").text
    response = launch_zone(client, comunidad="aragon", habitantes="1000")
    assert response.status_code == 303 and response.headers["location"] == "/municipios?comunidad=aragon&habitantes=1000"
    with db_session(app) as db:
        searches = db.scalars(select(TownSearch).order_by(TownSearch.id)).all()
        assert sorted(s.area for s in searches) == ["huesca", "teruel", "zaragoza"]
        assert all((s.town, s.town_code, s.status) == ("", None, "queued") for s in searches)
    assert app.state.worker.towns == [s.id for s in searches]
    page = client.get("/municipios?comunidad=aragon").text
    assert "quedan 3 zonas" in page and 'http-equiv="refresh"' in page and "Buscar inmobiliarias en Aragón</button>" not in page

    launch_zone(client, provincia="44")                # Teruel ya está en marcha: no se duplica
    with db_session(app) as db:
        assert db.query(TownSearch).count() == 3
        for search in db.scalars(select(TownSearch)):
            search.status, search.suggested, search.analysed, search.viable = "done", 5, 4, 1
        db.commit()
    page = client.get("/municipios?comunidad=aragon").text
    assert "15 webs encontradas, 12 nuevas analizadas, 3 se pueden rastrear" in page
    assert 'href="/admin/candidatas"' in page and "Buscar inmobiliarias en Aragón" in page
    assert "5 webs encontradas, 4 nuevas analizadas, 1 se pueden rastrear" in client.get("/municipios?provincia=44").text
    assert "Toda la zona" in client.get("/admin/candidatas").text


def test_zone_search_needs_a_zone_an_admin_and_the_ai(app):
    add_user(app, "a@example.org")
    assert launch_zone(login(app, "a@example.org"), comunidad="aragon").status_code == 404
    client = admin_client(app)
    assert client.post("/municipios/buscar-inmobiliarias", data={"comunidad": "aragon"},
                       follow_redirects=False).status_code == 403
    launch_zone(client, habitantes="1000")             # sin comunidad ni provincia no hay zona que recorrer
    assert "Elige una comunidad o una provincia" in client.get("/municipios").text
    app.state.llm = None
    launch_zone(client, comunidad="aragon")
    with db_session(app) as db:
        assert db.query(TownSearch).count() == 0


def test_worker_searches_the_whole_zone_when_there_is_no_town(app, monkeypatch):
    seen = {}

    def fake_run_town(factory, llm, fetcher, area, town, finder, **around):
        seen.update(area=area, town=town, around=around)
        return discovery.TownResult(suggested=4, analysed=3, viable=1, sources="OpenStreetMap: 1 · web: 3")

    monkeypatch.setattr(discovery, "run_town", fake_run_town)
    with db_session(app) as db:
        search = TownSearch(area="teruel", town="")
        db.add(search)
        db.commit()
        search_id = search.id
    worker = app.state.worker
    worker.llm = FakeLLM()
    worker._discover_town(search_id, fetcher=None)
    assert seen == {"area": "teruel", "town": "", "around": {}}
    with db_session(app) as db:
        assert (db.get(TownSearch, search_id).status, db.get(TownSearch, search_id).viable) == ("done", 1)
