"""Municipios guardados y el informe de cómo es cada uno."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import area_report, programs, territory, town_report, town_search
from .area_sources import CATEGORIES
from .deps import audit, flash, get_db, render, require_user, verify_csrf
from .models import (
    Listing,
    Program,
    TownReport,
    User,
    UserTown,
    utcnow,
    visible_listing,
)
from .routes_area import AUDIT_ACTION, _requests_today
from .routes_search import safe_next

router = APIRouter()
MAX_SAVED_TOWNS = 60


def _town(code: str) -> territory.Municipality:
    town = territory.get(code)
    if town is None:
        raise HTTPException(status_code=404)
    return town


def saved_codes(user: User) -> set[str]:
    return {saved.town_code for saved in user.saved_towns}


def saved_rows(db: Session, user: User) -> list[town_search.TownRow]:
    """Los municipios guardados, del más reciente al más antiguo, con lo que tienen ahora."""
    codes = [saved.town_code for saved in reversed(user.saved_towns)]
    if not codes:
        return []
    listings = dict(db.execute(select(Listing.municipality, func.count()).where(
        visible_listing(), Listing.municipality.in_(codes)).group_by(Listing.municipality)).all())
    offers = dict(db.execute(select(Program.municipality, func.count()).where(
        Program.municipality.in_(codes), Program.status.in_(programs.VISIBLE_STATUS))
        .group_by(Program.municipality)).all())
    return [town_search.TownRow(town, listings.get(code, 0), offers.get(code, 0))
            for code in codes if (town := territory.get(code))]


def _report(db: Session, code: str) -> TownReport | None:
    return db.scalar(select(TownReport).where(TownReport.town_code == code))


@router.post("/municipios/{code}/guardar", dependencies=[Depends(verify_csrf)])
async def toggle_saved(code: str, request: Request, user: User = Depends(require_user),
                       db: Session = Depends(get_db)):
    town = _town(code)
    form = await request.form()
    back = safe_next(str(form.get("next") or ""), f"/municipios/{town.code}")
    current = db.get(UserTown, (user.id, town.code))
    if current is not None:
        db.delete(current)
    elif len(user.saved_towns) >= MAX_SAVED_TOWNS:
        flash(request, f"Puedes guardar hasta {MAX_SAVED_TOWNS} municipios. Quita alguno primero.", "error")
    else:
        db.add(UserTown(user_id=user.id, town_code=town.code))
    return RedirectResponse(back, status_code=303)


@router.get("/municipios/{code}/zona")
def town_area(code: str, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    town = _town(code)
    report = _report(db, town.code)
    facts, story = area_report.decode(report)
    return render(request, "municipio_zona.html", user=user, town=town, report=report, facts=facts, story=story,
                  pending=report is not None and report.status in town_report.PENDING,
                  can_request=report is None or area_report.can_refresh(report), categories=CATEGORIES,
                  action=f"/municipios/{town.code}/zona", is_saved=town.code in saved_codes(user))


@router.post("/municipios/{code}/zona", dependencies=[Depends(verify_csrf)])
def request_town_area(code: str, request: Request, user: User = Depends(require_user),
                      db: Session = Depends(get_db)):
    town = _town(code)
    back = RedirectResponse(f"/municipios/{town.code}/zona", status_code=303)
    report = _report(db, town.code)
    if report is not None and not area_report.can_refresh(report):
        return back  # ya está en marcha o es reciente: no se repite
    if _requests_today(db, user) >= area_report.MAX_REPORTS_PER_DAY:
        flash(request, f"Has llegado al límite de {area_report.MAX_REPORTS_PER_DAY} informes de zona por día. "
                       "Vuelve a intentarlo mañana.", "error")
        return back
    if report is None:
        report = TownReport(town_code=town.code)
        db.add(report)
    report.status, report.error, report.requested_by, report.updated_at = "queued", "", user.id, utcnow()
    audit(db, request, user.id, AUDIT_ACTION, f"municipio {town.code}")
    db.commit()  # antes de encolar: el informe se prepara desde otro hilo
    town_report.submit(request.app.state.area_runner, report.id)
    return back
