"""Cola de rastreos: un solo hilo, una inmobiliaria cada vez."""
from __future__ import annotations

import datetime as dt
import logging
import os
import queue
import threading
from collections.abc import Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..fetch import Fetcher
from ..netguard import is_public_url
from . import ai_listings, discovery, nearby, rural
from .agency_finder import AgencyFinder
from .ai import LLM
from .crawl_service import CrawlResult, crawl_agency
from .models import Agency, AgencyCandidate, AppState, CrawlJob, TownSearch, utcnow

log = logging.getLogger("renthome.worker")
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/124.0 Safari/537.36 RentHome/2.0 (buscador privado de alquiler)")
USER_REFRESH_HOURS = 3       # "Buscar ahora" no vuelve a rastrear lo que se leyó hace menos de esto
AUTO_REFRESH_HOURS = 24      # rastreo automático diario
SCHEDULER_INTERVAL_SECONDS = 30 * 60
MAX_CONSECUTIVE_FAILURES = 5  # tras tantos fallos seguidos, el rastreo automático la espacia
FAILING_RETRY_HOURS = 24 * 7  # ...y solo la reintenta una vez por semana, por si la web vuelve
DISCOVERY_INTERVAL_DAYS = 7
DISCOVERY_STATE_KEY = "last_discovery"
OPPORTUNITIES_INTERVAL_DAYS = 7
OPPORTUNITIES_STATE_KEY = "last_opportunities"
AI_BATCH_PER_JOB = 40


def stale_agencies(db: Session, areas: list[str] | None, max_age_hours: float, include_failing: bool) -> list[Agency]:
    now = utcnow()
    cutoff = now - dt.timedelta(hours=max_age_hours)
    failing_cutoff = now - dt.timedelta(hours=max(max_age_hours, FAILING_RETRY_HOURS))
    agencies = db.scalars(select(Agency).where(Agency.enabled)).all()

    def due(a: Agency) -> bool:
        if a.last_crawled_at is None:
            return True
        if not include_failing and a.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            return a.last_crawled_at < failing_cutoff
        return a.last_crawled_at < cutoff

    return [a for a in agencies if (areas is None or set(a.area_list) & set(areas)) and due(a)]


def pending_agency_ids(db: Session) -> set[int]:
    return set(db.scalars(select(CrawlJob.agency_id).where(CrawlJob.status.in_(("queued", "running")))))


