"""Default gateway request limits leave room for the owner's own console polling."""

import re

import pytest
from conftest import ROOT

from buddy.gateway.settings import Settings

pytestmark = pytest.mark.gate("P01-T04")

CONSOLE = ROOT / "apps/web-console/src"


def console_polls_per_minute() -> float:
    """Upper bound for one tab: every polling read in the console, as if all were mounted."""
    periods = []
    for source in CONSOLE.rglob("*.ts*"):
        if ".test." in source.name:
            continue
        text = source.read_text()
        periods += [int(value.replace("_", "")) for value in re.findall(r"poll: ([\d_]+)", text)]
        if source.suffix == ".tsx":  # the timers in .ts files only move clocks
            periods += [int(value) for value in re.findall(r"setInterval\(.*?, (\d+)\);", text)]
    assert len(periods) >= 4, periods
    # The console also re-reads a bounded number of waiting decisions each minute.
    checks = re.findall(r"PROMPT_CHECKS = (\d+);", (CONSOLE / "logic.ts").read_text())
    assert len(checks) == 1, checks
    return sum(60_000 / period for period in periods) + int(checks[0])


def test_default_limits_leave_headroom_for_two_polling_console_tabs():
    settings = Settings()
    polling = console_polls_per_minute()
    # Two open tabs polling at once, with room left for page loads and owner actions.
    assert settings.actor_limit_per_minute >= 2 * polling * 2.5
    # One owner's tabs share a source address; the source limit must not cap them first.
    assert settings.request_limit_per_minute > settings.actor_limit_per_minute


def test_limits_stay_settings_and_compose_defaults_match(monkeypatch):
    monkeypatch.setenv("BUDDY_ACTOR_LIMIT_PER_MINUTE", "90")
    monkeypatch.setenv("BUDDY_REQUEST_LIMIT_PER_MINUTE", "180")
    assert Settings().actor_limit_per_minute == 90
    assert Settings().request_limit_per_minute == 180
    monkeypatch.delenv("BUDDY_ACTOR_LIMIT_PER_MINUTE")
    monkeypatch.delenv("BUDDY_REQUEST_LIMIT_PER_MINUTE")
    compose = (ROOT / "infrastructure/compose/compose.yml").read_text()
    for name, field in (
        ("BUDDY_ACTOR_LIMIT_PER_MINUTE", "actor_limit_per_minute"),
        ("BUDDY_REQUEST_LIMIT_PER_MINUTE", "request_limit_per_minute"),
    ):
        found = re.findall(rf'{name}: "\$\{{{name}:-(\d+)\}}"', compose)
        assert found == [str(Settings.model_fields[field].default)], name
