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
