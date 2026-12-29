"""Tokens personales para agentes externos: crear, comprobar y caducar."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import security
from .models import AccessToken, User, utcnow

PREFIX = "rh_"                       # para reconocerlo si se filtra en un registro o un repositorio
SCOPE_READ = "read"
SCOPE_WRITE = "write"                # además de consultar, guardar y descartar pisos
SCOPES = (SCOPE_READ, SCOPE_WRITE)
MAX_PER_USER = 5
MAX_LABEL = 40
MAX_TOKEN_LENGTH = 200
DURATIONS: dict[str, str] = {"30": "30 días", "90": "3 meses", "365": "1 año"}
DEFAULT_DURATION = "30"
LAST_USED_STEP = dt.timedelta(minutes=5)   # no se escribe en la base en cada petición


@dataclass(frozen=True)
class Access:
    """Quién llama. No lleva el objeto User: la petición abre su propia sesión de base de datos."""
    user_id: int
    token_id: int
    label: str
    can_write: bool = False


def issue(user: User, label: str, days: int, can_write: bool = False) -> tuple[AccessToken, str]:
    """(fila para guardar, token en claro). El token en claro solo se puede enseñar ahora."""
    plain = PREFIX + security.new_token()
    row = AccessToken(user_id=user.id, token_hash=security.token_hash(plain), label=label,
                      scope=SCOPE_WRITE if can_write else SCOPE_READ, expires_at=utcnow() + dt.timedelta(days=days))
    return row, plain


def check(db: Session, plain: str) -> Access | None:
    """El acceso que corresponde al token, o None si no existe, ha caducado o la cuenta está desactivada."""
    if not plain.startswith(PREFIX) or len(plain) > MAX_TOKEN_LENGTH:
        return None
    row = db.scalar(select(AccessToken).where(AccessToken.token_hash == security.token_hash(plain)))
    now = utcnow()
    if row is None or row.expires_at <= now or row.scope not in SCOPES:
        return None
    user = db.get(User, row.user_id)
    if user is None or not user.is_active:
        return None
    if row.last_used_at is None or now - row.last_used_at > LAST_USED_STEP:
        row.last_used_at = now
    return Access(user_id=user.id, token_id=row.id, label=row.label, can_write=row.scope == SCOPE_WRITE)
