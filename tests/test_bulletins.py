"""Boletines de provincia: mecanismo común (fechas, duplicados, fallos) y textos en gallego."""
from __future__ import annotations

import datetime as dt

from renthome.web import opportunity_sources as sources
from renthome.web import territory
from renthome.web.bulletin_registry import BULLETINS
from renthome.web.bulletins import Bulletin, Notice
from renthome.web.models import AppState, Program

from .conftest import db_session

TODAY = dt.date(2026, 12, 17)

HOUSING = """Boletín Oficial de la Provincia de Teruel
Lunes, 7 de diciembre de 2026
{town}
Se convoca el arrendamiento de vivienda municipal sita en la Plaza Mayor, 1.
Renta: 150 euros mensuales. Plazo de quince días naturales. Correo: secretaria@{slug}.es"""


class FakeBulletin(Bulletin):
    """Boletín de prueba: anuncios y textos fijos; cuenta descargas y fechas pedidas."""
    province, name = "44", "BOP de Teruel"

    def __init__(self, notices: list[Notice], texts: dict[str, str], fail: bool = False):
        self.notices, self.texts, self.fail = notices, texts, fail
        self.downloaded: list[str] = []
        self.asked: list[tuple[dt.date, dt.date]] = []

    def find(self, session, since, until):
        self.asked.append((since, until))
        if self.fail:
            raise ConnectionError("boletín caído")
        return self.notices

    def text(self, session, notice):
        self.downloaded.append(notice.key)
        return self.texts[notice.key]


def _notice(n: int) -> Notice:
    return Notice(key=f"bop44:{n}", url=f"https://bop.test/{n}", published=dt.date(2026, 12, 7))


def test_bulletin_saves_municipal_housing_and_skips_the_rest(app):
    fake = FakeBulletin([_notice(1), _notice(2)], {
        "bop44:1": HOUSING.format(town="ALLEPUZ", slug="allepuz"),
        "bop44:2": "ALLEPUZ\nAprobación del presupuesto general de 2027"})
    with db_session(app) as db:
        result = sources.refresh_bulletin(db, None, TODAY, fake)
        db.commit()
        program = db.query(Program).filter(Program.key == "bop44:1").one()
        assert result.added == 1 and db.query(Program).filter(Program.key == "bop44:2").count() == 0
    assert program.municipality == "44021" and program.aid.startswith("150 €/mes")
    assert program.deadline == dt.date(2026, 12, 22) and program.status == "abierto"
    assert program.source == "BOP de Teruel, 07/12/2026" and program.contact_email == "secretaria@allepuz.es"


def test_bulletin_looks_back_half_a_year_first_then_since_last_run(app):
    fake = FakeBulletin([], {})
    with db_session(app) as db:
        sources.refresh_bulletin(db, None, TODAY, fake)
        db.commit()
        assert db.get(AppState, "bulletin:44").value == "2026-12-17"
        sources.refresh_bulletin(db, None, TODAY + dt.timedelta(days=7), fake)
    assert fake.asked[0][0] == TODAY - dt.timedelta(days=sources.FIRST_LOOKBACK_DAYS)
    assert fake.asked[1][0] == TODAY - dt.timedelta(days=sources.LOOKBACK_DAYS)


def test_bulletin_does_not_download_known_notices_again(app):
    texts = {"bop44:1": HOUSING.format(town="ALLEPUZ", slug="allepuz")}
    with db_session(app) as db:
        sources.refresh_bulletin(db, None, TODAY, FakeBulletin([_notice(1)], texts))
        db.commit()
        again = FakeBulletin([_notice(1)], texts)
        sources.refresh_bulletin(db, None, TODAY, again)
        # misma página con otra clave (p. ej. las guardadas antes de este cambio): tampoco se repite
        renamed = FakeBulletin([Notice(key="bop44:otro", url="https://bop.test/1")], texts)
        sources.refresh_bulletin(db, None, TODAY, renamed)
    assert again.downloaded == [] and renamed.downloaded == []


def test_a_failing_bulletin_does_not_stop_the_others(app, monkeypatch):
    down = FakeBulletin([], {}, fail=True)
    up = FakeBulletin([_notice(1)], {"bop44:1": HOUSING.format(town="ALLEPUZ", slug="allepuz")})
    monkeypatch.setattr(sources, "BULLETINS", (down, up))
    monkeypatch.setattr(sources, "refresh_bdns", lambda db, session, today: sources.RefreshResult())
    with db_session(app) as db:
        result = sources.refresh_all(db, TODAY, session=object())
        assert result.added == 1
        assert any("búsqueda fallida" in e for e in result.errors)
        assert db.get(AppState, "bulletin:44").value == "2026-12-17"   # el que funcionó queda anotado


