"""Executable fixture-only probes, not application/security tests."""

import copy
import json
from pathlib import Path

from reference_semantics import (
    ReplayFixture,
    check_ack,
    check_action_approval,
    check_advice,
    check_answer,
    check_label,
    check_page,
    require,
    validate_plan,
)

ROOT = Path(__file__).resolve().parents[1]


def ex(n):
    return json.loads((ROOT / "contracts" / f"{n}.example.json").read_text())


positive = 0
negative = 0


def good(name, fn):
    global positive
    fn()
    positive += 1
    print("FIXTURE PASS", name)


def bad(name, fn):
    global negative
    try:
        fn()
    except ValueError:
        negative += 1
        print("FIXTURE REJECT", name)
        return
    raise AssertionError("Invalid fixture accepted: " + name)


def modify(obj, **kw):
    return dict(copy.deepcopy(obj), **kw)


p = ex("plan")


def plancheck(x):
    return validate_plan(
        x, p["scope_digest"], p["registry_manifest_id"], p["strategy_catalog_version"]
    )


good("valid DAG", lambda: plancheck(p))
for name, mut in [
    ("duplicate task ID", lambda x: x["tasks"][1].update(task_id=x["tasks"][0]["task_id"])),
    ("self dependency", lambda x: x["tasks"][0].update(depends_on=["inspect"])),
    ("missing dep", lambda x: x["tasks"][0].update(depends_on=["missing"])),
    ("cycle", lambda x: x["tasks"][0].update(depends_on=["verify"])),
    ("incompatible strategy", lambda x: x["tasks"][1].update(strategy_proposal="inspect_first")),
    ("bad predicate", lambda x: x["tasks"][0]["success_criteria"][0].update(comparison="gte")),
    ("stale registry", lambda x: x.update(registry_manifest_id="old_registry")),
]:
    x = copy.deepcopy(p)
    mut(x)
    bad(name, lambda x=x: plancheck(x))
ev = ex("experience")
good("verified success", lambda: check_label(ev))
bad("success + failed test", lambda: check_label(modify(ev, test_passed=False)))
bad("failure + all true", lambda: check_label(modify(ev, label="failure")))
req = ex("advice-request")
a = ex("advice")
good("valid abstention", lambda: check_advice(a, req))
rank = {
    "strategy_id": "inspect_first",
    "trials": 20,
    "successes": 18,
    "posterior_mean": 19 / 22,
    "interval_95_low": 0.69,
    "interval_95_high": 0.97,
}
valid = modify(a, abstain=False, reason="none", ranked=[rank])
good("valid ranked Beta mean", lambda: check_advice(valid, req))
for name, updates in [
    ("successes > trials", {"trials": 1, "successes": 2}),
    ("reversed interval", {"interval_95_low": 0.99, "interval_95_high": 0.01}),
    ("wrong mean", {"posterior_mean": 0.1}),
    ("unrequested strategy", {"strategy_id": "baseline_first"}),
]:
    bad(name, lambda u=updates: check_advice(modify(valid, ranked=[modify(rank, **u)]), req))
bad("duplicate strategy", lambda: check_advice(modify(valid, ranked=[rank, rank]), req))
good(
    "late advice excluded",
    lambda: require(
        not check_advice(modify(valid, data_as_of="2026-01-02T00:00:00Z"), req)["prospective"],
        "late flag",
    ),
)
q = ex("owner-question")
ans = ex("owner-answer")
now = "2026-01-01T12:01:00Z"
good("exact owner answer", lambda: check_answer(q, ans, now, q["project_id"], 1))
bad("foreign question", lambda: check_answer(q, ans, now, "other_project", 1))
bad("expired question", lambda: check_answer(q, ans, "2026-01-03T00:00:00Z", q["project_id"], 1))
bad(
    "stale answer hash",
    lambda: check_answer(q, modify(ans, decision_digest="f" * 64), now, q["project_id"], 1),
)
bad(
    "invalid choice",
    lambda: check_answer(q, modify(ans, choice_id="not_allowed"), now, q["project_id"], 1),
)
act = ex("action")
approval = ex("action-approval")


