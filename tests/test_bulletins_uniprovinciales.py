"""Boletines de Madrid (BOCM), Murcia (BORM) y Cantabria (BOC), sin red: respuestas copiadas de las webs."""
from __future__ import annotations

import datetime as dt
import json

import pytest

from renthome.web import bulletins_uniprovinciales as uni
from renthome.web import opportunity_sources as sources
from renthome.web.bulletins import Notice, RobotsDisallowed

TODAY = dt.date(2026, 12, 17)


class _Response:
    def __init__(self, text: str = "", status: int = 200, headers: dict | None = None, content: bytes | None = None):
        self.text, self.status_code, self.headers = text, status, headers or {}
        self.content = content if content is not None else text.encode("iso-8859-1", "replace")
        self.encoding = None

    @property
    def is_redirect(self) -> bool:
        return self.status_code in (301, 302, 303, 307, 308)

    def json(self):
        return json.loads(self.text)


@pytest.fixture()
def offline(monkeypatch):
    """Sin pausas ni red: cada petición pasa por `answer(url, kw)`, que el test rellena."""
    calls: list[tuple[str, dict]] = []
    state = {"answer": lambda url, kw: _Response()}

    def fake(session, url, **kw):
        calls.append((url, kw))
        return state["answer"](url, kw)

    monkeypatch.setattr(uni, "get", fake)
    monkeypatch.setattr(uni, "post", fake)
    monkeypatch.setattr(uni, "pause", lambda seconds=0: None)
    monkeypatch.setattr(uni, "allowed", lambda session, url: True)
    return state, calls


def _recognise(bulletin, notice: Notice, text: str) -> dict | None:
    return sources.bop_program(sources.with_title(text, notice), notice.url, notice.published, TODAY,
                               bulletin.province, bulletin.name)


# ---------- Madrid ----------

BOCM_ROW = """<article id="node-927577" class="node node-orden" about="/bocm-20250527-67" typeof="sioc:Item">
<div class="field field-name-field-short-description field-type-text-long field-label-hidden">
<div class="field-items"><div class="field-item even"><p>– Pozuelo de Alarcón. Otros anuncios. Convocatoria adjudicación viviendas \t</p>
</div></div></div></article>"""
BOCM_SALE = BOCM_ROW.replace("20250527-67", "20260615-76").replace(
    "Pozuelo de Alarcón. Otros anuncios. Convocatoria adjudicación viviendas", "Navalafuente. Contratación. Subasta viviendas")
POZUELO_TEXT = ("III. ADMINISTRACIÓN LOCAL AYUNTAMIENTO DE POZUELO DE ALARCÓN OTROS ANUNCIOS 67Pozuelo de Alarcón. "
                "Otros anuncios. Convocatoria adjudicación viviendas Se hace público que la Junta de Gobierno Local "
                "acordó: Primero..Convocar el concurso para la adjudicación de veintinueve (29) viviendas del parque de "
                "viviendas municipales, sitas en la Urbanización Miradores II, en régimen de arrendamiento, a precios "
                "asequibles para jóvenes menores de 35 años. Cuarto..Abrir el plazo de un mes para la presentación de "
                "solicitudes.")


def test_madrid_builds_clean_search_urls_and_pages_until_the_total():
    madrid = uni.Madrid()
    url = madrid.search_url("alquiler", dt.date(2026, 12, 10), TODAY, 0)
    assert url == ("https://www.bocm.es/advanced-search/p/field_bulletin_field_date/date__10-12-2026"
                   "/field_bulletin_field_date_1/date__17-12-2026/busqueda/alquiler/seccion/8387")
    assert madrid.search_url("alquiler", dt.date(2026, 12, 10), TODAY, 2).endswith("/seccion/8387/page/2")


def test_madrid_finds_notices_with_date_entity_and_json(offline):
    state, calls = offline
    pages = {0: BOCM_ROW + "Mostrando 1 - 10 registros de 12", 1: BOCM_SALE + "Mostrando 11 - 12 registros de 12"}
    state["answer"] = lambda url, kw: _Response(pages[int(url.rsplit("/page/", 1)[1]) if "/page/" in url else 0])
    madrid = uni.Madrid()
    madrid.words = ("arrendamiento",)
    notices = madrid.find(None, dt.date(2025, 1, 1), TODAY)
    assert len(calls) == 2
    pozuelo, sale = notices
    assert pozuelo.key == "bop28:BOCM-20250527-67" and pozuelo.published == dt.date(2025, 5, 27)
    assert pozuelo.url == "https://www.bocm.es/bocm-20250527-67"
    assert pozuelo.document_url == "https://www.bocm.es/boletin/CM_Orden_BOCM/2025/05/27/BOCM-20250527-67.json"
    assert pozuelo.title == "Convocatoria adjudicación viviendas (Ayuntamiento de Pozuelo de Alarcón)"
    assert madrid.wanted(pozuelo) and sale.title == "Subasta viviendas (Ayuntamiento de Navalafuente)"


