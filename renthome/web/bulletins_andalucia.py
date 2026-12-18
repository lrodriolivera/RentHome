"""Boletines de provincia de Andalucía (Jaén está en `bulletins.py`).

Excluidos: Málaga (Cloudflare pide verificación a todo visitante automático), Huelva (su robots.txt
veta todo el servidor del boletín) y Almería (su web cambia los identificadores en cada sesión: frágil).
"""
from __future__ import annotations

import datetime as dt
import re
from typing import ClassVar

from .bulletins import (
    SPANISH_MONTHS,
    Bulletin,
    DailySummary,
    Notice,
    dated,
    get,
    html_text,
    issuer_header,
    pause,
    pdf_pages,
    pdf_text,
    promising,
    unique,
)

# títulos que hablan de alquilar viviendas pero no las ofrecen: solares cedidos para construirlas,
# convenios, el resultado de un concurso ya resuelto y las plazas de empleo (de la «Empresa de Vivienda»)
NOT_AN_OFFER_RE = re.compile(r"\bcesi[oó]n\b|construcci[oó]n de|\bconvenio\b|publica la adjudicaci|"
                             r"\bempleo\b|\bpuesto\b|contrataci[oó]n (laboral|temporal)", re.I)


def titled(title: str, entity: str) -> str:
    """«Título (Entidad)»: se recorta el título, no la entidad, que es de donde sale el municipio."""
    return f"{' '.join(title.split())[:250]} ({' '.join(entity.split())})"


class Offers(Bulletin):
    """Filtro de títulos más estricto: estos buscadores devuelven mucho texto que solo menciona viviendas."""
    def wanted(self, notice):
        return promising(notice) and not NOT_AN_OFFER_RE.search(notice.title)


class Granada(DailySummary):
    """Mismo programa que Huesca y León: sumario XML de cada día laborable."""
    province, name = "18", "BOP de Granada"
    base = "https://bop.dipgra.es"
    host_aliases = ("https://bop-admin.dipgra.es",)


class Sevilla(DailySummary):
    """Mismo programa que Huesca y León (su buscador de anuncios lleva reCAPTCHA: no se usa)."""
    province, name = "41", "BOP de Sevilla"
    base = "https://bopsevilla.dipusevilla.es"
    host_aliases = ("https://admbop.dipusevilla.es",)



class Cordoba(Offers):
    """Buscador GET por texto completo y fechas (sección Administración Local); un PDF por anuncio.

    Busca por relevancia, así que se piden palabras sueltas y se filtra después por el título. No se ha
    encontrado cómo pedir la página 2 del listado: si una búsqueda trae más de `page_size` anuncios,
    se parte el intervalo de fechas en dos y se repite."""
    province, name = "14", "BOP de Córdoba"
    base = "https://bop.dipucordoba.es"
    words = ("arrendamiento", "alquiler", "vivienda")
    page_size = 100           # el máximo que admite el buscador
    row_re = re.compile(r'<li class="announcement[^"]*"><h3>(.*?)</h3><p>(.*?)</p>.*?'
                        r'href="(/visor-pdf/(\d\d)-(\d\d)-(\d{4})/(BOP-[A-Z]-\d{4}-\d+)\.pdf)"', re.S)
    total_re = re.compile(r'totalItems="(\d+)"')

    def _search(self, session, word: str, since: dt.date, until: dt.date) -> list[Notice]:
        html = get(session, self.base + "/buscar", params={
            "buscar": 1, "tipo": 1, "texto": word, "ordenarPor": 2, "porPagina": self.page_size, "seccion": 5,
            "fechaIni": since.isoformat(), "fechaFin": until.isoformat()}).text
        pause()
        total = self.total_re.search(html)
        if total and int(total.group(1)) > self.page_size and since < until:
            middle = since + (until - since) // 2
            return (self._search(session, word, since, middle)
                    + self._search(session, word, middle + dt.timedelta(days=1), until))
        notices = []
        for entity, title, pdf, day, month, year, ident in self.row_re.findall(html):
            entity, title = html_text(entity), html_text(title)
            notices.append(Notice(key=f"{self.key_prefix}{ident}", url=self.base + pdf,
                                  published=dt.date(int(year), int(month), int(day)),
                                  title=titled(title, entity)))
        return notices

    def find(self, session, since, until):
        notices = []
        for word in self.words:
            notices += self._search(session, word, since, until)
        return unique(notices)

    def text(self, session, notice):
        data = get(session, notice.url).content
        pause()
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{pdf_text(data)}", notice.published)


