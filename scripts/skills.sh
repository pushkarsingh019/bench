# Sourced by install.sh and uninstall.sh: the one list of what gets linked.
#
# SKILLS — the skills this repo ships, one directory each under skill/. Each is
# linked into every agent skills root below. A new skill (e.g. bench-learn)
# goes here and nowhere else.
SKILLS="bench bench-learn"

# Where agents keep their skills. A root that does not exist is skipped, so a
# machine with only one agent installed gets only that one.
SKILL_ROOTS="${BENCH_SKILL_ROOTS:-$HOME/.claude/skills $HOME/.codex/skills $HOME/.agents/skills $HOME/.pi/agent/skills}"
