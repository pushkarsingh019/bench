/* pair.js — ticket 08: "What did this branch buy?" pair attribution.

   Two pieces, both fed by GET /api/ui/slabs/{slug}/diff?a=&b= (bench.pairs):

   1. The pair card (#pair-card, mounted on <body>): compares any two lanes.
      Which two is read from shared state only, never from Slab DOM, so any
      view that sets Bench.state.pair (the Slab's shift-click, the Drawer's
      parent links, the Lens in ticket 09) gets the card for free:
        b = Bench.state.selection (the lane being explained),
        a = Bench.state.pair      (what it is compared against).
      With no selection, b = the pair lane and a = its primary parent.
      Switching a recombination's parents is Bench.set('pair', parentId);
      swapping exchanges selection and pair. Esc or × clears `pair`.

   2. Bench.pair.drawerSection(lane, projection): the Detail Drawer's
      paired block against the primary parent (drawer.js calls it).

   Paired numbers change as Observations append, so the cache key carries
   both lanes' observation counts and Seal scope; the open card re-renders
   on every 'slab:rendered'. Agent text (claims, ids) goes in as text only. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var enc = encodeURIComponent;
  var fmt = Bench.fmtScore;

  function fmtValue(v) {   // guard values and thresholds may be booleans
    return typeof v === 'number' ? fmt(v) : v === null || v === undefined ? '—' : String(v);
  }

  var cache = {};      // key -> Promise of the /diff payload
  var shown = null;    // {a, b, slug} on the card, or null

  function nObs(lane) { return lane ? (lane.observations || []).length + ':' + lane.seal_scope : '-'; }

  function fetchPair(slug, aId, bId) {
    var b = Bench.laneById(bId);
    var aKey = aId || (b && b.parents && b.parents[0]);   // no `a`: the server uses the primary parent
    var a = aKey ? Bench.laneById(aKey) : null;
    var key = [slug, aId || '', bId, nObs(a), nObs(b)].join('\u0000');
    if (!cache[key]) {
      var url = '/api/ui/slabs/' + enc(slug) + '/diff?b=' + enc(bId) + (aId ? '&a=' + enc(aId) : '');
      cache[key] = Bench.api.get(url);
      cache[key].catch(function () { delete cache[key]; });
    }
    return cache[key];
  }

  // --- wording ----------------------------------------------------------------

  function signed(v) {
    if (v === null || v === undefined) return '—';
    return (v > 0 ? '+' : v < 0 ? '−' : '±') + fmt(Math.abs(v));
  }

  var OUTCOME_WORD = { win: 'better', loss: 'worse', tie: 'tie' };

  function outcomeText(outcome, epsilon) {
    if (!outcome) return '';
    if (outcome === 'tie') return epsilon ? 'tie (within ε ' + fmt(epsilon) + ')' : 'tie';
    return OUTCOME_WORD[outcome];
  }

  function directionText(p) {
    return (p.direction === 'min' ? 'lower is better' : 'higher is better') +
      (p.epsilon ? ' · ε ' + fmt(p.epsilon) : '');
  }

  function relationText(rel, aId) {
    if (!rel) return '';
    switch (rel.kind) {
      case 'primary_parent': return aId + ' is its primary parent';
      case 'parent': return aId + ' is a secondary parent (recombination)';
      case 'ancestor': return aId + ' is an ancestor, ' + rel.generations + ' generations up';
      case 'descendant': return aId + ' is a descendant, ' + rel.generations + ' generations down';
      case 'same': return 'the same lane';
      default: return 'no declared ancestry between them';
    }
  }

  var STATUS_TEXT = {
    no_parent: 'No parent: nothing to compare against.',
    parent_not_logged: 'The primary parent was never logged on this slab.',
    same_lane: 'A lane compared with itself.',
    cross_seal: 'Different Seals: scores, slices and guards are not compared across a Seal Seam (ancestry may cross it).',
    not_enough_shared_slices: 'Fewer than 2 shared slices: no paired statistics.'
  };

  function seal(v) { return v === null || v === undefined ? 'unsealed' : 'seal ' + v; }

  // --- shared pieces (drawer block and card) ----------------------------------

  /* "4 win · 1 tie · 1 loss of 6 shared" plus a proportional strip. */
  function wtl(paired) {
    var wrap = el('div', 'pair-wtl');
    var strip = el('span', 'pair-strip');
    [['win', paired.wins], ['tie', paired.ties], ['loss', paired.losses]].forEach(function (part) {
      if (!part[1]) return;
      var seg = el('span', 'pair-seg ' + part[0]);
      seg.style.flexGrow = String(part[1]);
      strip.appendChild(seg);
    });
    wrap.appendChild(strip);
    wrap.appendChild(el('span', 'pair-wtl-text', paired.wins + ' win · ' + paired.ties + ' tie · ' +
      paired.losses + ' loss of ' + paired.m + ' shared slice' + (paired.m === 1 ? '' : 's')));
    return wrap;
  }

  function stabilityText(paired) {
    var s = paired.stability, agg = paired.aggregate;
    var mean = 'shared-slice mean ' + signed(agg.gain) + ' (' + outcomeText(agg.outcome, null) + ')';
    if (s.status === 'ok') {
      var text = 'leave-one-slice-out: win holds ' + s.k + '/' + s.m;
      if (s.flips.length) text += ' · dropping ' + s.flips.join(', ') + ' flips it';
      return mean + ' · ' + text;
    }
    return mean + ' · leave-one-slice-out: n/a (no aggregate win to keep)';
  }

  function missingText(p) {
    var parts = [];
    if (p.slices.only_a.length) parts.push('only on ' + p.a + ': ' + p.slices.only_a.join(', '));
    if (p.slices.only_b.length) parts.push('only on ' + p.b + ': ' + p.slices.only_b.join(', '));
    return parts.length ? 'missing, not imputed — ' + parts.join(' · ') : '';
  }

  function scoreLine(p) {
    var s = p.score;
    if (s.status === 'ok') {
      return 'Δ score ' + signed(s.delta) + ' (' + outcomeText(s.outcome, p.epsilon) + ') · ' +
        fmt(s.a) + ' → ' + fmt(s.b);
    }
    if (s.status === 'a_unscored' || s.status === 'b_unscored') {
      return 'Δ score: n/a, ' + (s.status === 'a_unscored' ? p.a : p.b) + ' is unscored';
    }
    if (s.status === 'cross_seal') return 'score ' + fmt(s.a) + ' (' + seal(p.seal.a) + ') · ' + fmt(s.b) + ' (' + seal(p.seal.b) + ') — not comparable';
    return '';
  }

  function disagreement(p) {
    if (p.agrees !== false) return null;
    return el('p', 'pair-warn', 'The logged score says ' + OUTCOME_WORD[p.score.outcome] +
      ', but the mean over the ' + p.paired.m + ' shared slices says ' + OUTCOME_WORD[p.paired.aggregate.outcome] + '.');
  }

  // --- the Drawer's paired block --------------------------------------------

  function compareButton(bId, aId, label) {
    var btn = el('button', 'pair-btn', label);
    btn.type = 'button';
    btn.title = 'Open "What did this branch buy?" for ' + bId + ' vs ' + aId;
    btn.addEventListener('click', function () { compare(bId, aId); });
    return btn;
  }

  function drawerSection(lane, projection) {
    var parents = lane.parents || [];
    var primary = parents[0];
    var s = el('section', 'drawer-section pair-drawer');
    s.appendChild(el('h3', 'drawer-h', primary ? 'Paired vs primary parent ' + primary : 'Paired vs parent'));
    var box = el('div', 'pair-box');
    s.appendChild(box);
    var known = parents.filter(function (pid) { return Bench.laneById(pid); });
    var foot = el('p', 'pair-foot');
    known.forEach(function (pid, i) {
      foot.appendChild(compareButton(lane.id, pid, (known.length > 1 ? 'vs ' + pid : 'open comparison') + ' ↗'));
    });
    foot.appendChild(el('span', 'drawer-faint', (known.length ? ' · ' : '') + 'shift-click any lane to compare'));
    if (!primary) { box.appendChild(el('p', 'drawer-faint', 'No parent (root): nothing to compare against.')); s.appendChild(foot); return s; }
    box.appendChild(el('p', 'drawer-faint', 'loading…'));
    s.appendChild(foot);
    fetchPair(projection.slab.slug, null, lane.id).then(function (p) {
      box.textContent = '';
      fillCompact(box, p);
    }, function (err) {
      box.textContent = '';
      box.appendChild(el('p', 'drawer-warn', 'Could not compare: ' + err.message));
    });
    return s;
  }

  function fillCompact(box, p) {
    if (p.status !== 'ok' && p.status !== 'cross_seal') {
      box.appendChild(el('p', 'drawer-faint', STATUS_TEXT[p.status] || p.status));
      return;
    }
    if (p.status === 'cross_seal') box.appendChild(el('p', 'pair-note', STATUS_TEXT.cross_seal));
    if (Bench.axes && Bench.axes.compactConfoundNote) {
      var cnote = Bench.axes.compactConfoundNote(p);
      if (cnote) box.appendChild(cnote);
    }
    var line = scoreLine(p);
    if (line) box.appendChild(el('p', 'pair-line', line));
    if (p.paired.status === 'ok') {
      box.appendChild(wtl(p.paired));
      box.appendChild(el('p', 'pair-line', stabilityText(p.paired)));
      var warn = disagreement(p);
      if (warn) box.appendChild(warn);
    } else if (p.status === 'ok') {
      box.appendChild(el('p', 'drawer-faint', STATUS_TEXT.not_enough_shared_slices +
        ' (' + p.slices.n_shared + ' shared)'));
    }
    var miss = missingText(p);
    if (miss) box.appendChild(el('p', 'pair-missing', miss));
    if (Bench.honesty && Bench.honesty.appendCompactHonesty) Bench.honesty.appendCompactHonesty(box, p);  // ticket 13
    var pnote = Bench.probing && Bench.probing.pairCompactNote ? Bench.probing.pairCompactNote(p) : null;
    if (pnote) box.appendChild(pnote);
  }

  // --- the card ---------------------------------------------------------------

  function card() {
    var node = document.getElementById('pair-card');
    if (!node) {
      node = el('section', null);
      node.id = 'pair-card';
      node.hidden = true;
      node.setAttribute('aria-label', 'What did this branch buy?');
      document.body.appendChild(node);
    }
    return node;
  }

  /* Which two lanes the card shows, from state alone. */
  function current() {
    var pairId = Bench.state.pair, sel = Bench.state.selection;
    if (!pairId || !Bench.state.projection || !Bench.laneById(pairId)) return null;
    if (sel && sel !== pairId && Bench.laneById(sel)) return { a: pairId, b: sel };
    var parents = Bench.laneById(pairId).parents || [];
    return { a: parents[0] || null, b: pairId };
  }

  /* Show b vs a: selection = b, pair = a (both writes, then one refresh). */
  var quiet = false;
  function compare(bId, aId) {
    quiet = true;
    try {
      Bench.set('pair', aId);
      Bench.set('selection', bId);
    } finally { quiet = false; }
    refresh();
  }

  function close() {
    Bench.set('pair', null);
  }

  function section(title) {
    var s = el('section', 'pair-section');
    s.appendChild(el('h4', 'pair-h', title));
    return s;
  }

  function laneHead(p, side) {
    var facts = p.lanes[side];
    var box = el('div', 'pair-lane ' + side);
    box.appendChild(el('span', 'pair-tag', side));
    if (!facts) { box.appendChild(el('span', 'drawer-faint', 'none')); return box; }
    var id = el('button', 'pair-id', facts.id);
    id.type = 'button';
    id.title = 'open ' + facts.id + ' in the Detail Drawer';
    id.addEventListener('click', function () { Bench.set('selection', facts.id); });
    box.appendChild(id);
    box.appendChild(el('span', 'pair-meta', '#' + facts.entry_index + (facts.family ? ' · ' + facts.family : '') +
      ' · ' + (facts.score === null || facts.score === undefined ? 'unscored' : fmt(facts.score)) +
      ' · ' + seal(facts.seal_scope)));
    if (facts.claim) box.appendChild(el('div', 'pair-claim agent-voice', facts.claim));
    return box;
  }

  function parentChips(p) {
    var lane = Bench.laneById(p.b);
    var parents = (lane && lane.parents || []).filter(function (pid) { return Bench.laneById(pid); });
    if (!parents.length) return null;
    var row = el('div', 'pair-chips');
    row.appendChild(el('span', 'drawer-faint', parents.length > 1 ? 'compare with parent:' : 'compare with its parent:'));
    parents.forEach(function (pid, i) {
      var chip = el('button', 'pair-chip' + (pid === p.a ? ' active' : ''), pid + (i === 0 && parents.length > 1 ? ' (primary)' : ''));
      chip.type = 'button';
      chip.addEventListener('click', function () { compare(p.b, pid); });
      row.appendChild(chip);
    });
    return row;
  }

  function moverList(title, rows, cls) {
    var s = el('div', 'pair-movers ' + cls);
    s.appendChild(el('div', 'pair-sub', title));
    if (!rows.length) { s.appendChild(el('div', 'drawer-faint', 'none')); return s; }
    var max = Math.max.apply(null, rows.map(function (r) { return Math.abs(r.gain); })) || 1;
    rows.forEach(function (r) {
      var line = el('div', 'pair-mover');
      line.appendChild(el('span', 'pair-mover-name', r.name));
      var bar = el('span', 'pair-mover-bar');
      var fill = el('span', 'pair-mover-fill');
      fill.style.width = (100 * Math.abs(r.gain) / max).toFixed(1) + '%';
      bar.appendChild(fill);
      line.appendChild(bar);
      line.appendChild(el('span', 'pair-mover-val', signed(r.delta)));
      line.title = r.name + ': ' + fmt(r.a) + ' → ' + fmt(r.b);
      line.addEventListener('mouseenter', function () { Bench.set('hoverSlice', r.name); });
      line.addEventListener('mouseleave', function () { if (Bench.state.hoverSlice === r.name) Bench.set('hoverSlice', null); });
      s.appendChild(line);
    });
    return s;
  }

  function guardTable(p) {
    if (!p.guards.length) return null;
    var s = section('Guards');
    var table = el('table', 'drawer-table');
    var head = el('tr');
    ['guard', 'threshold', 'a', 'b', 'change'].forEach(function (h) { head.appendChild(el('th', null, h)); });
    table.appendChild(head);
    p.guards.forEach(function (g) {
      var tr = el('tr', 'pair-guard ' + (g.change || 'na'));
      tr.appendChild(el('td', null, g.name));
      tr.appendChild(el('td', null, g.op + ' ' + fmtValue(g.threshold)));
      var ca = el('td', 'gs ' + g.a.status, g.a.status), cb = el('td', 'gs ' + g.b.status, g.b.status);
      ca.title = p.a + ': ' + fmtValue(g.a.value);
      cb.title = p.b + ': ' + fmtValue(g.b.value);
      tr.appendChild(ca);
      tr.appendChild(cb);
      tr.appendChild(el('td', 'change', g.change || 'not compared'));
      table.appendChild(tr);
    });
    s.appendChild(table);
    return s;
  }

  var DIFF_TEXT = {
    old_has_no_src: 'has no --src snapshot.',
    parent_has_no_src: 'has no --src snapshot.',
    new_has_no_src: 'has no --src snapshot.',
    no_parent: 'Nothing to diff against.',
    parent_not_logged: 'The comparison lane was never logged.'
  };

  function diffSection(p) {
    var s = section('--src diff ' + (p.a || '—') + ' → ' + p.b);
    var box = el('div', 'drawer-diff-box');
    var d = p.src_diff;
    if (d.status === 'ok' && Bench.drawer && Bench.drawer.renderDiffBody) {
      Bench.drawer.renderDiffBody(box, p);
    } else {
      var who = d.status === 'new_has_no_src' ? p.b + ' ' : (d.status === 'old_has_no_src' || d.status === 'parent_has_no_src') ? p.a + ' ' : '';
      box.appendChild(el('p', 'drawer-faint', who + (DIFF_TEXT[d.status] || d.status)));
    }
    s.appendChild(box);
    return s;
  }

  function renderCard(p) {
    var root = card();
    var keep = shown && shown.a === p.a && shown.b === p.b ? root.scrollTop : 0;
    root.textContent = '';

    var head = el('header', 'pair-head');
    head.appendChild(el('span', 'pair-title', 'What did this branch buy?'));
    var tools = el('span', 'pair-tools');
    if (Bench.sense && Bench.sense.wagerToggle) tools.appendChild(Bench.sense.wagerToggle());  // ticket 18
    if (p.a) {
      var swap = el('button', 'pair-btn', '⇄ swap');
      swap.type = 'button';
      swap.title = 'Explain ' + p.a + ' against ' + p.b + ' instead';
      swap.addEventListener('click', function () { compare(p.a, p.b); });
      tools.appendChild(swap);
    }
    var x = el('button', 'drawer-close', '×');
    x.type = 'button';
    x.title = 'Close (Esc)';
    x.setAttribute('aria-label', 'Close the pair comparison');
    x.addEventListener('click', close);
    tools.appendChild(x);
    head.appendChild(tools);
    root.appendChild(head);

    var gateActive = !!(Bench.sense && Bench.sense.isWagerMode && Bench.sense.isWagerMode() && Bench.sense.wrapPairContrast);

    if (!gateActive && Bench.honesty && Bench.honesty.pairStrip) {  // ticket 13: Devil's Advocate before agent-voice claims
      var da = Bench.honesty.pairStrip(p);
      if (da) root.appendChild(da);
    }

    if (Bench.axes && Bench.axes.pairGuard) {
      var guard = Bench.axes.pairGuard(p);
      if (guard) root.appendChild(guard);
    }

    root.appendChild(laneHead(p, 'b'));
    root.appendChild(laneHead(p, 'a'));
    var rel = el('p', 'pair-rel', (p.a ? relationText(p.relation, p.a) + ' · ' : '') + directionText(p));
    root.appendChild(rel);
    var chips = parentChips(p);
    if (chips) root.appendChild(chips);

    if (p.status !== 'ok') root.appendChild(el('p', 'pair-note', STATUS_TEXT[p.status] || p.status));

    if (p.a && p.status !== 'same_lane') {
      var revealHost = gateActive ? el('div', 'pair-contrast-reveal') : root;
      if (gateActive && Bench.honesty && Bench.honesty.pairStrip) {
        var daGated = Bench.honesty.pairStrip(p);
        if (daGated) revealHost.appendChild(daGated);
      }
      var line = scoreLine(p);
      if (line) {
        var scoreEl = el('p', 'pair-score' + (p.score.outcome ? ' ' + p.score.outcome : ''), line);
        revealHost.appendChild(scoreEl);
        if (Bench.honesty && Bench.honesty.enhancePairScore) {  // ticket 13
          var nbBar = Bench.honesty.enhancePairScore(scoreEl, p);
          if (nbBar) revealHost.appendChild(nbBar);
        }
      }
      var twinCallout = Bench.probing && Bench.probing.pairTwinCallout ? Bench.probing.pairTwinCallout(p) : null;
      if (twinCallout) revealHost.appendChild(twinCallout);

      var sl = section('Slices');
      if (p.paired.status === 'ok') {
        sl.appendChild(wtl(p.paired));
        sl.appendChild(el('p', 'pair-line', stabilityText(p.paired)));
        if (Bench.honesty && Bench.honesty.appendPairHonesty) Bench.honesty.appendPairHonesty(sl, p);  // ticket 13
        var warn = disagreement(p);
        if (warn) sl.appendChild(warn);
        var movers = el('div', 'pair-movers-row');
        movers.appendChild(moverList('top gains', p.paired.top_movers.gains, 'gains'));
        movers.appendChild(moverList('top losses', p.paired.top_movers.losses, 'losses'));
        sl.appendChild(movers);
      } else if (p.paired.status === 'not_enough_shared_slices') {
        sl.appendChild(el('p', 'drawer-faint', STATUS_TEXT.not_enough_shared_slices + ' (' + p.slices.n_shared + ' shared)'));
      } else if (p.status === 'cross_seal') {
        sl.appendChild(el('p', 'drawer-faint', p.slices.n_shared + ' slice name(s) on both lanes; not compared across Seals.'));
      }
      var miss = missingText(p);
      if (miss) sl.appendChild(el('p', 'pair-missing', miss));
      var ladder = Bench.probing && Bench.probing.pairSlicesSection ? Bench.probing.pairSlicesSection(p) : null;
      if (ladder) sl.appendChild(ladder);
      revealHost.appendChild(sl);
      if (gateActive) {
        root.appendChild(Bench.sense.wrapPairContrast(p, revealHost));
      }

      var guards = guardTable(p);
      if (guards) root.appendChild(guards);
    }
    if (Bench.probes && Bench.probes.pairSection) {  // ticket 17: Interventional Probe Rung (Rung 3)
      var pSec = Bench.probes.pairSection(p);
      if (pSec) root.appendChild(pSec);
    }
    if (Bench.machine && Bench.machine.pairSection) {  // ticket 15: Notional Machine "Fade Up" rung
      var mSec = Bench.machine.pairSection(p);
      if (mSec) root.appendChild(mSec);
    }
    root.appendChild(diffSection(p));
    if (Bench.sense && Bench.sense.pairFooter) {  // ticket 18: Deep Dive ↗ handoff
      var ddFoot = Bench.sense.pairFooter(p);
      if (ddFoot) root.appendChild(ddFoot);
    }

    root.hidden = false;
    document.body.classList.add('pair-open');
    root.scrollTop = keep;
    shown = { a: p.a, b: p.b, slug: Bench.state.slug };
    var m = {};
    if (p.a) m[p.a] = 'pair-a';
    m[p.b] = 'pair-b';
    Bench.marks.set('pair-card', m);
  }

  function hideCard() {
    var root = document.getElementById('pair-card');
    if (root) { root.hidden = true; root.textContent = ''; }
    document.body.classList.remove('pair-open');
    shown = null;
    Bench.marks.clear('pair-card');
  }

  var seq = 0;
  function refresh() {
    var want = current();
    if (!want) { hideCard(); return; }
    var mine = ++seq;
    var slug = Bench.state.projection.slab.slug;
    if (!shown || shown.a !== want.a || shown.b !== want.b) {
      var root = card();
      root.hidden = false;
      document.body.classList.add('pair-open');
      if (!shown) { root.textContent = ''; root.appendChild(el('p', 'drawer-faint pair-loading', 'comparing…')); }
    }
    fetchPair(slug, want.a, want.b).then(function (p) {
      if (mine === seq) renderCard(p);
    }, function (err) {
      if (mine !== seq) return;
      var root = card();
      root.textContent = '';
      root.appendChild(el('p', 'drawer-warn', 'Could not compare: ' + err.message));
    });
  }

  Bench.on('state:pair', function () { if (!quiet) refresh(); });
  Bench.on('state:selection', function () {
    if (quiet) return;
    // Selecting the lane the card compares against makes a self-pair: drop it.
    if (Bench.state.pair && Bench.state.pair === Bench.state.selection) { close(); return; }
    if (Bench.state.pair) refresh();
  });
  Bench.on('lane:pair', function () { if (Bench.state.pair) refresh(); });
  Bench.on('slab:rendered', function (projection) {
    if (!Bench.state.pair) return;
    if (shown && shown.slug !== projection.slab.slug) { close(); return; }
    if (!Bench.laneById(Bench.state.pair)) { close(); return; }
    refresh();
  });
  Bench.on('slab:loaded', function (projection) {
    if (Bench.state.pair && shown && shown.slug !== projection.slab.slug) close();
  });

  // Newest first: this runs before the Drawer's Escape (drawer.js loads earlier).
  Bench.keys.register('Escape', function () {
    if (!Bench.state.pair) return false;
    close();
  }, { description: 'close the pair comparison' });

  Bench.pair = { drawerSection: drawerSection, compare: compare, close: close, fetch: fetchPair };
})();
