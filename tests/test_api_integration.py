"""HTTP, worker, and SSE tests using a disposable PostgreSQL database."""

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
from threading import Event
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import sql

from smartphone_shopping_assistant.api import APISettings, create_app
from smartphone_shopping_assistant.api_store import Store
from smartphone_shopping_assistant.dialogue import DialogueResponse
from smartphone_shopping_assistant.ingest import Settings
from smartphone_shopping_assistant.workflow import WorkflowStep

pytestmark = pytest.mark.skipif(
    os.getenv("SSA_RUN_INTEGRATION") != "1", reason="opt-in synthetic integration"
)
API_HEADER = {"X-API-Key": "synthetic-test-key"}


@pytest.fixture
def settings():
    base = Settings.from_env()
    name = "ssa_api_test_" + uuid4().hex
    with psycopg.connect(**base.postgres, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            yield APISettings(
                replace(base, postgres=base.postgres | {"dbname": name}), API_HEADER["X-API-Key"]
            )
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


class Service:
    def __init__(self, blocked=False):
        self.entered = Event()
        self.released = Event()
        if not blocked:
            self.released.set()
        self.calls = []

    def handle(self, text, session, ui_changes, *, deadline, on_step):
        self.calls.append((text, session.semantic_query, ui_changes.model_fields_set, deadline))
        on_step(WorkflowStep(node="parse_validate", elapsed_ms=1))
        self.entered.set()
        assert self.released.wait(5)
        session.semantic_query = text
        if "price" in ui_changes.model_fields_set:
            session.filters.price = ui_changes.price
        return DialogueResponse(
            request_id=uuid4(),
            status="empty",
            filters=session.filters,
            message="Подходящие товары не выбраны.",
        )


def session(client):
    response = client.post("/v1/sessions", headers=API_HEADER)
    assert response.status_code == 201
    data = response.json()
    return f"/v1/sessions/{data['session_id']}", {
        **API_HEADER,
        "Authorization": f"Bearer {data['session_token']}",
    }


def submit(client, path, headers, body=None):
    if body is None:
        body = {"text": "phones", "language": "en", "client_request_id": str(uuid4())}
    return client.post(path + "/messages", headers=headers, json=body)


def wait_job(client, path, headers):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        data = response.json()
        if data["status"] in ("completed", "failed"):
            return data
        sleep(0.05)
    pytest.fail("job did not settle")


def request_path(response):
    assert response.status_code == 202, response.text
    return "/v1/requests/" + response.json()["request_id"]


def test_auth_idempotency_sse_and_session_snapshot(settings):
    service = Service(blocked=True)
    app = create_app(settings, service=service, keepalive_seconds=0.05)
    job_schema = app.openapi()["paths"]["/v1/requests/{request_id}"]["get"]
    assert job_schema["security"] == [{"APIKeyHeader": [], "HTTPBearer": []}]
    with TestClient(app) as client:
        assert client.post("/v1/sessions").status_code == 401
        assert client.post("/v1/sessions", headers={"X-API-Key": "wrong"}).status_code == 401
        path, headers = session(client)
        other_path, other_headers = session(client)
        body = {
            "text": "first",
            "language": "en",
            "client_request_id": str(uuid4()),
            "ui_changes": {"price": {"maximum": "100.05"}},
        }
        assert submit(client, path, API_HEADER, body).status_code == 401
        assert submit(client, path, other_headers, body).status_code == 404
        assert submit(client, path, headers, body | {"text": "x" * 501}).status_code == 422
        job = request_path(submit(client, path, headers, body))
        try:
            assert service.entered.wait(3)
            assert client.get(job, headers=headers).json()["status"] == "running"
            assert client.get(job, headers=other_headers).status_code == 404
            assert client.get(job + "/events", headers=other_headers).status_code == 404
            assert client.delete(path, headers=headers).status_code == 409
            assert request_path(submit(client, path, headers, body)) == job
            assert (
                submit(client, path, headers, body | {"ui_changes": {"price": None}}).status_code
                == 409
            )
            assert submit(client, path, headers).json()["detail"] == "session_busy"
            with ThreadPoolExecutor() as pool:
                stream = pool.submit(client.get, job + "/events", headers=headers)
                try:
                    sleep(0.65)
                finally:
                    service.released.set()
                events = stream.result(timeout=5)
        finally:
            service.released.set()
        assert events.headers["Content-Type"].startswith("text/event-stream")
        assert ": keepalive" in events.text
        assert "event: step" in events.text
        assert [line for line in events.text.splitlines() if line.startswith("id:")] == [
            "id: 1",
            "id: 2",
            "id: 3",
            "id: 4",
        ]
        replay = client.get(job + "/events", headers=headers | {"Last-Event-ID": "2"})
        assert "id: 2" not in replay.text and "id: 4" in replay.text
        first = wait_job(client, job, headers)
        assert first["result"]["display_message"] == "No suitable products were selected."
        assert first["result"]["response"]["message"] == "Подходящие товары не выбраны."
        price = first["result"]["response"]["filters"]["price"]["maximum"]
        assert isinstance(price, str) and Decimal(price) == Decimal("100.05")
        assert request_path(submit(client, path, headers, body)) == job
        assert client.get(job, headers=headers).json() == first
        assert len(service.calls) == 1
        second = request_path(
            submit(
                client,
                path,
                headers,
                body
                | {
                    "text": "second",
                    "client_request_id": str(uuid4()),
                    "ui_changes": {"price": None},
                },
            )
        )
        assert wait_job(client, second, headers)["result"]["response"]["filters"]["price"] is None
        assert service.calls[1][1:3] == ("first", {"price"})
        other_job = request_path(submit(client, other_path, other_headers))
        assert wait_job(client, other_job, other_headers)["status"] == "completed"
        assert service.calls[2][1] == ""
        with psycopg.connect(**settings.catalog.postgres) as conn:
            assert all(
                len(row[0]) == 32 for row in conn.execute("SELECT token_hash FROM ssa_sessions")
            )
        assert client.delete(path, headers=other_headers).status_code == 404
        assert client.delete(path, headers=headers).status_code == 204
        assert client.get(job, headers=headers).status_code == 404


def test_queue_bound_enforced_under_concurrency_and_budget_includes_queue(settings):
    service = Service(blocked=True)
    with TestClient(create_app(settings, service=service)) as client:
        path, headers = session(client)
        running = request_path(submit(client, path, headers))
        try:
            assert service.entered.wait(3)
            callers = [session(client) for _ in range(6)]
            with ThreadPoolExecutor() as pool:
                results = list(pool.map(lambda pair: submit(client, *pair), callers))
            assert sorted(response.status_code for response in results) == [202] * 4 + [429] * 2
            queued = [
                (request_path(r), pair[1])
                for r, pair in zip(results, callers, strict=True)
                if r.status_code == 202
            ]
            expired, expired_headers = queued[0]
            with psycopg.connect(**settings.catalog.postgres) as conn:
                conn.execute(
                    """UPDATE ssa_jobs SET deadline_at = clock_timestamp() + interval '60 seconds'
                       WHERE status = 'queued'"""
                )
                conn.execute(
                    "UPDATE ssa_jobs SET deadline_at = clock_timestamp() WHERE id = %s",
                    (expired.split("/")[-1],),
                )
            assert client.get(expired, headers=headers).status_code == 404
            events = client.get(expired + "/events", headers=expired_headers)
            assert events.status_code == 200
            terminal = 'id: 2\nevent: status\ndata: {"code":"deadline","status":"failed"}'
            assert terminal in events.text
            state = client.get(expired, headers=expired_headers).json()
            assert state["error"]["code"] == "deadline"
            assert len(service.calls) == 1
        finally:
            service.released.set()
        assert wait_job(client, running, headers)["status"] == "completed"
        assert wait_job(client, expired, expired_headers)["error"]["code"] == "deadline"
        for job, owner in queued[1:]:
            assert wait_job(client, job, owner)["status"] == "completed"
        assert len(service.calls) == 4
        assert monotonic() + 175 < service.calls[0][3] <= monotonic() + 180
        assert all(call[3] <= monotonic() + 60 for call in service.calls[1:])


def test_restart_interrupts_jobs_and_reaps_expired_data(settings):
    service = Service()
    with TestClient(create_app(settings, service=service)) as client:
        kept_path, kept_headers = session(client)
        kept_job = request_path(submit(client, kept_path, kept_headers))
        kept_result = wait_job(client, kept_job, kept_headers)
        old_job = request_path(submit(client, kept_path, kept_headers))
        wait_job(client, old_job, kept_headers)
        expired_path, expired_headers = session(client)
        expired_job = request_path(submit(client, expired_path, expired_headers))
        wait_job(client, expired_job, expired_headers)
        with pytest.raises(RuntimeError, match="worker lock"):
            with TestClient(create_app(settings, service=Service())):
                pytest.fail("second API process admitted")

    store = Store(settings.catalog.postgres, settings.ttl_seconds, settings.queue_size)
    with store.process() as conn:
        ids = []
        for token in ("synthetic-running-token", "synthetic-queued-token"):
            digest = sha256(token.encode()).digest()
            owner = store.create_session(digest)
            job_id = store.submit(
                owner, digest, uuid4(), {"text": "skip", "language": "en", "ui_changes": {}}
            )
            ids.append(
                (f"/v1/requests/{job_id}", API_HEADER | {"Authorization": f"Bearer {token}"})
            )
            if len(ids) == 1:
                assert store.claim(conn)["id"] == job_id
        conn.execute(
            "UPDATE ssa_sessions SET expires_at = clock_timestamp() WHERE id = %s",
            (expired_path.split("/")[-1],),
        )
        conn.execute(
            "UPDATE ssa_jobs SET expires_at = clock_timestamp() WHERE id = %s",
            (old_job.split("/")[-1],),
        )

    restarted = Service()
    with TestClient(create_app(settings, service=restarted)) as client:
        for job, owner in ids:
            assert wait_job(client, job, owner)["error"]["code"] == "interrupted"
            assert "interrupted" in client.get(job + "/events", headers=owner).text
        assert client.get(kept_job, headers=kept_headers).json() == kept_result
        assert client.get(old_job, headers=kept_headers).status_code == 404
        assert client.get(expired_job, headers=expired_headers).status_code == 404
        assert not restarted.calls
        with psycopg.connect(**settings.catalog.postgres) as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM ssa_events WHERE job_id = %s",
                    (expired_job.split("/")[-1],),
                ).fetchone()[0]
                == 0
            )
        followup = request_path(submit(client, kept_path, kept_headers))
        assert wait_job(client, followup, kept_headers)["status"] == "completed"
        assert restarted.calls[0][1] == "phones"


