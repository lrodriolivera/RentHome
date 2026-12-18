"""Boletines de Andalucía con buscador propio (Córdoba, Cádiz): listados y recorte del texto, sin red."""
from __future__ import annotations

import datetime as dt

import pytest
import requests

from renthome.web import bulletins_andalucia as andalucia
from renthome.web import opportunity_sources as sources
from renthome.web.bulletins import Notice

TODAY = dt.date(2026, 12, 17)


class _Page:
    def __init__(self, text: str = "", content: bytes = b""):
        self.status_code, self.text, self.content = 200, text, content or text.encode()

    def raise_for_status(self):
        pass


@pytest.fixture
def web(monkeypatch):
    """Respuestas por fragmento de URL (o de sus parámetros); guarda cada petición."""
    pages: dict[str, _Page] = {}
    asked: list[tuple[str, dict]] = []

    def fake_get(session, url, **kw):
        params = kw.get("params") or {}
        asked.append((url, params))
        wanted = f"{url}?{'&'.join(f'{k}={v}' for k, v in params.items())}"
        for fragment, page in pages.items():
            if fragment in wanted:
                return page
        raise requests.HTTPError(f"sin respuesta para {wanted}")

    monkeypatch.setattr(andalucia, "get", fake_get)
    monkeypatch.setattr(andalucia, "pause", lambda *a: None)
    return pages, asked


# ---------- Córdoba ----------

def _cordoba_row(entity: str, title: str, day: str, ident: str) -> str:
    return (f'<li class="announcement list-group-item border-bottom"><h3>{entity}</h3><p> <!-- -->{title}<!-- --> </p>'
            f'<p class="ps-2"><a class="pdf justify-content-start" href="/visor-pdf/{day}/{ident}.pdf">PDF {ident}</a>'
            f"</p></li>")


def _cordoba_results(*rows: str, total: int | None = None) -> str:
    total = len(rows) if total is None else total
    return f'<wec-pagination currentpage="1" perpage="100" totalItems="{total}"></wec-pagination><ul>{"".join(rows)}</ul>'


def test_cordoba_reads_entity_title_date_and_pdf_from_the_search(web):
    pages, asked = web
    viso = _cordoba_row("Ayuntamiento de El Viso", "Convocatoria del proceso adjudicaci&oacute;n arrendamiento de dos "
                        "Viviendas Rurales de titularidad municipal", "06-05-2025", "BOP-A-2025-1286")
    lucena = _cordoba_row("Ayuntamiento de Lucena", "Subvenciones a inquilinos de viviendas", "01-06-2025",
                          "BOP-A-2025-1796")
    pages["texto=arrendamiento"] = _Page(_cordoba_results(viso))
    pages["texto=alquiler"] = _Page(_cordoba_results(viso, lucena))
    pages["texto=vivienda"] = _Page(_cordoba_results())
    notices = andalucia.Cordoba().find(None, dt.date(2025, 1, 1), TODAY)
    assert [n.key for n in notices] == ["bop14:BOP-A-2025-1286", "bop14:BOP-A-2025-1796"]     # sin repetidos
    first = notices[0]
    assert first.url == "https://bop.dipucordoba.es/visor-pdf/06-05-2025/BOP-A-2025-1286.pdf"
    assert first.published == dt.date(2025, 5, 6)
    assert first.title.startswith("Convocatoria del proceso adjudicación") and first.title.endswith("(Ayuntamiento de El Viso)")
    assert asked[0][1]["fechaIni"] == "2025-01-01" and asked[0][1]["fechaFin"] == "2026-12-17"
    assert asked[0][1]["seccion"] == 5


