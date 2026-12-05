# Installing the Bench skill

`scripts/install.sh` links this directory into every agent on the machine that
has a skills directory:

```
~/.claude/skills/bench     -> <project>/skill/bench
~/.codex/skills/bench      -> <project>/skill/bench
~/.agents/skills/bench     -> <project>/skill/bench
~/.pi/agent/skills/bench   -> <project>/skill/bench
```

A skills directory that does not exist is skipped, so you get links only for
the agents you actually have. To use other roots:

```
BENCH_SKILL_ROOTS="$HOME/.myagent/skills" sh scripts/install.sh
```

The skills to link are the `SKILLS` list in `scripts/skills.sh`, which both
scripts source; a new skill directory under `skill/` goes there.

One canonical copy, in the repo, beside the daemon it drives. Editing
`SKILL.md` updates every agent at once. An existing *directory* at one of those
paths is left alone — that is somebody else's skill, not a stale link.

To link it by hand:

```
ln -sfn "$PWD/skill/bench" ~/.claude/skills/bench
```

The skill runs `bench`, which `install.sh` puts at `~/.local/bin/bench`: a
generated launcher that bakes in `BENCH_PROJECT`, the port and the bind mode,
and execs `scripts/bench`.

The skill may be invoked by the model as well as by the user: an agent running
an optimization loop should pick it up on its own. Type `/bench` in Claude Code
or Pi, `$bench` in Codex or T3 Code, to invoke it explicitly. Codex and T3 Code
read `policy.allow_implicit_invocation` from `agents/openai.yaml`.

Pi has no background commands, so `install.sh` also links
`skill/pi/bench-steer.ts` into `~/.pi/agent/extensions` (when that exists): it
holds `bench steer --wait` open for the session and turns a **Send** into a new
turn.
