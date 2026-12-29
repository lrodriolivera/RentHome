"""Tareas de administración desde la terminal.

    python -m renthome.web.cli crear-admin EMAIL [NOMBRE]
    python -m renthome.web.cli actualizar-municipios     # padrón del INE (se publica cada año)

La contraseña se pide por teclado (o se lee de la variable RENTHOME_ADMIN_PASSWORD).
"""
from __future__ import annotations

import argparse
import csv
import getpass
import os
import sys

from sqlalchemy import select

from . import security, territory
from .config import PRIVACY_VERSION, load_settings
from .db import Base, make_engine, make_session_factory
from .models import Profile, SearchPreference, User, utcnow


def create_admin(email: str, name: str, password: str) -> str:
    problem = security.password_problem(password)
    if problem:
        raise SystemExit(problem)
    settings = load_settings()
    engine = make_engine(settings.db_path)
    Base.metadata.create_all(engine)
    with make_session_factory(engine)() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user is None:
            user = User(email=email, name=name, password_hash="", consent_at=utcnow(),
                        consent_version=PRIVACY_VERSION)
            user.profile = Profile()
            user.preference = SearchPreference()
            db.add(user)
            result = "creado"
        else:
            result = "actualizado"
        user.role = "admin"
        user.is_active = True
        user.password_hash = security.hash_password(password)
        user.session_version = (user.session_version or 0) + 1
        user.access_tokens.clear()
        db.commit()
    return result


INE_POPULATION_URL = "https://servicios.ine.es/wstempus/js/ES/DATOS_TABLA/29005?nult=1&tip=AM"


def update_municipalities() -> int:
    """Descarga el último padrón municipal del INE y reescribe data/municipios.csv. Devuelve cuántos."""
    import requests
    response = requests.get(INE_POPULATION_URL, timeout=180, headers={"User-Agent": "RentHome/2.0"})
    response.raise_for_status()
    rows: dict[str, tuple[str, int]] = {}
    for series in response.json():
        meta = {m.get("T3_Variable"): m for m in series.get("MetaData") or []}
        town = meta.get("Municipios")
        total = meta.get("Sexo", {}).get("Codigo") == "0" and meta.get("Tamaño de los municipios", {}).get("Codigo") == "0"
        if not total or not town or len(town.get("Codigo", "")) != 5 or not series.get("Data"):
            continue
        rows[town["Codigo"]] = (town["Nombre"], int(series["Data"][0]["Valor"]))
    if len(rows) < 8000:   # algo raro en la respuesta: mejor no tocar el archivo
        raise SystemExit(f"El INE solo devolvió {len(rows)} municipios; no se actualiza.")
    with territory.DATA_FILE.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["ine", "nombre", "habitantes"])
        for code in sorted(rows):
            writer.writerow([code, *rows[code]])
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="renthome.web.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    admin = sub.add_parser("crear-admin", help="crea o actualiza una cuenta de administrador")
    admin.add_argument("email")
    admin.add_argument("nombre", nargs="?", default="Administrador")
    sub.add_parser("actualizar-municipios", help="descarga el padrón municipal más reciente del INE")
    args = parser.parse_args(argv)
    if args.command == "actualizar-municipios":
        sys.stdout.write(f"{update_municipalities()} municipios actualizados en {territory.DATA_FILE}.\n")
        return 0

    password = os.environ.get("RENTHOME_ADMIN_PASSWORD") or getpass.getpass("Contraseña: ")
    result = create_admin(args.email.strip().lower(), args.nombre, password)
    sys.stdout.write(f"Administrador {args.email} {result}.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
