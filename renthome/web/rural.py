"""Tareas de la España rural: revisión semanal de oportunidades, municipios de anuncios y avisos."""
from __future__ import annotations

import datetime as dt
import logging
import smtplib
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, defer, sessionmaker

from . import catalog, programs, territory
from .criteria import search_areas
from .models import Agency, Listing, Program, SavedSearch, SearchPreference, User, utcnow

log = logging.getLogger("renthome.rural")
DEFAULT_DISCOVERY_AREAS = tuple(territory.LEGACY_AREAS)
MAX_PROGRAMS_PER_EMAIL = 10
BACKFILL_BATCH = 2000


def wanted_areas(db: Session) -> set[str]:
    """Zonas donde buscan los usuarios activos (para el descubrimiento semanal de inmobiliarias)."""
    areas: set[str] = set()
    for model in (SearchPreference, SavedSearch):
        for criteria in db.scalars(select(model).join(User, User.id == model.user_id).where(User.is_active)):
            covered = search_areas(criteria)
            if covered:          # las búsquedas de toda España no dicen dónde buscar inmobiliarias
                areas.update(covered)
    return areas & set(catalog.AREAS)


def backfill_municipalities(db: Session, limit: int = BACKFILL_BATCH) -> int:
    """Pone el municipio a los anuncios que aún no lo tienen (los rastreados antes de esta versión)."""
    rows = db.execute(select(Listing, Agency.areas).join(Agency, Agency.id == Listing.agency_id)
                      .where(Listing.municipality.is_(None), Listing.active)
                      .options(defer(Listing.text)).limit(limit)).all()
    found = 0
    for listing, areas in rows:
        provinces = {territory.province_of_area(a) for a in (areas or "").split(",") if a} - {""}
        slug = listing.url.rstrip("/").rsplit("/", 1)[-1].replace("-", " ")
        town = territory.detect([listing.title, listing.place, slug, listing.snippet], provinces or None)
        # "" = revisado sin resultado, para no repetirlo cada semana
        listing.municipality = town.code if town else ""
        found += town is not None
    return found


def weekly_refresh(factory: sessionmaker[Session], notify: Callable[[dt.datetime], None] | None = None) -> None:
    from . import opportunity_sources  # import tardío: trae requests y pypdf
    started = utcnow()
    with factory() as db:
        added, updated = programs.seed(db)
        db.commit()
        result = opportunity_sources.refresh_all(db)
        closed = programs.expire(db)
        towns = backfill_municipalities(db)
        db.commit()
    log.info("Revisión semanal: semilla +%d/~%d, fuentes +%d/~%d, %d cerradas, %d anuncios con municipio%s",
             added, updated, result.added, result.updated, closed, towns,
             f" · avisos: {'; '.join(result.errors[:5])}" if result.errors else "")
    if notify is not None:
        try:
            notify(started)
        except Exception:
            log.exception("Fallo avisando de oportunidades nuevas")


def notify_new_programs(factory: sessionmaker[Session], mailer, base_url: str, since: dt.datetime) -> int:
    """Un correo por persona con las oportunidades abiertas aparecidas desde `since` que encajan con ella."""
    if mailer is None:
        return 0
    sent = 0
    with factory() as db:
        fresh = list(db.scalars(select(Program).where(Program.first_seen >= since, Program.status == "abierto")))
        if not fresh:
            return 0
        users = db.scalars(select(User).join(SavedSearch, SavedSearch.user_id == User.id)
                           .where(User.is_active, SavedSearch.notify).distinct())
        today = dt.date.today()
        for user in users:
            scope = programs.Territory.from_criteria(user.preference)
            mine = [p for p in fresh if scope.covers(p)
                    and programs.checks(p, user, territory.get(p.municipality), today)[0]]
            if not mine:
                continue
            lines = [f"Hay {len(mine)} oportunidad(es) nueva(s) para vivir en un pueblo en tus zonas:", ""]
            for program in mine[:MAX_PROGRAMS_PER_EMAIL]:
                deadline = f" · plazo hasta {program.deadline:%d/%m/%Y}" if program.deadline else ""
                lines += [f"- {program.name}{deadline}", f"  {program.url}"]
            if base_url:
                lines += ["", f"Ver todas: {base_url}/pueblos"]
            lines += ["", "Recibes este aviso porque tienes activados los avisos en una búsqueda guardada de RentHome."]
            try:
                mailer.send(user.email, f"RentHome: {len(mine)} oportunidad(es) nueva(s) en pueblos", "\n".join(lines))
            except (smtplib.SMTPException, OSError) as exc:
                log.warning("No se pudo enviar un aviso de oportunidades (%s)", exc.__class__.__name__)
                continue
            sent += 1
    return sent
