# syntax=docker/dockerfile:1

# ==============================================================================
# STAGE 1: BUILD (resolve and cache dependencies)
# ==============================================================================

FROM        python:3.12-slim-bookworm AS build

ARG         UID=1000
ARG         GID=1000
ENV         PROJECTPATH=/opt/aneepay-telegram-bot \
            UV_COMPILE_BYTECODE=1 \
            UV_LINK_MODE=copy \
            UV_PYTHON_DOWNLOADS=0 \
            PYTHONFAULTHANDLER=1 \
            PYTHONUNBUFFERED=1
RUN         groupadd -g "${GID}" appuser \
            && useradd -u "${UID}" -g "${GID}" -m appuser \
            && mkdir -p "${PROJECTPATH}" \
            && chown -R appuser:appuser "${PROJECTPATH}"
COPY        --from=ghcr.io/astral-sh/uv:0.11.8 /uv /uvx /usr/local/bin/
USER        appuser
WORKDIR     "${PROJECTPATH}"
COPY        --chown=appuser:appuser pyproject.toml uv.lock ./
RUN         --mount=type=cache,target=/home/appuser/.cache/uv,sharing=locked,uid=1000,gid=1000 \
            uv sync --no-install-project

# ==============================================================================
# STAGE 2: PRERELEASE (install runtime dependencies only)
# ==============================================================================

FROM        python:3.12-slim-bookworm AS prerelease

ARG         UID=1000
ARG         GID=1000
ENV         PROJECTPATH=/opt/aneepay-telegram-bot \
            UV_COMPILE_BYTECODE=1 \
            UV_LINK_MODE=copy \
            UV_PYTHON_DOWNLOADS=0 \
            PYTHONFAULTHANDLER=1 \
            PYTHONUNBUFFERED=1
RUN         groupadd -g "${GID}" appuser \
            && useradd -u "${UID}" -g "${GID}" -m appuser \
            && mkdir -p "${PROJECTPATH}" \
            && chown -R appuser:appuser "${PROJECTPATH}"
COPY        --from=ghcr.io/astral-sh/uv:0.11.8 /uv /uvx /usr/local/bin/
USER        appuser
WORKDIR     "${PROJECTPATH}"
COPY        --from=build --chown=appuser:appuser "${PROJECTPATH}/pyproject.toml" ./
COPY        --from=build --chown=appuser:appuser "${PROJECTPATH}/uv.lock" ./
COPY        --chown=appuser:appuser . ./
RUN         --mount=type=cache,target=/home/appuser/.cache/uv,sharing=locked,uid=1000,gid=1000 \
            uv sync --frozen --no-dev

# ==============================================================================
# STAGE 3: PRODUCTION (minimal final image)
# ==============================================================================

FROM        python:3.12-slim-bookworm AS production

LABEL       org.opencontainers.image.title="aneepay-telegram-bot"

ARG         UID=1000
ARG         GID=1000
ENV         PROJECTPATH=/opt/aneepay-telegram-bot \
            PYTHONFAULTHANDLER=1 \
            PYTHONDONTWRITEBYTECODE=1 \
            PYTHONUNBUFFERED=1 \
            TZ=UTC
ENV         PATH="${PROJECTPATH}/.venv/bin:${PATH}"
RUN         groupadd -g "${GID}" appuser \
            && useradd -u "${UID}" -g "${GID}" -m appuser \
            && mkdir -p /data \
            && chown appuser:appuser /data
WORKDIR     "${PROJECTPATH}"
USER        appuser
COPY        --from=prerelease --chown=root:root "${PROJECTPATH}" "${PROJECTPATH}"
VOLUME      ["/data"]
EXPOSE      9000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
            CMD ["python", "-m", "src.core.healthcheck"]
CMD         ["python", "-m", "src.main"]
