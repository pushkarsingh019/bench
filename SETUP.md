# Setting up Bench

Instructions for an agent installing Bench on its user's machine. Read
`README.md` for what Bench *is*; this file is how to get it running and how to
prove it is.

Work these steps in order. Each ends on something you can check.

## 1. Establish the ground

The Bench daemon runs on **this** machine — the one your agent loops run on.
If you are on a remote sandbox or a container the user cannot browse, say so
and stop.

```
uname -s                       # Darwin, Linux, or something else
command -v uv || ls ~/.local/bin/uv
pwd                            # where the repo is checked out
```

`uv` is the one prerequisite. If it is missing:

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**On macOS, the installed copy must not be under `~/Documents`, `~/Desktop`,
or `~/Downloads`.** Those are TCC-protected: a launchd agent cannot read them,
and the failure is silent — the daemon binds its port, never listens, and logs
nothing. `install.sh` refuses to run from there. Development can stay where it
is; install from a copy:

```
mkdir -p ~/code
rsync -a --delete --exclude .venv <repo>/ ~/code/bench/
cd ~/code/bench
```

Re-run that `rsync` (and `install.sh`) to deploy later changes. If the user has
instead granted Full Disk Access to `<repo>/.venv/bin/python`,
`BENCH_ALLOW_PROTECTED=1` skips the check.

Done when you know the platform, `uv` runs, and the copy you will install from
is somewhere launchd can reach.

## 2. Decide the address

Bench has no TLS and no login. The address it binds is the entire perimeter,
so this decision is the user's. Ask, unless they have already said:

> Do you want Bench on this machine only, or reachable from your other
> machines?

- **This machine only** → `BENCH_BIND=local`, or nothing if Tailscale is not
  running. The daemon binds `127.0.0.1:7778`.
- **Other machines too** → [Tailscale](https://tailscale.com) installed and up
  on both (`tailscale status`). The installer detects a live tailnet and binds
  its address by itself.

The choice is baked into the service and the `bench` command, so both agree on
where the daemon is. Re-run `install.sh` to change it.

Done when you can say which of the two the install will pick, and why.

## 3. Install

```
sh scripts/install.sh
```

It prints what it decided, line by line: project, platform, uv, port, store,
logs, bind mode, URL, the `bench` command, and every skill directory it linked.
Read those lines — they are the record of what the install did.

To override anything, set it for that one run:

```
BENCH_PORT=7788 BENCH_BIND=local sh scripts/install.sh
```

Done when the script exits zero and its last lines are a `bench status` report
and `bench: installed.`

## 4. Prove it works

```
bench status
```

Prints the URL, the store, and each slab. If the shell cannot find `bench`,
call `~/.local/bin/bench` and tell the user their PATH is missing
`~/.local/bin`.

```
curl -sS -o /dev/null -w '%{http_code}\n' http://localhost:7778/   # or the tailnet address
```

Expect `200`: a server that answers, not just a process that started.

Then log a real lane, because that is the path the agent will take:

```
mkdir -p /tmp/bench-check && cd /tmp/bench-check
bench open --name bench-check
bench log --id hello --score 1.0 --baseline --claim "bench works"
```

Done when all three pass. Tell the user to open the URL; a `bench-check` slab
with one lane is there.

## 5. Agent setup

The installer links `skill/bench` into every agent skills root that exists:

| harness | link | how the user invokes it |
|---|---|---|
| Claude Code | `~/.claude/skills/bench` | `/bench`, or the model picks it up in a loop |
| Codex | `~/.codex/skills/bench` | `$bench` |
| T3 Code, other `~/.agents` readers | `~/.agents/skills/bench` | `$bench` |
| Pi | `~/.pi/agent/skills/bench` (+ `~/.pi/agent/extensions/bench-steer.ts`) | `/bench` |

Wakeup on **Send**, per harness:

- **Claude Code**: run `bench steer --wait` as a background command; the agent
  is woken when it exits with the new Directives.
- **Codex, Antigravity, others without background wakeup**:
  `bench steer --wait --then "<command that resumes your agent>"` — the
  command gets the Directives on stdin and `$BENCH_SLAB` set.
- **Pi**: the `bench-steer.ts` extension holds `bench steer --wait` open for
  the session and turns a Send into a new turn.
- **Any busy loop**: nothing to set up — every `bench check` and `bench log`
  response already carries the standing Directives.

If no skill was linked, the user's agent keeps skills somewhere the installer
does not know: `BENCH_SKILL_ROOTS="$HOME/.myagent/skills" sh scripts/install.sh`.

## Hand over

Tell the user: the URL (a page to leave open); which agents got the skill
(quote the `bench: skill ->` lines); that they steer by drafting Cut / Pin /
Comment on the slab and pressing **Send**; and that only they resolve a
Directive — the agent cannot.

## When something fails

- **Install stops on "inside a directory macOS protects"** — step 1: install
  from `~/code/bench`.
- **`bench status` says not running** — read `~/.bench/logs/bench.log`. On
  macOS, `launchctl print gui/$(id -u)/dev.bench`; on Linux,
  `systemctl --user status bench.service`.
- **`BENCH_BIND=tailnet` and the daemon exits** — Tailscale is down; bring it
  up, or re-install with `BENCH_BIND=local`.
- **Port 7778 in use** — another Bench (perhaps a foreground `uv run bench
  serve`) holds it; stop that one, or install with `BENCH_PORT=...`.

## Settings

All optional, all read from the environment. Set them for the `install.sh` run
and they are baked into the service and the `bench` command.

| variable | default |
|---|---|
| `BENCH_PORT` | `7778` |
| `BENCH_HOME` | `~/.bench` (the store) |
| `BENCH_BIND` | `tailnet` if Tailscale is up, else `local` |
| `BENCH_HOST` | unset — an explicit bind address, overriding `BENCH_BIND` |
| `BENCH_LOG_DIR` | `$BENCH_HOME/logs` |
| `BENCH_UV` | wherever `uv` is found |
| `BENCH_BIN_DIR` | `~/.local/bin` |
| `BENCH_SKILL_ROOTS` | `~/.claude/skills ~/.codex/skills ~/.agents/skills ~/.pi/agent/skills` |
| `BENCH_PI_EXTENSIONS` | `~/.pi/agent/extensions` |
| `BENCH_ALLOW_PROTECTED` | unset — install from `~/Documents` anyway (macOS) |
| `BENCH_WAIT_SECONDS` | `60` — how long install waits for the daemon (`0` skips the check) |

## What the install wrote

| platform | service | survives logout |
|---|---|---|
| macOS | `~/Library/LaunchAgents/dev.bench.plist` (label `dev.bench`) | yes |
| Linux | `~/.config/systemd/user/bench.service` | after `sudo loginctl enable-linger $USER` |
| anything else | nothing — start the daemon yourself | up to you |

Everywhere: the `bench` launcher at `~/.local/bin/bench`; a symlink to each
skill in `skill/` (today `bench`) in each existing agent skills root; a symlink
to `skill/pi/bench-steer.ts` in `~/.pi/agent/extensions` when that exists; the
store and its logs in `~/.bench`. The service runs
`<project>/.venv/bin/python -m bench.server` directly, never through `uv run`.

To run the daemon in the foreground instead:

```
uv run bench serve
uv run bench serve --bind local --port 7788
```

## Removing it

```
sh scripts/uninstall.sh
```

Removes the service, the `bench` command, the skill links, and the pi
extension link. The slabs stay in `~/.bench` — delete that directory only if
the user asks.