def test_madrid_text_is_recognised_as_municipal_rental(offline):
    state, _ = offline
    state["answer"] = lambda url, kw: _Response(json.dumps({"text": POZUELO_TEXT}))
    madrid = uni.Madrid()
    notice = Notice(key="bop28:BOCM-20250527-67", url="https://www.bocm.es/bocm-20250527-67",
                    published=dt.date(2025, 5, 27), title="Convocatoria adjudicación viviendas (Ayuntamiento de Pozuelo de Alarcón)",
                    document_url="https://www.bocm.es/boletin/CM_Orden_BOCM/2025/05/27/BOCM-20250527-67.json")
    text = madrid.text(None, notice)
    assert text.startswith("Publicado el 27 de mayo de 2025\nAYUNTAMIENTO DE POZUELO DE ALARCÓN\n")
    values = _recognise(madrid, notice, text)
    assert values and values["municipality"] == "28115" and values["deadline"] == dt.date(2025, 6, 27)


def test_madrid_sale_of_municipal_houses_is_not_a_rental(offline):
    state, _ = offline
    state["answer"] = lambda url, kw: _Response(json.dumps({"text": (
        "III. ADMINISTRACIÓN LOCAL AYUNTAMIENTO DE NAVALAFUENTE CONTRATACIÓN Subasta para la enajenación de dos "
        "viviendas municipales. Plazo de veinte días naturales para presentar ofertas.")}))
    madrid = uni.Madrid()
    notice = Notice(key="bop28:BOCM-20260615-76", url="u", published=dt.date(2026, 6, 15),
                    title="Subasta viviendas (Ayuntamiento de Navalafuente)", document_url="https://www.bocm.es/x.json")
    assert _recognise(madrid, notice, madrid.text(None, notice)) is None


def test_madrid_skips_notices_whose_pdf_robots_forbids(offline, monkeypatch):
    _, calls = offline
    monkeypatch.setattr(uni, "allowed", lambda session, url: not url.endswith("BOCM-20260630-2.PDF"))
    notice = Notice(key="bop28:BOCM-20260630-2", url="https://www.bocm.es/bocm-20260630-2",
                    document_url="https://www.bocm.es/boletin/CM_Orden_BOCM/2026/06/30/BOCM-20260630-2.json")
    with pytest.raises(RobotsDisallowed):
        uni.Madrid().text(None, notice)
    assert calls == []


# ---------- Murcia ----------

BORM_SEARCH = json.dumps({"anuncios": [
    {"idAnuncio": 842328, "numero": 1646, "fechaPublicacion": "15-04-2026", "anunciante": "Fortuna",
     "sumario": "Adjudicación de viviendas de promoción pública en el municipio de Fortuna (Expte. N.º 535/2026)."},
    {"idAnuncio": 842400, "numero": 1700, "fechaPublicacion": "16-04-2026", "anunciante": "San Pedro del Pinatar",
     "sumario": "Licitación del arrendamiento de un quiosco en el parque municipal."},
    {"idAnuncio": 842500, "numero": 1853, "fechaPublicacion": "27-04-2026", "anunciante": "Molina de Segura",
     "sumario": "Aprobación definitiva de la ordenanza de uso de viviendas municipales en alquiler asequible."}]})
FORTUNA_TXT = """IV. Administración Local
Fortuna
1646	Adjudicación de viviendas de promoción pública en el municipio de Fortuna (Expte. N.º 535/2026).
Se hace pública la convocatoria, aprobada por la Junta de Gobierno Local, para elaboración de la lista para
adjudicación por parte de la Comunidad Autónoma del arrendamiento de viviendas vacantes de promoción pública
en el municipio de Fortuna. Plazo de un mes a contar desde la presente publicación."""


def test_murcia_searches_each_word_in_local_administration(offline):
    state, calls = offline
    state["answer"] = lambda url, kw: _Response(BORM_SEARCH)
    murcia = uni.Murcia()
    notices = murcia.find(None, dt.date(2026, 4, 1), TODAY)
    assert len(calls) == len(murcia.words) and len(notices) == 3       # repetidos entre palabras: una vez
    url, kw = calls[0]
    assert url == "https://www.borm.es/services/buscador" and kw["headers"]["Accept"] == "application/json"
    assert kw["json"]["idApartado"] == "8" and kw["json"]["fechaDesde"] == "01/04/2026" and not kw["allow_redirects"]
    fortuna = notices[0]
    assert fortuna.key == "bop30:842328" and fortuna.published == dt.date(2026, 4, 15)
    assert fortuna.url == "https://www.borm.es/#/home/anuncio/15-04-2026/1646"
    assert fortuna.title.endswith("(Fortuna)")
    assert [murcia.wanted(n) for n in notices] == [True, False, False]