def apcheck(a=act, b=approval, policy=1):
    return check_action_approval(a, b, now, policy, "scope_fixture", 1, 1)


good("exact approved fixture", apcheck)
bad(
    "changed action payload",
    lambda: apcheck(modify(act, payload=modify(act["payload"], target_id="changed"))),
)
bad("superseded policy", lambda: apcheck(policy=2))
bad(
    "question is not approval (different action binding)",
    lambda: apcheck(b=modify(approval, action_id=q["question_id"])),
)
page = ex("feed-page")
pull = ex("feed-pull-request")
ack = ex("feed-ack")
good("contiguous pull page", lambda: require(check_page(page, pull) == 1, "bad cursor"))
bad(
    "wrong page digest",
    lambda: check_page(modify(page, events=[modify(page["events"][0], digest="f" * 64)]), pull),
)
bad("wrong next cursor", lambda: check_page(modify(page, next_after_seq=0), pull))
good("exact ACK", lambda: require(check_ack(ack, page, 0, "learner_fixture") == 1, "bad ack"))
bad("future ACK", lambda: check_ack(modify(ack, through_seq=2), page, 0, "learner_fixture"))
bad("foreign ACK", lambda: check_ack(ack, page, 0, "other_consumer"))
bad("regressive ACK", lambda: check_ack(ack, page, 2, "learner_fixture"))
r = ReplayFixture(ev["stream_id"])
good(
    "first event/duplicate no extra trial",
    lambda: require(
        r.apply(ev) == "applied" and r.apply(ev) == "duplicate" and r.totals() == (1, 1, 1),
        "duplicate count",
    ),
)
bad("same ID conflicting digest", lambda: r.apply(modify(ev, duration_ms=2)))
bad("same outcome distinct event", lambda: r.apply(modify(ev, event_id="event_other", seq=2)))
cor = {
    "schema_version": 2,
    "event_id": "event_demo_002",
    "stream_id": ev["stream_id"],
    "seq": 2,
    "occurred_at": "2026-01-02T12:00:00Z",
    "outcome_opaque_id": ev["outcome_opaque_id"],
    "event_type": "correction",
    "original_event_id": ev["event_id"],
    "correction_revision": 1,
    "reason": "verified_regression",
    "verification_rule_version": 1,
    "label": "failure",
    "test_passed": False,
    "criteria_passed": True,
    "security_passed": True,
}
bad("out-of-order correction", lambda: r.apply(modify(cor, seq=3)))
bad("wrong correction revision", lambda: r.apply(modify(cor, correction_revision=3)))
good(
    "correction reverses contribution",
    lambda: require(
        r.apply(cor) == "applied" and r.apply(cor) == "duplicate" and r.totals() == (0, 1, 2),
        "wrong corrected totals",
    ),
)
tomb = {
    k: cor[k]
    for k in (
        "schema_version",
        "stream_id",
        "occurred_at",
        "outcome_opaque_id",
        "original_event_id",
    )
}
tomb.update(
    event_id="event_demo_003",
    seq=3,
    correction_revision=2,
    event_type="tombstone",
    reason="authorized_deletion",
)
good(
    "tombstone retracts trial",
    lambda: require(r.apply(tomb) == "applied" and r.totals() == (0, 0, 3), "wrong tombstone"),
)
bad(
    "no resurrection after tombstone",
    lambda: r.apply(modify(cor, event_id="event_demo_004", seq=4, correction_revision=3)),
)


def replay():
    other = ReplayFixture(ev["stream_id"])
    for event in (ev, cor, tomb):
        other.apply(event)
    require(
        other.totals() == r.totals() and other.outcomes == r.outcomes and other.ids == r.ids,
        "replay mismatch",
    )


good("replay equivalence", replay)
print(f"Semantic fixture checks: {positive} valid cases, {negative} rejected invalid cases")
