FROM python:3.12.16-alpine3.25@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc AS deps
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never
COPY infrastructure/compose/uv-requirements.txt ./
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r uv-requirements.txt
COPY pyproject.toml uv.lock ./
# The final image reuses this identical dependency layer across code revisions.
# The base image supplies Python; .python-version is for development machines.
RUN uv sync --python /usr/local/bin/python3 --locked --no-dev --no-install-project --no-cache

FROM deps AS build
COPY src ./src
RUN uv pip install --no-deps --target /app/project-runtime .

FROM python:3.12.16-alpine3.25@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
# Alpine security rebuilds published after the pinned base. Nothing installs packages at run time.
RUN apk upgrade --no-cache \
    && rm -rf /usr/local/lib/python3.12/site-packages/pip* /usr/local/lib/python3.12/ensurepip \
        /usr/local/bin/pip*
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=deps /app/.venv ./.venv
COPY --from=build /app/project-runtime ./.venv/lib/python3.12/site-packages
COPY alembic.ini ./
COPY migrations ./migrations
USER 65532:65532
CMD ["uvicorn", "buddy.gateway.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
