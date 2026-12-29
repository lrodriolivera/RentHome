"""Cuenta → Agentes de IA: crear y revocar los tokens con los que un agente usa RentHome."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from . import access_tokens, forms, security
from .config import PRIVACY_VERSION, Settings
from .deps import audit, flash, get_db, get_settings, render, require_user, verify_csrf
from .models import AccessToken, User, utcnow

router = APIRouter()


def endpoint_url(request: Request, settings: Settings) -> str:
    return f"{settings.base_url or str(request.base_url).rstrip('/')}/mcp"


def require_mcp(settings: Settings = Depends(get_settings)) -> None:
    if not settings.mcp_enabled:
        raise HTTPException(status_code=404)


def page(request: Request, user: User, settings: Settings, status_code: int = 200, **context):
    return render(request, "agents.html", user=user, status_code=status_code, now=utcnow(),
                  durations=access_tokens.DURATIONS, default_duration=access_tokens.DEFAULT_DURATION,
                  mcp_url=endpoint_url(request, settings), **context)


@router.get("/cuenta/agentes", dependencies=[Depends(require_mcp)])
def agents(request: Request, user: User = Depends(require_user), settings: Settings = Depends(get_settings)):
    return page(request, user, settings)


@router.post("/cuenta/agentes", dependencies=[Depends(require_mcp), Depends(verify_csrf)])
async def create(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db),
                 settings: Settings = Depends(get_settings)):
    form = await request.form()
    limiter, key = request.app.state.limiter, f"user:{user.id}"
    try:
        label = forms.text(form, "label", access_tokens.MAX_LABEL, required=True)
        days = int(forms.choice(form, "days", access_tokens.DURATIONS) or access_tokens.DEFAULT_DURATION)
    except forms.FormError as exc:
        return page(request, user, settings, 400, error=str(exc))
    if not forms.flag(form, "consent"):
        return page(request, user, settings, 400,
                    error="Para conectar un agente necesitamos que aceptes que reciba esos datos.")
    if len(user.access_tokens) >= access_tokens.MAX_PER_USER:
        return page(request, user, settings, 400, error="Has llegado al máximo de agentes. Quita alguno primero.")
    if limiter.is_blocked(key):
        return page(request, user, settings, 429, error="Demasiados intentos. Espera 15 minutos.")
    # como con la huella: quien encuentre una sesión abierta no puede crear un acceso permanente
    if not security.verify_password(user.password_hash, str(form.get("password") or "")):
        limiter.record_failure(key)
        return page(request, user, settings, 403, error="La contraseña no es correcta.")
    can_write = forms.flag(form, "can_write")
    row, plain = access_tokens.issue(user, label, days, can_write)
    user.access_tokens.append(row)
    db.flush()
    audit(db, request, user.id, "agente_conectado",
          f"agente {row.id} · {'consulta, guarda y descarta' if can_write else 'solo consulta'}"
          f" · consentimiento {PRIVACY_VERSION}")
    # se pinta en la respuesta y no con flash: los avisos viajan en la cookie, que va firmada pero no cifrada
    return page(request, user, settings, new_token=plain, new_label=label)


@router.post("/cuenta/agentes/{token_id}/revocar", dependencies=[Depends(verify_csrf)])
def revoke(token_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    row = db.get(AccessToken, token_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404)
    audit(db, request, user.id, "agente_quitado", f"agente {row.id}")
    db.delete(row)
    flash(request, "Acceso quitado. Ese agente ya no puede entrar en RentHome.")
    return RedirectResponse("/cuenta/agentes", status_code=303)
