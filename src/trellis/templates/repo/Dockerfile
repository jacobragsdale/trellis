# syntax=docker/dockerfile:1
# The image Airflow runs: `trellis run MODEL --params models/MODEL/params/default.json --as-of DATE`, with the portfolios
# the model lists, or `--portfolios ...`. Build it with the commit, which every run's snapshot records:
# docker build --build-arg GIT_SHA=$(git rev-parse HEAD) .
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
# SQL Server's driver, mssql-python, bundles its ODBC driver, which links against these. tini runs as the container's
# first process, reaps the run's worker processes, and passes the scheduler's SIGTERM on to trellis, which unwinds the
# run, records the stop in the termination log and exits 1.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends libltdl7 libkrb5-3 libgssapi-krb5-2 tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --no-create-home trellis
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
# Dependencies first, so a code change rebuilds only the last layers. An internal index needs its credentials here,
# as a build secret, such as --mount=type=secret,id=uv_index,env=UV_INDEX_INTERNAL_PASSWORD.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --frozen --no-dev --no-install-project
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
RUN /app/.venv/bin/python -c "import importlib, sys; \
try: importlib.import_module('fi_core.auth._desktop'); \
except ImportError: sys.exit(0); \
sys.exit('ERROR: dev-only fi_core.auth._desktop must not be importable in production image')"
ARG GIT_SHA
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1 TRELLIS_GIT_SHA=$GIT_SHA
USER 10001
ENTRYPOINT ["tini", "--", "trellis"]
CMD ["--help"]