def test_cordoba_splits_the_dates_when_a_search_overflows_one_page(web, monkeypatch):
    pages, asked = web
    monkeypatch.setattr(andalucia.Cordoba, "words", ("vivienda",))
    monkeypatch.setattr(andalucia.Cordoba, "page_size", 1)
    row = _cordoba_row("Ayuntamiento de Baena", "Arrendamiento de vivienda", "10-12-2026", "BOP-A-2026-1")
    pages["fechaIni=2026-12-01&fechaFin=2026-12-10"] = _Page(_cordoba_results(row, total=2))
    pages["fechaIni=2026-12-01&fechaFin=2026-12-05"] = _Page(_cordoba_results(row))
    pages["fechaIni=2026-12-06&fechaFin=2026-12-10"] = _Page(_cordoba_results(row.replace("-1.pdf", "-2.pdf")))
    notices = andalucia.Cordoba().find(None, dt.date(2026, 12, 1), dt.date(2026, 12, 10))
    assert [n.key for n in notices] == ["bop14:BOP-A-2026-1", "bop14:BOP-A-2026-2"] and len(asked) == 3


def test_cordoba_text_is_the_pdf_under_the_council_header(web, monkeypatch):
    pages, _ = web
    pages["BOP-A-2025-1286.pdf"] = _Page(content=b"%PDF")
    monkeypatch.setattr(andalucia, "pdf_text", lambda data: "Se convoca el arrendamiento de dos viviendas.")
    notice = Notice(key="bop14:BOP-A-2025-1286", url="https://bop.dipucordoba.es/visor-pdf/06-05-2025/BOP-A-2025-1286.pdf",
                    published=dt.date(2025, 5, 6), title="Convocatoria arrendamiento viviendas (Ayuntamiento de El Viso)")
    lines = andalucia.Cordoba().text(None, notice).splitlines()
    assert lines[:3] == ["Publicado el 6 de mayo de 2025", "AYUNTAMIENTO DE EL VISO",
                         "Se convoca el arrendamiento de dos viviendas."]


def test_long_titles_keep_the_entity_and_non_offers_are_skipped():
    title = andalucia.titled("Bases " + "muy largas " * 40, "Ayuntamiento de Algar")
    assert title.endswith("(Ayuntamiento de Algar)")
    cordoba = andalucia.Cordoba()

    def wanted(text: str) -> bool:
        return cordoba.wanted(Notice(key="k", url="u", title=text))

    assert wanted("Convocatoria del proceso adjudicación arrendamiento de dos viviendas de titularidad municipal (El Viso)")
    assert not wanted("Información pública cesión gratuita de solar para construcción de viviendas protegidas "
                      "en régimen de alquiler (Ayuntamiento de Fuente Carreteros)")
    assert not wanted("Resolución por la que se publica la adjudicación del arrendamiento de dos viviendas (El Viso)")
    assert not wanted("Convocatoria para la selección de un puesto de Técnico (Empresa Provincial de Vivienda)")


# ---------- Cádiz ----------

def _cadiz_entry(number: str, day_month: str, year: str = "2026") -> str:
    return (f"<div class=\"listWEntry noticiaEntry\"><a href='/boletin/Boletin-numero-{number}-del-ano-{year}'>"
            f'<div class="listData"><h3>Boletín número {number}</h3><p class="ewDate">'
            f'<span class="dayOfTheWeek">miércoles</span>\n<span class="dayAndMonth">{day_month}</span>\n'
            f'<span class="dayOfTheWeek">{year}</span></p></div></a></div>')


CADIZ_SUMMARY = """<h3>ADMINISTRACION LOCAL</h3>
<p><a href="/export/sites/default/.boletines_pdf/2026/07_julio/BOP134_15-07-26.pdf#page=1" target="_blank"><strong> 192.468.- Ayuntamiento de Algar .</strong> Acuerdo de aprobaci&oacute;n de los pliegos reguladores para la adjudicaci&oacute;n de la vivienda municipal de car&aacute;cter social.</a></p>
<p><a href="/export/sites/default/.boletines_pdf/2026/07_julio/BOP134_15-07-26.pdf#page=4" target="_blank"><strong> 212.114.- Ayuntamiento de Trebujena.</strong> Aprobaci&oacute;n inicial del reglamento del Consejo Local de la Infancia.</a></p>"""


