"""The live stream: `GET /api/events`, Server-Sent Events to open browser tabs.

One `Broadcaster` per daemon (`app.events`). A route handler publishes after
its store write has returned, outside any slab lock, with one call:

    app.events.publish("tiers_updated", {"slug": slug, ...})

Event names live in `EVENT_TYPES`: SPEC's (`lane_logged`, `chapter_added`,
`seal_opened`, `directives_sent`, `directive_resolved`, `tiers_updated`) plus
`slab_opened` (a new slab, so every tab's switcher can list it). `publish`
refuses any other name, and the stream's `hello` frame sends the list, so the
page listens for exactly these. A new event type is: add its name here, then
call `app.events.publish(name, payload)`. Every payload carries the `slug` it
concerns (and, ideally, that slab's `summary`); a tab showing that slab
refetches its projection and patches the page in place, other tabs only
update their switcher.

Writers never wait on readers. Each connected client has a bounded queue and
`publish` only ever does `put_nowait`; a client whose queue is full (a slow,
stalled or dead tab) is dropped on the spot. Its stream then ends, the browser
reconnects on its own, and the page re-syncs by refetching, so nothing is lost
but the dropped client's backlog.

The first frame of every stream is `retry:` (how soon the browser reconnects)
and a `hello` event carrying this daemon's `boot` id: a tab that sees a new
boot knows the daemon restarted and that it may have missed events.
"""

from __future__ import annotations

import json
import queue
import threading

from bench.config import sse_backlog


#: Milliseconds the browser waits before reconnecting a dropped stream.
RETRY_MS = 1000

#: Seconds between `: keepalive` comments on an idle stream; a write to a dead
#: client fails at the latest here, which ends its thread.
HEARTBEAT_S = 15.0

#: Seconds one write to a client may block before that client is given up.
SEND_TIMEOUT_S = 30.0

#: Every event name the stream may carry. Add new ones here (see above).
EVENT_TYPES = (
    "slab_opened",
    "lane_logged",
    "seal_opened",
    "chapter_added",
    "directives_sent",
    "directive_resolved",
    "tiers_updated",
    "directives_delivered",  # ticket 10: an agent pulled a Directive for the first time
    "ticket_issued",         # ticket 10: `bench check` issued a Ticket (Cut Reach Preview counts it)
)

_CLOSED = object()


def sse_frame(event: str, data: dict, event_id: int | None = None) -> bytes:
    """One SSE message. `json.dumps` never emits a raw newline, so `data` is one line."""
    lines = []
    if event_id is not None:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append("data: " + json.dumps(data, separators=(",", ":")))
    return ("\n".join(lines) + "\n\n").encode("utf-8")


class Subscriber:
    def __init__(self, backlog: int):
        self.queue: queue.Queue = queue.Queue(maxsize=backlog)
        self.dropped = False


class Broadcaster:
    def __init__(self, backlog: int | None = None):
        # How many unread events one client may queue before it is dropped.
        self.backlog = backlog or sse_backlog()
        self._subscribers: set[Subscriber] = set()
        self._lock = threading.Lock()
        self._next_id = 0

    def subscribe(self) -> Subscriber:
        sub = Subscriber(self.backlog)
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    def count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def publish(self, event: str, data: dict) -> int:
        """Queue `event` for every connected client; never blocks. Returns its id."""
        if event not in EVENT_TYPES:
            raise ValueError(f"unknown event type {event!r}; add it to bench.events.EVENT_TYPES")
        with self._lock:
            self._next_id += 1
            event_id = self._next_id
            frame = sse_frame(event, data, event_id)
            for sub in list(self._subscribers):
                try:
                    sub.queue.put_nowait(frame)
                except queue.Full:
                    # Too far behind: drop it rather than make the writer wait.
                    sub.dropped = True
                    self._subscribers.discard(sub)
                    try:
                        sub.queue.get_nowait()
                        sub.queue.put_nowait(_CLOSED)
                    except (queue.Empty, queue.Full):
                        pass
        return event_id


def stream(handler, params, query):
    """`GET /api/events`: hold the connection open and write events as they come.

    A raw handler (see `server.Handler._dispatch`): it writes its own response.
    """
    app = handler.app
    sub = app.events.subscribe()
    try:
        handler.close_connection = True
        handler.connection.settimeout(SEND_TIMEOUT_S)
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        handler.end_headers()
        if handler.command == "HEAD":
            return
        out = handler.wfile
        out.write(f"retry: {RETRY_MS}\n\n".encode("ascii"))
        out.write(sse_frame("hello", {"boot": app.boot, "types": list(EVENT_TYPES)}))
        out.flush()
        while True:
            try:
                frame = sub.queue.get(timeout=HEARTBEAT_S)
            except queue.Empty:
                frame = b": keepalive\n\n"
            if frame is _CLOSED:
                return
            out.write(frame)
            out.flush()
    except OSError:
        # The client went away (reset, broken pipe, send timeout): nothing to answer.
        handler.close_connection = True
    finally:
        app.events.unsubscribe(sub)


stream.raw = True

ROUTES = [
    ("GET", r"/api/events", stream),
]
