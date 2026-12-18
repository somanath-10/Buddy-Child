from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

FIXTURE_ISSUER = "https://buddy-fixture.invalid"
FIXTURE_AUDIENCE = "buddy-local-api"
FIXTURE_TOKEN_TTL = 900


class AuthenticationDenied(Exception):
    pass


@dataclass(frozen=True, slots=True)
class VerifiedIdentity:
    issuer: str
    subject: str


class TokenVerifier(Protocol):
    """Yield OIDC identity only after verifying issuer, audience, signature and lifetime."""

    def verify(self, token: str) -> VerifiedIdentity: ...


class _Claims(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    iss: str = Field(max_length=200)
    sub: str = Field(min_length=1, max_length=200)
    aud: str
    iat: int
    exp: int


class FixtureTokenVerifier:
    """Local fixture issuer, enabled only by explicit dev/test settings."""

    def __init__(self, key: str) -> None:
        self._key = key

    def verify(self, token: str) -> VerifiedIdentity:
        try:
            claims = _Claims.model_validate(
                jwt.decode(
                    token,
                    self._key,
                    algorithms=["HS256"],
                    issuer=FIXTURE_ISSUER,
                    audience=FIXTURE_AUDIENCE,
                    options={"require": ["iss", "sub", "aud", "iat", "exp"], "strict_aud": True},
                )
            )
            if not 0 < claims.exp - claims.iat <= FIXTURE_TOKEN_TTL:
                raise AuthenticationDenied
        except (jwt.InvalidTokenError, ValidationError, OverflowError, TypeError) as error:
            raise AuthenticationDenied from error
        return VerifiedIdentity(claims.iss, claims.sub)


def issue_fixture_token(key: str, subject: str) -> str:
    issued = int(datetime.now(UTC).timestamp())
    claims = _Claims(
        iss=FIXTURE_ISSUER,
        sub=subject,
        aud=FIXTURE_AUDIENCE,
        iat=issued,
        exp=issued + FIXTURE_TOKEN_TTL,
    )
    return jwt.encode(claims.model_dump(), key, algorithm="HS256")