class CrawlWorker:
    def __init__(self, factory: sessionmaker[Session], llm: LLM | None = None,
                 on_idle: Callable[[], None] | None = None,
                 notify_programs: Callable[[], None] | None = None) -> None:
        self._factory = factory
        self.llm = llm
        self.finder = AgencyFinder.from_env(factory)   # de dónde salen las webs de inmobiliarias nuevas
        self._on_idle = on_idle       # se llama al vaciarse la cola tras rastrear (p. ej. enviar avisos)
        self._notify_programs = notify_programs  # tras la revisión semanal de oportunidades
        self._crawled_since_idle = False
        # elementos: ("crawl", id de trabajo) | ("discover", zonas) | ("analyse", (url, zona, ciudad))
        #            | ("discover_town", id de TownSearch)
        self._queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ---------- encolar ----------
    def enqueue(self, db: Session, agency_ids: list[int], reason: str) -> int:
        """Crea trabajos para las inmobiliarias que no tengan ya uno pendiente. Devuelve cuántos."""
        busy = pending_agency_ids(db)
        jobs = [CrawlJob(agency_id=aid, reason=reason) for aid in agency_ids if aid not in busy]
        db.add_all(jobs)
        db.flush()
        job_ids = [job.id for job in jobs]
        db.commit()
        for job_id in job_ids:
            self._queue.put(("crawl", job_id))
        return len(job_ids)

    def request_discovery(self, areas: list[str] | None = None) -> None:
        if not areas:  # solo las zonas donde alguien busca: no tiene sentido recorrer 57 provincias cada semana
            with self._factory() as db:
                areas = sorted(rural.wanted_areas(db)) or list(rural.DEFAULT_DISCOVERY_AREAS)
        self._queue.put(("discover", areas))

    def request_opportunities(self) -> None:
        """Revisión semanal de convocatorias y viviendas municipales (o al pulsarlo el administrador)."""
        self._queue.put(("opportunities", None))

    def request_analysis(self, url: str, area: str, town: str = "") -> None:
        self._queue.put(("analyse", (url, area, town)))

    def requeue_pending_analyses(self) -> None:
        """Las webs pegadas que quedaron «en análisis» al reiniciar se vuelven a encolar."""
        with self._factory() as db:
            pending = [(c.website, c.area, c.town or "") for c in
                       db.scalars(select(AgencyCandidate).where(AgencyCandidate.status == "analysing"))]
        for url, area, town in pending:
            self.request_analysis(url, area, town)

    def request_town_discovery(self, search_id: int) -> None:
        self._queue.put(("discover_town", search_id))

    def enqueue_stale(self, db: Session, areas: list[str] | None, max_age_hours: float, reason: str) -> int:
        include_failing = reason != "scheduled"
        agencies = stale_agencies(db, areas, max_age_hours, include_failing)
        return self.enqueue(db, [a.id for a in agencies], reason)

    # ---------- ciclo de vida ----------
    def start(self) -> None:
        with self._factory() as db:
            for job in db.scalars(select(CrawlJob).where(CrawlJob.status == "running")):
                job.status, job.error, job.finished_at = "failed", "interrumpido por un reinicio", utcnow()
            queued = [j.id for j in db.scalars(select(CrawlJob).where(CrawlJob.status == "queued"))]
            # las búsquedas por ciudad interrumpidas se repiten desde el principio
            towns = [s.id for s in db.scalars(select(TownSearch).where(TownSearch.status.in_(("queued", "running"))))]
            db.commit()
        for job_id in queued:
            self._queue.put(("crawl", job_id))
        for search_id in towns:
            self._queue.put(("discover_town", search_id))
        self.requeue_pending_analyses()
        self._thread = threading.Thread(target=self._run, name="crawl-worker", daemon=True)
        self._thread.start()
        threading.Thread(target=self._schedule, name="crawl-scheduler", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _schedule(self) -> None:
        while not self._stop.wait(5):
            try:
                with self._factory() as db:
                    queued = self.enqueue_stale(db, None, AUTO_REFRESH_HOURS, "scheduled")
                if queued:
                    log.info("Rastreo automático: %d inmobiliarias en cola", queued)
                self._maybe_discover()
                self._maybe_refresh_opportunities()
            except Exception:
                log.exception("Fallo en el planificador de rastreos")
            if self._stop.wait(SCHEDULER_INTERVAL_SECONDS):
                return

    def _maybe_discover(self) -> None:
        """Una vez por semana busca inmobiliarias nuevas (si hay modelo local configurado)."""
        if self.llm is None:
            return
        with self._factory() as db:
            state = db.get(AppState, DISCOVERY_STATE_KEY)
            last = dt.datetime.fromisoformat(state.value) if state and state.value else None
            if last and utcnow() - last < dt.timedelta(days=DISCOVERY_INTERVAL_DAYS):
                return
            if state is None:
                state = AppState(key=DISCOVERY_STATE_KEY)
                db.add(state)
            state.value = utcnow().isoformat()
            db.commit()
        self.request_discovery()

    def _due(self, key: str, days: int) -> bool:
        """True (y apunta la fecha) si la tarea semanal `key` toca ya."""
        with self._factory() as db:
            state = db.get(AppState, key)
            last = dt.datetime.fromisoformat(state.value) if state and state.value else None
            if last and utcnow() - last < dt.timedelta(days=days):
                return False
            if state is None:
                state = AppState(key=key)
                db.add(state)
            state.value = utcnow().isoformat()
            db.commit()
        return True

    def _maybe_refresh_opportunities(self) -> None:
        if self._due(OPPORTUNITIES_STATE_KEY, OPPORTUNITIES_INTERVAL_DAYS):
            self.request_opportunities()

    def _run(self) -> None:
        fetcher: Fetcher | None = None
        while not self._stop.is_set():
            try:
                kind, payload = self._queue.get(timeout=5)
            except queue.Empty:
                if fetcher is not None:  # cola vacía: se cierra el navegador hasta la próxima tanda
                    fetcher.close()
                    fetcher = None
                # en los ratos libres, la IA va leyendo anuncios pendientes; los avisos salen cuando
                # ya no queda nada por leer, para no avisar de pisos que la IA vaya a descartar
                ai_backlog = self._read_with_ai()
                if self._crawled_since_idle and self._on_idle is not None and not ai_backlog:
                    self._crawled_since_idle = False
                    try:
                        self._on_idle()
                    except Exception:
                        log.exception("Fallo en los avisos")
                continue
            if fetcher is None:
                fetcher = Fetcher(USER_AGENT, delay=float(os.environ.get("RENTHOME_CRAWL_DELAY", "1.0")), timeout=25,
                                  url_guard=is_public_url)
            try:
                if kind == "crawl":
                    self._process(int(payload), fetcher)  # type: ignore[arg-type]
                elif kind == "discover" and self.llm is not None:
                    found = discovery.run(self._factory, self.llm, fetcher, list(payload), self.finder)  # type: ignore[call-overload]
                    log.info("Descubrimiento terminado: %d candidatas viables", found)
                elif kind == "discover_town":
                    self._discover_town(int(payload), fetcher)  # type: ignore[arg-type]
                elif kind == "opportunities":
                    rural.weekly_refresh(self._factory, self._notify_programs)
                elif kind == "analyse" and self.llm is not None:
                    self._analyse(payload, fetcher)  # type: ignore[arg-type]
            except Exception:
                log.exception("Fallo en la tarea %s", kind)

    def _analyse(self, payload: tuple[str, str, str], fetcher) -> None:
        url, area, town = payload
        proposal = discovery.analyse_site(self.llm, fetcher, url, area)
        with self._factory() as db:
            discovery.store(db, proposal, url, area, town)
            db.commit()

    def _discover_town(self, search_id: int, fetcher) -> None:
        with self._factory() as db:
            search = db.get(TownSearch, search_id)
            if search is None or search.status == "done":
                return
            search.status, search.error = "running", ""
            area, town = search.area, search.town
            point = nearby.coordinates().get(search.town_code) if search.town_code else None
            db.commit()
        status, error, result = "done", "", None
        if self.llm is None:
            status, error = "failed", "La IA local no está configurada."
        else:
            try:
                around = {"point": point} if point else {}
                result = discovery.run_town(self._factory, self.llm, fetcher, area, town, self.finder, **around)
            except discovery.LLMUnavailable as exc:
                status, error = "failed", f"IA no disponible: {exc}"
            except Exception as exc:
                log.exception("Fallo buscando inmobiliarias en %s", town)
                status, error = "failed", f"error interno: {exc.__class__.__name__}"
        with self._factory() as db:
            search = db.get(TownSearch, search_id)
            if search is None:
                return
            search.status, search.error, search.finished_at = status, error[:200], utcnow()
            if result is not None:
                search.suggested, search.analysed, search.viable = result.suggested, result.analysed, result.viable
                search.sources = result.sources
            db.commit()

    def _read_with_ai(self) -> bool:
        """Lee una tanda de anuncios con la IA. Devuelve True si puede quedar trabajo pendiente."""
        if self.llm is None:
            return False
        try:
            return ai_listings.process_pending(self._factory, self.llm, AI_BATCH_PER_JOB) > 0
        except Exception:
            log.exception("Fallo leyendo anuncios con IA")
            return False

    def _process(self, job_id: int, fetcher: Fetcher) -> None:
        with self._factory() as db:
            job = db.get(CrawlJob, job_id)
            if job is None or job.status != "queued":
                return
            job.status, job.started_at = "running", utcnow()
            agency_id = job.agency_id
            db.commit()
        try:
            result = crawl_agency(self._factory, agency_id, fetcher)
        except Exception as exc:
            log.exception("Rastreo fallido (inmobiliaria %s)", agency_id)
            result = CrawlResult(error=f"error interno: {exc}"[:200])
        with self._factory() as db:
            job = db.get(CrawlJob, job_id)
            if job is not None:
                job.status = "failed" if result.error else "done"
                job.finished_at, job.found, job.new_count, job.error = utcnow(), result.found, result.new, result.error
                db.commit()
        self._crawled_since_idle = True