def test_galician_notice_is_understood():
    town = territory.resolve("Viana do Bolo")
    text = f"""Boletín Oficial da Provincia de Ourense
{town.name.upper()}
Anuncio de licitación do arrendamento de vivenda municipal en Grixoa.
Renda: 1.800 euros anuais. Poderán presentarse ofertas ata o día 30 de decembro de 2026. Teléfono 988 34 00 01"""
    values = sources.bop_program(text, "https://bop.test/g", dt.date(2026, 12, 10), TODAY, "32", "BOP de Ourense")
    assert values is not None and values["municipality"] == town.code
    assert values["deadline"] == dt.date(2026, 12, 30) and values["aid"].startswith("150 €/mes")
    assert values["contact_phone"] == "988340001" and values["region"] == "galicia"


def test_notices_from_the_xunta_are_ignored():
    text = "XUNTA DE GALICIA\nConsellería de Vivenda\nArrendamento de vivenda en Lugo"
    assert sources.bop_program(text, "u", TODAY, TODAY, "27") is None


def test_every_bulletin_has_a_valid_province_and_unique_prefix():
    prefixes = [b.key_prefix for b in BULLETINS]
    assert len(prefixes) == len(set(prefixes))
    assert all(b.province in territory.PROVINCES and b.name for b in BULLETINS)


def test_ordinances_without_a_call_are_not_offers():
    text = """AYUNTAMIENTO DE AVIÓN
Exposición pública de la aprobación inicial de la Ordenanza reguladora de la vivienda municipal.
Se somete a información pública por un plazo de treinta días hábiles."""
    assert sources.bop_program(text, "u", TODAY, TODAY, "32") is None
    offer = text.replace("Se somete", "Se abre convocatoria para la selección de inquilinos. Se somete")
    assert sources.bop_program(offer, "u", TODAY, TODAY, "32") is not None


def test_only_promising_titles_are_downloaded():
    from renthome.web.bulletins import promising

    def titled(title: str) -> Notice:
        return Notice(key="k", url="u", title=title)

    assert promising(Notice(key="k", url="u"))                       # sin título: se mira el texto
    assert promising(titled("CONVOCATORIA DE CONCURSO PARA ARRENDAMIENTO DE DOS VIVIENDAS MUNICIPALES"))
    assert promising(titled("Selección para o aluguer de vivenda social"))
    assert not promising(titled("APROBACIÓN INICIAL ORDENANZA MUNICIPAL REGULADORA DE ALQUILER VIVIENDA"))
    assert not promising(titled("CONVOCATORIA DE SUBVENCIONES PARA EL GASTO DE ENERGÍA ELÉCTRICA"))
    assert not promising(titled("ADJUDICACIÓN DEL CONTRATO DE COMPRA-VENTA DE UNA VIVIENDA"))


def test_bulletin_web_address_in_the_header_is_not_the_issuer():
    text = """BOLETÍN OFICIAL DE LA PROVINCIA DE ZAMORA
www.diputaciondezamora.es - BOLETÍN OFICIAL DE LA PROVINCIA DE ZAMORA
AYUNTAMIENTO
LA BÓVEDA DE TORO
Convocatoria para la adjudicación de la vivienda municipal en régimen de alquiler social."""
    values = sources.bop_program(text, "u", TODAY, TODAY, "49")
    assert values is not None and values["promoter"] == "Ayuntamiento de La Bóveda de Toro"


def test_issuer_line_names_the_town_even_if_the_word_is_ambiguous():
    text = "AYUNTAMIENTO DE PORTO\nApertura del plazo de solicitud para la adjudicación de las viviendas municipales."
    values = sources.bop_program(text, "u", TODAY, TODAY, "49")
    assert values["municipality"] == territory.resolve("Porto (Zamora)").code


def test_public_housing_announced_by_the_town_counts_even_if_the_body_cites_the_region():
    text = """AYUNTAMIENTO DE CEDILLO
Atendiendo a la comunicación de la Secretaría General de Vivienda, de la Consejería de Infraestructuras, Transporte y Vivienda, se abre el plazo de admisión de solicitudes para la promoción pública de 2 viviendas en régimen de arrendamiento."""
    values = sources.bop_program(text, "u", TODAY, TODAY, "10")
    assert values is not None and values["name"] == "Alquiler de vivienda pública en Cedillo"


