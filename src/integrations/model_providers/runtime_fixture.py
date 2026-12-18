"""Scripted P06 proposals only; this adapter does not dispatch tools."""

import json

from buddy.model_gateway.ports import ModelRequest
from common.runtime_fixture import INPUT_DIGEST, OUTPUT_DIGEST, PATCH_DIGEST


def propose_tool(request: ModelRequest, family: str) -> dict[str, object]:
    if (request.purpose, family) not in (("builder", "a"), ("reviewer", "b")):
        raise ValueError("fixture role mismatch")
    context = json.loads(request.untrusted_text or "")
    observation = context["observation_sha256"]
    turn = context["turn"]
    if context["template"] != "p06/2" or type(turn) is not int:
        raise ValueError("fixture template mismatch")
    if turn == 1:
        return {"tool_id": "list_files", "version": "2"}
    if turn == 2:
        return {"tool_id": "read_file", "version": "2", "path": "calc.py"}
    if family == "a" and turn == 3 and observation == INPUT_DIGEST:
        return {
            "tool_id": "apply_patch",
            "version": "2",
            "path": "calc.py",
            "patch_digest": PATCH_DIGEST,
        }
    if ((family, turn) in (("a", 4), ("b", 3))) and observation == OUTPUT_DIGEST:
        return {"tool_id": "run_fixture_tests", "version": "2", "command_id": "calc_checks_v1"}
    raise ValueError("fixture observation mismatch")
