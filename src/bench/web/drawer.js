/* drawer.js — ticket 04: the right-hand Detail Drawer.

   Opens on 'lane:click' and shows, for the selected lane: its one-line claim
   (agent voice), immutable family, declared parents, Complexity, guard
   evaluations, full Observation history, the logged figure(s), the
   snapshotted files, and the unified --src diff against its primary parent
   (fetched lazily from GET /api/ui/slabs/{slug}/diff?b=ID; snapshots are
   immutable, so each diff is fetched once per page).

   Everything agent-authored goes in through textContent. A logged figure is
   untrusted: it is shown with <img src=artifact URL> (an SVG in <img> runs no
   script), never inlined into the page.

   Selection: Bench.state.selection holds the lane id; this file emits
   'selection:changed' (id | null), which arcs.js draws from. On every
   'slab:rendered' (live updates replace lane cards) the drawer re-reads the
   selected lane from the new projection; switching slabs closes it. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var enc = encodeURIComponent;

  var shownSlug = null;
  var diffs = {};   // slug + '\u0000' + lane id -> Promise of the diff payload
  var inspectOpen = false;

  function drawer() { return document.getElementById('drawer'); }

  function artifactUrl(slug, laneId, a) {
    return '/api/ui/slabs/' + enc(slug) + '/artifact/' + enc(laneId) + '/' + a.role + '/' +
      a.name.split('/').map(enc).join('/');
  }

  function laneById(projection, id) {
    var lanes = (projection && projection.lanes) || [];
    for (var i = 0; i < lanes.length; i++) if (lanes[i].id === id) return lanes[i];
    return null;
  }

  function markSelected(id) {
    Array.prototype.forEach.call(document.querySelectorAll('#slab .lane[data-lane-id]'), function (card) {
      card.classList.toggle('selected', card.dataset.laneId === id);
    });
  }

  function section(title) {
    var s = el('section', 'drawer-section');
    s.appendChild(el('h3', 'drawer-h', title));
    return s;
  }

  function row(dl, term, value, cls) {
    dl.appendChild(el('dt', null, term));
    var dd = el('dd', cls || null);
    if (value instanceof Node) dd.appendChild(value); else dd.textContent = value;
    dl.appendChild(dd);
    return dd;
  }

  function fmt(v) {
    if (v === null || v === undefined) return '—';
    if (typeof v === 'number') return Bench.fmtScore(v);
    return String(v);
  }

  function pairs(obj) {
    var keys = Object.keys(obj || {});
    if (!keys.length) return '';
    return keys.map(function (k) { return k + '=' + fmt(obj[k]); }).join('  ');
  }

  var BASIS_TEXT = {
    no_parent: 'no parent: no step to measure',
    parent_not_logged: 'primary parent was not logged when this lane was',
    parent_has_no_src: 'primary parent has no --src snapshot'
  };

  function parentLinks(lane, projection) {
    var wrap = el('span', 'drawer-parents');
    if (!lane.parents || !lane.parents.length) { wrap.textContent = 'none (root)'; return wrap; }
    lane.parents.forEach(function (pid, i) {
      if (i) wrap.appendChild(document.createTextNode(', '));
      var known = laneById(projection, pid);
      var link = el(known ? 'button' : 'span', 'drawer-parent' + (known ? '' : ' unknown'), pid);
      if (i === 0) link.title = 'primary parent';
      if (known) link.title = (i === 0 ? 'primary parent · ' : '') + 'click: open · shift-click: compare (08)';
      if (known) {
        link.type = 'button';
        link.addEventListener('click', function (event) {
          if (event.shiftKey && Bench.pair) { Bench.pair.compare(lane.id, pid); return; }  // ticket 08
          select(pid);
        });
      } else {
        link.title = 'declared but not logged on this slab';
        wrap.appendChild(link);
        wrap.appendChild(el('span', 'drawer-faint', ' (not logged)'));
        return;
      }
      wrap.appendChild(link);
    });
    return wrap;
  }

  function complexityText(lane) {
    var c = lane.complexity_view || {};
    var d = lane.derived_complexity;
    if (c.source === 'logged') return fmt(c.value) + ' (logged)';
    if (!d) return '—';
    var text = 'zlib ' + d.zlib_bytes + ' B over ' + d.src_files + ' file' + (d.src_files === 1 ? '' : 's');
    if (d.diff_lines !== null && d.diff_lines !== undefined) {
      text += ' · diff ' + d.diff_lines + ' lines (+' + d.diff_added + ' −' + d.diff_removed + ') vs ' + d.diff_basis.parent;
    } else {
      text += ' · ' + (BASIS_TEXT[d.diff_basis && d.diff_basis.status] || 'no diff');
    }
    return text + ' (derived)';
  }

  function renderFacts(lane, projection) {
    var s = section('Lane');
    var dl = el('dl', 'drawer-facts');
    row(dl, 'entry', '#' + lane.entry_index);
    row(dl, 'family', lane.family || '— (unsorted)');
    row(dl, 'parents', parentLinks(lane, projection));
    row(dl, 'score', lane.scored ? fmt(lane.score) : 'unscored');
    row(dl, 'seal', lane.seal_scope === null || lane.seal_scope === undefined ? 'unsealed' : 'seal ' + lane.seal_scope);
    if (lane.wave !== null && lane.wave !== undefined) row(dl, 'wave', String(lane.wave));
    if (lane.commit) row(dl, 'commit', lane.commit);
    row(dl, 'complexity', complexityText(lane));
    var standing = [];
    if (lane.leader) standing.push('Frontier leader');
    else if (lane.frontier) standing.push('on the Frontier');
    if (lane.spine) standing.push('on the Spine');
    if (lane.overturned) standing.push('overturned by a failed holdout');
    if (lane.scored && lane.ineligible_reasons && lane.ineligible_reasons.length) {
      standing.push('off the Frontier: ' + lane.ineligible_reasons.join(', '));
    }
    if (standing.length) row(dl, 'standing', standing.join(' · '));
    s.appendChild(dl);
    return s;
  }

  function renderGuards(lane) {
    var results = lane.guard_results || [];
    if (!results.length) return null;
    var s = section('Guards');
    var table = el('table', 'drawer-table');
    var head = el('tr');
    ['guard', 'threshold', 'value', 'n', 'status'].forEach(function (h) { head.appendChild(el('th', null, h)); });
    table.appendChild(head);
    results.forEach(function (g) {
      var tr = el('tr', 'guard-' + g.status);
      tr.appendChild(el('td', null, g.name));
      tr.appendChild(el('td', null, g.op + ' ' + fmt(g.threshold)));
      tr.appendChild(el('td', null, g.value === null || g.value === undefined ? 'not reported' : fmt(g.value)));
      tr.appendChild(el('td', null, String(g.n_obs)));
      tr.appendChild(el('td', 'status', g.status));
      table.appendChild(tr);
    });
    s.appendChild(table);
    if (lane.holdout && lane.holdout.n_obs) {
      s.appendChild(el('p', 'drawer-note' + (lane.holdout.failed ? ' failed' : ''),
        lane.holdout.failed ? 'holdout failed: ' + lane.holdout.failed_guards.join(', ')
                            : 'holdout passed (' + lane.holdout.n_obs + ')'));
    }
    return s;
  }

  function renderObservations(lane) {
    var obs = lane.observations || [];
    var s = section('Observations (' + obs.length + ')');
    var table = el('table', 'drawer-table');
    var head = el('tr');
    ['#', 'kind', 'score', 'slices / guards / meta'].forEach(function (h) { head.appendChild(el('th', null, h)); });
    table.appendChild(head);
    var basis = (lane.estimate && lane.estimate.score && lane.estimate.score.obs_indexes) || [];
    obs.forEach(function (o) {
      var tr = el('tr', 'obs-' + o.kind + (basis.indexOf(o.obs_index) >= 0 ? ' in-basis' : ''));
      tr.appendChild(el('td', null, String(o.obs_index)));
      tr.appendChild(el('td', null, o.kind));
      tr.appendChild(el('td', null, fmt(o.score)));
      var detail = el('td', 'drawer-detail');
      [['slices', o.slices], ['guards', o.guards], ['meta', o.meta]].forEach(function (part) {
        var text = pairs(part[1]);
        if (text) detail.appendChild(el('div', null, part[0] + ': ' + text));
      });
      if (o.stale_seal) detail.appendChild(el('div', 'drawer-warn', 'logged against a drifted Contract (stale seal)'));
      if (o.cross_seal) detail.appendChild(el('div', 'drawer-faint', 'cross-seal: logged under ' + (o.seal == null ? 'no seal' : 'seal ' + o.seal) + ', outside this lane’s estimate'));
      var ignored = o.ignored_lane_fields ? Object.keys(o.ignored_lane_fields) : [];
      if (ignored.length) detail.appendChild(el('div', 'drawer-faint', 'ignored lane fields: ' + ignored.join(', ')));
      tr.appendChild(detail);
      table.appendChild(tr);
    });
    s.appendChild(table);
    if (lane.estimate && lane.estimate.score && lane.estimate.score.n_obs > 1) {
      var e = lane.estimate.score;
      s.appendChild(el('p', 'drawer-note', 'estimate ' + fmt(e.value) + ' = mean of n=' + e.n_obs +
        ' [' + fmt(e.min) + '–' + fmt(e.max) + '] from ' + e.source));
    }
    return s;
  }

  function renderFigures(lane, slug) {
    var figs = (lane.artifacts || []).filter(function (a) { return a.role === 'fig'; });
    if (!figs.length) return null;
    var s = section('Figure');
    figs.forEach(function (a) {
      var img = document.createElement('img');
      img.className = 'drawer-fig';
      img.alt = a.name;
      img.src = artifactUrl(slug, lane.id, a);
      s.appendChild(img);
      s.appendChild(el('div', 'drawer-faint', a.name));
    });
    return s;
  }

  function renderFiles(lane, slug) {
    var files = (lane.artifacts || []).filter(function (a) { return a.role !== 'fig'; });
    if (!files.length) return null;
    var s = section('Snapshot');
    var list = el('ul', 'drawer-files');
    files.forEach(function (a) {
      var li = el('li');
      var link = el('a', null, a.role + '/' + a.name);
      link.href = artifactUrl(slug, lane.id, a);
      link.target = '_blank';
      link.rel = 'noopener';
      li.appendChild(link);
      li.appendChild(el('span', 'drawer-faint', ' ' + a.size + ' B' +
        (a.media_type === 'text/plain' || a.media_type === 'application/json' ? '' : ' · binary')));
      list.appendChild(li);
    });
    s.appendChild(list);
    return s;
  }

  var STATUS_TEXT = {
    no_parent: 'No parent: nothing to diff against.',
    parent_not_logged: 'The primary parent is not logged on this slab.',
    parent_has_no_src: 'The primary parent has no --src snapshot.',
    old_has_no_src: 'The primary parent has no --src snapshot.',
    new_has_no_src: 'This lane has no --src snapshot.'
  };

  function renderDiffBody(box, payload) {
    box.textContent = '';
    var diff = payload.src_diff;
    if (diff.status !== 'ok') { box.appendChild(el('p', 'drawer-faint', STATUS_TEXT[diff.status] || diff.status)); return; }
    box.appendChild(el('p', 'drawer-note', 'vs ' + payload.a + ': +' + diff.added + ' −' + diff.removed +
      ' non-blank lines across ' + diff.files.filter(function (f) { return f.status !== 'unchanged'; }).length + ' changed file(s)'));
    if (!diff.text) { box.appendChild(el('p', 'drawer-faint', 'Sources are identical.')); return; }
    var pre = el('pre', 'drawer-diff');
    // Hunk headers say how many lines follow, so a removed "-- x" line is
    // never mistaken for a "--- file" header.
    var oldLeft = 0, newLeft = 0, oldLine = 0, newLine = 0;
    var oldFile = '', currentFile = '';
    function stripDiffLabel(raw, label) {
      if (!raw || raw === '/dev/null') return '';
      if (label && raw.indexOf(label + '/') === 0) return raw.slice(label.length + 1);
      var slash = raw.indexOf('/');
      return slash >= 0 ? raw.slice(slash + 1) : raw;
    }
    diff.text.replace(/\n$/, '').split('\n').forEach(function (line) {
      var cls = 'dl', m, span;
      if (oldLeft > 0 || newLeft > 0) {
        var c = line.charAt(0);
        if (c === '+') { cls += ' add'; }
        else if (c === '-') { cls += ' del'; }
        span = el('span', cls, line + '\n');
        if (currentFile) span.dataset.file = currentFile;
        if (c === '+') { span.dataset.newLine = String(newLine); newLine++; newLeft--; }
        else if (c === '-') { span.dataset.oldLine = String(oldLine); oldLine++; oldLeft--; }
        else { span.dataset.oldLine = String(oldLine); span.dataset.newLine = String(newLine); oldLine++; newLine++; oldLeft--; newLeft--; }
      } else if ((m = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line))) {
        cls += ' hunk';
        oldLine = Number(m[1]);
        oldLeft = m[2] === undefined ? 1 : Number(m[2]);
        newLine = Number(m[3]);
        newLeft = m[4] === undefined ? 1 : Number(m[4]);
        span = el('span', cls, line + '\n');
        if (currentFile) span.dataset.file = currentFile;
      } else {
        cls += ' file';
        if (line.indexOf('--- ') === 0) {
          oldFile = stripDiffLabel(line.slice(4), payload.a);
        } else if (line.indexOf('+++ ') === 0) {
          var nf = stripDiffLabel(line.slice(4), payload.b);
          currentFile = nf || oldFile;
        }
        span = el('span', cls, line + '\n');
        if (currentFile) span.dataset.file = currentFile;
      }
      pre.appendChild(span);
    });
    box.appendChild(pre);
  }

  function renderDiff(lane, slug) {
    var hasSrc = (lane.artifacts || []).some(function (a) { return a.role === 'src'; });
    var title = lane.parents && lane.parents.length ? '--src diff vs ' + lane.parents[0] : '--src diff';
    var s = section(title);
    var box = el('div', 'drawer-diff-box');
    s.appendChild(box);
    if (!hasSrc) { box.appendChild(el('p', 'drawer-faint', 'No --src snapshot logged.')); return s; }
    var key = slug + '\u0000' + lane.id;
    if (!diffs[key]) {
      diffs[key] = Bench.api.get('/api/ui/slabs/' + enc(slug) + '/diff?b=' + enc(lane.id));
      diffs[key].catch(function () { delete diffs[key]; });
    }
    box.appendChild(el('p', 'drawer-faint', 'loading…'));
    diffs[key].then(function (payload) { renderDiffBody(box, payload); }, function (err) {
      box.textContent = '';
      box.appendChild(el('p', 'drawer-warn', 'Could not load the diff: ' + err.message));
    });
    return s;
  }

  function renderAlertPill(lane) {
    var notes = [];
    if (lane.holdout_failed) notes.push('holdout failed');
    if (lane.verdict === 'violated') notes.push('policy violation');
    else if (lane.verdict === 'unverifiable') notes.push('unverifiable');
    if (lane.single_slice_alarm && lane.single_slice_alarm.kills_gain) notes.push('1-slice gain');
    if (lane.baseline_twin) notes.push('≈ ' + lane.baseline_twin.baseline_id);
    if (!notes.length) return null;
    var pill = el('div', 'drawer-alert-pill', notes.join(' · '));
    pill.title = 'Open Inspect below for full counter-evidence and diagnostics';
    return pill;
  }

  function render(lane, projection) {
    var root = drawer();
    var keepScroll = root.dataset.laneId === lane.id ? root.scrollTop : 0;
    root.textContent = '';
    root.dataset.laneId = lane.id;
    var slug = projection.slab.slug;

    var head = el('header', 'drawer-head');
    head.appendChild(el('span', 'drawer-id', lane.id));
    if (lane.scored) head.appendChild(el('span', 'drawer-score-pill', fmt(lane.score)));
    var close = el('button', 'drawer-close', '×');
    close.type = 'button';
    close.title = 'Close (Esc)';
    close.setAttribute('aria-label', 'Close the Detail Drawer');
    close.addEventListener('click', function () { select(null); });
    if (Bench.asOf) head.appendChild(Bench.asOf.drawerButton(lane));
    head.appendChild(close);
    root.appendChild(head);

    var asOfLane = Bench.asOf ? Bench.asOf.laneAt(lane) : lane;
    var alertPill = renderAlertPill(asOfLane);
    if (alertPill) root.appendChild(alertPill);

    root.appendChild(el('p', 'drawer-claim' + (lane.claim ? ' agent-voice' : ' drawer-faint'),
      lane.claim || 'No claim logged.'));

    var steerSlot = el('div', 'drawer-steer-slot');
    root.appendChild(steerSlot);

    [Bench.asOf ? Bench.asOf.drawerNote(lane) : null,
     renderFacts(asOfLane, projection), renderGuards(asOfLane),
     Bench.pair ? Bench.pair.drawerSection(lane, projection) : null,
     renderFigures(lane, slug),
     renderDiff(lane, slug)]
      .forEach(function (s) { if (s) root.appendChild(s); });

    // Progressive disclosure for deep inspection sections
    var inspectSections = [
      Bench.honesty ? Bench.honesty.drawerStrip(asOfLane, projection) : null,
      Bench.probing ? Bench.probing.drawerSection(asOfLane, projection) : null,
      Bench.probes ? Bench.probes.drawerSection(asOfLane, projection) : null,
      Bench.machine ? Bench.machine.drawerSection(lane, projection) : null,
      Bench.strata ? Bench.strata.drawerSection(lane, projection) : null,
      renderObservations(asOfLane),
      renderFiles(lane, slug)
    ].filter(Boolean);

    if (inspectSections.length) {
      var details = el('details', 'drawer-inspect');
      details.open = inspectOpen;
      details.addEventListener('toggle', function () { inspectOpen = details.open; });
      var obsCount = (asOfLane.observations || []).length;
      details.appendChild(el('summary', null,
        'Inspect · observations (' + obsCount + '), probes, machine, stratigraphy'));
      var body = el('div', 'drawer-inspect-body');
      if (Bench.sense && Bench.sense.wagerToggle) {
        var tools = el('div', 'drawer-inspect-tools');
        tools.appendChild(Bench.sense.wagerToggle());
        body.appendChild(tools);
      }
      inspectSections.forEach(function (s) { body.appendChild(s); });
      details.appendChild(body);
      root.appendChild(details);
    }

    root.hidden = false;
    root.scrollTop = keepScroll;
  }

  /* Select a lane (open the drawer) or null (close it). Other views (the
     Lens, ticket 09) may also write Bench.set('selection', id): the drawer
     follows that too (see the 'state:selection' listener below). */
  var selecting = false;
  function select(id) {
    selecting = true;
    try { selectNow(id); } finally { selecting = false; }
  }

  function selectNow(id) {
    var projection = Bench.state.projection;
    var lane = id === null ? null : laneById(projection, id);
    Bench.set('selection', lane ? lane.id : null);
    markSelected(Bench.state.selection);
    document.body.classList.toggle('drawer-open', !!lane);
    var root = drawer();
    if (!lane) {
      root.hidden = true;
      root.textContent = '';
      delete root.dataset.laneId;
      shownSlug = null;
    } else {
      shownSlug = projection.slab.slug;
      render(lane, projection);
    }
    Bench.emit('selection:changed', Bench.state.selection);
  }

  Bench.on('lane:click', function (data) { select(data.lane.id); });
  Bench.on('state:selection', function (change) { if (!selecting) select(change.value); });

  Bench.on('slab:rendered', function (projection) {
    var id = Bench.state.selection;
    if (id === null || id === undefined) return;
    if (projection.slab.slug !== shownSlug || !laneById(projection, id)) { select(null); return; }
    render(laneById(projection, id), projection);
    markSelected(id);
    Bench.emit('selection:changed', id);
  });

  // Ticket 06: keys go through the one dispatcher (core.js Bench.keys).
  Bench.keys.register('Escape', function () {
    if (!Bench.state.selection) return false;
    select(null);
  }, { description: 'close the Detail Drawer' });

  // Ticket 06: Complexity is drawn as the lane's footer skyline (lanes.js).

  Bench.drawer = { select: select, artifactUrl: artifactUrl, renderDiffBody: renderDiffBody };
})();
