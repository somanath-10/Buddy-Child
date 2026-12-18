FROM python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2 AS deps
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never
COPY infrastructure/compose/uv-requirements.txt ./
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r uv-requirements.txt
COPY pyproject.toml uv.lock .python-version ./
# The final image reuses this identical dependency layer across code revisions.
RUN uv sync --locked --no-dev --no-install-project --no-cache

FROM deps AS build
COPY src ./src
RUN uv pip install --no-deps --target /app/project-runtime .

FROM python:3.12.13-slim-bookworm@sha256:4766d8b510c428e595d74b9cc5bbb2fae8e26316fffb4adc89908d79aacd58a2
WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=deps /app/.venv ./.venv
COPY --from=build /app/project-runtime ./.venv/lib/python3.12/site-packages
COPY alembic.ini ./
COPY migrations ./migrations
USER 65532:65532
CMD ["uvicorn", "buddy.gateway.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
