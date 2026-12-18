"""Boletines de la Comunitat Valenciana (Valencia, Castellón, Alicante), sin red: respuestas de muestra."""
from __future__ import annotations

import datetime as dt
import json

import pytest

from renthome.web import bulletins_valencia as vlc
from renthome.web import opportunity_sources as sources
from renthome.web import territory
from renthome.web.bulletins import Notice

TODAY = dt.date(2026, 12, 17)


class _Page:
    def __init__(self, text: str = "", content: bytes = b""):
        self.text, self.content, self.status_code = text, content or text.encode(), 200


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(vlc, "pause", lambda *a: None)


# ---------- Valencia ----------

VLC_PORTAL = """<html><form id="j_idt134" name="j_idt134" method="post">
<input type="hidden" name="j_idt134" value="j_idt134" />
<input id="numeroRegistro:field" name="numeroRegistro:field" type="text" />
<input id="filtroCalendarioIni_input" name="filtroCalendarioIni_input" type="text" value="17/12/2026" />
<input id="filtroCalendarioFin_input" name="filtroCalendarioFin_input" type="text" value="17/12/2026" />
<input id="buscador" name="buscador" type="text" />
<input id="j_idt179:field_focus" name="j_idt179:field_focus" type="text" />
<select id="j_idt179:field_input" name="j_idt179:field_input"><option selected="selected"></option>
<option value="2" data-escape="true">Consell de la Generalitat Valenciana</option>
<option value="8" data-escape="true">Municipis</option></select>
<input id="j_idt204_input" name="j_idt204_input" type="checkbox" aria-label="Cerca al contingut" />
<button id="buscarBtn" name="buscarBtn" type="submit">Cerca</button>
<input type="hidden" name="javax.faces.ViewState" id="j_id1:javax.faces.ViewState:4" value="-59:-36" />
</form></html>"""


def _vlc_item(n: int, entity: str | None, title: str, register: str, published: str) -> str:
    head = (f'<div id="list:{n}:j_idt245" class="ui-panel ui-widget ui-widget-content ui-corner-all entidad '
            f'entidad-8-1"><div id="list:{n}:j_idt245_content" class="ui-panel-content ui-widget-content">'
            f'{entity}</div></div>') if entity else ""
    return (f'<div class="ui-datagrid-column"><div class="seccion seccion-8"><div class="ui-panel-content '
            f'ui-widget-content"><a href="#" class="toggler"></a>Municipis</div></div>{head}'
            f'<div class="contenido"><div class="sumario"><a id="list:{n}:j_idt251" href="#" class="enlace" '
            f'title="Anunci en PDF">{title}</a></div><span class="info"><span class="negrita">Núm. registre: '
            f'</span>{register}<span class="negrita">Data publicació: </span><a href="#" title="Butlletí complet">'
            f'<span title="Butlletí complet">{published}</span></a></span>'
            f'<a href="#" title="Anunci en PDF"><img src="pdf.svg" /></a></div></div>')


def _vlc_results(items: str, total: int) -> str:
    return ('<?xml version="1.0"?><partial-response><changes><update id="edictos"><![CDATA[<div id="edictos">'
            '<form id="j_idt239" name="j_idt239" method="post"><input type="hidden" name="j_idt239" value="j_idt239" />'
            f'{items}<script>PrimeFaces.cw("DataGrid","widget_list",{{id:"list",paginator:{{rows:25,rowCount:{total}}}}});'
            '</script></form></div>]]></update><update id="j_id1:javax.faces.ViewState:0"><![CDATA[-59:-37]]></update>'
            '</changes></partial-response>')


CERDA = "Anunci de l'Ajuntament de Cerdà sobre la convocatòria per a l'adjudicació d'un habitatge municipal en règim de lloguer social."


def test_valencia_form_fields_are_read_from_the_page_and_section_is_municipalities():
    form = vlc.Valencia()._form(VLC_PORTAL)
    assert form["form"] == "j_idt134" and form["javax.faces.ViewState"] == "-59:-36"
    assert form["j_idt179:field_input"] == "8"                       # «Municipis»
    assert "j_idt204_input" not in form and "j_idt179:field_focus" not in form


