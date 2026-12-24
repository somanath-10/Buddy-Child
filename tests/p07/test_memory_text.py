"""Ordinary words and scripts are storable; credential shapes and hidden controls are not."""

import pytest

from buddy.context.service import ContextQuery
from buddy.memory.schemas import Evidence, safe_text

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
        "name \u05e9\u05dc\u05d5\u05dd\u200f ok",
        "\u0645\u0631\u062d\u0628\u0627\u061c 2026",
        "co\u00adoperate",
        "The private key ceremony is on Monday",
        "Use the passport office near the station",
        "Run pwd to print the working directory",
        "Aizawl is the capital of Mizoram",
        "-----BEGIN CERTIFICATE-----",
        "-----BEGIN PUBLIC KEY-----",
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
        # Spaces in PEM armour are significant (E-H2). The secret scanner reads this file and the
        # pinned test names too, so these made-up values are split here and named by id.
        pytest.param("-----BEGIN " + "PRIVATE KEY-----", id="pem"),
        pytest.param("-----BEGIN " + "RSA PRIVATE KEY-----", id="pem-rsa"),
        pytest.param("-----BEGIN " + "OPENSSH PRIVATE KEY-----", id="pem-openssh"),
        pytest.param("-----BEGIN " + "ENCRYPTED PRIVATE KEY-----", id="pem-encrypted"),
        pytest.param("-----BEGIN " + "PGP PRIVATE KEY BLOCK-----", id="pem-pgp"),
        pytest.param("---- BEGIN SSH2 " + "ENCRYPTED PRIVATE KEY ----", id="pem-ssh2"),
        pytest.param("note:\n-----BEGIN " + "EC PRIVATE KEY-----\nMIIEow", id="pem-ec-in-note"),
        "PuTTY-User-Key-File-3: ssh-ed25519",
        "secret_key=abc123",
        "aws_secret_access_key = abc123",
        "passphrase: correct horse",
        "pwd=hunter2",
        "db_pass=hunter2",
        "dbpassword=hunter2",
        '{"db_password": "x"}',
        pytest.param("glpat-" + "abcdefghijklmnopqrst", id="gitlab-token"),
        pytest.param("sk_live_" + "abcdefghijklmnop", id="stripe-live"),
        pytest.param("rk_test_" + "abcdefghijklmnop", id="stripe-restricted"),
        pytest.param("AIza" + "SyA-abcdefghijklmnopqrstuvwxyz12345", id="google-key"),
        "api\u00ad_key=abc",
        "pass\u200eword: hunter2",
        "\u200e\u00ad",
    ],
)
def test_secret_shapes_and_controls_are_refused(text):
    with pytest.raises(ValueError):
        fact(text)


@pytest.mark.parametrize(
    "topic",
    ["access_token", "api_key", "password", "github-token", "x.secret", "secret_key", "passphrase"],
)
def test_credential_topic_is_refused(topic):
    with pytest.raises(ValueError):
        fact("abc123", topic)


@pytest.mark.parametrize("topic", ["password_policy", "tokens", "language"])
def test_related_topic_is_allowed(topic):
    assert fact("use a manager", topic).topic == topic


def test_filter_stays_linear_on_long_adversarial_text():
    from time import perf_counter

    started = perf_counter()
    for text in ("-" * 2048, "----BEGIN" + " A" * 1019, "_" * 2048, "x://" + "a:" * 1000):
        assert safe_text(text) == text
    assert perf_counter() - started < 0.5
