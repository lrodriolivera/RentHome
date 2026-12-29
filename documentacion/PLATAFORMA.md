# RentHome — plataforma multiusuario

Buscador privado de **alquiler de larga duración** en **toda España** —empezó por Baleares y Barcelona—
que lee directamente las webs de **inmobiliarias locales** (nunca portales como Idealista o Fotocasa), y
guía para **irse a vivir a un pueblo**: viviendas municipales, ayudas, ventajas fiscales y programas de acogida.

## Qué hace

| Para quien busca piso | Para el administrador |
|---|---|
| Cuenta solo por invitación | Invitar, desactivar y eliminar usuarios |
| Perfil de inquilino con lo que piden las inmobiliarias | Alta, edición y pausa de inmobiliarias |
| Documentos cifrados (DNI, nóminas, contrato…) | Rastreo manual y estado de cada web |
| Búsqueda principal + búsquedas guardadas con avisos | Candidatas descubiertas cada semana, para aprobar |
| Botón «Buscar ahora», guardar y descartar pisos | Registro de actividad |
| IA local: resumen del anuncio, requisitos, alertas, encaje y borrador de mensaje | |
| Descargar o borrar todos sus datos (RGPD) | |
| «Cerca de mí»: pisos, viviendas municipales y pueblos alrededor del GPS del móvil o de un pueblo | |
| App instalable en el móvil (PWA), con barra de pestañas abajo | |

### App en el móvil y «Cerca de mí»

- **PWA**: `/manifest.webmanifest` y `/sw.js` (`routes_pwa.py`). El service worker guarda solo CSS, JS,
  fuentes e iconos; las páginas no se guardan nunca (llevan datos personales y van con `no-store`) y sin
  conexión se enseña `static/offline.html`. La versión de los estáticos es un resumen de su contenido: al
  desplegar cambia, se instala el service worker nuevo y se borra la caché vieja. Necesita HTTPS (o localhost).
- **Iconos**: `static/icons/` (casa sobre azul noche; `maskable-512.png` para Android, `apple-touch-icon.png` para iPhone).
- **Cerca de mí** (`/cerca`, `nearby.py`): el navegador pide la posición, la redondea a 2 decimales (≈1 km) y la
  manda en la URL; no se guarda. También se puede buscar alrededor de un pueblo (`?desde=`). Radios de 5 a 100 km.
  La distancia es al centro del municipio del anuncio: los anuncios no dan la dirección. Los pisos sin municipio
  identificado no salen aquí.
- **Coordenadas**: `data/municipios_coordenadas.csv`, de Wikidata (CC0; P625 de cada municipio con código INE P772),
  descargadas el 19/12/2026 y comprobadas: cubren los 8.132 municipios y todas caen dentro de su provincia.
- La cabecera `Permissions-Policy` permite `geolocation=(self)`.

### Municipios guardados y «Explorar la zona» de un pueblo

En cualquier lista de municipios (Municipios, Cerca de mí) y en la ficha de cada uno hay un botón
«☆ Guardar». Los guardados salen en **Guardados → Municipios**, con el enlace «Explorar la zona».

- El informe del municipio (`town_report.py`, tabla `town_reports`) es el mismo que el de la zona de un
  piso: servicios de OpenStreetMap, Wikipedia, fotos de Commons y resumen de la IA. Se hace una vez por
  municipio y sirve para todos los usuarios; comparte el límite de 15 informes por usuario y día.
- No hace falta ubicarlo en el mapa: usa el punto de `municipios_coordenadas.csv`.
- Si en el pueblo (1,5 km) falta supermercado, farmacia, centro de salud, colegio o tren, se busca el más
  cercano a 10 km y, si no, a 30 km. Las distancias son en línea recta.

### Más pisos en la ficha de un municipio

Los pisos salen solo de las webs de inmobiliarias que sigue la plataforma, así que un municipio sin inmobiliaria seguida no tiene anuncios propios. Para que la ficha no se quede vacía:

