import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from starlette.exceptions import HTTPException

from buddy.gateway.errors import ErrorBody, HealthBody, error_response
from buddy.gateway.settings import Settings
from common.database import DatabaseSettings

logger = logging.getLogger("uvicorn.error")
READY_TIMEOUT_SECONDS = 2


def create_app(
    settings: Settings | None = None, database: DatabaseSettings | None = None
) -> FastAPI:
    if settings is None:
        Settings()
    db = database or DatabaseSettings()
    if db.user != "buddy_gateway":
        raise ValueError("gateway requires its dedicated PostgreSQL identity")
    engine = create_async_engine(
        db.url(),
        connect_args={
            "connect_timeout": READY_TIMEOUT_SECONDS,
            "options": "-c statement_timeout=1000",
        },
        pool_size=2,
        max_overflow=0,
        pool_timeout=READY_TIMEOUT_SECONDS,
        pool_pre_ping=True,
        hide_parameters=True,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="Buddy Foundation",
        version="0.1.0",
        lifespan=lifespan,
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )

    @app.middleware("http")
    async def correlate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request_id = str(uuid4())
        request.state.request_id = request_id
        try:
            response = await call_next(request)
        except Exception:
            logger.error(json.dumps({"event": "request_error", "request_id": request_id}))
            response = error_response(
                request, 500, "INTERNAL_ERROR", "The request could not be completed."
            )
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

    return app
