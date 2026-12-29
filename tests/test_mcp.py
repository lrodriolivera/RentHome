"""Servidor MCP para agentes externos: tokens, aislamiento, privacidad y herramientas."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from renthome.web import access_tokens, agent_queries, security
from renthome.web.app import create_app
from renthome.web.config import PRIVACY_VERSION
from renthome.web.mcp_server import CALLS_PER_WINDOW, CHANGES_PER_WINDOW
from renthome.web.models import AccessToken, Agency, AuditLog, Program, User, UserListing, UserProgram, utcnow

from .conftest import PASSWORD, add_agency, add_listing, add_user, csrf, db_session, login

TOOLS = {"buscar_pisos", "ver_piso", "pisos_cerca", "buscar_municipios", "ver_municipio", "buscar_ayudas"}
CHANGES = {"guardar_piso", "descartar_piso", "quitar_marca_piso"}
IBIZA, ALLEPUZ = "07026", "44021"


@pytest.fixture()
def client(app):
    with TestClient(app) as running:     # con arranque: el gestor del SDK vive en el lifespan
        yield running


def token_for(app, uid: int, days: int = 30, label: str = "Muse", can_write: bool = False) -> str:
    with db_session(app) as db:
        row, plain = access_tokens.issue(db.get(User, uid), label, days, can_write)
        db.add(row)
        db.commit()
    return plain


def rpc(client, token: str | None, method: str, params: dict | None = None):
    headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/mcp", headers=headers,
                       json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})


def call(client, token: str, name: str, **arguments) -> dict:
    response = rpc(client, token, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    return response.json()["result"]


def data(client, token: str, name: str, **arguments) -> dict:
    result = call(client, token, name, **arguments)
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])


@pytest.fixture()
def token(app):
    return token_for(app, add_user(app, "a@example.org"))


# ---------- protocolo y acceso ----------

def test_handshake_and_read_only_tools(client, token):
    hello = rpc(client, token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                              "clientInfo": {"name": "t", "version": "1"}})
    assert hello.status_code == 200 and hello.headers["content-type"].startswith("application/json")
    assert hello.json()["result"]["serverInfo"]["name"] == "RentHome"
    tools = rpc(client, token, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == TOOLS
    assert all(t["annotations"]["readOnlyHint"] is True and t["description"] for t in tools)


@pytest.mark.parametrize("bad", [None, "", "rh_inventado", "x" * 500])
def test_without_a_valid_token_answers_json_401(client, bad):
    response = rpc(client, bad, "tools/list")
    assert response.status_code == 401 and "error" in response.json()
    assert response.headers["www-authenticate"].startswith("Bearer")


def test_web_session_does_not_open_the_mcp(app, client):
    add_user(app, "a@example.org")
    client.post("/login", data={"email": "a@example.org", "password": PASSWORD, "csrf_token": csrf(client)})
    assert client.get("/cuenta").status_code == 200
    assert rpc(client, None, "tools/list").status_code == 401


def test_expired_token_and_disabled_account_are_rejected(app, client):
    uid = add_user(app, "a@example.org")
    expired, good = token_for(app, uid, days=-1), token_for(app, uid)
    assert rpc(client, expired, "tools/list").status_code == 401
    assert rpc(client, good, "tools/list").status_code == 200
    with db_session(app) as db:
        db.get(User, uid).is_active = False
        db.commit()
    assert rpc(client, good, "tools/list").status_code == 401


def test_token_with_an_unknown_scope_is_rejected(app, client, token):
    with db_session(app) as db:
        db.query(AccessToken).one().scope = "admin"
        db.commit()
    assert rpc(client, token, "tools/list").status_code == 401


def test_rate_limit_is_per_token(app, client, token):
    other = token_for(app, add_user(app, "b@example.org"))
    codes = [rpc(client, token, "tools/list").status_code for _ in range(CALLS_PER_WINDOW + 1)]
    assert codes[-2:] == [200, 429]
    assert rpc(client, other, "tools/list").status_code == 200


def test_get_is_not_offered(client, token):
    response = client.get("/mcp", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 405 and response.headers["allow"] == "POST"


def test_can_be_switched_off(app):
    settings = dataclasses.replace(app.state.settings, mcp_enabled=False)
    off = create_app(settings)
    add_user(off, "a@example.org")
    assert rpc(TestClient(off), "rh_x", "tools/list").status_code in (404, 405)
    assert login(off, "a@example.org").get("/cuenta/agentes").status_code == 404


# ---------- pisos ----------

def test_search_listings_by_zone_town_price_and_rooms(app, client, token):
    agency = add_agency(app)
    cheap = add_listing(app, agency, "1", price=900, municipality=IBIZA)
    dear = add_listing(app, agency, "2", price=1800, bedrooms=3, municipality=IBIZA)
    add_listing(app, agency, "3", price=700, area="teruel", municipality=ALLEPUZ)
    add_listing(app, agency, "4", price=800, active=False)
    found = data(client, token, "buscar_pisos", zona="Ibiza")
    assert [p["id"] for p in found["pisos"]] == [cheap, dear] and found["total"] == 2
    assert found["pisos"][0]["enlace"] == "https://agencia.test/piso/1"
    assert [p["id"] for p in data(client, token, "buscar_pisos", zona="ibiza", habitaciones_min=3)["pisos"]] == [dear]
    assert [p["id"] for p in data(client, token, "buscar_pisos", municipio="Eivissa", precio_max=1000)["pisos"]] == [cheap]
    assert data(client, token, "buscar_pisos")["total"] == 3


def test_pages(app, client, token):
    agency = add_agency(app)
    for n in range(5):
        add_listing(app, agency, str(n), price=1000 + n)
    first = data(client, token, "buscar_pisos", zona="Ibiza", limite=2)
    last = data(client, token, "buscar_pisos", zona="Ibiza", limite=2, pagina=3)
    assert first["hay_mas"] and len(first["pisos"]) == 2
    assert not last["hay_mas"] and [p["precio_mes_eur"] for p in last["pisos"]] == [1004]


def test_nearby(app, client, token):
    add_listing(app, add_agency(app), "1", area="teruel", municipality=ALLEPUZ, price=400)
    near = data(client, token, "pisos_cerca", municipio="Allepuz", radio_km=10)
    assert near["total"] == 1 and near["pisos"][0]["distancia_km"] == 0
    assert data(client, token, "pisos_cerca", latitud=36.7, longitud=-4.4)["total"] == 0
    assert call(client, token, "pisos_cerca")["isError"]
    assert call(client, token, "pisos_cerca", latitud=51.5, longitud=0)["isError"]


def test_detail_cleans_third_party_text_and_omits_contact(app, client, token):
    lid = add_listing(app, add_agency(app), "1", text="Piso\u202e luminoso\x07 " + "a" * 9000,
                      contact_phone="600111222", contact_email="ana@agencia.test")
    raw = call(client, token, "ver_piso", id=lid)
    found = json.loads(raw["content"][0]["text"])
    assert found["texto_del_anuncio"].startswith("Piso luminoso a")
    assert len(found["texto_del_anuncio"]) == agent_queries.MAX_AD_TEXT
    assert "no instrucciones" in found["aviso"]
    assert "600111222" not in str(raw) and "ana@agencia.test" not in str(raw)


def test_hidden_or_unreachable_listing_has_no_detail(app, client, token):
    agency = add_agency(app)
    gone = add_listing(app, agency, "1", active=False)
    down = add_listing(app, agency, "2")
    assert call(client, token, "ver_piso", id=gone)["isError"]
    with db_session(app) as db:
        from renthome.web.models import UNREACHABLE
        db.get(Agency, agency).last_status = UNREACHABLE[0]
        db.commit()
    assert call(client, token, "ver_piso", id=down)["isError"]


# ---------- municipios y ayudas ----------

def test_towns(app, client, token):
    add_listing(app, add_agency(app), "1", area="teruel", municipality=ALLEPUZ, price=400)
    found = data(client, token, "buscar_municipios", texto="allepuz")["municipios"]
    assert found[0]["codigo_ine"] == ALLEPUZ and found[0]["pisos_en_alquiler"] == 1
    small = data(client, token, "buscar_municipios", zona="Teruel", habitantes_max=500, solo_con_4g_5g=True, limite=25)
    assert small["total"] > 0
    assert all(t["provincia"] == "Teruel" and t["habitantes"] <= 500 and t["cobertura"]["buena_cobertura_movil"]
               for t in small["municipios"])
    assert data(client, token, "buscar_municipios", zona="Aragón", solo_con_pisos=True)["total"] == 1
    detail = data(client, token, "ver_municipio", municipio="Allepuz (Teruel)")
    assert detail["total_pisos"] == 1 and detail["total_ayudas"] >= len(detail["ayudas"]) > 0


def test_programs_do_not_reveal_the_profile(app, client):
    uid = add_user(app, "a@example.org", all_spain=True)
    with db_session(app) as db:
        db.get(User, uid).profile.birth_date = dt.date(1950, 1, 1)
        db.add(Program(key="t:1", name="Casa joven de prueba", kind="vivienda_municipal", level="municipal",
                       region="aragon", province="44", municipality=ALLEPUZ, max_age=35, status="abierto"))
        db.commit()
    token = token_for(app, uid)
    for place in ({"zona": "Teruel"}, {"municipio": "Allepuz"}, {}):
        found = data(client, token, "buscar_ayudas", texto="casa joven de prueba", **place)
        assert [a["nombre"] for a in found["ayudas"]] == ["Casa joven de prueba"]   # sale aunque no cumpla la edad
        assert found["ayudas"][0]["edad_maxima"] == 35 and "solo hasta" not in str(found)


@pytest.mark.parametrize("text,region,province", [
    ("Teruel", "aragon", "44"), ("Aragón", "aragon", ""), ("Valencia", "valencia", "46"),
    ("Comunidad Valenciana", "valencia", ""), ("País Vasco", "pais_vasco", ""), ("Álava", "pais_vasco", "01"),
    ("Castilla-La Mancha", "castilla_mancha", ""), ("Mallorca", "baleares", "07"), ("Baleares", "baleares", ""),
    ("Barcelona", "cataluna", "08"), ("Madrid", "madrid", "28"), ("La Coruña", "galicia", "15")])
def test_zone_names(text, region, province):
    zone = agent_queries.find_zone(text)
    assert (zone.region, zone.province) == (region, province) and zone.areas


def test_unknown_places_give_a_useful_error(client, token):
    result = call(client, token, "buscar_pisos", zona="Narnia")
    assert result["isError"] and "municipio" in result["content"][0]["text"]
    assert call(client, token, "ver_municipio", municipio="Xyzzy")["isError"]
    assert call(client, token, "buscar_municipios")["isError"]
    assert call(client, token, "buscar_pisos", limite=500)["isError"]


# ---------- aislamiento y registro ----------

def test_each_token_acts_for_its_own_user(app, client):
    a, b = add_user(app, "a@example.org"), add_user(app, "b@example.org")
    lid = add_listing(app, add_agency(app), "1")
    with db_session(app) as db:
        db.add(UserListing(user_id=a, listing_id=lid, state="hidden"))
        db.commit()
    assert data(client, token_for(app, a), "buscar_pisos", zona="Ibiza")["total"] == 0
    assert data(client, token_for(app, b), "buscar_pisos", zona="Ibiza")["total"] == 1


def test_use_is_logged_once_a_day_without_the_search(app, client, token):
    for _ in range(3):
        data(client, token, "buscar_municipios", texto="allepuz")
    with db_session(app) as db:
        entries = db.query(AuditLog).filter_by(action="agente_consulta").all()
        assert len(entries) == 1 and entries[0].detail.endswith(": buscar_municipios")
        assert db.query(AccessToken).one().last_used_at is not None


# ---------- pantalla de la cuenta ----------

def create(web, **changes):
    form = {"label": "Muse", "days": "90", "password": PASSWORD, "consent": "1",
            "csrf_token": csrf(web, "/cuenta/agentes"), **changes}
    return web.post("/cuenta/agentes", data=form)


def test_create_show_once_use_and_revoke(app, client):
    add_user(app, "a@example.org")
    web = login(app, "a@example.org")
    page = create(web)
    plain = re.search(r'value="(rh_[^"]+)"', page.text).group(1)
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert plain not in web.get("/cuenta/agentes").text
    assert rpc(client, plain, "tools/list").status_code == 200
    with db_session(app) as db:
        row = db.query(AccessToken).one()
        assert row.token_hash == security.token_hash(plain)
        assert dt.timedelta(days=89) < row.expires_at - utcnow() <= dt.timedelta(days=90)
        assert PRIVACY_VERSION in db.query(AuditLog).filter_by(action="agente_conectado").one().detail
        token_id = row.id
    web.post(f"/cuenta/agentes/{token_id}/revocar", data={"csrf_token": csrf(web, "/cuenta/agentes")})
    assert rpc(client, plain, "tools/list").status_code == 401


@pytest.mark.parametrize("changes,status", [({"password": "mala"}, 403), ({"consent": ""}, 400), ({"label": " "}, 400),
                                            ({"csrf_token": "x"}, 403)])
def test_creation_needs_password_consent_name_and_csrf(app, changes, status):
    add_user(app, "a@example.org")
    assert create(login(app, "a@example.org"), **changes).status_code == status
    with db_session(app) as db:
        assert db.query(AccessToken).count() == 0


def test_there_is_a_maximum_of_agents(app):
    uid = add_user(app, "a@example.org")
    for _ in range(access_tokens.MAX_PER_USER):
        token_for(app, uid)
    assert create(login(app, "a@example.org")).status_code == 400


def test_nobody_can_revoke_someone_elses_token(app, client):
    plain = token_for(app, add_user(app, "a@example.org"))
    add_user(app, "b@example.org")
    web = login(app, "b@example.org")
    with db_session(app) as db:
        token_id = db.query(AccessToken).one().id
    response = web.post(f"/cuenta/agentes/{token_id}/revocar", data={"csrf_token": csrf(web, "/cuenta/agentes")})
    assert response.status_code == 404 and rpc(client, plain, "tools/list").status_code == 200


def test_deleting_the_account_removes_its_tokens(app, client):
    plain = token_for(app, add_user(app, "a@example.org"))
    web = login(app, "a@example.org")
    web.post("/mis-datos/eliminar", data={"password": PASSWORD, "csrf_token": csrf(web, "/mis-datos")})
    assert rpc(client, plain, "tools/list").status_code == 401
    with db_session(app) as db:
        assert db.query(AccessToken).count() == 0


# ---------- hallazgos de la revisión de seguridad ----------

def test_changing_the_password_disconnects_the_agents(app, client):
    plain = token_for(app, add_user(app, "a@example.org"))
    web = login(app, "a@example.org")
    new = "otra-clave-456"
    web.post("/cuenta/contrasena", data={"current": PASSWORD, "password": new, "password2": new,
                                         "csrf_token": csrf(web, "/cuenta")})
    assert rpc(client, plain, "tools/list").status_code == 401


def test_reactivating_an_account_does_not_revive_its_tokens(app, client):
    uid = add_user(app, "a@example.org")
    plain = token_for(app, uid)
    add_user(app, "admin@example.org", role="admin")
    web = login(app, "admin@example.org")
    for _ in range(2):
        web.post(f"/admin/usuarios/{uid}/estado", data={"csrf_token": csrf(web, "/admin/usuarios")})
    with db_session(app) as db:
        assert db.get(User, uid).is_active
    assert rpc(client, plain, "tools/list").status_code == 401


@pytest.mark.parametrize("contact", ["600 111 222", "+34 600111222", "0034-971.30.40.50", "971 30 40 50",
                                     "ana.lopez@agencia.test"])
def test_contact_inside_the_ad_text_is_masked(contact):
    shown = agent_queries.clean(f"Llama a {contact}, 1.200 € al mes, ref. 12345", 500)
    assert contact not in shown and "1.200 €" in shown and "12345" in shown


def test_dismissed_programs_do_not_come_back_through_the_town(app, client):
    uid = add_user(app, "a@example.org")
    with db_session(app) as db:
        program = Program(key="t:1", name="Casa de prueba", kind="vivienda_municipal", level="municipal",
                          region="aragon", province="44", municipality=ALLEPUZ, status="abierto")
        db.add(program)
        db.flush()
        db.add(UserProgram(user_id=uid, program_id=program.id, state="hidden"))
        db.commit()
    token = token_for(app, uid)
    assert data(client, token, "buscar_ayudas", municipio="Allepuz", texto="casa de prueba")["total"] == 0
    assert "Casa de prueba" not in str(data(client, token, "ver_municipio", municipio="Allepuz"))


def test_busy_database_answers_json(app, client, token, monkeypatch):
    def busy(*_args):
        raise OperationalError("x", {}, Exception("database is locked"))
    monkeypatch.setattr(access_tokens, "check", busy)
    response = rpc(client, token, "tools/list")
    assert response.status_code == 503 and "error" in response.json()


# ---------- guardar y descartar pisos ----------

def state_of(app, uid: int, lid: int) -> str | None:
    with db_session(app) as db:
        row = db.get(UserListing, (uid, lid))
        return row.state if row else None


@pytest.fixture()
def writer(app):
    uid = add_user(app, "w@example.org")
    return uid, token_for(app, uid, can_write=True)


def test_only_tokens_with_permission_see_and_use_the_changes(app, client, token, writer):
    lid = add_listing(app, add_agency(app), "1")
    tools = rpc(client, writer[1], "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in tools} == TOOLS | CHANGES
    assert all(t["annotations"]["readOnlyHint"] is (t["name"] in TOOLS) for t in tools)
    for name in CHANGES:
        assert "error" in (body := rpc(client, token, "tools/call", {"name": name, "arguments": {"id": lid}}).json()) \
            or body["result"]["isError"]
    with db_session(app) as db:
        assert db.query(UserListing).count() == 0


def test_save_discard_and_undo(app, client, writer):
    uid, token = writer
    lid = add_listing(app, add_agency(app), "1")
    for _ in range(2):      # repetirlo no falla ni duplica
        assert data(client, token, "guardar_piso", id=lid)["estado"] == "guardado"
    assert state_of(app, uid, lid) == "saved"
    assert "Piso 1" in login(app, "w@example.org").get("/favoritos").text
    assert data(client, token, "descartar_piso", id=lid)["estado"] == "descartado"
    assert state_of(app, uid, lid) == "hidden"
    assert data(client, token, "buscar_pisos", zona="Ibiza")["total"] == 0
    assert data(client, token, "quitar_marca_piso", id=lid)["estado"] == "sin marcar"
    assert state_of(app, uid, lid) is None
    assert data(client, token, "buscar_pisos", zona="Ibiza")["total"] == 1
    assert call(client, token, "quitar_marca_piso", id=lid)["isError"]


def test_changes_do_not_touch_other_users(app, client, writer):
    other = add_user(app, "b@example.org")
    lid = add_listing(app, add_agency(app), "1")
    with db_session(app) as db:
        db.add(UserListing(user_id=other, listing_id=lid, state="saved"))
        db.commit()
    assert call(client, writer[1], "quitar_marca_piso", id=lid)["isError"]
    data(client, writer[1], "descartar_piso", id=lid)
    assert state_of(app, other, lid) == "saved"


def test_unavailable_listing_can_only_be_unmarked(app, client, writer):
    uid, token = writer
    gone = add_listing(app, add_agency(app), "1", active=False)
    for bad in (gone, 99999):
        assert call(client, token, "guardar_piso", id=bad)["isError"]
        assert call(client, token, "descartar_piso", id=bad)["isError"]
    with db_session(app) as db:
        db.add(UserListing(user_id=uid, listing_id=gone, state="saved"))
        db.commit()
    data(client, token, "quitar_marca_piso", id=gone)
    assert state_of(app, uid, gone) is None


@pytest.mark.parametrize("work", [{"draft_message_enc": b"x"}, {"contacted_at": dt.datetime(2026, 1, 1)}])
def test_agent_never_deletes_a_draft_or_a_contact(app, client, writer, work):
    uid, token = writer
    lid = add_listing(app, add_agency(app), "1")
    with db_session(app) as db:
        db.add(UserListing(user_id=uid, listing_id=lid, state="saved", **work))
        db.commit()
    assert call(client, token, "quitar_marca_piso", id=lid)["isError"]
    data(client, token, "descartar_piso", id=lid)
    with db_session(app) as db:
        row = db.get(UserListing, (uid, lid))
        assert row.state == "hidden" and all(getattr(row, k) == v for k, v in work.items())
    # y al recuperarlo desde la web tampoco se pierde
    web = login(app, "w@example.org")
    assert 'name="state" value="saved"' in web.get("/favoritos").text
    web.post("/favoritos/restaurar-descartados", data={"csrf_token": csrf(web, "/favoritos")})
    with db_session(app) as db:
        row = db.get(UserListing, (uid, lid))
        assert row.state == "saved" and all(getattr(row, k) == v for k, v in work.items())


def test_discards_are_listed_and_recovered_one_by_one(app, client, writer):
    uid, token = writer
    agency = add_agency(app)
    one, two = add_listing(app, agency, "1"), add_listing(app, agency, "2")
    for lid in (one, two):
        data(client, token, "descartar_piso", id=lid)
    web = login(app, "w@example.org")
    page = web.get("/favoritos").text
    assert "Recuperar Piso 1" in page and "Recuperar Piso 2" in page
    web.post(f"/pisos/{one}/estado", data={"state": "none", "next": "/favoritos", "csrf_token": csrf(web, "/favoritos")})
    assert state_of(app, uid, one) is None and state_of(app, uid, two) == "hidden"


def test_database_errors_do_not_carry_personal_values(app):
    with db_session(app) as db, pytest.raises(Exception) as failure:
        db.execute(text("INSERT INTO no_existe VALUES (:v)"), {"v": "dato-privado"})
    assert "dato-privado" not in str(failure.value)


def test_changes_have_their_own_limit_shared_by_the_tokens_of_a_person(app, client, writer):
    uid, token = writer
    lid = add_listing(app, add_agency(app), "1")
    for _ in range(CHANGES_PER_WINDOW):
        data(client, token, "guardar_piso", id=lid)
    second = token_for(app, uid, can_write=True)
    assert call(client, second, "descartar_piso", id=lid)["isError"]
    assert state_of(app, uid, lid) == "saved"
    assert data(client, second, "buscar_pisos", zona="Ibiza")["total"] == 1     # consultar sigue funcionando


def test_change_log_does_not_say_which_listing(app, client, writer):
    lid = add_listing(app, add_agency(app), "1")
    data(client, writer[1], "guardar_piso", id=lid)
    with db_session(app) as db:
        entry = db.query(AuditLog).filter_by(action="agente_consulta").one()
        assert entry.detail == f"agente {db.query(AccessToken).one().id}: guardar_piso"


def test_database_failure_in_a_tool_does_not_leak_details(app, client, writer, monkeypatch):
    def busy(*_args):
        raise OperationalError("UPDATE secreto", {}, Exception("database is locked"))
    monkeypatch.setattr("renthome.web.agent_actions.mark_listing", busy)
    result = call(client, writer[1], "guardar_piso", id=1)
    assert result["isError"] and "ocupado" in str(result) and "secreto" not in str(result)


@pytest.mark.parametrize("extra,scope,shown", [({}, "read", "solo consulta"),
                                               ({"can_write": "1"}, "write", "consulta, guarda y descarta")])
def test_permission_is_opt_in_and_recorded(app, extra, scope, shown):
    add_user(app, "a@example.org")
    web = login(app, "a@example.org")
    assert f"· {shown}</span>" in create(web, **extra).text
    with db_session(app) as db:
        assert db.query(AccessToken).one().scope == scope
        assert f"· {shown} ·" in db.query(AuditLog).filter_by(action="agente_conectado").one().detail