- **Municipio de los anuncios de las zonas de origen.** En las islas y Barcelona se detectan barrios y núcleos («Talamanca», «Santa Ponsa», «Gràcia») que no son municipios. `geo.town_of` dice a qué municipio del INE pertenece cada uno; se aplica al rastrear y, al arrancar, `geo.backfill` lo asigna a los anuncios antiguos que solo tenían localidad.
- **Pisos cerca.** La ficha enseña los anuncios de otros municipios a menos de 25 km (50 km si no hay ninguno), con la distancia entre centros de municipio (`nearby.around_town`). En la lista de municipios, los que no tienen anuncios propios muestran «n pisos cerca» (`nearby.counts_around`).
- **Buscar inmobiliarias alrededor** (solo administrador). El botón de la ficha encola una búsqueda (`POST /municipios/{código}/buscar-inmobiliarias`, tabla `town_searches` con `town_code`) que usa las coordenadas del municipio: OpenStreetMap y Geoapify en 25 km a la redonda (50 km si no aparece ninguna), sin geocodificar el nombre. Analiza hasta 10 webs nuevas cada vez y deja las que se pueden rastrear en «Candidatas», pendientes de aprobación. Como mucho hay 3 búsquedas en cola.

### Toda una comunidad o provincia de una vez

En «Municipios», con cualquier filtro activo (comunidad, provincia, tamaño o nombre), la lista de resultados lleva dos acciones sobre toda la zona filtrada:

- **«Ver los pisos de …»** (`/municipios/pisos`, con los mismos parámetros que el buscador): todos los anuncios visibles de los municipios que cumplen los filtros, del más barato al más caro, con enlace a la ficha de cada municipio.
- **«Buscar inmobiliarias en …»** (solo administrador; `POST /municipios/buscar-inmobiliarias`): encola una búsqueda por cada zona de la provincia o comunidad elegida (`TownSearch` con `town` vacío), sin tener que entrar pueblo por pueblo. Cada zona analiza hasta 10 webs nuevas y lo viable queda en «Candidatas». Necesita comunidad o provincia; el filtro de tamaño no cambia esta búsqueda. No duplica una zona que ya esté en marcha, y la lista muestra el avance y el resultado sumado.

### Cobertura 4G y 5G (teletrabajo)

Cada municipio lleva el porcentaje de hogares con 4G, 5G y fibra (`renthome/web/data/municipios_cobertura.csv`, módulo `coverage.py`). El dato sale del Informe de Cobertura de Banda Ancha de la Secretaría de Estado de Telecomunicaciones, fichero «Cobertura Banda Ancha España 2021-2025», hoja «Municipio_%hogar», columnas de junio de 2025. Un municipio «tiene 4G o 5G» si al menos el 90 % de sus hogares tiene una de las dos (`coverage.MIN_MOBILE`); lo cumplen 7.794 de 8.132.

- **Ficha y lista de municipios**: muestran la cobertura; en la lista, «5G», «4G» o «poca cobertura».
- **Filtro «Solo con 4G o 5G»** en Municipios (`cobertura=1`), que también aplica a «Ver los pisos de …».
- **«Cerca de mí»** tiene el mismo filtro: con él puesto no salen los pisos, las oportunidades ni los pueblos de municipios que no llegan al mínimo, y los pueblos de alrededor muestran su cobertura.
- **Imprescindible «4G o 5G en el municipio»** en «Mi búsqueda» y en las búsquedas guardadas (`needs_mobile`): oculta los pisos de municipios que no llegan al mínimo, marca como «no encaja» las oportunidades de esos municipios y deja el filtro de Municipios y de «Cerca de mí» puesto por defecto (se puede quitar con `cobertura=0`). Los anuncios sin municipio identificado no se ocultan: salen con «cobertura 4G/5G sin confirmar».

Es un dato del municipio entero, no de cada casa. Para actualizarlo hay que volver a extraer el CSV del fichero del Ministerio cuando publique el informe siguiente.

### Enlace «Volver»

Todas las páginas que no son una sección del menú llevan arriba un enlace «Volver» (en `base.html`). Sin JavaScript lleva a la sección (`/municipios`, `/pisos`…). Con JavaScript, `app.js` guarda en `sessionStorage` el recorrido de la pestaña y lo apunta a la página anterior con sus filtros; guardar o enviar un formulario en la misma página no cuenta como página nueva. Es necesario en la app instalada en el móvil, que no tiene botón de atrás del navegador.

### Entrar con huella o rostro

En **Cuenta → Entrar con huella o rostro** cada usuario activa el lector biométrico de su móvil
(WebAuthn, `passkeys.py` y `routes_passkeys.py`). Para activarlo se pide la contraseña.

