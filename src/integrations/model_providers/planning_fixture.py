import json


def plan_fixture(context_text: str) -> dict[str, object]:
    context = json.loads(context_text)
    header = {
        "schema_version": 2,
        "goal_id": context["goal_id"],
        "revision": context["revision"],
        "scope_digest": context["scope_digest"],
        "registry_manifest_id": context["registry_manifest_id"],
        "strategy_catalog_version": context["strategy_catalog_version"],
        "criteria_version": context["criteria_version"],
    }
    if context.get("required_predicates") == ["tests_pass"]:
        return {
            **header,
            "tasks": [
                {
                    "task_id": "patch" if builder else "verify",
                    "capability_id": "builder.patch" if builder else "reviewer.verify",
                    "task_type": "backend_optimization" if builder else "regression_test",
                    "strategy_proposal": "baseline_first" if builder else "test_first",
                    "depends_on": [] if builder else ["patch"],
                    "required": True,
                    "timeout_seconds": 12,
                    "input_refs": [context["target_ref"]]
                    if builder
                    else [context["target_ref"], "tests_ref"],
                    "success_criteria": [
                        {
                            "predicate_id": "tests_pass",
                            "evidence_ref": "tests_ref",
                            "comparison": "equals",
                            "expected": True,
                            "unit": "boolean",
                        }
                    ],
                }
                for builder in (True, False)
            ],
        }
    return {
        **header,
        "tasks": [
            {
                "task_id": "inspect",
                "capability_id": "builder.inspect",
                "task_type": "repository_review",
                "strategy_proposal": "inspect_first",
                "depends_on": [],
                "required": True,
                "timeout_seconds": 60,
                "input_refs": [context["target_ref"]],
                "success_criteria": [
                    {
                        "predicate_id": "manifest_present",
                        "evidence_ref": "manifest_ref",
                        "comparison": "exists",
                        "expected": True,
                        "unit": "boolean",
                    }
                ],
            },
            {
                "task_id": "verify",
                "capability_id": "reviewer.verify",
                "task_type": "regression_test",
                "strategy_proposal": "test_first",
                "depends_on": ["inspect"],
                "required": True,
                "timeout_seconds": 90,
                "input_refs": ["manifest_ref"],
                "success_criteria": [
                    {
                        "predicate_id": "artifact_hash_verified",
                        "evidence_ref": "manifest_ref",
                        "comparison": "equals",
                        "expected": True,
                        "unit": "boolean",
                    }
                ],
            },
        ],
    }