def test_valencia_entity_is_remembered_for_following_notices_and_others_are_skipped():
    items = (_vlc_item(0, "Ajuntament de Cerdà", CERDA, "2026/06048", "20/05/2026")
             + _vlc_item(1, None, "Anunci de l'Ajuntament de Cerdà sobre l'arrendament d'un habitatge.", "2026/06100",
                         "22/05/2026")
             + _vlc_item(2, "Mancomunitat de la Costera", "Anunci sobre habitatges", "2026/06200", "23/05/2026")
             + _vlc_item(3, "Ajuntament de València / Servici de Vivenda", "Anunci de l'Ajuntament de València sobre "
                         "habitatges en règim de lloguer", "2026/01821", "26/02/2026"))
    notices = vlc.Valencia()._items(vlc._faces_update(_vlc_results(items, 4), "edictos"))
    assert [n.key for n in notices] == ["bop46:2026-06048", "bop46:2026-06100", "bop46:2026-01821"]
    cerda = notices[0]
    assert cerda.title == f"{CERDA} (Ajuntament de Cerdà)" and cerda.published == dt.date(2026, 5, 20)
    assert cerda.url == "https://bop.dival.es/bop/downloads?anuncioNumReg=2026/06048&lang=es"
    assert notices[1].title.endswith("(Ajuntament de Cerdà)")
    assert notices[2].title.endswith("(Ajuntament de València)")


def test_valencia_searches_each_word_with_dates_and_follows_pages(monkeypatch):
    posts = []

    def fake_post(session, url, data=None, **kw):
        posts.append(data)
        if data.get("javax.faces.source") == "list":
            return _Page('<partial-response><changes><update id="list"><![CDATA['
                         + _vlc_item(25, "Ajuntament de Bellús", "Anunci de l'Ajuntament de Bellús sobre l'arrendament "
                                     "d'un habitatge.", "2026/02684", "17/12/2026") + "]]></update></changes></partial-response>")
        return _Page(_vlc_results(_vlc_item(0, "Ajuntament de Cerdà", CERDA, "2026/06048", "16/12/2026"),
                                  30 if data["buscador"] == "habitatge*" else 1))

    monkeypatch.setattr(vlc, "get", lambda session, url, **kw: _Page(VLC_PORTAL))
    monkeypatch.setattr(vlc, "post", fake_post)
    notices = vlc.Valencia().find(None, dt.date(2026, 12, 10), TODAY)
    searches = [p for p in posts if p["javax.faces.source"] == "buscarBtn"]
    assert [p["buscador"] for p in searches] == list(vlc.Valencia.words)
    assert searches[0]["filtroCalendarioIni_input"] == "10/12/2026" and searches[0]["javax.faces.partial.execute"] == "j_idt134"
    pages = [p for p in posts if p["javax.faces.source"] == "list"]
    assert len(pages) == 1 and pages[0]["list_first"] == "25" and pages[0]["j_idt239"] == "j_idt239"
    assert pages[0]["javax.faces.ViewState"] == "-59:-37"            # el que devolvió la búsqueda
    assert [n.key for n in notices] == ["bop46:2026-06048", "bop46:2026-02684"]   # sin duplicados


def test_valencia_titles_in_valencian_decide_what_is_downloaded():
    def title(text: str) -> Notice:
        return Notice(key="k", url="u", title=f"{text} (Ajuntament de Gandia)")
    wanted = vlc.Valencia().wanted
    assert wanted(title(CERDA))
    assert wanted(title("Anunci de l'Ajuntament de Castielfabib sobre la convocatòria de concurs per a l'arrendament de dos vivendes."))
    assert not wanted(title("Anunci de l'Ajuntament de Gandia sobre l'aprovació de la relació provisional d'admesos i "
                            "exclosos per a l'adjudicació de cinc habitatges."))
    assert not wanted(title("Anunci de l'Ajuntament d'Ontinyent sobre la convocatòria de subvencions destinades al lloguer "
                            "d'habitatge a les persones joves 2026."))
    assert not wanted(title("Anunci de l'Ajuntament de Tavernes Blanques sobre les bases reguladores d'ajuda per al "
                            "foment del parc d'habitatge en lloguer."))


