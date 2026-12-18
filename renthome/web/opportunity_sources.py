"""Fuentes que se revisan cada semana para encontrar oportunidades nuevas.

- Base de Datos Nacional de Subvenciones (BDNS, infosubvenciones.es): convocatorias para
  personas físicas sobre vivienda, despoblación y nuevos pobladores, de cualquier administración.
- Boletines oficiales de provincia (ver `bulletins.py`): licitaciones de alquiler de vivienda
  municipal, el canal donde de verdad se ofrecen las casas de los pueblos.

Todo lo que se detecta así se publica marcado como «detectado automáticamente»: el texto se
resume con reglas y hay que confirmarlo en la fuente.
"""
from __future__ import annotations

import datetime as dt
import logging
import re
import time
from dataclasses import dataclass, field

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..parse import norm
from . import territory
from .bulletin_registry import BULLETINS
from .bulletins import Bulletin, Notice, pdf_text, promising  # noqa: F401  (pdf_text: compatibilidad)
from .contact import EMAIL_RE, PHONE_RE, normalize_phone
from .models import AppState, Program, utcnow

log = logging.getLogger("renthome.opportunities")
# solo ASCII: una cabecera con tildes viaja en latin-1 y algunas webs la rechazan o la leen mal
USER_AGENT = "RentHome/2.0 (buscador privado de vivienda; revision semanal de convocatorias publicas)"
TIMEOUT = 30
PAUSE_SECONDS = 0.3          # la BDNS admite 10 peticiones por segundo; vamos muy por debajo
LOOKBACK_DAYS = 21
FIRST_LOOKBACK_DAYS = 180
MAX_BOP_NOTICES = 60         # anuncios descargados por boletín y semana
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

MONTHS = {m: i for i, m in enumerate(("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
                                      "septiembre", "octubre", "noviembre", "diciembre"), start=1)}
MONTHS |= {m: i for i, m in enumerate(("xaneiro", "febreiro", "marzo", "abril", "maio", "xuño", "xullo", "agosto",
                                       "setembro", "outubro", "novembro", "decembro"), start=1)}
DATE_RE = re.compile(r"(\d{1,2}) de (" + "|".join(MONTHS) + r") de (\d{4})", re.I)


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


# ---------- boletines de provincia ----------

def _spanish_date(text: str) -> dt.date | None:
    """Primera fecha «5 de diciembre de 2026» (o en gallego, «5 de decembro de 2026») del texto."""
    match = DATE_RE.search(text)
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


def _exact_town(name: str, province: str) -> territory.Municipality | None:
    """Municipio de la provincia con ese nombre exacto: «AYUNTAMIENTO DE PORTO» no es ambiguo
    aunque «porto» suelto sí lo sea para el detector."""
    wanted = norm(name)
    return next((m for m in territory.municipalities().values() if m.province == province and norm(m.name) == wanted), None)


def _bop_town(text: str, province: str) -> territory.Municipality | None:
    """El municipio es la línea en mayúsculas que encabeza el anuncio (tras la cabecera del boletín)."""
    for line in text.splitlines()[:15]:
        line = line.strip()
        letters = re.sub(r"[^A-Za-zÁÉÍÓÚÜÑáéíóúüñ]", "", line)
        if len(letters) < 3 or not line.isupper() or line.startswith("BOP") or "BOLET" in line:
            continue
        issuer = re.match(r"(?:AYUNTAMIENTO|CONCELLO|AJUNTAMENT) (?:D[EO]L?\s+|D['’]\s*)(.+)$", line)
        town = _exact_town(issuer.group(1), province) if issuer else None
        # «JUNTA VECINAL DE CIGUERA (León)»: el paréntesis es la provincia, no el municipio
        town = town or territory.detect([re.sub(r"\([^)]{0,40}\)", " ", line)], {province})
        if town is not None:
            return town
    # sin cabecera reconocible: se busca en el cuerpo, quitando las menciones al propio boletín
    body = re.sub(r"(Bolet[ií]n Oficial de la )?Provincia de \w+|Diputaci[oó]n Provincial de \w+|"
                  r"Deputaci[oó]n Provincial de \w+|Principado de Asturias|\([^)]{0,40}\)", " ", text[:2000])
    # «Cillamayor, Palencia»: tras una coma, el nombre de la provincia no es el municipio
    body = re.sub(rf",\s*{re.escape(territory.PROVINCES[province][1])}\b", " ", body)
    return territory.detect([body], {province})