- La huella y el rostro no salen del dispositivo: en la tabla `passkeys` solo hay una clave pública.
- El dominio contra el que se firma sale de `RENTHOME_BASE_URL`. Si cambia el dominio, las huellas
  activadas dejan de valer y hay que activarlas de nuevo (la contraseña sigue funcionando).
- La contraseña nunca se desactiva: es la vía de recuperación si se pierde o cambia el móvil.
- Los intentos fallidos cuentan para el mismo bloqueo de 15 minutos que el acceso con contraseña.

### Agentes de IA externos (MCP)

`/mcp` es un servidor MCP (SDK oficial de Python, Streamable HTTP sin sesiones, respuestas JSON) para que Muse, Muse Code,
Claude u otro agente consulte RentHome. Va en el mismo proceso que la web, así que no abre la base desde fuera.

| Herramienta | Qué devuelve |
|---|---|
| `buscar_pisos`, `ver_piso`, `pisos_cerca` | Pisos visibles, con enlace al anuncio original |
| `buscar_municipios`, `ver_municipio` | Población, 4G, 5G y fibra, pisos y ayudas |
| `buscar_ayudas` | Viviendas municipales, ayudas, ventajas fiscales y programas de acogida |
| `guardar_piso`, `descartar_piso`, `quitar_marca_piso` | Solo con permiso: cambian la marca de un piso, la misma que en la web |

- **Acceso**: cada usuario crea su token en **Cuenta → Agentes de IA** (contraseña, consentimiento y caducidad de 30 días,
  3 meses o 1 año; 5 como mucho). Se envía en `Authorization: Bearer`. No hay OAuth.
  Cambiar la contraseña o desactivar la cuenta borra todos sus tokens.
- **Permiso para guardar y descartar**: opcional, por token y desactivado por defecto (`scope` = `write`). No se amplía un
  token ya creado: se crea otro. Sin permiso, el agente no ve esas herramientas. Hay un máximo de 30 cambios por hora y
  persona. El agente no puede quitar un piso con borrador o ya contactado, ni ver la lista de guardados.
  Los descartes se ven y se deshacen uno a uno en «Guardados»; al recuperar un piso no se pierde su borrador.
- **Código**: `agent_actions.py` (guardar y descartar), `access_tokens.py` (tokens), `routes_agents.py` (pantalla), `agent_queries.py` (consultas y reglas de
  privacidad), `mcp_server.py` (protocolo, autenticación y límite de 60 peticiones por minuto y token).
- **Privacidad**: no se usan el perfil ni «Qué busco»; el agente solo filtra con lo que él envía. Lo único personal que
  influye es que no salen los pisos y ayudas que la persona ha descartado.
  Los teléfonos y correos escritos dentro de los anuncios se sustituyen por «[teléfono]» y «[correo]».
- **Muse (app)**: no tiene formulario para añadir un MCP. Se le pide en el chat que cree un conector con la dirección; la
  pantalla da el mensaje ya escrito. El token, solo en su petición segura de credenciales.
- **Muse Code**: en su archivo de ajustes, `mcp_servers`:
  `{"renthome": {"transport": "streamable_http", "url": "https://…/mcp", "headers": {"Authorization": "Bearer ${RENTHOME_TOKEN}"}}}`
- **Claude Code**: `claude mcp add --transport http renthome https://…/mcp --header "Authorization: Bearer $RENTHOME_TOKEN"`
- **Apagarlo**: `RENTHOME_MCP_ENABLED=0` en `.env.plataforma` y recrear el contenedor.

## España rural

| Pantalla | Qué ofrece |
|---|---|
| **Qué busco** | Toda España, comunidades enteras, provincias, pueblos concretos (autocompletado con los 8.132 municipios del INE) y tamaño máximo del municipio |
| **Toda España a mi medida** | Crea una búsqueda nacional con el presupuesto (35 % de los ingresos), las habitaciones (según la familia), mascotas y colegio cerca sacados del perfil |
| **Vivir en un pueblo** (`/pueblos`) | Oportunidades filtradas por comunidad, provincia, ayuntamiento, tipo y quién las ofrece; por defecto solo las de tus zonas y las que tu perfil cumple (edad, hijos, tamaño del pueblo) |
| **Municipios** (`/municipios`) | Buscador de municipios por comunidad, provincia y tamaño, con sus pisos y oportunidades; ficha de cada pueblo con todo lo que aplica (municipal, provincial, autonómico, estatal e incentivos fiscales por tamaño) |
| **Contactar** | En cada piso y cada oportunidad: llamar, WhatsApp (si es móvil) y correo con un mensaje ya redactado con el perfil; se puede marcar como contactado. La plataforma no envía nada por el usuario |
| **Administración → Oportunidades** | Lo detectado automáticamente, con estado y «admite recién llegados» editables, y botón para revisar las fuentes en el momento |

