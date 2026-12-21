"""Run the actual Expo screen against an isolated local Buddy gateway and named test AVD."""

import os
import re
import shutil
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from hmac import compare_digest
from pathlib import Path
from urllib.request import urlopen
from xml.etree import ElementTree

import pytest
import uvicorn
from alembic import command
from alembic.config import Config
from conftest import ROOT, connect, workflow_auth
from p05_support import create_action

from buddy.gateway.app import create_app

MOBILE = ROOT / "apps/mobile-app"


def _eventually(probe, *, seconds=35):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(0.45)
    pytest.fail("Disposable Android fixture did not reach the expected state")


class Android:
    def __init__(self):
        serial = os.environ.get("BUDDY_NATIVE_ADB_SERIAL", "")
        if not re.fullmatch(r"emulator-\d{4,5}", serial):
            pytest.fail("P12 requires BUDDY_NATIVE_ADB_SERIAL for a disposable BuddyP12Fixture AVD")
        self.serial = serial
        first = self.run("emu", "avd", "name").splitlines()[0].strip()
        if first != b"BuddyP12Fixture":
            pytest.fail("Refused to control a device other than the disposable BuddyP12Fixture AVD")

    def run(self, *args, check=True):
        result = subprocess.run(
            ["adb", "-s", self.serial, *args],
            capture_output=True,
            check=False,
            timeout=130,
        )
        if check and result.returncode:
            pytest.fail("A command failed on the disposable P12 Android fixture")
        return result.stdout

    def nodes(self):
        path = "/data/local/tmp/buddy-p12.xml"
        self.run("shell", "rm", "-f", path)
        self.run("shell", "uiautomator", "dump", path, check=False)
        xml = self.run("exec-out", "cat", path, check=False)
        try:
            return list(ElementTree.fromstring(xml[:1_000_000]).iter("node"))
        except (ElementTree.ParseError, ValueError):
            return []

    def locate(self, label, *, prefix=False, enabled=False):
        for node in self.nodes():
            if enabled and node.get("enabled") == "false":
                continue
            values = [node.get("content-desc", ""), node.get("text", "")]
            if any(value.startswith(label) if prefix else value == label for value in values):
                numbers = [int(x) for x in re.findall(r"\d+", node.get("bounds", ""))]
                if len(numbers) == 4 and numbers[2] > numbers[0] and numbers[3] > numbers[1]:
                    return ((numbers[0] + numbers[2]) // 2, (numbers[1] + numbers[3]) // 2)
        return None

    def tap(self, label, *, prefix=False, scroll=False):
        if scroll:
            here = self.locate(label, prefix=prefix, enabled=True)
            for _ in range(7):
                if here:
                    break
                self.run("shell", "input", "swipe", "420", "1750", "420", "550", "300")
                here = self.locate(label, prefix=prefix, enabled=True)
        else:
            here = None
        x, y = here or _eventually(lambda: self.locate(label, prefix=prefix, enabled=True))
        self.run("shell", "input", "tap", str(x), str(y))
        time.sleep(0.2)

    def wait(self, label, *, prefix=False, seconds=35):
        _eventually(lambda: self.locate(label, prefix=prefix), seconds=seconds)

    def capture(self, file):
        encoded = self.run("exec-out", "screencap", "-p")
        assert encoded.startswith(b"\x89PNG\r\n\x1a\n") and len(encoded) > 4096
        file.write_bytes(encoded)


@contextmanager
def _gateway(db, authorization):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    host, port = listener.getsockname()
    application = create_app(db.settings, db.gateway, fixture_surface="p05")
    sign_in = []
    draft_posts = []
    detail_reads = []

    @application.middleware("http")
    async def check_fixture_sign_in(request, call_next):
        response = await call_next(request)
        if request.url.path in {"/api/v1/me", "/api/v1/projects"}:
            actual = request.headers.get("authorization", "")
            sign_in.append(
                (
                    request.url.path,
                    response.status_code,
                    compare_digest(actual.encode(), authorization.encode()),
                )
            )
        if request.url.path == "/api/v1/intent-drafts" and request.method == "POST":
            draft_posts.append((response.status_code, "idempotency-key" in request.headers))
        detail = re.fullmatch(
            r"/api/v1/goals/[0-9a-f-]{36}(?:/(questions|actions))?", request.url.path
        )
        if detail and request.method == "GET":
            detail_reads.append((detail.group(1) or "goal", response.status_code))
        return response

    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host=host,
            port=port,
            access_log=False,
            log_level="warning",
        )
    )
    worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    worker.start()
    try:
        _eventually(lambda: server.started, seconds=15)
        yield port, sign_in, draft_posts, detail_reads
    finally:
        server.should_exit = True
        worker.join(timeout=12)
        listener.close()
        assert not worker.is_alive()


