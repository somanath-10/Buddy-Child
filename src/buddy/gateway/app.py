import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from time import perf_counter
from typing import TYPE_CHECKING
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from starlette.exceptions import HTTPException

from buddy.gateway.access import FixtureSurface, install_access
from buddy.gateway.errors import ErrorBody, HealthBody, error_response
from buddy.gateway.failures import log_failure
from buddy.gateway.settings import Settings
from buddy.identity.tokens import FixtureTokenVerifier
from buddy.module_events.progress import BoundedProgressBus
from buddy.observability.runtime import FleetTelemetry, route_group
from common.database import DatabaseSettings

if TYPE_CHECKING:
    from integrations.object_store import BlobStore

logger = logging.getLogger("uvicorn.error")
READY_TIMEOUT_SECONDS = 2


def create_app(
    settings: Settings | None = None,
    database: DatabaseSettings | None = None,
    *,
    fixture_surface: FixtureSurface = "current",
    allow_isolated_goals: bool = False,
    artifact_store: "BlobStore | None" = None,
    telemetry: FleetTelemetry | None = None,
) -> FastAPI:
    settings = settings or Settings()
    if fixture_surface not in (
        "p01",
        "p02",
        "p03",
        "p04",
        "p05",
        "p06",
        "p07",
        "p09",
        "p11",
        "current",
    ) or (fixture_surface != "current" and settings.env != "test"):
        raise ValueError("historical fixture surfaces are test-only")
    if allow_isolated_goals and (settings.env != "test" or fixture_surface != "current"):
        raise ValueError("isolated goals require the current disposable test fixture")
    if telemetry is None and os.getenv("BUDDY_LOCAL_OBSERVABILITY") == "1":
        telemetry = FleetTelemetry()
    db = database or DatabaseSettings()
    if db.user != "buddy_gateway":
        raise ValueError("gateway requires its dedicated PostgreSQL identity")

    def pool(size: int) -> AsyncEngine:
        return create_async_engine(
            db.url(),
            connect_args={
                "connect_timeout": READY_TIMEOUT_SECONDS,
                "options": "-c statement_timeout=1000",
            },
            pool_size=size,
            max_overflow=0,
            pool_timeout=READY_TIMEOUT_SECONDS,
            pool_pre_ping=True,
            hide_parameters=True,
        )

    engine = pool(settings.gateway_pool_size)
    # Identity-denial audits never compete with authenticated owner requests.
    denial_engine = pool(1)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await engine.dispose()
            await denial_engine.dispose()
            if telemetry is not None:
                telemetry.close()

    app = FastAPI(
        title="Buddy Foundation",
        version="0.1.0",
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )

    app.state.progress = BoundedProgressBus()

    @app.middleware("http")
    async def correlate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = str(uuid4())
        request.state.request_id = request_id

        async def dispatch() -> Response:
            try:
                return await call_next(request)
            except Exception as error:
                log_failure("request_error", request, error)
                return error_response(
                    request, 500, "INTERNAL_ERROR", "The request could not be completed."
                )

        if telemetry is not None and request.url.path != "/internal/metrics":
            started = perf_counter()
            with telemetry.span("gateway.request", request_id) as span:
                with telemetry.span("gateway.dispatch", request_id):
                    response = await dispatch()
                route = route_group(getattr(request.scope.get("route"), "path", None))
                telemetry.request(
                    span, request_id, route, response.status_code, perf_counter() - started
                )
        else:
            response = await dispatch()
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Correlation-ID"] = request_id
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> Response:
        match error.status_code:
            case 404:
                code, message = "NOT_FOUND", "Resource not found."
            case 405:
                code, message = "METHOD_NOT_ALLOWED", "Method not allowed."
            case _:
                code, message = "HTTP_ERROR", "The request could not be completed."
        headers = (
            {"Allow": error.headers["Allow"]}
            if error.headers and "Allow" in error.headers
            else None
        )
        return error_response(request, error.status_code, code, message, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, _: RequestValidationError) -> Response:
        return error_response(request, 422, "INVALID_REQUEST", "Invalid request.")

    @app.get("/health/live", response_model=HealthBody)
    async def live() -> HealthBody:
        return HealthBody()

    @app.get("/health/ready", response_model=HealthBody, responses={503: {"model": ErrorBody}})
    async def ready(request: Request) -> HealthBody | Response:
        try:
            async with asyncio.timeout(READY_TIMEOUT_SECONDS):
                async with engine.connect() as connection:
                    await connection.execute(text("SELECT 1"))
        except (SQLAlchemyError, TimeoutError):
            logger.warning(
                json.dumps(
                    {"event": "readiness_unavailable", "request_id": request.state.request_id}
                )
            )
            return error_response(
                request,
                503,
                "DEPENDENCY_UNAVAILABLE",
                "A required dependency is unavailable.",
                retryable=True,
            )
        return HealthBody()

    if telemetry is not None:

        @app.get("/internal/metrics", include_in_schema=False)
        async def metrics() -> Response:
            return Response(telemetry.prometheus(), media_type="text/plain; version=0.0.4")

    if settings.dev_fixtures:
        assert settings.fixture_auth_key is not None and settings.fixture_ingress_key is not None
        install_access(
            app,
            engine,
            settings,
            FixtureTokenVerifier(settings.fixture_auth_key.get_secret_value()),
            settings.fixture_ingress_key.get_secret_value(),
            fixture_surface=fixture_surface,
            artifact_store=artifact_store,
            allow_isolated_goals=allow_isolated_goals,
            audit_engine=denial_engine,
        )
    return app
