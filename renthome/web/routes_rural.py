"""Vivir en un pueblo: oportunidades, municipios, contacto con quien ofrece vivienda y búsqueda nacional."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer, joinedload

from . import catalog, contact, forms, programs, territory
from .config import Settings
from .deps import audit, flash, get_db, get_settings, render, require_admin, require_user, verify_csrf
from .models import Agency, Listing, Program, SavedSearch, User, UserProgram, utcnow, visible_listing
from .routes_ai import read_draft, user_state
from .routes_search import MAX_SAVED_SEARCHES, safe_next

router = APIRouter()
NATIONAL_SEARCH_NAME = "Toda España a mi medida"
RENT_SHARE_OF_INCOME = 0.35     # alquiler razonable: hasta un 35 % de los ingresos netos
MAX_TOWN_RESULTS = 60
PROGRAM_STATES = {"saved": "saved", "hidden": "hidden", "none": ""}


def _str(request: Request, name: str, limit: int = 80) -> str:
    return " ".join(str(request.query_params.get(name) or "").split())[:limit]


def get_program(db: Session, program_id: int) -> Program:
    program = db.get(Program, program_id)
    if program is None or program.status == "descartado":
        raise HTTPException(status_code=404)
    return program


def program_state(db: Session, user: User, program_id: int, create: bool = False) -> UserProgram | None:
    state = db.get(UserProgram, (user.id, program_id))
    if state is None and create:
        state = UserProgram(user_id=user.id, program_id=program_id)
        db.add(state)
    return state


# ---------- oportunidades ----------

def read_filters(request: Request) -> programs.Filters:
    region = _str(request, "comunidad")
    province = _str(request, "provincia")
    town = territory.resolve(_str(request, "municipio", 120)) if _str(request, "municipio") else None
    kind, level = _str(request, "tipo"), _str(request, "ambito")
    submitted = "enviado" in request.query_params
    return programs.Filters(
        region=region if region in catalog.REGIONS else "",
        province=province if province in territory.PROVINCES else "",
        municipality=town.code if town else "",
        kind=kind if kind in catalog.PROGRAM_KINDS else "",
        level=level if level in catalog.PROGRAM_LEVELS else "",
        query=_str(request, "q", 100),
        include_closed=request.query_params.get("cerradas") == "1",
        # por defecto se aplica el perfil y las zonas de «Qué busco»; desmarcar lo quita
        only_fit=request.query_params.get("perfil") == "1" if submitted else True,
        mine=request.query_params.get("mis_zonas") == "1" if submitted else True,
    )


@router.get("/pueblos")
def opportunities(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    filters = read_filters(request)
    matches = programs.find(db, user, filters)
    counts = {kind: 0 for kind in catalog.PROGRAM_KINDS}
    for match in matches:
        counts[match.program.kind] += 1
    open_count = sum(1 for m in matches if m.program.status == "abierto")
    municipality = territory.get(filters.municipality)
    scope = programs.Territory.from_criteria(user.preference)
    return render(request, "pueblos.html", user=user, matches=matches, filters=filters, counts=counts,
                  open_count=open_count, municipality=municipality.label if municipality else "",
                  scope_national=scope.national, provinces=territory.PROVINCES, back=str(request.url.path) + (
                      f"?{request.url.query}" if request.url.query else ""),
                  newcomer=catalog.NEWCOMER, has_birth=bool(user.profile and user.profile.birth_date))


@router.get("/pueblos/{program_id}")
def opportunity(program_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    program = get_program(db, program_id)
    town = territory.get(program.municipality)
    ok, good, warnings = programs.checks(program, user, town, dt.date.today())
    state = program_state(db, user, program_id)
    message = contact.program_message(user, program, town.name if town else "")
    links = contact.links(program.contact_phone, program.contact_email, program.contact_url or program.url,
                          f"Solicitud de información: {program.name[:120]}", message)
    nearby = _town_listings(db, town) if town else []
    return render(request, "pueblo_detalle.html", user=user, program=program, town=town, ok=ok, good=good,
                  warnings=warnings, state=state, links=links, message=message, nearby=nearby,
                  back=f"/pueblos/{program_id}")


@router.post("/pueblos/{program_id}/estado", dependencies=[Depends(verify_csrf)])
async def set_program_state(program_id: int, request: Request, user: User = Depends(require_user),
                            db: Session = Depends(get_db)):
    form = await request.form()
    get_program(db, program_id)
    action = str(form.get("state") or "")
    state = program_state(db, user, program_id, create=True)
    if action == "contacted":
        state.contacted_at = None if state.contacted_at else utcnow()
    elif action in PROGRAM_STATES:
        state.state = PROGRAM_STATES[action]
    else:
        raise HTTPException(status_code=404)
    if not state.state and not state.contacted_at:
        db.delete(state)
    return RedirectResponse(safe_next(str(form.get("next") or ""), "/pueblos"), status_code=303)


# ---------- municipios ----------

def _town_listings(db: Session, town: territory.Municipality) -> list[Listing]:
    return list(db.scalars(select(Listing).options(joinedload(Listing.agency), defer(Listing.text)).where(
        Listing.municipality == town.code, visible_listing()).order_by(Listing.price)))


@router.get("/api/municipios")
def municipality_lookup(q: str = "", user: User = Depends(require_user)) -> list[dict]:
    return [{"code": t.code, "label": t.label, "population": t.population} for t in territory.search(q[:60], 12)]


@router.get("/municipios")
def towns(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    region, province = _str(request, "comunidad"), _str(request, "provincia")
    query = _str(request, "q", 60)
    limit = _str(request, "habitantes")
    max_population = int(limit) if limit in catalog.POPULATION_LIMITS and limit else None
    with_offers = request.query_params.get("con_oferta") == "1"
    listing_counts = dict(db.execute(select(Listing.municipality, func.count()).where(
        visible_listing(), Listing.municipality.is_not(None)).group_by(Listing.municipality)).all())
    program_counts = dict(db.execute(select(Program.municipality, func.count()).where(
        Program.municipality != "", Program.status.in_(programs.VISIBLE_STATUS)).group_by(Program.municipality)).all())
    searched = bool(region or province or query or max_population or with_offers)
    rows = []
    if searched:
        provinces = {province} if province in territory.PROVINCES else (
            {code for code, (_k, _n, r) in territory.PROVINCES.items() if r == region} if region in catalog.REGIONS else None)
        candidates = (territory.search(query, 400, provinces) if query
                      else [t for t in territory.municipalities().values() if provinces is None or t.province in provinces])
        for town in candidates:
            if max_population and town.population >= max_population:
                continue
            offers = listing_counts.get(town.code, 0) + program_counts.get(town.code, 0)
            if with_offers and not offers:
                continue
            rows.append((town, listing_counts.get(town.code, 0), program_counts.get(town.code, 0)))
        rows.sort(key=lambda r: (-(r[1] + r[2]), -r[0].population))
    with_activity = [(territory.get(code), listing_counts.get(code, 0), program_counts.get(code, 0))
                     for code in set(listing_counts) | set(program_counts) if territory.get(code)]
    with_activity.sort(key=lambda r: (-(r[1] + r[2]), r[0].name))
    return render(request, "municipios.html", user=user, rows=rows[:MAX_TOWN_RESULTS], total=len(rows),
                  searched=searched, region=region, province=province, query=query, limit=limit,
                  with_offers=with_offers, provinces=territory.PROVINCES, highlights=with_activity[:24])


@router.get("/municipios/{code}")
def town_page(code: str, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    town = territory.get(code)
    if town is None:
        raise HTTPException(status_code=404)
    related = programs.for_town(db, town)
    today = dt.date.today()
    rows = [(p, *programs.checks(p, user, town, today)) for p in related]
    agencies = [a for a in db.scalars(select(Agency).where(Agency.enabled)) if town.area in a.area_list]
    return render(request, "municipio.html", user=user, town=town, region=catalog.REGIONS.get(town.region, ""),
                  programs=rows, listings=_town_listings(db, town), agencies=agencies, back=f"/municipios/{code}")


# ---------- contactar con quien ofrece un piso ----------

@router.get("/pisos/{listing_id}/contactar")
def contact_listing(listing_id: int, request: Request, user: User = Depends(require_user),
                    db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    listing = db.get(Listing, listing_id)
    if listing is None:
        raise HTTPException(status_code=404)
    state = user_state(db, user, listing_id)
    message = read_draft(settings, state) or contact.listing_message(user, listing)
    agency = listing.agency
    links = contact.links(listing.contact_phone or agency.phone, listing.contact_email or agency.email,
                          listing.url, f"Alquiler: {listing.title[:120]}", message)
    return render(request, "contactar.html", user=user, listing=listing, agency=agency, links=links, message=message,
                  state=state, town=territory.get(listing.municipality), has_draft=bool(state and read_draft(settings, state)))


@router.post("/pisos/{listing_id}/contactado", dependencies=[Depends(verify_csrf)])
def mark_contacted(listing_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    if db.get(Listing, listing_id) is None:
        raise HTTPException(status_code=404)
    state = user_state(db, user, listing_id, create=True)
    if not state.state:
        state.state = "saved"   # lo contactado queda en «Guardados» para seguirlo
    state.contacted_at = None if state.contacted_at else utcnow()
    flash(request, "Apuntado como contactado. Lo tienes en Guardados." if state.contacted_at
          else "Quitada la marca de contactado.")
    return RedirectResponse(f"/pisos/{listing_id}/contactar", status_code=303)


# ---------- búsqueda nacional a la medida del perfil ----------

def national_criteria(user: User) -> dict:
    """Criterios para toda España sacados del perfil: presupuesto por ingresos, habitaciones por familia."""
    profile = user.profile
    income = (profile.net_monthly_income or 0) + (profile.other_monthly_income or 0) if profile else 0
    budget = int(round(income * RENT_SHARE_OF_INCOME / 50.0) * 50) if income else None
    people = ((profile.adults or 1) + (profile.children or 0)) if profile else 1
    pref = user.preference
    return {
        "areas": "", "regions": None, "municipalities": None, "all_spain": True, "zones": "",
        "property_types": getattr(pref, "property_types", "") or "",
        "max_price": max(200, budget) if budget else getattr(pref, "max_price", None),
        "min_bedrooms": 2 if people >= 3 else 1, "preferred_bedrooms": min(4, max(1, people - 1)) if people > 2 else None,
        "min_size_m2": None, "furnished": "any",
        "needs_pets_allowed": bool(profile and profile.has_pets), "needs_parking": False, "needs_elevator": False,
        "wants_terrace": False, "wanted_services": "educacion" if profile and profile.children else None,
        "services_required": False, "max_population": None,
    }


@router.post("/busquedas/nacional", dependencies=[Depends(verify_csrf)])
async def national_search(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    form = await request.form()
    values = national_criteria(user)
    limit = str(form.get("max_population") or "")
    values["max_population"] = int(limit) if limit in catalog.POPULATION_LIMITS and limit else None
    search = next((s for s in user.saved_searches if s.name == NATIONAL_SEARCH_NAME), None)
    if search is None:
        if len(user.saved_searches) >= MAX_SAVED_SEARCHES:
            flash(request, f"Puedes guardar hasta {MAX_SAVED_SEARCHES} búsquedas. Borra alguna primero.", "error")
            return RedirectResponse("/busquedas", status_code=303)
        search = SavedSearch(user_id=user.id, name=NATIONAL_SEARCH_NAME, notify=True, last_viewed_at=utcnow())
        db.add(search)
    for field, value in values.items():
        setattr(search, field, value)
    db.flush()
    budget = f"hasta {values['max_price']} €" if values["max_price"] else "sin límite de precio (completa tus ingresos)"
    flash(request, f"Búsqueda en toda España según tu perfil: {budget}, {values['min_bedrooms']}+ hab. "
                   "Puedes ajustarla cuando quieras.")
    return RedirectResponse(f"/pisos?b={search.id}", status_code=303)


# ---------- administración ----------

@router.get("/admin/oportunidades")
def admin_programs(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    origin = _str(request, "origen")
    status = _str(request, "estado")
    query = select(Program).order_by(Program.first_seen.desc())
    if origin in ("seed", "bdns", "bop", "admin"):
        query = query.where(Program.origin == origin)
    if status in catalog.PROGRAM_STATUS:
        query = query.where(Program.status == status)
    rows = list(db.scalars(query.limit(300)))
    totals = dict(db.execute(select(Program.origin, func.count()).group_by(Program.origin)).all())
    from .worker import OPPORTUNITIES_STATE_KEY  # import tardío: worker importa rural
    from .models import AppState
    last = db.get(AppState, OPPORTUNITIES_STATE_KEY)
    return render(request, "admin_oportunidades.html", user=user, rows=rows, totals=totals, origin=origin,
                  status=status, last_run=last.value[:16].replace("T", " ") if last and last.value else "")


@router.post("/admin/oportunidades/revisar", dependencies=[Depends(verify_csrf)])
def admin_refresh(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    request.app.state.worker.request_opportunities()
    audit(db, request, user.id, "oportunidades_revisar")
    flash(request, "Revisando la Base de Datos Nacional de Subvenciones y los boletines de provincia. Tarda unos minutos; "
                   "recarga la página para ver lo nuevo.")
    return RedirectResponse("/admin/oportunidades", status_code=303)


@router.post("/admin/oportunidades/{program_id}", dependencies=[Depends(verify_csrf)])
async def admin_update_program(program_id: int, request: Request, user: User = Depends(require_admin),
                               db: Session = Depends(get_db)):
    program = db.get(Program, program_id)
    if program is None:
        raise HTTPException(status_code=404)
    form = await request.form()
    status = forms.choice(form, "status", catalog.PROGRAM_STATUS, default=program.status)
    newcomer = forms.choice(form, "newcomer_ok", catalog.NEWCOMER, default=program.newcomer_ok)
    program.status, program.newcomer_ok, program.reviewed, program.updated_at = status, newcomer, True, utcnow()
    audit(db, request, user.id, "oportunidad_revisada", f"{program.key} → {status}")
    flash(request, f"«{program.name[:60]}» revisada: {catalog.PROGRAM_STATUS[status].lower()}.")
    return RedirectResponse(safe_next(str(form.get("next") or ""), "/admin/oportunidades"), status_code=303)
