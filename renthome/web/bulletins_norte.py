"""Boletines forales del norte: Navarra (BON), Gipuzkoa (BOG), Álava (BOTHA) y Bizkaia (BOB).

Ninguno tiene un buscador que se pueda usar (robots.txt lo veta o lleva a páginas vetadas), así que se
leen los sumarios: el diario de Gipuzkoa por fecha y los de Navarra y Álava por número de boletín.
De Bizkaia solo se puede leer la ficha (su robots.txt veta los PDF con el texto).
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import logging
import re
from dataclasses import dataclass, field

import requests

from .bulletins import (
    Bulletin,
    Notice,
    dated,
    get,
    html_text,
    issuer_header,
    pause,
    pdf_text,
    promising,
    spanish_date,
    summary_text,
    unique,
    weekdays,
)

log = logging.getLogger("renthome.opportunities")


# además de los filtros comunes: en estos boletines abundan convenios y cesiones de suelo con sociedades
# públicas de vivienda, y «Aprobación inicial/definitiva» de normas (el filtro común solo ve «aprovació»)
NORTH_SKIP_RE = re.compile(r"aprobaci[oó]n (inicial|definitiva)|\bconvenio|\bcesi[oó]n|pr[oó]rroga|reclamaci", re.I)


def north_wanted(notice: Notice) -> bool:
    return promising(notice) and not NORTH_SKIP_RE.search(notice.title)


def _clean(text: str) -> str:
    return " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", text)).split())     # «reguladora <br />del»


def _proper(name: str) -> str:
    """«JUNTA ADMINISTRATIVA DE MORILLAS» → «Junta Administrativa de Morillas»."""
    words = name.title().split()
    return " ".join(w.lower() if i and w.lower() in ("de", "del", "la", "las", "los", "el", "y", "e") else w
                    for i, w in enumerate(words))


def _not_found(exc: requests.HTTPError) -> bool:
    return exc.response is not None and exc.response.status_code == 404


# ---------- boletines numerados (Navarra y Álava) ----------

@dataclass(frozen=True)
class Issue:
    """Un boletín (sumario) ya leído: su fecha y sus anuncios."""
    published: dt.date
    notices: tuple[Notice, ...] = ()


@dataclass
class _Issues:
    """Sumarios leídos durante una búsqueda (cada uno se pide una sola vez)."""
    bulletin: NumberedBulletin
    session: requests.Session
    seen: dict[tuple[int, int], Issue | None] = field(default_factory=dict)

    def __call__(self, year: int, number: int) -> Issue | None:
        if (year, number) not in self.seen:
            self.seen[(year, number)] = self.bulletin.issue(self.session, year, number)
        return self.seen[(year, number)]


class NorthBulletin(Bulletin):
    def wanted(self, notice):
        return north_wanted(notice)


class NumberedBulletin(NorthBulletin):
    """Boletín cuyo sumario tiene dirección por año y número correlativo (sin calendario por fecha).

    Para dar con el número de una fecha se estima con el ritmo de publicación (`per_day` boletines por
    día natural) y se corrige con la fecha del sumario leído: dos o tres saltos y unos pocos pasos.
    Después se recorren los números hacia atrás hasta salir de la ventana de fechas."""
    per_day = 0.7
    max_steps = 30            # pasos para afinar el número: si no bastan, el sitio ha cambiado

    def issue(self, session: requests.Session, year: int, number: int) -> Issue | None:
        """El sumario de ese número, o None si no existe (aún no publicado o fuera de rango)."""
        raise NotImplementedError

    def _last_until(self, issues: _Issues, year: int, day: dt.date) -> int:
        """El número más alto de `year` publicado en `day` o antes (0 si ninguno)."""
        guess = max(1, round((day - dt.date(year, 1, 1)).days * self.per_day) + 1)
        for _ in range(4):                       # saltos por la diferencia de fechas
            found = issues(year, guess)
            if found is None:
                break
            jump = round((day - found.published).days * self.per_day)
            if abs(jump) <= 1:
                break
            guess = max(1, guess + jump)
        def fits(number: int) -> bool:           # existe y no es posterior a `day`
            found = issues(year, number)
            return found is not None and found.published <= day

        # una cota que encaja (lo) y otra que no (hi), con saltos que doblan; luego, bisección
        lo, hi, step = (guess, None, 1) if fits(guess) else (None, guess, 1)
        for _ in range(self.max_steps):
            if lo is None:
                number = max(1, hi - step)
                if fits(number):
                    lo = number
                elif number == 1:
                    return 0
                else:
                    hi = number
            elif hi is None:
                number = lo + step
                if fits(number):
                    lo = number
                else:
                    hi = number
            elif hi - lo > 1:
                middle = (lo + hi) // 2
                lo, hi = (middle, hi) if fits(middle) else (lo, middle)
                continue
            else:
                return lo
            step *= 2
        raise ValueError(f"{self.name}: no se encuentra el boletín del {day:%d/%m/%Y}")

    def find(self, session, since, until):
        issues = _Issues(self, session)
        year = until.year
        number = self._last_until(issues, year, until)
        notices: list[Notice] = []
        missing = 0
        while True:
            if number < 1:
                year -= 1
                if dt.date(year, 12, 31) < since:
                    break
                number = self._last_until(issues, year, dt.date(year, 12, 31))
                continue
            found = issues(year, number)
            if found is None:
                missing += 1
                if missing > 5:
                    break
            else:
                missing = 0
                if found.published < since:
                    break
                notices += found.notices
            number -= 1
        return unique(notices)


# ---------- Navarra ----------

class Navarra(NumberedBulletin):
    """El buscador está vetado por robots.txt; el sumario de cada número es una página permitida
    (`/es/boletin/-/sumario/AAAA/NNN`, extraordinarios incluidos) y cada anuncio tiene su texto en HTML.
    Solo se recogen los anuncios de «Administración Local» (ayuntamientos, concejos, mancomunidades)."""
    province, name = "31", "BON de Navarra"
    base = "https://bon.navarra.es"
    per_day = 0.72            # unos 252 boletines al año
    header_re = re.compile(r"BOLETÍN Nº (\d+) - (\d{1,2} de \w+ de \d{4})")
    item_re = re.compile(r'<p class="hd r-hn3 b-ambito">(.*?)</p>|'
                         r'<p class="hd r-hn6 b-denominacion">(.*?)</p>|'
                         r'<a href="(https://bon\.navarra\.es/es/anuncio/-/texto/(\d{4})/(\d+)/(\d+))" title="([^"]*)"',
                         re.S)

    def issue(self, session, year, number):
        html = get(session, f"{self.base}/es/boletin/-/sumario/{year}/{number}").text
        pause()
        header = self.header_re.search(html)
        published = spanish_date(header.group(2)) if header else None
        if not header or published is None:
            return None                           # número aún no publicado: página sin boletín
        notices = []
        local, entity = False, ""
        for scope, name, url, y, n, order, title in self.item_re.findall(html):
            if scope:
                local = "local" in scope.lower()
            elif name:
                entity = _clean(name)
            elif local and entity:
                notices.append(Notice(key=f"{self.key_prefix}{y}-{n}-{order}", url=url, published=published,
                                      title=f"{_clean(title)} ({entity})"[:300]))
        return Issue(published, tuple(notices))

    def text(self, session, notice):
        page = html_text(get(session, notice.url).text)
        pause()
        # del número del boletín al código del anuncio: fuera queda el pie con el teléfono del BON
        start = page.find("BOLETÍN Nº")
        end = page.find("Código del anuncio")
        body = page[max(start, 0):end if end > start else None]
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{body}", notice.published)


# ---------- Álava ----------

BOTHA_ENTITY_RE = re.compile(r"^(AYUNTAMIENTO|JUNTA ADMINISTRATIVA|CONCEJO|CUADRILLA|MANCOMUNIDAD|"
                             r"ENTIDAD|CONSORCIO|JUNTAS GENERALES|DIPUTACI)")
BOTHA_ID_RE = re.compile(r"(\d{4})-(\d{5})\s*$")
BOTHA_NOISE_RE = re.compile(r"D\.L\.: VI-1/1958|^www\.araba\.eus$|^\d+/\d+$|•\s*Núm\. \d+")


class Alava(NumberedBulletin):
    """El buscador y toda dirección con «?» están vetados por robots.txt. Quedan los PDF: el sumario de cada
    número (`Boletines/AAAA/NNN/AAAA_NNN_S_C.pdf`, 404 si no existe) y el de cada anuncio.
    Solo se recoge la sección II, «Administración Local» (ayuntamientos y juntas administrativas)."""
    province, name = "01", "BOTHA de Álava"
    base = "https://www.araba.eus/botha/Boletines"
    per_day = 0.41            # lunes, miércoles y viernes: unos 145 al año

    def issue(self, session, year, number):
        try:
            data = get(session, f"{self.base}/{year}/{number:03d}/{year}_{number:03d}_S_C.pdf").content
        except requests.HTTPError as exc:
            if _not_found(exc):
                pause()
                return None
            raise
        pause()
        text = pdf_text(data) if data.startswith(b"%PDF") else ""
        published = spanish_date(text[:400])
        if published is None:
            return None
        return Issue(published, tuple(self._summary(text, year, number, published)))

    def _summary(self, text: str, year: int, number: int, published: dt.date) -> list[Notice]:
        notices: list[Notice] = []
        local, entity, title = False, "", ""
        for raw in text.splitlines():
            line = raw.strip()
            if not line or BOTHA_NOISE_RE.search(line):
                continue
            if re.match(r"^[IVX]+ - ", line):         # cabecera de sección
                local = "ADMINISTRACIÓN LOCAL" in line
                entity, title = "", ""
                continue
            if not local:
                continue
            ident = BOTHA_ID_RE.search(line)
            if ident is None and line.isupper() and BOTHA_ENTITY_RE.match(line):
                entity, title = line, ""
                continue
            # «estacio-» + «namiento»: palabra partida al final de línea
            title = f"{title[:-1]}{line}" if title.endswith("-") and line[:1].islower() else f"{title} {line}".strip()
            if ident is None:
                continue
            clean = re.sub(r"[\s.]*\.{2,}.*$", "", BOTHA_ID_RE.sub("", title)).strip()
            title = ""
            if not entity:
                continue
            register = ident.group(2)
            url = f"{self.base}/{year}/{number:03d}/{year}_{number:03d}_{register}_C.pdf"
            notices.append(Notice(key=f"{self.key_prefix}{ident.group(1)}-{register}", url=url,
                                  published=published, title=f"{clean} ({_proper(entity)})"[:300]))
        return notices

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause()
        body = "\n".join(line for line in pdf_text(data).splitlines() if not BOTHA_NOISE_RE.search(line.strip()))
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{body}", notice.published)


# ---------- Gipuzkoa ----------

class Gipuzkoa(NorthBulletin):
    """Sumario diario con dirección predecible (`bcAAMMDD.htm`) y texto HTML por anuncio. Los días sin
    boletín la página existe pero no trae anuncios. Solo se recoge la sección «Administración Local».

    Su robots.txt veta todo el sitio a bots de IA y rastreadores concretos; la plataforma se identifica
    con su propio nombre, que cae en la regla general (`*`), y esa permite los sumarios y los anuncios."""
    province, name = "20", "BOG de Gipuzkoa"
    base = "https://egoitza.gipuzkoa.eus/gao-bog/castell/bog"
    encoding = "iso-8859-15"
    item_re = re.compile(r'<li class="seccion">\s*<p>(.*?)</p>|'
                         r'<li class="organismo">\s*<a name="\d+">(.*?)</a>|'
                         r'<div class="titulo_anuncio">(.*?)</div>.*?'
                         r'href="[./]*castell/bog/(\d{4}/\d\d/\d\d)/(c\d+)\.htm"', re.S)

    def _summary(self, session, day: dt.date) -> str:
        try:
            response = get(session, f"{self.base}/{day:%Y/%m/%d}/bc{day:%y%m%d}.htm")
        except requests.HTTPError as exc:
            if _not_found(exc):
                return ""
            raise
        finally:
            pause()
        response.encoding = self.encoding
        html = response.text
        start = html.find('id="secciones"')     # antes va un índice con los mismos organismos
        return html[start:] if start >= 0 else html

    def find(self, session, since, until):
        notices = []
        for day in weekdays(since, until):
            local, entity = False, ""
            for section, name, title, path, ident in self.item_re.findall(self._summary(session, day)):
                if section:
                    local = "LOCAL" in _clean(section).upper()
                elif name:
                    entity = _clean(name)
                elif local and entity:
                    notices.append(Notice(key=f"{self.key_prefix}{ident}", url=f"{self.base}/{path}/{ident}.htm",
                                          published=day, title=f"{_clean(title)} ({entity})"[:300]))
        return unique(notices)

    def text(self, session, notice):
        response = get(session, notice.url)
        pause()
        response.encoding = self.encoding
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{html_text(response.text)}", notice.published)


# ---------- Bizkaia ----------

class BotChallenge(Exception):
    """El boletín ha respondido con una verificación antibots: no se intenta saltar."""


class Bizkaia(NorthBulletin):
    """El buscador (por GET, permitido) da entidad, título, fecha y enlace al PDF; su robots.txt veta los
    PDF (`lehendakaritza/Bao_bob`), así que no se descargan: la oferta se guarda con la ficha
    (`summary_text`) y queda «sin verificar».

    Busca «vivienda» en el título; las fechas solo se aplican si van también los campos `dateFromBol*`
    (con el mes contado desde 0)."""
    province, name = "48", "BOB de Bizkaia"
    search_url = "https://www.bizkaia.eus/es/bob/resultados"
    words = ("vivienda",)
    page_size, max_pages = 75, 4
    row_re = re.compile(r'numberbob">.*?</p>\s*<p class="fechabob">(\d\d)/(\d\d)/(\d{4})</p>.*?<p>(.*?)</p>.*?'
                        r'href="([^"]*Bao_bob/(\d{4})/\d\d/\d\d/([^"/]+?)_cas\.pdf)"', re.S)

    def _params(self, word: str, since: dt.date, until: dt.date, page: int) -> dict:
        p = "_IYBIWBCC_"
        return {"p_p_id": "IYBIWBCC", "p_p_lifecycle": 0, "p_p_state": "normal", "p_p_mode": "view",
                f"{p}mvcRenderCommandName": "/search/filtros", f"{p}summery": word, f"{p}text": "",
                f"{p}fromDate": since.strftime("%d/%m/%Y"), f"{p}toDate": until.strftime("%d/%m/%Y"),
                f"{p}dateFromBolDay": since.day, f"{p}dateFromBolMonth": since.month - 1,
                f"{p}dateFromBolYear": since.year, f"{p}dateToBolDay": until.day,
                f"{p}dateToBolMonth": until.month - 1, f"{p}dateToBolYear": until.year,
                f"{p}delta": self.page_size, f"{p}cur": page}

    def _rows(self, html: str, since: dt.date, until: dt.date) -> list[Notice]:
        notices = []
        for block in html.split("<h3>")[1:]:
            entity = _clean(block.split("</h3>", 1)[0])
            for day, month, year, title, pdf, folder, ident in self.row_re.findall(block):
                published = dt.date(int(year), int(month), int(day))
                if not since <= published <= until:
                    continue
                notices.append(Notice(key=f"{self.key_prefix}{folder}-{ident}", url=pdf.replace("http://", "https://"),
                                      published=published, title=f"{_clean(title)} ({entity})"[:300]))
        return notices

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            for page in range(1, self.max_pages + 1):
                html = get(session, self.search_url, params=self._params(word, since, until, page)).text
                pause()
                if "What code is in the image" in html or "Please enable JavaScript" in html:
                    raise BotChallenge(f"{self.name}: verificación antibots")
                rows = self._rows(html, since, until)
                notices += rows
                if html.count('class="numberbob"') < self.page_size:
                    break
        return unique(notices)

    def text(self, session, notice):
        return summary_text(notice)          # sin red: el texto completo está vetado


# Bizkaia no se registra: su web responde con un captcha a la plataforma y no se intenta superar.
BULLETINS: tuple[Bulletin, ...] = (Navarra(), Gipuzkoa(), Alava())
