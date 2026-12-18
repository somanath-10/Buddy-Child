# Signal Desk for Android (local Expo fixture)

The app is a native owner client for the scoped Buddy API, not an execution client. Its voice
screen is a simulation: no microphone permission, audio capture, or external transcription is
requested. Choose **Type a request** or edit the simulated read-back to prepare a draft.
Only the separate **Commit goal explicitly** button commits. A protected action has a different screen, exact fingerprint and operation preview,
current expiry/policy checks, a separate confirmation, and an authoritative server receipt.

## Install dependencies and check without an emulator

Use Node.js 22.18 or later. Keep npm lifecycle scripts enabled for this checkout: the
reviewed `postinstall` applies the compatibility patch for the pinned Metro and image-size
versions. A fresh install with `--ignore-scripts` alone skips that patch.

```sh
cd apps/mobile-app
npm ci --no-audit --no-fund
npm run typecheck
node --test tests/*.test.mjs
```

After installation, optionally verify that the Android JavaScript bundles offline:

```sh
EXPO_OFFLINE=1 EXPO_NO_TELEMETRY=1 ./node_modules/.bin/expo export \
  --platform android --max-workers 2 --output-dir "$(mktemp -d /tmp/buddy-android-export.XXXXXX)"
```

The Node tests cover the foreground read fence and saved-session decisions. Neither these
checks nor the bundle exercise Android, native secure storage, or the scoped server on-device.

## Run the fixture

Use a **new disposable Android AVD** and a local, dev-fixture-only Buddy stack. Do not use a personal
phone, existing AVD, live credential, or a shared host. The cached SDK 54 Expo Go APK is sufficient;
this is an Expo Go local build, not a signed store release.

From `apps/mobile-app`, after installing dependencies:

```sh
EXPO_PUBLIC_BUDDY_API_ORIGIN=http://127.0.0.1:8014 npm start -- --port 8081
```

Set the exact emulator serial first, check it is the disposable AVD, install the cached Expo Go
APK if needed, and reverse only the Metro and local Buddy ports:

```sh
serial=emulator-5586
adb -s "$serial" emu avd name   # Confirm BuddyP12Fixture, not an existing device
adb -s "$serial" install -r "$HOME/.expo/android-apk-cache/Expo-Go-54.0.8.apk"
adb -s "$serial" reverse tcp:8081 tcp:8081
adb -s "$serial" reverse tcp:8014 tcp:8014
adb -s "$serial" shell am start -a android.intent.action.VIEW -d exp://127.0.0.1:8081 host.exp.exponent
```

From the fixture stack, mint a short-lived token using
`python -m buddy.dev_fixture token owner-a` **inside the API service**. Paste it into the secure
session field; never commit, bundle, screenshot, or transmit it. The app verifies both identity and
project membership before saving the token to native secure storage. If the local API is
temporarily unavailable when restoring a session, choose **Retry saved session** when it returns.
The app shows no private project data until verification succeeds. Sign out removes the saved
token, or reports if device storage could not remove it.

## Native acceptance

Use JDK 17, Android SDK Platform 36, and Android SDK Build-Tools 36.0.0 for the
test-only secure text helper. Have at least 3 GiB of free host space **after** booting the AVD.
From the repository root, with the same disposable PostgreSQL environment used for backend gates:

```sh
BUDDY_NATIVE_ADB_SERIAL=emulator-5586 \
  .venv/bin/python -m pytest -q --require-no-skips tests/p12/test_native.py
```

The test starts its own loopback gateway and Metro with the real scoped API and synthetic database.
It refuses any non-emulator serial or AVD name other than `BuddyP12Fixture`, and launches no live
speech, provider or messaging service. `BUDDY_NATIVE_EVIDENCE` may point to an existing directory
for two synthetic screenshots. Android/Expo Go is the tested target; iOS and native production
distribution are outside this local acceptance.