# castellano y gallego: «arrendamiento de vivienda», «aluguer de vivenda», «vivienda municipal»…
HOUSING_RE = re.compile(r"(arrendamiento|alquiler|arrendar|arrendamento|aluguer|alugamento|alugueiro) (social )?d[eao] "
                        r"(\S+ ){0,3}vivi?endas?|vivi?endas? (de titularidad |de propiedade? )?municipal|"
                        # «adjudicación en régimen de alquiler sin muebles de dos viviendas de carácter social»
                        r"en regimen de (alquiler|arrendamiento)[^.]{0,60}?\bvivi?endas?|"
                        r"adjudicacion de (las |\S+ )?viviendas (sociales|municipales|de proteccion)|"
                        r"vivi?endas? (de promocion publica |sociales? |protexidas? |protegidas? )?en regimen de "
                        r"(arrendamiento|alquiler|arrendamento|aluguer)|"
                        # catalán/valenciano: «arrendament d'un habitatge», «lloguer de vivendes», «habitatge municipal»
                        r"(arrendament|lloguer) (social |assequible |jove )?(d'|de |del |dels )(\S+ ){0,2}"
                        r"(habitatges?|vivendes?|pisos)\b|"
                        r"(habitatges?|vivendes?) (dotacionals? )?(de titularitat |de propietat )?municipals?|"
                        r"(habitatges?|vivendes?) (de lloguer|en regim de (lloguer|arrendament))|"
                        # «adjudicació, en règim de lloguer assequible, d'un habitatge», «20 habitatges amb protecció
                        # oficial en règim de lloguer», «pisos en règim de lloguer»
                        r"en regim de (lloguer|arrendament)[^.]{0,60}?\b(habitatges?|vivendes?|pisos)\b|"
                        r"\b(habitatges?|vivendes?|pisos)\b[^.]{0,60}?en regim de (lloguer|arrendament)|"
                        # ficha del inmueble en un concurso de arrendamiento («Clase: VIVIENDA … Uso: VIVIENDA»)
                        r"\b(clase|uso|destino)\s*:?\s*(de |a )?vivienda\b")
OTHER_BODY_RE = re.compile(r"diputacion|deputacion|administracion del estado|ministerio|junta de|xunta de|"
                           r"comunidad autonoma|confederacion|consejeria|conselleria")
UNTIL_RE = re.compile(r"\b(?:hasta|ata) (?:las [\d:.h ]+ del |el (?:día )?|o (?:día )?)?(\d{1,2} de \w+ de \d{4})", re.I)
# «plazo: durante 15 días naturales», «el plazo para presentar ofertas será de quince (15) días hábiles»
TERM_RE = re.compile(r"(?:plazo|prazo)\b[^.]{0,70}?\b(\w+|\d+)(?: \(\d+\))? d[ií]as (h[aá]biles|naturais|naturales)", re.I)
MONTH_TERM_RE = re.compile(r"(?:plazo|prazo) (?:de |d')?(d?un|dous|dos|tres|\d+) mes(?:es)?\b", re.I)
MONTH_WORDS = {"un": 1, "dun": 1, "dos": 2, "dous": 2, "tres": 3}
TERM_WORDS = {"cinco": 5, "siete": 7, "sete": 7, "diez": 10, "dez": 10, "quince": 15, "veinte": 20, "vinte": 20,
              "treinta": 30, "trinta": 30}
# anuncios normativos (ordenanzas, reglamentos) frente a convocatorias para pedir una vivienda
REGULATION_RE = re.compile(r"\b(ordenanza|ordenanca|reglamento|reglament|regulamento|aprobacion (inicial|definitiva)|"
                           r"aprovacio (inicial|definitiva)|exposicion publica)\b")
