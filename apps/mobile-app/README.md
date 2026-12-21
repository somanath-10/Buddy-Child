# Signal Desk for Android (local Expo fixture)

The app is a native owner client for the scoped Buddy API, not an execution client. Its voice
screen is a simulation: no microphone permission, audio capture, or external transcription is
requested. Choose **Type a request** or edit the simulated read-back to prepare a draft.
Only the separate **Commit goal explicitly** button commits. A protected action has a different screen, exact fingerprint and operation preview,
current expiry/policy checks, a separate confirmation, and an authoritative server receipt.

## Project pages, drafts and owner questions

- Use **Switch project** for paged project selection. **Previous** and **Next** on Goals and Signals navigate 20 entries at a time using the server's cursor. Returning from a detail or refreshing rechecks the current page; switching projects clears old goals, notices, questions and draft state. On an empty later page, Previous still works. A failed fetch leaves the last verified page available to retry.
- **Edit saved draft** changes intent, target and acceptance criteria in the same versioned draft. Save checks the expected version; it neither re-runs inference nor commits. Cancel edits keeps the saved version; discard closes the form locally. After a conflict or an uncertain write, reload the saved draft before attempting changes again.
- From a goal, open **Owner questions**, or use **Review referenced question** in an owner-question signal. Choice and evidence reviews only offer the question's registered choices. A clarification reaffirms the goal's committed draft, not new instructions. Decline is also a response. Confirming a response rechecks the current question and submits only its answer; reading a notice, answering a question, committing a goal and approving an action are separate operations. The gateway bounds each goal to three questions and six actions rather than paging those collections.
- Host regressions cover four-page forward/back and refresh behavior under inserts/deletes, repeated IDs, stale project reads, request and receipt binding, expiry, and draft edits. A bundle and host tests do **not** establish native accessibility or on-device behavior. On a disposable device additionally check page controls and focus with TalkBack, a project change during refresh, edit/cancel/discard and separate commit, and each question/approval confirmation. Never use a real owner session for these checks.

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

The Node tests cover bounded response parsing, scoped action/receipt checks, draft retry keys,
foreground refresh and saved-session handling. Neither these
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
The app shows no private project data until verification succeeds. When checking an active or
saved session, a 401 or a gateway 403 with code `IDENTITY_DENIED` clears the local view and
removes its saved token. Other forbidden responses and temporary outages do not erase the token.
On returning to the foreground, the app rechecks identity even on the Voice screen or when the
owner has no projects. Manual sign-out also removes the saved token; a storage failure is reported.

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
