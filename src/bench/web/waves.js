/* waves.js — ticket 06: Wave columns.

   Bench.buildWaveCell(seg, tier, ctx)  overview: one Tier's share of one Wave
     segment, on its Seal's score scale:
       .wc-spread   slice spread (every active slice value of its lanes)
       .wc-range    score range of its scored lanes
       .wc-best     best Frontier-eligible score (Frontier colour if that lane is on it)
       .wc-front    other Frontier lanes in the column
       .wc-slice[data-slice]  each Slice's own range, shown only while hovered
       footer: lane count, violation pips (guard fail / holdout failed /
               stale seal / violated), over-budget count
   Bench.buildWaveHead(seg, ctx, zoom)  the Wave ruler label (both zooms).

   Wave elements carry data-lane-group and `_laneIds`, so Bench.marks puts
   some-<cls> / all-<cls> on them (marks stay visible in overview). */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var G = Bench.geometry;

  function num(v) { return typeof v === 'number' && isFinite(v); }

  function span(node, scale, hi, lo, minH) {
    var top = scale.y(hi), bottom = scale.y(lo);
    node.style.top = top.toFixed(1) + 'px';
    node.style.height = Math.max(minH || 1, bottom - top).toFixed(1) + 'px';
    return node;
  }

  function at(node, y) { node.style.top = y.toFixed(1) + 'px'; return node; }

  function group(node, ids) {
    node.dataset.laneGroup = '';
    node._laneIds = ids.slice();
    Bench.marks.applyGroup(node, node._laneIds);
  }

  var REASON = { guard_fail: 'guard fail', holdout_failed: 'holdout failed', stale_seal: 'stale seal', violated: 'violated' };

  function buildWaveCell(seg, tier, ctx) {
    var stats = seg.by_tier[tier];
    var place = ctx.layout.segments[seg.index];
    var cell = el('div', 'wave-cell z-overview' + (seg.continued ? ' continued' : ''));
    cell.dataset.seg = seg.index;
    cell.dataset.tier = tier;
    cell.style.left = place.x + 'px';
    cell.style.width = place.w + 'px';
    cell.appendChild(el('div', 'wc-body'));
    var scale = ctx.scale;
    if (stats.slice_spread) cell.appendChild(span(el('div', 'wc-spread'), scale, stats.slice_spread.max, stats.slice_spread.min, 2));
    if (stats.score_range) cell.appendChild(span(el('div', 'wc-range'), scale, stats.score_range.max, stats.score_range.min, 1));
    Object.keys(stats.by_slice || {}).forEach(function (name) {
      var r = stats.by_slice[name];
      var mark = span(el('div', 'wc-slice'), scale, r.max, r.min, 3);
      mark.dataset.slice = name;
      cell.appendChild(mark);
    });
    (stats.frontier_ids || []).forEach(function (id) {
      if (id === stats.best_lane) return;
      var lane = Bench.laneById(id) || (ctx.byId && ctx.byId[id]);
      if (lane && num(lane.score)) cell.appendChild(at(el('div', 'wc-front'), scale.y(lane.score) - 1));
    });
    if (num(stats.best)) {
      var best = at(el('div', 'wc-best'), scale.y(stats.best) - 1.5);
      if ((stats.frontier_ids || []).indexOf(stats.best_lane) >= 0) best.classList.add('frontier');
      if (ctx.projection.frontier && ctx.projection.frontier.leader === stats.best_lane) best.classList.add('leader');
      cell.appendChild(best);
    } else if (stats.score_range) {
      // Scored, but nothing here may sit on the Frontier: the raw best, hollow.
      var dir = ctx.projection.slab && ctx.projection.slab.direction === 'min' ? 'min' : 'max';
      var off = at(el('div', 'wc-best off'), scale.y(stats.score_range[dir]) - 1.5);
      off.title = 'best score here is off the Frontier';
      cell.appendChild(off);
    } else if (!stats.scored_count) {
      cell.appendChild(at(el('div', 'lane-unscored'), G.ROW.plotTop + G.ROW.plotH / 2 - 4));
    }
    var foot = el('div', 'wc-foot');
    foot.style.top = G.ROW.footTop + 'px';
    foot.appendChild(el('span', 'wc-count', stats.lane_count));
    var viol = stats.violations || [];
    if (viol.length) {
      var pips = el('span', 'wc-viol');
      viol.slice(0, 3).forEach(function () { pips.appendChild(el('span', 'viol-pip')); });
      if (viol.length > 3) pips.appendChild(el('span', 'viol-more', '+' + (viol.length - 3)));
      pips.title = viol.map(function (v) {
        return v.lane_id + ': ' + v.reasons.map(function (r) { return REASON[r] || r; }).join(', ');
      }).join('\n');
      foot.appendChild(pips);
    }
    if (stats.over_budget) {
      var over = el('span', 'wc-over', '+' + stats.over_budget);
      over.title = stats.over_budget + ' eval' + (stats.over_budget === 1 ? '' : 's') + ' past the Budget';
      foot.appendChild(over);
    }
    cell.appendChild(foot);
    group(cell, stats.lane_ids);
    return cell;
  }

  function buildWaveHead(seg, ctx, zoom) {
    var place = ctx.layout.segments[seg.index];
    var head = el('div', 'wave-head z-' + zoom + (seg.continued ? ' continued' : ''));
    head.dataset.seg = seg.index;
    head.style.left = place.x + 'px';
    head.style.width = place.w + 'px';
    var label = el('span', 'wh-label', seg.label + (seg.continued ? '′' : ''));
    head.appendChild(label);
    if (zoom === 'detail') {
      head.appendChild(el('span', 'wh-count', seg.lane_count));
      if (num(seg.best)) head.appendChild(el('span', 'wh-best', Bench.fmtScore(seg.best)));
    }
    var kind = seg.kind === 'wave' ? 'Wave ' + seg.number : seg.kind === 'chapter' ? 'Chapter ' + seg.number : 'auto bucket: evals ' + seg.label.slice(1);
    head.title = kind + (seg.continued ? ' (continued: these lanes arrived after a later Wave or Seal Seam)' : '') +
      '\n' + seg.lane_count + ' lane' + (seg.lane_count === 1 ? '' : 's') + ' · entries ' + seg.first_entry + '–' + seg.last_entry +
      '\nbest ' + Bench.fmtScore(seg.best) + (seg.violations.length ? ' · ' + seg.violations.length + ' violation(s)' : '') +
      '\n' + (zoom === 'overview' ? 'click to open its lanes' : 'click to return to the overview');
    group(head, seg.lane_ids);
    return head;
  }

  Bench.buildWaveCell = buildWaveCell;
  Bench.buildWaveHead = buildWaveHead;
})();
