"""Verify the local P09 deployment isolates the learner's runtime authority."""

import json
import os
import shlex
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import run


@pytest.mark.gate("P09-T07")
@pytest.mark.security
def test_p09_learner_compose_has_distinct_image_network_and_credentials(
    tmp_path: Path, record_property
) -> None:
    env = tmp_path / "local.env"
    run([sys.executable, "scripts/local_env.py", str(env)])
    command = [
        *shlex.split(os.getenv("COMPOSE", "docker compose")),
        "-f",
        "infrastructure/compose/compose.yml",
        "--env-file",
        str(env),
        "-p",
        f"buddy-p09-config-{uuid4().hex[:8]}",
        "--profile",
        "learning",
        "config",
        "--format",
        "json",
    ]
    # The configuration is parsed in memory; initialized secret values do not
    # appear in assertions, evidence properties, or subprocess error output.
    safe_env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("BUDDY_", "CHILD_", "COMPOSE_"))
    }
    config = json.loads(run(command, env=safe_env))
    services = config["services"]
    learner = services["child-pull"]
    feed = services["learning-feed"]
    learner_db = services["child-db"]
    migrator = services["child-migrate"]
    assert set(learner["environment"]) == {
        "CHILD_DB_HOST",
        "CHILD_DB_PORT",
        "CHILD_DB_NAME",
        "CHILD_DB_USER",
        "CHILD_DB_PASSWORD",
        "CHILD_FEED_HOST",
        "CHILD_FEED_PORT",
        "CHILD_FEED_CONSUMER_ID",
        "CHILD_FEED_TOKEN",
        "CHILD_FEED_SIGNING_KEY",
    }
    assert not learner.get("volumes") and not learner.get("ports")
    assert not feed.get("ports") and not learner_db.get("ports")
    assert set(learner["networks"]) == {"learning-wire", "learning-store"}
    assert set(feed["networks"]) == {"learning-wire", "database"}
    assert set(learner_db["networks"]) == set(migrator["networks"]) == {"learning-store"}
    assert all(config["networks"][name]["internal"] for name in learner["networks"])
    assert learner["image"] == migrator["image"] != feed["image"]
    assert learner_db["volumes"][0]["source"] != services["db"]["volumes"][0]["source"]
    assert learner["profiles"] == feed["profiles"] == ["learning"]
    assert learner["read_only"] and feed["read_only"]
    assert learner["environment"]["CHILD_DB_USER"] == "child_ingest"
    assert feed["environment"]["BUDDY_DB_USER"] == "buddy_learning_feed"
    assert learner["environment"]["CHILD_FEED_HOST"] == "learning-feed"
    credentials_are_distinct = (
        learner["environment"]["CHILD_DB_PASSWORD"]
        != learner_db["environment"]["POSTGRES_PASSWORD"]
    )
    assert credentials_are_distinct
    learner_env, feed_env = learner["environment"], feed["environment"]
    signing_key_is_not_bearer = (
        learner_env["CHILD_FEED_SIGNING_KEY"] != learner_env["CHILD_FEED_TOKEN"]
        and learner_env["CHILD_FEED_SIGNING_KEY"] == feed_env["BUDDY_LEARNING_SIGNING_KEY"]
        and learner_env["CHILD_FEED_TOKEN"] == feed_env["BUDDY_LEARNING_TOKEN"]
    )
    assert signing_key_is_not_bearer
    record_property("isolated_private_networks", 2)
    record_property("learner_operational_environment_keys", 0)
