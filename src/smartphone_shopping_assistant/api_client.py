"""Synchronous server-side HTTP adapter for the Streamlit dialogue."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic, sleep
from uuid import UUID, uuid4

import httpx
from dotenv import dotenv_values

from .contracts import FilterPatch, SearchFilters
from .workflow import ERROR_MESSAGE, STOP_MESSAGES, DialogueResponse

RESUME = "Продолжить ожидание"
PENDING = "Ответ ещё не получен. Продолжите ожидание этого запроса."
EXPIRED = "Сеанс API недоступен или истёк. Отправьте новый запрос."
INTERRUPTED = "Задание прервано перезапуском. Отправьте новый запрос."
CONFIG = "Подключение к API не настроено."
BUSY = "Диалог занят. Повторите запрос позже."
QUEUE_FULL = "Очередь поиска заполнена. Повторите запрос позже."
INVALID = "Проверьте запрос и фильтры. Максимальная длина запроса — 500 символов."
API_ENGLISH = {
    RESUME: "Resume waiting",
    PENDING: "The response has not arrived. Resume waiting for this request.",
    EXPIRED: "The API session is unavailable or expired. Submit a new request.",
    INTERRUPTED: "The job was interrupted by a restart. Submit a new request.",
    CONFIG: "The API connection is not configured.",
    BUSY: "The session is busy. Try again later.",
    QUEUE_FULL: "The search queue is full. Try again later.",
    INVALID: "Check the request and filters. The maximum request length is 500 characters.",
}

POLL_LIMIT = 185.0
POLL_INTERVAL = 1.0
HTTP_TIMEOUT = 5.0


@dataclass
class PendingMessage:
    payload: dict = field(repr=False)
    request_id: UUID | None = None


@dataclass
class RemoteSession:
    filters: SearchFilters = field(default_factory=SearchFilters)
    session_id: UUID | None = None
    session_token: str | None = field(default=None, repr=False)
    pending: PendingMessage | None = field(default=None, repr=False)


class APIClient:
    def __init__(self, url: str, api_key: str, *, transport: httpx.BaseTransport | None = None):
        self.url = url
        self._api_key = api_key
        self._transport = transport

    @classmethod
    def from_env(cls, path: Path = Path(".env")) -> APIClient:
        values = {**dotenv_values(path), **os.environ}
        return cls(
            values.get("SSA_API_URL") or "http://127.0.0.1:8080",
            values.get("SSA_API_KEY") or "",
        )

    def handle(
        self,
        text: str,
        session: RemoteSession,
        ui_changes: FilterPatch | None = None,
        *,
        language: str = "ru",
    ) -> DialogueResponse:
        if session.pending is not None:
            return self._error(session, PENDING)
        if not self._api_key.strip():
            return self._error(session, CONFIG)
        session.pending = PendingMessage(
            {
                "text": text,
                "language": language,
                "ui_changes": (
                    ui_changes.model_dump(mode="json", exclude_unset=True)
                    if ui_changes is not None
                    else {}
                ),
                "client_request_id": str(uuid4()),
            }
        )
        return self.resume(session)

    @staticmethod
    def _error(session: RemoteSession, message: str, request_id: UUID | None = None):
        return DialogueResponse(
            request_id=request_id or uuid4(),
            status="error",
            filters=session.filters,
            message=message,
        )

    def resume(self, session: RemoteSession) -> DialogueResponse:
        pending = session.pending
        if pending is None:
            return self._error(session, ERROR_MESSAGE)
        deadline = monotonic() + POLL_LIMIT
        try:
            with httpx.Client(
                base_url=self.url,
                headers={"X-API-Key": self._api_key},
                transport=self._transport,
                trust_env=False,
                timeout=HTTP_TIMEOUT,
            ) as client:
                if session.session_id is None:
                    created = client.post("/v1/sessions").raise_for_status().json()
                    session_id = UUID(created["session_id"])
                    token = created["session_token"]
                    if not isinstance(token, str) or not token:
                        raise ValueError("Missing session token")
                    session.session_id, session.session_token = session_id, token
                final = self._poll(client, session, pending, deadline)
                if final is not None:
                    session.pending = None
                    session.filters = final.filters
                    return final
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 404:
                session.session_id = session.session_token = session.pending = None
                session.filters = SearchFilters()
                return self._error(session, EXPIRED)
            if pending.request_id is None and status in (400, 401, 403, 409, 422, 429):
                session.pending = None
                message = {409: BUSY, 429: QUEUE_FULL, 400: INVALID, 422: INVALID}.get(
                    status, CONFIG
                )
                return self._error(session, message)
        except (httpx.RequestError, httpx.InvalidURL, KeyError, TypeError, ValueError):
            # Never expose transport exceptions, response bodies, or credential-bearing headers.
            pass
        if session.session_id is None:
            session.pending = None
            return self._error(session, ERROR_MESSAGE)
        return self._error(session, PENDING, pending.request_id)

    def _poll(
        self,
        client: httpx.Client,
        session: RemoteSession,
        pending: PendingMessage,
        deadline: float,
    ) -> DialogueResponse | None:
        headers = {"Authorization": f"Bearer {session.session_token}"}
        retry = True
        while (remaining := deadline - monotonic()) > 0:
            timeout = min(HTTP_TIMEOUT, remaining / 4)
            try:
                if pending.request_id is None:
                    submitted = (
                        client.post(
                            f"/v1/sessions/{session.session_id}/messages",
                            json=pending.payload,
                            headers=headers,
                            timeout=timeout,
                        )
                        .raise_for_status()
                        .json()
                    )
                    pending.request_id = UUID(submitted["request_id"])
                    retry = True
                    continue
                job = (
                    client.get(
                        f"/v1/requests/{pending.request_id}", headers=headers, timeout=timeout
                    )
                    .raise_for_status()
                    .json()
                )
            except httpx.RequestError:
                if not retry:
                    raise
                retry = False
            else:
                retry = True
                match job["status"]:
                    case "completed":
                        # Keep the canonical message so history follows the current UI language.
                        return DialogueResponse.model_validate(job["result"]["response"])
                    case "failed":
                        code = job["error"]["code"]
                        message = (
                            INTERRUPTED
                            if code == "interrupted"
                            else STOP_MESSAGES.get(code, ERROR_MESSAGE)
                        )
                        return self._error(session, message, pending.request_id)
                    case "queued" | "running":
                        pass
                    case _:
                        raise ValueError("Unknown request state")
            sleep(max(0, min(POLL_INTERVAL, deadline - monotonic())))
        return None
