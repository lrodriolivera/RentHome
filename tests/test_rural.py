"""España rural: territorio, criterios nacionales, oportunidades, fuentes semanales y contacto."""
from __future__ import annotations

import datetime as dt

import pytest
from starlette.datastructures import MultiDict

from renthome.web import contact, criteria, forms, opportunity_sources, programs, rural, territory
from renthome.web.models import Listing, Program, SavedSearch, User, UserListing, UserProgram

from .conftest import add_agency, add_listing, add_user, csrf, db_session, login

TODAY = dt.date(2026, 12, 17)


# ---------- territorio ----------

def test_all_municipalities_load_with_province_and_area():
    towns = territory.municipalities()
    assert len(towns) == 8132
    assert territory.get("44021").name == "Allepuz" and territory.get("44021").area == "teruel"
    assert territory.get("07026").area == "ibiza"           # Eivissa sigue en su isla
    assert territory.get("08019").area == "barcelona"
    assert territory.get("08101").area == "barcelona_area"  # L'Hospitalet
    assert territory.get("28127").name == "Las Rozas de Madrid"


def test_detect_finds_the_town_in_listing_text_and_skips_ambiguous_words():
    assert territory.detect(["Casa en Cangas del Narcea con huerta"], {"33"}).code == "33011"
    assert territory.detect(["Piso en el centro, junto al rio"], {"33"}) is None
    assert territory.detect(["Casa de pueblo en Competa"], {"29"}).name == "Cómpeta"


def test_resolve_accepts_label_name_or_code():
    assert territory.resolve("Allepuz (Teruel)").code == "44021"
    assert territory.resolve("allepuz").code == "44021"
    assert territory.resolve("44021").code == "44021"
    assert territory.resolve("Pueblo Inventado") is None


def test_every_area_belongs_to_a_region():
    for area in territory.area_options():
        assert territory.area_region(area), area
    assert set(territory.region_areas("baleares")) == {"ibiza", "formentera", "mallorca", "menorca"}


# ---------- criterios ----------

def _form(**values) -> MultiDict:
    return MultiDict([(key, item) for key, value in values.items()
                      for item in (value if isinstance(value, list) else [value])])


def test_criteria_accepts_region_national_or_towns():
    values = criteria.read_form(_form(regions="aragon", min_bedrooms="1"))
    assert values["regions"] == "aragon" and values["areas"] == ""
    values = criteria.read_form(_form(all_spain="1", max_population="5000"))
    assert values["all_spain"] is True and values["max_population"] == 5000
    values = criteria.read_form(_form(municipalities="Allepuz (Teruel), Porto (Zamora)"))
    assert values["municipalities"] == "44021,49162"


def test_criteria_rejects_unknown_towns_and_empty_territory():
    with pytest.raises(forms.FormError, match="No encuentro"):
        criteria.read_form(_form(municipalities="Villa Inventada"))
    with pytest.raises(forms.FormError):
        criteria.read_form(_form(min_bedrooms="1"))


def test_search_areas_expands_regions_and_towns():
    class Criteria:
        areas, regions, municipalities, all_spain = "ibiza", "aragon", "49162", None
    areas = criteria.search_areas(Criteria())
    assert {"ibiza", "huesca", "teruel", "zaragoza", "zamora"} <= set(areas)
    Criteria.all_spain = True
    assert criteria.search_areas(Criteria()) is None


# ---------- anuncios en pueblos ----------

def test_national_search_finds_rural_listings_and_filters_by_town_size(app):
    agency = add_agency(app, name="Rural Teruel", areas="teruel")
    add_listing(app, agency, "allepuz", area="teruel", municipality="44021", price=250)
    add_listing(app, agency, "teruel", area="teruel", municipality="44216", price=600)
    add_user(app, "rural@example.org", all_spain=True, max_population=1000, max_price=700, min_bedrooms=1)
    client = login(app, "rural@example.org")
    page = client.get("/pisos").text
    assert "Piso allepuz" in page and "122 hab." in page   # 250 € es plausible en un pueblo
    assert "Piso teruel" not in page                         # Teruel capital supera los 1.000 hab.


