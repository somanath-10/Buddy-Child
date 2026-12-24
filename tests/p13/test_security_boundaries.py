"""Check the current disposable release's exact database and service boundaries."""

import json
import os
import shlex
import subprocess
import sys
from itertools import product
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, run

_LOGIN = {
    "buddy_gateway",
    "buddy_workflow_worker",
    "buddy_workflow_relay",
    "buddy_executor_service",
    "buddy_fake_provider",
    "buddy_fake_reader",
    "buddy_learning_feed",
    "buddy_shadow_submitter",
    "buddy_shadow_observer",
    "buddy_notifier_service",
    "buddy_notifier_fake",
}
_NO_CONNECT = {
    "buddy_runtime",
    "buddy_sandbox",
    "buddy_learner",
    "buddy_learning_archive",
    "buddy_learning_reviewer",
    "buddy_shadow_operator",
    "buddy_notifier_operator",
}
_SCOPED_FUNCTIONS = {
    "learning.list_streams(text,text,integer)": {"buddy_learning_feed"},
    "learning.read_page(text,text,bigint,integer)": {"buddy_learning_feed"},
    "learning.ack(text,text,bigint,text,text)": {"buddy_learning_feed"},
    "learning.publish_outcome(uuid,text)": {"buddy_workflow_worker"},
    "learning.append_event(uuid,text)": set(),
    "shadow.submit_context(uuid,text,timestamptz,text[])": {"buddy_shadow_submitter"},
    "shadow.submit_when_enabled(uuid,text,timestamptz,text[])": set(),
    "shadow.claim_context()": {"buddy_shadow_observer"},
    "shadow.claim_when_enabled()": set(),
    "shadow.complete_context(text,uuid,text,jsonb,integer,timestamptz)": {"buddy_shadow_observer"},
    "shadow.complete_when_enabled(text,uuid,text,jsonb,integer,timestamptz)": set(),
    "shadow.owner_records(uuid,uuid,uuid)": {"buddy_gateway"},
    "notifier.claim_delivery(text)": {"buddy_notifier_service"},
    "notifier.finish_delivery(uuid,uuid,text)": {"buddy_notifier_service"},
    "notifier.fake_dispatch(uuid,uuid)": {"buddy_notifier_fake"},
    "notifier.owner_page(uuid,uuid,uuid,integer)": {"buddy_gateway"},
    "notifier.owner_read(uuid,uuid,uuid)": {"buddy_gateway"},
    "verification.owner_outcomes(uuid,uuid,uuid)": {"buddy_gateway"},
    "artifacts.retained_evidence(uuid,uuid,uuid)": {"buddy_gateway", "buddy_workflow_worker"},
}
_PROTECTED_RELATIONS = [
    "goals.goals",
    "policy.action_proposals",
    "policy.approvals",
    "executor.action_ledger",
    "verification.verified_outcomes",
    "fake_provider.github_effects",
    "learning.experience_outbox",
    "notifier.deliveries",
    "notifier.fake_effects",
    "shadow.observations",
]
_DIAGNOSTIC_AND_FEED = {
    "buddy_learning_feed",
    "buddy_shadow_observer",
    "buddy_shadow_submitter",
    "buddy_notifier_service",
    "buddy_notifier_fake",
    "buddy_fake_reader",
}


