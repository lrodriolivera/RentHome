"""Oportunidades para vivir en un pueblo: carga, caducidad y encaje con cada persona."""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..parse import norm
from . import catalog, territory
from .criteria import is_national, mobile_fails, municipality_codes, search_areas
from .models import Program, User, UserProgram, utcnow

log = logging.getLogger("renthome.programs")
SEED_FILE = Path(__file__).resolve().parent / "data" / "programas.yaml"
NEW_WINDOW_DAYS = 14
STATUS_ORDER = {"abierto": 0, "vigente": 1, "recurrente": 2, "no_verificado": 3, "cerrado": 4, "descartado": 5}
LEVEL_ORDER = {"municipal": 0, "comarcal": 1, "provincial": 2, "autonomico": 3, "estatal": 4, "asociacion": 5}
VISIBLE_STATUS = ("abierto", "vigente", "recurrente", "no_verificado")
_TEXT_FIELDS = {"name": 300, "promoter": 200, "summary": 4000, "requirements": 4000, "aid": 400, "housing": 400,
                "employment": 300, "url": 500, "contact_url": 500, "contact_email": 254, "contact_phone": 40,
                "source": 300}


class ProgramDataError(ValueError):
    """Una entrada del archivo semilla no es válida."""


def _date(value) -> dt.date | None:
    if value in (None, ""):
        return None
    if isinstance(value, dt.date):
        return value
    return dt.date.fromisoformat(str(value))


def _int(value) -> int | None:
    return int(value) if value not in (None, "") else None


def apply_entry(program: Program, entry: dict) -> None:
    """Copia una entrada del YAML semilla a un Program, validando los valores cerrados."""
    kind, level, status = entry.get("kind"), entry.get("level"), entry.get("status") or "no_verificado"
    region = entry.get("region") or ""
    province = str(entry.get("province") or "").zfill(2) if entry.get("province") else ""
    municipality = str(entry.get("municipality") or "").zfill(5) if entry.get("municipality") else ""
    if kind not in catalog.PROGRAM_KINDS or level not in catalog.PROGRAM_LEVELS:
        raise ProgramDataError(f"tipo o ámbito no válido: {kind}/{level}")
    if status not in catalog.PROGRAM_STATUS or (region and region not in catalog.REGIONS):
        raise ProgramDataError(f"estado o comunidad no válidos: {status}/{region}")
    if province and province not in territory.PROVINCES:
        raise ProgramDataError(f"provincia no válida: {province}")
    if municipality and territory.get(municipality) is None:
        raise ProgramDataError(f"municipio no válido: {municipality}")
    town = territory.get(municipality)
    if town is not None:  # el municipio manda sobre lo que diga el resto de la entrada
        province, region = town.province, town.region
    elif province and not region:
        region = territory.PROVINCES[province][2]
    for name, limit in _TEXT_FIELDS.items():
        setattr(program, name, " ".join(str(entry.get(name) or "").split())[:limit] if limit <= 500
                else str(entry.get(name) or "").strip()[:limit])
    if not program.name:
        raise ProgramDataError("falta el nombre")
    program.kind, program.level, program.status = kind, level, status
    program.region, program.province, program.municipality = region, province, municipality
    program.max_age, program.max_population = _int(entry.get("max_age")), _int(entry.get("max_population"))
    program.needs_children = bool(entry.get("needs_children", False))
    newcomer = entry.get("newcomer_ok") or "unknown"
    program.newcomer_ok = newcomer if newcomer in catalog.NEWCOMER else "unknown"
    program.opens, program.deadline = _date(entry.get("opens")), _date(entry.get("deadline"))
    program.verified_at = _date(entry.get("verified_at"))
    program.updated_at = utcnow()


def seed(db: Session, path: Path = SEED_FILE) -> tuple[int, int]:
    """Carga el archivo semilla. Añade las nuevas y actualiza las que el administrador no ha tocado."""
    if not path.exists():
        return 0, 0
    existing = {p.key: p for p in db.scalars(select(Program).where(Program.origin == "seed"))}
    added = updated = 0
    for entry in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
        key = str(entry.get("id") or "").strip()[:120]
        if not key:
            continue
        program = existing.get(key)
        if program is not None and program.reviewed:
            continue
        target = program or Program(key=key, origin="seed")
        try:
            apply_entry(target, entry)
        except (ProgramDataError, ValueError, TypeError) as exc:  # una entrada mal escrita no impide arrancar
            log.warning("Oportunidad ignorada (%s): %s", key, exc)
            if program is not None:
                db.refresh(program)
            continue
        if program is None:
            db.add(target)
            added += 1
        else:
            updated += 1
    return added, updated


def expire(db: Session, today: dt.date | None = None) -> int:
    """Las de plazo abierto cuya fecha límite ya pasó pasan a «cerrado»."""
    today = today or dt.date.today()
    closed = 0
    for program in db.scalars(select(Program).where(Program.status == "abierto", Program.deadline.is_not(None))):
        if program.deadline < today:
            program.status, program.updated_at = "cerrado", utcnow()
            closed += 1
    return closed


# ---------- encaje con la persona ----------

def age(birth: dt.date | None, today: dt.date) -> int | None:
    if birth is None:
        return None
    return today.year - birth.year - ((today.month, today.day) < (birth.month, birth.day))