def test_cheap_rent_still_discarded_in_the_islands(app):
    agency = add_agency(app)
    add_listing(app, agency, "barato", price=250)
    add_user(app, "isla@example.org", areas="ibiza")
    assert "Piso barato" not in login(app, "isla@example.org").get("/pisos").text


def test_only_towns_limits_results_to_them(app):
    agency = add_agency(app, name="Rural Soria", areas="soria")
    add_listing(app, agency, "uno", area="soria", municipality="42058", price=280)
    add_listing(app, agency, "otro", area="soria", municipality="42173", price=500)
    add_user(app, "pueblo@example.org", municipalities="42058")
    page = login(app, "pueblo@example.org").get("/pisos").text
    assert "Piso uno" in page and "Piso otro" not in page and "en tu pueblo" in page


def test_rural_crawl_extracts_town_contact_and_keeps_cheap_rent():
    from renthome.web.crawl_service import build_fields
    html = """<html><head><title>Casa en alquiler en Allepuz</title></head><body>
      <h1>Casa en alquiler en Allepuz</h1><p>Alquiler de larga duración. 3 habitaciones. 250 €/mes.</p>
      <a href="tel:+34 978 12 34 56">Llamar</a><a href="mailto:info@rural.test">Escribir</a></body></html>"""
    values = build_fields(html, "https://rural.test/casa-allepuz", "Rural", ["teruel"], True, None)
    assert values["municipality"] == "44021" and values["area"] == "teruel" and values["place"] == "Allepuz"
    assert values["contact_phone"] == "978123456" and values["contact_email"] == "info@rural.test"
    assert values["eligible"], values["notes"]


def test_backfill_sets_town_on_old_listings(app):
    agency = add_agency(app, name="Rural Asturias", areas="asturias")
    lid = add_listing(app, agency, "vieja", area="asturias", title="Piso en Cangas del Narcea")
    with db_session(app) as db:
        assert rural.backfill_municipalities(db) == 1
        db.commit()
        assert db.get(Listing, lid).municipality == "33011"


# ---------- contacto ----------

def test_contact_extract_prefers_links_and_own_domain():
    html = '<a href="https://wa.me/34600112233">WhatsApp</a><p>Escríbenos a otro@gmail.com o hola@agencia.es</p>'
    assert contact.extract(html, "https://www.agencia.es/piso/1") == ("600112233", "hola@agencia.es")
    assert contact.extract("<p>Tel. 975 35 50 29</p>") == ("975355029", None)


def test_contact_links_only_offer_whatsapp_for_mobiles():
    mobile = contact.links("600112233", "a@b.es", "https://x.es", "Asunto", "Hola")
    assert mobile.whatsapp_href.startswith("https://wa.me/34600112233") and mobile.mail_href.startswith("mailto:a@b.es")
    landline = contact.links("975355029", None, "", "Asunto", "Hola")
    assert landline.tel_href == "tel:+34975355029" and not landline.whatsapp_href and not landline.mail_href


def test_contact_page_and_mark_contacted(app):
    agency = add_agency(app)
    lid = add_listing(app, agency, "contacto", contact_phone="600112233", contact_email="info@agencia.test")
    uid = add_user(app, "c@example.org", areas="ibiza")
    client = login(app, "c@example.org")
    page = client.get(f"/pisos/{lid}/contactar").text
    assert "wa.me/34600112233" in page and "mailto:info@agencia.test" in page and "Piso contacto" in page
    token = csrf(client, f"/pisos/{lid}/contactar")
    assert client.post(f"/pisos/{lid}/contactado", data={"csrf_token": token}, follow_redirects=False).status_code == 303
    with db_session(app) as db:
        state = db.get(UserListing, (uid, lid))
        assert state.contacted_at is not None and state.state == "saved"


