"""Listas cerradas que usan los formularios (clave → texto)."""
from __future__ import annotations

from . import territory

# Zonas de búsqueda: las heredadas (islas de Baleares, Barcelona ciudad y área metropolitana) y
# una por provincia en el resto de España. Ver territory.py.
AREAS: dict[str, str] = territory.area_options()
REGIONS: dict[str, str] = territory.REGIONS

PROPERTY_TYPES: dict[str, str] = {
    "piso": "Piso / apartamento",
    "atico": "Ático",
    "duplex": "Dúplex",
    "casa": "Casa / chalet",
    "adosado": "Adosado",
    "estudio": "Estudio",
}

FURNISHED: dict[str, str] = {"any": "Me da igual", "yes": "Amueblado", "no": "Sin amueblar"}

# servicios que se pueden pedir cerca del piso (claves = categorías de area_sources, salvo «transporte»,
# que agrupa bus, tren/metro/tranvía y ferri)
SERVICES: dict[str, str] = {
    "super": "Supermercado", "farmacia": "Farmacia", "salud": "Centro de salud o clínica",
    "educacion": "Colegio o guardería", "transporte": "Transporte público", "playas": "Playa",
    "parques": "Parque", "restaurantes": "Restaurantes y cafés", "deporte": "Gimnasio o polideportivo",
    "ocio": "Cine, teatro o biblioteca",
}
SERVICE_SHORT: dict[str, str] = {
    "super": "súper", "farmacia": "farmacia", "salud": "centro de salud", "educacion": "colegio",
    "transporte": "transporte público", "playas": "playa", "parques": "parque", "restaurantes": "restaurantes",
    "deporte": "gimnasio", "ocio": "ocio",
}

ID_TYPES: dict[str, str] = {"dni": "DNI", "nie": "NIE", "pasaporte": "Pasaporte"}

EMPLOYMENT: dict[str, str] = {
    "indefinido": "Cuenta ajena · contrato indefinido",
    "temporal": "Cuenta ajena · contrato temporal",
    "fijo_discontinuo": "Fijo discontinuo",
    "autonomo": "Autónomo/a",
    "funcionario": "Funcionario/a",
    "pensionista": "Pensionista",
    "estudiante": "Estudiante",
    "desempleado": "En búsqueda de empleo",
}

# Documentación habitual para un alquiler de larga duración en España
DOCUMENT_KINDS: dict[str, str] = {
    "identidad": "DNI, NIE o pasaporte",
    "contrato": "Contrato de trabajo",
    "nominas": "Últimas nóminas",
    "renta": "Declaración de la renta (IRPF)",
    "vida_laboral": "Informe de vida laboral",
    "autonomo": "Autónomos: modelos 130 / 303 o recibo de cuota",
    "solvencia": "Justificante bancario o de ahorros",
    "referencias": "Referencias de un arrendador anterior",
    "aval": "Documentación del avalista",
    "otros": "Otros",
}

# Población máxima del municipio («solo pueblos de menos de…»)
POPULATION_LIMITS: dict[str, str] = {
    "": "Cualquier tamaño", "50000": "Menos de 50.000 hab.", "20000": "Menos de 20.000 hab.",
    "10000": "Menos de 10.000 hab.", "5000": "Menos de 5.000 hab.", "1000": "Menos de 1.000 hab.",
}

# Oportunidades para vivir en un pueblo (programas, ayudas, viviendas municipales…)
PROGRAM_KINDS: dict[str, str] = {
    "vivienda_municipal": "Vivienda municipal", "ayuda_vivienda": "Ayuda para vivienda",
    "ayuda_traslado": "Ayuda por trasladarse", "fiscal": "Ventaja fiscal", "empleo": "Empleo",
    "plataforma": "Programa de acogida", "bolsa_vivienda": "Bolsa de vivienda",
}
PROGRAM_LEVELS: dict[str, str] = {
    "estatal": "Estatal", "autonomico": "Autonómico", "provincial": "Provincial", "comarcal": "Comarcal",
    "municipal": "Municipal", "asociacion": "Asociación o plataforma",
}
PROGRAM_STATUS: dict[str, str] = {
    "abierto": "Plazo abierto", "vigente": "En vigor", "recurrente": "Se convoca cada año",
    "no_verificado": "Sin confirmar", "cerrado": "Cerrado", "descartado": "Descartado",
}
NEWCOMER: dict[str, str] = {"yes": "Admite recién llegados", "no": "Exige empadronamiento previo",
                            "unknown": "Sin datos sobre empadronamiento previo"}
