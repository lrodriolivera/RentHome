"""Lo que un agente externo puede cambiar: guardar un piso, descartarlo o quitar esa marca. Nada más.

Solo con un token creado con ese permiso. Los descartes se ven y se deshacen en «Guardados», y el agente nunca borra un
borrador de mensaje ni el registro de un contacto.
"""
from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from .agent_queries import QueryError, clean
from .models import Listing, UserListing, visible_listing

SAVED, HIDDEN, NONE = "saved", "hidden", ""
_LABELS = {SAVED: "guardado", HIDDEN: "descartado", NONE: "sin marcar"}


def _result(listing: Listing, state: str) -> dict:
    return {"id": listing.id, "titulo": clean(listing.title, 200), "enlace": listing.url, "estado": _LABELS[state]}


def mark_listing(db: Session, user_id: int, listing_id: int, state: str) -> dict:
    """Guarda o descarta un piso visible. Repetirlo no cambia nada; el borrador, si lo hay, se conserva."""
    listing = db.scalar(select(Listing).where(Listing.id == listing_id, visible_listing()))
    if listing is None:
        raise QueryError("Ese piso no existe o ya no está disponible.")
    # en una sola orden: dos llamadas a la vez con el mismo piso no chocan
    db.execute(insert(UserListing).values(user_id=user_id, listing_id=listing_id, state=state)
               .on_conflict_do_update(index_elements=["user_id", "listing_id"], set_={"state": state}))
    return _result(listing, state)


def unmark_listing(db: Session, user_id: int, listing_id: int) -> dict:
    """Quita la marca de guardado o descartado, también si el anuncio ya no está publicado."""
    # la condición va en el propio borrado: si la web guarda un borrador a la vez, no se pierde
    removed = db.execute(delete(UserListing).where(
        UserListing.user_id == user_id, UserListing.listing_id == listing_id,
        UserListing.draft_message_enc.is_(None), UserListing.contacted_at.is_(None))).rowcount
    if not removed:     # un solo mensaje: no revela si hay un borrador o un contacto
        raise QueryError("Ese piso no tiene marca, o solo se puede quitar desde RentHome.")
    return _result(db.get(Listing, listing_id), NONE)