# ---------- oportunidades ----------

def test_seed_file_loads_completely(app):
    with db_session(app) as db:
        assert db.query(Program).filter(Program.origin == "seed").count() >= 150
        assert db.query(Program).filter(Program.municipality == "44021").count() >= 1   # Allepuz


def _program(db, **fields) -> Program:
    values = {"key": f"t:{fields.get('name', 'x')}", "name": "Vivienda en Allepuz", "kind": "vivienda_municipal",
              "level": "municipal", "region": "aragon", "province": "44", "municipality": "44021",
              "status": "abierto", "origin": "bop", **fields}
    program = Program(**values)
    db.add(program)
    db.commit()
    return program


def test_programs_follow_the_search_territory_and_profile(app):
    uid = add_user(app, "p@example.org", regions="aragon")
    with db_session(app) as db:
        db.query(Program).delete()
        _program(db, name="Aragón joven", max_age=35)
        _program(db, name="Galicia", region="galicia", province="27", municipality="27028")
        _program(db, name="Estatal", region="", province="", municipality="", level="estatal", kind="fiscal")
        user = db.get(User, uid)
        user.profile.birth_date = dt.date(1980, 1, 1)
        db.commit()
        names = [m.program.name for m in programs.find(db, user, programs.Filters(), TODAY)]
        assert names == ["Estatal"] or set(names) == {"Estatal"}   # la de jóvenes no encaja por edad
        names = [m.program.name for m in programs.find(db, user, programs.Filters(only_fit=False), TODAY)]
        assert "Aragón joven" in names and "Galicia" not in names
        names = [m.program.name for m in programs.find(db, user, programs.Filters(mine=False, only_fit=False), TODAY)]
        assert "Galicia" in names


def test_expire_closes_programs_past_deadline(app):
    with db_session(app) as db:
        program = _program(db, name="Caducada", deadline=TODAY - dt.timedelta(days=1))
        assert programs.expire(db, TODAY) >= 1
        assert program.status == "cerrado"


def test_fiscal_programs_apply_only_below_population_threshold(app):
    with db_session(app) as db:
        db.query(Program).delete()
        _program(db, name="Deducción pueblos", kind="fiscal", level="autonomico", province="", municipality="",
                 max_population=5000, status="vigente")
        small = [p.name for p in programs.for_town(db, territory.get("44021"))]
        capital = [p.name for p in programs.for_town(db, territory.get("44216"))]
        assert "Deducción pueblos" in small and "Deducción pueblos" not in capital


def test_opportunity_pages_contact_and_states(app):
    uid = add_user(app, "o@example.org", regions="aragon")
    with db_session(app) as db:
        program = _program(db, name="Casa municipal", contact_phone="978800001", contact_email="ayto@allepuz.test",
                           aid="120 €/mes")
        pid = program.id
    client = login(app, "o@example.org")
    assert "Casa municipal" in client.get("/pueblos").text
    detail = client.get(f"/pueblos/{pid}").text
    assert "tel:+34978800001" in detail and "mailto:ayto@allepuz.test" in detail and "120 €/mes" in detail
    token = csrf(client, f"/pueblos/{pid}")
    client.post(f"/pueblos/{pid}/estado", data={"csrf_token": token, "state": "contacted", "next": "/pueblos"})
    client.post(f"/pueblos/{pid}/estado", data={"csrf_token": token, "state": "saved", "next": "/pueblos"})
    with db_session(app) as db:
        state = db.get(UserProgram, (uid, pid))
        assert state.state == "saved" and state.contacted_at is not None
    client.post(f"/pueblos/{pid}/estado", data={"csrf_token": token, "state": "hidden", "next": "/pueblos"})
    assert "Casa municipal" not in client.get("/pueblos").text


