"""Servidor MCP en /mcp: deja que un agente (Muse, Muse Code, Claude…) consulte RentHome. Solo lectura.

Transporte Streamable HTTP sin sesiones y con respuestas JSON. Cada petición lleva el token personal en
`Authorization: Bearer`; la cookie de la web no sirve aquí, así que no hay riesgo de CSRF.
"""
from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from . import access_tokens, agent_queries, catalog
from .access_tokens import Access
from .db import session_scope
from .deps import audit
from .models import AuditLog, utcnow
from .security import LoginLimiter

log = logging.getLogger("renthome.web.mcp")
PATH = "/mcp"
CALLS_PER_WINDOW = 60
WINDOW_SECONDS = 60
AUDIT_ACTION = "agente_consulta"
INSTRUCTIONS = (
    "RentHome reúne pisos de alquiler de larga duración de inmobiliarias locales de España, datos de los municipios "
    "(población, 4G, 5G y fibra) y ayudas para irse a vivir a un pueblo. Solo permite consultar. "
    "Da siempre el enlace de la fuente y recuerda confirmar precio y disponibilidad. "
    + agent_queries.UNTRUSTED_NOTE)

ZoneArg = Annotated[str, Field(max_length=80, description="Comunidad autónoma, provincia o isla, p. ej. «Teruel», "
                                                          "«Aragón» o «Ibiza»")]
TownArg = Annotated[str, Field(max_length=120, description="Municipio, p. ej. «Allepuz» o «Allepuz (Teruel)»")]
PriceArg = Annotated[int | None, Field(ge=50, le=50_000, description="Precio máximo en euros al mes")]
RoomsArg = Annotated[int, Field(ge=0, le=10, description="Habitaciones mínimas")]
TypeArg = Annotated[Literal[("", *catalog.PROPERTY_TYPES)], Field(description="Tipo de vivienda; vacío = todos")]
KindArg = Annotated[Literal[("", *catalog.PROGRAM_KINDS)], Field(description="Tipo de ayuda; vacío = todas")]
MobileArg = Annotated[bool, Field(description="Solo municipios donde al menos el 90 % de los hogares tiene 4G o 5G")]
LimitArg = Annotated[int, Field(ge=1, le=agent_queries.MAX_RESULTS, description="Resultados por página")]
PageArg = Annotated[int, Field(ge=1, le=1000, description="Página de resultados")]


def _register(server: MCPServer, call: Callable[[Context, str, Callable[[Session, Access], dict]], dict]) -> None:
    def tool(title: str):
        return server.tool(title=title, annotations=ToolAnnotations(
            title=title, read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False))

    @tool("Buscar pisos en alquiler")
    def buscar_pisos(ctx: Context, zona: ZoneArg = "", municipio: TownArg = "", precio_max: PriceArg = None,
                     habitaciones_min: RoomsArg = 0,
                     metros_min: Annotated[int | None, Field(ge=10, le=2000)] = None, tipo: TypeArg = "",
                     admite_mascotas: Annotated[bool, Field(description="Descarta los que dicen que no admiten")] = False,
                     solo_con_4g_5g: MobileArg = False, limite: LimitArg = 10, pagina: PageArg = 1) -> dict[str, Any]:
        """Pisos de alquiler de larga duración, del más barato al más caro. Si se da municipio, zona no se usa;
        sin ninguno de los dos busca en toda España."""
        return call(ctx, "buscar_pisos", lambda db, who: agent_queries.search_listings(
            db, who.user_id, zone=zona, town=municipio, max_price=precio_max, min_bedrooms=habitaciones_min,
            min_size=metros_min, property_type=tipo, pets=admite_mascotas, mobile=solo_con_4g_5g, limit=limite,
            page=pagina))

    @tool("Ver un piso")
    def ver_piso(ctx: Context, id: Annotated[int, Field(ge=1, description="id que devuelven las búsquedas")]) -> dict[str, Any]:
        """Ficha completa de un piso: características, requisitos detectados, texto del anuncio y enlace original."""
        return call(ctx, "ver_piso", lambda db, who: agent_queries.listing_detail(db, id))

    @tool("Buscar pisos cerca de un lugar")
    def pisos_cerca(ctx: Context, municipio: TownArg = "",
                    latitud: Annotated[float | None, Field(ge=-90, le=90)] = None,
                    longitud: Annotated[float | None, Field(ge=-180, le=180)] = None,
                    radio_km: Annotated[int, Field(ge=1, le=100)] = 25, precio_max: PriceArg = None,
                    habitaciones_min: RoomsArg = 0, tipo: TypeArg = "", solo_con_4g_5g: MobileArg = False,
                    limite: LimitArg = 10, pagina: PageArg = 1) -> dict[str, Any]:
        """Pisos alrededor de un municipio o de unas coordenadas, del más cercano al más lejano.
        Es preferible usar el municipio: las coordenadas se redondean a 1 km y no se guardan."""
        return call(ctx, "pisos_cerca", lambda db, who: agent_queries.listings_near(
            db, who.user_id, town=municipio, lat=latitud, lon=longitud, radius=radio_km, max_price=precio_max,
            min_bedrooms=habitaciones_min, property_type=tipo, mobile=solo_con_4g_5g, limit=limite, page=pagina))

    @tool("Buscar municipios")
    def buscar_municipios(ctx: Context, texto: Annotated[str, Field(max_length=80, description="Nombre o parte")] = "",
                          zona: ZoneArg = "", habitantes_max: Annotated[int | None, Field(ge=1)] = None,
                          solo_con_4g_5g: MobileArg = False,
                          solo_con_pisos: Annotated[bool, Field(description="Solo donde hay pisos en alquiler ahora")] = False,
                          limite: LimitArg = 10, pagina: PageArg = 1) -> dict[str, Any]:
        """Municipios de España por nombre o zona, con población, cobertura 4G, 5G y fibra, y pisos disponibles."""
        return call(ctx, "buscar_municipios", lambda db, who: agent_queries.search_towns(
            db, text=texto, zone=zona, max_population=habitantes_max, mobile=solo_con_4g_5g,
            with_listings=solo_con_pisos, limit=limite, page=pagina))

    @tool("Ver un municipio")
    def ver_municipio(ctx: Context, municipio: Annotated[str, Field(min_length=2, max_length=120)]) -> dict[str, Any]:
        """Ficha de un municipio: población, cobertura, pisos en alquiler y ayudas que se aplican a quien se muda allí."""
        return call(ctx, "ver_municipio", lambda db, who: agent_queries.town_detail(db, who.user_id, municipio))

    @tool("Buscar ayudas para vivir en un pueblo")
    def buscar_ayudas(ctx: Context, zona: ZoneArg = "", municipio: TownArg = "", tipo: KindArg = "",
                      texto: Annotated[str, Field(max_length=80)] = "", limite: LimitArg = 10,
                      pagina: PageArg = 1) -> dict[str, Any]:
        """Viviendas municipales, ayudas, ventajas fiscales y programas de acogida, con requisitos y plazo.
        No tiene en cuenta el perfil de la persona: comprueba con ella edad, hijos y empadronamiento."""
        return call(ctx, "buscar_ayudas", lambda db, who: agent_queries.search_programs(
            db, who.user_id, zone=zona, town=municipio, kind=tipo, text=texto, limit=limite, page=pagina))


