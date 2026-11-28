# Независимый HTTP-сервис / Independent HTTP service

API v0.4 подключается через backend любой CMS или приложения. Ядро не зависит
от CMS: FastAPI принимает задания, PostgreSQL хранит диалоги/очередь/события,
один фоновый исполнитель вызывает существующий LangGraph и локальную Ollama.
Streamlit — HTTP-клиент того же API. Плагин конкретной CMS и публичный деплой
не входят в эту версию.

```mermaid
flowchart TD
    SITE[Сайт / приложение] --> CMS[Backend CMS / BFF]
    CMS --> API[FastAPI HTTP API]
    UI[Streamlit] --> API
    API --> STATE[(PostgreSQL: диалоги, задания, события)]
    STATE --> WORKER[Один фоновый исполнитель]
    WORKER --> GRAPH[LangGraph: диалог и поиск]
    GRAPH --> PG[(PostgreSQL: товары)]
    GRAPH --> Q[(Qdrant)]
    GRAPH --> LLM[Локальная Ollama]
    API -->|Опрос / SSE| CMS
```

## Запуск

Настройте `.env` по `.env.example`: существующие PostgreSQL/Qdrant/Ollama,
`SSA_API_KEY` — длинный случайный секрет backend, `SSA_API_URL=http://127.0.0.1:8080`.
В текущей локальной `.env` ключ уже подготовлен; в Git его нет. Для другой установки
создайте собственный ключ. `OLLAMA_URL` — базовый адрес, без `/api/chat`.

```bash
uv sync --dev --locked
uv run --locked uvicorn smartphone_shopping_assistant.api:create_app --factory --host 127.0.0.1 --port 8080
# в другом терминале:
uv run --locked streamlit run app.py --server.address 127.0.0.1 --server.port 8501
```

OpenAPI: http://127.0.0.1:8080/docs; liveness `/healthz`, готовность `/readyz`.
Запускайте один API-процесс, без `--workers`. Второй экземпляр отклоняется
блокировкой PostgreSQL. При потере блокировки readiness и рабочие методы дают 503.
Нет автоматического failover: остановите старый процесс перед заменой. Уже
отправленное обращение к внешней зависимости может закончиться позднее;
устаревший исполнитель не может записать результат и состояние диалога.

## Контракт интеграции

Все `/v1` требуют `X-API-Key`. Кроме создания диалога нужен
`Authorization: Bearer <session_token>`. Храните оба секрета на backend CMS;
не встраивайте общий ключ в JavaScript или мобильное приложение. CMS сопоставляет
покупателя с `session_id` и хранит токен на своей стороне. CORS по умолчанию
не открыт: браузер обращается к backend своего сайта, тот — к этому сервису.

| Метод | Путь | Результат |
|---|---|---|
| POST | `/v1/sessions` | 201: `session_id`, `session_token` |
| POST | `/v1/sessions/{id}/messages` | 202: `request_id` |
| GET | `/v1/requests/{id}` | состояние и результат/ошибка |
| GET | `/v1/requests/{id}/events` | SSE `status` / `step` |
| DELETE | `/v1/sessions/{id}` | 204; занятой диалог 409 |

Тело сообщения:

```json
{"text":"Show Samsung phones","language":"en","ui_changes":{},"client_request_id":"186d022d-fd12-46c7-8822-7466556735e6"}
```

`language`: ru/en, `text`: до 500 символов. `ui_changes` использует FilterPatch:
пропущенное поле сохраняет условие, явный null снимает его. Новый запрос — новый
UUID `client_request_id`. При сетевой неопределённости повторите ИСХОДНОЕ тело
с тем же UUID: получите то же задание. Изменённое тело с тем же UUID — 409.
Не создавайте новый запрос при переподключении SSE.

Состояния: queued/running/completed/failed. В completed: `result.generated_at`,
`result.display_message` на выбранном языке, `result.response` с карточками,
сравнением, фильтрами, шагами и диагностикой. В response.message остаётся
канонический текст для переключения языка Streamlit. Цены сериализуются
десятичными строками, не двоичными float. В failed — `error.code/message`.
SSE — HTTP-поток с заголовками авторизации; для продолжения передайте
`Last-Event-ID`. Итог прочитайте через GET задания. Не передавайте токен в URL.

По умолчанию очередь 4, одно активное задание на диалог; перегрузка 429,
занятость 409, неверный ключ 401, чужой/истёкший диалог или запрос 404.
Срок 180 с от приёма включает очередь. Внутри графа прежние пределы 8 вызовов
Ollama и 2 поисков. Непрерывное зависание сторонней библиотеки не отменяется
принудительно. История/результаты живут 24 ч (`SSA_TTL_SECONDS`), очередь задаётся
`SSA_QUEUE_SIZE`. После перезапуска завершённые результаты и диалоги доступны;
незавершённые задания явно помечаются interrupted. Новое сообщение продолжает
диалог с прежними фильтрами и UUID.

## Кэширование и данные

E5 загружается один раз на процесс. Кэша ответов для новых сообщений нет.
Сохранённый результат одного задания используется для опроса/идемпотентного
повтора, но не для нового запроса с другим UUID. Это снимок на generated_at:
карточки проверяются в PostgreSQL перед завершением. История — постоянные
служебные данные, а не кэш. Для свежей выдачи отправьте новое сообщение.
Цены исходного каталога исторические, валюта источника не подтверждена.

