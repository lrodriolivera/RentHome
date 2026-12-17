"""Webs caídas: el aviso dice que no responden y se siguen reintentando una vez por semana."""
from __future__ import annotations

import datetime as dt

from renthome.crawl import NO_DETAILS, empty_error
from renthome.web.crawl_service import crawl_agency
from renthome.web.models import Agency, utcnow
from renthome.web.worker import MAX_CONSECUTIVE_FAILURES, stale_agencies

from .conftest import add_agency, clear_agencies, db_session

LIST_URL = "https://agencia.test/alquiler"


class DownFetcher:
    """Simula una web que responde con error del servidor en todas sus páginas."""

    def __init__(self, status: int = 500):
        self.failures: dict[str, str] = {}
        self.pages: dict[str, str] = {}  # vacío: ninguna página responde
        self.status = status

    def get(self, url: str, render: bool = False) -> str | None:
        self.failures[url] = f"HTTP {self.status}"
        return self.pages.get(url)

    def render(self, url: str):
        return self.get(url, render=True)

    def render_available(self) -> bool:
        return False


class EmptyFetcher(DownFetcher):
    """La web responde pero ya no hay enlaces que casen con el patrón."""

    def get(self, url: str, render: bool = False):
        return "<html><body><p>Nada por aquí</p></body></html>"


def test_down_site_is_reported_as_not_responding(app):
    agency = add_agency(app)
    result = crawl_agency(app.state.session_factory, agency, DownFetcher())
    assert result.error == "la web no responde (HTTP 500); se reintentará"
    with db_session(app) as db:
        assert db.get(Agency, agency).consecutive_failures == 1


def test_changed_site_keeps_the_layout_warning(app):
    agency = add_agency(app)
    result = crawl_agency(app.state.session_factory, agency, EmptyFetcher())
    assert result.error == NO_DETAILS


def test_empty_error_needs_every_start_page_to_fail():
    fetcher = DownFetcher()
    fetcher.failures = {"https://a.test/1": "HTTP 500"}
    src = {"start_urls": ["https://a.test/1", "https://a.test/2"]}
    assert empty_error(fetcher, src) == NO_DETAILS
    fetcher.failures["https://a.test/2"] = "ConnectionError"
    assert empty_error(fetcher, src).startswith("la web no responde (HTTP 500)")


def test_empty_error_with_fetcher_without_failures():
    assert empty_error(object(), {"start_urls": ["https://a.test/"]}) == NO_DETAILS


def _set(app, agency: int, failures: int, days_ago: float) -> None:
    with db_session(app) as db:
        a = db.get(Agency, agency)
        a.consecutive_failures = failures
        a.last_crawled_at = utcnow() - dt.timedelta(days=days_ago)
        db.commit()


def test_failing_agency_is_retried_weekly_by_the_scheduler(app):
    clear_agencies(app)
    agency = add_agency(app)
    _set(app, agency, MAX_CONSECUTIVE_FAILURES, days_ago=3)
    with db_session(app) as db:
        assert stale_agencies(db, None, 24, include_failing=False) == []
        assert [a.id for a in stale_agencies(db, None, 24, include_failing=True)] == [agency]
    _set(app, agency, MAX_CONSECUTIVE_FAILURES, days_ago=8)
    with db_session(app) as db:
        assert [a.id for a in stale_agencies(db, None, 24, include_failing=False)] == [agency]


def test_healthy_agency_keeps_the_normal_interval(app):
    clear_agencies(app)
    agency = add_agency(app)
    _set(app, agency, MAX_CONSECUTIVE_FAILURES - 1, days_ago=2)
    with db_session(app) as db:
        assert [a.id for a in stale_agencies(db, None, 24, include_failing=False)] == [agency]


# ---------- anuncios de una inmobiliaria con la web caída ----------

def _mark_down(app, agency: int, down: bool) -> None:
    with db_session(app) as db:
        db.get(Agency, agency).last_status = "la web no responde (HTTP 500); se reintentará" if down else ""
        db.commit()


def test_listings_of_a_down_site_are_hidden_until_it_answers(app):
    from renthome.web import territory

    from .conftest import add_listing, add_user, csrf, login

    town = territory.resolve("Eivissa")
    healthy, down = add_agency(app, name="Sana"), add_agency(app, name="Caída")
    add_listing(app, healthy, "1", title="Piso de la sana", municipality=town.code)
    saved = add_listing(app, down, "2", title="Piso de la caída", municipality=town.code)
    add_user(app, "ana@example.org", areas="ibiza", max_price=2000)
    client = login(app, "ana@example.org")
    client.post(f"/pisos/{saved}/estado", data={"state": "saved", "next": "/pisos", "csrf_token": csrf(client, "/pisos")})

    _mark_down(app, down, True)
    page, town_page = client.get("/pisos").text, client.get(f"/municipios/{town.code}").text
    assert "Piso de la sana" in page and "Piso de la caída" not in page
    assert "Piso de la sana" in town_page and "Piso de la caída" not in town_page
    favourites = client.get("/favoritos").text  # lo guardado se conserva, con el aviso
    assert "Piso de la caída" in favourites and "web de la inmobiliaria caída" in favourites

    _mark_down(app, down, False)  # primer rastreo bueno: vuelven solos
    assert "Piso de la caída" in client.get("/pisos").text


def test_a_changed_site_does_not_hide_its_listings(app):
    from .conftest import add_listing, add_user, login

    agency = add_agency(app)
    add_listing(app, agency, "1", title="Piso visible")
    with db_session(app) as db:
        db.get(Agency, agency).last_status = NO_DETAILS
        db.commit()
    add_user(app, "ana@example.org", areas="ibiza", max_price=2000)
    assert "Piso visible" in login(app, "ana@example.org").get("/pisos").text
