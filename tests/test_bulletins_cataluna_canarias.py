"""Adaptadores de CIDO (Barcelona, Girona, Lleida), BOP de Tarragona y BOP de Santa Cruz de Tenerife, sin red."""
from __future__ import annotations

import datetime as dt

from renthome.web import bulletins_cataluna_canarias as cc
from renthome.web import opportunity_sources as sources
from renthome.web.bulletins import Notice

TODAY = dt.date(2026, 12, 17)


class _Page:
    def __init__(self, text: str = "", encoding: str | None = None):
        self.status_code, self.text, self.content, self.encoding = 200, text, text.encode(), encoding


def _quiet(monkeypatch) -> list[float]:
    pauses: list[float] = []
    monkeypatch.setattr(cc, "pause", lambda seconds=1.0: pauses.append(seconds))
    return pauses


# ---------- CIDO ----------

def _cido_row(number: int, ident: str, entity: str, title: str, section: str = "subvencions") -> str:
    return (f'<div class="panel-heading">\n<p>{entity}<span class="paragraph-end"></span></p>\n</div>'
            f'<div class="panel-body"><h2 class="panel-title"><a href="/{section}/{number}/slug">{title}'
            f'<span class="paragraph-end"></span></a></h2>'
            f'<a href="/seguir-entrada/SUBVENCIO/{ident}" class="btn">Guarda</a></div>')


def _cido_ficha(entity: str, title: str, publications: list[tuple[str, str]], extra: str = "") -> str:
    rows = "".join(f'<tr><td><time datetime="{day}">x</time></td><td class="hidden-xs">{bulletin}</td>'
                   f'<td class="hidden-xs">1</td><td>Convocatòria</td></tr>' for day, bulletin in publications)
    return (f'<div class="panel panel-default panel-fitxa panel-subvencions"><div class="panel-heading">'
            f'<p>{entity}</p></div><div class="panel-body"><h2 class="panel-title">{title}</h2>'
            f'<dl class="dades-oferta"><dt>Identificador</dt><dd> 20250627S6</dd>{extra}</dl>'
            f'<table class="table adjunts"><tbody>{rows}</tbody></table></div></div>')


SANTPEDOR = "Adjudicació en règim de lloguer d&#039;un habitatge municipal. Any 2026"
NAUT_ARAN = "Adjudicació de l&#039;habitatge de lloguer assequible al carrer Accés, 3"
FIGOLS = "Arrendament de l&#039;habitatge Pis de l&#039;Ajuntament 1r-2a"


def _cido_site(url: str, params: dict | None = None) -> str:
    """Listados por boletín y sección, y fichas, como los sirve CIDO."""
    if params is None:
        return {
            "https://cido.diba.cat/subvencions/22620540/slug": _cido_ficha(
                "Ajuntament de Santpedor", SANTPEDOR, [("2025-07-04", "DOGC"), ("2026-12-07", "BOPB")]),
            "https://cido.diba.cat/subvencions/22590338/slug": _cido_ficha(
                "Ajuntament de Naut Aran", NAUT_ARAN, [("2026-12-01", "BOPL")]),
            "https://cido.diba.cat/subvencions/1/slug": _cido_ficha(
                "Ajuntament de Reus", "Adjudicació d&#039;un habitatge de lloguer", [("2026-12-02", "BOPT")]),
            "https://cido.diba.cat/contractacio/22312478/slug": _cido_ficha(
                "Ajuntament de Fígols i Alinyà", FIGOLS, [("2026-10-09", "PC")]),
        }[url]
    bulletin, section = params["filtreButlleti[options][]"], url.rsplit("/", 1)[1]
    assert params["filtreInstitucio[options][]"] == "1" and params["filtreDataPublicacio[de]"] == "18/06/2026"
    rows = {
        ("subvencions", "23"): [_cido_row(22620540, "20250627S6", "Ajuntament de Santpedor", SANTPEDOR),
                                _cido_row(2, "20260101S1", "Ajuntament de Granollers",
                                          "Subvencions al pagament del lloguer d&#039;habitatge"),
                                _cido_row(3, "20260101S2", "Generalitat de Catalunya",
                                          "Adjudicació d&#039;habitatges de lloguer")],
        ("subvencions", "25"): [_cido_row(22590338, "20240328S5", "Ajuntament de Naut Aran", NAUT_ARAN),
                                _cido_row(1, "20261202S1", "Ajuntament de Reus",
                                          "Adjudicació d&#039;un habitatge de lloguer")],
        ("contractacio", "90"): [_cido_row(22312478, "20261009L74", "Ajuntament de Fígols i Alinyà", FIGOLS,
                                           "contractacio")],
    }.get((section, bulletin), [])
    return "".join(rows)


