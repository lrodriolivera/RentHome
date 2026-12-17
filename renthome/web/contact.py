"""Cómo contactar con quien ofrece una vivienda: teléfono y email de la ficha, enlaces y mensaje.

La plataforma no envía nada en nombre del usuario: prepara enlaces de llamada, WhatsApp y
correo con el mensaje ya escrito, y es la persona quien decide enviarlo desde su teléfono o
su correo.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

from bs4 import BeautifulSoup

PHONE_RE = re.compile(r"(?<![\d+])(?:\+?34[\s.-]?)?([6789]\d{2})[\s.-]?(\d{2,3})[\s.-]?(\d{2})[\s.-]?(\d{2,3})(?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,180}\.[A-Za-z]{2,24}")
# direcciones que aparecen en las webs pero no son de la inmobiliaria
_IGNORED_EMAIL = ("example.", "sentry", "wixpress", "@domain", "@email.", "noreply", "no-reply", "@2x", ".png",
                  ".jpg", ".webp", "u003e", "yourmail", "tuemail", "correo@")
MAX_MAIL_BODY = 1800


def normalize_phone(raw: str) -> str | None:
    """«+34 971 12 34 56» → «971123456». Solo números españoles de 9 cifras."""
    digits = re.sub(r"\D", "", raw)
    if digits.startswith("0034"):
        digits = digits[4:]
    elif digits.startswith("34") and len(digits) == 11:
        digits = digits[2:]
    return digits if re.fullmatch(r"[6789]\d{8}", digits) else None


def _clean_email(raw: str) -> str | None:
    value = unquote(raw).split("?", 1)[0].strip().strip(".").lower()
    if not EMAIL_RE.fullmatch(value) or any(bad in value for bad in _IGNORED_EMAIL):
        return None
    return value


def extract(html: str, url: str = "") -> tuple[str | None, str | None]:
    """(teléfono, email) de una ficha: primero los enlaces tel:/mailto:/wa.me, luego el texto."""
    soup = BeautifulSoup(html, "lxml")
    phone = email = None
    for link in soup.find_all("a", href=True):
        href = str(link["href"]).strip()
        lower = href.lower()
        if phone is None and lower.startswith("tel:"):
            phone = normalize_phone(href[4:])
        elif phone is None and ("wa.me/" in lower or "api.whatsapp.com" in lower):
            found = re.search(r"(?:wa\.me/|phone=)(\+?\d{9,15})", href)
            phone = normalize_phone(found.group(1)) if found else None
        elif email is None and lower.startswith("mailto:"):
            email = _clean_email(href[7:])
        if phone and email:
            break
    text = soup.get_text(" ", strip=True) if (phone is None or email is None) else ""
    if phone is None:
        for match in PHONE_RE.finditer(text):
            phone = normalize_phone("".join(match.groups()))
            if phone:
                break
    if email is None:
        site = urlsplit(url).hostname or ""
        candidates = [e for e in (_clean_email(m) for m in EMAIL_RE.findall(text)) if e]
        # mejor un correo del propio dominio de la web
        own = [e for e in candidates if site and e.split("@", 1)[1] in site]
        email = (own or candidates or [None])[0]
    return phone, email


def format_phone(phone: str) -> str:
    return f"{phone[:3]} {phone[3:5]} {phone[5:7]} {phone[7:]}" if len(phone) == 9 else phone


def is_mobile(phone: str) -> bool:
    return phone[:1] in ("6", "7")


@dataclass(frozen=True)
class ContactLinks:
    phone: str = ""          # 9 cifras
    email: str = ""
    web: str = ""            # ficha del anuncio o página de la convocatoria
    tel_href: str = ""
    whatsapp_href: str = ""
    mail_href: str = ""

    @property
    def any(self) -> bool:
        return bool(self.phone or self.email or self.web)


def links(phone: str | None, email: str | None, web: str, subject: str, message: str) -> ContactLinks:
    phone = normalize_phone(phone or "") or ""
    email = _clean_email(email or "") or ""
    body = message[:MAX_MAIL_BODY]
    return ContactLinks(
        phone=phone, email=email, web=web if web.startswith(("https://", "http://")) else "",
        tel_href=f"tel:+34{phone}" if phone else "",
        whatsapp_href=f"https://wa.me/34{phone}?text={quote(message)}" if phone and is_mobile(phone) else "",
        mail_href=f"mailto:{email}?subject={quote(subject)}&body={quote(body)}" if email else "",
    )


def _household(profile) -> str:
    if profile is None:
        return ""
    adults, children = profile.adults or 1, profile.children or 0
    people = "vivo solo/a" if adults == 1 and not children else f"somos {adults} adulto{'s' if adults > 1 else ''}"
    if children:
        people += f" y {children} niño{'s' if children > 1 else ''}"
    return people


def _work(profile) -> str:
    from . import catalog  # import tardío: catalog importa territory, que no hace falta aquí
    if profile is None or not profile.employment_status:
        return ""
    label = catalog.EMPLOYMENT.get(profile.employment_status, "").split("·")[-1].strip().lower()
    if profile.job_title:
        return f"trabajo como {profile.job_title.lower()} ({label})" if label else f"trabajo como {profile.job_title}"
    return label


def listing_message(user, listing) -> str:
    """Mensaje inicial para la inmobiliaria, con lo que suelen preguntar."""
    profile = user.profile
    about = [p for p in (_household(profile), _work(profile)) if p]
    lines = [
        "Hola,",
        "",
        f"Me interesa el alquiler de larga duración que anuncian: «{listing.title}»" + (f" ({listing.url})" if listing.url else "") + ".",
        "¿Sigue disponible? ¿Qué requisitos y documentación piden y cuándo se podría visitar?",
    ]
    if about:
        lines += ["", "Sobre mí: " + "; ".join(about) + "."]
    if profile is not None and profile.has_pets:
        lines.append(f"Tengo mascota{': ' + profile.pets_detail if profile.pets_detail else ''}.")
    lines += ["", "Puedo enviar la documentación (identificación, contrato, nóminas) cuando me digan.",
              "", "Un saludo,", user.name or ""]
    if profile is not None and profile.phone:
        lines.append(profile.phone)
    return "\n".join(lines).strip()


def program_message(user, program, town_name: str = "") -> str:
    """Mensaje para pedir información a un ayuntamiento o a un programa de acogida."""
    profile = user.profile
    about = [p for p in (_household(profile), _work(profile)) if p]
    place = f" en {town_name}" if town_name else ""
    lines = [
        "Buenos días,",
        "",
        f"Me pongo en contacto por «{program.name}»{place}. Estoy interesado/a en ir a vivir al municipio "
        "y querría saber si el plazo sigue abierto, qué requisitos hay que cumplir y cómo presentar la solicitud.",
    ]
    if about:
        lines += ["", "Sobre mi situación: " + "; ".join(about) + "."]
    lines += ["", "Muchas gracias.", "", user.name or ""]
    if profile is not None and profile.phone:
        lines.append(profile.phone)
    return "\n".join(lines).strip()
