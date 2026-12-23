import pytest

from buddy.gateway.openapi import current_fixture_openapi


@pytest.mark.contract
@pytest.mark.gate("P12-T01")
def test_current_fixture_openapi_describes_draft_retry():
    paths = current_fixture_openapi()["paths"]
    for route in ("/api/v1/intent-drafts", "/api/v1/conversations/{conversation_id}/messages"):
        operation = paths[route]["post"]
        keys = [
            item
            for item in operation["parameters"]
            if item["in"] == "header" and item["name"] == "Idempotency-Key"
        ]
        assert len(keys) == 1
        assert keys[0]["required"] is False
        assert keys[0]["schema"]["maxLength"] == 128
        assert operation["responses"]["409"]["content"]["application/json"]["schema"] == {
            "$ref": "#/components/schemas/ErrorBody"
        }
    assert "/internal/metrics" not in paths


@pytest.mark.contract
@pytest.mark.gate("P12-T01")
def test_current_goal_options_contract_is_scoped_and_describes_errors():
    operation = current_fixture_openapi()["paths"]["/api/v1/goal-commit-options"]["get"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert any(
        item["in"] == "query"
        and item["name"] == "project_id"
        and item["required"] is True
        and item["schema"]["format"] == "uuid"
        for item in operation["parameters"]
    )
    for status, schema in (("200", "GoalCommitOptions"), ("422", "ErrorBody")):
        assert operation["responses"][status]["content"]["application/json"]["schema"] == {
            "$ref": f"#/components/schemas/{schema}"
        }


@pytest.mark.contract
@pytest.mark.gate("P12-T01")
def test_only_a_revoke_reply_reports_the_send_state():
    document = current_fixture_openapi()
    paths, schemas = document["paths"], document["components"]["schemas"]

    def reply(route):
        operation = paths[f"/api/v1/actions/{{action_id}}/{route}"]["post"]
        return operation["responses"]["202"]["content"]["application/json"]["schema"]

    assert reply("approval") == {"$ref": "#/components/schemas/DecisionReceipt"}
    assert reply("revoke") == {"$ref": "#/components/schemas/RevokeReceipt"}
    assert "effect_state" not in schemas["DecisionReceipt"]["properties"]
    revoke = schemas["RevokeReceipt"]
    assert revoke["additionalProperties"] is False
    assert set(revoke["required"]) == {
        "approval_id",
        "action_id",
        "state",
        "version",
        "effect_state",
    }
    assert schemas["EffectState"]["enum"] == [
        "NOT_STARTED",
        "EXECUTING",
        "SUCCEEDED",
        "FAILED",
        "UNKNOWN",
    ]