def _install_fixture_text(native, directory):
    # This accessibility helper belongs only to the named disposable AVD.
    source = Path(__file__).with_name("fixture_text")
    sdk = Path(os.environ.get("ANDROID_HOME", Path.home() / "Library/Android/sdk"))
    platform = sdk / "platforms/android-36/android.jar"
    tools = sdk / "build-tools/36.0.0"
    build = directory / "fixture-text"
    build.mkdir()

    def step(*args):
        command = subprocess.run(args, capture_output=True, check=False, timeout=35)
        assert command.returncode == 0, f"Android fixture text build failed: {Path(args[0]).name}"

    apk = build / "fixture-text.apk"
    unsigned = build / "unsigned.apk"
    java = build / "classes"
    java.mkdir()
    step(
        "javac",
        "--release",
        "8",
        "-cp",
        str(platform),
        "-d",
        str(java),
        str(source / "FixtureText.java"),
    )
    step(
        str(tools / "d8"),
        "--min-api",
        "28",
        "--lib",
        str(platform),
        "--output",
        str(build),
        str(java / "ai/buddy/fixturetext/FixtureText.class"),
    )
    step(
        str(tools / "aapt2"),
        "link",
        "-I",
        str(platform),
        "--manifest",
        str(source / "AndroidManifest.xml"),
        "-o",
        str(unsigned),
    )
    step("zip", "-qj", str(unsigned), str(build / "classes.dex"))
    aligned = build / "aligned.apk"
    step(str(tools / "zipalign"), "-f", "4", str(unsigned), str(aligned))
    keystore = build / "local.p12"
    passphrase = "disposable-buddy-fixture"
    step(
        "keytool",
        "-genkeypair",
        "-storetype",
        "PKCS12",
        "-keystore",
        str(keystore),
        "-alias",
        "fixture",
        "-keyalg",
        "RSA",
        "-keysize",
        "2048",
        "-validity",
        "2",
        "-dname",
        "CN=Buddy Fixture",
        "-storepass",
        passphrase,
        "-keypass",
        passphrase,
    )
    step(
        str(tools / "apksigner"),
        "sign",
        "--ks",
        str(keystore),
        "--ks-pass",
        "pass:" + passphrase,
        "--out",
        str(apk),
        str(aligned),
    )
    native.run("uninstall", "ai.buddy.fixturetext", check=False)
    native.run("install", str(apk))


def _ready(port):
    try:
        with urlopen(f"http://127.0.0.1:{port}/status", timeout=1) as response:
            return response.read(100) == b"packager-status:running"
    except OSError:
        return False


