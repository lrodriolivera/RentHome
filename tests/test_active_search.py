"""Búsqueda activa: al elegir un municipio se releen en ese momento las inmobiliarias de su zona."""
from __future__ import annotations

from sqlalchemy import select

from renthome.web.models import CrawlJob, TownSearch, utcnow

from .conftest import add_agency, add_user, clear_agencies, db_session, login

ALLEPUZ = "44021"
CHOOSE = f"/municipios?provincia=44&municipio={ALLEPUZ}"


def jobs(app) -> list[tuple[int, str]]:
    with db_session(app) as db:
        return [(j.agency_id, j.reason) for j in db.scalars(select(CrawlJob).order_by(CrawlJob.id))]


def test_choosing_a_town_rereads_the_agencies_of_its_zone(app):
    clear_agencies(app)
    local, _other = add_agency(app, "Fincas Teruel", areas="teruel"), add_agency(app, "Ibiza Casa", areas="ibiza")
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    assert client.get(f"/municipios/{ALLEPUZ}").status_code == 200 and jobs(app) == []   # ver la ficha no rastrea
    response = client.get(CHOOSE, follow_redirects=False)
    assert response.status_code == 303 and jobs(app) == [(local, "user")]
    page = client.get(f"/municipios/{ALLEPUZ}").text
    assert "Buscando ahora en 1 inmobiliaria de la zona" in page and 'http-equiv="refresh"' in page
    client.get(CHOOSE, follow_redirects=False)          # ya está en cola: no se duplica
    assert len(jobs(app)) == 1
    with db_session(app) as db:
        assert db.query(TownSearch).count() == 0        # no busca inmobiliarias nuevas: eso sigue siendo manual


def test_agencies_read_a_moment_ago_are_not_read_again(app):
    clear_agencies(app)
    add_agency(app, "Fincas Teruel", areas="teruel", last_crawled_at=utcnow())
    add_user(app, "a@example.org")
    client = login(app, "a@example.org")
    page = client.get(CHOOSE).text
    assert jobs(app) == [] and "Buscando ahora" not in page
    assert "1 inmobiliaria de la zona" in page and "Última lectura" in page
