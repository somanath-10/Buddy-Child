# Buddy Guard: what was checked

22 December 2026. **This is not a gate report.** No phase status or owner acceptance changed,
P13 stays BLOCKED, and the scope is ADR proposal A35.

| Check | Result |
|---|---|
| `python3 -m unittest discover -s guard/tests` on macOS, Python 3.9.6 and 3.12 | 28 passed. Real proxy, tool server and page as separate processes |
| Demo in a browser: refuse, then allow | The file stayed, then was deleted |
| The page opens by itself in the default browser (macOS) | Yes |
| `setup`, `status`, `undo` on settings written by the real Claude Code CLI, in a throwaway folder | Protected, then restored |
| `make lint typecheck check-package` | PASS |
| Independent security review | 3 high, 7 medium and 6 low findings, all fixed |
| A full session with a real AI app | **NOT RUN**: needs a person to accept the app's trust prompt |
| The same tests on Linux (arm64, Python 3.12.13), in a container with no network | 28 passed |
| [CI on `b54ade6`](https://github.com/somanath-10/Buddy-Child/actions/runs/51128398085): Windows and Linux, Python 3.9 and 3.13 | PASS |
| The same CI run on macOS | **NOT RUN**: GitHub supplied no machine, so the run is marked failed |

The most serious finding was a bypass: a request could carry a second key that differed only in
letter case, which some tool servers accept. Messages with unknown fields, and calls with such
look-alike keys, are now refused. The other two high findings left a tool server running, or the
guard stuck, when the app closed. Regression tests cover all three.

To remove it: run `undo`, then revert the commit. Nothing in Buddy or child-ai depends on it.