def test_town_pages_and_lookup(app):
    add_user(app, "m@example.org", areas="ibiza")
    client = login(app, "m@example.org")
    page = client.get("/municipios/44021").text
    assert "Allepuz" in page and "122" in page
    assert client.get("/municipios/99999").status_code == 404
    assert "Allepuz" in client.get("/municipios?provincia=44&habitantes=1000").text
    assert client.get("/api/municipios?q=allep").json()[0]["code"] == "44021"


def test_national_search_from_profile(app):
    uid = add_user(app, "n@example.org", areas="ibiza")
    with db_session(app) as db:
        user = db.get(User, uid)
        user.profile.net_monthly_income, user.profile.adults, user.profile.children = 2000, 2, 1
        db.commit()
    client = login(app, "n@example.org")
    response = client.post("/busquedas/nacional", data={"csrf_token": csrf(client, "/pisos"), "max_population": "10000"},
                           follow_redirects=False)
    assert response.status_code == 303
    with db_session(app) as db:
        search = db.query(SavedSearch).filter(SavedSearch.user_id == uid).one()
        assert search.all_spain and search.max_price == 700 and search.min_bedrooms == 2
        assert search.max_population == 10000 and search.wanted_services == "educacion"


def test_admin_opportunities_requires_admin_and_can_review(app):
    add_user(app, "u@example.org")
    add_user(app, "admin@example.org", role="admin")
    assert login(app, "u@example.org").get("/admin/oportunidades").status_code == 404
    with db_session(app) as db:
        pid = _program(db, name="Revisar").id
    admin = login(app, "admin@example.org")
    assert "Revisar" in admin.get("/admin/oportunidades").text
    token = csrf(admin, "/admin/oportunidades")
    admin.post(f"/admin/oportunidades/{pid}", data={"csrf_token": token, "status": "descartado", "newcomer_ok": "no"})
    with db_session(app) as db:
        program = db.get(Program, pid)
        assert program.status == "descartado" and program.reviewed


def test_export_includes_opportunity_states(app):
    uid = add_user(app, "e@example.org")
    with db_session(app) as db:
        pid = _program(db, name="Exportable").id
        db.add(UserProgram(user_id=uid, program_id=pid, state="saved"))
        db.commit()
    client = login(app, "e@example.org")
    import io
    import json
    import zipfile
    response = client.post("/mis-datos/exportar", data={"csrf_token": csrf(client, "/mis-datos")})
    data = json.loads(zipfile.ZipFile(io.BytesIO(response.content)).read("mis-datos.json"))
    assert data["oportunidades_guardadas_o_contactadas"][0]["oportunidad"] == "Exportable"


# ---------- fuentes semanales (sin red) ----------

BDNS_DETAIL = {
    "codigoBDNS": "946826", "descripcion": "Ayudas al alquiler de vivienda para nuevos pobladores en Allepuz",
    "descripcionFinalidad": "Acceso a la vivienda y fomento de la edificación",
    "organo": {"nivel1": "LOCAL", "nivel2": "ALLEPUZ", "nivel3": "AYUNTAMIENTO DE ALLEPUZ"},
    "tiposBeneficiarios": [{"descripcion": "PERSONAS FÍSICAS QUE NO DESARROLLAN ACTIVIDAD ECONÓMICA"}],
    "regiones": [{"descripcion": "ES242 - Teruel"}], "abierto": True, "fechaFinSolicitud": "2027-01-15",
    "presupuestoTotal": 12000.0, "sedeElectronica": "https://allepuz.sedelectronica.es/", "fechaRecepcion": "2026-12-01",
}


def test_bdns_detail_becomes_a_municipal_opportunity():
    key, values = opportunity_sources.bdns_program(BDNS_DETAIL, TODAY)
    assert key == "bdns:946826"
    assert values["municipality"] == "44021" and values["province"] == "44" and values["region"] == "aragon"
    assert values["status"] == "abierto" and values["kind"] == "ayuda_vivienda" and values["level"] == "municipal"
    assert values["deadline"] == dt.date(2027, 1, 15) and "12.000" in values["aid"]