def test_cadiz_finds_bulletins_by_word_and_reads_their_summaries(web, monkeypatch):
    pages, asked = web
    monkeypatch.setattr(andalucia.Cadiz, "words", ("vivienda",))
    # una página llena (15 boletines) que aún no llega al inicio: se pide la siguiente
    full = "".join(_cadiz_entry("134", "15&#160;julio") for _ in range(15))
    pages["page=1&texto=vivienda&anno=2026"] = _Page(full)
    pages["page=2&texto=vivienda&anno=2026"] = _Page(_cadiz_entry("100", "2&#160;junio"))
    pages["Boletin-numero-134-del-ano-2026"] = _Page(CADIZ_SUMMARY)
    notices = andalucia.Cadiz().find(None, dt.date(2026, 7, 1), TODAY)
    assert [n.key for n in notices] == ["bop11:2026-192468", "bop11:2026-212114"]
    algar = notices[0]
    assert algar.published == dt.date(2026, 7, 15)
    assert algar.url.endswith("/2026/07_julio/BOP134_15-07-26.pdf#page=1")
    assert algar.document_url == "https://www.bopcadiz.es/export/sites/default/.boletines_pdf/2026/07_julio/BOP134_15-07-26.pdf"
    assert algar.title == ("Acuerdo de aprobación de los pliegos reguladores para la adjudicación de la vivienda municipal "
                           "de carácter social (Ayuntamiento de Algar)")
    assert not any("Boletin-numero-100" in url for url, _ in asked)                # fuera del intervalo
    assert sum("list-inner" in url for url, _ in asked) == 2


CADIZ_PDF = """Página 2
B.O.P. DE CADIZ NUM. 134 15 de julio de 2026
 11/06/2026. El Tesorero, Eduardo del Junco. Firmado.
Nº 112.143
ADMINISTRACION LOCAL
AYUNTAMIENTO DE ALGAR
ANUNCIO
ACUERDO\tDEL\tPLENO para la adjudicación de la vivienda municipal de carácter social.
Página 3
15 de julio de 2026 B.O.P. DE CADIZ NUM. 134
La renta asciende a 110 euros mensuales.
 En Algar, a 1 de julio de 2026. El Alcalde. Firmado.          Nº 192.468
___________________
AYUNTAMIENTO DE TREBUJENA
Aprobación inicial del reglamento.
Nº 212.114"""


def test_cadiz_cuts_the_notice_between_number_marks_and_reuses_the_pdf(web, monkeypatch):
    pages, asked = web
    pages["BOP134_15-07-26.pdf"] = _Page(content=b"%PDF")
    read: list[tuple[int, int]] = []

    def fake_pages(data, first, last):
        read.append((first, last))
        return CADIZ_PDF

    monkeypatch.setattr(andalucia, "pdf_pages", fake_pages)
    pdf = "https://www.bopcadiz.es/export/sites/default/.boletines_pdf/2026/07_julio/BOP134_15-07-26.pdf"
    cadiz = andalucia.Cadiz()
    algar = Notice(key="bop11:2026-192468", url=pdf + "#page=1", published=dt.date(2026, 7, 15), document_url=pdf,
                   title="Pliegos para la adjudicación de la vivienda municipal (Ayuntamiento de Algar)")
    text = cadiz.text(None, algar)
    assert text.splitlines()[:2] == ["Publicado el 15 de julio de 2026", "AYUNTAMIENTO DE ALGAR"]
    assert "110 euros mensuales" in text and "ACUERDO DEL PLENO" in text
    assert "Tesorero" not in text and "TREBUJENA" not in text and "B.O.P." not in text and "Nº" not in text
    trebujena = Notice(key="bop11:2026-212114", url=pdf + "#page=4", published=dt.date(2026, 7, 15),
                       document_url=pdf, title="Reglamento (Ayuntamiento de Trebujena)")
    assert "Aprobación inicial del reglamento." in cadiz.text(None, trebujena)
    assert sum(url == pdf for url, _ in asked) == 1                                   # un solo PDF por boletín
    assert read == [(0, 4), (3, 7)]
    program = sources.bop_program(text, algar.url, algar.published, TODAY, "11", "BOP de Cádiz")
    assert program and program["name"] == "Alquiler de vivienda municipal en Algar"
