"""Criterios de búsqueda: lectura del formulario y resumen legible."""
from __future__ import annotations

from . import catalog, coverage, forms, territory

CRITERIA_FIELDS = ("areas", "zones", "property_types", "max_price", "min_bedrooms", "preferred_bedrooms",
                   "min_size_m2", "furnished", "needs_pets_allowed", "needs_parking", "needs_elevator",
                   "wants_terrace", "wanted_services", "services_required", "regions", "all_spain", "municipalities",
                   "max_population", "needs_mobile")
MAX_MUNICIPALITIES = 25


def read_form(form) -> dict:
    """Valida los campos comunes de una búsqueda. Lanza forms.FormError."""
    values = {
        "areas": forms.choices(form, "areas", catalog.AREAS),
        "zones": forms.text(form, "zones", 300),
        "property_types": forms.choices(form, "property_types", catalog.PROPERTY_TYPES),
        "max_price": forms.integer(form, "max_price", 200, 50_000),
        "min_bedrooms": forms.integer(form, "min_bedrooms", 0, 10, default=1),
        "preferred_bedrooms": forms.integer(form, "preferred_bedrooms", 0, 10),
        "min_size_m2": forms.integer(form, "min_size_m2", 10, 2000),
        "furnished": forms.choice(form, "furnished", catalog.FURNISHED, default="any"),
        "needs_pets_allowed": forms.flag(form, "needs_pets_allowed"),
        "needs_parking": forms.flag(form, "needs_parking"),
        "needs_elevator": forms.flag(form, "needs_elevator"),
        "wants_terrace": forms.flag(form, "wants_terrace"),
        "wanted_services": forms.choices(form, "wanted_services", catalog.SERVICES) or None,
        "services_required": forms.flag(form, "services_required"),
        "regions": forms.choices(form, "regions", catalog.REGIONS) or None,
        "all_spain": forms.flag(form, "all_spain") or None,
        "municipalities": read_municipalities(str(form.get("municipalities") or "")) or None,
        "max_population": int(forms.choice(form, "max_population", catalog.POPULATION_LIMITS) or 0) or None,
        "needs_mobile": forms.flag(form, "needs_mobile") or None,
    }
    if not (values["areas"] or values["regions"] or values["all_spain"] or values["municipalities"]):
        raise forms.FormError("Elige al menos una zona, una comunidad, un municipio o «Toda España».")
    return values


def read_municipalities(raw: str) -> str:
    """«Allepuz, Cangas del Narcea (Asturias)» → códigos INE. Lanza FormError si alguno no existe."""
    codes, unknown = [], []
    for part in [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]:
        town = territory.resolve(part)
        if town is None:
            unknown.append(part)
        elif town.code not in codes:
            codes.append(town.code)
    if unknown:
        raise forms.FormError(f"No encuentro estos municipios: {', '.join(unknown[:5])}. "
                              "Elige uno de la lista que aparece al escribir.")
    if len(codes) > MAX_MUNICIPALITIES:
        raise forms.FormError(f"Como máximo {MAX_MUNICIPALITIES} municipios.")
    return ",".join(codes)


def municipality_codes(criteria) -> list[str]:
    return [c for c in (getattr(criteria, "municipalities", "") or "").split(",") if territory.get(c)]


def municipality_names(criteria) -> str:
    """Para volver a pintar el campo del formulario."""
    return ", ".join(territory.get(c).label for c in municipality_codes(criteria))  # type: ignore[union-attr]


def needs_mobile(criteria) -> bool:
    """La persona solo quiere municipios con buena cobertura móvil (teletrabajo)."""
    return bool(getattr(criteria, "needs_mobile", False))


def mobile_fails(criteria, town: territory.Municipality | None) -> bool:
    """True si se exige 4G o 5G y el municipio, que se conoce, no llega al mínimo."""
    return needs_mobile(criteria) and town is not None and not coverage.mobile_ok(town.code)


def region_keys(criteria) -> list[str]:
    return [r for r in (getattr(criteria, "regions", "") or "").split(",") if r in catalog.REGIONS]


def is_national(criteria) -> bool:
    return bool(getattr(criteria, "all_spain", False))


def search_areas(criteria) -> list[str] | None:
    """Zonas que cubre la búsqueda (las elegidas, las de sus comunidades y las de sus municipios).

    None = toda España.
    """
    if criteria is None:
        return []
    if is_national(criteria):
        return None
    areas = set(area_keys(criteria))
    for region in region_keys(criteria):
        areas.update(territory.region_areas(region))
    for code in municipality_codes(criteria):
        areas.add(territory.get(code).area)  # type: ignore[union-attr]
    return sorted(areas)


def has_territory(criteria) -> bool:
    return criteria is not None and (is_national(criteria) or bool(search_areas(criteria)))


def copy(source, target) -> None:
    for field in CRITERIA_FIELDS:
        setattr(target, field, getattr(source, field))


def wanted_services(criteria) -> list[str]:
    return [s for s in (getattr(criteria, "wanted_services", "") or "").split(",") if s in catalog.SERVICES]


def _join(words: list[str]) -> str:
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} y {words[-1]}"


def area_keys(criteria) -> list[str]:
    return [a for a in (criteria.areas or "").split(",") if a]


def summary(criteria) -> str:
    """Una línea: 'Ibiza, Mallorca · hasta 2.000 € · 2+ hab.'"""
    parts = [_where(criteria)]
    if getattr(criteria, "max_population", None):
        parts.append("pueblos de menos de " + f"{criteria.max_population:,}".replace(",", ".") + " hab.")
    if needs_mobile(criteria):
        parts.append("con 4G o 5G")
    if criteria.max_price:
        parts.append("hasta " + f"{criteria.max_price:,}".replace(",", ".") + " €")
    parts.append("estudios incluidos" if criteria.min_bedrooms == 0 else f"{criteria.min_bedrooms}+ hab.")
    types = [catalog.PROPERTY_TYPES[t].split(" /")[0].lower() for t in (criteria.property_types or "").split(",")
             if t in catalog.PROPERTY_TYPES]
    if types:
        parts.append(", ".join(types))
    services = [catalog.SERVICE_SHORT[s] for s in wanted_services(criteria)]
    if services:
        parts.append(f"{'solo' if criteria.services_required else 'mejor'} con {_join(services)} cerca")
    return " · ".join(parts)


def _where(criteria) -> str:
    if is_national(criteria):
        return "Toda España"
    names = [catalog.REGIONS[r] for r in region_keys(criteria)]
    covered = {a for r in region_keys(criteria) for a in territory.region_areas(r)}
    names += [catalog.AREAS[a] for a in area_keys(criteria) if a in catalog.AREAS and a not in covered]
    names += [territory.get(c).name for c in municipality_codes(criteria)]  # type: ignore[union-attr]
    if len(names) > 4:
        return f"{', '.join(names[:3])} y {len(names) - 3} más"
    return ", ".join(names) or "Sin zona"
