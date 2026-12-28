"""Buscador de municipios: nombres, filtros coherentes, orden y paginación."""
from __future__ import annotations

from renthome.web import territory, town_search

from .conftest import add_user, login


def test_article_and_bilingual_names_read_naturally_and_still_resolve():
    assert territory.get("03094").name == "La Nucia"
    assert territory.resolve("Nucia, la").code == "03094"          # como lo escribe el INE
    assert territory.resolve("La Nucia (Alicante)").code == "03094"
    assert territory.resolve("Castellón de la Plana").code == "12040"
    assert not [t for t in territory.municipalities().values() if t.name.endswith((", la", ", el", ", l'"))]


def test_search_accepts_words_in_any_order_and_the_autocomplete_label():
    assert territory.search("sebastian san", None)[0].name == "Donostia/San Sebastián"
    assert [t.code for t in territory.search("Allepuz (Teruel)")] == ["44021"]
    assert territory.search("a") == []


def test_province_wins_over_a_region_that_does_not_match():
    query = town_search.read({"comunidad": "aragon", "provincia": "08"})
    assert (query.region, query.province) == ("cataluna", "08")
    assert town_search.read({"comunidad": "inventada", "orden": "x", "pagina": "-2"}) == town_search.TownQuery()


def test_filters_sort_and_page():
    query = town_search.read({"comunidad": "aragon", "habitantes": "1000", "orden": "pequenos"})
    rows = town_search.find(query, {}, {})
    assert rows and all(r.town.region == "aragon" and r.town.population < 1000 for r in rows)
    assert [r.town.population for r in rows] == sorted(r.town.population for r in rows)
    shown, number, pages = town_search.page(rows, 999)
    assert number == pages and len(shown) <= town_search.PAGE_SIZE
    active = town_search.find(town_search.read({"con_oferta": "1"}), {"44021": 2}, {"33011": 1})
    assert {r.town.code for r in active} == {"33011", "44021"}
    assert active[0].offers == 2


def test_chips_remove_one_filter_at_a_time():
    query = town_search.read({"q": "san", "provincia": "44", "habitantes": "1000"})
    chips = dict(town_search.summary(query))
    assert chips["«san»"] == {"comunidad": "aragon", "provincia": "44", "habitantes": "1000"}
    assert "provincia" not in chips["Teruel"]


def test_town_page_flow(app):
    add_user(app, "t@example.org", areas="ibiza")
    client = login(app, "t@example.org")
    page = client.get("/municipios?comunidad=aragon&provincia=08").text
    assert 'value="cataluna" selected' in page and 'data-region="cataluna"' in page
    assert "Página 1 de" in page
    response = client.get("/municipios?q=Allepuz+(Teruel)", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/municipios/44021"
    assert "dos letras" in client.get("/municipios?q=a").text
    assert "Explora por comunidad" in client.get("/municipios").text


def test_town_options_need_one_province_and_follow_the_filters():
    assert town_search.town_options(town_search.read({}), {}, {}) == []
    assert town_search.town_options(town_search.read({"comunidad": "aragon"}), {}, {}) == []   # tres provincias
    rows = town_search.town_options(town_search.read({"provincia": "44", "orden": "grandes", "q": "san"}), {}, {})
    names = [territory.norm(r.town.name) for r in rows]
    assert names == sorted(names) and {r.town.province for r in rows} == {"44"}
    assert "44021" in {r.town.code for r in rows}                  # el texto y el orden no cuentan
    small = town_search.town_options(town_search.read({"provincia": "44", "habitantes": "1000"}), {}, {})
    assert small and len(small) < len(rows) and all(r.town.population < 1000 for r in small)
    madrid = town_search.town_options(town_search.read({"comunidad": "madrid"}), {}, {})
    assert madrid and {r.town.province for r in madrid} == {"28"}  # comunidad de una sola provincia


def test_town_selector_replaces_the_text_box(app):
    add_user(app, "s@example.org", areas="ibiza")
    client = login(app, "s@example.org")
    home = client.get("/municipios").text
    assert 'name="q"' not in home and 'name="municipio"' in home
    assert "Elige antes una provincia" in home
    page = client.get("/municipios?provincia=44").text
    assert '<option value="44021">Allepuz</option>' in page
    response = client.get("/municipios?provincia=44&municipio=44021", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/municipios/44021"
    # un municipio de otra provincia (se cambió la provincia con el anterior aún elegido) no redirige
    assert client.get("/municipios?provincia=50&municipio=44021", follow_redirects=False).status_code == 200
    assert client.get("/municipios?provincia=44&municipio=xx", follow_redirects=False).status_code == 200


def test_balearic_towns_belong_to_their_island():
    menorca = {t.name for t in territory.municipalities().values() if t.area == "menorca"}
    assert menorca == {"Alaior", "Ciutadella de Menorca", "Ferreries", "Maó", "Es Mercadal", "Sant Lluís",
                       "Es Castell", "Es Migjorn Gran"}
    assert territory.get("07065").area == "mallorca"               # Vilafranca de Bonany
