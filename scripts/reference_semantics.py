"""Fixture-only semantic rules and replay model, not production/runtime code."""

import hashlib
import json
import math
from collections import defaultdict, deque
from datetime import datetime


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest_fixture(obj):
    return hashlib.sha256(
        json.dumps(
            obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def validate_plan(plan, scope_digest, registry_id, catalog_version):
    require(
        plan["scope_digest"] == scope_digest
        and plan["registry_manifest_id"] == registry_id
        and plan["strategy_catalog_version"] == catalog_version,
        "stale/scope binding",
    )
    tasks = plan["tasks"]
    by_id = {t["task_id"]: t for t in tasks}
    require(len(by_id) == len(tasks), "duplicate task ID")
    indeg = {k: 0 for k in by_id}
    nexts = defaultdict(list)
    compatible = {
        "builder.inspect": {"inspect_first", "baseline_first"},
        "builder.patch": {"inspect_first", "test_first", "baseline_first"},
        "builder.test": {"test_first", "baseline_first"},
        "reviewer.verify": {"test_first", "baseline_first"},
    }
    for t in tasks:
        k = t["task_id"]
        deps = t["depends_on"]
        require(
            len(set(deps)) == len(deps) and k not in deps and all(d in by_id for d in deps),
            "invalid dependency",
        )
        require(
            t["strategy_proposal"] in compatible.get(t["capability_id"], set()),
            "strategy incompatible",
        )
        for c in t["success_criteria"]:
            if c["predicate_id"] == "benchmark_improved":
                require(
                    c["comparison"] == "gte"
                    and c["unit"] == "percentage_points"
                    and type(c["expected"]) in (int, float)
                    and math.isfinite(c["expected"]),
                    "invalid benchmark comparator",
                )
            else:
                require(
                    c["unit"] == "boolean"
                    and c["comparison"] in ("equals", "exists")
                    and c["expected"] is True,
                    "invalid boolean criterion",
                )
        for d in deps:
            indeg[k] += 1
            nexts[d].append(k)
    ready = deque(sorted(k for k, v in indeg.items() if v == 0))
    order = []
    while ready:
        k = ready.popleft()
        order.append(k)
        for j in sorted(nexts[k]):
            indeg[j] -= 1
            if indeg[j] == 0:
                ready.append(j)
    require(len(order) == len(tasks), "cycle")
    return order


def check_label(record):
    if record["label"] == "success":
        require(
            all(record[k] is True for k in ("test_passed", "criteria_passed", "security_passed")),
            "unverified success",
        )
    if record["label"] == "failure":
        require(
            any(record[k] is False for k in ("test_passed", "criteria_passed", "security_passed")),
            "unverified failure",
        )


def check_advice(response, request):
    require(
        response["mode"] == "L0" and response["context_id"] == request["context_id"],
        "wrong context/mode",
    )
    require(
        len({w["stream_id"] for w in response["watermarks"]}) == len(response["watermarks"]),
        "duplicate stream watermark",
    )
    if response["abstain"]:
        require(not response["ranked"] and response["reason"] != "none", "bad abstention")
    else:
        require(bool(response["ranked"]) and response["reason"] == "none", "bad ranked result")
    seen = set()
    last = 1.0
    for rank in response["ranked"]:
        sid = rank["strategy_id"]
        n = rank["trials"]
        s = rank["successes"]
        m = rank["posterior_mean"]
        lo = rank["interval_95_low"]
        hi = rank["interval_95_high"]
        require(
            sid in request["allowed_strategy_ids"] and sid not in seen,
            "unrequested/duplicate strategy",
        )
        require(type(n) is int and type(s) is int and 0 <= s <= n, "invalid counts")
        require(
            all(math.isfinite(x) for x in (lo, m, hi)) and 0 <= lo <= m <= hi <= 1,
            "invalid confidence bounds",
        )
        require(abs(m - (1 + s) / (2 + n)) < 1e-6 and m <= last + 1e-12, "wrong Beta mean/order")
        last = m
        seen.add(sid)
    return {
        "prospective": datetime.fromisoformat(response["data_as_of"].replace("Z", "+00:00"))
        <= datetime.fromisoformat(request["as_of"].replace("Z", "+00:00"))
    }


def check_answer(question, answer, now, actor_project, current_revision):
    require(
        question["project_id"] == actor_project and question["plan_revision"] == current_revision,
        "wrong scope/revision",
    )
    require(question["state"] == "OPEN" and now < question["expires_at"], "closed/expired")
    require(
        answer["question_id"] == question["question_id"]
        and answer["decision_digest"] == question["decision_digest"]
        and answer["expected_version"] == question["version"],
        "stale/wrong question",
    )
    if question["kind"] == "clarification":
        require(answer["response_kind"] in ("answer", "decline"), "invalid response kind")
    else:
        require(
            answer["response_kind"] == "decline"
            or answer["response_kind"] == "choice"
            and answer["choice_id"] in question["choice_ids"],
            "choice not allowed",
        )
    return True


def check_action_approval(
    action, approval, now, current_policy, actor_scope, current_revision, expected_version
):
    require(approval["decision"] == "approve" and now < approval["expires_at"], "declined/expired")
    require(
        approval["action_id"] == action["action_id"]
        and approval["action_hash"] == digest_fixture(action),
        "action changed",
    )
    require(
        approval["project_id"] == action["project_id"]
        and approval["actor_scope_id"] == action["actor_scope_id"] == actor_scope,
        "wrong scope",
    )
    require(
        approval["policy_version"] == current_policy
        and action["plan_revision"] == current_revision
        and approval["expected_version"] == expected_version,
        "stale version",
    )
    return True


def check_page(page, request):
    require(
        page["stream_id"] == request["stream_id"]
        and page["after_seq"] == request["after_seq"]
        and len(page["events"]) <= request["limit"],
        "wrong feed request/bounds",
    )
    cur = request["after_seq"]
    require(page["high_watermark"] >= cur, "watermark behind cursor")
    for entry in page["events"]:
        ev = entry["event"]
        require(
            entry["seq"] == cur + 1 == ev["seq"]
            and ev["stream_id"] == page["stream_id"]
            and entry["digest"] == digest_fixture(ev),
            "gap/stream/hash",
        )
        cur += 1
    require(
        cur == page["next_after_seq"]
        and cur <= page["high_watermark"]
        and page["has_more"] == (cur < page["high_watermark"]),
        "bad paging cursor",
    )
    return cur


def check_ack(ack, page, prior_offset, consumer):
    require(ack["consumer_id"] == consumer and ack["stream_id"] == page["stream_id"], "foreign ACK")
    require(prior_offset <= ack["through_seq"] <= page["high_watermark"], "regressive/future ACK")
    matches = [
        e
        for e in page["events"]
        if e["seq"] == ack["through_seq"]
        and e["digest"] == ack["last_event_digest"]
        and e["event"]["event_id"] == ack["last_event_id"]
    ]
    require(len(matches) == 1, "mismatched ACK")
    return ack["through_seq"]


class ReplayFixture:
    """One stream, in-memory deterministic replay; actual DB atomicity must be tested in P09/P10."""

    def __init__(self, stream):
        self.stream = stream
        self.cursor = 0
        self.ids = {}
        self.outcomes = {}

    def apply(self, event):
        h = digest_fixture(event)
        require(event["stream_id"] == self.stream, "wrong stream")
        eid = event["event_id"]
        if eid in self.ids:
            require(self.ids[eid] == h, "collision")
            return "duplicate"
        require(event["seq"] == self.cursor + 1, "gap")
        oid = event["outcome_opaque_id"]
        typ = event["event_type"]
        if typ == "verified_outcome":
            require(oid not in self.outcomes, "outcome counted already")
            check_label(event)
            replacement = {
                "event_id": eid,
                "revision": 0,
                "label": event["label"],
                "tombstone": False,
            }
        else:
            require(oid in self.outcomes, "unknown original")
            old = self.outcomes[oid]
            require(
                event["original_event_id"] == old["event_id"]
                and event["correction_revision"] == old["revision"] + 1
                and not old["tombstone"],
                "wrong revision/original or tombstoned",
            )
            if typ == "correction":
                check_label(event)
            require(typ in ("correction", "tombstone"), "bad event type")
            replacement = {
                "event_id": old["event_id"],
                "revision": event["correction_revision"],
                "label": event.get("label", "excluded"),
                "tombstone": typ == "tombstone",
            }
        # Apply only after validation; no mutation on rejected event
        self.outcomes[oid] = replacement
        self.ids[eid] = h
        self.cursor += 1
        return "applied"

    def totals(self):
        labels = [o["label"] for o in self.outcomes.values() if not o["tombstone"]]
        return (
            sum(x == "success" for x in labels),
            sum(x in ("success", "failure") for x in labels),
            self.cursor,
        )