def test_bdns_ignores_calls_not_for_individuals_or_unrelated():
    companies = {**BDNS_DETAIL, "tiposBeneficiarios": [{"descripcion": "PYME Y PERSONAS FÍSICAS QUE DESARROLLAN ACTIVIDAD"}]}
    assert opportunity_sources.bdns_program(companies, TODAY) is None
    cattle = {**BDNS_DETAIL, "descripcion": "Ayudas a la ganadería extensiva en zonas de despoblación"}
    assert opportunity_sources.bdns_program(cattle, TODAY) is None


BOP_TEXT = """Núm. 138
Pág. 4389
BOPSO-138-02122026
  Boletín Oficial de la Provincia de Soria
Miércoles, 2 de diciembre de 2026
CASTILLEJO DE ROBLEDO
De conformidad con el Acuerdo de Pleno se efectúa convocatoria de contratación de arrendamiento de vivienda
Calle Gregoria Arranz, 9. Se podrán presentar propuestas hasta las 23:59h del 11 de diciembre de 2026.
4. Importe 3240,00 euros anuales. Familias con hijos menores: 2 puntos. Teléfono 975 35 50 29."""


def test_bop_notice_is_summarised_with_rent_deadline_and_phone():
    values = opportunity_sources.bop_program(BOP_TEXT, "https://bop.test/1", None, dt.date(2026, 12, 5))
    assert values["municipality"] == "42058" and values["aid"].startswith("270 €/mes")
    assert values["deadline"] == dt.date(2026, 12, 11) and values["status"] == "abierto"
    assert values["opens"] == dt.date(2026, 12, 2) and values["contact_phone"] == "975355029"
    assert values["needs_children"]
    late = opportunity_sources.bop_program(BOP_TEXT, "https://bop.test/1", None, TODAY)
    assert late["status"] == "cerrado"


def test_bop_ignores_notices_from_other_bodies_or_not_about_housing():
    other = BOP_TEXT.replace("CASTILLEJO DE ROBLEDO", "DIPUTACIÓN PROVINCIAL DE SORIA")
    assert opportunity_sources.bop_program(other, "u", None, TODAY) is None
    assert opportunity_sources.bop_program("CALATAÑAZOR\nOrdenanza de basuras", "u", None, TODAY) is None


def test_bop_deadline_in_business_days():
    text = BOP_TEXT.replace("hasta las 23:59h del 11 de diciembre de 2026", "en el plazo de diez días hábiles")
    values = opportunity_sources.bop_program(text, "u", None, dt.date(2026, 12, 5))
    assert values["deadline"] == dt.date(2026, 12, 16)


def test_upsert_respects_admin_review(app):
    with db_session(app) as db:
        program = _program(db, key="bop42:1", name="Original")
        program.reviewed = True
        db.commit()
        assert opportunity_sources._upsert(db, "bop42:1", {"name": "Cambiada"}) == ""
        assert program.name == "Original"


def test_single_province_region_stays_checked_in_form(app):
    add_user(app, "a@example.org", areas="asturias")
    page = login(app, "a@example.org").get("/busqueda").text
    assert 'name="regions" value="asturias" checked' in page


def test_rural_listing_without_term_is_kept_with_warning_but_not_in_islands():
    from renthome.web.crawl_service import build_fields
    html = "<html><body><h1>Piso en alquiler en Cangas del Narcea</h1><p>2 dormitorios. 450 €/mes.</p></body></html>"
    rural_values = build_fields(html, "https://r.test/piso-1", "R", ["asturias"], False, None)
    assert rural_values["eligible"] and "confirmar que es anual" in rural_values["notes"]
    island = build_fields(html.replace("Cangas del Narcea", "Santa Eulària"), "https://r.test/piso-2", "I",
                          ["ibiza"], False, None)
    assert not island["eligible"]
