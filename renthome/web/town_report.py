"""Informe de cómo es un municipio: qué hay, Wikipedia, fotos y un resumen para decidir.

Es el mismo informe que «Explorar la zona» de un piso, pero centrado en el pueblo. No hace falta
buscarlo en el mapa: se usa el punto del municipio de `nearby.coordinates()`.
"""
from __future__ import annotations

import datetime as dt
import json
import logging

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from . import area_report, catalog, nearby, territory
from .ai import LLM, LLMUnavailable
from .area_sources import ESSENTIALS, FURTHER_RADII_M, AreaSources, SourceError
from .models import TownReport, utcnow

log = logging.getLogger("renthome.area")
PENDING = ("queued", "running")
UNKNOWN_AREA = ""                 # radio estándar de las fuentes: no es una gran ciudad

STORY_SYSTEM = """Eres un asesor local que ayuda a alguien a decidir si irse a vivir todo el año a un municipio de
España. Con los DATOS DEL MUNICIPIO descríbelo en español, de forma práctica y honesta.
Reglas: usa solo los datos dados y hechos generales muy conocidos del municipio; no inventes nombres, distancias,
horarios ni servicios; si un dato falta, dilo. Las distancias son en línea recta desde el centro del pueblo. Los datos
de OpenStreetMap pueden estar incompletos, sobre todo en pueblos pequeños: si una categoría sale a 0, di que no aparece
en el mapa (no afirmes que no existe). Si algo no está en el pueblo pero los datos dicen dónde queda lo más cercano,
dilo con su nombre y su distancia. Ten en cuenta el tamaño del municipio. Responde SOLO JSON:
{"resumen": "2-3 frases", "ambiente": "cómo es vivir allí todo el año", "servicios": "compras, salud, colegios",
 "transporte": "transporte público y accesos", "ocio": "ocio, naturaleza, deporte",
 "a_favor": ["hasta 4 puntos"], "a_tener_en_cuenta": ["hasta 4 puntos"]}"""


def label(town: territory.Municipality) -> str:
    return f"{town.name}, {town.province_name}"


def gather(sources: AreaSources, town: territory.Municipality, point: tuple[float, float]) -> dict:
    """Datos públicos del municipio. Cada fuente se añade si responde."""
    lat, lon = point
    facts: dict = {"label": label(town), "pois": {}, "further": {}, "wiki": None, "photos": [], "missing": []}

    def beyond_town() -> dict:
        """Lo esencial que no está en el pueblo: dónde queda lo más cercano."""
        absent = [key for key in ESSENTIALS if facts["pois"] and not facts["pois"].get(key, {}).get("count")]
        return sources.further(lat, lon, absent) if absent else {}

    steps = (("pois", "servicios cercanos", lambda: sources.nearby(lat, lon, UNKNOWN_AREA)),
             ("further", "servicios de la comarca", beyond_town),
             ("wiki", "Wikipedia", lambda: sources.wikipedia(lat, lon, [town.name, *sorted(territory.names(town))])),
             ("photos", "fotos", lambda: sources.photos(lat, lon, UNKNOWN_AREA)))
    for key, name, fetch in steps:
        try:
            facts[key] = fetch() or facts[key]
        except SourceError as exc:
            log.info("Informe de municipio: %s no disponible (%s)", name, exc)
            facts["missing"].append(name)
    return facts


def prompt(town: territory.Municipality, facts: dict) -> str:
    lines = [f"Municipio: {town.name} ({town.province_name}, {catalog.REGIONS.get(town.region, '')})",
             f"Población: {town.population} habitantes ({town.size})", ""]
    lines += area_report.facts_lines(facts)
    further = facts.get("further") or {}
    if further:
        lines += ["", "No están en el pueblo; lo más cercano en la comarca (en línea recta, por carretera es más):"]
        lines += [f"- {info['label']}: {info['nearest'][0]['name']} a {info['nearest'][0]['distance_m'] / 1000:.1f} km"
                  for info in further.values()]
    searched = [key for key in ESSENTIALS if not (facts.get("pois") or {}).get(key, {}).get("count") and key not in further]
    if facts.get("pois") and searched:
        lines += ["", f"Buscado hasta {FURTHER_RADII_M[-1] // 1000} km sin aparecer en el mapa: "
                      + ", ".join(area_report.CATEGORIES[key][0].lower() for key in searched)]
    return "DATOS DEL MUNICIPIO\n" + "\n".join(lines)


def run(factory: sessionmaker, report_id: int, sources: AreaSources, llm: LLM | None) -> None:
    with factory() as db:
        report = db.get(TownReport, report_id)
        town = territory.get(report.town_code) if report else None
        if report is None:
            return
        reusable = report.facts_json if utcnow() - report.updated_at < dt.timedelta(days=area_report.CACHE_DAYS) \
            and not report.story_json else ""
        report.status, report.error, report.updated_at = "running", "", utcnow()
        db.commit()
    point = nearby.coordinates().get(town.code) if town else None
    values: dict = {"error": ""}
    try:
        if town is None or point is None:
            raise LookupError("No tenemos la ubicación de este municipio.")
        # si solo faltaba el resumen de la IA, los datos ya reunidos se aprovechan
        facts = json.loads(reusable) if reusable else gather(sources, town, point)
        story = None
        if llm is not None:
            try:
                story = area_report.ask_story(llm, STORY_SYSTEM, prompt(town, facts))
            except LLMUnavailable as exc:
                log.info("Informe de municipio sin resumen: %s", exc)
        if story is None:
            values["error"] = "El resumen de la IA no está disponible ahora; se muestran los datos del municipio."
        values.update(status="done", lat=point[0], lon=point[1], facts_json=json.dumps(facts, ensure_ascii=False),
                      story_json=json.dumps(story, ensure_ascii=False) if story else "")
    except LookupError as exc:
        values.update(status="failed", error=str(exc))
    except Exception as exc:  # una fuente rara no debe dejar el informe colgado
        log.exception("Fallo preparando el informe del municipio %s", report_id)
        values.update(status="failed", error=f"Error inesperado ({exc.__class__.__name__}). Prueba más tarde.")
    with factory() as db:
        report = db.get(TownReport, report_id)
        if report is None:
            return
        for field, value in values.items():
            setattr(report, field, value[:200] if field == "error" else value)
        report.updated_at = utcnow()
        db.commit()


def submit(runner: area_report.AreaReportRunner, report_id: int) -> None:
    runner.submit_job(run, runner.factory, report_id, runner.sources, runner.llm)


def resume(runner: area_report.AreaReportRunner) -> None:
    """Tras un reinicio, retoma los informes que quedaron a medias."""
    with runner.factory() as db:
        pending = list(db.scalars(select(TownReport.id).where(TownReport.status.in_(PENDING))))
    for report_id in pending:
        submit(runner, report_id)
