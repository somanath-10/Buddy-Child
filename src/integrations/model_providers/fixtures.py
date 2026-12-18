import json

from buddy.model_gateway.ports import Completion, ModelRequest
from integrations.model_providers.planning_fixture import plan_fixture
from integrations.model_providers.runtime_fixture import propose_tool


def complete(request: ModelRequest, family: str) -> Completion:
    payload: dict[str, object]
    if request.purpose in ("builder", "reviewer"):
        payload = propose_tool(request, family)
    elif request.purpose == "plan":
        payload = plan_fixture(request.owner_text or "")
    elif request.purpose == "inbox_summary":
        # No source words are echoed and no target or authority is ever granted here.
        payload = {
            "summary": "Untrusted inbox content was received for owner review.",
            "intent": "clarify",
            "target": None,
            "criteria": [],
            "ambiguities": [],
            "confidence": None,
        }
    else:
        owner = (request.owner_text or "").lower()
        if "review" in owner and "demo repo" in owner:
            intent, target = "review_repository", "demo"
        elif "explain" in owner:
            intent, target = "explain", None
        else:
            intent, target = "clarify", None
        payload = {
            "intent": intent,
            "target": target,
            "criteria": (
                ["Review the scoped repository"]
                if intent == "review_repository"
                else ["Explain the owner request"]
                if intent == "explain"
                else []
            ),
            "constraints": {"deploy": False},
            "ambiguities": ["Specify the intended task and target"] if intent == "clarify" else [],
            "confidence": 0.9 if intent != "clarify" else 0.3,
        }
    raw = json.dumps(payload, sort_keys=family == "b", separators=(",", ":"))
    size = len((request.owner_text or request.untrusted_text or "").encode())
    divisor = 4 if family == "a" else 3
    return Completion(raw, (size + divisor - 1) // divisor, (len(raw) + divisor - 1) // divisor)
