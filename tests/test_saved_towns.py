"""Guardar municipios y ver cómo es cada uno (el mismo informe que la zona de un piso)."""
from __future__ import annotations

import json

from renthome.web import area_sources, town_report
from renthome.web.models import TownReport, User, UserTown

from .conftest import add_user, csrf, db_session, login
from .test_ai import FakeLLM
from .test_area_report import full_http, story_answer

ALLEPUZ, TERUEL = "44021", "44216"


def save(client, code: str, back: str = "/municipios"):
    return client.post(f"/municipios/{code}/guardar", data={"csrf_token": csrf(client, "/municipios"), "next": back},
                       follow_redirects=False)


def test_saving_a_town_toggles_and_returns_to_the_list(app):
    uid = add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    page = client.get("/municipios?q=allepuz").text
    assert "☆ Guardar" in page and "Explorar la zona" not in page

    response = save(client, ALLEPUZ, "/municipios?q=allepuz")
    assert response.status_code == 303 and response.headers["location"] == "/municipios?q=allepuz"
    page = client.get("/municipios?q=allepuz").text
    assert "★ Guardado" in page and f'href="/municipios/{ALLEPUZ}/zona"' in page
    with db_session(app) as db:
        assert [t.town_code for t in db.get(User, uid).saved_towns] == [ALLEPUZ]

    save(client, ALLEPUZ)
    with db_session(app) as db:
        assert db.query(UserTown).count() == 0


