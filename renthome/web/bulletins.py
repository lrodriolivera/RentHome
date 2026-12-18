"""Boletines oficiales de provincia: dónde los ayuntamientos anuncian el alquiler de sus viviendas.

Cada boletín tiene su propia web. Un adaptador sabe dos cosas:
- `find`: buscar anuncios de vivienda publicados entre dos fechas (lista de `Notice`).
- `text`: descargar el texto de un anuncio (de la página o de su PDF).

Lo que se hace con ese texto (decidir si es vivienda municipal, sacar renta, plazo y contacto)
es común y vive en `opportunity_sources.bop_program`.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html as htmllib
import io
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from ..parse import norm
from .robots import RobotsRules

log = logging.getLogger("renthome.opportunities")
TIMEOUT = 30
PAUSE_SECONDS = 1.0       # entre peticiones al mismo boletín: son webs pequeñas de diputaciones
MAX_PDF_PAGES = 6
MADRID = ZoneInfo("Europe/Madrid")


@dataclass(frozen=True)
class Notice:
    """Un anuncio encontrado en el buscador del boletín."""
    key: str                       # identificador estable, p. ej. "bop42:12345"
    url: str                       # página pública del anuncio (la que se enseña al usuario)
    published: dt.date | None = None
    title: str = ""                # lo que diga el listado (sirve para descartar sin descargar)
    document_url: str = ""         # PDF o página con el texto, si ya se sabe desde el listado
    province: str = ""             # si una misma fuente cubre varias provincias (CIDO): la de este anuncio


class Bulletin:
    """Adaptador de un boletín. Las subclases rellenan `province`, `name` y los dos métodos."""
    province: str = ""             # código INE de la provincia
    name: str = ""                 # «BOP de Soria»
    words: tuple[str, ...] = ("arrendamiento vivienda", "alquiler vivienda municipal", "vivienda municipal")

    def find(self, session: requests.Session, since: dt.date, until: dt.date) -> list[Notice]:
        raise NotImplementedError

    def text(self, session: requests.Session, notice: Notice) -> str:
        raise NotImplementedError

    def wanted(self, notice: Notice) -> bool:
        """¿Merece descargarse? Por defecto, si el título parece una oferta de vivienda."""
        return promising(notice)

    @property
    def key_prefix(self) -> str:
        return f"bop{self.province}:"

    @property
    def state_key(self) -> str:
        """Clave con la que se recuerda la última revisión (AppState «bulletin:<clave>»)."""
        return self.province


# título de un anuncio que merece descargarse: habla de vivienda y de alquilarla/adjudicarla
# castellano, gallego, catalán/valenciano y euskera
TITLE_HOUSING_RE = re.compile(r"vivi?endas?|inquilin|habitatges?|vivendes?|etxebizitz", re.I)
TITLE_ACTION_RE = re.compile(r"arrend|alquil|alug|inquilin|lloguer|alokair|adjudic|selecci|concurs|subasta|"
                             r"subhasta|licita", re.I)
# normas, no ofertas: regulan el alquiler municipal pero no abren plazo para pedir una vivienda
TITLE_REGULATION_RE = re.compile(r"^adjudicaci|delegaci|\b(axudas?|ayudas?|ajudes?)\b|ordenan[zç]a|reglament|"
                                 r"regulamento|apro[bv]a?ci[oó]n? (inicial|definitiva)|llista|relaci[oó] (provisional|definitiva)|"
                                 r"admes|exclos|\bajuda\b|"
                                 r"compra-?venta|enajenaci|subvenci|listado|lista (provisional|definitiva)|"
                                 r"admitid|excluid|baremad", re.I)


def promising(notice: Notice) -> bool:
    """Sin título (Soria) se descarga siempre; con título, solo si parece una oferta de vivienda."""
    title = notice.title
    return not title or bool(TITLE_HOUSING_RE.search(title) and TITLE_ACTION_RE.search(title)
                             and not TITLE_REGULATION_RE.search(title))


SPANISH_MONTHS = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                  "septiembre", "octubre", "noviembre", "diciembre")


def spanish_date(text: str) -> dt.date | None:
    """«16 de diciembre de 2026» → fecha."""
    match = re.search(r"(\d{1,2}) de (\w+) de (\d{4})", text)
    if not match or match.group(2).lower() not in SPANISH_MONTHS:
        return None
    return dt.date(int(match.group(3)), SPANISH_MONTHS.index(match.group(2).lower()) + 1, int(match.group(1)))


def summary_text(notice: Notice) -> str:
    """Texto de un anuncio del que solo se puede leer la ficha (el boletín veta el texto completo):
    quién lo publica y el título. La oferta queda «sin verificar» para que alguien abra el boletín."""
    title, _, entity = notice.title.rpartition(" (")
    return dated(f"{issuer_header(entity.rstrip(')'))}\n{title or notice.title}", notice.published)


def dated(text: str, published: dt.date | None) -> str:
    """Antepone la fecha de publicación en el formato que entiende el resumen («7 de diciembre de 2026»)."""
    if published is None:
        return text
    return f"Publicado el {published.day} de {SPANISH_MONTHS[published.month - 1]} de {published.year}\n{text}"


def pause(seconds: float = PAUSE_SECONDS) -> None:
    time.sleep(seconds)


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader  # import tardío: solo lo usan los boletines
    reader = PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() or "" for page in reader.pages[:MAX_PDF_PAGES])


def pdf_pages(data: bytes, first: int, last: int) -> str:
    """Texto de las páginas first..last (contadas desde 1) de un PDF grande: el boletín entero del día."""
    from pypdf import PdfReader
    pages = PdfReader(io.BytesIO(data)).pages
    return "\n".join(pages[i].extract_text() or "" for i in range(max(first, 1) - 1, min(last, len(pages))))


def issuer_header(entity: str) -> str:
    """Cabecera en mayúsculas con quien publica; a un nombre suelto de municipio se le antepone «AYUNTAMIENTO DE»."""
    entity = " ".join(entity.split()).rstrip(".")
    bodies = (r"ayuntamiento|ajuntament|concello|udala|concejo|junta|entidad|entitat|mancomunidad|comarca|consell|cabildo|"
              r"diputacion|deputacion|diputacio|xunta|generalitat|consorcio|ministerio")
    return (entity if re.search(bodies, norm(entity)) else f"AYUNTAMIENTO DE {entity}").upper()


def html_text(html: str) -> str:
    """Texto plano de una página, una línea por bloque (los encabezados en mayúsculas se conservan)."""
    from bs4 import BeautifulSoup  # ya es dependencia del rastreador
    soup = BeautifulSoup(html, "html.parser")
    # no se quita <form>: muchas webs de administraciones envuelven la página entera en uno
    for tag in soup(["script", "style", "nav", "header", "footer"]):
        tag.decompose()
    lines = (" ".join(line.split()) for line in soup.get_text("\n").splitlines())
    return "\n".join(line for line in lines if line)


class RobotsDisallowed(Exception):
    """El robots.txt del boletín no permite leer esa dirección: no se descarga."""


_robots: dict[str, RobotsRules | None] = {}


def allowed(session: requests.Session, url: str) -> bool:
    """Respeta el robots.txt de cada boletín (se lee una vez por sitio y proceso)."""
    parts = urlsplit(url)
    site = f"{parts.scheme}://{parts.netloc}"
    if site not in _robots:
        rules = None
        try:
            response = session.get(site + "/robots.txt", timeout=TIMEOUT, allow_redirects=False)
            if response.status_code == 200 and "text/plain" in response.headers.get("Content-Type", ""):
                rules = RobotsRules.parse(response.text)
        except requests.RequestException:
            rules = None     # sin robots.txt legible: no hay reglas que respetar
        _robots[site] = rules
    rules = _robots[site]
    agent = str(session.headers.get("User-Agent", "*"))
    return rules is None or rules.can_fetch(agent, url)


def get(session: requests.Session, url: str, **kw) -> requests.Response:
    if not allowed(session, url):
        raise RobotsDisallowed(url)
    response = session.get(url, timeout=TIMEOUT, **kw)
    response.raise_for_status()
    return response


def post(session: requests.Session, url: str, **kw) -> requests.Response:
    if not allowed(session, url):
        raise RobotsDisallowed(url)
    response = session.post(url, timeout=TIMEOUT, **kw)
    response.raise_for_status()
    return response


def unique(notices: list[Notice]) -> list[Notice]:
    seen: set[str] = set()
    out = []
    for notice in notices:
        if notice.key not in seen:
            seen.add(notice.key)
            out.append(notice)
    return out


# ---------- Soria ----------

class Soria(Bulletin):
    province, name = "42", "BOP de Soria"
    base = "https://bop.dipsoria.es"
    search_url = base + "/index.php/mod.boloficial/mem.buscadorbop/relmenu.149"
    detail_re = re.compile(r'href="(/index\.php/mod\.boloficial/mem\.detalle/id\.(\d+)[^"]*)"')
    pdf_re = re.compile(r'href="(https?://bop\.dipsoria\.es/index\.php/mod\.documentos/mem\.descargar/'
                        r'fichero\.documentos_(\d+)_[^"]+)"')

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            response = post(session, self.search_url, data={
                "fecha_desde": since.strftime("%d/%m/%Y"), "fecha_hasta": until.strftime("%d/%m/%Y"), "palabra": word})
            notices += [Notice(key=f"{self.key_prefix}id{ident}", url=self.base + path)
                        for path, ident in self.detail_re.findall(response.text)]
            pause()
        return unique(notices)

    def text(self, session, notice):
        page = get(session, notice.url)
        pdf = self.pdf_re.search(page.text)
        if not pdf:
            return ""
        pause()
        return pdf_text(get(session, pdf.group(1).replace("http://", "https://")).content)


# ---------- Ourense ----------

class Ourense(Bulletin):
    """API JSON del portal del BOP. Busca en el texto completo, en gallego y castellano.

    Algunas páginas de resultados dan error 500 (un anuncio dañado rompe la página entera):
    se piden de 10 en 10 y, si una falla, se repasa de uno en uno saltando el anuncio roto.
    """
    province, name = "32", "BOP de Ourense"
    api = "https://bop.depourense.es/portalapi/api"
    words = ("aluguer vivenda", "arrendamento vivenda", "vivenda municipal",
             "arrendamiento vivienda", "alquiler vivienda", "vivienda municipal")
    page_size = 10
    max_pages = 10      # por palabra: 100 anuncios de sobra para unas semanas

    def _page(self, session, body: dict, page: int, size: int) -> dict:
        url = f"{self.api}/edicto/busquedaDocumentos?page={page}&size={size}"
        return post(session, url, json=body).json()

    def _results(self, session, body: dict) -> list[dict]:
        items: list[dict] = []
        for page in range(self.max_pages):
            try:
                data = self._page(session, body, page, self.page_size)
            except requests.HTTPError:
                for i in range(self.page_size):    # página rota: uno a uno
                    pause()
                    try:
                        items += self._page(session, body, page * self.page_size + i, 1).get("content", [])
                    except requests.HTTPError:
                        log.info("%s: anuncio %d ilegible, se salta", self.name, page * self.page_size + i)
                pause()
                continue
            items += data.get("content", [])
            pause()
            if data.get("last", True) or page + 1 >= data.get("totalPages", 0):
                break
        return items

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            body = {"tipo": "EDICTO", "fechapublicacionIni": since.strftime("%Y%m%d"),
                    "fechapublicacionFin": until.strftime("%Y%m%d"), "texto": word}
            for item in self._results(session, body):
                ident = item.get("idEdicto")
                if not ident:
                    continue
                try:
                    published = dt.datetime.strptime(str(item.get("fecha", "")), "%Y%m%d").date()
                except ValueError:
                    published = None
                notices.append(Notice(key=f"{self.key_prefix}{ident}", published=published,
                                      url=f"{self.api}/edicto/descargar/html/{ident}/es",
                                      title=str(item.get("edicto") or "")[:300]))
        return unique(notices)

    def text(self, session, notice):
        try:
            return html_text(get(session, notice.url).text)
        except requests.HTTPError:          # algunos solo están en gallego
            pause()
            return html_text(get(session, notice.url.removesuffix("/es") + "/gl").text)
        finally:
            pause()


# ---------- Guadalajara ----------

class Guadalajara(Bulletin):
    """Joomla/K2: búsqueda por GET con fechas; el anuncio trae el texto completo en HTML."""
    province, name = "19", "BOP de Guadalajara"
    base = "https://boletin.dguadalajara.es"
    result_re = re.compile(r'<dt class="result-title">.*?<a href="(/boletin/index\.php/buscar-k2-menu/\d+-[\w-]+/(\d+)-[^"]*)">'
                           r'\s*(.*?)\s*</a>.*?<span class="small">(?:\s*<!--.*?-->)?\s*(.*?)\s*</span>', re.S)
    date_re = re.compile(r'class="itemDateCreated">\s*\w+, (\d{1,2}) (\w+) (\d{4})')
    page_size, max_pages = 20, 5

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            for page in range(self.max_pages):
                html = get(session, self.base + "/boletin/index.php", params={
                    "option": "com_k2ajaxsearch", "module_id": "159", "searchword": word, "searchphrase": "all",
                    "fromdate": since.isoformat(), "todate": until.isoformat(), "start": page * self.page_size}).text
                found = self.result_re.findall(html)
                notices += [Notice(key=f"{self.key_prefix}k2-{ident}", url=self.base + path,
                                   title=f"{' '.join(title.split())} ({' '.join(body.split())})"[:300])
                            for path, ident, title, body in found]
                pause()
                if len(found) < self.page_size:
                    break
        return unique(notices)

    def text(self, session, notice):
        html = get(session, notice.url).text
        pause()
        match = self.date_re.search(html)
        published = None
        if match and match.group(2).lower() in SPANISH_MONTHS:
            published = dt.date(int(match.group(3)), SPANISH_MONTHS.index(match.group(2).lower()) + 1, int(match.group(1)))
        # solo el cuerpo del anuncio: el pie de la página trae el teléfono de la Diputación
        start = html.find('class="itemFullText"')
        end = html.find("K2AfterDisplayContent", start)
        body = html[start:end if end > start else None] if start >= 0 else html
        return dated(html_text(body), published)


# ---------- Zaragoza ----------

class Zaragoza(Bulletin):
    """Struts: GET para la cookie de sesión y POST con fechas; búsqueda en el sumario (título)."""
    province, name = "50", "BOP de Zaragoza"
    base = "https://bop.dpz.es/BOPZ/"
    words = ("vivienda",)    # en el título: cubre «viviendas»; luego se filtra por título
    row_re = re.compile(r"edita\('(\d+)','[^']*','[^']*'\)\"\s*>\s*<span[^>]*><b>N\S*\. Reg:&nbsp;</b></span>\s*([\d/]+)"
                        r".*?Sumario</b></span><span[^>]*>(.*?)</span>.*?Publicador:&nbsp;</b></span>\s*(.*?)\s*</div>"
                        r".*?Fecha Pub:&nbsp;</b></span>\s*(\d\d/\d\d/\d{4}).*?ruta=Boletines\\\d{4}\\(\d+)\\", re.S)
    max_pages = 5

    def find(self, session, since, until):
        get(session, self.base + "portalBuscarEdictos.do")     # cookie JSESSIONID
        pause()
        notices = []
        for word in self.words:
            for page in range(self.max_pages):
                response = post(session, self.base + "portalBuscarEdictos.do", data={
                    "titulo": word, "contenido": "", "fechaPubInf": since.strftime("%d/%m/%Y"),
                    "fechaPubSup": until.strftime("%d/%m/%Y"), "esPortalSN": "S", "primeraVez": "N",
                    "ficheroDoc": "N", "numPag": str(page) if page else "", "seccion": "", "tematica": ""})
                response.encoding = "latin-1"
                rows = self.row_re.findall(response.text)
                for ident, register, summary, publisher, published, number in rows:
                    notices.append(Notice(
                        key=f"{self.key_prefix}{register.replace('/', '-')}",
                        url=f"{self.base}obtenerContenidoEdicto.do?idEdicto={ident}&numBop={number}&fechaPub=x",
                        published=dt.datetime.strptime(published, "%d/%m/%Y").date(),
                        title=f"{' '.join(summary.split())} ({' '.join(publisher.split())})"[:300]))
                pause()
                if f"setPagina({page + 1})" not in response.text:
                    break
        return unique(notices)

    def text(self, session, notice):
        response = get(session, notice.url)
        pause()
        response.encoding = response.encoding if response.encoding and "8859" not in response.encoding else "latin-1"
        return dated(html_text(response.text), notice.published)


# ---------- Teruel ----------

class Teruel(Bulletin):
    """IBM Domino XPages: el formulario necesita el `$$viewid` de la página y se envía en multipart.

    El listado trae 10 anuncios por página y pasar de página exige otra petición XPages; en vez de
    eso, si un tramo de fechas da más de 10 resultados se parte por la mitad hasta que quepan.
    Los identificadores del formulario (`_id53`, `_id139`) se leen del HTML cada vez.
    """
    province, name = "44", "BOP de Teruel"
    base = "https://236ws.dpteruel.es/DPT/bopt.nsf/"
    words = ("arrendamiento vivienda", "alquiler vivienda")   # el espacio ya es «y»; AND no funciona
    per_page = 10
    viewid_re = re.compile(r'name="\$\$viewid"[^>]*value="([^"]+)"')
    field_re = re.compile(r'name="(Busquedas:[\w:]+):SearchContenido1"')
    submit_re = re.compile(r'attachEvent\("([^"]+)",\s*"[^"]*:button2"')
    total_re = re.compile(r"Se han encontrado (\d+) anuncio")
    row_re = re.compile(r'<a href="0/([0-9A-F]{32})"[^>]*class="link_anuncio">(.*?)</a>.*?'
                        r'<span class="campo_seccion">[^<]*</span>\s*<span class="campo_seccion">([^<]*)</span>.*?'
                        r'Anuncio #(\d{4}-\d+) \((\d{2})/(\w+)/(\d{4})\)', re.S)

    def _search(self, session, word: str, since: dt.date, until: dt.date) -> tuple[int, list[Notice]]:
        form = get(session, self.base + "busquedas.xsp").text
        pause()
        viewid, prefix, submit = (self.viewid_re.search(form), self.field_re.search(form), self.submit_re.search(form))
        if not (viewid and prefix and submit):
            raise ValueError("el formulario de búsqueda ha cambiado")
        p = prefix.group(1)
        fields = {f"{p}:Seccion1": "", f"{p}:Emisor1": "", f"{p}:SearchContenido1": word,
                  f"{p}:inputfechadesde": since.strftime("%d/%m/%Y"), f"{p}:inputText2": until.strftime("%d/%m/%Y"),
                  "$$viewid": viewid.group(1), "$$xspsubmitid": submit.group(1), "$$xspexecid": "",
                  "$$xspsubmitvalue": "", "$$xspsubmitscroll": "0|0", p.rsplit(":", 1)[0]: p.rsplit(":", 1)[0]}
        html = post(session, self.base + "busquedas.xsp", files={k: (None, v) for k, v in fields.items()}).text
        pause()
        total = self.total_re.search(html)
        notices = []
        for unid, title, emitter, number, day, month, year in self.row_re.findall(html):
            month_number = SPANISH_MONTHS.index(month.lower()) + 1 if month.lower() in SPANISH_MONTHS else None
            notices.append(Notice(
                key=f"{self.key_prefix}{number}", url=f"{self.base}0/{unid}",
                published=dt.date(int(year), month_number, int(day)) if month_number else None,
                title=f"{html_text(title)} ({html_text(emitter)})"[:300]))
        return (int(total.group(1)) if total else len(notices)), notices

    def _window(self, session, word: str, since: dt.date, until: dt.date, depth: int = 0) -> list[Notice]:
        total, notices = self._search(session, word, since, until)
        if total <= self.per_page or since >= until or depth > 8:
            return notices
        middle = since + (until - since) // 2
        return (self._window(session, word, since, middle, depth + 1)
                + self._window(session, word, middle + dt.timedelta(days=1), until, depth + 1))

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            notices += self._window(session, word, since, until)
        return unique(notices)

    def text(self, session, notice):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(get(session, notice.url).text, "html.parser")
        pause()

        def part(suffix: str) -> str:
            node = soup.find(id=re.compile(re.escape(suffix) + "$"))
            return " ".join(node.get_text(" ").split()) if node else ""

        emitter = part(":iTsubseccion").replace("Ayto. de ", "Ayuntamiento de ")
        body = soup.find(id=re.compile(":contenido_rtf1$"))
        return dated("\n".join([emitter.upper(), part(":descripcion_a1"),
                                 html_text(str(body)) if body else ""]), notice.published)


# ---------- Ávila ----------

class Avila(Bulletin):
    """POST con palabra y fechas (busca en el sumario); cada resultado enlaza directamente al PDF.
    Su robots.txt pide 10 s entre peticiones y veta PDF concretos (lo comprueba `get`)."""
    province, name = "05", "BOP de Ávila"
    search_url = "https://www.diputacionavila.es/ask/boletin-oficial"
    words = ("vivienda", "viviendas")
    delay = 10.0
    max_pages = 5
    row_re = re.compile(r'<a href="(https://www\.diputacionavila\.es/bops/\d{4}/(\d{2})-(\d{2})-(\d{4})/'
                        r'\d{2}-\d{2}-\d{4}_(\d+)\.pdf)">([^<]+)</a><br/?>\s*<span>\(Publica: ([^)]+)\)')

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            for page in range(self.max_pages):
                data = {"fnc": "buscar", "bsc": word, "opc[0]": since.strftime("%d/%m/%Y"),
                        "opc[1]": until.strftime("%d/%m/%Y")}
                if page:
                    data["pos"] = str(page * 10)
                html = post(session, self.search_url, data=data).text
                pause(self.delay)
                rows = self.row_re.findall(html)
                notices += [Notice(key=f"{self.key_prefix}{year}-{number}", url=url,
                                   published=dt.date(int(year), int(month), int(day)),
                                   title=htmllib.unescape(f"{' '.join(title.split())} ({' '.join(publisher.split())})")[:300])
                            for url, day, month, year, number, title, publisher in rows]
                if f"data-pos={(page + 1) * 10}" not in html.replace('"', ""):
                    break
        return unique(notices)

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause(self.delay)
        return dated(pdf_text(data), notice.published)


# ---------- Salamanca ----------

class Salamanca(Bulletin):
    """API JSON pública de la sede electrónica; el texto está en el PDF de cada anuncio."""
    province, name = "37", "BOP de Salamanca"
    api = "https://sede.diputaciondesalamanca.gob.es/api/sede/v1/sede/publico/bop/anuncios"
    words = ("vivienda", "viviendas")
    page_size, max_pages = 50, 4

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            for page in range(self.max_pages):
                data = get(session, self.api, params={"texto": word, "desde": since.strftime("%Y%m%d"),
                                                      "hasta": until.strftime("%Y%m%d"), "pagina": page,
                                                      "tamano": self.page_size}).json()
                pause()
                for item in data.get("anuncios", []):
                    cve, pdf = item.get("cve"), item.get("urlPdf")
                    if not (cve and pdf):
                        continue
                    labels = item.get("etiquetas") or []
                    try:
                        published = dt.date.fromisoformat(str(item.get("fecha", ""))[:10])
                    except ValueError:
                        published = None
                    notices.append(Notice(key=f"{self.key_prefix}{cve}", url=pdf, published=published,
                                          title=f"{item.get('descripcion', '')} ({labels[-1] if labels else ''})"[:300]))
                if (page + 1) * self.page_size >= int(data.get("total", 0)):
                    break
        return unique(notices)

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause()
        return dated(pdf_text(data), notice.published)


# ---------- Zamora ----------

class Zamora(Bulletin):
    """Sin buscador (su robots.txt lo veta): se recorren los índices de los boletines recientes.
    Cada índice lista organismo, extracto, referencia y PDF de cada anuncio."""
    province, name = "49", "BOP de Zamora"
    base = "https://www.diputaciondezamora.es"
    listing = base + "/opencms/servicios/BOP/bop-total/index.html?reloaded&sort=date_desc&page={page}"
    index_re = re.compile(r'href="(/opencms/servicios/BOP/indice-bop/[0-9a-f-]+/)"')
    date_re = re.compile(r'class="info date"><div>([^<]+)</div>')
    block_re = re.compile(r'<div id="anuncio".*?Organismo: ([^<]*)</span>.*?<div class="text">(.*?)</div>.*?'
                          r'href="(/opencms/export/sites/dipu-zamora/servicios/BOP/\.Archivos/documentos/BOP/'
                          r'anuncios/\d{4}/\d+/(\d+)\.pdf)"', re.S)
    max_listing_pages, max_indices = 5, 90

    def _indices(self, session) -> Iterator[str]:
        seen: list[str] = []
        for page in range(1, self.max_listing_pages + 1):
            html = get(session, self.listing.format(page=page)).text
            pause()
            found = [u for u in self.index_re.findall(html) if u not in seen]
            if not found:
                break
            seen += found
            yield from found

    def find(self, session, since, until):
        notices = []
        for count, path in enumerate(self._indices(session)):
            if count >= self.max_indices:
                break
            html = get(session, self.base + path).text
            pause()
            date = self.date_re.search(html)
            published = spanish_date(date.group(1)) if date else None
            if published and published > until:
                continue
            if published and published < since:
                break               # el listado va del más reciente al más antiguo
            for organism, summary, pdf, reference in self.block_re.findall(html):
                notices.append(Notice(key=f"{self.key_prefix}{reference}", url=self.base + pdf, published=published,
                                      title=f"{html_text(summary)} ({' '.join(organism.split())})"[:300]))
        return unique(notices)

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause()
        organism = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{organism.upper()}\n{pdf_text(data)}", notice.published)


# ---------- Cáceres ----------

class Caceres(Bulletin):
    """API REST pública: búsqueda en el texto completo (palabras en OR) con fechas MM/DD/AAAA;
    el texto del anuncio viene en HTML."""
    province, name = "10", "BOP de Cáceres"
    api = "https://bop.dip-caceres.es/bop/services/anuncios/"
    public = "https://bop.dip-caceres.es/bop/anuncio.html?csv={csv}"
    words = ("vivienda",)       # en OR: una sola palabra y se filtra por título
    limit = 500

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            data = get(session, self.api + "busquedaAvanzada", params={
                "texto": word, "desde": since.strftime("%m/%d/%Y"), "hasta": until.strftime("%m/%d/%Y"),
                "start": 0, "limit": self.limit}).json()
            pause()
            for item in data.get("data", []):
                csv = item.get("csv")
                if not csv:
                    continue
                stamp = item.get("fechaPublicacion")
                published = (dt.datetime.fromtimestamp(stamp / 1000, MADRID).date()   # medianoche en España
                             if isinstance(stamp, int) else None)
                notices.append(Notice(key=f"{self.key_prefix}{csv}", url=self.public.format(csv=csv),
                                      published=published, document_url=f"{self.api}contenidoHtmlIdAnuncio?csv={csv}",
                                      title=f"{item.get('tituloAnuncio', '')} ({item.get('nombreEntidad', '')})"[:300]))
        return unique(notices)

    def text(self, session, notice):
        data = get(session, notice.document_url).json()
        pause()
        item = data.get("data", data) if isinstance(data, dict) else {}
        if isinstance(item, list):
            item = item[0] if item else {}
        entity = str(item.get("nombreEntidad") or notice.title.rsplit("(", 1)[-1].rstrip(")"))
        return dated(f"{entity.upper()}\n{html_text(str(item.get('contenidoHtml') or ''))}", notice.published)


# ---------- Huesca y León (mismo programa: sumario diario en XML) ----------

def weekdays(since: dt.date, until: dt.date) -> Iterator[dt.date]:
    """Días de lunes a viernes, del más reciente al más antiguo (los BOP no salen en fin de semana)."""
    day = until
    while day >= since:
        if day.weekday() < 5:
            yield day
        day -= dt.timedelta(days=1)


class DailySummary(Bulletin):
    """Su buscador solo funciona con JavaScript (y da error 500), pero cada boletín diario tiene
    una página con dirección predecible y un sumario en XML: entidad, título y página de cada anuncio.
    El texto del anuncio solo está en PDF."""
    base = ""
    host_aliases: tuple[str, ...] = ()    # otros dominios con los que el sumario enlaza los anuncios
    day_url = "/publica/consulta-de-bops/buscador/BOP-{day:%d-%m-%Y}/"
    summary_url = "/system/modules/com.saga.inpro.theme.bop/elements/exportar-sumario.jsp?bop={uuid}&formato=xml"
    uuid_re = re.compile(r"exportar-sumario\.jsp\?bop=([0-9a-f-]{36})|"
                         r"Documentos-BOPs-en-PDF/bop-\d\d_\d\d_\d{4}-([0-9a-f-]{36})")
    pdf_re = re.compile(r'href="(/export/sites/bop/\.galleries/Documentos-Anuncios-en-PDF/[^"]+\.pdf)"')

    def _summary(self, session, day: dt.date) -> ET.Element | None:
        try:
            page = get(session, self.base + self.day_url.format(day=day)).text
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 404:
                return None          # ese día no hubo boletín (festivo)
            raise
        pause()
        match = self.uuid_re.search(page)
        if not match:
            return None
        xml = get(session, self.base + self.summary_url.format(uuid=match.group(1) or match.group(2))).content
        pause()
        return ET.fromstring(xml)

    def _public(self, url: str) -> str:
        for alias in self.host_aliases:
            url = url.replace(alias, self.base)
        return url

    def find(self, session, since, until):
        notices = []
        for day in weekdays(since, until):
            root = self._summary(session, day)
            if root is None:
                continue
            for section in root.iter("seccion"):
                town_hall = section.get("nombre", "").lower() == "ayuntamientos"
                for entity in section.iter("entidad"):
                    name = " ".join(entity.get("nombre", "").split())
                    if town_hall and not name.lower().startswith("ayuntamiento"):
                        name = f"Ayuntamiento de {name}"      # Huesca pone solo el nombre del municipio
                    for item in entity.iter("anuncio"):
                        url = self._public((item.findtext("url") or "").strip())
                        if not url:
                            continue
                        number = (item.findtext("numero") or "").strip()
                        ident = f"{day.year}-{number}" if number else hashlib.sha1(url.encode()).hexdigest()[:16]
                        title = " ".join((item.findtext("titulo") or "").split())
                        notices.append(Notice(key=f"{self.key_prefix}{ident}", url=url, published=day,
                                              title=f"{title} ({name})"[:300]))
        return unique(notices)

    def text(self, session, notice):
        page = get(session, notice.url).text
        pause()
        pdf = self.pdf_re.search(page)
        if not pdf:
            return ""
        data = get(session, self.base + pdf.group(1)).content
        pause()
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        # el pie de cada página trae el teléfono del propio boletín: no es el del ayuntamiento
        body = "\n".join(line for line in pdf_text(data).splitlines() if "Depósito Legal" not in line)
        return dated(f"{entity.upper()}\n{body}", notice.published)


class Huesca(DailySummary):
    province, name = "22", "BOP de Huesca"
    base = "https://bop.dphuesca.es"
    host_aliases = ("https://bopadm.dphuesca.es",)


class Leon(DailySummary):
    province, name = "24", "BOP de León"
    base = "https://bop.dipuleon.es"


# ---------- Cuenca ----------

# en Cuenca los títulos no siempre dicen «vivienda»: «Licitación para arrendamiento de bien inmueble…»
CUENCA_TITLE_RE = re.compile(r"vivi?endas?|inmueble|\bcasas?\b|\bbien(es)?\b", re.I)
CUENCA_ACTION_RE = re.compile(r"arrend|alquil|inquilin", re.I)


class Cuenca(Bulletin):
    """Portal Liferay de la Diputación. El buscador devuelve boletines enteros (no anuncios) que contienen
    la palabra; en la página de cada boletín salen organismo, título y PDF de cada anuncio."""
    province, name = "16", "BOP de Cuenca"
    base = "https://www.dipucuenca.es"
    portlet = "as_asac_bulletins_web_BulletinsWebPortlet_INSTANCE_LuthFM11tPwH"
    words = ("arrendamiento", "alquiler")
    per_page, max_pages = 60, 5
    bulletin_re = re.compile(r'articleId=(\d+)" title="Ir a \w+, (\d{1,2}) de (\w+) (\d{4})"')
    item_re = re.compile(r'<div class="h5 title-wrapper">([^<]*)</div>|'
                         r'<a class="document document-pdf[^"]*" href="(/documents/\d+/(\d+)/(\d+)\.pdf/[^"]+)" '
                         r'title="([^"]*)"')

    def _bulletins(self, session, word: str, since: dt.date, until: dt.date) -> dict[str, dt.date]:
        found: dict[str, dt.date] = {}
        for page in range(1, self.max_pages + 1):
            # todos los filtros en la dirección: Liferay guarda los anteriores en la sesión
            html = get(session, self.base + "/boletin", params={
                "p_p_id": self.portlet, "p_p_lifecycle": 0, "p_p_state": "normal", "p_p_mode": "view",
                "p_r_p_searchText": word, "p_r_p_dateFrom": since.isoformat(), "p_r_p_dateTo": until.isoformat(),
                "p_r_p_searchByRelatedContent": "true", "p_r_p_searchByTitle": "false", "p_r_p_categoryIds": "",
                f"_{self.portlet}_delta": self.per_page, f"_{self.portlet}_cur": page,
                f"_{self.portlet}_resetCur": "false"}).text
            pause()
            rows = self.bulletin_re.findall(html)
            for article, day, month, year in rows:
                if month.lower() in SPANISH_MONTHS:
                    found[article] = dt.date(int(year), SPANISH_MONTHS.index(month.lower()) + 1, int(day))
            if len(rows) < self.per_page:
                break
        return found

    def find(self, session, since, until):
        bulletins: dict[str, dt.date] = {}
        for word in self.words:
            bulletins |= self._bulletins(session, word, since, until)
        notices = []
        for article, published in sorted(bulletins.items(), key=lambda item: item[1], reverse=True):
            html = get(session, self.base + "/boletin", params={
                "p_p_id": self.portlet, "p_p_lifecycle": 0, f"_{self.portlet}_mvcPath": "/publisher/detail.jsp",
                f"_{self.portlet}_articleId": article}).text
            pause()
            organism = ""
            for heading, path, folder, number, title in self.item_re.findall(html):
                if heading:
                    organism = " ".join(htmllib.unescape(heading).split()).rstrip(".")
                    continue
                notices.append(Notice(key=f"{self.key_prefix}{folder}-{number}", url=self.base + htmllib.unescape(path),
                                      published=published,
                                      title=f"{' '.join(htmllib.unescape(title).split())} ({organism})"[:300]))
        return unique(notices)

    def wanted(self, notice):
        title = notice.title
        return bool(CUENCA_ACTION_RE.search(title) and CUENCA_TITLE_RE.search(title)
                    and not TITLE_REGULATION_RE.search(title))

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause()
        organism = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{organism.upper()}\n{pdf_text(data)}", notice.published)


# ---------- Lugo ----------

class Lugo(Bulletin):
    """Drupal de la Deputación. El buscador filtra boletines por el texto de su sumario (sin fechas, del más
    reciente al más antiguo). El sumario de cada boletín da entidad, título, página y registro de cada
    anuncio; el texto está en el PDF del día, en gallego, y cada anuncio acaba en «R. 1238»."""
    province, name = "27", "BOP de Lugo"
    base = "https://www.deputacionlugo.gal"
    search_url = base + "/gl/boletin-oficial-da-provincia-de-lugo/bop-por-contenido"
    words = ("vivenda", "vivienda")
    max_pages = 10
    row_re = re.compile(r'<a href="(/gl/node/\d+)" hreflang="gl">BOP DE (\d\d)/(\d\d)/(\d{4})</a>')
    item_re = re.compile(r"<strong>([^<]+)</strong>|"
                         r'<a href="(/sites/deputacionlugo\.org/files/inline-files/[^"#]+\.pdf)#page=(\d+)">'
                         r"([^<]*?)\(P[ÁA]X\. \d+, R\. (\d+)\)</a>")
    register_re = re.compile(r"\bR\. (\d+)\b")

    def _bulletins(self, session, word: str, since: dt.date, until: dt.date) -> dict[str, dt.date]:
        found: dict[str, dt.date] = {}
        for page in range(self.max_pages):
            html = get(session, self.search_url, params={"field_ail_bop_contenido_value": word, "page": page}).text
            pause()
            rows = self.row_re.findall(html)
            for path, day, month, year in rows:
                published = dt.date(int(year), int(month), int(day))
                if since <= published <= until:
                    found[path] = published
            if not rows or min(dt.date(int(y), int(m), int(d)) for _, d, m, y in rows) < since:
                break
        return found

    def find(self, session, since, until):
        bulletins: dict[str, dt.date] = {}
        for word in self.words:
            bulletins |= self._bulletins(session, word, since, until)
        notices = []
        for path, published in sorted(bulletins.items(), key=lambda item: item[1], reverse=True):
            html = get(session, self.base + path).text
            pause()
            entity = ""
            for heading, pdf, page, title, register in self.item_re.findall(html):
                if heading:
                    entity = " ".join(htmllib.unescape(heading).split())
                    continue
                notices.append(Notice(key=f"{self.key_prefix}{published:%Y%m%d}-{register}",
                                      url=f"{self.base}{pdf}#page={page}", published=published,
                                      document_url=self.base + pdf,
                                      title=f"{' '.join(htmllib.unescape(title).split())} ({entity})"[:300]))
        return unique(notices)

    def text(self, session, notice):
        page = int(notice.url.rsplit("#page=", 1)[1])
        register = notice.key.rsplit("-", 1)[1]
        text = pdf_pages(get(session, notice.document_url).content, page - 1, page + 2)
        pause()
        ends = list(self.register_re.finditer(text))
        mine = next((i for i, m in enumerate(ends) if m.group(1) == register), None)
        if mine is not None:
            start = ends[mine - 1].end() if mine > 0 else 0
            text = text[start:ends[mine].start()]
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{issuer_header(entity).replace('AYUNTAMIENTO', 'CONCELLO')}\n{text}", notice.published)


# ---------- Jaén ----------

class Jaen(Bulletin):
    """Su robots.txt veta las páginas de anuncio y el buscador lleva a ellas: se lee el sumario de cada día
    laborable (entidad, título y PDF de cada edicto)."""
    province, name = "23", "BOP de Jaén"
    base = "https://bop.dipujaen.es"
    item_re = re.compile(r"<p class='subseccion'>(.*?)</p>|<p class='edicto'>(.*?)</p>\s*<p[^>]*>\s*"
                         r"<a\s+href='(https://bop\.dipujaen\.es/descargarws\.dip\?[^']*?numeroEdicto=(\d+)[^']*)'",
                         re.S)

    def find(self, session, since, until):
        notices = []
        for day in weekdays(since, until):
            try:
                response = get(session, f"{self.base}/bop/{day:%d-%m-%Y}")
            except requests.HTTPError as exc:
                if exc.response is not None and exc.response.status_code == 404:
                    continue
                raise
            pause()
            response.encoding = "iso-8859-1"
            entity = ""
            for heading, title, pdf, number in self.item_re.findall(response.text):
                if heading:
                    entity = html_text(heading)
                    continue
                notices.append(Notice(key=f"{self.key_prefix}{day.year}-{number}", url=htmllib.unescape(pdf),
                                      published=day, title=f"{html_text(title)} ({entity})"[:300]))
        return unique(notices)

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause()
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{pdf_text(data)}", notice.published)


BULLETINS: tuple[Bulletin, ...] = (Soria(), Ourense(), Guadalajara(), Zaragoza(), Teruel(), Avila(), Salamanca(),
                                   Zamora(), Caceres(), Huesca(), Leon(), Cuenca(), Lugo(), Jaen())
