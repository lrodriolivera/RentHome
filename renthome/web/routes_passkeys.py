"""Entrar con huella o rostro: activar en un dispositivo, entrar y quitar."""
from __future__ import annotations

import json
import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import passkeys, security
from .deps import audit, client_ip, current_user, flash, get_db, verify_csrf
from .models import Passkey, User, utcnow
from .routes_auth import start_session

router = APIRouter()
log = logging.getLogger("renthome.web.passkeys")

LOGIN_FAILED = "No hemos podido verificarte. Entra con tu email y contraseña."
TOO_MANY = "Demasiados intentos. Espera 15 minutos."


def fail(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


def check_csrf_header(request: Request) -> None:
    """Estas rutas reciben JSON: el token viaja en una cabecera en vez de en el formulario."""
    sent = request.headers.get("x-csrf-token", "")
    expected = request.session.get("csrf") or ""
    if not expected or not secrets.compare_digest(sent, expected):
        raise HTTPException(status_code=403, detail="Formulario caducado. Vuelve atrás y recarga la página.")


async def read_json(request: Request) -> dict:
    try:
        body = json.loads(await request.body() or b"{}")
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Petición no válida.")
    return body


@router.post("/login/biometria/opciones", dependencies=[Depends(check_csrf_header)])
def login_options(request: Request):
    if request.app.state.limiter.is_blocked(f"ip:{client_ip(request)}"):
        return fail(TOO_MANY, 429)
    return passkeys.authentication_options(request)


@router.post("/login/biometria", dependencies=[Depends(check_csrf_header)])
async def login(request: Request, db: Session = Depends(get_db)):
    limiter, key = request.app.state.limiter, f"ip:{client_ip(request)}"
    if limiter.is_blocked(key):
        return fail(TOO_MANY, 429)
    credential = await read_json(request)
    try:
        passkey = db.scalar(select(Passkey).where(Passkey.credential_id == passkeys.credential_id(credential)))
        user = db.get(User, passkey.user_id) if passkey else None
        if passkey is None or user is None or not user.is_active:
            raise passkeys.PasskeyError("credencial desconocida o cuenta inactiva")
        passkey.sign_count = passkeys.authenticate(request, passkey, credential)
    except passkeys.PasskeyError as exc:
        log.info("Acceso biométrico rechazado: %s", exc)
        limiter.record_failure(key)
        return fail(LOGIN_FAILED, 401)
    passkey.last_used_at = user.last_login_at = utcnow()
    audit(db, request, user.id, "login", f"huella o rostro ({passkey.label})")
    start_session(request, user)
    return {"redirect": "/"}


@router.post("/cuenta/biometria/opciones", dependencies=[Depends(check_csrf_header)])
async def register_options(request: Request, user: User | None = Depends(current_user)):
    if user is None:
        return fail("Tu sesión ha caducado. Vuelve a entrar.", 401)
    body = await read_json(request)
    limiter, key = request.app.state.limiter, f"user:{user.id}"
    if limiter.is_blocked(key):
        return fail(TOO_MANY, 429)
    # se pide la contraseña: quien encuentre una sesión abierta no puede añadir su propia huella
    if not security.verify_password(user.password_hash, str(body.get("password") or "")):
        limiter.record_failure(key)
        return fail("La contraseña no es correcta.", 403)
    if len(user.passkeys) >= passkeys.MAX_PER_USER:
        return fail("Has llegado al máximo de dispositivos. Quita alguno primero.", 400)
    return passkeys.registration_options(request, user)


@router.post("/cuenta/biometria", dependencies=[Depends(check_csrf_header)])
async def register(request: Request, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    if user is None:
        return fail("Tu sesión ha caducado. Vuelve a entrar.", 401)
    credential = await read_json(request)
    try:
        passkey = passkeys.register(request, user, credential)
    except passkeys.PasskeyError as exc:
        log.info("Alta biométrica rechazada: %s", exc)
        return fail("No se ha podido activar. Inténtalo de nuevo.", 400)
    if db.scalar(select(Passkey).where(Passkey.credential_id == passkey.credential_id)):
        return fail("Este dispositivo ya estaba activado.", 400)
    db.add(passkey)
    audit(db, request, user.id, "biometria_activada", passkey.label)
    flash(request, "Listo: desde ahora puedes entrar en este dispositivo con tu huella o tu rostro.")
    return {"redirect": "/cuenta"}


@router.post("/cuenta/biometria/{passkey_id}/eliminar", dependencies=[Depends(verify_csrf)])
def remove(passkey_id: int, request: Request, user: User | None = Depends(current_user),
           db: Session = Depends(get_db)):
    if user is None:
        return RedirectResponse("/login", status_code=303)
    passkey = db.get(Passkey, passkey_id)
    if passkey is None or passkey.user_id != user.id:
        raise HTTPException(status_code=404)
    audit(db, request, user.id, "biometria_quitada", passkey.label)
    db.delete(passkey)
    flash(request, "Dispositivo quitado. Ya no se puede entrar desde él con huella o rostro.")
    return RedirectResponse("/cuenta", status_code=303)
