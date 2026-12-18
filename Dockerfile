FROM python:3.12.16-slim-bookworm

COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /usr/local/bin/uv

WORKDIR /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1

COPY pyproject.toml uv.lock ./

RUN uv sync --locked --no-dev --no-install-project --no-cache

COPY nimbus/ ./nimbus/
COPY conf/ ./conf/
COPY data/ ./data/
COPY prompts/ ./prompts/

USER 10001

CMD ["uvicorn", "nimbus.api.domain:app", "--host", "0.0.0.0", "--port", "8000"]