Datos:

- `renthome/web/data/municipios.csv` — padrón del INE a 1-1-2026 (tabla 29005). Se actualiza con
  `python -m renthome.web.cli actualizar-municipios`.
- `renthome/web/data/programas.yaml` — 195 oportunidades verificadas a mano (informe
  `reports/Repoblación rural y vivienda en España.md`). Al arrancar se añaden las nuevas y se actualizan las
  que el administrador no ha revisado.
- `renthome/web/data/inmobiliarias_rurales.yaml` — inmobiliarias de pueblos probadas una a una.

Renovación semanal (automática, la primera al arrancar):

1. Base de Datos Nacional de Subvenciones: convocatorias para particulares sobre vivienda, despoblación y
   nuevos pobladores (la primera vez, medio año atrás).
2. Boletines oficiales (`renthome/web/bulletin_registry.py` junta los adaptadores de `bulletins*.py`): licitaciones
   de alquiler de vivienda municipal o pública de los ayuntamientos (municipio, renta, plazo, teléfono, si prioriza
   familias o exige empadronamiento previo). Se leen 29:
   - `bulletins.py`: Soria, Ourense, Guadalajara, Zaragoza, Teruel, Ávila, Salamanca, Zamora, Cáceres, Huesca,
     León, Cuenca, Lugo y Jaén.
   - `bulletins_andalucia.py`: Granada, Sevilla, Córdoba y Cádiz.
   - `bulletins_uniprovinciales.py`: BOCM (Madrid) y BOC (Cantabria).
   - `bulletins_norte.py`: BON (Navarra), BOG (Gipuzkoa) y BOTHA (Álava).
   - `bulletins_valencia.py`: Valencia, Castellón y Alicante (de Alicante solo la ficha: su robots.txt veta los PDF).
   - `bulletins_cataluna_canarias.py`: CIDO (anuncios de los BOP de Barcelona, Girona y Lleida; solo la ficha),
     Tarragona y Santa Cruz de Tenerife.
   Cada boletín usa lo que su web permite: buscador, sumario diario (Huesca, León, Granada, Sevilla, Jaén, Gipuzkoa),
   sumario por número (Navarra, Álava) o API (Madrid, Cáceres, Salamanca). Si solo se puede leer la ficha, la oferta
   queda «sin verificar» para abrirla en el boletín. Cada uno busca desde su última revisión buena (la primera vez,
   medio año atrás), respeta el `robots.txt` (con comodines, `renthome/web/robots.py`) y su pausa entre peticiones
   (Madrid y Ávila 10 s, Tarragona 30 s). Solo se descargan los anuncios cuyo título habla de alquilar o adjudicar
   una vivienda (castellano, gallego, catalán/valenciano); ordenanzas, listas de admitidos y ayudas se saltan.
3. Las de plazo vencido pasan a «cerrado»; a los anuncios sin municipio se les busca.
4. Aviso por correo (si hay SMTP) a quien tenga avisos activos con las oportunidades nuevas de sus zonas.

Lo detectado automáticamente se marca así en pantalla: está resumido con reglas y hay que confirmarlo en la fuente.

## Cómo funciona

```
inmobiliarias (BD) ─► cola de rastreo ─► anuncios compartidos (BD) ─► filtro por usuario ─► resultados
        ▲                  │  diario + «Buscar ahora»       │
        │                  ▼                                ▼
 descubrimiento      solo abre fichas nuevas         IA local (Qwen): contrato, precio anual,
 semanal (IA)        o no revisadas en 3 días        requisitos, alertas, encaje, mensaje
```

- **Rastreo compartido e incremental**: cada inmobiliaria se lee una vez para todos. «Buscar ahora»
  solo vuelve a leer las que llevan más de 3 horas sin revisarse; el resto se actualiza solo cada día.