def _log_use(db: Session, request: Request, who: Access, tool: str) -> None:
    """Una línea por agente, herramienta y día. Lo que se busca no se registra."""
    detail = f"agente {who.token_id}: {tool}"
    since = utcnow() - dt.timedelta(days=1)
    seen = db.scalar(select(AuditLog.id).where(AuditLog.user_id == who.user_id, AuditLog.action == AUDIT_ACTION,
                                               AuditLog.detail == detail, AuditLog.at > since).limit(1))
    if seen is None:
        audit(db, request, who.user_id, AUDIT_ACTION, detail)


def _error(status: int, message: str, **headers: str) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status,
                        headers={name.replace("_", "-"): value for name, value in headers.items()})


class McpEndpoint:
    """Aplicación ASGI de /mcp: comprueba token y límite antes de pasar la petición al SDK."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory
        # mismo contador que el del acceso, aquí con todas las peticiones de cada token
        self._limiter = LoginLimiter(max_failures=CALLS_PER_WINDOW, window=WINDOW_SECONDS)
        server = MCPServer("RentHome", title="RentHome", instructions=INSTRUCTIONS, version="1.0.0",
                           subscriptions=False)
        _register(server, self._call)
        # la protección contra DNS rebinding es para servidores locales sin autenticación; aquí manda el token
        server.streamable_http_app(json_response=True, stateless_http=True, transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=False))
        self._manager = server.session_manager

    def run(self) -> AbstractAsyncContextManager[None]:
        return self._manager.run()

    def route(self) -> Route:
        return Route(PATH, endpoint=self, include_in_schema=False)

    def _authenticate(self, authorization: str) -> Access | None:
        scheme, _, plain = authorization.partition(" ")
        if scheme.lower() != "bearer":
            return None
        for db in session_scope(self._sessions):
            access = access_tokens.check(db, plain.strip())
        return access

    def _call(self, ctx: Context, tool: str, action: Callable[[Session, Access], dict]) -> dict:
        request: Request = ctx.request_context.request
        who: Access = request.state.agent
        try:
            for db in session_scope(self._sessions):
                result = action(db, who)
                _log_use(db, request, who, tool)    # al final: escribir bloquea SQLite hasta el commit
        except agent_queries.QueryError as exc:
            raise ToolError(str(exc)) from exc
        return result

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            access = await run_in_threadpool(self._authenticate, Headers(scope=scope).get("authorization", ""))
        except SQLAlchemyError:     # p. ej. base ocupada: que el agente reciba JSON y no la página de error
            log.exception("No se ha podido comprobar el token")
            await _error(503, "Servicio ocupado. Inténtalo en un momento.", Retry_After="5")(scope, receive, send)
            return
        if access is None:
            response = _error(401, "Token no válido o caducado. Crea uno en Cuenta → Agentes de IA.",
                              WWW_Authenticate='Bearer realm="RentHome"')
        elif self._limiter.is_blocked(key := f"token:{access.token_id}"):
            response = _error(429, "Demasiadas consultas. Espera un minuto.", Retry_After=str(WINDOW_SECONDS))
        elif scope["method"] != "POST":     # sin sesiones no hay canal de avisos (GET) ni nada que cerrar (DELETE)
            response = _error(405, "Usa POST.", Allow="POST")
        else:
            self._limiter.record_failure(key)
            scope.setdefault("state", {})["agent"] = access
            await self._manager.asgi_app(scope, receive, send)
            return
        await response(scope, receive, send)


def build(session_factory: sessionmaker[Session]) -> McpEndpoint:
    return McpEndpoint(session_factory)