def test_saving_rejects_unknown_towns_and_outside_redirects(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    assert save(client, "99999").status_code == 404
    assert save(client, ALLEPUZ, "https://evil.example").headers["location"] == f"/municipios/{ALLEPUZ}"
    assert client.post(f"/municipios/{ALLEPUZ}/guardar", data={}, follow_redirects=False).status_code == 403


def test_saved_towns_are_private_and_listed_in_favourites(app):
    add_user(app, "a@example.org")
    add_user(app, "b@example.org")
    mine, other = login(app, "a@example.org"), login(app, "b@example.org")
    save(mine, ALLEPUZ)
    save(mine, TERUEL)

    favourites = mine.get("/favoritos").text
    assert "Allepuz" in favourites and "Municipios <span class=\"muted\">(2)</span>" in favourites
    assert favourites.index("Teruel</strong>") < favourites.index("Allepuz</strong>")   # el último guardado, primero
    assert f'href="/municipios/{ALLEPUZ}/zona"' in favourites
    assert "Aún no has guardado ningún municipio" in other.get("/favoritos").text
    assert "★ Guardado" in mine.get(f"/municipios/{ALLEPUZ}").text
    assert "☆ Guardar" in other.get(f"/municipios/{ALLEPUZ}").text


def test_town_report_uses_known_coordinates_and_describes_the_town(app):
    with db_session(app) as db:
        report = TownReport(town_code=ALLEPUZ, requested_by=1)
        db.add(report)
        db.commit()
        report_id = report.id
    http, llm = full_http(), FakeLLM(story_answer)
    town_report.run(app.state.session_factory, report_id, area_sources.AreaSources(http), llm)
    with db_session(app) as db:
        report = db.get(TownReport, report_id)
        facts, story = json.loads(report.facts_json), json.loads(report.story_json)
    assert report.status == "done" and round(report.lat, 1) == 40.5
    assert facts["label"] == "Allepuz, Teruel" and facts["pois"]["super"]["nearest"][0]["name"] == "Spar"
    assert story["resumen"].startswith("Cala tranquila")
    assert "Municipio: Allepuz" in llm.prompts[-1] and "habitantes" in llm.prompts[-1]
    assert not any("nominatim" in url for url, _ in http.calls)      # no hace falta buscarlo en el mapa


def test_town_report_without_ai_still_shows_the_facts(app):
    with db_session(app) as db:
        report = TownReport(town_code=ALLEPUZ, requested_by=1)
        db.add(report)
        db.commit()
        report_id = report.id
    town_report.run(app.state.session_factory, report_id, area_sources.AreaSources(full_http()), None)
    with db_session(app) as db:
        report = db.get(TownReport, report_id)
        assert report.status == "done" and report.facts_json and not report.story_json and "IA" in report.error


def test_town_area_page_requests_and_shows_the_report(app):
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    submitted = []
    app.state.area_runner.submit_job = lambda job, *args: submitted.append(args[1])
    path = f"/municipios/{ALLEPUZ}/zona"
    assert "Investigar la zona" in client.get(path).text

    assert client.post(path, data={"csrf_token": csrf(client, path)}, follow_redirects=False).status_code == 303
    assert len(submitted) == 1 and "Preparando el informe de Allepuz" in client.get(path).text
    client.post(path, data={"csrf_token": csrf(client, path)})          # en marcha: no se repite
    assert len(submitted) == 1

    town_report.run(app.state.session_factory, submitted[0], area_sources.AreaSources(full_http()), FakeLLM(story_answer))
    page = client.get(path).text
    assert "Cómo es Allepuz" in page and "Zona residencial y turística." in page and "Spar" in page
    assert "desde el centro de Allepuz" in page and "/pisos/" not in page.split("<main")[-1].split("Qué hay cerca")[0]


def test_listing_area_page_still_works_after_sharing_the_template(app):
    from .test_area_report import listing_in_cala_llonga
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    listing_id = listing_in_cala_llonga(app)
    page = client.get(f"/pisos/{listing_id}/zona").text
    assert "de la zona del piso" in page and f'action="/pisos/{listing_id}/zona"' in page


def test_saved_towns_leave_with_the_account_and_appear_in_the_export(app):
    uid = add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    save(client, ALLEPUZ)
    export = client.post("/mis-datos/exportar", data={"csrf_token": csrf(client, "/mis-datos")})
    assert b"municipios_guardados" in export.content and ALLEPUZ.encode() in export.content
    with db_session(app) as db:
        db.delete(db.get(User, uid))
        db.commit()
        assert db.query(UserTown).count() == 0


def test_town_report_looks_further_for_essentials_missing_in_the_village(app):
    from .test_area_report import FakeResponse
    far_pharmacy = {"type": "node", "lat": 40.55, "lon": -0.70, "tags": {"amenity": "pharmacy", "name": "Farmacia de la Sierra"}}
    queries = []

    def overpass(url, kw):
        query = kw["data"]["data"]
        queries.append(query)
        wide = "around:10000" in query or "around:30000" in query
        return FakeResponse(200, {"elements": [far_pharmacy] if "around:30000" in query else []
                                  if wide else [{"type": "node", "lat": 40.4913, "lon": -0.7624, "tags": {"amenity": "bar", "name": "Bar La Plaza"}}]})

    with db_session(app) as db:
        report = TownReport(town_code=ALLEPUZ, requested_by=1)
        db.add(report)
        db.commit()
        report_id = report.id
    llm = FakeLLM(story_answer)
    town_report.run(app.state.session_factory, report_id, area_sources.AreaSources(full_http(overpass=overpass)), llm)
    with db_session(app) as db:
        facts = json.loads(db.get(TownReport, report_id).facts_json)
    assert list(facts["further"]) == ["farmacia"] and facts["further"]["farmacia"]["nearest"][0]["name"] == "Farmacia de la Sierra"
    assert len(queries) == 3 and "pharmacy" in queries[2] and "bus_stop" not in queries[1]
    assert "Farmacia de la Sierra a " in llm.prompts[-1] and "sin aparecer en el mapa: supermercados" in llm.prompts[-1]

    add_user(app, "a@example.org")
    page = login(app, "a@example.org").get(f"/municipios/{ALLEPUZ}/zona").text
    assert "lo más cercano:</span> Farmacia de la Sierra" in page
