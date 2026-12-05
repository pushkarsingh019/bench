"""Ticket 12: `bench export [--slab SLUG] [--out DIR] [--force]`.

Read-only; never starts the daemon. Everything comes over HTTP
(`/api/agent/slabs/{slug}/export` and its artifact route); the CLI never reads
the store directory. Writes a self-contained, portable directory:

    export.json                 format_version, slab, exported_at, counts
    README.md                   readable summary and this layout
    ledger/meta.json, tiers.json
    ledger/lanes.jsonl, seals.jsonl, chapters.jsonl, directives.jsonl, tickets.jsonl
    derived/projection.json     the same projection the UI gets
    derived/directives.json     folded, annotated Directives
    derived/stratigraphy.json   Mechanism Stratigraphy
    artifacts/<lane>/<role>/<name>   every snapshotted artifact
    artifacts/manifest.json     lane id -> [{path, role, name, sha256, size, media_type}]

Only the files above are written from the export route's answer; a user-private
`sense.json` in the store is omitted by default and exported only when the user
explicitly passes `--with-sense`.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

FORMAT_VERSION = 1
LEDGER_FILES = ("lanes", "seals", "chapters", "directives", "tickets")


def _cli():
    from bench import cli

    return cli


def fetch_bytes(base: str, path: str) -> bytes:
    cli = _cli()
    try:
        with urllib.request.urlopen(base + path, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise cli.CliError(f"cannot fetch {path}: HTTP {exc.code}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise cli.CliError(f"cannot reach the daemon at {base}: {exc}") from None


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=False) + "\n", encoding="utf-8")


def _write_jsonl(path: Path, records: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def _safe_target(root: Path, *parts: str) -> Path:
    target = root.joinpath(*parts).resolve()
    if root.resolve() not in target.parents:
        raise _cli().CliError(f"refusing to write outside the export: {'/'.join(parts)}")
    return target


def readme(data: dict, counts: dict) -> str:
    view = data["projection"]
    slab = view.get("slab") or {}
    header = (view.get("header") or {}).get("text") or ""
    contract = slab.get("contract") or {}
    manifest = contract.get("manifest") or [] if isinstance(contract, dict) else []
    lines = [
        f"# Bench export: {data['slab']}",
        "",
        f"Exported {time.strftime('%Y-%m-%d %H:%M:%S %Z', time.localtime(data['exported_at']))} "
        f"(format_version {data['format_version']}).",
        "",
        f"**{header}**" if header else "",
        "",
        "## Contract",
        "",
    ]
    if manifest:
        seal = contract.get("seal")
        lines.append(f"Sealed as Seal {seal}:" if seal else "Contract files:")
        lines.append("")
        for entry in manifest:
            digest = (entry.get("sha256") or "missing")[:12]
            lines.append(f"- `{entry.get('path')}` ({digest}, {entry.get('size')} bytes)")
    else:
        lines.append("No Contract was sealed on this slab.")
    lines += [
        "",
        f"Direction {slab.get('direction')}, epsilon {slab.get('epsilon')}, budget {slab.get('budget')}.",
        "",
        "## Counts",
        "",
    ]
    lines += [f"- {name}: {value}" for name, value in counts.items()]
    lines += [
        "",
        "## Layout",
        "",
        "```",
        "export.json                  format_version, slab, exported_at, counts",
        "README.md                    this file",
        "ledger/meta.json             slab identity and Contract (raw)",
        "ledger/tiers.json            the user's tier layout (raw)",
        "ledger/lanes.jsonl           lane and observation records (raw, append order)",
        "ledger/seals.jsonl           Seal records (raw)",
        "ledger/chapters.jsonl        agent Chapters (raw)",
        "ledger/directives.jsonl      directive sends, deliveries, resolutions (raw)",
        "ledger/tickets.jsonl         preflight Tickets (raw)",
        "derived/projection.json      the projection the UI shows (Frontier, Spine, verdicts, header)",
        "derived/directives.json      folded, annotated Directives",
        "derived/stratigraphy.json    Mechanism Stratigraphy",
        "artifacts/<lane>/<role>/<name>  snapshotted artifacts (bytes as logged)",
        "artifacts/manifest.json      lane id -> files, roles, sha256",
        "```",
        "",
    ]
    return "\n".join(lines)


def cmd_export(args) -> int:
    cli = _cli()
    base = cli.connect(autostart=False)  # read-only: never starts the daemon
    slug = cli.resolve_slab(base, args.slab)
    out = Path(args.out or f"bench-export-{slug}")
    if not out.is_absolute():
        out = cli.user_cwd() / out
    if out.exists() and (not out.is_dir() or any(out.iterdir())) and not args.force:
        raise cli.CliError(f"{out} exists and is not empty; pass --force or choose another --out")
    data = cli.request(base, "GET", f"/api/agent/slabs/{urllib.parse.quote(slug, safe='')}/export", timeout=120)
    out.mkdir(parents=True, exist_ok=True)

    ledger = data["ledger"]
    for name in LEDGER_FILES:
        _write_jsonl(out / "ledger" / f"{name}.jsonl", ledger.get(name) or [])
    _write_json(out / "ledger" / "meta.json", ledger.get("meta") or {})
    _write_json(out / "ledger" / "tiers.json", ledger.get("tiers") or {})
    _write_json(out / "derived" / "projection.json", data["projection"])
    _write_json(out / "derived" / "directives.json", data["directives"])
    _write_json(out / "derived" / "stratigraphy.json", data["stratigraphy"])

    from bench.store import artifact_dir_name

    manifest: dict = {}
    art_root = out / "artifacts"
    for desc in data["artifacts"]:
        lane_id, role, name = desc["lane"], desc["role"], desc["name"]
        path = (f"/api/agent/slabs/{urllib.parse.quote(slug, safe='')}/export/artifact/"
                f"{urllib.parse.quote(lane_id, safe='')}/{urllib.parse.quote(role, safe='')}/"
                f"{urllib.parse.quote(name, safe='/')}")
        blob = fetch_bytes(base, path)
        digest = hashlib.sha256(blob).hexdigest()
        if digest != desc.get("sha256"):
            raise cli.CliError(f"artifact {role}/{name} of lane {lane_id} does not match its sha256")
        rel = [artifact_dir_name(lane_id), role, *name.split("/")]
        target = _safe_target(art_root, *rel)
        if target.exists():  # same name twice (or a case-insensitive disk): keep both
            rel[-1] = f"{digest[:12]}-{rel[-1]}"
            target = _safe_target(art_root, *rel)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blob)
        manifest.setdefault(lane_id, []).append({
            "path": "/".join(rel), "role": role, "name": name, "sha256": digest,
            "size": len(blob), "media_type": desc.get("media_type"),
        })
    _write_json(art_root / "manifest.json", manifest)

    records = ledger.get("lanes") or []
    counts = {
        "lanes": sum(1 for r in records if r.get("type") == "lane"),
        "observations": sum(1 for r in records if r.get("type") == "observation"),
        "seals": len(ledger.get("seals") or []),
        "chapters": len(ledger.get("chapters") or []),
        "directives": len(data["directives"]),
        "tickets": len(ledger.get("tickets") or []),
        "artifacts": sum(len(v) for v in manifest.values()),
    }
    with_sense = bool(getattr(args, "with_sense", False))
    sense_path = out / "sense.json"
    if with_sense:
        sense_data = cli.request(
            base, "GET", f"/api/ui/slabs/{urllib.parse.quote(slug, safe='')}/sense", timeout=60
        )
        _write_json(sense_path, sense_data)
    elif sense_path.exists():
        sense_path.unlink()

    _write_json(out / "export.json", {"format_version": data["format_version"], "slab": slug,
                                      "exported_at": data["exported_at"], "counts": counts,
                                      "with_sense": with_sense})
    (out / "README.md").write_text(readme(data, counts), encoding="utf-8")
    print(f"bench: exported {slug} ({counts['lanes']} lanes, {counts['artifacts']} artifacts) to {out}")
    return 0


def add_parser(sub) -> None:
    export = sub.add_parser("export", help="write a self-contained, portable copy of a slab (read-only)")
    export.add_argument("--slab", help="slab slug (default: $BENCH_SLAB, this directory's slab, or the only slab)")
    export.add_argument("--out", metavar="DIR", help="output directory (default: ./bench-export-<slug>)")
    export.add_argument("--force", action="store_true", help="write into a non-empty --out directory")
    export.add_argument(
        "--with-sense",
        action="store_true",
        help="also export the user's private Mechanism Map (sense.json) for /bench-learn (omitted by default)",
    )
    export.set_defaults(func=cmd_export)
