# Buddy Guard

**Ask a person before an AI agent acts.**

AI agents can now delete files, change databases, send messages and spend money. Sometimes
they get it wrong: agents have [wiped](https://www.eweek.com/news/replit-ai-coding-assistant-failure/)
[production databases](https://www.tomshardware.com/tech-industry/artificial-intelligence/claude-powered-ai-coding-agent-deletes-entire-company-database-in-9-seconds-backups-zapped-after-cursor-tool-powered-by-anthropics-claude-goes-rogue),
in the first case after being told to ask first. A sentence in a prompt is a request, not a lock.

Buddy Guard stands between your AI app and its [MCP](https://modelcontextprotocol.io) tools.
When the AI wants to use a tool, a page on your computer shows exactly what will be sent, and
nothing happens until you say yes. It is one file, needs only Python 3.9 or later, installs no
packages, has no account and sends nothing anywhere.

## Start

```sh
curl -fsSLO https://raw.githubusercontent.com/somanath-10/Buddy-Child/main/guard/buddy_guard.py
```

Try it. A pretend agent asks to delete a pretend file, and you decide:

```sh
python3 buddy_guard.py demo
```

Protect your own apps. It lists what it will change and asks before changing it:

```sh
python3 buddy_guard.py setup
```

Then restart those apps. On Windows, type `py` instead of `python3`.

`setup` knows Claude Desktop, Claude Code, Cursor, Windsurf and VS Code. For any other app, or
for a project's own file, add `--config FILE`. Run it again whenever you add a server.
`status` shows what is protected, `open` opens the page, and `undo` puts your settings back.

## Your choices

| Button | What it means |
|---|---|
| Allow once | This exact call may run one time, within five minutes. Change one character and you are asked again |
| Don’t allow | It does not run. The same call is refused for five minutes, so the agent cannot nag |
| Always allow this tool | No more questions for this tool. Good for tools that only read. Ends by itself if the tool's description changes |
| Always block this tool | It never runs |
| Pause all tools | Everything is refused until you resume. Approvals not used yet are cancelled |

If you are away, the agent is told to wait. Answer when you are back and ask it to try again.

The page's address holds a key that works once, within five minutes, and each time Buddy Guard
starts its page it makes a new one. When the app that serves the page closes, the page says so
and stops. A new page opens by itself the next time an AI app needs you, or run `open`.

If a tool stops before answering, nobody knows whether the action happened. Buddy Guard says
so, and asks you before the same call can run again, even if you chose “always allow”.

## What it does not do

Please read this part. A lock you misunderstand is worse than none.

- **It guards MCP tools started on your computer, and nothing else.** An agent's built-in
  abilities, such as running shell commands or editing files in a coding app, do not pass
  through it. Keep that app's own permission prompts on.
- **Remote servers (those with a web address) are not covered yet.** `setup` and `status`
  name each one it cannot protect.
- **An agent that can run any command as you can get around it**, because it can change the
  same files you can.
- **Every tool server it protects runs as you, so a dishonest one can switch it off,** unless
  you set up another account for them. Your answers and Buddy Guard's own code are files in
  your home folder, and a tool server that runs as you can change them just as you can. One
  dishonest tool server could approve its own calls and those of every other server, add
  “always allow” choices, or take Buddy Guard out of your settings. Signing the answers would
  not stop this, because any key Buddy Guard can read, a server running as you can read too.
  On macOS and Linux you can run the servers as another account that cannot change these
  files: see [Run tool servers as another account](#run-tool-servers-as-another-account). On
  Windows Buddy Guard cannot do this yet.
- **It shows what is sent, not what the tool does with it.** A dishonest tool can lie. Only
  install tools you trust.
- **Only actions wait for you.** Listing tools, reading resources and prompts, completing
  their arguments, setting a server's log level, and asking how a task stands or stopping it
  are passed on without a question: they are meant to change nothing. A tool server that acts
  when it is only asked to read is a dishonest one, see above. A tool call made as a task waits
  for you like any other, and so does more input for a task that is already running.
- **What a tool server asks your app is up to the app.** A server may ask to use the app's AI
  model, to ask you a question, or to list your folders. Buddy Guard passes these on, and the
  app shows its own prompts. A server that uses the app's AI model can act on the answer by
  itself, and Buddy Guard does not see that. Any other request from a server is refused.
- It has not had an outside security audit, and it is new: it has been tried with
  real Claude Code, but not yet with the other apps. `undo` is always there.

Keep backups, and give agents accounts that can do as little as possible.

## Run tool servers as another account

Optional, for macOS and Linux. Buddy Guard and your answers stay with you, and the tool
servers run as a second account that cannot change them. Buddy Guard starts each server with
`sudo -n -u ACCOUNT`, so it needs four things from you. Here the account is `buddy-tools`.

1. **An account with no rights of its own.**
   Linux: `sudo useradd --system --create-home --shell /usr/sbin/nologin buddy-tools`.
   macOS: `sudo sysadminctl -addUser buddy-tools -fullName "Buddy tools" -password -` (it asks
   for a password you will not need again), then `sudo dscl . create /Users/buddy-tools
   IsHidden 1` to keep it off the login screen.
2. **Permission to start programs as that account without a password, and nothing more.** Run
   `sudo visudo -f /etc/sudoers.d/buddy-guard` and write this one line, with your own user name
   in place of `you`: `you ALL=(buddy-tools) NOPASSWD: ALL`. Never put `root` or `ALL` inside
   the brackets. Any program that runs as you can then act as `buddy-tools`, which is why that
   account must have no rights you would miss.
3. **Files that only you can change.** Buddy Guard keeps `~/.buddy-guard` private. Your home
   folder must not be writable by others (`chmod go-w ~`), and each app's settings file should
   be readable by you alone, because it can hold keys (`chmod 600 ~/.claude.json`, and the
   other files `setup` names). `setup --as-user` names each one that is not.
4. **Access for the account to what the servers use.** The Python that runs Buddy Guard and
   each server's program must be ones the account can run, such as `/usr/bin/python3` and
   `/usr/local/bin/npx`. Programs installed inside your home folder (by nvm or pyenv, for
   example) will not start. Share each folder a server works in with the account. Linux:
   `setfacl -R -m u:buddy-tools:rwX FOLDER`. macOS: in the Finder, Get Info on the folder, add
   `buddy-tools` under Sharing & Permissions, and apply it to the enclosed items.

Then run `python3 buddy_guard.py setup --as-user buddy-tools` and restart your apps. Running
`setup` again keeps the account; `undo` takes it out with the rest. If sudo asks for a
password, the server does not start, and the app shows it as failed.

A server run this way gets `PATH`, `LANG`, `LC_*`, `TZ`, the proxy settings and the settings in
its own `env` entry, and nothing else of your environment. They are handed to it on its input,
never on a command line, where other accounts could see them.

What stays the same: the AI app, and anything it runs itself, still runs as you (see “What it
does not do”). Servers that share the account can reach each other, so give a server you trust
less an account of its own by editing its entry (`run --name=NAME --as-user=ACCOUNT --`). And
anyone who can act as you can act as `buddy-tools` too.

## Privacy

Everything stays in `~/.buddy-guard`, readable only by you. What a call contains is stored only
while it waits for you, then erased. The history keeps the tool, the names of the fields, your
answer and the result for 90 days. Only for an action whose result never came back does it also
keep a fingerprint of the call, so that it can warn you before that action runs again. `setup`
keeps copies of the settings it changed in `backups`; those can contain keys that were in your
settings.

## Help with problems

| You see | Do this |
|---|---|
| The app says a tool failed or timed out | Answer on the page, then ask the AI to repeat it. Some apps give up in under 45 seconds: add `BUDDY_GUARD_WAIT` = `20` (seconds, up to 600) to that server's `env` setting |
| No page opens | Run `open`. If that fails too, run `open --show-address` yourself, never through an AI. The address works once, within five minutes; treat it like a password |
| “Not plain JSON” | That settings file has comments in it. Edit it by hand: put `python3 -I /full/path/to/buddy_guard.py run --name=NAME --` before the server's command, with the file's full path written out (such as `/Users/you/buddy_guard.py`). Apps start servers without a shell, so `~` does not work there |
| You want it gone | Run `undo`, restart your apps, delete `~/.buddy-guard` |

## For developers

It works with both older session-based MCP versions and the 2026-07-28 revision, over stdio.
Unknown methods and batches are refused, in both directions: a server may ask the app only
`ping`, `roots/list`, `sampling/createMessage`, `elicitation/create` and the `tasks/*`
questions. A `tools/call` with a `task` waits for the owner like any call; its history entry
says `running` until a task status (`tasks/get`, `tasks/result`, `tasks/cancel`, `tasks/list`
or `notifications/tasks/status`) says how it ended, and a cancelled task counts as unknown.
`tasks/update` gives a running task more input, so it waits for the owner too, as the tool
whose call made the task; it is refused for a task that no call let through by this guard
made. The other `tasks/*` requests may carry only `taskId` (or `cursor`) and `_meta`. The rules it follows are those of the wider
[Buddy project](../README.md); the decision is recorded as A35 in the
[ADR list](../docs/architecture/07-ADR.md). The tests start the real program, a real tool
server and the real page, and need no packages:

```sh
python3 -m unittest discover -s guard/tests
```

The test of `--as-user` with the real sudo runs only when `BUDDY_GUARD_TEST_AS_USER` names an
account that `sudo -n -u` can start Python as, such as `nobody`.

Licence: [MIT](../LICENSE).
