"""Fuentes que se revisan cada semana para encontrar oportunidades nuevas.

- Base de Datos Nacional de Subvenciones (BDNS, infosubvenciones.es): convocatorias para
  personas físicas sobre vivienda, despoblación y nuevos pobladores, de cualquier administración.
- Boletín Oficial de la Provincia de Soria: licitaciones de alquiler de vivienda municipal (el
  canal donde de verdad se ofrecen las casas de los pueblos). El texto sale del PDF de cada anuncio.

Todo lo que se detecta así se publica marcado como «detectado automáticamente»: el texto se
resume con reglas y hay que confirmarlo en la fuente.
"""
from __future__ import annotations

import datetime as dt
import io
import logging
import re
import time
from dataclasses import dataclass, field

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..parse import norm
from . import territory
from .contact import EMAIL_RE, PHONE_RE, normalize_phone
from .models import Program, utcnow

log = logging.getLogger("renthome.opportunities")
USER_AGENT = "RentHome/2.0 (buscador privado de vivienda; revisión semanal de convocatorias públicas)"
TIMEOUT = 30
PAUSE_SECONDS = 0.3          # la BDNS admite 10 peticiones por segundo; vamos muy por debajo
LOOKBACK_DAYS = 21
FIRST_LOOKBACK_DAYS = 180
MAX_BOP_NOTICES = 60
RECENT_NOTICE_DAYS = 20      # anuncio sin plazo claro: se da por abierto si es de hace menos de esto

BDNS_API = "https://www.infosubvenciones.es/bdnstrans/api"
BDNS_PUBLIC = "https://www.infosubvenciones.es/bdnstrans/GE/es/convocatorias/{num}"
BDNS_KEYWORDS = ("despoblación", "reto demográfico", "nuevos pobladores", "vivienda rural", "medio rural vivienda",
                 "vivienda municipal", "repoblación vivienda", "jóvenes vivienda municipios")
# para quedarse con lo que sirve a quien se muda: vivienda, empadronarse, instalarse…
BDNS_RELEVANT = re.compile(r"viviend|alquiler|arrend|empadron|nuevos? poblador|asentamiento|fijaci[oó]n de (la )?poblaci|"
                           r"traslad|residencia habitual|natalidad|nacimiento", re.I)
BDNS_EXCLUDE = re.compile(r"ganad|forestal|incendi|\bcaza\b|navide|festej|deport|cultural|turism|asociaci[oó]n|"
                          r"empresa|comercio|agrari|apicult|veh[ií]culo|transporte escolar|becas?\b|universidad|"
                          r"premio|ayuntamientos? de la provincia|entidades locales", re.I)

# NUTS-3 → provincia INE (las regiones de la BDNS vienen como «ES417 - Soria»)
NUTS3_PROVINCE = {
    "ES111": "15", "ES112": "27", "ES113": "32", "ES114": "36", "ES120": "33", "ES130": "39", "ES211": "01",
    "ES212": "20", "ES213": "48", "ES220": "31", "ES230": "26", "ES241": "22", "ES242": "44", "ES243": "50",
    "ES300": "28", "ES411": "05", "ES412": "09", "ES413": "24", "ES414": "34", "ES415": "37", "ES416": "40",
    "ES417": "42", "ES418": "47", "ES419": "49", "ES421": "02", "ES422": "13", "ES423": "16", "ES424": "19",
    "ES425": "45", "ES431": "06", "ES432": "10", "ES511": "08", "ES512": "17", "ES513": "25", "ES514": "43",
    "ES521": "03", "ES522": "12", "ES523": "46", "ES531": "07", "ES532": "07", "ES533": "07", "ES611": "04",
    "ES612": "11", "ES613": "14", "ES614": "18", "ES615": "21", "ES616": "23", "ES617": "29", "ES618": "41",
    "ES620": "30", "ES630": "51", "ES640": "52", "ES703": "38", "ES704": "35", "ES705": "35", "ES706": "38",
    "ES707": "38", "ES708": "35", "ES709": "38",
}
NUTS2_REGION = {
    "ES11": "galicia", "ES12": "asturias", "ES13": "cantabria", "ES21": "pais_vasco", "ES22": "navarra",
    "ES23": "rioja", "ES24": "aragon", "ES30": "madrid", "ES41": "castilla_leon", "ES42": "castilla_mancha",
    "ES43": "extremadura", "ES51": "cataluna", "ES52": "valencia", "ES53": "baleares", "ES61": "andalucia",
    "ES62": "murcia", "ES63": "ceuta", "ES64": "melilla", "ES70": "canarias",
}