@pytest.mark.gate("P13-T01")
@pytest.mark.gate("P13-T08")
@pytest.mark.integration
@pytest.mark.security
def test_current_head_roles_have_exact_narrow_public_ports(github_database, record_property):
    db = github_database
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    with connect(db.admin) as conn:
        roles = _LOGIN | _NO_CONNECT
        role_rows = conn.execute(
            """
            SELECT rolname,rolcanlogin,has_database_privilege(rolname,current_database(),'CONNECT'),
                (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls),
                has_database_privilege(rolname,current_database(),'CREATE')
            FROM pg_roles WHERE rolname=ANY(%s)
            """,
            (sorted(roles),),
        ).fetchall()
        assert set(row[0] for row in role_rows) == roles
        for name, login, connect_allowed, privileged, db_create in role_rows:
            assert (login, connect_allowed, privileged, db_create) == (
                name in _LOGIN,
                name in _LOGIN,
                False,
                False,
            ), name
        for role, fn in product(sorted(_LOGIN), _SCOPED_FUNCTIONS):
            assert conn.execute(
                "SELECT has_function_privilege(%s,%s,'EXECUTE')", (role, fn)
            ).fetchone() == (role in _SCOPED_FUNCTIONS[fn],), (role, fn)
        for role, relation in product(sorted(_DIAGNOSTIC_AND_FEED), _PROTECTED_RELATIONS):
            assert conn.execute(
                """
                SELECT has_any_column_privilege(%s,%s,'INSERT,UPDATE,REFERENCES'),
                       has_table_privilege(%s,%s,'DELETE,TRUNCATE,TRIGGER')
                """,
                (role, relation, role, relation),
            ).fetchone() == (False, False), (role, relation)
        for role in (
            "buddy_gateway",
            "buddy_workflow_worker",
            "buddy_workflow_relay",
            "buddy_executor_service",
        ):
            assert conn.execute(
                "SELECT has_any_column_privilege(%s,'audit.audit_events','UPDATE'),"
                "has_table_privilege(%s,'audit.audit_events','DELETE,TRUNCATE')",
                (role, role),
            ).fetchone() == (False, False), role

        exposed = conn.execute("""
            SELECT n.nspname,p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                WHERE p.prosecdef AND n.nspname NOT IN ('pg_catalog','information_schema')
                AND NOT n.nspname LIKE 'pg_%'
                AND (NOT EXISTS(SELECT FROM unnest(p.proconfig) AS c(val) WHERE val='search_path=pg_catalog')
                    OR EXISTS(SELECT FROM aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
                        WHERE a.grantee=0 AND a.privilege_type='EXECUTE'))
            ORDER BY 1,2
        """).fetchall()
        assert exposed == []
    record_property("non_elevated_roles", len(roles))
    record_property("explicit_function_grants_checked", len(_LOGIN) * len(_SCOPED_FUNCTIONS))
    record_property(
        "diagnostic_and_feed_operational_write_denials",
        len(_DIAGNOSTIC_AND_FEED) * len(_PROTECTED_RELATIONS),
    )


@pytest.mark.gate("P13-T08")
@pytest.mark.security
@pytest.mark.contract
def test_all_compose_profiles_keep_loopback_and_private_credentials(
    tmp_path: Path, record_property
):
    compose = shlex.split(os.getenv("COMPOSE", "docker compose"))
    env_path = tmp_path / "local.env"
    run([sys.executable, "scripts/local_env.py", str(env_path)])
    before = dict(os.environ)
    for line in env_path.read_text().splitlines():
        before.pop(line.partition("=")[0], None)
    before.pop("COMPOSE_PROFILES", None)
    before.pop("BUDDY_API_PORT", None)
    raw = run(
        [
            *compose,
            "-f",
            "infrastructure/compose/compose.yml",
            "--env-file",
            str(env_path),
            "--profile",
            "*",
            "config",
            "--format",
            "json",
        ],
        env=before,
    )
    data = json.loads(raw)
    services = data["services"]
    assert {name for name, cfg in services.items() if cfg.get("ports")} == {"edge"}
    assert all(port.get("host_ip") == "127.0.0.1" for port in services["edge"]["ports"])
    for name, cfg in services.items():
        assert not cfg.get("privileged"), name
        assert cfg.get("pid") != "host" and cfg.get("network_mode") != "host", name
        assert not cfg.get("devices"), name
        assert not any(vol.get("type") == "bind" for vol in cfg.get("volumes", [])), name
    for segment in (
        "gateway",
        "database",
        "workflow",
        "learning-wire",
        "learning-store",
        "shadow-wire",
    ):
        assert data["networks"][segment].get("internal") is True, segment
    assert {name for name, cfg in services.items() if "ingress" in cfg["networks"]} == {"edge"}
    assert set(services["api"]["networks"]) == {"gateway", "database"}
    assert set(services["notifier"]["networks"]) == {"database"}
    assert set(services["child-pull"]["networks"]) == {"learning-store", "learning-wire"}
    assert set(services["child-advice"]["networks"]) == {"learning-store", "shadow-wire"}
    assert set(services["shadow-observer"]["networks"]) == {"database", "shadow-wire"}
    for name in ("child-pull", "child-advice", "child-snapshot", "child-migrate", "child-db"):
        assert not any(key.startswith("BUDDY_DB_") for key in services[name].get("environment", {}))
    for name in (
        "api",
        "migrate",
        "worker",
        "relay",
        "edge",
        "child-migrate",
        "learning-feed",
        "child-pull",
        "child-advice",
        "shadow-observer",
        "notifier",
        "executor",
    ):
        cfg = services[name]
        assert cfg.get("read_only") is True
        assert "ALL" in cfg.get("cap_drop", [])
        assert any(option.startswith("no-new-privileges") for option in cfg.get("security_opt", []))
    for name, cfg in services.items():
        assert "ALL" in cfg.get("cap_drop", []), name
        assert any(option.startswith("no-new-privileges") for option in cfg.get("security_opt", []))
        assert cfg.get("pids_limit") and cfg.get("mem_limit"), name
    assert all(
        cfg.get("environment", {}).get("BUDDY_NOTIFIER_FAKE_PASSWORD") is None
        for name, cfg in services.items()
        if name != "notifier"
    )
    record_property("profiles_inspected_services", len(services))
    record_property("published_containers", 1)
    record_property("learner_direct_operational_networks", 0)


