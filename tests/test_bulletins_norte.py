"""Boletines forales del norte (Navarra, Gipuzkoa, Álava, Bizkaia): lectura de sumarios sin red."""
from __future__ import annotations

import datetime as dt

import pytest
import requests

from renthome.web import bulletins_norte as norte
from renthome.web import opportunity_sources as sources
from renthome.web.bulletins import Notice

TODAY = dt.date(2026, 12, 17)


class _Page:
    def __init__(self, status: int, text: str = "", content: bytes = b""):
        self.status_code, self.text, self.content, self.encoding = status, text, content, None

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(norte, "pause", lambda *a: None)


BOG_SUMMARY = """<ul><li><a href="#65">AYUNTAMIENTO DE ELGETA</a></li></ul>
<ul id="secciones">
<li class="seccion"><p> 2.&nbsp; ADMINISTRACIÓN DEL TERRITORIO HISTÓRICO DE GIPUZKOA </p><ul class="organismos">
<li class="organismo"><a name="1"> DEPARTAMENTO DE VIVIENDA </a><ul class="anuncios">
<li><div class="titulo_anuncio"> Convocatoria de arrendamiento de viviendas forales. </div>
<a class="descarga_html" href="../../../../../castell/bog/2026/10/22/c2606600.htm">HTML</a></li></ul></li></ul></li>
<li class="seccion"><p> 3.&nbsp; ADMINISTRACIÓN LOCAL </p><ul class="organismos">
<li class="organismo"><a name="65"> AYUNTAMIENTO DE ELGETA </a><ul class="anuncios">
<li><div class="titulo_anuncio"> Bases y convocatoria para la adjudicación de habitaciones de vivienda compartida
para jóvenes. </div>
<a class="descarga_html" href="../../../../../castell/bog/2026/10/22/c2606694.htm">HTML</a>
<a class="descarga_pdf" href="../../../../../castell/bog/2026/10/22/c2606694.pdf">PDF</a></li></ul></li></ul></li>
</ul>"""

BOG_NOTICE = """<html><body><p>Gipuzkoako Aldizkari Ofiziala</p><p>Jueves, a 22 de octubre de 2026</p>
<p>ADMINISTRACIÓN LOCAL</p><p>AYUNTAMIENTO DE ELGETA</p>
<p>Bases y convocatoria para la adjudicación de habitaciones de vivienda compartida para jóvenes.</p>
<p>El objeto de la presente convocatoria es la adjudicación de una vivienda de propiedad municipal.</p>
<p>Las solicitudes se presentarán hasta el 20 de noviembre de 2026. Renta: 250 euros mensuales.</p></body></html>"""


def test_gipuzkoa_reads_only_local_notices_from_each_weekday(monkeypatch):
    asked = []

    def fake_get(session, url, **kw):
        asked.append(url)
        if url.endswith("bc261022.htm"):
            return _Page(200, BOG_SUMMARY)
        return _Page(200, "<html>sin anuncios</html>") if url.endswith("bc261021.htm") else _Page(404)

    monkeypatch.setattr(norte, "get", fake_get)
    notices = norte.Gipuzkoa().find(None, dt.date(2026, 10, 21), dt.date(2026, 10, 25))
    assert [u.rsplit("/", 1)[1] for u in asked] == ["bc261023.htm", "bc261022.htm", "bc261021.htm"]   # sin fin de semana
    assert [n.key for n in notices] == ["bop20:c2606694"]
    notice = notices[0]
    assert notice.title == ("Bases y convocatoria para la adjudicación de habitaciones de vivienda compartida para "
                            "jóvenes. (AYUNTAMIENTO DE ELGETA)")
    assert notice.url == "https://egoitza.gipuzkoa.eus/gao-bog/castell/bog/2026/10/22/c2606694.htm"
    assert notice.published == dt.date(2026, 10, 22) and norte.Gipuzkoa().wanted(notice)


def test_gipuzkoa_notice_becomes_a_municipal_offer(monkeypatch):
    monkeypatch.setattr(norte, "get", lambda session, url, **kw: _Page(200, BOG_NOTICE))
    notice = Notice(key="bop20:c2606694", url="https://bog.test/c2606694.htm", published=dt.date(2026, 10, 22),
                    title="Bases y convocatoria de vivienda compartida (AYUNTAMIENTO DE ELGETA)")
    text = norte.Gipuzkoa().text(None, notice)
    assert text.splitlines()[:2] == ["Publicado el 22 de octubre de 2026", "AYUNTAMIENTO DE ELGETA"]
    program = sources.bop_program(text, notice.url, notice.published, TODAY, "20", "BOG de Gipuzkoa")
    assert program is not None and program["name"].endswith("Elgeta")
    assert program["deadline"] == dt.date(2026, 11, 20) and program["aid"].startswith("250 €/mes")


