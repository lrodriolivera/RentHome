"""Boletines de provincia de la Comunitat Valenciana: Valencia, Castellón y Alicante.

Los ayuntamientos publican en castellano o en valenciano («arrendament d'un habitatge», «lloguer de
vivendes»); `opportunity_sources.bop_program` entiende los dos.

- Valencia: PrimeFaces (JSF). Busca en el título, sección «Municipis»; PDF por anuncio en castellano.
- Castellón: PrimeFaces (JSF). Busca en el texto completo; el listado trae el título recortado y el
  anunciante (también particulares: se descartan sin guardar nada de ellos). PDF por anuncio.
- Alicante: el buscador JSON de la sede está permitido, pero su robots.txt veta `/bop2/`, donde están
  los PDF: solo se guarda la ficha (entidad y título) y la oferta queda «sin verificar».
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import json
import re

from .bulletins import (
    TITLE_ACTION_RE,
    TITLE_HOUSING_RE,
    TITLE_REGULATION_RE,
    Bulletin,
    Notice,
    dated,
    get,
    issuer_header,
    pause,
    pdf_text,
    post,
    promising,
    summary_text,
    unique,
)

AJAX_HEADERS = {"Faces-Request": "partial/ajax", "X-Requested-With": "XMLHttpRequest"}
TOWN_HALL_RE = re.compile(r"^(ajuntament|ayuntamiento|entitat local|entidad local|eatim)\b", re.I)
# listas de admitidos, ayudas… en valenciano: `TITLE_REGULATION_RE` solo las conoce en castellano
VALENCIAN_REGULATION_RE = re.compile(r"\badmes|\bexclos|relaci[oó] (provisional|definitiva)|\bllista\b|"
                                     r"ordenan[cç]a|\bajud(a|es)\b|subvenci", re.I)


def promising_here(title: str) -> bool:
    """`promising` de siempre, sin las listas, ordenanzas y ayudas escritas en valenciano."""
    return promising(Notice(key="", url="", title=title)) and not VALENCIAN_REGULATION_RE.search(title)


def _date(text: str) -> dt.date | None:
    try:
        return dt.datetime.strptime(text.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _clean(text: str) -> str:
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _within(notices: list[Notice], since: dt.date, until: dt.date) -> list[Notice]:
    return unique([n for n in notices if n.published is None or since <= n.published <= until])


def _faces_update(xml: str, ident: str) -> str:
    """Contenido de `<update id="…">` de una respuesta parcial de JSF ("" si no viene)."""
    match = re.search(rf'<update id="{re.escape(ident)}"><!\[CDATA\[(.*?)\]\]></update>', xml, re.S)
    return match.group(1) if match else ""


def town_hall_name(name: str) -> str:
    """«AJUNTAMENT DE CASTELLÓ DE LA PLANA» → «Ajuntament de Castelló de la Plana» (título que se enseña)."""
    name = " ".join(name.split())
    if not name.isupper():
        return name
    match = re.match(r"(\w+(?: LOCAL(?: MENOR)?)?) (DE |DEL |D['’] ?)?(.+)$", name)
    if not match:
        return name.title()
    body, prep, rest = match.groups()
    rest = re.sub(r"(?<=\S )(De|Del|D['’])( ?)(La |Les |Els |El |L['’])?",
                  lambda m: m.group(0).lower(), rest.title())
    return f"{body.capitalize()} {(prep or '').lower()}{rest}"


def _pdf_with_issuer(session, notice: Notice) -> str:
    data = get(session, notice.url).content
    pause()
    entity = notice.title.rsplit(" (", 1)[-1].rstrip(")")
    return dated(f"{issuer_header(entity)}\n{pdf_text(data)}", notice.published)


# ---------- Valencia ----------

class Valencia(Bulletin):
    """PrimeFaces 8. Un GET da la cookie, el ViewState y los ids del formulario (cambian según la
    página por la que se entra: se leen cada vez). La búsqueda (POST AJAX) mira el título; se filtra por
    la sección «Municipis» y se pagina de 25 en 25. El PDF de cada anuncio tiene dirección fija."""
    province, name = "46", "BOP de Valencia"
    base = "https://bop.dival.es/bop/"
    portal = base + "xhtml/portal.xhtml"
    pdf_url = base + "downloads?anuncioNumReg={register}&lang=es"
    words = ("habitatge*", "vivend*", "viviend*")      # el comodín cubre singular y plural
    page_size, max_pages = 25, 8
    viewstate_re = re.compile(r'name="javax\.faces\.ViewState"[^>]*value="([^"]+)"')
    # la entidad solo sale delante del primero de sus anuncios: se recuerda para los siguientes
    item_re = re.compile(r'class="[^"]*\bentidad\b[^"]*"[^>]*><div[^>]*>([^<]*)</div>|'
                         r'<div class="sumario"><a [^>]*>(.*?)</a>.*?<span class="negrita">[^<]*</span>(\d{4}/\d{5}).*?'
                         r'title="Butllet[^"]*">(\d\d/\d\d/\d{4})', re.S)

    def _form(self, html: str) -> dict[str, str]:
        """Campos del formulario que contiene el botón «buscarBtn», con la sección «Municipis» elegida."""
        button = html.find('id="buscarBtn"')
        start, end = html.rfind("<form", 0, button), html.find("</form>", button)
        form = html[start:end]
        ident = re.search(r'<form id="([^"]+)"', form)
        viewstate = self.viewstate_re.search(form) or self.viewstate_re.search(html)
        if button < 0 or not ident or not viewstate:
            raise ValueError(f"{self.name}: el formulario de búsqueda ha cambiado")
        fields = {}
        for tag in re.findall(r"<input[^>]*>", form):
            name = re.search(r'name="([^"]+)"', tag)
            if not name or 'type="checkbox"' in tag or name.group(1).endswith(("_focus", "_filter")):
                continue
            value = re.search(r'value="([^"]*)"', tag)
            fields[name.group(1)] = htmllib.unescape(value.group(1)) if value else ""
        for select, options in re.findall(r'<select[^>]*name="([^"]+)"[^>]*>(.*?)</select>', form, re.S):
            municipalities = re.search(r'<option value="(\d+)"[^>]*>Municipis</option>', options)
            fields[select] = municipalities.group(1) if municipalities else ""
        return {**fields, "form": ident.group(1)}

    def _items(self, xml: str) -> list[Notice]:
        notices, entity = [], ""
        for heading, title, register, published in self.item_re.findall(xml):
            if heading:
                entity = _clean(heading).split(" / ")[0]    # «Ajuntament de València / Servici de Vivenda»
                continue
            if not TOWN_HALL_RE.search(entity):
                continue
            notices.append(Notice(key=f"{self.key_prefix}{register.replace('/', '-')}",
                                  url=self.pdf_url.format(register=register), published=_date(published),
                                  title=f"{_clean(title)} ({entity})"[:300]))
        return notices

    def _next_pages(self, session, results: str, viewstate: str) -> list[Notice]:
        """Páginas 2 y siguientes del listado (25 por página), hasta `max_pages`."""
        total = re.search(r"rowCount:(\d+)", results)
        grid = re.search(r'<form id="([^"]+)"[^>]*>\s*<input type="hidden" name="\1"', results)
        pages = min(-(-int(total.group(1)) // self.page_size), self.max_pages) if total else 1
        notices = []
        for page in range(1, pages if grid else 1):
            xml = post(session, self.portal, headers=AJAX_HEADERS, data={
                "javax.faces.partial.ajax": "true", "javax.faces.source": "list",
                "javax.faces.partial.execute": "list", "javax.faces.partial.render": "list",
                "javax.faces.behavior.event": "page", "javax.faces.partial.event": "page",
                "list_pagination": "true", "list_first": str(page * self.page_size), "list_rows": str(self.page_size),
                "list_skipChildren": "true", "list_encodeFeature": "true", grid.group(1): grid.group(1),
                "javax.faces.ViewState": viewstate}).text
            pause()
            notices += self._items(_faces_update(xml, "list"))
            viewstate = _faces_update(xml, "j_id1:javax.faces.ViewState:0") or viewstate
        return notices

    def _search(self, session, form: dict[str, str], word: str, since: dt.date, until: dt.date) -> list[Notice]:
        ident = form["form"]
        fields = {k: v for k, v in form.items() if k != "form"}
        xml = post(session, self.portal, headers=AJAX_HEADERS, data={
            "javax.faces.partial.ajax": "true", "javax.faces.source": "buscarBtn",
            "javax.faces.partial.execute": ident, "javax.faces.partial.render": "messages boletines3 edictos",
            "buscarBtn": "buscarBtn", **fields, "filtroCalendarioIni_input": since.strftime("%d/%m/%Y"),
            "filtroCalendarioFin_input": until.strftime("%d/%m/%Y"), "buscador": word}).text
        pause()
        results = _faces_update(xml, "edictos")
        viewstate = _faces_update(xml, "j_id1:javax.faces.ViewState:0") or form["javax.faces.ViewState"]
        return self._items(results) + self._next_pages(session, results, viewstate)

    def find(self, session, since, until):
        page = get(session, self.portal).text       # cookie de sesión y ViewState
        pause()
        form = self._form(page)
        notices = []
        for word in self.words:
            notices += self._search(session, form, word, since, until)
        return _within(notices, since, until)

    def wanted(self, notice):
        return promising_here(notice.title)

    def text(self, session, notice):
        return _pdf_with_issuer(session, notice)


# ---------- Castellón ----------

# materias del listado que nunca son una oferta de vivienda
CASTELLON_SKIP_RE = re.compile(r"ordenanzas|convenios colectivos|personal|presupuestos|recaudaci|delegaciones|"
                               r"normas generales|creaci[oó]n, adhesi|becas|elecciones|estad[ií]stica", re.I)


class Castellon(Bulletin):
    """PrimeFaces 12 con el estado en el cliente. El buscador público de anuncios está en
    «boletinesAntiguos»: GET (cookie y ViewState), POST para abrir la pestaña «Búsqueda Anuncios» y un
    POST por palabra (busca la palabra exacta en el texto completo; todo en una página). Los ids
    `j_idtNN` se leen de cada respuesta. El listado recorta el título a unos 28 caracteres; el texto
    está en un PDF por anuncio."""
    province, name = "12", "BOP de Castellón"
    base = "https://bop.dipcas.es/PortalBOP/"
    search_url = base + "boletinesAntiguos/"
    words = ("vivienda", "viviendas", "habitatge", "habitatges")
    tab_re = re.compile(r'<button id="(buscadorReducidaForm:j_idt\d+)"[^>]*>(?:(?!</button>).)*?'
                        r'B[uú]squeda Anuncios', re.S)
    button_re = re.compile(r'<button id="(buscadorForm:j_idt\d+)"')
    viewstate_re = re.compile(r'name="javax\.faces\.ViewState"[^>]*value="([^"]+)"')
    row_re = re.compile(r'<tr data-ri="\d+".*?</tr>', re.S)
    cell_re = re.compile(r'<span class="text">([^<]*)</span>')
    pdf_re = re.compile(r'href="(https://bop\.dipcas\.es/PortalBOP/api/descargarAnuncio/es/\w+)"')

    def _open_tab(self, session) -> tuple[str, str]:
        """(ViewState, id del botón «Buscar» de anuncios) tras abrir la pestaña de anuncios."""
        html = get(session, self.search_url).text
        pause()
        tab = self.tab_re.search(html)
        start = html.find('<form id="buscadorReducidaForm"')
        viewstate = self.viewstate_re.search(html, max(start, 0))
        if not (tab and viewstate):
            raise ValueError(f"{self.name}: la página de búsqueda ha cambiado")
        xml = post(session, self.search_url, headers=AJAX_HEADERS, data={
            "javax.faces.partial.ajax": "true", "javax.faces.source": tab.group(1),
            "javax.faces.partial.execute": "@all",
            "javax.faces.partial.render": "buscadorForm formListBoletinAntiguos formListAnunciosBolAnt",
            tab.group(1): tab.group(1), "buscadorReducidaForm": "buscadorReducidaForm",
            "javax.faces.ViewState": htmllib.unescape(viewstate.group(1))}).text
        pause()
        # el formulario trae la lista de anunciantes, con nombres de particulares: no se guarda nada de ella
        form = _faces_update(xml, "buscadorForm")
        button = self.button_re.search(form, max(form.find("textoCoincida"), 0))
        state = _faces_update(xml, "j_id1:javax.faces.ViewState:0")
        if not (button and state):
            raise ValueError(f"{self.name}: el formulario de anuncios ha cambiado")
        return state, button.group(1)

    def _rows(self, xml: str) -> list[Notice]:
        notices = []
        for row in self.row_re.findall(_faces_update(xml, "formListAnunciosBolAnt")):
            cells = [_clean(c) for c in self.cell_re.findall(row)]
            pdf = self.pdf_re.search(row)
            if len(cells) < 6 or not pdf:
                continue
            _, published, number, subject, title, issuer = cells[:6]
            # particulares, notarías, empresas…: fuera, sin conservar su nombre
            if not TOWN_HALL_RE.search(issuer) or CASTELLON_SKIP_RE.search(subject):
                continue
            match = re.fullmatch(r"(\d+)-(\d{4})", number)
            ident = f"{match.group(2)}-{match.group(1)}" if match else number
            short = f"{title.removesuffix('...').rstrip()}…" if title.endswith("...") else title
            notices.append(Notice(key=f"{self.key_prefix}{ident}", url=pdf.group(1), published=_date(published),
                                  title=f"{short} ({town_hall_name(issuer)})"[:300]))
        return notices

    def find(self, session, since, until):
        viewstate, button = self._open_tab(session)
        notices = []
        for word in self.words:
            xml = post(session, self.search_url, headers=AJAX_HEADERS, data={
                "javax.faces.partial.ajax": "true", "javax.faces.source": button,
                "javax.faces.partial.execute": "@all",
                "javax.faces.partial.render": "formListBoletinAntiguos formListAnunciosBolAnt buscadorForm "
                                              "buscadorReducidaForm",
                button: button, "buscadorForm": "buscadorForm", "buscadorForm:textoCoincida": word,
                "buscadorForm:fechaInicial_input": since.strftime("%d/%m/%Y"),
                "buscadorForm:fechaFinal_input": until.strftime("%d/%m/%Y"),
                "buscadorForm:select_anunciante_busqueda_input": "", "javax.faces.ViewState": viewstate}).text
            pause()
            notices += self._rows(xml)
            viewstate = _faces_update(xml, "j_id1:javax.faces.ViewState:0") or viewstate
        return _within(notices, since, until)

    def wanted(self, notice):
        """El título viene recortado («Arrendamiento de viviendas…»): basta con que hable de vivienda o de
        alquilarla; el texto completo decide después."""
        title = notice.title.rsplit(" (", 1)[0]
        return bool((TITLE_HOUSING_RE.search(title) or TITLE_ACTION_RE.search(title))
                    and not TITLE_REGULATION_RE.search(title) and not VALENCIAN_REGULATION_RE.search(title))

    def text(self, session, notice):
        return _pdf_with_issuer(session, notice)


# ---------- Alicante ----------

class Alicante(Bulletin):
    """Servicio JSON de la sede (GET; robots.txt lo permite) que busca en el extracto (título), sin
    paginar. Los PDF están en www.dip-alicante.es/bop2/, que su robots.txt veta: no se descargan nunca;
    el enlace del anuncio es para que lo abra una persona."""
    province, name = "03", "BOP de Alicante"
    api = ("https://sede.diputacionalicante.es/wp-content/themes/Desarrollo-Diputacion/webservices/"
           "wseConsultaAjax.php")
    words = ("vivienda", "habitatge", "vivenda")
    local_section = "4"        # III. Administración Local

    def _records(self, session, word: str, since: dt.date, until: dt.date) -> list[dict]:
        param = (f"<raiz><entrada><registro><desde>{since:%d/%m/%Y}</desde><hasta>{until:%d/%m/%Y}</hasta>"
                 f"<texto>{word}</texto><tipoorganismo>{self.local_section}</tipoorganismo><publicante></publicante>"
                 "</registro></entrada></raiz>")
        text = get(session, self.api, params={"nemo": "BOP_EDI", "usuario": "-", "param": param}).text
        pause()
        text = text.lstrip("﻿").strip()
        if not text.startswith("{"):
            return []
        bop = json.loads(text).get("bop") or {}
        records = bop.get("registro", []) if isinstance(bop, dict) else []
        return [records] if isinstance(records, dict) else list(records)

    @staticmethod
    def _flat(record: dict) -> dict[str, str]:
        """Cada campo viene como lista de un elemento: {"edicto": ["2699"]} → {"edicto": "2699"}."""
        flat = {}
        for name, value in record.items():
            value = value[0] if isinstance(value, list) and value else value
            flat[name] = " ".join(str(value or "").split())
        return flat

    def _notice(self, field: dict[str, str]) -> Notice | None:
        """Solo anuncios de ayuntamientos (sección III); el título en mayúsculas pasa a minúsculas."""
        issuer, town, title = field.get("ampliacion", ""), field.get("denominacion", ""), field.get("extracto", "")
        if field.get("scgener") != self.local_section or not issuer.upper().startswith("AYUNTAMIENTO"):
            return None
        if not (field.get("edicto") and field.get("anyo") and title):
            return None
        if title.isupper():
            title = title[0] + title[1:].lower()
        town = town or issuer.split(" ", 1)[-1].title()
        return Notice(key=f"{self.key_prefix}{field['anyo']}-{field['edicto']}", url=field.get("ubicacion") or self.api,
                      published=_date(field.get("fechaPublica", "")), title=f"{title} (Ayuntamiento de {town})"[:300])

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            for record in self._records(session, word, since, until):
                notice = self._notice(self._flat(record))
                if notice is not None:
                    notices.append(notice)
        return _within(notices, since, until)

    def wanted(self, notice):
        return promising_here(notice.title)

    def text(self, session, notice):
        return summary_text(notice)       # solo la ficha: el PDF está vetado por robots.txt


BULLETINS: tuple[Bulletin, ...] = (Valencia(), Castellon(), Alicante())