CALL_RE = re.compile(r"\b(licitacion|seleccion|convocatoria|adjudicacion|solicitudes|proposiciones|ofertas|"
                     r"propostas|licitacio|seleccio|adjudicacio|proposicions|subhasta)\b")
RENT_RE = re.compile(r"(\d[\d.]*(?:,\d+)?)\s*(?:€|euros)\s*(?:\(?\s*(?:IVA [^)]*)?\)?\s*)?"
                     r"(anuales|anuais|al año|ao ano|mensuales|mensuais|al mes|ao mes|/mes)", re.I)


def _add_months(day: dt.date, months: int) -> dt.date:
    """«Plazo de un mes» desde el 8 de septiembre: hasta el 8 de octubre (o el último día de ese mes)."""
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    last = (dt.date(year + month // 12, month % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(year, month, min(day.day, last))


def _deadline(flat: str, published: dt.date | None) -> tuple[dt.date | None, bool]:
    """(fecha límite, aproximada). Una fecha explícita manda; si no, «plazo de N días» desde la publicación."""
    until = UNTIL_RE.search(flat)
    if until:
        return _spanish_date(until.group(1)), False
    months = MONTH_TERM_RE.search(flat)
    if months and published:
        amount = int(months.group(1)) if months.group(1).isdigit() else MONTH_WORDS[months.group(1).lower()]
        return _add_months(published, amount), True
    term = TERM_RE.search(flat)
    if not (term and published):
        return None, False
    amount = int(term.group(1)) if term.group(1).isdigit() else TERM_WORDS.get(term.group(1).lower())
    if not amount:
        return None, False
    if term.group(2).lower().startswith("h"):
        return add_business_days(published, amount), True
    return published + dt.timedelta(days=amount), True


def _monthly_rent(flat: str) -> int | None:
    money = RENT_RE.search(flat)
    if not money:
        return None
    number = money.group(1)
    if re.fullmatch(r"\d+\.\d{1,2}", number):
        amount = float(number)                    # «432.47 euros»: punto decimal, no de millares
    else:
        amount = float(number.replace(".", "").replace(",", "."))
    yearly = money.group(2).lower().startswith(("anua", "al a", "ao a"))
    return round(amount / 12 if yearly else amount)


def bop_program(text: str, url: str, published: dt.date | None, today: dt.date,
                province: str = "42", source: str = "") -> dict | None:
    """Resume un anuncio de alquiler de vivienda municipal. None si no es de vivienda o no es de un ayuntamiento."""
    flat = " ".join(text.split())
    low = norm(flat)
    if not HOUSING_RE.search(low):
        return None
    # solo las líneas de cabecera (en mayúsculas) dicen quién publica; el texto corrido puede citar
    # a la Consejería sin que el anuncio deje de ser del ayuntamiento. Se quitan las webs del boletín.
    head = " ".join(line for line in text.splitlines()[:12] if line.strip().isupper())
    head = re.sub(r"\S+\.(es|com|org|gal|cat|eu)\b\S*", " ", head)  # p. ej. www.diputaciondezamora.es
    if OTHER_BODY_RE.search(norm(head)):
        return None   # solo anuncios de ayuntamientos
    if re.search(r"\b(enajenacion|venta de (la )?vivienda|subasta|alleamento)\b", low) and "arrend" not in low and "alquil" not in low:
        return None
    if REGULATION_RE.search(low[:400]) and not CALL_RE.search(low):
        return None   # aprobar una ordenanza o reglamento no ofrece ninguna vivienda
    province_name = territory.PROVINCES[province][1]
    town = _bop_town(text, province)
    published = published or _spanish_date(flat[:600])
    deadline, approx = _deadline(flat, published)
    rent = _monthly_rent(flat)
    emails = [e for e in EMAIL_RE.findall(flat) if "bop" not in e.lower()]
    phone = next((p for p in (normalize_phone("".join(m.groups())) for m in PHONE_RE.finditer(flat)) if p), "")
    newcomer = "unknown"
    if re.search(r"empadronad[oa]s?[^.]{0,80}(antig[uü]edad|desde hace|con anterioridad|al menos|m[ií]nimo de)", flat, re.I):
        newcomer = "no"
    elif re.search(r"(otra comunidad|procedentes? de fuera|nuevos? pobladores|novos? poboadores|no empadronad)", flat, re.I):
        newcomer = "yes"
    children = bool(re.search(r"hijos? menores|menores a cargo|familias con hijos|fillos? menores|escolariza", flat, re.I))
    with_job = bool(re.search(r"\b(bar|restaurante|tienda|comercio|centro social|tenda)\b", low))
    name_town = town.name if town else f"un municipio de {province_name}"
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
    source = source or f"BOP de {province_name}"
    return {
        "name": f"Alquiler de vivienda {'pública' if 'promocion publica' in low else 'municipal'} en {name_town}",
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
        "source": f"{source}{', ' + published.strftime('%d/%m/%Y') if published else ''}",
        "origin": "bop", "verified_at": today,
    }


def with_title(text: str, notice: Notice) -> str:
    """El título del listado va al final: a veces solo él dice «en régimen de arrendamiento»,
    y al final no estorba a la cabecera, que es donde se busca el ayuntamiento."""
    return f"{text}\n{notice.title}" if notice.title else text


def _bulletin_lookback(db: Session, bulletin: Bulletin, today: dt.date) -> dt.date:
    """Desde cuándo buscar: la última revisión buena (con margen) o, la primera vez, medio año."""
    state = db.get(AppState, f"bulletin:{bulletin.state_key}")
    last = _parse_date(state.value) if state else None
    if last is None:
        return today - dt.timedelta(days=FIRST_LOOKBACK_DAYS)
    return min(last, today) - dt.timedelta(days=LOOKBACK_DAYS)


def _mark_bulletin(db: Session, bulletin: Bulletin, today: dt.date) -> None:
    key = f"bulletin:{bulletin.state_key}"
    state = db.get(AppState, key) or AppState(key=key)
    state.value = today.isoformat()
    db.add(state)


def refresh_bulletin(db: Session, session: requests.Session, today: dt.date, bulletin: Bulletin,
                     since: dt.date | None = None) -> RefreshResult:
    """Busca en un boletín, descarga los anuncios nuevos y guarda los que sean alquiler de vivienda municipal."""
    result = RefreshResult()
    since = since or _bulletin_lookback(db, bulletin, today)
    try:
        notices = bulletin.find(session, since, today)
    except Exception as exc:  # noqa: BLE001 — web caída, cambio de formato…: los demás boletines siguen
        log.warning("%s: fallo en la búsqueda: %s", bulletin.name, exc)
        result.errors.append(f"{bulletin.name}: búsqueda fallida ({exc.__class__.__name__})")
        return result
    known_keys = set(db.scalars(select(Program.key).where(Program.origin == "bop")))
    known_urls = set(db.scalars(select(Program.url).where(Program.origin == "bop")))
    fresh = [n for n in notices if n.key not in known_keys and n.url not in known_urls and bulletin.wanted(n)]
    for notice in fresh[:MAX_BOP_NOTICES]:
        try:
            text = bulletin.text(session, notice)
        except Exception as exc:  # noqa: BLE001 — red, PDF dañado…: se sigue con el resto
            result.errors.append(f"{bulletin.name} {notice.key}: {exc.__class__.__name__}")
            continue
        values = bop_program(with_title(text, notice), notice.url, notice.published, today,
                             notice.province or bulletin.province, bulletin.name) if text else None
        if values is None:
            continue
        outcome = _upsert(db, notice.key, values)
        result.added += outcome == "added"
        result.updated += outcome == "updated"
    _mark_bulletin(db, bulletin, today)
    return result


def refresh_all(db: Session, today: dt.date | None = None,
                session: requests.Session | None = None) -> RefreshResult:
    """Revisa todas las fuentes. Cada una se guarda por separado: si una falla, las demás cuentan."""
    today = today or dt.date.today()
    session = session or _session()
    total = RefreshResult()
    sources = [("BDNS", refresh_bdns)] + [
        (b.name, lambda db, session, today, b=b: refresh_bulletin(db, session, today, b)) for b in BULLETINS]
    for name, refresh in sources:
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