def test_cido_reads_each_bulletin_and_keeps_the_real_province(monkeypatch):
    _quiet(monkeypatch)
    asked: list[str] = []

    def fake_get(session, url, params=None, **kw):
        asked.append(url)
        return _Page(_cido_site(url, params))

    monkeypatch.setattr(cc, "get", fake_get)
    notices = {n.key: n for n in cc.Cido().find(None, dt.date(2026, 6, 18), TODAY)}
    assert set(notices) == {"cido:20250627S6-20261207", "cido:20240328S5-20261201", "cido:20261009L74-20261009"}
    santpedor = notices["cido:20250627S6-20261207"]
    assert santpedor.province == "08" and santpedor.published == dt.date(2026, 12, 7)
    assert santpedor.title == "Adjudicació en règim de lloguer d'un habitatge municipal. Any 2026 (Ajuntament de Santpedor)"
    assert notices["cido:20240328S5-20261201"].province == "25"
    # solo en la Plataforma de Contractació: la provincia sale del nombre del municipio
    assert notices["cido:20261009L74-20261009"].province == "25"
    # ni ayudas al alquiler, ni la Generalitat, ni lo publicado en el BOP de Tarragona; y cada ficha se lee una vez
    fichas = [u for u in asked if "/slug" in u]
    assert len(fichas) == len(set(fichas)) == 4


def test_cido_ficha_becomes_an_offer_with_its_deadline(monkeypatch):
    _quiet(monkeypatch)
    extra = ("<dt>Finalització de presentació de sol·licituds</dt><dd><p>07/01/2027 - Data orientativa</p></dd>"
             "<dt>Web de l'ens convocant</dt><dd><a href='#'>https://tauler.seu-e.cat/inici?idEns=819230008</a></dd>")
    page = _cido_ficha("Ajuntament de Santpedor", SANTPEDOR, [("2026-12-07", "BOPB")], extra)
    monkeypatch.setattr(cc, "get", lambda session, url, **kw: _Page(page))
    notice = Notice(key="cido:20250627S6-20261207", url="https://cido.diba.cat/subvencions/22620540/slug",
                    published=dt.date(2026, 12, 7), province="08",
                    title="Adjudicació en règim de lloguer d'un habitatge municipal. Any 2026 (Ajuntament de Santpedor)")
    text = cc.Cido().text(None, notice)
    assert text.splitlines()[1] == "AJUNTAMENT DE SANTPEDOR"
    assert "hasta el 7 de enero de 2027" in text and "819230008" not in text
    program = sources.bop_program(sources.with_title(text, notice), notice.url, notice.published, TODAY,
                                  notice.province, "CIDO")
    assert program["name"].endswith("Santpedor") and program["municipality"] == "08192"
    assert program["deadline"] == dt.date(2027, 1, 7) and program["status"] == "abierto" and not program["contact_phone"]


def test_cido_titles_and_issuers_that_are_not_municipal_rentals_are_skipped():
    cido = cc.Cido()

    def wanted(title: str, entity: str = "Ajuntament de Malla") -> bool:
        return cido.wanted(Notice(key="k", url="u", title=f"{title} ({entity})"))

    assert wanted("Adjudicació en règim de lloguer de 2 habitatges de titularitat municipal")
    assert wanted("Subhasta del contracte d'arrendament d'un habitatge", "Entitat Municipal Descentralitzada de Sant Joan Fumat")
    assert not wanted("Ajuts per al pagament del lloguer, any 2026")
    assert not wanted("Obres de reforma de l'antic habitatge de l'escola per a destinar-lo a lloguer")
    assert not wanted("Adjudicació d'habitatges de lloguer", "Consorci de l'Habitatge de Barcelona")


def test_catalan_province_comes_from_a_unique_town_name():
    assert cc.catalan_province("Ajuntament del Masnou") == "08"
    assert cc.catalan_province("Ajuntament d'Aldover") == "43"
    assert cc.catalan_province("Ajuntament de Lleida - Empresa Municipal d'Agenda Urbana") == "25"
    assert cc.catalan_province("Ajuntament de Ninguna Part") == ""


def test_long_titles_keep_the_issuer():
    title = cc.titled("x" * 400, "AYUNTAMIENTO DE SANTA CRUZ DE TENERIFE")
    assert len(title) == 300 and title.endswith("(AYUNTAMIENTO DE SANTA CRUZ DE TENERIFE)")