def test_murcia_text_is_recognised(offline):
    state, _ = offline
    state["answer"] = lambda url, kw: _Response(FORTUNA_TXT)
    murcia = uni.Murcia()
    notice = Notice(key="bop30:842328", url="https://www.borm.es/#/home/anuncio/15-04-2026/1646",
                    published=dt.date(2026, 4, 15), document_url="https://www.borm.es/services/anuncio/842328/txt",
                    title="Adjudicación de viviendas de promoción pública en el municipio de Fortuna. (Fortuna)")
    text = murcia.text(None, notice)
    assert text.splitlines()[1] == "AYUNTAMIENTO DE FORTUNA"
    values = _recognise(murcia, notice, text)
    assert values and values["municipality"] == "30020" and values["deadline"] == dt.date(2026, 5, 15)


def test_murcia_bot_check_is_reported_not_followed(offline):
    state, _ = offline
    state["answer"] = lambda url, kw: _Response(status=302, headers={"Location": "https://validate.perfdrive.com/?ssa=1"})
    with pytest.raises(uni.BotCheck):
        uni.Murcia().find(None, dt.date(2026, 12, 1), TODAY)

    def undecodable(url, kw):        # requests no sabe leer la redirección con la tilde del User-Agent
        raise UnicodeDecodeError("utf-8", b"\xf3", 0, 1, "invalid continuation byte")
    state["answer"] = undecodable
    with pytest.raises(uni.BotCheck):
        uni.Murcia().find(None, dt.date(2026, 12, 1), TODAY)


# ---------- Cantabria ----------

BOC_LIST = """<p><a href="#contenido">Saltar al contenido</a></p>
<li>La b&uacute;squeda realizada ha encontrado 3 anuncios.</li>
<h2>Ayuntamiento de Herrer&iacute;as </h2>
  <span class="spanH4">Informaci&oacute;n P&uacute;blica </span>
  <p>Bases reguladoras de la convocatoria para la adjudicaci&oacute;n en alquiler social de vivienda en Camijanes.</p>
  <div class="enlacesDoc"><div class="tipoPDFanuncio">
    <a href="verAnuncioAction.do?idAnuBlob=420805" target="_blank" title="Nueva ventana">
      PDF (BOC-2025-4791)
    </a></div></div>
<h2>Concejo Abierto de Barrio de Hermandad de Campoo de Suso </h2>
  <span class="spanH4">Anuncio </span>
  <p>Pliego de condiciones para el alquiler de Vivienda Ocasional.</p>
  <div class="enlacesDoc"><div class="tipoPDFanuncio">
    <a href="verAnuncioAction.do?idAnuBlob=443586" target="_blank">PDF (BOC-2026-9177)</a></div></div>
<h2>Consejer&iacute;a de Fomento, Vivienda, Ordenaci&oacute;n del Territorio y Medio Ambiente </h2>
  <span class="spanH5">Secretar&iacute;a General </span><br/><br/>
  <span class="spanH4">Resoluci&oacute;n </span>
  <p>Resoluci&oacute;n de concesi&oacute;n de ayudas al alquiler de vivienda para j&oacute;venes.</p>
  <div class="enlacesDoc"><div class="tipoPDFanuncio">
    <a href="verAnuncioAction.do?idAnuBlob=435552" target="_blank">PDF (BOC-2026-4017)</a></div></div>"""
TOO_MANY = "<li>La b&uacute;squeda realizada devuelve m&aacute;s de 300 resultados. Introduzca m&aacute;s criterios.</li>"
CAMALENO_PDF = """Boletín Oficial de Cantabria
boc.cantabria.esPág. 1203
LUNES, 3 DE FEBRERO DE 2025 - BOC NÚM. 23 1/2
CVE-2025-876
3. CONTRATACIÓN ADMINISTRATIVA
AYUNTAMIENTO DE CAMALEÑO
Anuncio de licitación para el arrendamiento de una vivienda en las antiguas escuelas de Turieno.
Objeto: arrendamiento de una vivienda municipal. Presentación de proposiciones: plazo de quince días naturales."""


