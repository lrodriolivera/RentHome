"""Vivir en un pueblo: oportunidades, municipios, contacto con quien ofrece vivienda y búsqueda nacional."""
from __future__ import annotations

import datetime as dt
from dataclasses import replace
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer, joinedload

from . import catalog, contact, coverage, forms, nearby, programs, territory, town_search
from .agency_finder import AROUND_RADIUS_M
from .config import Settings
from .deps import (
    audit,
    flash,
    get_db,
    get_settings,
    render,
    require_admin,
    require_user,
    verify_csrf,
)
from .models import (
    Agency,
    Listing,
    Program,
    SavedSearch,
    TownSearch,
    User,
    UserProgram,
    utcnow,
    visible_listing,
)
from .routes_ai import read_draft, user_state
from .routes_search import MAX_SAVED_SEARCHES, safe_next
from .worker import USER_REFRESH_HOURS, pending_agency_ids

router = APIRouter()
MAX_ACTIVE_SEARCHES = 3      # búsquedas de inmobiliarias en cola a la vez
ZONE_PAGE_SIZE = 40          # pisos por página en la lista de una comunidad o provincia
ACTIVE_STATUS = ("queued", "running")
NATIONAL_SEARCH_NAME = "Toda España a mi medida"
RENT_SHARE_OF_INCOME = 0.35     # alquiler razonable: hasta un 35 % de los ingresos netos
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
    if province in territory.PROVINCES:    # la provincia manda: Aragón + Barcelona → Cataluña
        region = territory.PROVINCES[province][2]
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
                  scope_national=scope.national, provinces=territory.PROVINCES,
                  province_options=town_search.province_options(), back=str(request.url.path) + (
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
    query = town_search.read(request.query_params, _wants_mobile(user))
    exact = territory.resolve(query.text) if "(" in query.text else None
    if exact is None:                      # elegido en el desplegable; se ignora si es de otra provincia
        chosen = territory.get(request.query_params.get("municipio"))
        exact = chosen if chosen and chosen.province == town_search.town_province(query) else None
    if exact is not None:                  # directo a su ficha, releyendo ya las inmobiliarias de la zona
        request.app.state.worker.enqueue_stale(db, [exact.area], USER_REFRESH_HOURS, "user")
        return RedirectResponse(f"/municipios/{exact.code}", status_code=303)
    listing_counts = dict(db.execute(select(Listing.municipality, func.count()).where(
        visible_listing(), Listing.municipality.is_not(None)).group_by(Listing.municipality)).all())
    program_counts = dict(db.execute(select(Program.municipality, func.count()).where(
        Program.municipality != "", Program.status.in_(programs.VISIBLE_STATUS)).group_by(Program.municipality)).all())
    rows = town_search.find(query, listing_counts, program_counts)
    shown, page, pages = town_search.page(rows, query.page)
    around = nearby.counts_around([r.town.code for r in shown if not r.listings], listing_counts)
    shown = [replace(r, nearby=around.get(r.town.code, 0)) for r in shown]
    active = [town_search.TownRow(t, listing_counts.get(code, 0), program_counts.get(code, 0))
              for code in set(listing_counts) | set(program_counts) if (t := territory.get(code))]
    active.sort(key=lambda r: (-r.offers, r.town.name))
    areas = town_search.zone_areas(query)
    return render(request, "municipios.html", user=user, query=query, rows=shown, total=len(rows), page=page,
                  zone=town_search.zone_label(query), zone_listings=sum(r.listings for r in rows), zone_areas=len(areas),
                  zone_search=_zone_status(db, areas) if user.is_admin and areas else None,
                  pages=pages, chips=town_search.summary(query), sorts=town_search.SORTS,
                  province_options=town_search.province_options(), highlights=active[:18],
                  town_province=town_search.town_province(query),
                  town_options=town_search.town_options(query, listing_counts, program_counts),
                  regions=town_search.regions_with_activity(active), urlencode=urlencode,
                  saved_towns={s.town_code for s in user.saved_towns},
                  back=request.url.path + (f"?{request.url.query}" if request.url.query else ""))


def _wants_mobile(user: User) -> bool:
    """Quien exige 4G o 5G en su búsqueda ve el buscador de municipios ya filtrado."""
    return bool(getattr(user.preference, "needs_mobile", False))


def _zone_status(db: Session, areas: list[str]) -> dict | None:
    """Resumen de la última búsqueda de inmobiliarias de cada zona (las de toda la zona, sin ciudad)."""
    latest: dict[str, TownSearch] = {}
    for search in db.scalars(select(TownSearch).where(TownSearch.town == "", TownSearch.area.in_(areas))
                             .order_by(TownSearch.id.desc())):
        latest.setdefault(search.area, search)
    if not latest:
        return None
    done = [s for s in latest.values() if s.status == "done"]
    return {"busy": sum(s.status in ACTIVE_STATUS for s in latest.values()), "done": len(done),
            "failed": sum(s.status == "failed" for s in latest.values()),
            "suggested": sum(s.suggested for s in done), "analysed": sum(s.analysed for s in done),
            "viable": sum(s.viable for s in done),
            "last": max((s.finished_at for s in done if s.finished_at), default=None)}


@router.get("/municipios/pisos")
def zone_listings(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Todos los pisos de los municipios que cumplen los filtros del buscador, del más barato al más caro."""
    query = town_search.read(request.query_params, _wants_mobile(user))
    if not query.searched or query.text_too_short:
        return RedirectResponse("/municipios", status_code=303)
    codes = {row.town.code for row in town_search.find(replace(query, with_offers=False), {}, {})}
    found = [listing for listing in db.scalars(
        select(Listing).options(joinedload(Listing.agency), defer(Listing.text))
        .where(visible_listing(), Listing.municipality.is_not(None))
        .order_by(Listing.price.is_(None), Listing.price, Listing.id)) if listing.municipality in codes]
    pages = max(1, -(-len(found) // ZONE_PAGE_SIZE))
    page = min(query.page, pages)
    shown = found[(page - 1) * ZONE_PAGE_SIZE:page * ZONE_PAGE_SIZE]
    return render(request, "municipios_pisos.html", user=user, query=query, total=len(found), page=page, pages=pages,
                  listings=[(listing, territory.get(listing.municipality)) for listing in shown],
                  towns_with=len({listing.municipality for listing in found}), towns_total=len(codes),
                  zone=town_search.zone_label(query), filters=[text for text, _params in town_search.summary(query)],
                  urlencode=urlencode)


@router.post("/municipios/buscar-inmobiliarias", dependencies=[Depends(verify_csrf)])
async def search_zone_agencies(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Busca webs de inmobiliarias en toda la provincia o comunidad filtrada: una búsqueda por zona."""
    form = await request.form()
    query = town_search.read({key: str(value) for key, value in form.items()}, _wants_mobile(admin))
    back = RedirectResponse(f"/municipios?{urlencode(query.params(page=1))}", status_code=303)
    areas = town_search.zone_areas(query)
    if not areas:
        flash(request, "Elige una comunidad o una provincia para buscar inmobiliarias en toda la zona.", "error")
        return back
    if request.app.state.llm is None:
        flash(request, "La búsqueda necesita el modelo de IA local, que no está configurado.", "error")
        return back
    busy = {s.area for s in db.scalars(select(TownSearch).where(
        TownSearch.town == "", TownSearch.status.in_(ACTIVE_STATUS)))}
    searches = [TownSearch(area=area, town="") for area in areas if area not in busy]
    zone = town_search.zone_label(query)
    if not searches:
        flash(request, f"Ya se está buscando en {zone}; espera a que termine.", "error")
        return back
    db.add_all(searches)
    db.commit()  # antes de encolar: el worker las lee desde otra sesión
    for search in searches:
        request.app.state.worker.request_town_discovery(search.id)
    audit(db, request, admin.id, "busqueda_zona", f"{zone}: {', '.join(s.area for s in searches)}")
    count = len(searches)
    flash(request, f"Buscando inmobiliarias en {zone} ({count} {'zona' if count == 1 else 'zonas'}). Tarda unos minutos "
                   "por zona; las que se puedan rastrear quedarán pendientes de tu revisión.")
    return back


@router.get("/municipios/{code}")
def town_page(code: str, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    town = territory.get(code)
    if town is None:
        raise HTTPException(status_code=404)
    related = programs.for_town(db, town)
    today = dt.date.today()
    rows = [(p, *programs.checks(p, user, town, today)) for p in related]
    agencies = [a for a in db.scalars(select(Agency).where(Agency.enabled)) if town.area in a.area_list]
    reading = len(pending_agency_ids(db) & {a.id for a in agencies})
    last_read = max((a.last_crawled_at for a in agencies if a.last_crawled_at), default=None)
    search = db.scalars(select(TownSearch).where(TownSearch.town_code == town.code)
                        .order_by(TownSearch.id.desc()).limit(1)).first() if user.is_admin else None
    return render(request, "municipio.html", user=user, town=town, region=catalog.REGIONS.get(town.region, ""),
                  programs=rows, listings=_town_listings(db, town), agencies=agencies, back=f"/municipios/{code}",
                  is_saved=any(s.town_code == town.code for s in user.saved_towns),
                  around=nearby.around_town(db, town), agency_search=search, coverage=coverage.get(town.code),
                  coverage_date=coverage.DATA_DATE, needs_mobile=_wants_mobile(user),
                  search_busy=bool(search and search.status in ("queued", "running")),
                  reading=reading, last_read=last_read,
                  search_radius_km=AROUND_RADIUS_M // 1000)


@router.post("/municipios/{code}/buscar-inmobiliarias", dependencies=[Depends(verify_csrf)])
def search_agencies(code: str, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Busca webs de inmobiliarias en 25 km alrededor del municipio. Lo que sirva queda como candidata."""
    town = territory.get(code)
    if town is None:
        raise HTTPException(status_code=404)
    back = RedirectResponse(f"/municipios/{code}", status_code=303)
    if request.app.state.llm is None:
        flash(request, "La búsqueda necesita el modelo de IA local, que no está configurado.", "error")
        return back
    if town.code not in nearby.coordinates():
        flash(request, "No tengo las coordenadas de este municipio para buscar alrededor.", "error")
        return back
    active = db.scalars(select(TownSearch).where(TownSearch.status.in_(ACTIVE_STATUS))).all()
    if any(s.town_code == town.code for s in active):
        flash(request, f"Ya se está buscando alrededor de {town.name}; espera a que termine.", "error")
        return back
    if len(active) >= MAX_ACTIVE_SEARCHES:
        flash(request, "Hay varias búsquedas en marcha. Espera a que termine alguna.", "error")
        return back
    search = TownSearch(area=town.area, town=town.name[:80], town_code=town.code)
    db.add(search)
    db.commit()  # antes de encolar: el worker la lee desde otra sesión
    request.app.state.worker.request_town_discovery(search.id)
    audit(db, request, admin.id, "busqueda_ciudad", f"{town.name} ({town.code}), {AROUND_RADIUS_M // 1000} km")
    flash(request, f"Buscando inmobiliarias a {AROUND_RADIUS_M // 1000} km de {town.name}. Tarda unos minutos; "
                   "las que se puedan rastrear quedarán pendientes de tu revisión.")
    return back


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
        "needs_mobile": getattr(pref, "needs_mobile", None),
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
    from .models import AppState
    from .worker import OPPORTUNITIES_STATE_KEY  # import tardío: worker importa rural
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
