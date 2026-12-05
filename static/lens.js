/* lens.js — ticket 09: the 2D Lens, the Slab's one coordinated second view.

   `Tab` (or the Slab | Lens switch in the masthead) flips Bench.state.view
   between 'slab' and 'lens'. Switching only shows and hides: the Slab stays
   built (and keeps taking live updates) while the Lens is up, and selection,
   pair, hover, "As of this lane" and drafted directives are shared state
   that neither view owns. Shift+Tab keeps the browser's focus move.

   Everything the Lens draws comes from GET /api/ui/slabs/{slug}/lens
   (bench.pareto, pure and tested): the axis fields, default axes and
   directions, every point's value, the fixed scales, eligibility and the
   Pareto trace. This file only places it on an SVG plot. With
   Bench.state.asOf = k (ticket 07) it asks for `as_of=k`: standing and the
   trace are as of entry k, points after k are dimmed, nothing moves.

   Gestures are the Slab's own (slab.js): click a point -> 'lane:click'
   (the drawer selects it); shift-click -> Bench.set('pair', ...) and
   'lane:pair' (ticket 08's card); hover -> the same lane hover card
   (Bench.hover.showLane). Keys that act on the selection (ticket 10's
   drafting) therefore work here unchanged. Lane marks (Bench.marks: Cut
   reach, drafts, verdicts, as-of dimming, pair card) land on the points
   with the same class names the Slab's lanes get.

   Fixed axes: a scale changes only when the field's range grows (a value
   lands outside it), when the axis is changed, or when the window resizes.
   The plot's width never depends on the drawer: on wide screens the Lens
   keeps a side column where the drawer opens, so selecting moves nothing.

   Per-viewer convenience: the chosen axes/directions per slab are kept in
   localStorage (`bench.lens.<slug>`); the server's defaults apply otherwise. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var SVG = 'http://www.w3.org/2000/svg';
  var enc = encodeURIComponent;
  var M = { left: 62, right: 18, top: 14, bottom: 46 };
  var PICK_RADIUS = 12;
  var INSET = 8;             // points sit this far inside the frame, never on its edge

  var ui = null;           // built DOM pieces
  var data = null;         // the last Lens payload drawn
  var dataKey = null;      // slug + query of `data`
  var seq = 0;             // newest request wins
  var nodes = {};          // lane id -> circle
  var geom = null;         // {sx, sy, w, h} of the drawn plot
  var hovered = null;      // lane id under the pointer
  var stale = true;        // Lens data needs a fetch next time it shows
  var slabScroll = { left: 0, y: 0 };

  // --- small helpers ----------------------------------------------------------

  function svgEl(tag, attrs, cls) {
    var n = document.createElementNS(SVG, tag);
    if (cls) n.setAttribute('class', cls);
    Object.keys(attrs || {}).forEach(function (k) { n.setAttribute(k, attrs[k]); });
    return n;
  }

  function prefsKey(slug) { return 'bench.lens.' + slug; }

  function loadPrefs(slug) {
    try { return JSON.parse(localStorage.getItem(prefsKey(slug)) || '{}') || {}; } catch (e) { return {}; }
  }

  function savePrefs(slug, prefs) {
    try { localStorage.setItem(prefsKey(slug), JSON.stringify(prefs)); } catch (e) {}
  }

  function fieldOf(key) {
    if (!data) return null;
    for (var i = 0; i < data.fields.length; i++) if (data.fields[i].key === key) return data.fields[i];
    return null;
  }

  function sliceOf(key) { return key && key.indexOf('slice:') === 0 ? key.slice(6) : null; }

  // --- the masthead switch and the view flip -----------------------------------

  function buildSwitch() {
    var wrap = el('span', 'view-switch');
    wrap.setAttribute('role', 'group');
    wrap.setAttribute('aria-label', 'View');
    [['slab', 'slab'], ['lens', 'lens']].forEach(function (v) {
      var b = el('button', 'view-btn', v[1]);
      b.type = 'button';
      b.dataset.view = v[0];
      b.title = 'Switch view (Tab)';
      b.addEventListener('click', function () { setView(v[0]); b.blur(); });
      wrap.appendChild(b);
    });
    var host = document.getElementById('hud-views');
    if (host) host.appendChild(wrap);
    return wrap;
  }

  function setView(view) {
    if (view !== 'slab' && view !== 'lens') return;
    Bench.set('view', view);
  }

  function applyView(view) {
    build();
    document.body.dataset.view = view;
    Array.prototype.forEach.call(ui.toggle.querySelectorAll('.view-btn'), function (b) {
      b.setAttribute('aria-pressed', String(b.dataset.view === view));
    });
    if (view === 'lens') {
      ui.root.hidden = false;
      if (Bench.hover) Bench.hover.hide();
      refresh();
      draw();
    } else {
      ui.root.hidden = true;
      if (Bench.hover) Bench.hover.hide();
      requestAnimationFrame(function () { if (Bench.arcs) Bench.arcs.draw(); });
    }
  }

  // --- the Lens DOM ---------------------------------------------------------------

  function build() {
    if (ui) return ui;
    var root = document.getElementById('lens');
    if (root.parentNode !== document.body) document.body.appendChild(root);
    root.setAttribute('aria-label', '2D Lens');
    root.textContent = '';

    var main = el('div', 'lens-main');
    var bar = el('div', 'lens-bar');
    var pickX = picker('x'), pickY = picker('y');
    bar.appendChild(pickY.wrap);
    bar.appendChild(el('span', 'lens-vs', 'against'));
    bar.appendChild(pickX.wrap);
    var note = el('span', 'lens-note');
    bar.appendChild(note);
    main.appendChild(bar);

    var plot = el('div', 'lens-plot');
    var svg = svgEl('svg', { role: 'img' }, 'lens-svg');
    var gGrid = svgEl('g', {}, 'lens-grid');
    var gTrace = svgEl('g', {}, 'lens-trace-layer');
    var gPoints = svgEl('g', {}, 'lens-points');
    var gRings = svgEl('g', {}, 'lens-rings');
    var gAxes = svgEl('g', {}, 'lens-axes');
    [gGrid, gTrace, gPoints, gRings, gAxes].forEach(function (g) { svg.appendChild(g); });
    plot.appendChild(svg);
    var empty = el('p', 'lens-empty hint');
    empty.hidden = true;
    plot.appendChild(empty);
    main.appendChild(plot);

    var side = el('aside', 'lens-side');
    root.appendChild(main);
    root.appendChild(side);

    ui = { root: root, main: main, bar: bar, x: pickX, y: pickY, note: note, plot: plot, svg: svg,
           gGrid: gGrid, gTrace: gTrace, gPoints: gPoints, gRings: gRings, gAxes: gAxes,
           empty: empty, side: side, toggle: buildSwitch() };
    wire();
    return ui;
  }

  function picker(axis) {
    var wrap = el('span', 'lens-pick lens-pick-' + axis);
    wrap.appendChild(el('span', 'lens-pick-label', axis === 'x' ? 'X' : 'Y'));
    var select = el('select', 'lens-select');
    select.setAttribute('aria-label', (axis === 'x' ? 'X' : 'Y') + ' axis field');
    var dir = el('button', 'lens-dir');
    dir.type = 'button';
    wrap.appendChild(select);
    wrap.appendChild(dir);
    select.addEventListener('change', function () {
      choose(axis, { key: select.value });
      select.blur();   // keys (Tab, x, t, Esc) are ignored while a <select> has focus
    });
    dir.addEventListener('click', function () {
      var a = data && data[axis];
      if (!a) return;
      choose(axis, { dir: a.direction === 'max' ? 'min' : 'max' });
      dir.blur();
    });
    return { wrap: wrap, select: select, dir: dir };
  }

  function choose(axis, change) {
    var slug = Bench.state.slug;
    if (!slug) return;
    var prefs = loadPrefs(slug);
    if (change.key !== undefined) {
      prefs[axis] = change.key;
      delete prefs[axis + 'dir'];   // a new field starts in its own default direction
    }
    if (change.dir !== undefined) {
      var a = data && data[axis];
      if (a && change.dir === a.default_direction) delete prefs[axis + 'dir'];
      else prefs[axis + 'dir'] = change.dir;
    }
    savePrefs(slug, prefs);
    refresh();
  }

  function fillPicker(p, axis) {
    var a = data[axis];
    var select = p.select;
    select.textContent = '';
    var groups = { score: 'Score & complexity', complexity: 'Score & complexity', derived: 'Score & complexity',
                   guard: 'Guards', slice: 'Slices' };
    var made = {};
    data.fields.forEach(function (f) {
      var name = groups[f.kind] || 'Other';
      if (!made[name]) { made[name] = el('optgroup'); made[name].label = name; select.appendChild(made[name]); }
      var o = el('option', null, f.label + '  (' + f.count + ')');
      o.value = f.key;
      made[name].appendChild(o);
    });
    if (!a) {
      var none = el('option', null, '—');
      none.value = '';
      select.insertBefore(none, select.firstChild);
      select.value = '';
      p.dir.hidden = true;
      return;
    }
    select.value = a.key;
    p.dir.hidden = false;
    var arrow = axis === 'x' ? (a.direction === 'max' ? 'better →' : '← better')
      : (a.direction === 'max' ? '↑ better' : '↓ better');
    p.dir.textContent = a.direction + '  ' + arrow;
    p.dir.title = 'Flip which way is better on ' + a.label + ' (default ' + a.default_direction + ')';
    p.dir.classList.toggle('flipped', a.direction !== a.default_direction);
  }

  // --- fetching ------------------------------------------------------------------

  function query() {
    var slug = Bench.state.slug;
    var prefs = loadPrefs(slug);
    var q = [];
    ['x', 'y', 'xdir', 'ydir'].forEach(function (k) { if (prefs[k]) q.push(k + '=' + enc(prefs[k])); });
    var k = Bench.state.asOf;
    if (k !== null && k !== undefined) q.push('as_of=' + enc(k));
    return q.join('&');
  }

  function refresh() {
    var slug = Bench.state.slug;
    if (!slug || Bench.state.view !== 'lens') { stale = true; return; }
    stale = false;
    var q = query();
    var key = slug + '?' + q;
    var mine = ++seq;
    Bench.api.get('/api/ui/slabs/' + enc(slug) + '/lens' + (q ? '?' + q : '')).then(function (payload) {
      if (mine !== seq || Bench.state.slug !== slug) return;   // a newer request or another slab
      if (dropUnknownPrefs(slug, payload)) { refresh(); return; }
      var sameAxes = data && dataKey === key;
      data = payload;
      dataKey = key;
      draw(sameAxes);
    }).catch(function (err) {
      if (mine !== seq) return;
      console.warn('bench: lens fetch failed', err);
      if (/not a Lens field|must be/.test(err.message)) { savePrefs(slug, {}); refresh(); }
    });
  }

  /* A saved axis this slab no longer offers falls back to the default. */
  function dropUnknownPrefs(slug, payload) {
    var prefs = loadPrefs(slug), changed = false;
    var keys = payload.fields.map(function (f) { return f.key; });
    ['x', 'y'].forEach(function (a) {
      if (prefs[a] && keys.indexOf(prefs[a]) < 0) { delete prefs[a]; delete prefs[a + 'dir']; changed = true; }
    });
    if (changed) savePrefs(slug, prefs);
    return changed;
  }

  // --- drawing --------------------------------------------------------------------

  /* Ticks at round steps (1, 2 or 5 times a power of ten), at most ~8. */
  function tickStep(domain) {
    var raw = (domain.hi - domain.lo) / 8;
    var p = Math.pow(10, Math.floor(Math.log10(raw)));
    var m = [1, 2, 5, 10].filter(function (k) { return k * p >= raw - 1e-12; })[0];
    return m * p;
  }

  function ticks(domain) {
    var t = tickStep(domain), out = [];
    for (var v = Math.ceil(domain.lo / t - 1e-9) * t; v <= domain.hi + t * 1e-9; v += t) out.push(Math.abs(v) < t * 1e-9 ? 0 : v);
    return out;
  }

  function tickText(v, domain) {
    var t = tickStep(domain);
    var digits = Math.max(0, -Math.floor(Math.log10(t) + 1e-9));
    return v === 0 ? '0' : v.toFixed(Math.min(digits, 6));
  }

  function size() {
    var w = Math.max(320, ui.plot.clientWidth);
    var h = Math.round(Math.max(320, Math.min(620, window.innerHeight - 190)));
    return { w: w, h: h };
  }

  function scales(s) {
    var dx = data.x.domain, dy = data.y.domain;
    var x0 = M.left + INSET, x1 = s.w - M.right - INSET, y0 = s.h - M.bottom - INSET, y1 = M.top + INSET;
    return {
      sx: function (v) { return x0 + (v - dx.lo) / (dx.hi - dx.lo) * (x1 - x0); },
      sy: function (v) { return y0 + (v - dy.lo) / (dy.hi - dy.lo) * (y1 - y0); },
      w: s.w, h: s.h, x0: x0, x1: x1, y0: y0, y1: y1
    };
  }

  function draw(inPlace) {
    if (!ui || !data || Bench.state.view !== 'lens') return;
    fillPicker(ui.x, 'x');
    fillPicker(ui.y, 'y');
    renderNote();
    renderSide();
    var can = data.x && data.y && data.x.domain && data.y.domain;
    ui.svg.style.display = can ? '' : 'none';
    ui.empty.hidden = !!can;
    if (!can) {
      ui.empty.textContent = !data.x ? 'Nothing to plot against the primary score yet: ' +
        data['default'].reason + '. Log --complexity or --src, a numeric --guard, or --slice values.'
        : 'No lane has a value on both axes yet.';
      clearPoints();
      return;
    }
    var s = size();
    var next = scales(s);
    var moved = !geom || geom.w !== next.w || geom.h !== next.h || geom.key !== domainKey();
    geom = next;
    geom.key = domainKey();
    ui.svg.setAttribute('width', s.w);
    ui.svg.setAttribute('height', s.h);
    ui.svg.setAttribute('viewBox', '0 0 ' + s.w + ' ' + s.h);
    ui.svg.setAttribute('aria-label', data.y.label + ' against ' + data.x.label + ', ' + data.points.length + ' lanes');
    if (moved || !inPlace) renderAxes();
    renderTrace();
    renderPoints(inPlace && !moved);
    renderRings();
    reflectSlice();
  }

  function domainKey() {
    return [data.x.key, data.y.key, data.x.domain.lo, data.x.domain.hi, data.y.domain.lo, data.y.domain.hi].join('|');
  }

  function renderAxes() {
    var g = geom, dx = data.x.domain, dy = data.y.domain;
    ui.gGrid.textContent = '';
    ui.gAxes.textContent = '';
    ui.gGrid.appendChild(svgEl('rect', { x: M.left, y: M.top, width: g.w - M.left - M.right, height: g.h - M.top - M.bottom },
      'lens-frame'));
    ticks(dx).forEach(function (v) {
      var x = g.sx(v);
      ui.gGrid.appendChild(svgEl('line', { x1: x, x2: x, y1: M.top, y2: g.h - M.bottom }, 'lens-gridline' + (v === 0 ? ' zero' : '')));
      var t = svgEl('text', { x: x, y: g.h - M.bottom + 15, 'text-anchor': 'middle' }, 'lens-tick');
      t.textContent = tickText(v, dx);
      ui.gAxes.appendChild(t);
    });
    ticks(dy).forEach(function (v) {
      var y = g.sy(v);
      ui.gGrid.appendChild(svgEl('line', { x1: M.left, x2: g.w - M.right, y1: y, y2: y }, 'lens-gridline' + (v === 0 ? ' zero' : '')));
      var t = svgEl('text', { x: M.left - 6, y: y + 3.5, 'text-anchor': 'end' }, 'lens-tick');
      t.textContent = tickText(v, dy);
      ui.gAxes.appendChild(t);
    });
    var xt = svgEl('text', { x: (g.x0 + g.x1) / 2, y: g.h - 8, 'text-anchor': 'middle' }, 'lens-axis-title');
    xt.textContent = axisTitle(data.x, 'x');
    xt.dataset.axis = 'x';
    var yt = svgEl('text', { x: 14, y: (g.y0 + g.y1) / 2, 'text-anchor': 'middle',
                             transform: 'rotate(-90 14 ' + (g.y0 + g.y1) / 2 + ')' }, 'lens-axis-title');
    yt.textContent = axisTitle(data.y, 'y');
    yt.dataset.axis = 'y';
    ui.gAxes.appendChild(xt);
    ui.gAxes.appendChild(yt);
  }

  function axisTitle(a, axis) {
    var better = axis === 'x' ? (a.direction === 'max' ? '  (better →)' : '  (← better)')
      : (a.direction === 'max' ? '  (better ↑)' : '  (better ↓)');
    return a.label + better;
  }

  function renderTrace() {
    ui.gTrace.textContent = '';
    var trace = (data.pareto && data.pareto.trace) || [];
    if (trace.length < 2) return;
    var d = trace.map(function (v, i) { return (i ? 'L' : 'M') + geom.sx(v[0]).toFixed(1) + ',' + geom.sy(v[1]).toFixed(1); }).join(' ');
    ui.gTrace.appendChild(svgEl('path', { d: d }, 'lens-trace'));
  }

  function pointClasses(p) {
    var c = ['lens-point'];
    if (p.pareto) c.push('pareto');
    if (p.leader) c.push('leader');
    if (p.violation) c.push('violation');
    if (p.holdout_failed) c.push('holdout-failed');
    if (p.overturned) c.push('overturned');
    if (p.other_seal) c.push('other-seal');
    else if (!p.eligible) c.push('ineligible');
    if (p.after) c.push('after-k');
    // Ticket 10's verdict, with the class names lanes.js gives Slab lanes.
    if (p.verdict === 'violated') c.push('violated');
    if (p.verdict === 'unverifiable') c.push('unverifiable');
    return c.join(' ');
  }

  function layer(p) { return p.pareto ? 3 : p.violation ? 2 : p.eligible ? 1 : 0; }

  function renderPoints(inPlace) {
    var keep = {};
    var ordered = data.points.slice().sort(function (a, b) { return layer(a) - layer(b) || a.entry_index - b.entry_index; });
    ordered.forEach(function (p) {
      var n = nodes[p.id];
      var fresh = !n;
      if (fresh) {
        n = svgEl('circle', {});
        n.dataset.laneId = p.id;
        nodes[p.id] = n;
      }
      n.setAttribute('cx', geom.sx(p.x).toFixed(2));
      n.setAttribute('cy', geom.sy(p.y).toFixed(2));
      n.setAttribute('r', p.pareto ? 4.2 : 3.2);
      n.setAttribute('class', pointClasses(p) + (fresh && inPlace ? ' fresh' : ''));
      n._benchMarks = [];
      Bench.marks.applyLane(n, p.id);
      ui.gPoints.appendChild(n);   // re-appending keeps the layer order; positions are untouched
      keep[p.id] = true;
    });
    Object.keys(nodes).forEach(function (id) {
      if (!keep[id]) { nodes[id].remove(); delete nodes[id]; }
    });
  }

  function clearPoints() {
    Object.keys(nodes).forEach(function (id) { nodes[id].remove(); });
    nodes = {};
    ui.gTrace.textContent = '';
    ui.gRings.textContent = '';
  }

  function pointById(id) {
    if (!data || id === null || id === undefined) return null;
    for (var i = 0; i < data.points.length; i++) if (data.points[i].id === id) return data.points[i];
    return null;
  }

  /* Selection, pair and hover are drawn as rings above every point. */
  function renderRings() {
    if (!ui || !geom || !data) return;
    ui.gRings.textContent = '';
    data.points.forEach(function (p) {
      if (p.leader) ui.gRings.appendChild(svgEl('circle', { cx: geom.sx(p.x), cy: geom.sy(p.y), r: 6.5 }, 'lens-ring leader'));
    });
    [['pair', Bench.state.pair], ['selected', Bench.state.selection], ['hovered', hovered]].forEach(function (r) {
      var p = pointById(r[1]);
      if (!p) return;
      ui.gRings.appendChild(svgEl('circle', { cx: geom.sx(p.x), cy: geom.sy(p.y), r: r[0] === 'hovered' ? 7 : 8.5 },
        'lens-ring ' + r[0]));
    });
    Object.keys(nodes).forEach(function (id) {
      nodes[id].classList.toggle('selected', id === Bench.state.selection);
      nodes[id].classList.toggle('pair', id === Bench.state.pair);
    });
  }

  function renderNote() {
    var ns = data.not_shown, parts = [];
    parts.push(data.points.length + ' of ' + ns.total + ' lanes');
    if (ns.count && data.x && data.y) {
      var why = [];
      if (data.x && ns.missing_x) why.push(ns.missing_x + ' without ' + data.x.label);
      if (data.y && ns.missing_y) why.push(ns.missing_y + ' without ' + data.y.label);
      parts.push(ns.count + ' not shown (' + why.join(', ') + ')');
    }
    ui.note.textContent = parts.join(' · ');
    ui.note.title = 'A lane with no value on an axis is not drawn (never as zero).';
  }

  function legendItem(cls, text, count) {
    var row = el('div', 'lens-legend-row');
    var sw = svgEl('svg', { width: 18, height: 12 }, 'lens-swatch');
    if (cls === 'trace') sw.appendChild(svgEl('path', { d: 'M1,10 L7,10 L7,3 L17,3' }, 'lens-trace'));
    else sw.appendChild(svgEl('circle', { cx: 9, cy: 6, r: cls.indexOf('ring') >= 0 ? 5 : 3.4 }, cls));
    row.appendChild(sw);
    row.appendChild(el('span', null, text + (count !== undefined ? ' · ' + count : '')));
    return row;
  }

  function renderSide() {
    var side = ui.side;
    side.textContent = '';
    side.appendChild(el('h3', 'lens-side-h', 'Pareto frontier'));
    var pr = data.pareto;
    if (!pr) {
      side.appendChild(el('p', 'lens-hint', 'Pick two axes to trace the frontier. Tab: back to the Slab.'));
      return;
    }
    var count = function (f) { return data.points.filter(f).length; };
    side.appendChild(legendItem('trace', 'trace over eligible lanes of the active Seal'));
    side.appendChild(legendItem('lens-point pareto', 'on the Pareto frontier', pr ? pr.lane_ids.length : 0));
    side.appendChild(legendItem('lens-point', 'eligible', count(function (p) { return p.eligible && !p.pareto; })));
    side.appendChild(legendItem('lens-point violation', 'guard fail / violation', count(function (p) { return p.violation; })));
    side.appendChild(legendItem('lens-point ineligible', 'not eligible yet (unscored, guard missing)',
      count(function (p) { return !p.eligible && !p.violation && !p.other_seal && !p.after; })));
    var other = count(function (p) { return p.other_seal; });
    if (other) side.appendChild(legendItem('lens-point other-seal', 'other Seal (never compared)', other));
    side.appendChild(legendItem('lens-point leader ring', 'Frontier leader'));
    if (pr && pr.lane_ids.length && data.x && data.y) {
      var list = el('ol', 'lens-front');
      pr.lane_ids.forEach(function (id) {
        var p = pointById(id);
        var li = el('li', 'lens-front-row');
        var b = el('button', 'lens-front-id', id);
        b.type = 'button';
        b.dataset.laneId = id;
        b.title = 'Open ' + id + ' (shift-click: compare)';
        li.appendChild(b);
        if (p) li.appendChild(el('span', 'lens-front-val', Bench.fmtScore(p.x) + ' · ' + Bench.fmtScore(p.y)));
        list.appendChild(li);
      });
      side.appendChild(el('div', 'lens-front-h', 'Frontier lanes, by ' + data.x.label + ' (x · y)'));
      side.appendChild(list);
    }
    var notes = el('div', 'lens-side-notes');
    if (data.as_of !== null && data.as_of !== undefined) {
      notes.appendChild(el('p', 'lens-asof', 'As of entry ' + data.as_of + ': eligibility and the trace as they stood then; ' +
        count(function (p) { return p.after; }) + ' later lanes dimmed.'));
    }
    if (pr && pr.excluded && Object.keys(pr.excluded).length) {
      notes.appendChild(el('p', null, 'Left out of the frontier: ' + Object.keys(pr.excluded).map(function (r) {
        return pr.excluded[r] + ' ' + r.replace(/_/g, ' ');
      }).join(', ') + '.'));
    }
    [data.x, data.y].forEach(function (a) {
      if (a && a.sources && a.sources.logged && a.sources.derived) {
        notes.appendChild(el('p', 'lens-warn', 'Complexity mixes ' + a.sources.logged + ' logged values with ' +
          a.sources.derived + ' derived zlib byte counts: different units on one axis.'));
      }
    });
    if (data.x && data.y && data.x.default_direction && (data.x.direction !== data.x.default_direction ||
        data.y.direction !== data.y.default_direction)) {
      notes.appendChild(el('p', null, 'A direction is flipped from its default.'));
    }
    notes.appendChild(el('p', 'lens-hint', 'Tab: back to the Slab · click: open · shift-click: compare · ' +
      'scales only widen when a value lands outside them.'));
    side.appendChild(notes);
  }

  /* Slice hover: the axis showing the hovered slice lights up. */
  function reflectSlice() {
    if (!ui) return;
    var s = Bench.state.hoverSlice;
    ['x', 'y'].forEach(function (axis) {
      var hot = !!(s && data && data[axis] && sliceOf(data[axis].key) === s);
      ui[axis].wrap.classList.toggle('hot', hot);
      var t = ui.gAxes.querySelector('.lens-axis-title[data-axis="' + axis + '"]');
      if (t) t.classList.toggle('hot', hot);
    });
  }

  // --- input ----------------------------------------------------------------------

  function nearest(event) {
    if (!geom || !data) return null;
    var box = ui.svg.getBoundingClientRect();
    var mx = event.clientX - box.left, my = event.clientY - box.top;
    var best = null, bestD = PICK_RADIUS * PICK_RADIUS;
    data.points.forEach(function (p) {
      var dx = geom.sx(p.x) - mx, dy = geom.sy(p.y) - my, d = dx * dx + dy * dy;
      if (d <= bestD) { best = p; bestD = d; }
    });
    return best;
  }

  function hoverSliceFor() {
    var s = Bench.state.hoverSlice;
    if (s) return s;
    return (data && data.y && sliceOf(data.y.key)) || (data && data.x && sliceOf(data.x.key)) || null;
  }

  function wire() {
    ui.svg.addEventListener('mousemove', function (event) {
      var p = nearest(event);
      var id = p ? p.id : null;
      if (id !== hovered) { hovered = id; renderRings(); }
      ui.svg.style.cursor = p ? 'pointer' : '';
      var lane = p && Bench.laneById(p.id);
      if (lane && Bench.hover && Bench.hover.showLane) Bench.hover.showLane(lane, hoverSliceFor(), event);
      else if (Bench.hover) Bench.hover.hide();
    });
    ui.svg.addEventListener('mouseleave', function () {
      hovered = null;
      renderRings();
      if (Bench.hover) Bench.hover.hide();
    });
    // The same gestures as a lane on the Slab (slab.js).
    function gesture(lane, event) {
      if (!lane) return;
      if (event.shiftKey) {
        var first = Bench.state.selection;
        Bench.set('pair', lane.id === first ? null : lane.id);
        Bench.emit('lane:pair', { lane: lane, event: event, first: first });
      } else {
        Bench.emit('lane:click', { lane: lane, event: event });
      }
    }
    ui.svg.addEventListener('click', function (event) {
      var p = nearest(event);
      gesture(p && Bench.laneById(p.id), event);
    });
    ui.side.addEventListener('click', function (event) {
      var b = event.target.closest && event.target.closest('.lens-front-id');
      if (!b) return;
      gesture(Bench.laneById(b.dataset.laneId), event);
      b.blur();
    });
    // Hovering a slice axis title is a slice hover, like a Band on the Slab.
    ui.gAxes.addEventListener('mouseover', function (event) {
      var t = event.target.closest && event.target.closest('.lens-axis-title');
      var s = t && data && data[t.dataset.axis] && sliceOf(data[t.dataset.axis].key);
      if (s && Bench.hover) Bench.hover.setSlice(s);
    });
    ui.gAxes.addEventListener('mouseout', function (event) {
      var t = event.target.closest && event.target.closest('.lens-axis-title');
      if (t && Bench.state.hoverSlice) Bench.set('hoverSlice', null);
    });
    if (typeof ResizeObserver !== 'undefined') {
      var lastW = 0;
      new ResizeObserver(function () {
        var w = ui.plot.clientWidth;
        if (w && w !== lastW) { lastW = w; draw(); }
      }).observe(ui.plot);
    }
    window.addEventListener('resize', function () { draw(); });
  }

  // --- shared state ---------------------------------------------------------------

  Bench.keys.register('Tab', function (event) {
    if (event.shiftKey || !Bench.state.slug) return false;   // keep the browser's focus move
    setView(Bench.state.view === 'lens' ? 'slab' : 'lens');
  }, { description: 'switch between the Slab and the 2D Lens' });

  Bench.on('state:view', function (change) { applyView(change.value, change.old); });
  Bench.on('slab:loaded', function (projection) {
    build();
    if (projection.slab.slug !== (data && dataKey && dataKey.split('?')[0])) {
      // Another slab: start from its own axes.
      data = null; dataKey = null; geom = null;
      clearPoints();
      slabScroll = { left: 0, y: 0 };   // the old slab's scroll means nothing on this one
    }
    if (Bench.state.view === 'lens') refresh(); else stale = true;
  });
  Bench.on('state:asOf', function () { refresh(); });
  Bench.on('state:asOfView', function () {
    // The Lens asks the daemon for its own as-of standing (as_of=k); refetch only if it is behind.
    if (!data || data.as_of !== (Bench.state.asOf === undefined ? null : Bench.state.asOf)) refresh();
  });
  Bench.on('state:selection', renderRings);
  Bench.on('state:pair', renderRings);
  Bench.on('state:hoverSlice', reflectSlice);
  Bench.on('marks:changed', function () {
    Object.keys(nodes).forEach(function (id) { Bench.marks.applyLane(nodes[id], id); });
  });

  function init() {
    build();
    applyView(Bench.state.view || 'slab', null);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();

  Bench.lens = { setView: setView, refresh: refresh, data: function () { return data; } };
})();