BON_SUMMARY = """<h1>BOLETÍN Nº 251 - 17 de diciembre de 2026</h1>
<p class="hd r-hn3 b-ambito"> 1. Comunidad Foral de Navarra </p>
<p class="hd r-hn6 b-denominacion"> DEPARTAMENTO DE VIVIENDA </p>
<a href="https://bon.navarra.es/es/anuncio/-/texto/2026/251/3" title="Arrendamiento de viviendas del Gobierno">x</a>
<p class="hd r-hn3 b-ambito"> 2. Administración Local de Navarra </p>
<p class="hd r-hn6 b-denominacion"> CONCEJO DE AZPARREN </p>
<a href="https://bon.navarra.es/es/anuncio/-/texto/2026/251/30" title="Subasta para el arrendamiento de la vivienda concejil">x</a>
<p class="hd r-hn6 b-denominacion"> CABANILLAS </p>
<a href="https://bon.navarra.es/es/anuncio/-/texto/2026/251/31" title="Presupuesto 2027 &quot;general&quot; <br />prorrogado">x</a>"""


def test_navarra_summary_keeps_local_entities_and_missing_numbers_are_none(monkeypatch):
    pages = {"/2026/251": BON_SUMMARY, "/2026/253": "<html>Boletín Oficial de Navarra</html>"}
    monkeypatch.setattr(norte, "get", lambda session, url, **kw: _Page(200, pages[url[url.index("/2026/"):]]))
    issue = norte.Navarra().issue(None, 2026, 251)
    assert issue.published == TODAY
    assert [(n.key, n.title) for n in issue.notices] == [
        ("bop31:2026-251-30", "Subasta para el arrendamiento de la vivienda concejil (CONCEJO DE AZPARREN)"),
        ("bop31:2026-251-31", 'Presupuesto 2027 "general" prorrogado (CABANILLAS)')]
    assert norte.Navarra().issue(None, 2026, 253) is None


def test_navarra_bon_page_is_cut_before_the_bulletin_footer(monkeypatch):
    page = ("<html><body><p>Anuncio</p><p>BOLETÍN Nº 251 - 17 de diciembre de 2026</p><p>CABANILLAS</p>"
            "<p>Arrendamiento de vivienda municipal en la calle Mayor.</p><p>Código del anuncio: L2615827</p>"
            "<p>Boletín Oficial de Navarra</p><p>848 42 12 50</p></body></html>")
    monkeypatch.setattr(norte, "get", lambda session, url, **kw: _Page(200, page))
    notice = Notice(key="bop31:2026-251-31", url="https://bon.test/31", published=TODAY,
                    title="Arrendamiento de vivienda municipal (CABANILLAS)")
    text = norte.Navarra().text(None, notice)
    assert text.splitlines()[1] == "AYUNTAMIENTO DE CABANILLAS"
    assert "calle Mayor" in text and "848 42 12 50" not in text and "L2615827" not in text


def _fake_issues(monkeypatch, cls, dates: dict[tuple[int, int], dt.date]) -> list[tuple[int, int]]:
    """Boletines inventados: cada número con su fecha y un anuncio. Devuelve la lista de números pedidos."""
    asked: list[tuple[int, int]] = []

    def issue(self, session, year, number):
        asked.append((year, number))
        day = dates.get((year, number))
        if day is None:
            return None
        return norte.Issue(day, (Notice(key=f"k{year}-{number}", url=f"u{year}-{number}", published=day),))

    monkeypatch.setattr(cls, "issue", issue)
    return asked


def test_numbered_bulletin_finds_the_window_without_trying_every_number(monkeypatch):
    # un boletín cada día laborable de 2026 y uno extraordinario el 1 de octubre
    days = [d for d in (dt.date(2026, 1, 2) + dt.timedelta(n) for n in range(350)) if d.weekday() < 5]
    days = sorted([*days, dt.date(2026, 10, 1)])
    dates = {(2026, i + 1): d for i, d in enumerate(days)}
    asked = _fake_issues(monkeypatch, norte.Navarra, dates)
    notices = norte.Navarra().find(None, dt.date(2026, 11, 30), dt.date(2026, 12, 4))
    found = sorted(n.published for n in notices)
    assert found[0] == dt.date(2026, 11, 30) and found[-1] == dt.date(2026, 12, 4) and len(found) == 5
    assert len(set(asked)) < 20                     # unos saltos de aproximación, no cientos de números


def test_numbered_bulletin_crosses_into_the_previous_year(monkeypatch):
    dates = {(2026, 1): dt.date(2026, 1, 2), (2026, 2): dt.date(2026, 1, 5),
             (2025, 3): dt.date(2025, 12, 29), (2025, 4): dt.date(2025, 12, 31),
             (2025, 2): dt.date(2025, 12, 20), (2025, 1): dt.date(2025, 12, 15)}
    _fake_issues(monkeypatch, norte.Alava, dates)
    notices = norte.Alava().find(None, dt.date(2025, 12, 28), dt.date(2026, 1, 5))
    assert [n.key for n in notices] == ["k2026-2", "k2026-1", "k2025-4", "k2025-3"]