def test_valencia_text_puts_the_town_hall_first_and_is_understood(monkeypatch):
    monkeypatch.setattr(vlc, "get", lambda session, url, **kw: _Page(content=b"%PDF"))
    monkeypatch.setattr(vlc, "pdf_text", lambda data: "Núm. 98\nM U N I C I P I O S\nAyuntamiento de Cerdà\n"
                        "Anuncio de convocatoria para la adjudicación de una vivienda municipal en régimen de "
                        "alquiler social. Plazo de veinte días naturales.")
    notice = Notice(key="bop46:2026-06048", url="https://bop.dival.es/x", published=dt.date(2026, 12, 9),
                    title=f"{CERDA} (Ajuntament de Cerdà)")
    text = vlc.Valencia().text(None, notice)
    assert text.splitlines()[:2] == ["Publicado el 9 de diciembre de 2026", "AJUNTAMENT DE CERDÀ"]
    program = sources.bop_program(text, notice.url, notice.published, TODAY, "46", "BOP de Valencia")
    assert program and program["municipality"] == territory.detect(["Cerdà"], {"46"}).code
    assert program["deadline"] == dt.date(2026, 12, 29) and program["status"] == "abierto"


# ---------- Castellón ----------

CAS_PAGE = """<html><form id="buscadorReducidaForm" name="buscadorReducidaForm">
<button id="buscadorReducidaForm:j_idt72" name="buscadorReducidaForm:j_idt72" type="submit"><span>Búsqueda Boletines</span></button>
<button id="buscadorReducidaForm:j_idt74" name="buscadorReducidaForm:j_idt74" type="submit"><span class="ui-button-text ui-c">Búsqueda Anuncios</span></button>
<input type="hidden" name="javax.faces.ViewState" id="j_id1:javax.faces.ViewState:3" value="VS&#43;1" />
</form></html>"""

CAS_TAB = """<partial-response><changes><update id="buscadorForm"><![CDATA[<form id="buscadorForm">
<input id="buscadorForm:textoCoincida" name="buscadorForm:textoCoincida" type="text" />
<select name="buscadorForm:select_anunciante_busqueda_input"><option value="77">PÉREZ GARCÍA, MARÍA</option></select>
<button id="buscadorForm:j_idt135" name="buscadorForm:j_idt135" type="submit">Buscar</button>
<button id="buscadorForm:j_idt152" name="buscadorForm:j_idt152" type="submit">Buscar</button>
</form>]]></update><update id="j_id1:javax.faces.ViewState:0"><![CDATA[VS2]]></update></changes></partial-response>"""


def _cas_row(n: int, published: str, number: str, subject: str, title: str, issuer: str, key: str) -> str:
    cells = "".join(f'<td role="gridcell"><span class="text">{c}</span></td>'
                    for c in ("122", published, number, subject, title, issuer))
    return (f'<tr data-ri="{n}" class="ui-widget-content">{cells}<td><a href="https://bop.dipcas.es/PortalBOP/api/'
            f'descargarAnuncio/es/{key}"><span>pdf</span></a></td></tr>')


CAS_ROWS = (_cas_row(0, "10/10/2026", "04387-2026", "Urbanismo y patrimonio", "llicitacion arrendamiento d...",
                     "AJUNTAMENT DE TÍRIG", "S9s7TxID3U")
            + _cas_row(1, "24/11/2026", "04993-2026", "Subastas", "SUBASTA PUBLICA VIVIENDA EN...",
                       "PÉREZ GARCÍA, MARÍA", "JLI3nzOEYB")
            + _cas_row(2, "15/12/2026", "05502-2026", "Ordenanzas y tasas", "MODIFICACIÓN DE ORDENANZAS ...",
                       "AJUNTAMENT DE BORRIANA/BURRIANA", "5ht9vegTLr")
            + _cas_row(3, "17/03/2026", "01113-2026", "Urbanismo y patrimonio", "Arrendamiento de viviendas ...",
                       "AJUNTAMENT DE LA SERRATELLA", "e0JJ9nRI2Q"))


def _cas_results(rows: str) -> str:
    return ('<partial-response><changes><update id="formListAnunciosBolAnt"><![CDATA[<table><tbody>' + rows
            + '</tbody></table>]]></update><update id="j_id1:javax.faces.ViewState:0"><![CDATA[VS3]]></update>'
              '</changes></partial-response>')