def test_lists_of_applicants_and_grants_are_not_downloaded():
    from renthome.web.bulletins import promising
    assert not promising(Notice(key="k", url="u", title="Listado de admitidos y baremados para la adjudicación de viviendas"))
    assert not promising(Notice(key="k", url="u", title="Convocatoria de subvenciones en régimen de alquiler de vivienda"))


class _Response:
    def __init__(self, status: int, text: str = "", content_type: str = "text/plain"):
        self.status_code, self.text, self.headers = status, text, {"Content-Type": content_type}


class _RobotsSession:
    headers = {"User-Agent": "RentHome/2.0"}

    def __init__(self, response: _Response):
        self.response, self.asked = response, 0

    def get(self, url, **kw):
        self.asked += 1
        return self.response


def test_robots_txt_is_respected_and_read_once(monkeypatch):
    from renthome.web import bulletins
    monkeypatch.setattr(bulletins, "_robots", {})
    session = _RobotsSession(_Response(200, "User-agent: *\nDisallow: /detalle/\n"))
    assert bulletins.allowed(session, "https://bop.test/buscar?x=1")
    assert not bulletins.allowed(session, "https://bop.test/detalle/123")
    assert session.asked == 1


def test_missing_or_html_robots_means_no_rules(monkeypatch):
    from renthome.web import bulletins
    monkeypatch.setattr(bulletins, "_robots", {})
    assert bulletins.allowed(_RobotsSession(_Response(404)), "https://a.test/detalle/1")
    spa = _RobotsSession(_Response(200, "<html>Disallow: /</html>", "text/html"))   # SPA que sirve su portada
    assert bulletins.allowed(spa, "https://b.test/detalle/1")


def test_teruel_splits_date_windows_until_results_fit_in_one_page(monkeypatch):
    from renthome.web.bulletins import Teruel
    calls = []

    def fake_search(self, session, word, since, until):
        calls.append((since, until))
        days = (until - since).days + 1
        total = days                        # un anuncio por día
        notices = [Notice(key=f"bop44:{since + dt.timedelta(days=i)}", url="u") for i in range(min(days, 10))]
        return total, notices

    monkeypatch.setattr(Teruel, "_search", fake_search)
    found = Teruel()._window(None, "vivienda", dt.date(2026, 12, 1), dt.date(2026, 12, 30))
    assert len({n.key for n in found}) == 30          # ningún día se pierde
    assert len(calls) > 1 and calls[0] == (dt.date(2026, 12, 1), dt.date(2026, 12, 30))   # se partió el mes


SUMMARY_XML = """<sumario><meta><fechaPub>miércoles 16 de diciembre de 2026</fechaPub></meta><diario nbo="239">
<administracion nombre="Administración Local"><seccion nombre="Ayuntamientos"><entidad nombre="Almudévar">
<anuncio><numero>5841</numero><titulo>Convocatoria para el arrendamiento de vivienda municipal</titulo>
<url>https://bopadm.dphuesca.es/publica/buscador-anuncios/anuncio/Convocatoria/</url></anuncio></entidad></seccion>
<seccion nombre="Comarcas"><entidad nombre="Sobrarbe"><anuncio><titulo>Presupuesto</titulo>
<url>https://bopadm.dphuesca.es/publica/buscador-anuncios/anuncio/Presupuesto/</url></anuncio></entidad></seccion>
</administracion></diario></sumario>"""


class _Page:
    def __init__(self, status: int, text: str = ""):
        self.status_code, self.text, self.content = status, text, text.encode()

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(response=self)


def test_daily_summary_reads_each_weekday_and_skips_days_without_bulletin(monkeypatch):
    from renthome.web import bulletins
    asked = []

    def fake_get(session, url, **kw):
        asked.append(url)
        if "BOP-15-12-2026" in url:
            return _Page(404)                         # festivo: no hubo boletín
        if "BOP-16-12-2026" in url:
            return _Page(200, '<a href="x/exportar-sumario.jsp?bop=0562476d-f88d-11f1-87c8-00163e2193df&formato=xml">')
        if "exportar-sumario" in url:
            return _Page(200, SUMMARY_XML)
        return _Page(200, "<html>boletín sin sumario enlazado</html>")

    monkeypatch.setattr(bulletins, "get", fake_get)
    monkeypatch.setattr(bulletins, "pause", lambda *a: None)
    notices = bulletins.Huesca().find(None, dt.date(2026, 12, 12), dt.date(2026, 12, 16))
    days = [u for u in asked if "BOP-" in u]
    assert len(days) == 3 and not any("BOP-13-12" in u or "BOP-12-12" in u for u in days)   # sin fin de semana
    first = notices[0]
    assert first.key == "bop22:2026-5841" and first.published == dt.date(2026, 12, 16)
    assert first.url.startswith("https://bop.dphuesca.es/")        # dirección pública, no la de administración
    assert first.title.endswith("(Ayuntamiento de Almudévar)")
    assert notices[1].key.startswith("bop22:") and notices[1].title.endswith("(Sobrarbe)")   # sin número: huella
    assert [n.key for n in notices if bulletins.Huesca().wanted(n)] == ["bop22:2026-5841"]