# ---------- Tarragona ----------

def _tgn_card(ident: int, entity: str, title: str, register: str, day: str) -> str:
    return (f'<h3 class="card-title h6"><a href="/bopt/web/anunci/{ident}/slug" class="stretched-link">{entity}</a></h3>'
            f'\n<p>{title}</p><ul><li><span class="font-weight-medium">Registre</span>: {register}</li>'
            f'<li><span class="font-weight-medium">Data de publicació</span>: {day}</li></ul>')


def test_tarragona_searches_single_words_with_the_crawl_delay(monkeypatch):
    pauses = _quiet(monkeypatch)
    monkeypatch.setattr(cc, "allowed", lambda session, url: True)
    calls: list[tuple[str, dict]] = []
    cards = (_tgn_card(355037, "AJUNTAMENT LA PALMA D'EBRE",
                       "Adjudicació en arrendament per concurs d&#039;habitatge propietat de l&#039;Ajuntament",
                       "2026-00260", "15/01/2026")
             + _tgn_card(366811, "AJUNTAMENT ALTAFULLA", "Ordenança de circulació. Aprovació definitiva.",
                         "2026-10991", "20/11/2026"))

    def fake_get(session, url, params=None, **kw):
        calls.append((url, params))
        return _Page(cards if params["bopb_cerca[paraulaClau]"] == "arrendament" else "")

    monkeypatch.setattr(cc, "get", fake_get)
    bulletin = cc.Tarragona()
    notices = bulletin.find(None, dt.date(2026, 1, 1), TODAY)
    assert [c[1]["bopb_cerca[paraulaClau]"] for c in calls] == ["arrendament", "lloguer"]
    assert calls[0][1]["bopb_cerca[tipologiaAnunciant]"] == "418" and calls[0][1]["bopb_cerca[dataInici]"] == "01-01-2026"
    # antes de cada petición (también tras leer el robots.txt) se espera hasta completar 30 s
    assert len(pauses) == 2 and all(25 < p <= 30 for p in pauses)
    first = notices[0]
    assert first.key == "bop43:2026-00260" and first.published == dt.date(2026, 1, 15)
    assert first.title.endswith("(AJUNTAMENT DE LA PALMA D'EBRE)")
    assert first.document_url == "https://www.dipta.cat/bopt/web/anunci/descarrega-pdf/355037"
    assert [bulletin.wanted(n) for n in notices] == [True, False]


