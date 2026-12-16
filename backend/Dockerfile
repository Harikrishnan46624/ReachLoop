# syntax=docker/dockerfile:1
# The ReachLoop backend: one image for the API, the journey worker and the dialler.
# Build from the repository root, which holds the pinned requirements:
#   docker build -f backend/Dockerfile -t reachloop-backend .
# Commands: the API by default; `reachloop-worker`, `reachloop-dialler`, `alembic upgrade head`
# and `reachloop <command>` for the rest. Settings come from REACHLOOP_* environment variables.

FROM python:3.14.7-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY requirements.txt ./
COPY backend/pyproject.toml backend/
COPY backend/src backend/src
# The pinned versions constrain the install; dev tools and the agent SDK are left out.
RUN python -m venv /opt/venv && /opt/venv/bin/pip install -c requirements.txt ./backend

FROM python:3.14.7-slim
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    REACHLOOP_OBJECT_DIR=/app/var/objects \
    # JSON lines on stdout for the log platform, and in /app/var/logs (mount a volume to keep them).
    REACHLOOP_LOG_FORMAT=json \
    REACHLOOP_LOG_DIR=/app/var/logs \
    # Trust X-Forwarded-For only from these addresses (the load balancer's); the rate limit keys
    # unauthenticated requests on the client address.
    FORWARDED_ALLOW_IPS=127.0.0.1
RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin reachloop
WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY backend/alembic.ini ./
COPY backend/migrations ./migrations
RUN mkdir -p var/objects var/logs && chown -R reachloop:reachloop var
USER reachloop
EXPOSE 8000
# Liveness is /healthz, readiness /readyz (it checks the database).
CMD ["uvicorn", "reachloop.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