def test_cuenca_titles_without_the_word_housing_are_still_considered():
    from renthome.web.bulletins import Cuenca
    cuenca = Cuenca()

    def notice(title):
        return Notice(key="bop16:1-1", url="u", title=title)

    assert cuenca.wanted(notice("Licitación para arrendamiento de bien inmueble en la C/ San Antonio (Ayuntamiento de Torralba)"))
    assert not cuenca.wanted(notice("Bases convocatoria bolsa de trabajo por concurso de 1 plaza (Ayuntamiento de Uclés)"))
    assert not cuenca.wanted(notice("Ordenanza reguladora del alquiler de viviendas sociales (Ayuntamiento de Tarancón)"))


def test_lease_of_a_property_whose_use_is_housing_counts_as_housing():
    text = """Publicado el 11 de diciembre de 2026
AYUNTAMIENTO DE TORRALBA
ANUNCIO
Se efectúa convocatoria del concurso para arrendamiento de bien inmueble:
Localización CALLE SAN ANTONIO 2
Clase: VIVIENDA
Uso: VIVIENDA
El plazo para la presentación de ofertas será de 15 DIAS HABILES."""
    program = sources.bop_program(text, "https://bop.test/31.pdf", dt.date(2026, 12, 11), TODAY, "16", "BOP de Cuenca")
    assert program is not None and program["name"].endswith("Torralba")


def test_rent_with_decimal_point_is_not_read_as_thousands():
    assert sources._monthly_rent("Vivienda sita en Plaza Cortes de Aragón nº2: 432.47 euros mensuales.") == 432
    assert sources._monthly_rent("renta de 1.200 euros anuales") == 100


def test_village_council_is_not_mistaken_for_the_provincial_capital():
    text = """Publicado el 11 de noviembre de 2026
JUNTA VECINAL DE CIGUERA
JUNTA VECINAL DE CIGUERA (León)
Convocatoria de concurso para el arrendamiento de vivienda. Precio al alza: 450,00 € mensuales"""
    program = sources.bop_program(text, "https://bop.test/c", dt.date(2026, 11, 11), TODAY, "24", "BOP de León")
    assert program is not None and not program["municipality"]
    assert program["name"].endswith("un municipio de León")


def test_awards_and_delegations_are_not_offers():
    from renthome.web.bulletins import promising
    for title in ("Adjudicación del arrendamiento de 7 viviendas (Ayuntamiento de Jaca)",
                  "Delegación especial de competencias para el arrendamiento de vivienda municipal (Ayuntamiento de Ansó)"):
        assert not promising(Notice(key="k", url="u", title=title))
    assert not promising(Notice(key="k", url="u", title="Bases de axudas para o alugamento de vivenda (Lugo)"))
    assert promising(Notice(key="k", url="u", title="Convocatoria por adjudicación directa del arrendamiento de vivienda"))


def test_lugo_cuts_the_notice_between_register_marks(monkeypatch):
    from renthome.web import bulletins
    pages = """Lugo, 10 de decembro de 2026.- A alcaldesa.
R. 3442
RIOTORTO
Anuncio
Bases para a selección de arrendatario en réxime de alugueiro social da vivenda sita en O Pontigo.
R. 1238
XOVE
Anuncio
Aprobación do orzamento."""
    monkeypatch.setattr(bulletins, "get", lambda session, url, **kw: _Page(200, "pdf"))
    monkeypatch.setattr(bulletins, "pause", lambda *a: None)
    monkeypatch.setattr(bulletins, "pdf_pages", lambda data, first, last: pages)
    notice = Notice(key="bop27:20260516-1238", url="https://lugo.test/16-05-2026.pdf#page=9",
                    published=dt.date(2026, 5, 16), document_url="https://lugo.test/16-05-2026.pdf",
                    title="BASES REGULADORAS ... VIVENDA SITA EN O PONTIGO (RIOTORTO)")
    text = bulletins.Lugo().text(None, notice)
    assert text.splitlines()[1] == "CONCELLO DE RIOTORTO"
    assert "O Pontigo" in text and "R. 3442" not in text and "XOVE" not in text and "alcaldesa" not in text


