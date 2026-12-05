"""Chapters (ticket 07): narrative phase headers stamped by the running agent.

`bench chapter "<title>" [--summary "..."] [--wave W]` posts to
`POST /api/agent/slabs/{slug}/chapters`; the store appends one record to
`chapters.jsonl` (append-only, never rewritten):

    {"type": "chapter", "chapter": n, "title", "summary", "wave",
     "at_entry": entries + 1, "entry_count": entries, "request_hash", "ts"}

`at_entry` is the first entry the Chapter heads: the lane count when it was
stamped, plus one. That is the convention `projection.chapter_starts` and
`wave_segments` read (a Chapter never regroups a lane drawn before it) and
the one `temporal.slab_as_of` cuts on (as of entry k, the Chapters with
`at_entry <= k` exist). `entry_count` records the bare count too.

A Chapter with `wave` labels that Wave and splits nothing (see
`chapter_starts`). An exact retry (the same canonical request as the slab's
latest Chapter) stamps nothing and returns the existing record, the same
rule `bench log` uses; A, B, A stamps three.

Chapter titles and summaries are agent-authored text: the page always sets
them as text, in the agent-voice style.
"""

from __future__ import annotations

from bench.store import Invalid

CHAPTER_FIELDS = {"title", "summary", "wave"}
MAX_TITLE = 200
MAX_SUMMARY = 4000


def normalize_chapter(body: dict) -> dict:
    """The canonical form of a chapter request (its hash is the retry key)."""
    unknown = set(body) - CHAPTER_FIELDS
    if unknown:
        raise Invalid(f"unknown chapter field(s): {', '.join(sorted(unknown))}")
    title = body.get("title")
    if not isinstance(title, str) or not title.strip():
        raise Invalid("a chapter needs a non-empty title")
    title = title.strip()
    if "\n" in title or "\r" in title:
        raise Invalid("a chapter title must be one line")
    if len(title) > MAX_TITLE:
        raise Invalid(f"a chapter title is at most {MAX_TITLE} characters")
    summary = body.get("summary")
    if summary is not None:
        if not isinstance(summary, str):
            raise Invalid("summary must be a string")
        summary = summary.strip() or None
        if summary and len(summary) > MAX_SUMMARY:
            raise Invalid(f"a chapter summary is at most {MAX_SUMMARY} characters")
    wave = body.get("wave")
    if wave is not None and (isinstance(wave, bool) or not isinstance(wave, int)):
        raise Invalid(f"wave must be an integer; got {wave!r}")
    return {"title": title, "summary": summary, "wave": wave}
