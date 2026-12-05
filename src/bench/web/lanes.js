/* lanes.js — ticket 06: one Lane at detail zoom, as a narrow vertical strip.

   Inside the strip, height encodes score on its Seal's shared scale
   (geometry.scaleFor):
     .band[data-slice]   one horizontal Band per Slice, at the slice's value
     .lane-whisker       min..max of the score when n_obs > 1
     .lane-tick          the active score estimate (recheck-aware)
     .lane-holdout       holdout score (amber when it failed a guard)
     .missing-gutter     one hollow notch per Slice its Seal's other lanes
                         report but this lane does not (never drawn as zero);
                         .missing-mark shows when that Slice is hovered
     .lane-foot          guard pips, then a complexity skyline bar (only when
                         logged or derived complexity exists)
   Unscored lanes keep their slot and draw a hollow marker.

   Bench.buildLane(lane, ctx) -> element. ctx = {projection, layout, scale,
   sliceNames (this lane's Seal's slices), complexityMax}. Marks
   (Bench.marks) and Bench.laneDecorators are applied here, so they survive
   every rebuild. Claims are never drawn in the strip; hover.js shows them as
   text in the hover card. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var G = Bench.geometry;

  function num(v) { return typeof v === 'number' && isFinite(v); }

  function px(node, top, height) {
    node.style.top = top.toFixed(1) + 'px';
    if (height !== undefined) node.style.height = Math.max(1, height).toFixed(1) + 'px';
    return node;
  }

  function bands(card, lane, ctx) {
    var slices = lane.slices || {};
    Object.keys(slices).sort().forEach(function (name) {
      var v = slices[name];
      if (!num(v)) return;
      var band = el('div', 'band');
      band.dataset.slice = name;
      px(band, ctx.scale.y(v) - 3, 6);
      card.appendChild(band);
    });
    var missing = (ctx.sliceNames || []).filter(function (name) { return !num(slices[name]); });
    if (missing.length) {
      card.dataset.missing = missing.join(' ');
      var gutter = el('div', 'missing-gutter');
      gutter.title = 'missing slices (not reported, not zero): ' + missing.join(', ');
      missing.slice(0, 6).forEach(function () { gutter.appendChild(el('span', 'notch')); });
      if (missing.length > 6) gutter.appendChild(el('span', 'notch-more', '+'));
      card.appendChild(gutter);
      card.appendChild(el('div', 'missing-mark', '∅'));
    }
  }

  function scoreMarks(card, lane, ctx) {
    var s = lane.estimate && lane.estimate.score;
    if (!lane.scored || !num(lane.score)) {
      card.appendChild(px(el('div', 'lane-unscored'), G.ROW.plotTop + G.ROW.plotH / 2 - 4));
      return;
    }
    if (s && s.n_obs > 1 && num(s.min) && num(s.max) && s.max > s.min) {
      var top = ctx.scale.y(s.max);
      card.appendChild(px(el('div', 'lane-whisker'), top, ctx.scale.y(s.min) - top));
    }
    card.appendChild(px(el('div', 'lane-tick'), ctx.scale.y(lane.score) - 1.5, 3));
    if (lane.leader) card.appendChild(px(el('div', 'lane-crown'), ctx.scale.y(lane.score) - 9));
  }

  function holdout(card, lane, ctx) {
    var h = lane.holdout;
    if (!h || !h.n_obs) return;
    var mark = el('div', 'lane-holdout' + (h.failed ? ' failed' : ''));
    var y = num(h.score) ? ctx.scale.y(h.score) : G.ROW.plotTop + 4;
    px(mark, y - 3);
    mark.title = h.failed ? 'holdout failed: ' + h.failed_guards.join(', ') : 'holdout ' + Bench.fmtScore(h.score);
    card.appendChild(mark);
  }

  function footer(card, lane, ctx) {
    var foot = el('div', 'lane-foot');
    foot.style.top = G.ROW.footTop + 'px';
    var pips = el('div', 'pips');
    (lane.guard_results || []).forEach(function (g) {
      var pip = el('span', 'guard-pip ' + g.status);
      pip.title = g.name + ' ' + g.op + ' ' + g.threshold + ' : ' +
        (g.value === null || g.value === undefined ? 'not reported' : g.value) + ' (' + g.status + ')';
      pips.appendChild(pip);
    });
    if (lane.over_budget) {
      var over = el('span', 'over-pip');
      over.title = 'eval ' + lane.eval_ordinal + ': past the Budget';
      pips.appendChild(over);
    }
    foot.appendChild(pips);
    var c = lane.complexity_view;
    if (c && c.source && num(c.value) && ctx.complexityMax > 0) {
      var h = Math.max(1.5, 14 * Math.sqrt(Math.max(0, c.value) / ctx.complexityMax));
      var sky = el('div', 'lane-sky' + (c.source === 'logged' ? ' logged' : ''));
      sky.style.height = h.toFixed(1) + 'px';
      sky.title = c.source === 'logged' ? 'logged complexity ' + Bench.fmtScore(c.value)
        : 'derived: ' + c.zlib_bytes + ' zlib bytes' + (num(c.diff_lines) ? ' · ' + c.diff_lines + ' diff lines vs ' + c.diff_parent : '');
      foot.appendChild(sky);
    }
    card.appendChild(foot);
  }

  function buildLane(lane, ctx) {
    var card = el('div', 'lane z-detail');
    card.dataset.laneId = lane.id;
    card.dataset.entryIndex = lane.entry_index;
    if (lane.seal_scope !== null && lane.seal_scope !== undefined) card.dataset.seal = lane.seal_scope;
    var at = ctx.layout.lanes[lane.id];
    card.style.left = at.x + 'px';
    card.style.width = at.w + 'px';
    if (!lane.scored) card.classList.add('unscored');
    if (lane.guard_status === 'fail') card.classList.add('guard-fail');
    if (lane.stale_seal) card.classList.add('stale-seal');
    if (lane.verdict === 'violated') card.classList.add('violated');
    if (lane.over_budget) card.classList.add('over-budget');
    if (lane.id === Bench.state.selection) card.classList.add('selected');
    if (lane.id === Bench.state.pair) card.classList.add('pair');
    card.appendChild(el('div', 'lane-body'));
    bands(card, lane, ctx);
    scoreMarks(card, lane, ctx);
    holdout(card, lane, ctx);
    footer(card, lane, ctx);
    Bench.laneDecorators.forEach(function (fn) {
      try { fn(card, lane, ctx.projection); } catch (e) { console.error('bench: lane decorator failed', e); }
    });
    Bench.marks.applyLane(card, lane.id);
    return card;
  }

  Bench.buildLane = buildLane;
})();