def test_ready_and_worker_stage_failure(settings):
    class FailedService:
        def handle(self, *args, **kwargs):
            raise TimeoutError

    checks = {"postgres": True, "qdrant": True, "ollama": False}
    with TestClient(
        create_app(settings, service=FailedService(), readiness_probe=lambda: checks)
    ) as client:
        assert client.get("/healthz").status_code == 200
        assert client.get("/readyz").status_code == 503
        checks["ollama"] = True
        assert client.get("/readyz").json()["ready"] is True
        path, headers = session(client)
        job = request_path(submit(client, path, headers))
        assert wait_job(client, job, headers)["error"]["code"] == "search_error"


def test_lost_postgres_guard_rejects_requests_while_worker_is_blocked(settings):
    service = Service(blocked=True)
    app = create_app(settings, service=service, readiness_probe=lambda: {"postgres": True})
    with TestClient(app) as client:
        path, headers = session(client)
        job = request_path(submit(client, path, headers))
        try:
            assert service.entered.wait(3)
            assert client.get("/readyz").status_code == 200
            with psycopg.connect(**settings.catalog.postgres) as conn:
                assert conn.execute(
                    "SELECT pg_terminate_backend(%s, 1000)", (app.state.guard_pid,)
                ).fetchone()[0]
            assert app.state.worker.is_alive()
            assert client.get("/healthz").status_code == 200
            readiness = client.get("/readyz")
            assert readiness.status_code == 503
            assert readiness.json()["checks"]["worker"] is False
            assert client.get(job, headers=headers).status_code == 503
            assert client.post("/v1/sessions", headers=API_HEADER).status_code == 503
            assert client.post("/v1/sessions").status_code == 401
        finally:
            service.released.set()
