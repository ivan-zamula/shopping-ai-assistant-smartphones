"""Exercise the Streamlit adapter through the HTTP wire boundary."""

import json
from uuid import uuid4

import httpx
import pytest

from smartphone_shopping_assistant import api_client
from smartphone_shopping_assistant.api_client import APIClient, RemoteSession
from smartphone_shopping_assistant.contracts import FilterPatch
from smartphone_shopping_assistant.workflow import DialogueResponse

SESSION, JOB = str(uuid4()), str(uuid4())
KEY, TOKEN = "synthetic-key", "synthetic-token"


def _created():
    return httpx.Response(201, json={"session_id": SESSION, "session_token": TOKEN})


def _accepted():
    return httpx.Response(202, json={"request_id": JOB})


def _completed():
    answer = DialogueResponse(
        request_id=uuid4(),
        status="empty",
        message="Подходящие товары не выбраны.",
        filters={"brands": ["Acme"]},
    )
    return httpx.Response(
        200,
        json={
            "status": "completed",
            "result": {
                "generated_at": "2026-11-28T12:00:00Z",
                "language": "en",
                "display_message": "No suitable products were selected.",
                "response": answer.model_dump(mode="json"),
            },
        },
    )


def _client(handler):
    return APIClient("http://local-api:8080", KEY, transport=httpx.MockTransport(handler))


def test_lost_post_response_reuses_exact_payload_and_preserves_null(monkeypatch):
    monkeypatch.setattr(api_client, "POLL_INTERVAL", 0)
    bodies = []
    reads = []

    def handler(request):
        assert request.headers["X-API-Key"] == KEY
        assert KEY not in str(request.url) and TOKEN not in str(request.url)
        if request.url.path == "/v1/sessions":
            assert request.method == "POST"
            assert "Authorization" not in request.headers
            return _created()
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        if request.method == "POST":
            assert request.url.path == f"/v1/sessions/{SESSION}/messages"
            bodies.append(json.loads(request.content))
            if len(bodies) == 1:
                raise httpx.ReadTimeout("lost after acceptance", request=request)
            return _accepted()
        assert request.url.path == f"/v1/requests/{JOB}"
        reads.append(request)
        return httpx.Response(200, json={"status": "queued"}) if len(reads) == 1 else _completed()

    session = RemoteSession()
    answer = _client(handler).handle("", session, FilterPatch(price=None), language="en")
    assert len(bodies) == 2 and bodies[0] == bodies[1]
    assert bodies[0]["ui_changes"] == {"price": None}
    assert bodies[0]["language"] == "en"
    assert session.filters.brands == ["Acme"]
    assert session.pending is None and TOKEN not in repr(session)
    assert answer.message == "Подходящие товары не выбраны."


def test_poll_limit_then_resume_uses_get_only(monkeypatch):
    now = 0

    def advance(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(api_client, "monotonic", lambda: now)
    monkeypatch.setattr(api_client, "sleep", advance)
    calls = []

    def handler(request):
        calls.append(request.method)
        if request.url.path == "/v1/sessions":
            return _created()
        if request.method == "POST":
            assert json.loads(request.content)["ui_changes"] == {}
            return _accepted()
        if now < 185:
            return httpx.Response(200, json={"status": "running"})
        return _completed()

    session = RemoteSession()
    client = _client(handler)
    result = client.handle("phones", session)
    assert result.message == api_client.PENDING and now == 185
    assert session.pending is not None
    assert client.handle("another query", session).message == api_client.PENDING
    assert client.resume(session).status == "empty"
    assert calls.count("POST") == 2 and session.pending is None


@pytest.mark.parametrize("failure", ["queue", "job"])
def test_terminal_failure_keeps_filters_and_clears_pending(failure):
    def handler(request):
        if request.url.path == "/v1/sessions":
            return _created()
        if request.method == "POST":
            return (
                httpx.Response(429, json={"detail": TOKEN}) if failure == "queue" else _accepted()
            )
        return httpx.Response(
            200,
            json={
                "status": "failed",
                "error": {"code": "interrupted", "message": TOKEN},
            },
        )

    session = RemoteSession()
    session.filters.brands = ["Acme"]
    result = _client(handler).handle("phones", session)
    expected = api_client.QUEUE_FULL if failure == "queue" else api_client.INTERRUPTED
    assert result.status == "error" and result.message == expected
    assert session.filters.brands == ["Acme"] and session.pending is None
