"""Ordinary words and scripts are storable; credential shapes and hidden controls are not."""

import pytest

from buddy.context.service import ContextQuery
from buddy.memory.schemas import Evidence

pytestmark = [pytest.mark.unit, pytest.mark.security, pytest.mark.gate("P07-T03")]


def fact(content, topic="note"):
    return Evidence(topic=topic, content=content)


@pytest.mark.parametrize(
    "text",
    [
        "I forgot my password",
        "Rotate the access token",
        "Never print a secret",
        "\U0001f469\u200d\U0001f4bb writes the docs",
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645",
        "\u0915\u094d\u200d\u0937",
    ],
)
def test_ordinary_text_is_kept_verbatim(text):
    assert fact(text).content == text
    assert ContextQuery(query=text).query == text


@pytest.mark.parametrize(
    "text",
    [
        "password: hunter2",
        "token=abc",
        "my api_key = abc",
        "pass\u200dword: hunter2",
        "gh\u200cp_abcdefghij",
        "Bearer abc.def",
        "sk-abcdefghijkl",
        "\u200d\u200c",
        "a\u202eb",
        "a\u200bb",
        "a\u2066b",
        "a\x00b",
        "a\x1bb",
    ],
)
def test_secret_shapes_and_controls_are_refused(text):
    with pytest.raises(ValueError):
        fact(text)


@pytest.mark.parametrize(
    "topic", ["access_token", "api_key", "password", "github-token", "x.secret"]
)
def test_credential_topic_is_refused(topic):
    with pytest.raises(ValueError):
        fact("abc123", topic)


@pytest.mark.parametrize("topic", ["password_policy", "tokens", "language"])
def test_related_topic_is_allowed(topic):
    assert fact("use a manager", topic).topic == topic