BOP_SORIA_SEARCH = "https://bop.dipsoria.es/index.php/mod.boloficial/mem.buscadorbop/relmenu.149"
BOP_SORIA_BASE = "https://bop.dipsoria.es"
BOP_SORIA_WORDS = ("arrendamiento vivienda", "alquiler vivienda municipal", "vivienda municipal")
MONTHS = {m: i for i, m in enumerate(("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                                      "septiembre", "octubre", "noviembre", "diciembre"), start=1)}


@dataclass
class RefreshResult:
    added: int = 0
    updated: int = 0
    errors: list[str] = field(default_factory=list)

    def merge(self, other: "RefreshResult") -> None:
        self.added += other.added
        self.updated += other.updated
        self.errors += other.errors


def _session() -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Accept": "application/json, text/html;q=0.9, */*;q=0.5"})
    return session


def _upsert(db: Session, key: str, values: dict) -> str:
    """Crea o actualiza (si el administrador no la ha revisado). Devuelve "added", "updated" o ""."""
    program = db.scalar(select(Program).where(Program.key == key))
    if program is not None and (program.reviewed or program.status == "descartado"):
        return ""
    created = program is None
    if created:
        program = Program(key=key)
        db.add(program)
    for name, value in values.items():
        setattr(program, name, value)
    program.updated_at = utcnow()
    return "added" if created else "updated"


# ---------- BDNS ----------

def _parse_date(value: str | None) -> dt.date | None:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(value[:10])
    except ValueError:
        return None


def _bdns_territory(detail: dict) -> tuple[str, str, str]:
    """(comunidad, provincia, municipio) a partir de las regiones y el órgano convocante."""
    provinces, regions = set(), set()
    for region in detail.get("regiones") or []:
        code = str(region.get("descripcion") or "").split(" ", 1)[0].strip()
        if code in NUTS3_PROVINCE:
            provinces.add(NUTS3_PROVINCE[code])
        if code[:4] in NUTS2_REGION:
            regions.add(NUTS2_REGION[code[:4]])
    province = next(iter(provinces)) if len(provinces) == 1 else ""
    region = territory.PROVINCES[province][2] if province else (next(iter(regions)) if len(regions) == 1 else "")
    organ = detail.get("organo") or {}
    municipality = ""
    level2 = str(organ.get("nivel2") or "")
    if organ.get("nivel1") == "LOCAL" and "DIPUTACI" not in level2.upper() and province:
        town = territory.resolve(territory.display_name(level2.title())) if level2 else None
        if town is not None and town.province == province:
            municipality = town.code
    return region, province, municipality


def _bdns_level(detail: dict, municipality: str) -> str:
    organ = detail.get("organo") or {}
    level1, level2 = str(organ.get("nivel1") or ""), str(organ.get("nivel2") or "").upper()
    if level1 == "LOCAL":
        if municipality:
            return "municipal"
        if "COMARCA" in level2 or "MANCOMUNIDAD" in level2:
            return "comarcal"
        return "provincial"
    return {"AUTONOMICA": "autonomico", "ESTADO": "estatal"}.get(level1, "autonomico")


def bdns_program(detail: dict, today: dt.date) -> tuple[str, dict] | None:
    """Convierte el detalle de una convocatoria en (clave, valores), o None si no interesa."""
    text = f"{detail.get('descripcion') or ''} {detail.get('descripcionFinalidad') or ''}"
    beneficiaries = " ".join(str(b.get("descripcion") or "") for b in detail.get("tiposBeneficiarios") or [])
    # «personas físicas que NO desarrollan actividad económica» = particulares (no empresas ni autónomos)
    if not re.search(r"PERSONAS F[IÍ]SICAS QUE NO DESARROLLAN", beneficiaries.upper()):
        return None
    if not BDNS_RELEVANT.search(text) or BDNS_EXCLUDE.search(str(detail.get("descripcion") or "")):
        return None
    number = str(detail.get("codigoBDNS") or "").strip()
    if not number:
        return None
    region, province, municipality = _bdns_territory(detail)
    end = _parse_date(detail.get("fechaFinSolicitud"))
    if detail.get("abierto") or (end and end >= today):
        status = "abierto"
    elif end and end < today:
        status = "cerrado"
    else:
        status = "no_verificado"
    budget = detail.get("presupuestoTotal")
    plazo = " ".join(dict.fromkeys(" ".join(str(detail.get(k) or "").split())
                                   for k in ("textInicio", "textFin") if detail.get(k)))
    housing_words = re.search(r"viviend|alquiler|arrend|rehabilit", text, re.I)
    organ = detail.get("organo") or {}
    promoter = str(organ.get("nivel3") or organ.get("nivel2") or "").title()
    values = {
        "name": " ".join(str(detail.get("descripcion") or "").split())[:300],
        "kind": "ayuda_vivienda" if housing_words else "ayuda_traslado",
        "level": _bdns_level(detail, municipality),
        "region": region, "province": province, "municipality": municipality, "promoter": promoter[:200],
        "summary": ("Convocatoria publicada en la Base de Datos Nacional de Subvenciones para personas físicas. "
                    f"Finalidad: {detail.get('descripcionFinalidad') or 'sin indicar'}."),
        "requirements": f"Beneficiarios: {beneficiaries.strip().lower()}." + (f" Plazo: {plazo[:300]}" if plazo else ""),
        "aid": f"Presupuesto total de la convocatoria: {budget:,.0f} €".replace(",", ".") if budget else "",
        "housing": "", "employment": "", "max_age": None, "needs_children": False, "max_population": None,
        "newcomer_ok": "unknown", "status": status, "opens": _parse_date(detail.get("fechaInicioSolicitud")),
        "deadline": end, "url": BDNS_PUBLIC.format(num=number),
        "contact_url": str(detail.get("sedeElectronica") or detail.get("urlBasesReguladoras") or "")[:500],
        "contact_email": "", "contact_phone": "",
        "source": f"BDNS {number}, registrada el {detail.get('fechaRecepcion') or '?'}",
        "origin": "bdns", "verified_at": today,
    }
    return f"bdns:{number}", values


def refresh_bdns(db: Session, session: requests.Session, today: dt.date, lookback_days: int | None = None) -> RefreshResult:
    result = RefreshResult()
    if lookback_days is None:  # la primera vez se mira medio año atrás
        first = db.scalar(select(Program.id).where(Program.origin == "bdns").limit(1)) is None
        lookback_days = FIRST_LOOKBACK_DAYS if first else LOOKBACK_DAYS
    since = (today - dt.timedelta(days=lookback_days)).strftime("%d/%m/%Y")
    until = today.strftime("%d/%m/%Y")
    seen: set[str] = set()
    for word in BDNS_KEYWORDS:
        try:
            response = session.get(f"{BDNS_API}/convocatorias/busqueda", timeout=TIMEOUT, params={
                "vpd": "GE", "descripcion": word, "fechaDesde": since, "fechaHasta": until, "page": 0, "pageSize": 50})
            response.raise_for_status()
            rows = response.json().get("content") or []
        except (requests.RequestException, ValueError) as exc:
            result.errors.append(f"BDNS «{word}»: {exc.__class__.__name__}")
            continue
        time.sleep(PAUSE_SECONDS)
        for row in rows:
            number = str(row.get("numeroConvocatoria") or "")
            if not number or number in seen:
                continue
            seen.add(number)
            if not BDNS_RELEVANT.search(str(row.get("descripcion") or "")):
                continue   # se ahorra pedir el detalle de lo que no habla de vivienda ni de instalarse
            try:
                detail = session.get(f"{BDNS_API}/convocatorias", params={"numConv": number, "vpd": "GE"},
                                     timeout=TIMEOUT)
                detail.raise_for_status()
                parsed = bdns_program(detail.json(), today)
            except (requests.RequestException, ValueError) as exc:
                result.errors.append(f"BDNS {number}: {exc.__class__.__name__}")
                continue
            finally:
                time.sleep(PAUSE_SECONDS)
            if parsed is None:
                continue
            outcome = _upsert(db, *parsed)
            result.added += outcome == "added"
            result.updated += outcome == "updated"
    return result


# ---------- BOP de Soria ----------

def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader  # import tardío: solo lo usa esta fuente
    reader = PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() or "" for page in reader.pages[:6])


def _spanish_date(text: str) -> dt.date | None:
    match = re.search(r"(\d{1,2}) de (" + "|".join(MONTHS) + r") de (\d{4})", text, re.I)
    if not match:
        return None
    try:
        return dt.date(int(match.group(3)), MONTHS[match.group(2).lower()], int(match.group(1)))
    except ValueError:
        return None


def add_business_days(start: dt.date, days: int) -> dt.date:
    current, left = start, days
    while left > 0:
        current += dt.timedelta(days=1)
        if current.weekday() < 5:
            left -= 1
    return current


def _bop_town(text: str, province: str) -> territory.Municipality | None:
    """El municipio es la línea en mayúsculas que encabeza el anuncio (tras la cabecera del boletín)."""
    for line in text.splitlines()[:15]:
        line = line.strip()
        letters = re.sub(r"[^A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", "", line)
        if len(letters) < 3 or not line.isupper() or line.startswith("BOP") or "BOLET" in line:
            continue
        town = territory.detect([line], {province})
        if town is not None:
            return town
    # sin cabecera reconocible: se busca en el cuerpo, quitando las menciones al propio boletín
    body = re.sub(r"(Bolet[ií]n Oficial de la )?Provincia de \w+|Diputaci[oó]n Provincial de \w+", " ", text[:2000])
    return territory.detect([body], {province})


def bop_program(text: str, url: str, published: dt.date | None, today: dt.date,
                province: str = "42") -> dict | None:
    """Resume un anuncio de alquiler de vivienda municipal. None si no es de vivienda."""
    flat = " ".join(text.split())
    low = norm(flat)
    if not re.search(r"(arrendamiento|alquiler|arrendar) de (una |la |las |dos |tres )?viviendas?|"
                     r"viviendas? (de titularidad |de propiedad )?municipal", low):
        return None
    head = norm(" ".join(text.splitlines()[:12]))
    if re.search(r"diputacion|administracion del estado|ministerio|junta de|comunidad autonoma|confederacion", head):
        return None   # solo anuncios de ayuntamientos
    if re.search(r"\b(enajenacion|venta de (la )?vivienda|subasta)\b", low) and "arrend" not in low:
        return None
    header = flat[:600]
    town = _bop_town(text, province)
    published = published or _spanish_date(header)
    deadline, approx = None, False
    hasta = re.search(r"hasta (?:las [\d:.h ]+ del |el (?:día )?)?(\d{1,2} de \w+ de \d{4})", flat, re.I)
    if hasta:
        deadline = _spanish_date(hasta.group(1))
    else:
        term = re.search(r"plazo de (\w+|\d+) d[ií]as (h[aá]biles|naturales)", flat, re.I)
        words = {"diez": 10, "quince": 15, "veinte": 20, "treinta": 30, "cinco": 5, "siete": 7}
        if term and published:
            amount = int(term.group(1)) if term.group(1).isdigit() else words.get(term.group(1).lower())
            if amount:
                approx = True
                deadline = (add_business_days(published, amount) if term.group(2).lower().startswith("h")
                            else published + dt.timedelta(days=amount))
    rent = None
    money = re.search(r"(\d[\d.]*(?:,\d+)?)\s*(?:€|euros)\s*(?:\(?\s*(?:IVA [^)]*)?\)?\s*)?(anuales|al año|mensuales|al mes|/mes)",
                      flat, re.I)
    if money:
        amount = float(money.group(1).replace(".", "").replace(",", "."))
        monthly = amount / 12 if money.group(2).lower().startswith(("anual", "al a")) else amount
        rent = round(monthly)
    emails = [e for e in EMAIL_RE.findall(flat) if "bop" not in e.lower()]
    phone = next((p for p in (normalize_phone("".join(m.groups())) for m in PHONE_RE.finditer(flat)) if p), "")
    newcomer = "unknown"
    if re.search(r"empadronad[oa]s?[^.]{0,80}(antig[uü]edad|desde hace|con anterioridad|al menos|m[ií]nimo de)", flat, re.I):
        newcomer = "no"
    elif re.search(r"(otra comunidad|procedentes? de fuera|nuevos? pobladores|no empadronad)", flat, re.I):
        newcomer = "yes"
    children = bool(re.search(r"hijos? menores|menores a cargo|familias con hijos|escolariza", flat, re.I))
    with_job = bool(re.search(r"\b(bar|restaurante|tienda|comercio|centro social)\b", low))
    name_town = town.name if town else "un municipio de Soria"
    if deadline is not None:
        status = "abierto" if deadline >= today else "cerrado"
    elif published is not None and (today - published).days <= RECENT_NOTICE_DAYS:
        status = "abierto"
    else:
        status = "no_verificado"
    parts = [f"El Ayuntamiento de {name_town} licita el alquiler de vivienda municipal."]
    if rent:
        parts.append(f"Renta de salida: unos {rent} €/mes.")
    if deadline:
        parts.append(f"Plazo {'aproximado ' if approx else ''}hasta el {deadline:%d/%m/%Y}.")
    if with_job:
        parts.append("El anuncio menciona también un negocio (bar, tienda…) del municipio.")
    return {
        "name": f"Alquiler de vivienda municipal en {name_town}",
        "kind": "vivienda_municipal", "level": "municipal",
        "region": territory.PROVINCES[province][2], "province": province,
        "municipality": town.code if town else "", "promoter": f"Ayuntamiento de {name_town}" if town else "",
        "summary": " ".join(parts),
        "requirements": "Ver bases en el anuncio. " + ("Prioriza familias con hijos. " if children else "")
                        + ("Pide empadronamiento previo." if newcomer == "no" else ""),
        "aid": f"{rent} €/mes (renta de salida)" if rent else "", "housing": "Vivienda municipal en alquiler",
        "employment": "Puede incluir la gestión de un negocio municipal" if with_job else "",
        "max_age": None, "needs_children": children, "max_population": None, "newcomer_ok": newcomer,
        "status": status, "opens": published, "deadline": deadline, "url": url, "contact_url": "",
        "contact_email": emails[0][:254] if emails else "", "contact_phone": phone,
        "source": f"BOP de Soria{', ' + published.strftime('%d/%m/%Y') if published else ''}",
        "origin": "bop", "verified_at": today,
    }


def refresh_bop_soria(db: Session, session: requests.Session, today: dt.date,
                      lookback_days: int | None = None) -> RefreshResult:
    result = RefreshResult()
    if lookback_days is None:
        first = db.scalar(select(Program.id).where(Program.origin == "bop").limit(1)) is None
        lookback_days = FIRST_LOOKBACK_DAYS if first else LOOKBACK_DAYS + 9
    since = (today - dt.timedelta(days=lookback_days)).strftime("%d/%m/%Y")
    details: list[str] = []
    for word in BOP_SORIA_WORDS:
        try:
            response = session.post(BOP_SORIA_SEARCH, timeout=TIMEOUT, data={
                "fecha_desde": since, "fecha_hasta": today.strftime("%d/%m/%Y"), "palabra": word})
            response.raise_for_status()
        except requests.RequestException as exc:
            result.errors.append(f"BOP Soria «{word}»: {exc.__class__.__name__}")
            continue
        for path in re.findall(r'href="(/index\.php/mod\.boloficial/mem\.detalle/id\.\d+[^"]*)"', response.text):
            if path not in details:
                details.append(path)
        time.sleep(PAUSE_SECONDS)
    known = set(db.scalars(select(Program.key).where(Program.origin == "bop")))
    for path in details[:MAX_BOP_NOTICES]:
        try:
            page = session.get(BOP_SORIA_BASE + path, timeout=TIMEOUT)
            page.raise_for_status()
            pdf = re.search(r'href="(https?://bop\.dipsoria\.es/index\.php/mod\.documentos/mem\.descargar/'
                            r'fichero\.documentos_(\d+)_[^"]+)"', page.text)
            if not pdf:
                continue
            key = f"bop42:{pdf.group(2)}"
            if key in known:
                continue
            document = session.get(pdf.group(1).replace("http://", "https://"), timeout=TIMEOUT)
            document.raise_for_status()
            text = pdf_text(document.content)
        except Exception as exc:  # red, PDF dañado…: se sigue con el resto
            result.errors.append(f"BOP Soria {path[-40:]}: {exc.__class__.__name__}")
            continue
        finally:
            time.sleep(PAUSE_SECONDS)
        values = bop_program(text, BOP_SORIA_BASE + path, None, today)
        if values is None:
            continue
        outcome = _upsert(db, key, values)
        result.added += outcome == "added"
        result.updated += outcome == "updated"
    return result


def refresh_all(db: Session, today: dt.date | None = None,
                session: requests.Session | None = None) -> RefreshResult:
    """Revisa todas las fuentes. Cada una se guarda por separado: si una falla, las demás cuentan."""
    today = today or dt.date.today()
    session = session or _session()
    total = RefreshResult()
    for name, refresh in (("BDNS", refresh_bdns), ("BOP Soria", refresh_bop_soria)):
        try:
            part = refresh(db, session, today)
            db.commit()
        except Exception as exc:
            db.rollback()
            log.exception("Fallo revisando %s", name)
            part = RefreshResult(errors=[f"{name}: {exc.__class__.__name__}"])
        log.info("Oportunidades %s: %d nuevas, %d actualizadas, %d avisos", name, part.added, part.updated,
                 len(part.errors))
        total.merge(part)
    return total
