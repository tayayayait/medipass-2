FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

WORKDIR /app

# Install uv
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

COPY pyproject.toml uv.lock README.md ./
COPY data ./data
COPY src ./src

RUN uv sync --locked --no-dev

EXPOSE 8000

CMD ["sh", "-c", "exec /app/.venv/bin/uvicorn medipass.adapters.api_server:app --host 0.0.0.0 --port \"$PORT\""]