def test_castellon_opens_the_notice_tab_and_searches_with_ids_read_from_the_page(monkeypatch):
    posts = []

    def fake_post(session, url, data=None, **kw):
        posts.append(data)
        return _Page(CAS_TAB if data["javax.faces.source"].startswith("buscadorReducidaForm") else _cas_results(CAS_ROWS))

    monkeypatch.setattr(vlc, "get", lambda session, url, **kw: _Page(CAS_PAGE))
    monkeypatch.setattr(vlc, "post", fake_post)
    notices = vlc.Castellon().find(None, dt.date(2026, 1, 1), TODAY)
    assert posts[0]["javax.faces.source"] == "buscadorReducidaForm:j_idt74" and posts[0]["javax.faces.ViewState"] == "VS+1"
    searches = posts[1:]
    assert [p["buscadorForm:textoCoincida"] for p in searches] == list(vlc.Castellon.words)
    assert searches[0]["javax.faces.source"] == "buscadorForm:j_idt135" and searches[0]["javax.faces.ViewState"] == "VS2"
    assert searches[1]["javax.faces.ViewState"] == "VS3"
    assert searches[0]["buscadorForm:fechaInicial_input"] == "01/01/2026"
    # particular y ordenanza fuera; nada del particular en lo que se guarda
    assert [n.key for n in notices] == ["bop12:2026-04387", "bop12:2026-01113"]
    assert not any("PÉREZ" in n.title or "MARÍA" in n.title.upper() for n in notices)
    tirig = notices[0]
    assert tirig.title == "llicitacion arrendamiento d… (Ajuntament de Tírig)" and tirig.published == dt.date(2026, 10, 10)
    assert tirig.url == "https://bop.dipcas.es/PortalBOP/api/descargarAnuncio/es/S9s7TxID3U"
    assert notices[1].title == "Arrendamiento de viviendas… (Ajuntament de La Serratella)"


def test_castellon_window_drops_notices_outside_the_dates(monkeypatch):
    monkeypatch.setattr(vlc, "get", lambda session, url, **kw: _Page(CAS_PAGE))
    monkeypatch.setattr(vlc, "post", lambda session, url, data=None, **kw: _Page(
        CAS_TAB if data["javax.faces.source"].startswith("buscadorReducidaForm") else _cas_results(CAS_ROWS)))
    notices = vlc.Castellon().find(None, dt.date(2026, 10, 1), TODAY)
    assert [n.key for n in notices] == ["bop12:2026-04387"]


def test_castellon_truncated_titles_are_judged_loosely():
    wanted = vlc.Castellon().wanted
    assert wanted(Notice(key="k", url="u", title="llicitacion arrendamiento d… (Ajuntament de Tírig)"))
    assert wanted(Notice(key="k", url="u", title="ANUNCIO LICITACION ALQUILER… (Ajuntament de Barracas)"))
    assert not wanted(Notice(key="k", url="u", title="Modificación Puntual nº 47 (Ajuntament de Vinaròs)"))
    assert not wanted(Notice(key="k", url="u", title="Aprobación definitiva de la… (Ajuntament de Borriol)"))


def test_castellon_page_change_is_reported(monkeypatch):
    monkeypatch.setattr(vlc, "get", lambda session, url, **kw: _Page("<html>mantenimiento</html>"))
    with pytest.raises(ValueError):
        vlc.Castellon().find(None, dt.date(2026, 12, 1), TODAY)


@pytest.mark.parametrize(("raw", "shown"), [
    ("AJUNTAMENT DE TÍRIG", "Ajuntament de Tírig"),
    ("AJUNTAMENT DE LA SERRATELLA", "Ajuntament de La Serratella"),
    ("AJUNTAMENT DE CASTELLÓ DE LA PLANA", "Ajuntament de Castelló de la Plana"),
    ("AJUNTAMENT D'ALCALÀ DE XIVERT", "Ajuntament d'Alcalà de Xivert"),
    ("AJUNTAMENT DE LA VALL D'UIXÓ", "Ajuntament de La Vall d'Uixó"),
    ("Ajuntament de Benicolet", "Ajuntament de Benicolet"),
])
def test_town_hall_names_are_shown_in_normal_case(raw, shown):
    assert vlc.town_hall_name(raw) == shown


# ---------- Alicante ----------

