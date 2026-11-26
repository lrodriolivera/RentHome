"""Geoapify Places + Place Details como fuente de webs de inmobiliarias, sin pasar del cupo gratuito."""
from __future__ import annotations

import pytest

from renthome.web import agency_finder
from renthome.web.agency_finder import GeoapifyPlaces, PeriodBudget
from renthome.web.area_sources import AreaSources, SourceError
from renthome.web.models import AppState

from .conftest import db_session
from .test_agency_finder import CENTER, OSM_AGENCIES
from .test_area_report import FakeHTTP, FakeResponse

SEARCH = {"features": [
    {"properties": {"place_id": "p1"}},
    {"properties": {"place_id": "p2"}},
    {"properties": {"place_id": "p3"}},
    {"properties": {}},  # sin place_id: se ignora
]}
DETAILS = {
    "p1": {"features": [{"properties": {"website": "https://www.granvista.es/"}}]},
    "p2": {"features": [{"properties": {"website": "https://www.illesrent.com/"}}]},
    "p3": {"features": [{"properties": {}}]},  # sin website: se descarta
}


def details_response(url, kwargs):
    return FakeResponse(200, DETAILS.get(kwargs["params"]["id"], {"features": []}))


class Budget:
    def __init__(self, left: int) -> None:
        self.left, self.taken = left, 0

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left, self.taken = self.left - 1, self.taken + 1
        return True


def places(http: FakeHTTP, budget=None) -> GeoapifyPlaces:
    return GeoapifyPlaces("clave-geoapify", budget or Budget(10), http)


def http_with(search=None, details=None) -> FakeHTTP:
    return FakeHTTP({"v2/places": search or FakeResponse(200, SEARCH),
                      "v2/place-details": details or details_response})


# ---------- cliente ----------

def test_disabled_without_key(monkeypatch):
    monkeypatch.delenv("RENTHOME_GEOAPIFY_KEY", raising=False)
    assert GeoapifyPlaces.from_env(None) is None


def test_asks_the_detail_of_each_place_found_in_the_area():
    http = http_with()
    urls = places(http).search("mallorca")
    assert urls == ["https://www.granvista.es/", "https://www.illesrent.com/"]
    url, kwargs = http.calls[0]
    assert url == agency_finder.GEOAPIFY_PLACES_URL
    assert kwargs["params"]["categories"] == "office.estate_agent"
    assert kwargs["params"]["filter"] == "rect:2.3,39.25,3.5,39.97"
    assert kwargs["params"]["apiKey"] == "clave-geoapify"
    detail_ids = {kw["params"]["id"] for u, kw in http.calls if "place-details" in u}
    assert detail_ids == {"p1", "p2", "p3"}


def test_errors_are_reported_without_the_key():
    http = http_with(search=FakeResponse(403, {"message": "Invalid apiKey"}))
    with pytest.raises(SourceError) as exc:
        places(http).search("ibiza")
    assert "403" in str(exc.value) and "clave-geoapify" not in str(exc.value)


def test_no_search_when_the_daily_budget_is_spent():
    http = http_with()
    with pytest.raises(SourceError) as exc:
        places(http, Budget(0)).search("ibiza")
    assert "agotado" in str(exc.value) and http.calls == []


def test_a_failing_detail_is_skipped_not_fatal():
    http = http_with(details=FakeResponse(500, {}))
    assert places(http).search("mallorca") == []


def test_stops_asking_details_once_the_daily_budget_runs_out():
    budget = Budget(2)  # 1 para la búsqueda, 1 para el primer detalle
    urls = places(http_with(), budget).search("mallorca")
    assert urls == ["https://www.granvista.es/"]
    assert budget.taken == 2


# ---------- contador diario ----------

def test_daily_budget_counts_in_the_database(app):
    budget = PeriodBudget(app.state.session_factory, "geoapify", limit=2, period=lambda: "2026-11-20")
    assert [budget.take(), budget.take(), budget.take()] == [True, True, False]
    with db_session(app) as db:
        assert db.get(AppState, "geoapify:2026-11-20").value == "2"
    assert budget.used() == 2
    next_day = PeriodBudget(app.state.session_factory, "geoapify", limit=2, period=lambda: "2026-11-21")
    assert next_day.take() is True


def test_daily_limit_never_exceeds_the_free_cap(monkeypatch):
    monkeypatch.setenv("RENTHOME_GEOAPIFY_KEY", "clave")
    monkeypatch.setenv("RENTHOME_GEOAPIFY_DAILY", "5000")
    geoapify = GeoapifyPlaces.from_env(None)
    assert geoapify.budget.limit == agency_finder.GEOAPIFY_FREE_DAILY
    monkeypatch.setenv("RENTHOME_GEOAPIFY_DAILY", "100")
    assert GeoapifyPlaces.from_env(None).budget.limit == 100


# ---------- dentro del buscador ----------

def finder(budget=None) -> tuple[agency_finder.AgencyFinder, FakeHTTP]:
    http = FakeHTTP({"nominatim": FakeResponse(200, CENTER), "overpass": FakeResponse(200, OSM_AGENCIES),
                     "v2/places": FakeResponse(200, SEARCH), "v2/place-details": details_response})
    return agency_finder.AgencyFinder(AreaSources(http), geoapify=places(http, budget)), http


def test_town_search_uses_one_geoapify_search_and_its_details():
    budget = Budget(10)
    search, http = finder(budget)
    found = search.find("ibiza", "Sant Antoni de Portmany")
    assert (found.osm, found.web) == (2, 2)
    assert "https://www.granvista.es" in found.sites and "https://www.illesrent.com" in found.sites
    assert budget.taken == 4  # 1 búsqueda + 3 detalles (p1, p2, p3)
    assert search.web_search_ready and "Geoapify" in search.web_sources


def test_spent_budget_is_a_note_not_a_failure():
    search, _ = finder(Budget(0))
    found = search.find("ibiza", "Sant Antoni de Portmany")
    assert found.osm == 2 and found.web == 0 and "agotado" in found.notes
