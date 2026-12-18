"""Trusted Activity-side adapter. No gateway connection or provider goes into a sandbox."""

import json
from re import fullmatch

from agent_runtime.tools import RuntimeDenied, authorize
from buddy.model_gateway.routing import Caller, Purpose
from buddy.model_gateway.service import GatewayError, ModelGateway
from common.runtime_fixture import RunTaskSpec


class FixtureModel:
    def __init__(self, gateway: ModelGateway) -> None:
        self._gateway = gateway

    async def propose(self, spec: RunTaskSpec, turn: int, observation: str) -> object:
        # Caller identity, cost scope and policy come from the validated Activity
        # spec, never a provider response or the repository's README.
        spec.validate()
        if (
            type(turn) is not int
            or not 1 <= turn <= spec.max_turns
            or type(observation) is not str
            or not fullmatch("[0-9a-f]{64}", observation)
        ):
            raise RuntimeDenied("MODEL_INPUT_DENIED")
        purpose: Purpose = "builder" if spec.role == "Builder" else "reviewer"
        prompt = json.dumps(
            {"template": "p06/2", "turn": turn, "observation_sha256": observation},
            separators=(",", ":"),
        )
        try:
            return await self._gateway.generate(
                purpose=purpose,
                caller=Caller("agent", purpose, spec.agent_version),
                project_id=spec.project_id,
                scope_id=spec.goal_id,
                policy="synthetic",
                untrusted_text=prompt,
                validate=lambda proposal: authorize(spec, turn, proposal).model_dump(),
            )
        except GatewayError as error:
            raise RuntimeDenied(error.code) from None
