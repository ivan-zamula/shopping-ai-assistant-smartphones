ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.7
FROM ${UV_IMAGE} AS uv

FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_HTTP_TIMEOUT=120 \
    UV_HTTP_RETRIES=2 \
    HF_HUB_OFFLINE=1 \
    HF_HOME=/models/huggingface

COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache
COPY src/ ./src/
RUN uv sync --locked --no-dev --no-editable --no-cache

CMD ["/app/.venv/bin/uvicorn", "smartphone_shopping_assistant.api:create_app", "--factory", "--host", "127.0.0.1", "--port", "8080"]