def test_jaen_reads_entity_title_and_pdf_from_the_daily_summary(monkeypatch):
    from renthome.web import bulletins
    page = ("<p class='subseccion'>AYUNTAMIENTO DE CÁRCHELES</p><article><p class='edicto'>Licitación del arrendamiento "
            "de vivienda municipal.</p><p style='text-align: center'><a href='https://bop.dipujaen.es/descargarws.dip?"
            "fechaBoletin=2026-12-16&numeroEdicto=5860&boletinSuplemento=0&ejercicioBop=2026&tipo=bop' class='enlace'>"
            "Edicto</a></p></article>")

    def fake_get(session, url, **kw):
        return _Page(200, page) if url.endswith("16-12-2026") else _Page(404)

    monkeypatch.setattr(bulletins, "get", fake_get)
    monkeypatch.setattr(bulletins, "pause", lambda *a: None)
    notices = bulletins.Jaen().find(None, dt.date(2026, 12, 15), dt.date(2026, 12, 16))
    assert [n.key for n in notices] == ["bop23:2026-5860"]
    assert notices[0].title == "Licitación del arrendamiento de vivienda municipal. (AYUNTAMIENTO DE CÁRCHELES)"
    assert "numeroEdicto=5860" in notices[0].url and notices[0].published == dt.date(2026, 12, 16)


def test_issuer_header_names_the_town_hall_only_when_missing():
    from renthome.web.bulletins import issuer_header
    assert issuer_header("Riotorto") == "AYUNTAMIENTO DE RIOTORTO"
    assert issuer_header("Junta Vecinal de Solle.") == "JUNTA VECINAL DE SOLLE"
    assert issuer_header("DEPUTACIÓN PROVINCIAL") == "DEPUTACIÓN PROVINCIAL"


def test_galician_social_rent_of_a_house_counts_as_housing():
    text = """Publicado el 8 de septiembre de 2026
CONCELLO DE RIOTORTO
RIOTORTO
Anuncio
Aprobáronse as bases reguladoras da selección de arrendatario e réxime de alugueiro social da vivenda situada
en Santa Marta. Prazo de presentación de instancias: un mes."""
    program = sources.bop_program(text, "https://lugo.test/p", dt.date(2026, 9, 8), TODAY, "27", "BOP de Lugo")
    assert program is not None and program["name"].endswith("Riotorto")


def test_galician_date_word_is_not_a_deadline_and_one_month_terms_count():
    flat = ("Pola Xunta de Goberno Local en data 27 de agosto de 2026 aprobáronse as bases. "
            "Prazo de presentación de instancias: no prazo DUN MES, contado a partir do seguinte á publicación.")
    deadline, approx = sources._deadline(flat, dt.date(2026, 9, 8))
    assert (deadline, approx) == (dt.date(2026, 10, 8), True)
    assert sources._deadline("en el plazo de un mes desde la publicación", dt.date(2026, 1, 31)) == (dt.date(2026, 2, 28), True)
    assert sources._deadline("plazo de dos meses", dt.date(2026, 11, 30)) == (dt.date(2027, 1, 30), True)


def test_province_name_after_a_comma_is_not_the_town():
    text = """Publicado el 20 de noviembre de 2026
Entidades Locales Menores
ANUNCIO
Se convoca la adjudicación del arrendamiento de vivienda en la casa de concejo.
Calle Adrián González s/n, CP34829 Cillamayor, Palencia."""
    program = sources.bop_program(text, "https://pal.test/b", dt.date(2026, 11, 20), TODAY, "34", "BOP de Palencia")
    assert program is not None and not program["municipality"]


def test_common_words_are_not_towns_but_the_issuer_line_still_is():
    body = "Arrendamiento de la vivienda de la antigua Casa Escuela de la localidad de Solle (c/ Real, 13)"
    assert territory.detect([body], {"24"}) is None
    assert territory.detect(["Fondos de la Unión Europea"], {"30"}) is None
    header = "Publicado el 1 de julio de 2026\nAYUNTAMIENTO DE LA ANTIGUA\nArrendamiento de vivienda municipal"
    program = sources.bop_program(header, "https://leon.test/a", dt.date(2026, 7, 1), TODAY, "24", "BOP de León")
    assert program is not None and program["municipality"] == "24005"


