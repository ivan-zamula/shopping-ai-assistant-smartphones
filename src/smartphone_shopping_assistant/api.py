"""FastAPI entry point for the persistent, local smartphone assistant."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import secrets
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID

import httpx
import psycopg
from dotenv import dotenv_values
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import Field

from .api_store import Store, StoreError
from .contracts import Contract, FilterPatch, SearchFilters
from .dialogue import DialogueResponse, SearchService, SessionState
from .i18n import translate
from .ingest import COLLECTION, DIMENSION, MODEL_FILES, REVISION
from .ingest import MODEL as EMBEDDING_MODEL
from .ingest import Settings as CatalogSettings
from .llm import MODEL as OLLAMA_MODEL
from .llm import LocalLLM
from .search import SearchEngine
from .workflow import STOP_MESSAGES

_LOG = logging.getLogger(__name__)
_FAILURES = {
    **STOP_MESSAGES,
    "interrupted": "Задание прервано перезапуском. Отправьте новый запрос.",
}
Language = Literal["ru", "en"]
JobStatus = Literal["queued", "running", "completed", "failed"]


@dataclass(frozen=True)
class APISettings:
    catalog: CatalogSettings = field(repr=False)
    api_key: str = field(repr=False)
    ollama_url: str = field(default="http://127.0.0.1:11434", repr=False)
    queue_size: int = 4
    ttl_seconds: int = 24 * 60 * 60

    def __post_init__(self):
        if not self.api_key.strip() or self.queue_size < 1 or self.ttl_seconds < 1:
            raise ValueError("Configure SSA_API_KEY and positive API queue/TTL settings")

    @classmethod
    def from_env(cls, path=Path(".env")):
        values = {**dotenv_values(path), **os.environ}
        return cls(
            CatalogSettings.from_env(path),
            values.get("SSA_API_KEY") or "",
            (values.get("OLLAMA_URL") or "http://127.0.0.1:11434").rstrip("/"),
            int(values.get("SSA_QUEUE_SIZE") or 4),
            int(values.get("SSA_TTL_SECONDS") or 24 * 60 * 60),
        )


class Message(Contract):
    text: str = Field(max_length=500)
    language: Language
    ui_changes: FilterPatch = Field(default_factory=FilterPatch)
    client_request_id: UUID

    def payload(self):
        return {
            "text": self.text,
            "language": self.language,
            "ui_changes": self.ui_changes.model_dump(
                mode="json", include=self.ui_changes.model_fields_set
            ),
        }


class SessionCreated(Contract):
    session_id: UUID
    session_token: str


class Accepted(Contract):
    request_id: UUID


class JobResult(Contract):
    generated_at: datetime
    language: Language
    display_message: str | None
    response: DialogueResponse


class JobError(Contract):
    code: str
    message: str


class JobRead(Accepted):
    status: JobStatus
    result: JobResult | None
    error: JobError | None


class SessionSnapshot(Contract):
    filters: SearchFilters = Field(default_factory=SearchFilters)
    semantic_query: str = ""
    last_successful_ids: list[UUID] = Field(default_factory=list)


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _run_job(store, conn, job, deadline, service):
    job_id = job["id"]
    payload = job["payload"]
    snapshot = SessionSnapshot.model_validate(job["snapshot"])
    session = SessionState(snapshot.filters, snapshot.semantic_query, snapshot.last_successful_ids)

    def on_step(step):
        store.event(conn, job_id, "step", step.model_dump(mode="json"))

    if monotonic() >= deadline:
        store.finish(conn, job_id, error="deadline")
        return
    try:
        response = service.handle(
            payload["text"],
            session,
            FilterPatch.model_validate(payload["ui_changes"]),
            deadline=deadline,
            on_step=on_step,
        )
        if monotonic() >= deadline:
            store.finish(conn, job_id, error="deadline")
            return
        if response.status == "error":
            reason = response.diagnostics.stop_reason if response.diagnostics else "search_error"
            store.finish(conn, job_id, error=reason if reason in _FAILURES else "search_error")
            return
        result = JobResult(
            generated_at=datetime.now(UTC),
            language=payload["language"],
            display_message=(
                translate(response.message, payload["language"]) if response.message else None
            ),
            response=response,
        )
        snapshot = SessionSnapshot(
            filters=session.filters,
            semantic_query=session.semantic_query,
            last_successful_ids=session.last_successful_ids,
        )
    except psycopg.Error:
        raise
    except Exception:
        _LOG.error("Assistant job execution failed")
        store.finish(conn, job_id, error="search_error")
        return
    store.finish(
        conn,
        job_id,
        result=result.model_dump(mode="json"),
        snapshot=snapshot.model_dump(mode="json"),
    )


def _worker(store, conn, service, stop):
    cleanup_at = monotonic() + 30
    try:
        while not stop.is_set():
            if monotonic() >= cleanup_at:
                store.purge(conn)
                cleanup_at = monotonic() + 30
            started = monotonic()
            job = store.claim(conn)
            if job is None:
                stop.wait(0.2)
                continue
            _run_job(store, conn, job, started + float(job["remaining"]), service)
    except Exception:
        _LOG.error("API worker stopped after a storage or execution failure")
        conn.close()


def _probe_dependencies(store, settings, client):
    from huggingface_hub import snapshot_download

    def check_postgres():
        with store.connect() as conn:
            conn.execute("SELECT id FROM public.products LIMIT 1")
        return True

    def check_qdrant():
        response = client.get(f"{settings.catalog.qdrant_url.rstrip('/')}/collections/{COLLECTION}")
        response.raise_for_status()
        vectors = response.json()["result"]["config"]["params"]["vectors"]
        return vectors["size"] == DIMENSION and vectors["distance"] == "Cosine"

    def check_ollama():
        response = client.get(f"{settings.ollama_url.rstrip('/')}/api/tags")
        response.raise_for_status()
        return any(model["name"] == OLLAMA_MODEL for model in response.json()["models"])

    def check_embedding():
        path = Path(
            snapshot_download(
                EMBEDDING_MODEL,
                revision=REVISION,
                local_files_only=True,
                allow_patterns=MODEL_FILES,
            )
        )
        return all(
            (path / filename).is_file()
            for filename in (
                "config.json",
                "model.safetensors",
                "tokenizer.json",
                "1_Pooling/config.json",
            )
        )

    checks = {}
    for name, check in (
        ("postgres", check_postgres),
        ("qdrant", check_qdrant),
        ("ollama", check_ollama),
        ("embedding", check_embedding),
    ):
        try:
            checks[name] = bool(check())
        except Exception:
            checks[name] = False
    return checks


def create_app(
    settings: APISettings | None = None,
    *,
    service: SearchService | None = None,
    readiness_probe: Callable[[], dict[str, bool]] | None = None,
    keepalive_seconds: float = 10,
) -> FastAPI:
    settings = settings or APISettings.from_env()
    store = Store(settings.catalog.postgres, settings.ttl_seconds, settings.queue_size)
    key_hash = _digest(settings.api_key)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with (
            httpx.Client(trust_env=False, timeout=2) as http,
            store.process() as conn,
        ):
            search_service = service or SearchService(
                SearchEngine(settings.catalog),
                LocalLLM(client=http, chat_url=f"{settings.ollama_url.rstrip('/')}/api/chat"),
            )
            stop = Event()
            app.state.probe = readiness_probe or (
                lambda: _probe_dependencies(store, settings, http)
            )
            worker = Thread(
                target=_worker, args=(store, conn, search_service, stop), name="ssa-worker"
            )
            app.state.guard_pid = conn.info.backend_pid
            worker.start()
            app.state.worker = worker
            try:
                yield
            finally:
                stop.set()
                await run_in_threadpool(worker.join)

    app = FastAPI(title="Smartphone Shopping Assistant API", version="0.4", lifespan=lifespan)

    @app.exception_handler(StoreError)
    async def store_error(_request: Request, exc: StoreError):
        return JSONResponse({"detail": exc.code}, status_code=exc.status)

    @app.exception_handler(psycopg.Error)
    async def database_error(_request: Request, _exc: psycopg.Error):
        return JSONResponse({"detail": "storage_unavailable"}, status_code=503)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        # Validation errors can contain raw input. Return field locations only.
        return JSONResponse(
            {"detail": "invalid_request", "fields": [err["loc"][:2] for err in exc.errors()]},
            status_code=422,
        )

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    def worker_available():
        if not app.state.worker.is_alive():
            return False
        try:
            return store.owns_worker_lock(app.state.guard_pid)
        except psycopg.Error:
            return False

    @app.get("/readyz")
    def ready(response: Response):
        checks = {**app.state.probe(), "worker": worker_available()}
        if not all(checks.values()):
            response.status_code = 503
        return {"ready": all(checks.values()), "checks": checks}

    def require_key(
        key: Annotated[str | None, Depends(APIKeyHeader(name="X-API-Key", auto_error=False))],
    ):
        if key is None or not secrets.compare_digest(_digest(key), key_hash):
            raise HTTPException(401, "invalid_api_key")
        if not worker_available():
            raise HTTPException(503, "worker_unavailable")

    def require_token(
        credentials: Annotated[
            HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
        ],
    ) -> bytes:
        if credentials is None:
            raise HTTPException(
                401, "session_token_required", headers={"WWW-Authenticate": "Bearer"}
            )
        return _digest(credentials.credentials)

    router = APIRouter(prefix="/v1", dependencies=[Depends(require_key)])

    @router.post("/sessions", status_code=201)
    def new_session(response: Response) -> SessionCreated:
        response.headers["Cache-Control"] = "no-store"
        token = secrets.token_urlsafe(32)
        return SessionCreated(session_id=store.create_session(_digest(token)), session_token=token)

    @router.delete("/sessions/{session_id}", status_code=204)
    def delete_session(session_id: UUID, token_hash: bytes = Depends(require_token)):
        store.delete_session(session_id, token_hash)

    @router.post("/sessions/{session_id}/messages", status_code=202)
    def submit_message(
        session_id: UUID, message: Message, token_hash: bytes = Depends(require_token)
    ) -> Accepted:
        payload = message.payload()
        if any(chr(0) in value for value in [message.text, *(message.ui_changes.brands or [])]):
            # PostgreSQL JSONB cannot represent a zero code point.
            raise HTTPException(422, "invalid_request")
        return Accepted(
            request_id=store.submit(session_id, token_hash, message.client_request_id, payload)
        )

    @router.get("/requests/{request_id}")
    def get_request(
        request_id: UUID, response: Response, token_hash: bytes = Depends(require_token)
    ) -> JobRead:
        response.headers["Cache-Control"] = "no-store"
        row = store.read(request_id, token_hash)
        row.pop("events")
        if row["error"]:
            code = row["error"]["code"]
            language = row["error"]["language"]
            row["error"] = {
                "code": code,
                "message": (
                    "The job was interrupted by a restart. Submit a new request."
                    if code == "interrupted" and language == "en"
                    else translate(_FAILURES[code], language)
                ),
            }
        return JobRead.model_validate(row)

    @router.get(
        "/requests/{request_id}/events",
        response_class=StreamingResponse,
        responses={200: {"content": {"text/event-stream": {}}}},
    )
    async def events(
        request_id: UUID,
        last_event_id: Annotated[int, Header(ge=0, le=2_147_483_647)] = 0,
        token_hash: bytes = Depends(require_token),
    ):
        first = await run_in_threadpool(store.read, request_id, token_hash, after=last_event_id)

        async def stream():
            row = first
            cursor = last_event_id
            keepalive_at = monotonic() + keepalive_seconds
            while True:
                for event in row["events"]:
                    cursor = event["seq"]
                    data = json.dumps(event["data"], ensure_ascii=False, separators=(",", ":"))
                    yield f"id: {cursor}\nevent: {event['kind']}\ndata: {data}\n\n"
                    keepalive_at = monotonic() + keepalive_seconds
                if row["status"] in ("completed", "failed"):
                    return
                if monotonic() >= keepalive_at:
                    yield ": keepalive\n\n"
                    keepalive_at = monotonic() + keepalive_seconds
                await asyncio.sleep(0.25)
                try:
                    row = await run_in_threadpool(store.read, request_id, token_hash, after=cursor)
                except (StoreError, psycopg.Error):
                    return

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    app.include_router(router)
    default_openapi = app.openapi

    def openapi():
        schema = default_openapi()
        # Separate OpenAPI security objects mean OR. These dependencies both run.
        for path, operations in schema["paths"].items():
            if path.startswith("/v1/"):
                for operation in operations.values():
                    requirements = operation["security"]
                    operation["security"] = [
                        {name: scopes for entry in requirements for name, scopes in entry.items()}
                    ]
        return schema

    app.openapi = openapi
    return app
