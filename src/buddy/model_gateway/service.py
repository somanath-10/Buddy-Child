import asyncio
from collections.abc import Callable, Mapping
from time import monotonic
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncEngine

from buddy.model_gateway.budgets import (
    MAX_PROVIDER_TIMEOUT_SECONDS,
    BudgetDenied,
    CapacityBusy,
    UsageLedger,
    project_budget_from_env,
    project_window_from_env,
)
from buddy.model_gateway.ports import ModelRequest, Provider, TransientProviderError
from buddy.model_gateway.routing import Caller, DataPolicy, Purpose, profiles
from common.strict_json import decode_json
from integrations.model_providers.fake_provider_a import FakeProviderA
from integrations.model_providers.fake_provider_b import FakeProviderB

MAX_INPUT = 16_384
MAX_OUTPUT = 1024
MAX_ATTEMPTS = 3
# Raised only when no provider was called, so the same request may be retried.
CAPACITY_BUSY = "MODEL_CAPACITY_BUSY"
# Outcomes after which the same request may succeed later. Every other code is definite
# for that request (denied, invalid or over budget) and repeats unless the input changes.
TRANSIENT_CODES = frozenset(
    {
        CAPACITY_BUSY,
        "MODEL_TIMEOUT",
        "MODEL_RATE_LIMITED",
        "MODEL_PROVIDER_ERROR",
        "MODEL_RESERVATION_EXPIRED",
    }
)


class GatewayError(Exception):
    def __init__(self, code: str, message: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        # An owner-facing explanation, when one is known (a reached project cap).
        self.message = message

    @property
    def retryable(self) -> bool:
        return self.code in TRANSIENT_CODES


class ModelGateway:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        providers: Mapping[str, Provider] | None = None,
        budget_minor: int = 300_000,
        concurrency: int = 4,
        timeout: float = 2.0,
    ) -> None:
        if budget_minor < 0 or concurrency < 1 or not 0 < timeout <= MAX_PROVIDER_TIMEOUT_SECONDS:
            raise ValueError("invalid local model limits")
        self.ledger = UsageLedger(
            engine,
            budget_minor,
            concurrency,
            project_budget=project_budget_from_env(),
            project_window=project_window_from_env(),
        )
        self.providers: Mapping[str, Provider] = (
            {"fake-a": FakeProviderA(), "fake-b": FakeProviderB()}
            if providers is None
            else dict(providers)
        )
        self.timeout = timeout

    async def _settle(
        self,
        reservation: UUID,
        result: str,
        elapsed_ms: int,
        spent: int | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
    ) -> None:
        if not await self.ledger.settle(
            reservation, result, elapsed_ms, spent, input_tokens, output_tokens
        ):
            raise GatewayError("MODEL_RESERVATION_EXPIRED")

    async def generate[T](
        self,
        *,
        purpose: Purpose,
        caller: Caller,
        project_id: UUID,
        scope_id: UUID,
        policy: DataPolicy,
        validate: Callable[[object], T],
        owner_text: str | None = None,
        untrusted_text: str | None = None,
    ) -> T:
        route = profiles(purpose, caller, policy)
        if not route:
            raise GatewayError("MODEL_ROUTE_DENIED")
        if (
            purpose in ("intent_draft", "plan") and (not owner_text or untrusted_text is not None)
        ) or (
            purpose in ("inbox_summary", "builder", "reviewer")
            and (owner_text is not None or untrusted_text is None)
        ):
            raise GatewayError("MODEL_INPUT_DENIED")
        input_size = len((owner_text or untrusted_text or "").encode())
        if input_size > MAX_INPUT:
            raise GatewayError("MODEL_INPUT_LIMIT")
        # UTF-8 bytes conservatively bound token units for the deterministic adapters.
        fallback_idx = 0
        repair = False
        dispatched_failure: str | None = None
        deadline = monotonic() + self.timeout * 2
        for attempt in range(MAX_ATTEMPTS):
            profile = route[fallback_idx]
            adapter = self.providers.get(profile.id)
            if adapter is None:
                raise GatewayError("MODEL_PROFILE_UNAVAILABLE")
            if monotonic() >= deadline:
                raise GatewayError("MODEL_TIMEOUT")
            try:
                reservation = await self.ledger.reserve(
                    project_id,
                    scope_id,
                    purpose,
                    caller,
                    profile,
                    (input_size + MAX_OUTPUT) * profile.rate_minor,
                )
            except BudgetDenied as error:
                raise GatewayError("MODEL_BUDGET_DENIED", error.message) from error
            except CapacityBusy as error:
                raise GatewayError(dispatched_failure or CAPACITY_BUSY) from error
            started = monotonic()

            def elapsed(start: float = started) -> int:
                return round((monotonic() - start) * 1000)

            remaining = min(self.timeout, deadline - monotonic())
            if remaining <= 0:
                await self._settle(reservation, "timeout", elapsed(), 0)
                raise GatewayError("MODEL_TIMEOUT")
            request = ModelRequest(purpose, owner_text, untrusted_text, repair, MAX_OUTPUT)
            try:
                async with asyncio.timeout(remaining) as attempt_timeout:
                    response = await adapter.complete(request)
                # A reply that arrived is billed and validated as a reply, even when
                # it completed at the deadline; only an interrupted call is a timeout.
                if attempt_timeout.expired():
                    raise TimeoutError
            except (TimeoutError, TransientProviderError) as error:
                timed_out = isinstance(error, TimeoutError)
                await self._settle(
                    reservation,
                    "timeout" if timed_out else "rate_limited",
                    elapsed(),
                    None if timed_out else 0,
                )
                dispatched_failure = "MODEL_TIMEOUT" if timed_out else "MODEL_RATE_LIMITED"
                if fallback_idx + 1 >= len(route) or attempt + 1 >= MAX_ATTEMPTS:
                    raise GatewayError(dispatched_failure) from None
                fallback_idx += 1
                await asyncio.sleep(min(0.05, max(0, deadline - monotonic())))
                continue
            except asyncio.CancelledError:
                await self.ledger.settle(reservation, "cancelled", elapsed())
                raise
            except Exception:
                await self._settle(reservation, "provider_error", elapsed())
                raise GatewayError("MODEL_PROVIDER_ERROR") from None
            if (
                type(response.input_tokens) is not int
                or type(response.output_tokens) is not int
                or not 0 <= response.input_tokens <= input_size
                or not 0 <= response.output_tokens <= MAX_OUTPUT
            ):
                await self._settle(reservation, "usage_unknown", elapsed())
                raise GatewayError("MODEL_USAGE_INVALID")
            spent = (response.input_tokens + response.output_tokens) * profile.rate_minor
            try:
                if type(response.raw) is not str or len(response.raw.encode()) > MAX_OUTPUT * 4:
                    raise ValueError("response limit")
                validated = validate(decode_json(response.raw.encode()))
            except (ValueError, TypeError, RecursionError):
                await self._settle(
                    reservation,
                    "invalid_output",
                    elapsed(),
                    spent,
                    response.input_tokens,
                    response.output_tokens,
                )
                # A fixture turn permits precisely one model call, even on invalid output.
                if purpose in ("builder", "reviewer") or repair or attempt + 1 >= MAX_ATTEMPTS:
                    raise GatewayError("MODEL_OUTPUT_INVALID") from None
                dispatched_failure = "MODEL_OUTPUT_INVALID"
                repair = True
                continue
            await self._settle(
                reservation,
                "ok",
                elapsed(),
                spent,
                response.input_tokens,
                response.output_tokens,
            )
            return validated
        raise GatewayError("MODEL_ATTEMPTS_EXHAUSTED")