## Контейнер и подключение CMS

```bash
docker compose --profile assistant build assistant
docker compose --profile assistant up -d assistant
```

Профиль необязательный; базовые PostgreSQL/Qdrant запускаются как раньше.
Для текущего Linux используется host networking и listener 127.0.0.1:8080:
существующая Ollama на localhost доступна без изменения её сетевой привязки.
Модели не входят в образ и не скачиваются: `SSA_HF_CACHE` указывает существующий
HF-кэш, смонтированный read-only. Для другой ОС/сети настройте адреса зависимостей;
режим host networking не заявлен универсальным. `SSA_UV_IMAGE` позволяет выбрать
локальный bootstrap-образ uv; значение по умолчанию — официальный uv 0.13.7.

При нестабильной сети положите скачанные `.whl` в `docker/wheels/` перед
сборкой. Они исключены из Git; установщик проверяет версии и SHA-256 по
экспорту `uv.lock`. Остальные зависимости скачиваются из индексов пакетов.
`SSA_PACKAGE_INDEX` позволяет задать зеркало PyPI при сборке (по умолчанию
`https://pypi.org/simple`); CPU PyTorch остаётся в официальном индексе PyTorch.

Backend CMS выполняет POST с ключом, сохраняет session_id/token и UUID сообщения,
затем опрашивает GET или передаёт SSE своему frontend. Для удалённого сайта
нужен HTTPS reverse proxy на сервере API, с отключённой буферизацией SSE
(`proxy_buffering off`); готовность проверяется через `/readyz`. Не публикуйте
PostgreSQL/Qdrant/Ollama. TLS и публичное размещение здесь не выполнялись.

## English integration

This CMS-neutral service exposes the versioned HTTP contract above. Put the
integration key and per-session token in the CMS/application backend, never in
browser code. The frontend calls its own backend. Streamlit uses the same API.
Start one Uvicorn process; PostgreSQL persists sessions, jobs and SSE events.
POST returns 202 immediately. Poll the request or reconnect SSE with Last-Event-ID.
Reuse the original client_request_id and payload after an uncertain submission;
use a new UUID for a new message. Omitted filter fields retain constraints;
explicit null clears them. Results are timestamped snapshots, not a cache for
new prompts. No response cache or new model downloads were introduced.

The queue defaults to 4 and retention to 24h. A request has 180s including queue
wait; graph limits remain 8 Ollama calls and 2 searches. Restart preserves finished
results and conversation state; unfinished jobs fail explicitly as interrupted.
No automatic HA/failover: stop the old process before replacement. Readiness
rejects lost worker-lock ownership; stale workers cannot commit results.

The optional Linux Compose profile binds loopback and mounts the existing HF
cache read-only. Override SSA_UV_IMAGE for a preloaded uv bootstrap if necessary.
For unreliable networks, place downloaded wheels in `docker/wheels/` (ignored
by Git) and optionally set SSA_PACKAGE_INDEX to a PyPI mirror. Dependency
versions and SHA-256 hashes remain enforced from uv.lock; CPU PyTorch uses
its official index. Other packages still require network access.
For remote integration, terminate HTTPS at a reverse proxy and disable SSE
buffering. Public deployment and a specific CMS plugin are outside this version.

## Статус проверки / Verification status

Нативный сервис проверен с реальными PostgreSQL/Qdrant/Ollama: авторизация,
идемпотентность, SSE-replay, сохранение результата после перезапуска, сравнение
и поиск дешевле. Streamlit проверен через HTTP к этому API. 167 тестов проекта
и 172 теста независимого прогона с дополнительными пробами прошли.

2026-11-29: образ приложения собран, контейнерный запуск проверен на Linux.
После сбоев PyPI использованы локальные wheels Jinja2/safetensors, проверенные
по SHA-256 из `uv.lock`, зеркало PyPI Tsinghua и локальный bootstrap uv 0.13.7.
Остальные зависимости также установлены с обязательной проверкой хешей.
Сборка с официальными индексами без этих обходов здесь не подтверждена.

В контейнере прошли `/readyz`, реальный поиск через PostgreSQL/Qdrant/Ollama,
авторизация, идемпотентность и SSE-replay. После пересоздания контейнера
сохранились результат и диалог; сравнение двух товаров и поиск дешевле
с сохранением бренда прошли. Модели подключены из существующего read-only
кэша; кэш установщика и скачанные wheels в итоговый образ не включены.
Контейнер оставлен работающим на `127.0.0.1:8080`. Публичного внедрения
и приёмки владельцем нет.

On 2026-11-29, the Linux application image built successfully using verified
local Jinja2/safetensors wheels, the Tsinghua PyPI mirror and a local uv 0.13.7
bootstrap. Locked versions and SHA-256 hashes were enforced. An unassisted build
using only the default upstream sources remains unverified in this environment.
Container readiness, real retrieval/model calls, authentication, idempotency and
SSE replay passed. Recreating the container preserved results and conversation
state; comparison and cheaper-product follow-ups passed. Existing models are
mounted read-only; downloaded wheels and installer caches are absent from the
runtime image. The container is running on loopback port 8080. Public deployment
and owner acceptance have not been performed.