BOTHA_SUMMARY = """SUMARIO
BOLETÍN OFICIAL
Número 133
miércoles, 18 de noviembre de 2026
1/2
D.L.: VI-1/1958 ISSN: 2254-8432
www.araba.eus
I - JUNTAS GENERALES DE ÁLAVA Y ADMINISTRACIÓN FORAL
DIPUTACIÓN FORAL DE ÁLAVA
Convocatoria de arrendamiento de vivienda foral ................ 2026-03200
II - ADMINISTRACIÓN LOCAL DEL TERRITORIO HISTÓRICO DE ÁLAVA
AYUNTAMIENTO DE LLODIO
Modificación de la ordenanza de la tarjeta de estacio-
namiento. Aprobación inicial ...................  2026-03517
miércoles, 18 de noviembre de 2026  •  Núm. 133
2/2
JUNTA ADMINISTRATIVA DE MORILLAS
Subasta arrendamiento fincas ..................  2026-03238
Concurso para el arrendamiento de la vivienda
de la casa concejo ............................  2026-03239"""


def test_alava_summary_reads_local_entities_and_joins_split_words():
    alava = norte.Alava()
    notices = alava._summary(BOTHA_SUMMARY, 2026, 133, dt.date(2026, 11, 18))
    assert [n.key for n in notices] == ["bop01:2026-03517", "bop01:2026-03238", "bop01:2026-03239"]
    assert notices[0].title == ("Modificación de la ordenanza de la tarjeta de estacionamiento. Aprobación inicial "
                                "(Ayuntamiento de Llodio)")
    assert notices[2].title == "Concurso para el arrendamiento de la vivienda de la casa concejo (Junta Administrativa de Morillas)"
    assert notices[2].url == "https://www.araba.eus/botha/Boletines/2026/133/2026_133_03239_C.pdf"
    # arrendar fincas rústicas no es vivienda: ni se descarga
    assert [alava.wanted(n) for n in notices] == [False, False, True]


def test_alava_missing_number_is_none(monkeypatch):
    monkeypatch.setattr(norte, "get", lambda session, url, **kw: _Page(404).raise_for_status())
    assert norte.Alava().issue(None, 2026, 146) is None


BOB_RESULTS = """<span class="bipo_numero">2</span>
<h3>Ayuntamiento de Gizaburuaga</h3><ul><li class="row"><p class="numberbob">BOB-41</p>
<p class="fechabob">27/02/2026</p></div><div><p>Arrendamiento de la vivienda 1.º C del barrio de Eguen, 3.</p></div>
<a href="http://www.bizkaia.eus/lehendakaritza/Bao_bob/2026/02/27/II-946_cas.pdf">PDF</a></li></ul>
<h3>Ayuntamiento de Ea</h3><ul><li class="row"><p class="numberbob">BOB-26</p>
<p class="fechabob">06/02/2024</p></div><div><p>Adjudicación en arrendamiento de la vivienda municipal.</p></div>
<a href="http://www.bizkaia.eus/lehendakaritza/Bao_bob/2024/02/06/II-457_cas.pdf">PDF</a></li></ul>"""


def test_bizkaia_keeps_the_card_inside_the_window_and_never_downloads_the_pdf(monkeypatch):
    asked = []

    def fake_get(session, url, **kw):
        asked.append((url, kw.get("params", {})))
        return _Page(200, BOB_RESULTS)

    monkeypatch.setattr(norte, "get", fake_get)
    bizkaia = norte.Bizkaia()
    notices = bizkaia.find(None, dt.date(2026, 1, 1), TODAY)
    assert [n.key for n in notices] == ["bop48:2026-II-946"]
    assert notices[0].title == "Arrendamiento de la vivienda 1.º C del barrio de Eguen, 3. (Ayuntamiento de Gizaburuaga)"
    params = asked[0][1]
    assert params["_IYBIWBCC_dateFromBolMonth"] == 0 and params["_IYBIWBCC_dateToBolMonth"] == 11
    assert len(asked) == 1
    text = bizkaia.text(None, notices[0])
    assert len(asked) == 1 and text.splitlines()[1] == "AYUNTAMIENTO DE GIZABURUAGA"
    program = sources.bop_program(text, notices[0].url, notices[0].published, TODAY, "48", bizkaia.name)
    assert program is not None and program["name"].endswith("Gizaburuaga")


def test_bizkaia_bot_challenge_is_an_error_not_an_empty_week(monkeypatch):
    page = "<html>Please enable JavaScript to view the page content. What code is in the image?</html>"
    monkeypatch.setattr(norte, "get", lambda session, url, **kw: _Page(200, page))
    with pytest.raises(norte.BotChallenge):
        norte.Bizkaia().find(None, dt.date(2026, 12, 1), TODAY)


def test_northern_bulletins_have_their_own_provinces():
    assert [b.key_prefix for b in norte.BULLETINS] == ["bop31:", "bop20:", "bop01:"]   # Bizkaia: captcha