@contextmanager
def _metro(api_port, directory):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    exe = MOBILE / "node_modules" / ".bin" / "expo"
    if not exe.is_file():
        pytest.fail("P12 native fixture requires npm ci in apps/mobile-app")
    with (directory / "metro.log").open("wb") as log:
        metro = subprocess.Popen(
            [
                str(exe),
                "start",
                "--localhost",
                "--clear",
                "--port",
                str(port),
                "--max-workers",
                "2",
            ],
            cwd=MOBILE,
            env={
                **os.environ,
                "CI": "1",
                "TMPDIR": str(directory),
                "EXPO_OFFLINE": "1",
                "EXPO_NO_TELEMETRY": "1",
                "EXPO_PUBLIC_BUDDY_API_ORIGIN": f"http://127.0.0.1:{api_port}",
            },
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            _eventually(lambda: _ready(port), seconds=40)
            yield port
        finally:
            metro.terminate()
            try:
                metro.wait(timeout=10)
            except subprocess.TimeoutExpired:
                metro.kill()
                metro.wait(timeout=5)


@pytest.mark.gate("P12-T03")
@pytest.mark.gate("P12-T04")
@pytest.mark.gate("P12-T07")
@pytest.mark.e2e
def test_p12_android_voice_readback_commit_and_exact_approval(
    action_database, tmp_path, record_property
):
    native = Android()
    db = action_database
    action_id = create_action(db)
    # Keep the seeded P05 action, then migrate the disposable database to
    # current head so the native client exercises durable draft retry keys.
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    boot = native.run("shell", "getprop", "sys.boot_completed").strip()
    assert boot == b"1", "The disposable AVD must be booted"
    apk = Path.home() / ".expo/android-apk-cache/Expo-Go-54.0.8.apk"
    if not apk.is_file():
        pytest.fail("Missing locally cached Expo Go 54 Android APK")
    assert shutil.disk_usage(Path.home()).free >= 3 * 1024**3, "Insufficient host headroom"
    if not re.search(
        rb"versionName=54\.0\.8(?:\s|$)",
        native.run("shell", "dumpsys", "package", "host.exp.exponent", check=False),
    ):
        native.run("install", "-r", str(apk))
    native.run("shell", "pm", "clear", "host.exp.exponent")
    native.run("shell", "input", "keyevent", "82")
    _install_fixture_text(native, tmp_path)
    authorization = workflow_auth(db)["Authorization"]
    token = authorization.split()[1]
    with (
        connect(db.admin, autocommit=True) as conn,
        _gateway(db, authorization) as (api, sign_in, draft_posts, detail_reads),
        _metro(api, tmp_path) as metro,
    ):
        for port in (api, metro):
            native.run("reverse", f"tcp:{port}", f"tcp:{port}")
        try:
            native.run(
                "shell",
                "am",
                "start",
                "-a",
                "android.intent.action.VIEW",
                "-d",
                f"exp://127.0.0.1:{metro}",
                "host.exp.exponent",
            )
            native.wait("Fixture session token", seconds=100)
            assert re.fullmatch(r"[A-Za-z0-9_.-]+", token)
            entered = native.run(
                "shell",
                "am",
                "instrument",
                "-w",
                "-e",
                "synthetic",
                token,
                "ai.buddy.fixturetext/.FixtureText",
            )
            assert b"fixture_text_set=true" in entered, "Fixture secure text entry did not complete"
            secure_lengths = [
                len(node.get("text", ""))
                for node in native.nodes()
                if node.get("password") == "true"
            ]
            assert len(token) in secure_lengths, "Fixture token did not arrive in the secure field"
            native.tap("Open local session")
            # Give the resumed activity one normal second to send the read-only
            # sign-in request. If the first touch only restored window focus,
            # press again only before the API has seen any sign-in request.
            deadline = time.monotonic() + 2
            while not sign_in and time.monotonic() < deadline:
                time.sleep(0.1)
            if not sign_in:
                native.tap("Open local session")
            try:
                native.wait("Start voice simulation")
            except BaseException as exc:
                exc.add_note(f"Fixture sign-in exchanges (route, status, exact header): {sign_in}")
                raise
            assert sign_in == [("/api/v1/me", 200, True), ("/api/v1/projects", 200, True)]
            initial = conn.execute("SELECT count(*) FROM goals.goals").fetchone()[0]
            native.tap("Start voice simulation")
            native.tap("Cancel voice simulation")
            native.wait("Start voice simulation")
            native.tap("Start voice simulation")
            native.tap("Use simulated transcript")
            native.tap("Prepare draft only")
            try:
                native.wait("Clarification needed")
            except BaseException as exc:
                exc.add_note(
                    f"Fixture draft exchanges (HTTP status, retry key present): {draft_posts}"
                )
                raise
            assert draft_posts == [(201, True)]

            assert conn.execute("SELECT count(*) FROM goals.goals").fetchone()[0] == initial
            output = Path(os.environ.get("BUDDY_NATIVE_EVIDENCE", str(tmp_path)))
            assert output.is_dir()
            native.capture(output / "p12-android-voice-readback.png")
            native.tap("Use clearer fixture wording")
            native.tap("Prepare draft only")
            native.wait("Draft ready to review")
            assert conn.execute("SELECT count(*) FROM goals.goals").fetchone()[0] == initial
            native.tap("Commit goal explicitly", scroll=True)
            native.wait("Goal committed by Buddy.")
            assert conn.execute("SELECT count(*) FROM goals.goals").fetchone()[0] == initial + 1
            native.tap("Back to all goals")
            native.tap("Open goal · demo · WAITING_OWNER")
            try:
                native.tap("Review exact action · NEEDS_APPROVAL", scroll=True)
            except BaseException as exc:
                exc.add_note(f"Fixture goal action and question exchanges: {detail_reads[-12:]}")
                raise
            native.wait("Exact action review")
            assert conn.execute("SELECT count(*) FROM policy.approvals").fetchone() == (0,)
            native.capture(output / "p12-android-exact-action.png")
            native.tap("Review approve decision", scroll=True)
            assert conn.execute("SELECT count(*) FROM policy.approvals").fetchone() == (0,)
            native.tap("Confirm approve", scroll=True)
            _eventually(
                lambda: (
                    conn.execute(
                        "SELECT count(*) FROM policy.approvals WHERE action_id=%s AND decision='approve'",
                        (action_id,),
                    ).fetchone()
                    == (1,)
                )
            )
            native.tap("Review revoke decision", scroll=True)
            native.tap("Confirm revoke", scroll=True)
            _eventually(
                lambda: (
                    conn.execute(
                        "SELECT count(*) FROM policy.approvals WHERE action_id=%s AND decision='revoke'",
                        (action_id,),
                    ).fetchone()
                    == (1,)
                )
            )
            assert conn.execute("SELECT count(*) FROM executor.action_ledger").fetchone() == (0,)

            native.tap("Voice tab")
            native.tap("Type a request")
            native.tap("Typed request")
            native.run("shell", "input", "text", "Review%smy%sdemo%srepo,%sdo%snot%sdeploy.")
            native.wait("Review my demo repo, do not deploy.")
            native.run("shell", "input", "keyevent", "4")
            native.tap("Prepare draft only", scroll=True)
            native.wait("Draft ready to review")
            assert conn.execute("SELECT count(*) FROM goals.goals").fetchone()[0] == initial + 1
            assert conn.execute("SELECT count(*) FROM policy.approvals").fetchone() == (2,)
            native.tap("Discard request", scroll=True)
            native.wait("Type a request")
            assert native.locate("Commit goal explicitly") is None
            record_property("typed_request_prepared_without_commit", True)
            record_property(
                "real_android_sdk",
                int(native.run("shell", "getprop", "ro.build.version.sdk").strip()),
            )
            record_property("verified_external_effects", 0)
        except BaseException:
            native.capture(tmp_path / "private-android-failure.png")
            raise
        finally:
            native.run("uninstall", "ai.buddy.fixturetext", check=False)
            for port in (api, metro):
                native.run("reverse", "--remove", f"tcp:{port}", check=False)
