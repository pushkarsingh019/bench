"""Build a read-only static demo of the Bench UI for GitHub Pages.

Snapshots the GET responses the page reads from a running daemon (seeded by
scripts/demo.sh) into JSON files, copies the web UI, and swaps api.js for a
shim that serves those files and refuses writes.

    BENCH_HOME=$(mktemp -d) BENCH_PORT=7797 scripts/demo.sh
    python3 scripts/build_pages.py http://127.0.0.1:7797 site/
"""
import json
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "src" / "bench" / "web"
AS_OF_MAX_BYTES = 600_000  # time-scrub snapshots only for small slabs


def key(path: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", path.lstrip("/")) + ".json"


def main(base: str, out: Path, scrub: str = "") -> None:
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(WEB, out / "static")
    data = out / "data"
    data.mkdir()

    def grab(path: str):
        try:
            with urllib.request.urlopen(base + path) as resp:
                body = resp.read()
            if scrub:
                body = body.replace(scrub.encode(), b"~/demo")
        except urllib.error.HTTPError as err:
            print(f"skip {path}: HTTP {err.code}", file=sys.stderr)
            return None
        (data / key(path)).write_bytes(body)
        return body

    enc = lambda s: urllib.parse.quote(s, safe="")
    slabs = json.loads(grab("/api/ui/slabs"))["slabs"]
    for s in slabs:
        slug = s["slug"]
        root = f"/api/ui/slabs/{enc(slug)}"
        body = grab(root)
        proj = json.loads(body)
        grab(root + "/lens")
        grab(root + "/sense")
        for lane in proj["lanes"]:
            grab(f"{root}/diff?b={enc(lane['id'])}")
        if len(body) <= AS_OF_MAX_BYTES:
            for k in range(len(proj["lanes"]) + 1):
                grab(f"{root}?as_of={k}")

    html = (WEB / "index.html").read_text()
    html = html.replace('href="/static/', 'href="static/').replace('src="/static/', 'src="static/')
    banner = (
        '<div style="position:fixed;top:14px;right:16px;z-index:9999;'
        'background:#222;color:#fff;font:13px system-ui;padding:6px 12px;border-radius:6px;opacity:.85">'
        'Read-only demo &middot; <a style="color:#9cf" href="https://github.com/pushkarsingh019/bench">'
        'github.com/pushkarsingh019/bench</a></div>'
    )
    html = html.replace("</body>", banner + "\n</body>")
    (out / "index.html").write_text(html)
    (out / ".nojekyll").write_text("")

    (out / "static" / "api.js").write_text(r"""/* api.js (static demo): serves snapshotted GETs, refuses writes. */
(function () {
  'use strict';
  var Bench = window.Bench;
  try { window.EventSource = undefined; } catch (e) {}
  function file(path) {
    return 'data/' + path.replace(/^\//, '').replace(/[^A-Za-z0-9._-]/g, '_') + '.json';
  }
  function get(path) {
    return fetch(file(path)).then(function (resp) {
      if (!resp.ok) throw new Error('Not available in the static demo');
      return resp.json();
    });
  }
  function post() {
    return Promise.reject(new Error('Read-only demo: run Bench locally to steer'));
  }
  Bench.api = {
    get: get,
    post: post,
    slabs: function () { return get('/api/ui/slabs'); },
    slab: function (slug) { return get('/api/ui/slabs/' + encodeURIComponent(slug)); }
  };
})();
""")
    print(f"built {out}")


if __name__ == "__main__":
    # Optional third arg: the demo's work dir, rewritten to ~/demo in snapshots.
    main(sys.argv[1].rstrip("/"), Path(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else "")
