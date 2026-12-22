"""Owner lists: newest first, stable keyset pages, scoped cursors, usable indexes."""

from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect
from fastapi.testclient import TestClient
from test_access import message
from test_conversation_gate import make_phase

from buddy.gateway.app import create_app
from buddy.gateway.openapi import current_fixture_openapi

pytestmark = [pytest.mark.integration, pytest.mark.security, pytest.mark.gate("P01-T02")]


@pytest.fixture
def phase(upgraded):
    return make_phase(upgraded, "head")


@pytest.fixture
def client(phase):
    with TestClient(create_app(phase.settings, phase.gateway)) as client:
        yield client


def pages(client, phase, path, limit=2):
    seen, params = [], {"limit": limit}
    if "/projects/" not in path:
        params["project_id"] = str(phase.a)
    while True:
        response = client.get(path, headers=phase.auth("a"), params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        assert len(page["items"]) <= limit
        seen += [item["id"] for item in page["items"]]
        if page["next_cursor"] is None:
            return seen
        params["cursor"] = page["next_cursor"]


def spread(phase, table, column, ids):
    """Two rows share one timestamp, so the identifier must break the tie."""
    with connect(phase.database) as admin:
        for index, item in enumerate(ids):
            admin.execute(
                f"UPDATE {table} SET {column}=timestamptz '2026-01-01' + %s*interval '1 minute' "
                "WHERE id=%s",
                (index // 2, item),
            )
        return [
            str(row[0])
            for row in admin.execute(
                f"SELECT id FROM {table} WHERE id=ANY(%s) ORDER BY {column} DESC, id DESC",
                ([str(i) for i in ids],),
            )
        ]


def make_draft(client, phase, who="a"):
    response = client.post(
        "/api/v1/intent-drafts",
        headers=phase.auth(who),
        json={
            "project_id": str(phase.a if who == "a" else phase.b),
            "owner_words": "Review my demo repo, do not deploy.",
        },
    )
    assert response.status_code == 201
    return response.json()


def commit(client, phase, draft, who="a"):
    response = client.post(
        "/api/v1/goals",
        headers={**phase.auth(who), "Idempotency-Key": str(uuid4())},
        json={
            "project_id": draft["project_id"],
            "draft_id": draft["id"],
            "expected_version": draft["version"],
        },
    )
    assert response.status_code == 202, response.text
    return response.json()["goal_id"]


def assert_foreign_cursor_is_empty(client, phase, path, foreign):
    for cursor in (foreign, str(uuid4())):
        response = client.get(
            path, headers=phase.auth("a"), params={"project_id": str(phase.a), "cursor": cursor}
        )
        assert response.status_code == 200
        assert response.json() == {"items": [], "next_cursor": None}
    assert (
        client.get(
            path, headers=phase.auth("a"), params={"project_id": str(phase.a), "cursor": "x"}
        ).status_code
        == 422
    )


def test_drafts_and_goals_list_newest_first(client, phase):
    drafts = [make_draft(client, phase) for _ in range(5)]
    foreign = make_draft(client, phase, "b")
    path = "/api/v1/intent-drafts"
    expected = spread(phase, "conversation.intent_drafts", "created_at", [d["id"] for d in drafts])
    assert pages(client, phase, path) == expected
    assert_foreign_cursor_is_empty(client, phase, path, foreign["id"])
    first = client.get(path, headers=phase.auth("a"), params={"project_id": str(phase.a)}).json()
    assert first["items"][0] == next(d for d in drafts if d["id"] == expected[0])
    for project in (phase.a, uuid4()):
        denied = client.get(path, headers=phase.auth("b"), params={"project_id": str(project)})
        assert denied.status_code == 404
    assert client.get(path, params={"project_id": str(phase.a)}).status_code == 401
    assert (
        client.get(
            path, headers=phase.auth("a"), params={"project_id": str(phase.a), "limit": 101}
        ).status_code
        == 422
    )

    goals = [commit(client, phase, draft) for draft in drafts]
    foreign_goal = commit(client, phase, foreign, "b")
    expected = spread(phase, "goals.goals", "created_at", goals)
    assert pages(client, phase, "/api/v1/goals") == expected
    assert_foreign_cursor_is_empty(client, phase, "/api/v1/goals", foreign_goal)


def test_inbox_lists_newest_first_past_an_expired_cursor(client, phase):
    items = [
        phase.call_hook(client, message(event=f"recent-{n}")).json()["inbox_id"] for n in range(5)
    ]
    foreign = phase.call_hook(client, message(source="account-b"), "account-b").json()["inbox_id"]
    expected = spread(phase, "inbox.inbound_events", "received_at", items)
    assert pages(client, phase, "/api/v1/inbox") == expected
    assert_foreign_cursor_is_empty(client, phase, "/api/v1/inbox", foreign)
    params = {"project_id": str(phase.a), "limit": 2}
    page = client.get("/api/v1/inbox", headers=phase.auth("a"), params=params).json()
    with connect(phase.database) as admin:
        admin.execute(
            "UPDATE inbox.inbound_events SET retain_until=now() WHERE id=%s", (page["next_cursor"],)
        )
    params["cursor"] = page["next_cursor"]
    rest = client.get("/api/v1/inbox", headers=phase.auth("a"), params=params).json()
    assert [item["id"] for item in rest["items"]] == expected[2:4]


def test_memory_lists_newest_first_and_survives_an_erased_cursor(client, phase):
    path = f"/api/v1/projects/{phase.a}/facts"
    facts = [
        client.post(
            path, headers=phase.auth("a"), json={"topic": f"note_{n}", "content": "demo"}
        ).json()["id"]
        for n in range(5)
    ]
    expected = spread(phase, "memory.facts", "created_at", facts)
    assert pages(client, phase, path) == expected
    page = client.get(path, headers=phase.auth("a"), params={"limit": 2}).json()
    cursor = page["next_cursor"]
    assert (
        client.delete(
            f"{path}/{cursor}", headers=phase.auth("a"), params={"expected_version": 1}
        ).status_code
        == 200
    )
    rest = client.get(path, headers=phase.auth("a"), params={"limit": 2, "cursor": cursor}).json()
    assert [item["id"] for item in rest["items"]] == expected[2:4]
    unknown = client.get(path, headers=phase.auth("a"), params={"cursor": str(uuid4())}).json()
    assert unknown == {"items": [], "next_cursor": None}


def test_correcting_the_cursor_fact_neither_repeats_nor_skips(client, phase):
    path = f"/api/v1/projects/{phase.a}/facts"
    facts = [
        client.post(
            path, headers=phase.auth("a"), json={"topic": f"note_{n}", "content": "demo"}
        ).json()["id"]
        for n in range(6)
    ]
    expected = spread(phase, "memory.facts", "created_at", facts)
    cursor = client.get(path, headers=phase.auth("a"), params={"limit": 2}).json()["next_cursor"]
    assert cursor == expected[1]
    changed = client.put(
        f"{path}/{cursor}",
        headers=phase.auth("a"),
        json={"content": "corrected", "expected_version": 1},
    )
    assert changed.status_code == 200, changed.text
    rest = client.get(path, headers=phase.auth("a"), params={"limit": 2, "cursor": cursor}).json()
    assert [item["id"] for item in rest["items"]] == expected[2:4]
    assert pages(client, phase, path) == expected


def test_list_indexes_serve_the_ordering(phase):
    with connect(phase.database) as admin:
        admin.execute("SET enable_seqscan=off")
        admin.execute("SET enable_sort=off")
        for table, where, column, index in (
            ("goals.goals", "project_id=%s AND actor_id=%s", "created_at", "goals_owner_recent"),
            (
                "conversation.intent_drafts",
                "project_id=%s AND actor_id=%s",
                "created_at",
                "intent_drafts_owner_recent",
            ),
            ("inbox.inbound_events", "project_id=%s", "received_at", "inbox_project_recent"),
        ):
            plan = admin.execute(
                f"EXPLAIN SELECT id FROM {table} WHERE {where} ORDER BY {column} DESC,id DESC LIMIT 5",
                (phase.a,) * where.count("%s"),
            ).fetchall()
            assert index in str(plan) and "Sort" not in str(plan)


@pytest.mark.contract
def test_draft_list_exists_only_on_the_current_surface(phase):
    route = "/api/v1/intent-drafts"
    operation = current_fixture_openapi()["paths"][route]["get"]
    assert operation["security"] == [{"HTTPBearer": []}]
    assert operation["responses"]["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/DraftPage"
    }
    for surface in ("p02", "p07", "p11"):
        app = create_app(phase.settings, phase.gateway, fixture_surface=surface)
        assert "get" not in app.openapi()["paths"][route]


def test_lists_do_not_require_the_new_indexes(upgraded):
    old = make_phase(upgraded, "0022_external_workflow_closure")
    with TestClient(create_app(old.settings, old.gateway)) as client:
        ids = [make_draft(client, old)["id"] for _ in range(3)]
        before = pages(client, old, "/api/v1/intent-drafts")
        assert sorted(before) == sorted(ids)
        command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
        assert pages(client, old, "/api/v1/intent-drafts") == before
