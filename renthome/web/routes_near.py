"""«Cerca de mí»: pisos, oportunidades y pueblos alrededor del GPS del móvil o de un municipio."""
from __future__ import annotations

from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from . import nearby
from .deps import get_db, render, require_user
from .models import User

router = APIRouter()
PRICE_STEPS = (400, 600, 800, 1000, 1500, 2000)


@router.get("/cerca")
def near_me(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    query = nearby.read(request.query_params, bool(getattr(user.preference, "needs_mobile", False)))
    results = nearby.find(db, query, user.id)
    back = "/cerca" + (f"?{urlencode(query.params())}" if query.point else "")
    return render(request, "cerca.html", user=user, query=query, results=results, radii=nearby.RADII,
                  sorts=nearby.SORTS, prices=PRICE_STEPS, matches=results.listings if results else [],
                  back=back, urlencode=urlencode, saved_towns={s.town_code for s in user.saved_towns}, gps_failed=request.query_params.get("gps") == "error")
