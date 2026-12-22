"""One bounded private endpoint, used only by the separate shadow observer."""

import asyncio
import re
import ssl
from dataclasses import dataclass
from datetime import datetime
from hmac import compare_digest
from secrets import token_hex
from typing import Any

from common.advice import validate_advice, validate_request
from common.advice_auth import (
    ADVICE_PATH,
    ADVICE_TIMEOUT,
    AVAILABLE_HEADER,
    MAX_ADVICE_REQUEST,
    MAX_ADVICE_RESPONSE,
    NONCE_HEADER,
    SIGNATURE_HEADER,
    advice_signature,
    parse_utc_time,
)
from common.experience import canonical
from common.feed_auth import require_link_secrets
from common.internal_tls import internal_tls_context
from common.strict_json import decode_json

_MAX_HEAD = 4096
_TOKEN = re.compile(r"[0-9a-f]{64}")


class AdviceUnavailable(RuntimeError):
    """Transport error or unavailable read-only learner."""


class InvalidAdvice(AdviceUnavailable):
    """The bounded authenticated response failed validation."""


class AdviceTlsRejected(InvalidAdvice):
    """The configured private TLS trust or hostname check failed: a configuration
    or impersonation problem, not an outage of the learner."""


@dataclass(frozen=True, slots=True)
class AdviceReply:
    advice: dict[str, Any]
    snapshot_available_at: datetime


class AdviceClient:
    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        signing_key: str,
        *,
        tls_ca_file: str | None = None,
    ) -> None:
        if (
            host not in {"child-advice", "127.0.0.1"}
            or type(port) is not int
            or not 1 <= port <= 65535
        ):
            raise ValueError("invalid private advice endpoint")
        require_link_secrets(token, signing_key)
        self._host, self._port, self._token = host, port, token
        self._signing_key = signing_key
        self._tls = internal_tls_context(tls_ca_file)

    async def rank(self, request: dict[str, Any]) -> AdviceReply:
        nonce = token_hex(16)
        try:
            checked = validate_request(request)
            payload = canonical(checked)
            if len(payload) > MAX_ADVICE_REQUEST:
                raise ValueError
        except (ValueError, RecursionError) as error:
            raise InvalidAdvice("INVALID_ADVICE_REQUEST") from error
        head = "\r\n".join(
            (
                f"POST {ADVICE_PATH} HTTP/1.1",
                f"Host: {self._host}:{self._port}",
                f"Authorization: Bearer {self._token}",
                f"{NONCE_HEADER}: {nonce}",
                "Content-Type: application/json",
                f"Content-Length: {len(payload)}",
                "Connection: close",
                "",
                "",
            )
        ).encode("ascii")
        try:
            async with asyncio.timeout(ADVICE_TIMEOUT):
                reader, writer = await asyncio.open_connection(
                    self._host, self._port, limit=_MAX_HEAD, ssl=self._tls
                )
                try:
                    writer.write(head + payload)
                    await writer.drain()
                    block = await reader.readuntil(b"\r\n\r\n")
                    if len(block) > _MAX_HEAD:
                        raise InvalidAdvice("INVALID_ADVICE_RESPONSE")
                    status, length, available, signature = _head(block)
                    raw = await reader.readexactly(length)
                finally:
                    writer.close()
            if not compare_digest(
                signature, advice_signature(self._signing_key, nonce, status, available, raw)
            ):
                raise InvalidAdvice("INVALID_ADVICE_SIGNATURE")
            observed_available = parse_utc_time(available)
            validated = validate_advice(decode_json(raw), checked)
            return AdviceReply(validated, observed_available)
        except (ssl.SSLEOFError, ssl.SSLZeroReturnError) as error:
            raise AdviceUnavailable("ADVICE_UNAVAILABLE") from error
        except ssl.SSLError as error:
            # Certificate, hostname or protocol mismatch; never retried as plaintext.
            raise AdviceTlsRejected("ADVICE_TLS_REJECTED") from error
        except (TimeoutError, OSError, asyncio.IncompleteReadError) as error:
            raise AdviceUnavailable("ADVICE_UNAVAILABLE") from error
        except (ValueError, asyncio.LimitOverrunError, RecursionError) as error:
            raise InvalidAdvice("INVALID_ADVICE_RESPONSE") from error


def _head(block: bytes) -> tuple[int, int, str, str]:
    status_line, *headers = block[:-4].decode("ascii").split("\r\n")
    match = re.fullmatch(r"HTTP/1\.[01] ([0-9]{3}) [ -~]*", status_line)
    if not match:
        raise InvalidAdvice("INVALID_ADVICE_RESPONSE")
    status = int(match[1])
    if status != 200:
        raise AdviceUnavailable("ADVICE_UNAVAILABLE")
    values: dict[str, str] = {}
    required = {"content-length", "content-type", AVAILABLE_HEADER, SIGNATURE_HEADER}
    for line in headers:
        key, sep, raw = line.partition(":")
        key = key.lower()
        if (
            not sep
            or not re.fullmatch(r"[a-z0-9-]+", key)
            or key
            in {
                "transfer-encoding",
                "content-encoding",
            }
        ):
            raise InvalidAdvice("INVALID_ADVICE_RESPONSE")
        if key in required:
            if key in values:
                raise InvalidAdvice("INVALID_ADVICE_RESPONSE")
            values[key] = raw.strip(" ")
    if (
        set(values) != required
        or values["content-type"].lower() != "application/json"
        or not re.fullmatch(r"[1-9][0-9]{0,4}", values["content-length"])
        or not _TOKEN.fullmatch(values[SIGNATURE_HEADER])
        or not re.fullmatch(r"[0-9TZ:.-]{27}", values[AVAILABLE_HEADER])
    ):
        raise InvalidAdvice("INVALID_ADVICE_RESPONSE")
    length = int(values["content-length"])
    if length > MAX_ADVICE_RESPONSE:
        raise InvalidAdvice("INVALID_ADVICE_RESPONSE")
    return status, length, values[AVAILABLE_HEADER], values[SIGNATURE_HEADER]
