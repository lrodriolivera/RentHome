"""Acceso con la biometría del dispositivo (huella, rostro) mediante WebAuthn.

El servidor nunca ve la huella ni el rostro: el móvil los comprueba y firma un reto
con una clave privada que no sale de él. Aquí solo se guarda la clave pública.
"""
from __future__ import annotations

import json
import time
from urllib.parse import urlsplit

import webauthn
from fastapi import Request
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorAttachment,
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .models import Passkey, User

RP_NAME = "RentHome"
CHALLENGE_SECONDS = 300
MAX_PER_USER = 8
SESSION_KEY = "wa"
REGISTER, LOGIN = "alta", "acceso"
DEVICES = (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Macintosh", "Mac"),
           ("Windows", "Windows"), ("Linux", "Linux"))


class PasskeyError(Exception):
    """La respuesta del dispositivo no es válida o el reto ha caducado."""


def relying_party(request: Request) -> tuple[str, str]:
    """(dominio, origen) contra los que el navegador firma. Con RENTHOME_BASE_URL, los de esa dirección."""
    base = request.app.state.settings.base_url
    if base:
        parts = urlsplit(base)
        return parts.hostname or "", f"{parts.scheme}://{parts.netloc}"
    return request.url.hostname or "", f"{request.url.scheme}://{request.url.netloc}"


def device_label(user_agent: str) -> str:
    return next((label for marker, label in DEVICES if marker in user_agent), "Dispositivo")


def credential_id(credential: dict) -> bytes:
    try:
        return base64url_to_bytes(str(credential["id"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise PasskeyError("credencial sin identificador") from exc


def _remember(request: Request, purpose: str, challenge: bytes) -> None:
    request.session[SESSION_KEY] = {"p": purpose, "c": bytes_to_base64url(challenge), "t": int(time.time())}


def _take_challenge(request: Request, purpose: str) -> bytes:
    """El reto vale una sola vez y pocos minutos."""
    saved = request.session.pop(SESSION_KEY, None)
    if not saved or saved.get("p") != purpose or time.time() - saved.get("t", 0) > CHALLENGE_SECONDS:
        raise PasskeyError("reto caducado")
    return base64url_to_bytes(saved["c"])


def registration_options(request: Request, user: User) -> dict:
    rp_id, _origin = relying_party(request)
    options = webauthn.generate_registration_options(
        rp_id=rp_id, rp_name=RP_NAME, user_id=str(user.id).encode(), user_name=user.email,
        user_display_name=user.name or user.email,
        # el lector del propio dispositivo, con la credencial guardada en él para entrar sin escribir el email
        authenticator_selection=AuthenticatorSelectionCriteria(
            authenticator_attachment=AuthenticatorAttachment.PLATFORM,
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=p.credential_id) for p in user.passkeys],
    )
    _remember(request, REGISTER, options.challenge)
    return json.loads(webauthn.options_to_json(options))


def register(request: Request, user: User, credential: dict) -> Passkey:
    rp_id, origin = relying_party(request)
    challenge = _take_challenge(request, REGISTER)
    try:
        verified = webauthn.verify_registration_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
            require_user_verification=True)
    except (WebAuthnException, ValueError, KeyError, TypeError) as exc:
        raise PasskeyError(str(exc)) from exc
    return Passkey(user_id=user.id, credential_id=verified.credential_id, public_key=verified.credential_public_key,
                   sign_count=verified.sign_count, label=device_label(request.headers.get("user-agent", "")))


def authentication_options(request: Request) -> dict:
    rp_id, _origin = relying_party(request)
    options = webauthn.generate_authentication_options(
        rp_id=rp_id, user_verification=UserVerificationRequirement.REQUIRED)
    _remember(request, LOGIN, options.challenge)
    return json.loads(webauthn.options_to_json(options))


def authenticate(request: Request, passkey: Passkey, credential: dict) -> int:
    """Comprueba la firma y devuelve el nuevo contador de usos."""
    rp_id, origin = relying_party(request)
    challenge = _take_challenge(request, LOGIN)
    try:
        verified = webauthn.verify_authentication_response(
            credential=credential, expected_challenge=challenge, expected_rp_id=rp_id, expected_origin=origin,
            credential_public_key=passkey.public_key, credential_current_sign_count=passkey.sign_count,
            require_user_verification=True)
    except (WebAuthnException, ValueError, KeyError, TypeError) as exc:
        raise PasskeyError(str(exc)) from exc
    return verified.new_sign_count
