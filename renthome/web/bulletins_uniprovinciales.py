"""Boletines de comunidades uniprovinciales: Madrid (BOCM), Murcia (BORM) y Cantabria (BOC).

No hay BOP de diputación: los ayuntamientos publican en el boletín de la comunidad, en su sección
de Administración Local. Solo interesan ayuntamientos y entidades menores (concejos, juntas vecinales).
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import logging
import re
from urllib.parse import quote

from .bulletins import (
    TITLE_REGULATION_RE,
    Bulletin,
    Notice,
    RobotsDisallowed,
    allowed,
    dated,
    get,
    issuer_header,
    pause,
    pdf_text,
    post,
    promising,
    spanish_date,
    unique,
)

log = logging.getLogger("renthome.opportunities")

# quien publica un anuncio que puede ser de vivienda municipal: ayuntamientos y entidades locales menores
LOCAL_ISSUER_RE = re.compile(r"ayuntamiento|concejo|junta vecinal|entidad local|pedan", re.I)


class BotCheck(RuntimeError):
    """El boletín responde con una verificación anti-robots: no se intenta pasar."""


# ---------- Madrid (BOCM) ----------

MADRID_TITLE_RE = re.compile(r"vivi?endas?|arrend|alquil|inmuebles?|\bpisos?\b|inquilin|licitaci|concurso|subasta|adjudicaci", re.I)

class Madrid(Bulletin):
    """Buscador del BOCM (Drupal) por GET: texto completo, Sección III (Administración Local) y fechas.
    Varias palabras se combinan en OR, así que se hace una consulta por palabra. El texto del anuncio
    viene entero en su JSON-LD. Su robots.txt pide 10 s entre peticiones y veta el PDF de muchos anuncios
    concretos (retirados por protección de datos): de esos no se lee ningún formato."""
    province, name = "28", "BOCM (Madrid)"
    base = "https://www.bocm.es"
    section = "8387"            # III. Administración Local
    words = ("arrendamiento", "alquiler")
    delay = 10.0
    max_pages = 12              # 10 resultados por página: 120 por palabra
    row_re = re.compile(r'<article id="node-\d+"[^>]*about="/bocm-(\d{4})(\d\d)(\d\d)-(\d+)".*?'
                        r'field-name-field-short-description.*?<p>(.*?)</p>', re.S)
    total_re = re.compile(r"Mostrando \d+ - \d+ registros de (\d+)")

    def search_url(self, word: str, since: dt.date, until: dt.date, page: int) -> str:
        url = (f"{self.base}/advanced-search/p/field_bulletin_field_date/date__{since:%d-%m-%Y}"
               f"/field_bulletin_field_date_1/date__{until:%d-%m-%Y}/busqueda/{quote(word)}/seccion/{self.section}")
        return f"{url}/page/{page}" if page else url

    @staticmethod
    def split_title(short: str) -> tuple[str, str]:
        """«– Pozuelo de Alarcón. Otros anuncios. Convocatoria adjudicación viviendas» → (asunto, entidad)."""
        short = " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", short)).split()).lstrip("–—- ").strip()
        parts = short.split(". ", 2)
        if len(parts) < 3:
            return short, parts[0] if len(parts) > 1 else ""
        return parts[2].rstrip("."), parts[0]

    @staticmethod
    def issuer(entity: str) -> str:
        """«Pozuelo de Alarcón» → «Ayuntamiento de Pozuelo de Alarcón»; «Mancomunidad del Sur» se queda igual."""
        if not entity or issuer_header(entity) == " ".join(entity.split()).rstrip(".").upper():
            return entity
        return f"Ayuntamiento de {entity}"

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            for page in range(self.max_pages):
                html = get(session, self.search_url(word, since, until, page)).text
                pause(self.delay)
                for year, month, day, number, short in self.row_re.findall(html):
                    subject, entity = self.split_title(short)
                    published = dt.date(int(year), int(month), int(day))
                    cve = f"BOCM-{year}{month}{day}-{number}"
                    notices.append(Notice(
                        key=f"{self.key_prefix}{cve}", url=f"{self.base}/{cve.lower()}", published=published,
                        document_url=f"{self.base}/boletin/CM_Orden_BOCM/{year}/{month}/{day}/{cve}.json",
                        title=f"{subject} ({self.issuer(entity)})"[:300]))
                total = self.total_re.search(html)
                if not total or (page + 1) * 10 >= int(total.group(1)):
                    break
        return unique(notices)

    def wanted(self, notice):
        """Los títulos del BOCM son muy cortos («Ayuntamiento de X. Contratación. Arrendamiento»): basta con que
        hablen de vivienda, inmueble o alquiler y no sean una norma; `bop_program` decide con el texto."""
        subject = notice.title.rpartition(" (")[0] or notice.title
        return bool(MADRID_TITLE_RE.search(subject) and not TITLE_REGULATION_RE.search(subject))

    def text(self, session, notice):
        # el PDF vetado en robots.txt marca un anuncio retirado: tampoco se lee su JSON ni su HTML
        if not allowed(session, notice.document_url.removesuffix(".json") + ".PDF"):
            raise RobotsDisallowed(notice.url)
        data = get(session, notice.document_url).json()
        pause(self.delay)
        entity = notice.title.rpartition(" (")[2].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{data.get('text') or ''}", notice.published)


# ---------- Murcia (BORM) ----------

class Murcia(Bulletin):
    """API JSON del BORM: POST con palabra y fechas en el apartado IV (Administración Local). Busca en el
    sumario y por palabra exacta («vivienda» no encuentra «viviendas»): una consulta por forma. El texto
    del anuncio sale de la misma API en texto plano."""
    province, name = "30", "BORM (Murcia)"
    base = "https://www.borm.es"
    words = ("arrendamiento", "alquiler", "viviendas", "vivienda")
    local_section = "8"         # IV. Administración Local

    def _call(self, session, method, url: str, **kw):
        """Petición a la API sin seguir redirecciones: el BORM está detrás de Radware Bot Manager, que a algunos
        clientes los manda a una página de verificación (validate.perfdrive.com). Eso no se sortea: se avisa."""
        try:
            response = method(session, url, allow_redirects=False, **kw)
        except UnicodeDecodeError as exc:   # requests no sabe leer esa dirección de redirección (latin-1)
            raise BotCheck(f"{self.name}: la web pide verificación anti-robots") from exc
        if response.is_redirect:
            raise BotCheck(f"{self.name}: la web pide verificación anti-robots ({response.headers.get('Location', '')[:60]})")
        return response

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            body = {"textoLibre": word, "fechaDesde": f"{since:%d/%m/%Y}", "fechaHasta": f"{until:%d/%m/%Y}",
                    "anunciante": "", "rango": 0, "tipo": "libre", "nombre": "", "apellidos": "", "nif": "",
                    "etiqueta": 0, "origen": 0, "idApartado": self.local_section, "anuncianteFaceta": "",
                    "idCategoria": "", "tipoBusqueda": 0}
            data = self._call(session, post, f"{self.base}/services/buscador", json=body,
                              headers={"Accept": "application/json"}).json()
            pause()
            for item in data.get("anuncios") or []:
                ident, number, date = item.get("idAnuncio"), item.get("numero"), str(item.get("fechaPublicacion", ""))
                if not (ident and number):
                    continue
                try:
                    published = dt.datetime.strptime(date, "%d-%m-%Y").date()
                except ValueError:
                    published = None
                notices.append(Notice(
                    key=f"{self.key_prefix}{ident}", url=f"{self.base}/#/home/anuncio/{date}/{number}",
                    published=published, document_url=f"{self.base}/services/anuncio/{ident}/txt",
                    title=f"{' '.join(str(item.get('sumario') or '').split())} "
                          f"({' '.join(str(item.get('anunciante') or '').split())})"[:300]))
        return unique(notices)

    def wanted(self, notice):
        """Como `promising`, pero «Adjudicación de viviendas…» al principio del título es aquí la convocatoria
        para pedirlas (Fortuna, 2026), no el resultado de un concurso."""
        title = notice.title
        rest = re.sub(r"^adjudicaci[oó]n de vivi", "vivi", title, flags=re.I)
        return bool(re.search(r"vivi?endas?|inquilin", title, re.I)
                    and re.search(r"arrend|alquil|inquilin|adjudic|selecci|concurs|subasta|licita", title, re.I)
                    and not TITLE_REGULATION_RE.search(rest))

    def text(self, session, notice):
        response = self._call(session, get, notice.document_url)
        pause()
        response.encoding = "utf-8"
        entity = notice.title.rpartition(" (")[2].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{response.text}", notice.published)


# ---------- Cantabria (BOC) ----------

class Cantabria(Bulletin):
    """Buscador del BOC (Struts) por POST: palabras (todas) en el cuerpo del anuncio y fechas. Devuelve todo
    en una página, agrupado por emisor (<h2>), hasta 300 resultados; si hay más no enseña ninguno y la
    ventana se parte en dos. El listado no trae la fecha: sale de la cabecera del PDF de cada anuncio."""
    province, name = "39", "BOC (Cantabria)"
    base = "https://boc.cantabria.es/boces"
    words = ("arrendamiento vivienda", "alquiler vivienda", "arrendamiento viviendas", "alquiler viviendas")
    max_splits = 4              # 180 días → trozos de 12 días como mínimo
    item_re = re.compile(r"<h2>([^<]*)</h2>|<p>([^<]*)</p>\s*<div class=\"enlacesDoc\">.*?"
                         r"idAnuBlob=(\d+)\".*?PDF \((BOC-\d{4}-\d+)\)", re.S)
    too_many = "s de 300 resultados"
    date_re = re.compile(r"\b(\d{1,2}) de (\w+) de (\d{4}) - BOC N", re.I)

    def _search(self, session, word: str, since: dt.date, until: dt.date, depth: int = 0) -> list[Notice]:
        response = post(session, f"{self.base}/busquedaAnuncios.do", data={
            "anuncioBean.filtroFecha": "1", "anuncioBean.tipoTexto": "1", "anuncioBean.entrad": word,
            "anuncioBean.tipoBusqueda": "todasPalabras", "anuncioBean.fecDesdeString": f"{since:%d/%m/%Y}",
            "anuncioBean.fecHastaString": f"{until:%d/%m/%Y}", "anuncioBean.busqAct": "", "idAdmin": "-1",
            "idEntidad": "-1", "organizacionText": "", "unidadText": "", "anuncioBean.idSeccion": "-1",
            "anuncioBean.idSubseccion": "-1", "anuncioBean.idTipAnu": "-1", "boton": "Buscar"})
        pause()
        page = htmllib.unescape(response.content.decode("iso-8859-1"))
        if self.too_many in page:
            if depth >= self.max_splits or since >= until:
                log.warning("%s: más de 300 resultados para «%s» entre %s y %s", self.name, word, since, until)
                return []
            middle = since + (until - since) // 2
            return (self._search(session, word, since, middle, depth + 1)
                    + self._search(session, word, middle + dt.timedelta(days=1), until, depth + 1))
        notices, issuer = [], ""
        for heading, title, blob, cve in self.item_re.findall(page):
            if heading:
                issuer = " ".join(heading.split())
                continue
            notices.append(Notice(key=f"{self.key_prefix}{cve}", url=f"{self.base}/verAnuncioAction.do?idAnuBlob={blob}",
                                  title=f"{' '.join(title.split())} ({issuer})"[:300]))
        return notices

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            notices += self._search(session, word, since, until)
        return unique(notices)

    def wanted(self, notice):
        issuer = notice.title.rpartition(" (")[2]
        return bool(LOCAL_ISSUER_RE.search(issuer)) and promising(notice)

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause()
        body = pdf_text(data)
        published = notice.published
        if published is None:
            header = self.date_re.search(body[:400])
            published = spanish_date(f"{header.group(1)} de {header.group(2).lower()} de {header.group(3)}") if header else None
        entity = notice.title.rpartition(" (")[2].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{body}", published)


# Murcia no se registra: la web del BORM manda a la plataforma a una verificación antibots (Radware,
# validate.perfdrive.com) y no se intenta superar. La clase queda por si un día deja pasar o abre datos.
BULLETINS = (Madrid(), Cantabria())