def test_tarragona_text_drops_the_bulletin_footer(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setattr(cc, "get", lambda session, url, **kw: _Page("pdf"))
    monkeypatch.setattr(cc, "pdf_text", lambda data: (
        "ANUNCI\nEs convoca el concurs per a l'arrendament d'un habitatge municipal al carrer Major.\n"
        "Butlletí Oficial de la Província de Tarragona I\nhttps://dipta.cat/bopt"))
    notice = Notice(key="bop43:2026-1", url="https://www.dipta.cat/bopt/web/anunci/1", published=dt.date(2026, 12, 1),
                    document_url="https://www.dipta.cat/bopt/web/anunci/descarrega-pdf/1",
                    title="Concurs d'arrendament d'habitatge (AJUNTAMENT DE LA PALMA D'EBRE)")
    text = cc.Tarragona().text(None, notice)
    assert text.splitlines()[1] == "AJUNTAMENT DE LA PALMA D'EBRE" and "dipta.cat" not in text
    program = sources.bop_program(text, notice.url, notice.published, TODAY, "43", "BOP de Tarragona")
    assert program is not None and program["municipality"] == "43099"


# ---------- Santa Cruz de Tenerife ----------

def _tf_row(organism: str, title: str, day: str) -> str:
    return (f'<b><i>{organism}</i></b></font><br><font size="2">{title}</font><br>'
            f'<font size="1">Boletin numero 150 de fecha {day}: </font><a href="sumario.php?x">')


def test_tenerife_searches_by_year_and_filters_dates_and_issuers(monkeypatch):
    _quiet(monkeypatch)
    page = (_tf_row("AYUNTAMIENTO DE AGULO", "Anuncio relativo al concurso para el arrendamiento de vivienda municipal",
                    "11-12-2026")
            + _tf_row("AYUNTAMIENTO DE AGULO", "Ayudas al alquiler de vivienda", "11-12-2026")
            + _tf_row("CABILDO INSULAR DE LA PALMA", "Adjudicación en arrendamiento de 6 viviendas", "16-12-2026")
            + _tf_row("AYUNTAMIENTO DE AGULO", "Arrendamiento de vivienda municipal", "02-01-2026"))
    years: list[str] = []

    def fake_post(session, url, data=None, **kw):
        years.append(data["anyotable"])
        return _Page(page)

    monkeypatch.setattr(cc, "post", fake_post)
    bulletin = cc.Tenerife()
    notices = bulletin.find(None, dt.date(2026, 12, 1), TODAY)
    assert set(years) == {"2026"} and len(years) == len(bulletin.words)
    assert len(notices) == 3 and all(n.published >= dt.date(2026, 12, 1) for n in notices)
    assert [bulletin.wanted(n) for n in notices] == [True, False, False]
    first = notices[0]
    assert first.key.startswith("bop38:20261211-")
    assert first.document_url == "https://www.bopsantacruzdetenerife.es/boletines/2026/11-12-26/11-12-26.pdf"
    assert first.url != notices[1].url             # mismo boletín, anuncios distintos


PDF_TEXT = """SUMARIO
III. ADMINISTRACIÓN LOCAL
AYUNTAMIENTO DE AGULO
2501234 Anuncio relativo al concurso para el arrendamiento de vivienda municipal en la calle
Real ......................................................................................... 33010
AYUNTAMIENTO DE ALAJERÓ
2522153 Anuncio relativo a la Oferta de Empleo Público .................................... 33011
Boletín Oficial de la Provincia de Santa Cruz de Tenerife. Número 150, Viernes 11 de diciembre de 2026
33010
AGULO
ANUNCIO
5001 2501234
Se convoca concurso para el arrendamiento de vivienda municipal sita en la calle Real, 3.
Renta: 200 euros mensuales. Plazo de quince días naturales.
En Agulo, a 1 de diciembre de 2026.
ALAJERÓ
ANUNCIO
5002 2522153
Oferta de Empleo Público de 2026."""


def test_tenerife_cuts_the_notice_out_of_the_whole_bulletin(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setattr(cc, "get", lambda session, url, **kw: _Page("pdf"))
    monkeypatch.setattr(cc, "pdf_pages", lambda data, first, last: PDF_TEXT)
    notice = Notice(key="bop38:20261211-x", url="https://tf.test/11-12-26.pdf#x", published=dt.date(2026, 12, 11),
                    document_url="https://tf.test/11-12-26.pdf",
                    title="Anuncio relativo al concurso para el arrendamiento de vivienda municipal en la calle Real "
                          "(AYUNTAMIENTO DE AGULO)")
    text = cc.Tenerife().text(None, notice)
    assert text.splitlines()[1] == "AYUNTAMIENTO DE AGULO"
    assert "calle Real, 3" in text and "ALAJERÓ" not in text and "Empleo" not in text
    program = sources.bop_program(text, notice.url, notice.published, TODAY, "38", "BOP de Santa Cruz de Tenerife")
    assert program["name"].endswith("Agulo") and program["aid"].startswith("200 €/mes")


def test_tenerife_falls_back_to_the_summary_when_the_notice_is_not_found(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setattr(cc, "get", lambda session, url, **kw: _Page("pdf"))
    monkeypatch.setattr(cc, "pdf_pages", lambda data, first, last: PDF_TEXT)
    notice = Notice(key="k", url="u", published=dt.date(2026, 12, 11), document_url="d",
                    title="Arrendamiento de vivienda municipal en otro sitio (AYUNTAMIENTO DE AGULO)")
    assert cc.Tenerife().text(None, notice).splitlines()[1:] == [
        "AYUNTAMIENTO DE AGULO", "Arrendamiento de vivienda municipal en otro sitio"]


def test_approval_of_rental_bases_is_not_an_open_call():
    """Reus: aprobar las bases de 132 viviendas protegidas no abre todavía el plazo para pedirlas."""
    from renthome.web.bulletins import Notice
    from renthome.web.bulletins_cataluna_canarias import Cido, Tarragona
    title = ("Bases per a l'adjudicació de 132 habitatges amb protecció oficial en règim de lloguer de la promoció "
             "de Mas Iglesias. Aprovació inicial.")
    assert not Tarragona().wanted(Notice(key="bop43:1", url="u", title=f"{title} (Ajuntament de Reus)"))
    assert not Cido()._promising("Ajuntament de Reus", title)
    offer = "Convocatòria per a l'adjudicació en règim de lloguer d'un habitatge municipal"
    assert Tarragona().wanted(Notice(key="bop43:2", url="u", title=f"{offer} (Ajuntament de Batea)"))