class Cadiz(Offers):
    """El buscador busca en el sumario y devuelve boletines (no anuncios); su listado se pagina por GET.
    De cada boletín encontrado se lee el sumario (número, entidad, título y página de cada anuncio).
    El texto está en el PDF del boletín entero: cada anuncio acaba en «Nº 192.468», su número."""
    province, name = "11", "BOP de Cádiz"
    base = "https://www.bopcadiz.es"
    list_url = base + "/system/modules/es.dipucadiz.listas/elements/list-inner.jsp"
    list_params: ClassVar[dict[str, str]] = {"tipo_": "BOP_F:d67ba416-aec8-11e9-9ac3-286ed488c708", "ruta_": "/sites/default/.content/BOP_F/",
                   "incluirFiltros_": "true", "categoria_": "", "num_elements_": "15", "num_columns_": "1",
                   "listConfig": "/.content/Lista_L/Lista_L_00001.html", "usepagination": "true",
                   "ratio": "r-box-21_9", "reloaded": "", "sortModifier": "desc"}
    words = ("vivienda", "alquiler", "arrendamiento")    # una palabra por búsqueda: con dos no encuentra nada
    max_pages = 10
    bulletin_re = re.compile(r"href='(/boletin/Boletin-numero-\d+-del-ano-\d{4})'.*?"
                             r'<span class="dayAndMonth">(\d{1,2})(?:&#160;|\s)+(\w+)</span>\s*'
                             r'<span class="dayOfTheWeek">(\d{4})</span>', re.S)
    item_re = re.compile(r'<p><a href="([^"#]+\.pdf)#page=(\d+)"[^>]*><strong>\s*([\d.]+)\.-\s*(.*?)</strong>'
                         r"(.*?)</a></p>", re.S)
    # al final de su línea, sola o tras la firma («Firmado.      Nº 309.388»)
    mark_re = re.compile(r"(?:^|\s{2,})Nº\s*(\d{1,3}(?:\.\d{3})*)[ \t]*$", re.M)
    running_re = re.compile(r"^(Página \d+|.*B\.O\.P\. DE CADIZ NUM\..*|_{5,})\s*$", re.M)

    def __init__(self) -> None:
        self._pdf: tuple[str, bytes] = ("", b"")     # último PDF descargado: varios anuncios del mismo boletín

    def _bulletins(self, session, word: str, year: int, since: dt.date, until: dt.date) -> dict[str, dt.date]:
        found: dict[str, dt.date] = {}
        for page in range(1, self.max_pages + 1):
            html = get(session, self.list_url,
                       params={**self.list_params, "page": page, "texto": word, "anno": year}).text
            pause()
            rows = []
            for path, day, month, row_year in self.bulletin_re.findall(html):
                if month.lower() in SPANISH_MONTHS:
                    rows.append((path, dt.date(int(row_year), SPANISH_MONTHS.index(month.lower()) + 1, int(day))))
            found |= {path: published for path, published in rows if since <= published <= until}
            if len(rows) < int(self.list_params["num_elements_"]) or min(p for _, p in rows) < since:
                break
        return found

    def find(self, session, since, until):
        bulletins: dict[str, dt.date] = {}
        for year in range(since.year, until.year + 1):
            for word in self.words:
                bulletins |= self._bulletins(session, word, year, since, until)
        notices = []
        for path, published in sorted(bulletins.items(), key=lambda item: item[1], reverse=True):
            html = get(session, self.base + path).text
            pause()
            for pdf, page, number, entity, title in self.item_re.findall(html):
                entity = html_text(entity).rstrip(" .")
                notices.append(Notice(key=f"{self.key_prefix}{published.year}-{number.replace('.', '')}",
                                      url=f"{self.base}{pdf}#page={page}", published=published,
                                      document_url=self.base + pdf,
                                      title=titled(html_text(title).rstrip(" ."), entity)))
        return unique(notices)

    def _pdf_bytes(self, session, url: str) -> bytes:
        if self._pdf[0] != url:
            self._pdf = (url, get(session, url).content)
            pause()
        return self._pdf[1]

    def text(self, session, notice):
        # #page= cuenta desde 1 salvo el primer anuncio (#page=0): se lee también la página anterior
        page = int(notice.url.rsplit("#page=", 1)[1])
        number = notice.key.rsplit("-", 1)[1]
        text = pdf_pages(self._pdf_bytes(session, notice.document_url), page - 1, page + 3)
        text = self.running_re.sub("", text.replace("\t", " "))
        marks = list(self.mark_re.finditer(text))
        mine = next((i for i, m in enumerate(marks) if m.group(1).replace(".", "") == number), None)
        if mine is not None:
            start = marks[mine - 1].end() if mine > 0 else 0
            text = text[start:marks[mine].start()]
        text = "\n".join(line for line in text.splitlines() if line.strip())
        entity = notice.title.rsplit("(", 1)[-1].rstrip(")")
        return dated(f"{issuer_header(entity)}\n{text}", notice.published)


BULLETINS = (Granada(), Sevilla(), Cordoba(), Cadiz())