- **Reglas + IA**: las reglas descartan venta, temporada, locales y anuncios ya alquilados; la IA
  resuelve los casos dudosos y puede rescatar un anuncio solo si el único problema era no saber si es anual.
- **Descubrimiento**: la IA propone inmobiliarias por zona; cada web se visita, se deduce cómo
  rastrearla y se prueba de verdad. Solo entra si el administrador la aprueba.

## Estructura

```
renthome/            rastreador original (parse, crawl, fetch, filters) — lo reutiliza la plataforma
renthome/web/
  app.py             aplicación FastAPI, middleware y cabeceras
  models.py          usuarios, perfil, documentos, inmobiliarias, anuncios, búsquedas…
  routes_*.py        pantallas (auth, perfil, documentos, búsqueda, IA, privacidad, admin)
  crawl_service.py   rastreo incremental hacia la base de datos
  worker.py          cola de trabajos, planificador diario y semanal
  matching.py        qué anuncios encajan con cada usuario
  ai*.py             cliente del modelo local, lectura de anuncios, asistente del inquilino
  discovery.py       descubrimiento y análisis de inmobiliarias nuevas
  geo.py features.py zona/localidad y características del anuncio
  crypto.py security.py limits.py   cifrado, contraseñas, límites
  agencies_seed.yaml inmobiliarias iniciales
tests/               pytest (se ejecutan dentro del contenedor)
documentacion/       este documento y RGPD.md
```

## Puesta en marcha (Docker)

```bash
cp .env.plataforma.example .env.plataforma     # y rellénalo (clave, URL pública, responsable)
docker compose -f docker-compose.plataforma.yml up -d --build
docker exec -it renthome-next python -m renthome.web.cli crear-admin tu@email.com "Tu nombre"
```

- Web: `http://127.0.0.1:8089` · en la red Docker `homelab`: `http://renthome-next:8080`
- Datos (base de datos y documentos cifrados): carpeta `data-web/`. **Haz copia de seguridad de esa
  carpeta y de `RENTHOME_SECRET_KEY`**: sin la clave, los documentos no se pueden leer.

## Tests

```bash
docker run --rm -v "$PWD/renthome:/app/renthome:ro" -v "$PWD/tests:/app/tests:ro" \
  renthome-plataforma python -m pytest -q tests -p no:cacheprovider
```

## Probar una inmobiliaria a mano

```bash
docker run --rm -v "$PWD/renthome:/app/renthome:ro" -v "$PWD/tools:/app/tools:ro" -v "$PWD/mis-pruebas:/work" \
  renthome-plataforma python tools/probe_agency.py /work/candidatas.yaml --details 3
```

## Límites conocidos

- Los datos se extraen automáticamente: siempre hay que confirmar precio, contrato y disponibilidad con la inmobiliaria.
- Algunas webs bloquean el acceso automático; se respeta y aparecen como «fallo» en el panel.
- Boletines: se leen 29 (ver arriba). No se leen:
  - por su `robots.txt`: A Coruña, Pontevedra, Asturias (BOPA), Badajoz, Albacete, Palencia (veta los PDF), Huelva,
    Las Palmas, Baleares (BOIB) y, directamente, Girona y Lleida (llegan por CIDO);
  - por verificaciones antibots, que no se intentan superar: Málaga y La Rioja (Cloudflare), Murcia (Radware) y
    Bizkaia (captcha);
  - Ciudad Real tiene mal el certificado TLS (no se desactiva la verificación); Burgos y Segovia no respondieron;
    Almería no se lee porque su web cambia los identificadores en cada sesión (frágil).
  Esas provincias llegan por la BDNS o por la semilla. Añadir un boletín es escribir una subclase de `Bulletin`
  (`find` y `text`) en el módulo de su zona y sumarla a su `BULLETINS`. Las notas de cómo se lee cada boletín están
  fuera del repositorio, en `research_notes/boletines/`.
- El municipio de un anuncio se deduce del texto; si no aparece, el piso sale con «tamaño del pueblo sin confirmar».
- El descubrimiento parte de sugerencias de la IA (puede proponer webs que no existen: se descartan al verificarlas).
- Los imprescindibles (parking, ascensor, terraza) suben arriba los anuncios que los mencionan; no descartan
  los que no dicen nada, porque muchas fichas no lo indican.
- El cifrado protege los archivos en disco; quien administra el servidor custodia la clave.
