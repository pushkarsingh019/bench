/* asof.js — ticket 07: "As of this lane", the temporal scrub.

   Activate on entry k (key `t` with a lane open in the drawer, or the
   drawer's "As of this lane" button). Then:
     - every entry after k dims in place (Bench.marks 'asof': after-k), at
       both zoom levels; nothing moves (rule 6);
     - GET /api/ui/slabs/{slug}?as_of=k (the daemon's deterministic
       reconstruction: projection.slab_as_of) gives the Frontier, Spine,
       eval count, header and standing Directives exactly as they were;
       Bench.state.asOfView holds it (null in live view) for every view;
     - lanes at or before k wear their as-of standing (asof-frontier,
       asof-leader, asof-spine, asof-overturned, asof-holdout-failed;
       asof-revised when later observations moved the estimate), and the
       live standing paint is muted under body.as-of;
     - the multiplicity header and the spine line show the as-of values,
       labelled "as of #k"; a banner says what is shown and how to leave.
   Leave with `t` again or Esc (one key), or the banner's button. `[` / `]`
   step k back / forward while scrubbing.

   Live updates during a scrub keep it: on every 'slab:rendered' the after-k
   set is recomputed (new lanes dim as they land), the as-of view is
   refetched (stale answers dropped), the overrides are re-applied, and the
   banner counts the entries that arrived since k. Switching slabs leaves it. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;

  var scrub = { slug: null, token: 0 };
  var live = { header: null, spine: null, spineOverturned: false };

  function k() { return Bench.state.asOf; }
  function active() { return k() !== null && k() !== undefined; }

  function liveLanes() { return (Bench.state.projection && Bench.state.projection.lanes) || []; }

  function entryLane(entry) {
    var lanes = liveLanes();
    for (var i = 0; i < lanes.length; i++) if (lanes[i].entry_index === entry) return lanes[i];
    return null;
  }

  function asOfLane(id) {
    var v = Bench.state.asOfView;
    if (!v) return null;
    if (!v._byId) { v._byId = {}; v.lanes.forEach(function (l) { v._byId[l.id] = l; }); }
    return v._byId[id] || null;
  }

  // --- marks: dim after k, paint the as-of standing -----------------------------

  function standingClasses(lane, then) {
    var cls = [];
    if (then.frontier) cls.push('asof-frontier');
    if (then.leader) cls.push('asof-leader');
    if (then.spine) cls.push('asof-spine');
    if (then.overturned) cls.push('asof-overturned');
    if (then.holdout_failed) cls.push('asof-holdout-failed');
    if (!(then.holdout && then.holdout.n_obs) && lane.holdout && lane.holdout.n_obs) cls.push('asof-no-holdout');
    if (then.score !== lane.score || then.scored !== lane.scored) cls.push('asof-revised');
    return cls.join(' ');
  }

  function applyMarks() {
    if (!active()) { Bench.marks.clear('asof'); return; }
    var map = {};
    liveLanes().forEach(function (lane) {
      if (lane.entry_index > k()) { map[lane.id] = 'after-k'; return; }
      var then = asOfLane(lane.id);
      if (then) map[lane.id] = standingClasses(lane, then);
    });
    Bench.marks.set('asof', map);
  }

  // --- header, spine line, banner ------------------------------------------------

  /* The live header and spine line, from the live projection (the same text
     slab.js renderHeader and frontier.js write), for restoring on exit. */
  function captureLive() {
    var p = Bench.state.projection;
    if (!p) return;
    live.header = p.header.text;
    var spine = p.spine;
    if (spine) {
      live.spine = (spine.lane_ids.length ? 'spine ' + spine.lane_ids.join(' → ') : 'spine —') +
        (spine.overturned_from ? '  (overturned from ' + spine.overturned_from + ')' : '');
      live.spineOverturned = !!spine.overturned_from;
    }
  }

  function overrideHeader() {
    var mult = document.getElementById('multiplicity');
    var spine = document.getElementById('spine-line');
    var v = Bench.state.asOfView;
    if (!active() || !v) return;
    if (mult) {
      mult.textContent = 'as of #' + v.as_of + ' · ' + v.header.text;
      mult.classList.add('as-of');
      mult.title = 'The honest multiplicity header as it stood at entry #' + v.as_of + ' (live: ' + (live.header || '') + ')';
    }
    if (spine) {
      var text = v.spine.lane_ids.length ? 'spine as of #' + v.as_of + ' ' + v.spine.lane_ids.join(' → ') : 'spine as of #' + v.as_of + ' —';
      if (v.spine.overturned_from) text += '  (overturned from ' + v.spine.overturned_from + ')';
      spine.textContent = text;
      spine.classList.add('as-of');
      spine.classList.toggle('overturned', !!v.spine.overturned_from);
    }
  }

  function restoreHeader() {
    var mult = document.getElementById('multiplicity');
    var spine = document.getElementById('spine-line');
    if (mult && mult.classList.contains('as-of')) {
      mult.classList.remove('as-of');
      mult.title = 'best · evals k/N · steers · seal';
      if (live.header !== null) mult.textContent = live.header;
    }
    if (spine && spine.classList.contains('as-of')) {
      spine.classList.remove('as-of');
      if (live.spine !== null) spine.textContent = live.spine;
      spine.classList.toggle('overturned', live.spineOverturned);
    }
  }

  /* A standing Directive in one line: its own `text` (ticket 10's describe)
     when present, else type, id and targets. */
  function describeDirective(d) {
    if (d.text) return d.text;
    var t = d.targets || {};
    var targets = Array.isArray(t) ? t : [].concat(t.lanes || [], t.families || [], t.parents || []);
    return (d.type || d.kind || 'directive') + (d.id ? ' ' + d.id : '') + (targets.length ? ' · ' + targets.join(', ') : '');
  }

  function banner() {
    var node = document.getElementById('asof-banner');
    if (!node) {
      node = el('div', 'asof-banner');
      node.id = 'asof-banner';
      node.setAttribute('role', 'status');
      node.hidden = true;
      document.body.appendChild(node);
      node.addEventListener('click', function (event) {
        var b = event.target.closest('button[data-act]');
        if (!b) return;
        if (b.dataset.act === 'exit') exit();
        else if (b.dataset.act === 'prev') step(-1);
        else if (b.dataset.act === 'next') step(1);
      });
    }
    return node;
  }

  function button(act, text, title) {
    var b = el('button', 'asof-btn', text);
    b.type = 'button';
    b.dataset.act = act;
    b.title = title;
    return b;
  }

  function renderBanner() {
    var node = banner();
    if (!active()) { node.hidden = true; node.textContent = ''; return; }
    var v = Bench.state.asOfView;
    var lane = entryLane(k());
    node.textContent = '';
    var head = el('span', 'asof-tag', 'As of entry #' + k());
    node.appendChild(head);
    node.appendChild(el('span', 'asof-lane', lane ? lane.id : ''));
    if (!v) {
      node.appendChild(el('span', 'asof-faint', 'reconstructing…'));
    } else {
      var h = v.header;
      node.appendChild(el('span', 'asof-fact', 'evals ' + h.eval_count + (h.budget ? '/' + h.budget : '') +
        ' · best ' + Bench.fmtScore(h.best) + (h.best_lane ? ' (' + h.best_lane + ')' : '') +
        ' · Frontier ' + (v.frontier.lane_ids.length ? v.frontier.lane_ids.join(' → ') : '—') +
        (h.seal !== null && h.seal !== undefined ? ' · seal ' + h.seal : ' · unsealed')));
      var dirs = v.directives || [];
      var dtext = dirs.length ? dirs.map(describeDirective).join('; ') : 'none';
      var dnode = el('span', 'asof-fact', 'Directives in force: ' + dtext);
      dnode.title = 'Standing Directives as of entry #' + k() + ' (' + h.steers + ' steer' + (h.steers === 1 ? '' : 's') + ' sent by then)';
      node.appendChild(dnode);
      var later = (Bench.state.projection ? Bench.state.projection.lanes.length : 0) - k();
      if (later > 0) {
        node.appendChild(el('span', 'asof-faint', later + ' later entr' + (later === 1 ? 'y' : 'ies') + ' dimmed · still live'));
      }
    }
    var nav = el('span', 'asof-nav');
    var prev = button('prev', '◀', 'One entry earlier ([)');
    prev.disabled = k() <= 1;
    var next = button('next', '▶', 'One entry later (])');
    next.disabled = !Bench.state.projection || k() >= Bench.state.projection.lanes.length;
    nav.appendChild(prev);
    nav.appendChild(next);
    nav.appendChild(button('exit', 'Back to live · t / Esc', 'Leave the scrub and show the live Slab (t or Esc)'));
    node.appendChild(nav);
    node.hidden = false;
  }

  // --- fetching the reconstruction -------------------------------------------------

  function fetchView() {
    if (!active()) return;
    var slug = scrub.slug, at = k(), token = ++scrub.token;
    Bench.api.get('/api/ui/slabs/' + encodeURIComponent(slug) + '?as_of=' + at).then(function (v) {
      if (token !== scrub.token || !active() || k() !== at || Bench.state.slug !== slug) return;  // stale
      Bench.set('asOfView', v);
      refreshAll();
    }).catch(function (err) {
      if (token !== scrub.token) return;
      console.warn('bench: as-of reconstruction failed', err);
      var node = banner();
      node.appendChild(el('span', 'asof-warn', 'could not reconstruct: ' + err.message));
    });
  }

  function refreshAll() {
    applyMarks();
    captureLive();
    overrideHeader();
    renderBanner();
    if (Bench.state.selection && Bench.drawer) Bench.drawer.select(Bench.state.selection);
  }

  // --- enter / leave -----------------------------------------------------------------

  function enter(entry) {
    var p = Bench.state.projection;
    if (!p || !entry || entry < 1 || entry > p.lanes.length) return false;
    captureLive();
    scrub.slug = p.slab.slug;
    Bench.set('asOfView', null);
    Bench.set('asOf', entry);
    document.body.classList.add('as-of');
    applyMarks();
    renderBanner();
    fetchView();
    return true;
  }

  function exit() {
    if (!active()) return false;
    scrub.token++;
    Bench.set('asOf', null);
    Bench.set('asOfView', null);
    document.body.classList.remove('as-of');
    Bench.marks.clear('asof');
    restoreHeader();
    renderBanner();
    if (Bench.state.selection && Bench.drawer) Bench.drawer.select(Bench.state.selection);
    return true;
  }

  function step(delta) {
    if (!active()) return false;
    var p = Bench.state.projection;
    var to = Math.max(1, Math.min(p.lanes.length, k() + delta));
    if (to === k()) return true;
    Bench.set('asOfView', null);
    Bench.set('asOf', to);
    applyMarks();
    renderBanner();
    fetchView();
    return true;
  }

  function toggle(entry) {
    if (active()) return exit();
    return enter(entry);
  }

  // --- live updates -----------------------------------------------------------------

  Bench.on('slab:loaded', function (projection) {
    if (active() && projection.slab.slug !== scrub.slug) exit();
  });

  Bench.on('slab:rendered', function (projection) {
    if (!active()) return;
    if (projection.slab.slug !== scrub.slug) { exit(); return; }
    captureLive();       // renderHeader / frontier.js just wrote the live values
    applyMarks();        // new lanes after k dim as they land
    overrideHeader();
    renderBanner();
    fetchView();         // tiers and late records are live: refetch, drop stale answers
  });

  // --- the drawer button, drawer note and hover-card lines ------------------------------

  function drawerButton(lane) {
    var on = active() && k() === lane.entry_index;
    var b = el('button', 'drawer-asof' + (on ? ' on' : ''), on ? 'Back to live' : 'As of this lane');
    b.type = 'button';
    b.title = on ? 'Leave the scrub (t or Esc)'
      : 'Show the Slab as it stood at entry #' + lane.entry_index + ': dim later entries, rebuild Frontier, Spine and Directives (t)';
    b.addEventListener('click', function () {
      if (on) exit();
      else { if (active()) exit(); enter(lane.entry_index); }
    });
    return b;
  }

  function thenText(lane, then) {
    var parts = ['as of #' + k() + ': ' + (then.scored ? 'score ' + Bench.fmtScore(then.score) : 'unscored')];
    if (then.leader) parts.push('Frontier leader');
    else if (then.frontier) parts.push('on the Frontier');
    if (then.spine) parts.push('on the Spine');
    if (then.overturned) parts.push('overturned');
    if (then.score !== lane.score) parts.push('live ' + (lane.scored ? Bench.fmtScore(lane.score) : 'unscored'));
    return parts.join(' · ');
  }

  /* The lane as the drawer should show it: as of entry k during a scrub
     (when it existed then and the reconstruction has arrived), else live. */
  function laneAt(lane) {
    if (!active() || lane.entry_index > k()) return lane;
    return asOfLane(lane.id) || lane;
  }

  function drawerNote(lane) {
    if (!active()) return null;
    if (lane.entry_index > k()) {
      return el('p', 'drawer-asof-note after', 'Entry #' + lane.entry_index + ' had not been logged as of #' + k() + '.');
    }
    var then = asOfLane(lane.id);
    if (!then) return el('p', 'drawer-asof-note', 'as of #' + k() + ': reconstructing…');
    return el('p', 'drawer-asof-note', thenText(lane, then));
  }

  function hoverLines(card, lane) {
    if (!active()) return;
    if (lane.entry_index > k()) {
      card.appendChild(el('div', 'hc-line hc-asof after', 'after #' + k() + ': not yet logged then'));
      return;
    }
    var then = asOfLane(lane.id);
    if (then) card.appendChild(el('div', 'hc-line hc-asof', thenText(lane, then)));
  }

  // --- keys -------------------------------------------------------------------------

  Bench.keys.register('t', function () {
    if (active()) { exit(); return; }
    var id = Bench.state.selection;
    var lane = id ? Bench.laneById(id) : null;
    if (!lane) return false;
    enter(lane.entry_index);
  }, { description: 'As of this lane: scrub to the open lane (t again to leave)' });

  Bench.keys.register('Escape', function () {
    if (!active()) return false;
    exit();
  }, { description: 'leave "As of this lane"' });

  Bench.keys.register('[', function () { if (!active()) return false; step(-1); },
    { description: 'As of: one entry earlier' });
  Bench.keys.register(']', function () { if (!active()) return false; step(1); },
    { description: 'As of: one entry later' });

  Bench.asOf = {
    enter: enter, exit: exit, toggle: toggle, step: step, active: active,
    drawerButton: drawerButton, drawerNote: drawerNote, hoverLines: hoverLines, laneAt: laneAt
  };
})();
