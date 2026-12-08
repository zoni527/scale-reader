# The weight worker as a container image. Built by compose.yml (docker compose up -d --build).
FROM python:3.13-slim

# uv, from its official image: installs exactly the versions in uv.lock
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /bin/uv

WORKDIR /app

# Dependencies first, code second: Docker reuses the dependency layer as long as
# pyproject.toml and uv.lock don't change, so a code change rebuilds in seconds
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

COPY *.py schema.sql ./
COPY templates/ templates/

# Don't run as root inside the container
RUN useradd --system --no-create-home worker
USER worker

# Log lines go straight to `docker compose logs`, not into a buffer
ENV PYTHONUNBUFFERED=1
CMD ["/app/.venv/bin/python", "worker.py"]