@pytest.mark.gate("P13-T08")
@pytest.mark.security
@pytest.mark.unit
def test_compose_source_hardens_every_service_without_docker():
    # A text check of compose.yml that runs without Docker; the config test above is authoritative.
    import re

    text = (ROOT / "infrastructure/compose/compose.yml").read_text()
    anchor = text.split("x-workflow-process: &workflow-process\n", 1)[1].split("\n\n", 1)[0]
    body = text.split("\nservices:\n", 1)[1].split("\nvolumes:\n", 1)[0]
    blocks = re.split(r"\n  (?=[a-z][a-z0-9-]*:\n)", "\n" + body)
    services = {block.split(":", 1)[0].strip(): block for block in blocks if block.strip()}
    assert len(services) >= 16
    for name, block in services.items():
        effective = block + (anchor if "<<: *workflow-process" in block else "")
        for required in ("cap_drop: [ALL]", "no-new-privileges:true", "pids_limit:", "mem_limit:"):
            assert required in effective, (name, required)
        published = re.search(r"\n    networks: \[[^\]]*\bingress\b", block) is not None
        assert published == (name == "edge"), name
    # Docker mounts a tmpfs as root unless told otherwise, and then nginx cannot start.
    for folder in ("/run/nginx", "/var/lib/nginx/tmp", "/var/log/nginx"):
        assert f'- "{folder}:uid=65532,gid=65532,mode=0700"' in services["edge"], folder
    assert "user nginx" not in (ROOT / "infrastructure/proxy/nginx.conf").read_text()
    assert "\nUSER 65532:65532\n" in (ROOT / "infrastructure/proxy/Dockerfile").read_text()


@pytest.mark.gate("P13-T08")
@pytest.mark.security
@pytest.mark.unit
def test_database_image_refuses_data_made_by_another_image(tmp_path):
    guard = ROOT / "infrastructure/database/guard-data.sh"
    data, bin_dir = tmp_path / "data", tmp_path / "bin"
    data.mkdir()
    bin_dir.mkdir()
    entry = bin_dir / "docker-entrypoint.sh"
    entry.write_text('#!/bin/sh\necho "started $*"\n')
    entry.chmod(0o755)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "PGDATA": str(data)}

    def start():
        return subprocess.run(
            ["sh", str(guard), "postgres"], env=env, capture_output=True, text=True, timeout=10
        )

    assert start().stdout == "started postgres\n"  # a new, empty directory
    (data / "PG_VERSION").write_text("16\n")
    refused = start()
    assert refused.returncode == 78 and refused.stdout == ""
    assert "Nothing was changed" in refused.stderr
    assert [path.name for path in data.iterdir()] == ["PG_VERSION"]
    marker = ROOT / "infrastructure/database/mark-data.sh"
    subprocess.run(["sh", str(marker)], env=env, check=True, timeout=10)
    assert start().stdout == "started postgres\n"
