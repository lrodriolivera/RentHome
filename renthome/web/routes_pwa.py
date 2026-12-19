"""App instalable (PWA): manifiesto, service worker y versión de los estáticos.

El service worker se sirve desde la raíz para que su alcance sea toda la web. Lleva dentro la
versión de los estáticos (un resumen de su contenido): al desplegar CSS o JS nuevos cambia el
fichero, el navegador instala el nuevo y borra la caché vieja.

Las páginas no se guardan nunca en el móvil (llevan datos personales y van con no-store): sin
conexión se enseña una página genérica. Solo se guardan CSS, JS, fuentes e iconos.
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse, Response

STATIC = Path(__file__).resolve().parent / "static"
THEME = "#12192f"        # --night
BACKGROUND = "#f4f7fb"   # --paper
router = APIRouter()


@lru_cache(maxsize=1)
def asset_version() -> str:
    digest = hashlib.sha256()
    for path in sorted(STATIC.rglob("*")):
        if path.is_file():
            digest.update(path.relative_to(STATIC).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:12]


MANIFEST = {
    "id": "/",
    "name": "RentHome",
    "short_name": "RentHome",
    "description": "Alquiler de larga duración y vivienda para vivir en un pueblo, cerca de donde estás.",
    "lang": "es",
    "dir": "ltr",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "portrait",
    "background_color": BACKGROUND,
    "theme_color": THEME,
    "categories": ["lifestyle", "utilities"],
    "icons": [
        {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/static/icons/maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        {"src": "/static/icons/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any"},
    ],
    "shortcuts": [
        {"name": "Cerca de mí", "url": "/cerca", "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192"}]},
        {"name": "Pisos", "url": "/pisos", "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192"}]},
        {"name": "Vivir en un pueblo", "url": "/pueblos",
         "icons": [{"src": "/static/icons/icon-192.png", "sizes": "192x192"}]},
    ],
}


@router.get("/manifest.webmanifest", include_in_schema=False)
def manifest() -> JSONResponse:
    return JSONResponse(MANIFEST, media_type="application/manifest+json",
                        headers={"Cache-Control": "public, max-age=3600"})


@router.get("/sw.js", include_in_schema=False)
def service_worker() -> Response:
    source = (STATIC / "js" / "sw.js").read_text(encoding="utf-8").replace("__VERSION__", asset_version())
    return Response(source, media_type="text/javascript",
                    headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})