def _ali_record(edicto: str, extracto: str, ampliacion: str, denominacion: str, section: str = "4",
                fecha: str = "22/04/2026") -> dict:
    return {"anyo": ["2026"], "nBop": ["74"], "fechaPublica": [fecha], "scgener": [section],
            "ampliacion": [ampliacion], "denominacion": [denominacion], "extracto": [extracto], "edicto": [edicto],
            "ubicacion": [f"https://www.dip-alicante.es/bop2/pdftotal/2026/04/22_74/2026_00{edicto}.pdf"]}


ALI_JSON = json.dumps({"bop": {"registro": [
    _ali_record("2699", "EXTRACTO CONVOCATORIA DE LAS BASES PARA LA CESIÓN DE VIVIENDAS MUNICIPALES EN RÉGIMEN DE "
                "ALQUILER SANT MATEU 102-104", "AYUNTAMIENTO ALCOY", "Alcoy/Alcoi"),
    _ali_record("4749", "DISOLUCIÓN DE LA ENTIDAD ASOCIACIÓN DE EMPRESAS DE VIVIENDAS", "DIRECCIÓN TERRITORIAL",
                "Alicante/Alacant", section="3"),
    _ali_record("5000", "CESIÓN DE VIVIENDAS", "MANCOMUNIDAD DE LA MARINA", "Dénia"),
    _ali_record("1", "VIVIENDA", "AYUNTAMIENTO ELCHE", "Elche/Elx", fecha="01/01/2025"),
]}})


def test_alicante_keeps_town_hall_records_from_the_json_service(monkeypatch):
    asked = []

    def fake_get(session, url, params=None, **kw):
        asked.append((url, params))
        return _Page("﻿" + ALI_JSON)

    monkeypatch.setattr(vlc, "get", fake_get)
    notices = vlc.Alicante().find(None, dt.date(2026, 1, 1), TODAY)
    assert all("/bop2/" not in url for url, _ in asked)                 # robots.txt veta /bop2/
    assert len(asked) == len(vlc.Alicante.words)
    assert "<desde>01/01/2026</desde><hasta>17/12/2026</hasta><texto>vivienda</texto>" in asked[0][1]["param"]
    assert [n.key for n in notices] == ["bop03:2026-2699"]               # ni Generalitat, ni mancomunidad, ni 2025
    alcoy = notices[0]
    assert alcoy.title.startswith("Extracto convocatoria de las bases para la cesión de viviendas municipales")
    assert alcoy.title.endswith("(Ayuntamiento de Alcoy/Alcoi)") and alcoy.published == dt.date(2026, 4, 22)
    assert alcoy.url.startswith("https://www.dip-alicante.es/bop2/")    # enlace para una persona


def test_alicante_empty_or_odd_answers_give_no_notices(monkeypatch):
    for answer in ("", "null", '{"bop": ""}', '{"bop": {"registro": []}}'):
        monkeypatch.setattr(vlc, "get", lambda session, url, a=answer, **kw: _Page(a))
        assert vlc.Alicante().find(None, dt.date(2026, 12, 1), TODAY) == []


def test_alicante_text_is_only_the_record_and_never_downloads_the_pdf(monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError("no se descarga nada de /bop2/")

    monkeypatch.setattr(vlc, "get", forbidden)
    notice = Notice(key="bop03:2026-2699", url="https://www.dip-alicante.es/bop2/pdftotal/2026/04/22_74/2026_002699.pdf",
                    published=dt.date(2026, 12, 9),
                    title="Extracto convocatoria de las bases para la cesión de viviendas municipales en régimen de "
                          "alquiler (Ayuntamiento de Alcoy/Alcoi)")
    text = vlc.Alicante().text(None, notice)
    assert text.splitlines()[1] == "AYUNTAMIENTO DE ALCOY/ALCOI"
    program = sources.bop_program(text, notice.url, notice.published, TODAY, "03", "BOP de Alicante")
    assert program and program["municipality"] == territory.detect(["Alcoy"], {"03"}).code


def test_valencian_bulletins_have_their_own_provinces_and_prefixes():
    prefixes = [b.key_prefix for b in vlc.BULLETINS]
    assert prefixes == ["bop46:", "bop12:", "bop03:"]
    assert all(b.province in territory.PROVINCES for b in vlc.BULLETINS)
