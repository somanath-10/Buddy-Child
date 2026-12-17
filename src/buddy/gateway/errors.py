from typing import Literal

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict


class ErrorBody(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    code: str
    message: str
    request_id: str
    retryable: bool


class HealthBody(BaseModel):
    status: Literal["ok"] = "ok"


def error_response(
    request: Request,
    status: int,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    error = ErrorBody(
        code=code,
        message=message,
        request_id=request.state.request_id,
        retryable=retryable,
    )
    return JSONResponse(error.model_dump(), status_code=status, headers=headers)
