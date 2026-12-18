"""Boletines de Cataluña (CIDO para Barcelona, Girona y Lleida; BOP de Tarragona) y de Santa Cruz de Tenerife.

Excluidos: BOP de Las Palmas (su robots.txt veta todo el sitio) y BOIB de Baleares (lo veta salvo a buscadores).
Los textos de los BOP de Barcelona, Girona y Lleida no se leen: sus robots.txt vetan los PDF y los buscadores,
así que de esas provincias se guarda solo la ficha de CIDO (oferta «sin verificar»).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html as htmllib
import re
import time
from typing import ClassVar

import requests

from ..parse import norm
from . import territory
from .bulletins import (
    SPANISH_MONTHS,
    TITLE_REGULATION_RE,
    Bulletin,
    Notice,
    allowed,
    dated,
    get,
    issuer_header,
    log,
    pause,
    pdf_pages,
    pdf_text,
    post,
    promising,
    summary_text,
    unique,
)

# ---------- CIDO (Diputació de Barcelona): fichas de los BOP de Barcelona, Girona y Lleida ----------

def regulation(title: str) -> bool:
    """Normas, aprobaciones de bases, listas…: el filtro común. Sin su regla «empieza por Adjudicación»: en catalán
    CIDO y el BOPT titulan así las convocatorias abiertas («Adjudicació en règim de lloguer de 2 habitatges»)."""
    return bool(TITLE_REGULATION_RE.search(re.sub(r"^\s*adjudicaci\w*", "", title, flags=re.I)))


CIDO_HOUSING_RE = re.compile(r"habitatges?|vivendes?|\bpisos?\b", re.I)
CIDO_RENT_RE = re.compile(r"lloguer|arrend", re.I)
# ayudas al alquiler, rehabilitación, compraventa…: no ofrecen una vivienda municipal
CIDO_EXCLUDE_RE = re.compile(r"subvenci|\bajuts?\b|\bajudes?\b|prestaci|borsa|rehabilit|arranjament|alienaci|"
                             r"compravenda|adquisici|subministrament|\bservei|pagament|ordenan[cç]a|reglament|"
                             r"dret de superf|\bsolars?\b|parcel|\bobres\b|redacci|projecte", re.I)
CIDO_ISSUER_RE = re.compile(r"^(ajuntament|entitat municipal)", re.I)


def cido_header(entity: str) -> str:
    """«Ajuntament de Lleida - Empresa Municipal…» → «AJUNTAMENT DE LLEIDA»; las EMD se quedan como están."""
    entity = entity.split(" - ", 1)[0].strip()
    return entity.upper() if entity.lower().startswith("entitat municipal") else issuer_header(entity)


def titled(title: str, entity: str, limit: int = 300) -> str:
    """«Título (Entidad)» sin pasar de `limit`: se recorta el título, nunca la entidad (la usa `wanted`)."""
    return f"{title[:max(limit - len(entity) - 3, 40)]} ({entity})"


CATALAN_PROVINCES = ("08", "17", "25", "43")


def _bare(name: str) -> str:
    return re.sub(r"^(el|la|les|els|l')\s*", "", norm(name))


def catalan_province(entity: str) -> str:
    """Provincia del municipio que nombra «Ajuntament de X» si es único en Cataluña ("" si no se sabe)."""
    town = re.sub(r"^(ajuntament|entitat municipal descentralitzada)\s+(dels?\s+|de\s+|d['’]\s*)?", "",
                  entity.split(" - ", 1)[0].strip(), flags=re.IGNORECASE)
    wanted = _bare(town)
    found = {m.province for m in territory.municipalities().values()
             if m.province in CATALAN_PROVINCES and _bare(m.name) == wanted}
    return found.pop() if len(found) == 1 else ""


class Cido(Bulletin):
    """Buscador de CIDO (GET, sin cookies; su robots.txt no veta nada). Se busca por separado en cada boletín
    (así se sabe la provincia y no salen los de Tarragona, que lee `Tarragona` con su texto completo) y en las
    dos secciones: las convocatorias municipales de alquiler salen en Subvencions y las subastas o concursos
    de una vivienda concreta, en Contractació. Varias palabras se combinan con «y».

    La fecha de la búsqueda es la de la última publicación de la ficha: una ficha de 2024 vuelve a salir si se
    publica una convocatoria nueva. Por eso la ficha de cada anuncio prometedor se lee ya en `find` (fecha y
    boletín de la última publicación) y la clave lleva el identificador de la ficha y esa fecha.
    """
    province, name = "08", "CIDO"
    base = "https://cido.diba.cat"
    # (sección, código del boletín en CIDO, provincia). Algunos contratos solo salen en la Plataforma de
    # Contractació (90): su provincia se saca del nombre del municipio.
    searches = (("subvencions", "23", "08"), ("subvencions", "24", "17"), ("subvencions", "25", "25"),
                ("contractacio", "23", "08"), ("contractacio", "24", "17"), ("contractacio", "25", "25"),
                ("contractacio", "90", ""))
    bulletin_provinces: ClassVar[dict[str, str]] = {"BOPB": "08", "BOPG": "17", "BOPL": "25", "BOPT": "43"}
    words = ("habitatge lloguer", "habitatge arrendament")
    local_administration = "1"
    per_page, max_pages = 48, 4
    row_re = re.compile(r'<div class="panel-heading">\s*<p>(.*?)<span[^>]*>.*?<h2 class="panel-title"><a href="'
                        r'(/(?:subvencions|contractacio)/(\d+)/[^"]*)">(.*?)<span.*?seguir-entrada/\w+/(\w+)"', re.S)
    publication_re = re.compile(r'<time datetime="(\d{4}-\d\d-\d\d)">.*?<td class="hidden-xs">\s*([^<]*?)\s*</td>', re.S)

    @property
    def key_prefix(self) -> str:
        return "cido:"

    @property
    def state_key(self) -> str:
        return "cido"

    def __init__(self) -> None:
        self._pages: dict[str, str] = {}

    def _list(self, session, section: str, bulletin: str, word: str, since: dt.date, until: dt.date) -> list[tuple]:
        rows: list[tuple] = []
        for page in range(1, self.max_pages + 1):
            params = {"filtreParaulaClau[keyword]": word, "filtreDataPublicacio[de]": since.strftime("%d/%m/%Y"),
                      "filtreDataPublicacio[finsA]": until.strftime("%d/%m/%Y"),
                      "filtreInstitucio[options][]": self.local_administration, "filtreButlleti[options][]": bulletin,
                      "ordenacio": "DATAPUBLICACIO", "ordre": "DESC"}
            if page > 1:
                params["page"] = page
            html = get(session, f"{self.base}/{section}", params=params).text
            pause()
            found = self.row_re.findall(html)
            rows += found
            if len(found) < self.per_page or "nextPage" not in html:
                break
        return rows

    @staticmethod
    def _clean(value: str) -> str:
        return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", value)).split())

    def _promising(self, entity: str, title: str) -> bool:
        return bool(CIDO_ISSUER_RE.search(entity) and CIDO_HOUSING_RE.search(title) and CIDO_RENT_RE.search(title)
                    and not CIDO_EXCLUDE_RE.search(title) and not regulation(title))

    def _page(self, session, url: str) -> str:
        if url not in self._pages:
            self._pages[url] = get(session, url).text
            pause()
        return self._pages[url]

    def _latest(self, html: str, until: dt.date) -> tuple[dt.date | None, str]:
        """Fecha y boletín de la última publicación de la ficha (sin pasar de `until`)."""
        found = [(dt.date.fromisoformat(day), bulletin.upper()) for day, bulletin in self.publication_re.findall(html)]
        found = [item for item in found if item[0] <= until]
        if not found:
            return None, ""
        latest = max(day for day, _ in found)
        # el mismo día puede salir en el BOP y en el DOGC: manda el BOP (dice la provincia)
        same_day = [bulletin for day, bulletin in found if day == latest]
        return latest, next((b for b in same_day if b in self.bulletin_provinces), same_day[0])

    def find(self, session, since, until):
        self._pages = {}
        rows: dict[str, tuple[str, str, str, str]] = {}     # identificador → (ruta, entidad, título, provincia)
        for section, bulletin, province in self.searches:
            for word in self.words:
                for entity, path, _number, title, ident in self._list(session, section, bulletin, word, since, until):
                    rows.setdefault(ident, (path, self._clean(entity), self._clean(title), province))
        notices = []
        for ident, (path, entity, title, province) in rows.items():
            if not self._promising(entity, title):
                continue
            url = self.base + path
            try:
                published, bulletin = self._latest(self._page(session, url), until)
            except requests.HTTPError as exc:
                log.info("%s: ficha %s ilegible (%s), se salta", self.name, ident, exc)
                continue
            if bulletin == "BOPT":
                continue        # lo lee el adaptador del BOP de Tarragona, con el texto completo
            province = self.bulletin_provinces.get(bulletin) or province or catalan_province(entity)
            if not province:
                log.info("%s: no se sabe de qué provincia es %s (%s), se salta", self.name, ident, entity)
                continue
            stamp = f"-{published:%Y%m%d}" if published else ""
            notices.append(Notice(key=f"{self.key_prefix}{ident}{stamp}", url=url, published=published,
                                  title=titled(title, entity), province=province))
        return unique(notices)

    def wanted(self, notice):
        title, _, entity = notice.title.rpartition(" (")
        return self._promising(entity.rstrip(")"), title)

    def text(self, session, notice):
        """La ficha de CIDO: quién convoca, título, plazo, a quién va dirigida y dónde pedirla. Sin seguir los
        enlaces a los boletines (los de Barcelona, Girona y Lleida están vetados por sus robots.txt)."""
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(self._page(session, notice.url), "html.parser")
        panel = soup.select_one("div.panel-fitxa")
        if panel is None:
            return summary_text(notice)
        heading, title = panel.select_one(".panel-heading p"), panel.select_one("h2.panel-title")
        entity = " ".join(heading.get_text(" ").split()) if heading else notice.title.rpartition(" (")[2].rstrip(")")
        lines = [cido_header(entity), " ".join(title.get_text(" ").split()) if title else notice.title]
        for term in panel.select("dl.dades-oferta dt"):
            label, value = " ".join(term.get_text(" ").split()), term.find_next_sibling("dd")
            # sin la parte «?…» de los enlaces: sus números largos parecerían teléfonos
            value_text = re.sub(r"\?\S*", "", " ".join(value.get_text(" ").split())) if value else ""
            if not value_text or label.startswith(("Identificador", "Expedient", "Matèries")):
                continue
            end = re.search(r"(\d\d)/(\d\d)/(\d{4})", value_text)
            if label.startswith("Finalització") and end:
                deadline = dt.date(int(end.group(3)), int(end.group(2)), int(end.group(1)))
                # en castellano, para que el resumen lo entienda como plazo
                lines.append(f"Plazo de presentación de solicitudes hasta el {deadline.day} de "
                             f"{SPANISH_MONTHS[deadline.month - 1]} de {deadline.year}.")
                continue
            lines.append(f"{label}: {value_text}")
        return dated("\n".join(lines), notice.published)


# ---------- Tarragona ----------

TGN_HOUSING_RE = re.compile(r"habitatges?|vivendes?|\bpisos?\b|\bcasa\b|immoble", re.I)
TGN_ACTION_RE = re.compile(r"arrend|lloguer|concurs|licitaci|subhasta|adjudicaci|cessi[oó] d'[uú]s", re.I)
TGN_EXCLUDE_RE = re.compile(r"subvenci|\bajuts?\b|\bajudes?\b|borsa|rehabilit|ordenan[cç]a|reglament|"
                            r"alienaci|compravenda|\bvenda\b|pressupost|padr[oó]|\btaxes?\b|plusv[aà]lua|projecte|"
                            r"\bobres\b|excavaci|canvi d'[uú]s|donaci|dret de superf|cessi[oó] gratu", re.I)


class Tarragona(Bulletin):
    """Buscador del BOPT (GET, sin cookies; texto completo). Con varias palabras se comporta como frase, así
    que se busca cada palabra suelta con el filtro «ayuntamientos de la provincia» y se filtra por título.
    El texto está en el PDF de cada anuncio. Su robots.txt pide 30 s entre peticiones."""
    province, name = "43", "BOP de Tarragona"
    base = "https://www.dipta.cat/bopt/web"
    words = ("arrendament", "lloguer")
    town_halls = "418"            # AJUNTAMENTS DE LA PROVÍNCIA DE TARRAGONA
    delay = 30.0
    per_page, max_pages = 20, 10      # «lloguer» da unas 120 coincidencias en medio año
    card_re = re.compile(r'<h3 class="card-title h6"><a href="/bopt/web/anunci/(\d+)/[^"]*"[^>]*>(.*?)</a></h3>\s*'
                         r"<p>(.*?)</p>.*?Registre</span>:\s*([\w-]+).*?Data de publicaci[^<]*</span>:\s*(\d\d)/(\d\d)/(\d{4})",
                         re.S)

    def __init__(self) -> None:
        self._last = 0.0

    def _wait(self) -> None:
        left = self.delay - (time.monotonic() - self._last)
        if self._last and left > 0:
            pause(left)

    def _get(self, session, url: str, **kw) -> requests.Response:
        self._wait()
        try:
            return get(session, url, **kw)
        finally:
            self._last = time.monotonic()

    def find(self, session, since, until):
        search = f"{self.base}/resultats-cerca"
        if not self._last:
            allowed(session, search)            # el robots.txt también cuenta como petición
            self._last = time.monotonic()
        notices = []
        for word in self.words:
            for page in range(1, self.max_pages + 1):
                url = search if page == 1 else f"{search}/{page}"
                html = self._get(session, url, params={
                    "bopb_cerca[paraulaClau]": word, "bopb_cerca[dataInici]": since.strftime("%d-%m-%Y"),
                    "bopb_cerca[dataFinal]": until.strftime("%d-%m-%Y"),
                    "bopb_cerca[tipologiaAnunciant]": self.town_halls}).text
                cards = self.card_re.findall(html)
                for ident, entity, title, register, day, month, year in cards:
                    notices.append(Notice(
                        key=f"{self.key_prefix}{register}", url=f"{self.base}/anunci/{ident}",
                        published=dt.date(int(year), int(month), int(day)),
                        document_url=f"{self.base}/anunci/descarrega-pdf/{ident}",
                        title=titled(self._clean(title), self._entity(self._clean(entity)))))
                if len(cards) < self.per_page or f"/resultats-cerca/{page + 1}?" not in html:
                    break
            else:
                log.warning("%s: «%s» tiene más de %d páginas; se leen solo esas", self.name, word, self.max_pages)
        return unique(notices)

    @staticmethod
    def _clean(value: str) -> str:
        return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", value)).split())

    @staticmethod
    def _entity(entity: str) -> str:
        """«AJUNTAMENT LA PALMA D'EBRE» → «Ajuntament de La Palma d'Ebre» (el resumen busca «AJUNTAMENT DE»)."""
        match = re.match(r"AJUNTAMENT (?!D[E'’ ])(.+)$", entity, re.I)
        return f"AJUNTAMENT DE {match.group(1)}" if match else entity

    def wanted(self, notice):
        title = notice.title.rpartition(" (")[0] or notice.title
        # aprobar unas bases o una ordenanza (inicial o definitiva) todavía no abre plazo para pedir vivienda
        return bool(TGN_HOUSING_RE.search(title) and TGN_ACTION_RE.search(title)
                    and not TGN_EXCLUDE_RE.search(title) and not regulation(title))

    def text(self, session, notice):
        data = self._get(session, notice.document_url).content
        entity = notice.title.rpartition(" (")[2].rstrip(")")
        # el pie de página es del propio boletín (su web y su CVE), no del ayuntamiento
        body = "\n".join(line for line in pdf_text(data).splitlines()
                         if "Butlletí Oficial de la Província" not in line and "dipta.cat" not in line)
        return dated(f"{issuer_header(entity)}\n{body}", notice.published)


# ---------- Santa Cruz de Tenerife ----------

TF_EXCLUDE_RE = re.compile(r"padr[oó]n|\btasas?\b|precio p[uú]blico|\bayudas?\b|subvenci|enajenaci|\bventa\b|"
                           r"plantilla|presupuesto|\bocupaci[oó]n\b|\blocal(es)?\b|\bterrenos?\b|aparcamiento",
                           re.I)


class Tenerife(Bulletin):
    """El buscador (POST) solo busca en el sumario y solo por año: sin enlace por anuncio ni número de registro.
    El texto está en el PDF del boletín entero de ese día: en su sumario se busca el título para saber el
    registro y en el cuerpo se recorta el anuncio por «ANUNCIO\\n<nº> <registro>»."""
    province, name = "38", "BOP de Santa Cruz de Tenerife"
    base = "https://www.bopsantacruzdetenerife.es"
    words = ("vivienda", "arrendamiento", "alquiler")
    row_re = re.compile(r"<b><i>(.*?)</i></b></font><br><font[^>]*>(.*?)</font><br><font[^>]*>Boletin numero (\d+) "
                        r"de fecha (\d\d)-(\d\d)-(\d{4}):", re.S)
    entry_re = re.compile(r"^(\d{6,7}) ", re.M)
    start_re = re.compile(r"^(?:ANUNCIO|EDICTO)[^\n]*\n(\d+) (\d{6,7}) *$", re.M)

    def find(self, session, since, until):
        notices = []
        for year in range(since.year, until.year + 1):
            for word in self.words:
                response = post(session, f"{self.base}/bopsc2/busco.php",
                                data={"anyotable": str(year), "buscar": word, "buscador2": "buscar"})
                pause()
                response.encoding = "utf-8"
                for organism, title, _number, day, month, year_text in self.row_re.findall(response.text):
                    published = dt.date(int(year_text), int(month), int(day))
                    if not since <= published <= until:
                        continue
                    title, organism = (" ".join(htmllib.unescape(v).split()) for v in (title, organism))
                    digest = hashlib.sha1(norm(title).encode()).hexdigest()[:10]
                    pdf = f"{self.base}/boletines/{published:%Y}/{published:%d-%m-%y}/{published:%d-%m-%y}.pdf"
                    notices.append(Notice(key=f"{self.key_prefix}{published:%Y%m%d}-{digest}", url=f"{pdf}#{digest}",
                                          published=published, document_url=pdf, title=titled(title, organism)))
        return unique(notices)

    def wanted(self, notice):
        title, _, organism = notice.title.rpartition(" (")
        return (organism.upper().startswith("AYUNTAMIENTO") and promising(notice)
                and not TF_EXCLUDE_RE.search(title) and not TITLE_REGULATION_RE.search(title))

    def _register(self, summary: str, title: str) -> str | None:
        """Registro del anuncio cuyo título del sumario empieza como el del buscador."""
        wanted = re.sub(r"[^a-z0-9]", "", norm(title))[:80]
        starts = list(self.entry_re.finditer(summary))
        for i, match in enumerate(starts):
            entry = summary[match.end():starts[i + 1].start() if i + 1 < len(starts) else len(summary)]
            if re.sub(r"[^a-z0-9]", "", norm(entry)).startswith(wanted):
                return match.group(1)
        return None

    def text(self, session, notice):
        title, _, organism = notice.title.rpartition(" (")
        organism = organism.rstrip(")")
        data = get(session, notice.document_url).content
        pause()
        full = pdf_pages(data, 1, 10_000)
        first = self.start_re.search(full)
        register = self._register(full[:first.start()] if first else full, title)
        starts = list(self.start_re.finditer(full))
        mine = next((i for i, m in enumerate(starts) if m.group(2) == register), None) if register else None
        if mine is None:
            return summary_text(notice)       # no se ha sabido recortar: queda la ficha, «sin verificar»
        end = starts[mine + 1].start() if mine + 1 < len(starts) else len(full)
        lines = full[starts[mine].end():end].splitlines()
        # la línea anterior al siguiente «ANUNCIO» es el organismo que lo publica, no parte de este
        for _ in range(3):
            if lines and (not lines[-1].strip() or lines[-1].strip().isupper()):
                lines.pop()
        body = "\n".join(line for line in lines if "Boletín Oficial de la Provincia" not in line
                         and not re.fullmatch(r"\s*\d{4,6}\s*", line))
        return dated(f"{issuer_header(organism)}\n{title}\n{body}", notice.published)


BULLETINS = (Cido(), Tarragona(), Tenerife())
