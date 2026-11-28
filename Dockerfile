ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.7
FROM ${UV_IMAGE} AS uv

FROM python:3.12-slim AS builder

ARG PACKAGE_INDEX=https://pypi.org/simple

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_HTTP_TIMEOUT=120 \
    UV_HTTP_RETRIES=2 \
    HF_HUB_OFFLINE=1 \
    HF_HOME=/models/huggingface

COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
COPY docker/wheels/ /wheels/
# Export retains the exact versions and hashes from the lock. Local wheels
# avoid repeated downloads on unreliable networks and must match those hashes.
RUN uv export --locked --no-dev --no-emit-project -o /tmp/requirements.txt > /dev/null \
    && uv venv /app/.venv \
    && uv pip install --python /app/.venv/bin/python --require-hashes --no-deps \
       --find-links /wheels --default-index "${PACKAGE_INDEX}" \
       --index https://download.pytorch.org/whl/cpu \
       --index-strategy unsafe-best-match -r /tmp/requirements.txt \
    && rm -r /wheels /tmp/requirements.txt
COPY src/ ./src/
RUN uv pip install --python /app/.venv/bin/python --no-deps \
    --default-index "${PACKAGE_INDEX}" .

FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    HF_HUB_OFFLINE=1 \
    HF_HOME=/models/huggingface
COPY --from=builder /app/.venv /app/.venv

CMD ["/app/.venv/bin/uvicorn", "smartphone_shopping_assistant.api:create_app", "--factory", "--host", "127.0.0.1", "--port", "8080"]