def checks(program: Program, user: User, town: territory.Municipality | None,
           today: dt.date) -> tuple[bool, tuple[str, ...], tuple[str, ...]]:
    """(cumple, a favor, avisos) según el perfil. Sin datos en el perfil no se descarta."""
    profile, good, warnings = user.profile, [], []
    ok = True
    years = age(profile.birth_date if profile else None, today)
    if program.max_age:
        if years is None:
            warnings.append(f"hasta {program.max_age} años: completa tu fecha de nacimiento")
        elif years > program.max_age:
            ok = False
            warnings.append(f"solo hasta {program.max_age} años")
        else:
            good.append(f"por edad (hasta {program.max_age})")
    if program.needs_children:
        if profile is not None and profile.children:
            good.append("familias con hijos")
        else:
            warnings.append("prioriza familias con hijos")
    if program.newcomer_ok == "no":
        warnings.append("exige empadronamiento o residencia previa")
    elif program.newcomer_ok == "yes":
        good.append("admite recién llegados")
    if program.max_population and town is not None and town.population > program.max_population:
        ok = False
    if mobile_fails(user.preference, town):
        ok = False
        warnings.append("sin 4G ni 5G en casi todo el municipio")
    return ok, tuple(good), tuple(warnings)


@dataclass(frozen=True)
class Territory:
    """Dónde busca la persona. Vacío y no nacional = no ha dicho nada (se muestra todo)."""
    national: bool = True
    regions: frozenset[str] = frozenset()
    provinces: frozenset[str] = frozenset()
    towns: frozenset[str] = frozenset()

    @classmethod
    def from_criteria(cls, criteria) -> "Territory":
        if criteria is None or is_national(criteria):
            return cls()
        areas = search_areas(criteria) or []
        provinces = {territory.province_of_area(a) for a in areas} - {""}
        regions = {territory.area_region(a) for a in areas} - {""}
        towns = set(municipality_codes(criteria))
        if not (provinces or regions or towns):
            return cls()
        return cls(national=False, regions=frozenset(regions), provinces=frozenset(provinces), towns=frozenset(towns))

    def covers(self, program: Program) -> bool:
        if self.national or not program.region:   # estatales y de toda España: siempre
            return True
        if program.municipality:
            return program.municipality in self.towns or program.province in self.provinces
        if program.province:
            return program.province in self.provinces
        return program.region in self.regions


@dataclass(frozen=True)
class Filters:
    region: str = ""
    province: str = ""
    municipality: str = ""
    kind: str = ""
    level: str = ""
    query: str = ""
    include_closed: bool = False
    only_fit: bool = True          # ocultar las que el perfil no cumple (edad, tamaño del pueblo)
    mine: bool = True              # limitar a las zonas de «Qué busco»


@dataclass(frozen=True)
class ProgramMatch:
    program: Program
    town: territory.Municipality | None
    ok: bool
    good: tuple[str, ...]
    warnings: tuple[str, ...]
    state: str = ""
    contacted: bool = False
    is_new: bool = False
    rank: tuple = field(default=(), compare=False)


def _text_match(program: Program, term: str) -> bool:
    haystack = norm(" ".join((program.name, program.promoter, program.summary, program.aid, program.housing)))
    town = territory.get(program.municipality)
    return term in haystack or (town is not None and term in norm(town.name))


def find(db: Session, user: User, filters: Filters, today: dt.date | None = None) -> list[ProgramMatch]:
    today = today or dt.date.today()
    query = select(Program).where(Program.status != "descartado")
    if not filters.include_closed:
        query = query.where(Program.status.in_(VISIBLE_STATUS))
    for column, value in ((Program.kind, filters.kind), (Program.level, filters.level),
                          (Program.municipality, filters.municipality)):
        if value:
            query = query.where(column == value)
    if filters.province:   # las de esa provincia y las autonómicas/estatales que la incluyen
        region = territory.PROVINCES.get(filters.province, ("", "", ""))[2]
        query = query.where((Program.province == filters.province) | ((Program.province == "") & (
            (Program.region == region) | (Program.region == ""))))
    elif filters.region:
        query = query.where((Program.region == filters.region) | (Program.region == ""))
    scope = Territory.from_criteria(user.preference) if filters.mine else Territory()
    states = {s.program_id: s for s in db.scalars(select(UserProgram).where(UserProgram.user_id == user.id))}
    term = norm(filters.query).strip()
    new_since = utcnow() - dt.timedelta(days=NEW_WINDOW_DAYS)
    out = []
    for program in db.scalars(query):
        state = states.get(program.id)
        if state is not None and state.state == "hidden":
            continue
        if not scope.covers(program) or (term and not _text_match(program, term)):
            continue
        town = territory.get(program.municipality)
        ok, good, warnings = checks(program, user, town, today)
        if filters.only_fit and not ok:
            continue
        deadline_rank = (program.deadline - today).days if program.deadline and program.deadline >= today else 9999
        rank = (STATUS_ORDER.get(program.status, 9), 0 if program.municipality in scope.towns else 1,
                LEVEL_ORDER.get(program.level, 9), deadline_rank, -(program.first_seen.timestamp()))
        out.append(ProgramMatch(program=program, town=town, ok=ok, good=good, warnings=warnings,
                                state=state.state if state else "", contacted=bool(state and state.contacted_at),
                                is_new=program.first_seen > new_since and program.origin != "seed", rank=rank))
    return sorted(out, key=lambda m: m.rank)


def for_town(db: Session, town: territory.Municipality) -> list[Program]:
    """Todo lo que aplica a quien se muda a ese municipio: lo municipal, provincial, autonómico y estatal."""
    query = select(Program).where(Program.status.in_(VISIBLE_STATUS), (
        (Program.municipality == town.code)
        | ((Program.municipality == "") & (Program.province == town.province))
        | ((Program.province == "") & (Program.region == town.region))
        | (Program.region == "")))
    programs = [p for p in db.scalars(query) if not p.max_population or town.population <= p.max_population]
    return sorted(programs, key=lambda p: (LEVEL_ORDER.get(p.level, 9), STATUS_ORDER.get(p.status, 9), p.name))