def test_cantabria_groups_notices_under_their_issuer(offline):
    state, calls = offline
    state["answer"] = lambda url, kw: _Response(BOC_LIST)
    cantabria = uni.Cantabria()
    cantabria.words = ("alquiler vivienda",)
    notices = cantabria.find(None, dt.date(2025, 1, 1), TODAY)
    url, kw = calls[0]
    assert url == "https://boc.cantabria.es/boces/busquedaAnuncios.do"
    assert kw["data"]["anuncioBean.entrad"] == "alquiler vivienda" and kw["data"]["anuncioBean.tipoTexto"] == "1"
    assert [n.key for n in notices] == ["bop39:BOC-2025-4791", "bop39:BOC-2026-9177", "bop39:BOC-2026-4017"]
    herrerias, barrio, _ = notices
    assert herrerias.url == "https://boc.cantabria.es/boces/verAnuncioAction.do?idAnuBlob=420805"
    assert herrerias.title.endswith("en Camijanes. (Ayuntamiento de Herrerías)") and herrerias.published is None
    assert barrio.title.endswith("(Concejo Abierto de Barrio de Hermandad de Campoo de Suso)")
    assert [cantabria.wanted(n) for n in notices] == [True, True, False]


def test_cantabria_splits_the_window_when_over_300_results(offline):
    state, calls = offline
    state["answer"] = lambda url, kw: _Response(TOO_MANY if not calls[1:] else BOC_LIST)
    cantabria = uni.Cantabria()
    cantabria.words = ("alquiler vivienda",)
    notices = cantabria.find(None, dt.date(2026, 6, 1), dt.date(2026, 6, 30))
    windows = [(kw["data"]["anuncioBean.fecDesdeString"], kw["data"]["anuncioBean.fecHastaString"]) for _, kw in calls]
    assert windows == [("01/06/2026", "30/06/2026"), ("01/06/2026", "15/06/2026"), ("16/06/2026", "30/06/2026")]
    assert len(notices) == 3


def test_cantabria_gives_up_on_a_window_that_never_fits(offline):
    state, calls = offline
    state["answer"] = lambda url, kw: _Response(TOO_MANY)
    cantabria = uni.Cantabria()
    cantabria.words = ("vivienda",)
    assert cantabria.find(None, dt.date(2026, 6, 1), dt.date(2026, 6, 16)) == []
    assert len(calls) == 2 ** (cantabria.max_splits + 1) - 1


def test_cantabria_takes_the_date_from_the_pdf_and_recognises_it(offline, monkeypatch):
    state, _ = offline
    state["answer"] = lambda url, kw: _Response(content=b"%PDF")
    monkeypatch.setattr(uni, "pdf_text", lambda data: CAMALENO_PDF)
    cantabria = uni.Cantabria()
    notice = Notice(key="bop39:BOC-2025-876", url="https://boc.cantabria.es/boces/verAnuncioAction.do?idAnuBlob=415738",
                    title="Anuncio de licitación para el arrendamiento de una vivienda. (Ayuntamiento de Camaleño)")
    text = cantabria.text(None, notice)
    assert text.startswith("Publicado el 3 de febrero de 2025\nAYUNTAMIENTO DE CAMALEÑO\n")
    values = _recognise(cantabria, notice, text)
    assert values and values["municipality"] == "39015" and values["opens"] == dt.date(2025, 2, 3)
    assert values["deadline"] == dt.date(2025, 2, 18)


def test_cantabria_rental_by_auction_is_recognised():
    text = ("Publicado el 24 de noviembre de 2026\nCONCEJO ABIERTO DE BARRIO DE HERMANDAD DE CAMPOO DE SUSO\n"
            "Pliego de condiciones para el alquiler de Vivienda Ocasional. La Asamblea Vecinal aprobó los pliegos "
            "para el alquiler de una Vivienda Ocasional, mediante subasta pública. Presentación de proposiciones.")
    notice = Notice(key="bop39:BOC-2026-9177", url="u", published=dt.date(2026, 11, 24))
    values = _recognise(uni.Cantabria(), notice, text)
    assert values and values["municipality"] == "39032"


def test_madrid_short_titles_are_filtered_loosely():
    madrid = uni.Madrid()

    def wanted(title: str) -> bool:
        return madrid.wanted(Notice(key="k", url="u", title=title))
    assert wanted("Arrendamiento vivienda (Ayuntamiento de X)") and wanted("Licitación (Ayuntamiento de Villa del Prado)")
    assert not wanted("Extracto convocatoria subvenciones (Ayuntamiento de Leganés)")
    assert not wanted("Ordenanza (Ayuntamiento de Griñón)") and not wanted("Licencia actividad (Ayuntamiento de Pinto)")


def test_madrid_title_split_handles_dashes_and_districts():
    assert uni.Madrid.split_title("— Santa María de la Alameda. Contratación. Arrendamiento vivienda") == (
        "Arrendamiento vivienda", "Santa María de la Alameda")
    assert uni.Madrid.split_title("– Madrid. Distrito de Usera. Otros anuncios. Extracto convocatoria subvenciones") == (
        "Otros anuncios. Extracto convocatoria subvenciones", "Madrid")
    assert uni.Madrid.issuer("Mancomunidad de Servicios Sociales THAM") == "Mancomunidad de Servicios Sociales THAM"