def test_term_written_after_a_colon_counts():
    flat = "7.- Presentación de ofertas A) Plazo: Durante 15 días naturales, contados desde el siguiente al de la publicación"
    assert sources._deadline(flat, dt.date(2026, 7, 21)) == (dt.date(2026, 8, 5), True)


def test_catalan_rent_of_a_municipal_house_is_understood():
    text = """Publicat el 7 de desembre de 2026
AJUNTAMENT DE SANTPEDOR
Anunci de licitació del lloguer d'un habitatge municipal al carrer Major. Termini: quinze dies hàbils."""
    program = sources.bop_program(text, "https://cido.test/1", dt.date(2026, 12, 7), TODAY, "08", "CIDO")
    assert program is not None and program["name"].endswith("Santpedor")
    apostrophe = "AJUNTAMENT D'ALCOI\nConcurs per a l'arrendament d'un habitatge municipal."
    assert sources.bop_program(apostrophe, "u", dt.date(2026, 12, 7), TODAY, "03", "BOP")["name"].endswith("Alcoi/Alcoy")


def test_summary_only_notice_becomes_an_unverified_offer():
    from renthome.web.bulletins import summary_text
    notice = Notice(key="bop48:1", url="https://bob.test/1", published=dt.date(2026, 5, 14),
                    title="Concurso para el arrendamiento de vivienda municipal (Ayuntamiento de Gizaburuaga)")
    text = summary_text(notice)
    assert text.splitlines()[1] == "AYUNTAMIENTO DE GIZABURUAGA"
    program = sources.bop_program(text, notice.url, notice.published, TODAY, "48", "BOB")
    assert program is not None and program["status"] == "no_verificado" and program["name"].endswith("Gizaburuaga")


def test_catalan_titles_are_filtered_like_spanish_ones():
    from renthome.web.bulletins import promising
    assert promising(Notice(key="k", url="u", title="Subhasta de l'arrendament d'un habitatge municipal"))
    assert not promising(Notice(key="k", url="u", title="Aprovació definitiva de l'ordenança del lloguer d'habitatges"))


def test_common_recogniser_fixes_seen_in_real_notices():
    from renthome.web.bulletins import promising
    assert not promising(Notice(key="k", url="u",
                                title="Aprobación inicial del convenio para el arrendamiento de viviendas (Andoain)"))
    assert not promising(Notice(key="k", url="u", title="Relació provisional d'admesos al lloguer d'habitatges"))
    flat = "El plazo para la presentación de ofertas será de quince (15) días hábiles desde el siguiente al de publicación"
    assert sources._deadline(flat, dt.date(2026, 7, 1))[0] is not None
    for body in ("la adjudicación en régimen de alquiler sin muebles de dos viviendas de carácter social",
                 "la adjudicación en régimen de alquiler de cinco viviendas y anejos de protección pública",
                 "el alquiler de una Vivienda Ocasional, mediante subasta pública"):
        text = f"AYUNTAMIENTO DE BENAGÉBER\nSe convoca {body}. Presentación de solicitudes en el registro."
        assert sources.bop_program(text, "u", dt.date(2026, 7, 1), TODAY, "46", "BOP de Valencia") is not None, body
    allegations = ("AYUNTAMIENTO DE ANDOAIN\nAprobación inicial del convenio con Visesa para viviendas en régimen de "
                   "alquiler. Se abre un plazo para presentar alegaciones y sugerencias.")
    assert sources.bop_program(allegations, "u", dt.date(2026, 7, 1), TODAY, "20", "BOG") is None


def test_catalan_titles_seen_in_cido_are_housing():
    titles = ("Adjudicació, en règim de lloguer assequible, d'un habitatge dotacional de titularitat municipal",
              "Adjudicació d'un habitatge dotacional municipal de lloguer assequible",
              "Adjudicació en règim de lloguer social dels dos habitatges",
              "Adjudicació de pisos en règim de lloguer a la plaça de la República, 11",
              "Adjudicació, en règim de lloguer jove, d'habitatges i places d'aparcament de titularitat municipal",
              "Adjudicació de 20 habitatges amb protecció oficial en règim de lloguer")
    for title in titles:
        text = f"AJUNTAMENT DE MONTESQUIU\n{title}. Presentació de sol·licituds."
        assert sources.bop_program(text, "u", dt.date(2026, 12, 1), TODAY, "08", "CIDO") is not None, title
