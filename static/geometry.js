/* geometry.js — ticket 06: where everything sits on the Slab, as numbers.

   Pure arithmetic over the projection: no DOM, no viewport. Every x is in
   "plane" pixels (0 = the left edge of the lane area, right of the sticky
   Tier labels) and depends only on the Wave segments before it, which the
   daemon derives from the append-only log (projection.wave_segments). Only
   the last segment ever grows, so nothing already drawn moves when a lane
   lands, and computing the same zoom twice gives the same numbers (zooming
   out and in again moves nothing).

   Two zoom levels (semantic zoom, not scaling):
     overview  one fixed-width column per Wave segment
     detail    one fixed-width slot per Lane, in entry order inside its segment

   Bench.geometry.compute(projection, zoom) -> layout:
     {zoom, planeW, contentEnd,
      segments: [{index, x, w}], lanes: {id: {x, w, segment, slot}},
      seams: [{seal, x, at_entry, hash}], regions: [{seal, x0, x1}],
      wall: {x, reached, projected, budget} | null, markers: [{evals, x}]}
   plus helpers: layout.xOfLane(id), layout.xOfEntry(k), layout.segmentAt(x).
   Vertical: Bench.geometry.ROW (tier row metrics) and scaleFor(projection, seal). */
(function () {
  'use strict';
  var Bench = window.Bench;

  var LABEL_W = 156;
  var ROW = { height: 148, plotTop: 12, plotH: 100, footTop: 118, inboxEmpty: 60 };
  var ZOOM = {
    detail:   { pitch: 26, laneW: 22, blockGap: 14, seamGap: 54, lead: 44, tail: 160 },
    overview: { colW: 40, blockGap: 10, seamGap: 54, lead: 44, tail: 120 }
  };
  var SEAM_INSET = 6;   // seam line sits this far into its gap; the Seal's axis labels follow it

  function segWidth(seg, z, zoom) {
    if (zoom === 'overview') return z.colW;
    return seg.lane_ids.length * z.pitch - (z.pitch - z.laneW);
  }

  function compute(projection, zoom) {
    var z = ZOOM[zoom];
    var segs = projection.waves || [];
    var seams = (projection.seams || []).slice().sort(function (a, b) { return a.at_entry - b.at_entry || a.seal - b.seal; });
    var out = { zoom: zoom, segments: [], lanes: {}, seams: [], regions: [], wall: null, markers: [] };
    var cursor = z.lead, si = 0;

    function placeSeam(seam) {
      var x = cursor + SEAM_INSET;
      out.seams.push({ seal: seam.seal, x: x, at_entry: seam.at_entry, hash: seam.hash, changed: seam.changed });
      cursor += z.seamGap;
    }

    segs.forEach(function (seg) {
      while (si < seams.length && seams[si].at_entry <= seg.first_entry) placeSeam(seams[si++]);
      var w = segWidth(seg, z, zoom);
      var placed = { index: seg.index, x: cursor, w: w, seal: seg.seal };
      out.segments.push(placed);
      seg.lane_ids.forEach(function (id, slot) {
        out.lanes[id] = {
          x: zoom === 'overview' ? cursor : cursor + slot * z.pitch,
          w: zoom === 'overview' ? z.colW : z.laneW,
          segment: seg.index, slot: slot
        };
      });
      cursor += w + z.blockGap;
    });
    while (si < seams.length) placeSeam(seams[si++]);
    out.contentEnd = cursor;

    // Seal regions: each Seal's stretch of the plane (one score scale each).
    var firstSeal = null;
    if (segs.length && (!out.seams.length || segs[0].first_entry < out.seams[0].at_entry)) firstSeal = segs[0].seal;
    else if (!out.seams.length && (projection.seals || []).length) firstSeal = projection.seals[0].seal;
    var starts = [{ seal: firstSeal, x0: 0 }];
    out.seams.forEach(function (s) { starts.push({ seal: s.seal, x0: s.x }); });

    // Budget wall (eval terms) and unbudgeted 100-eval markers.
    var budget = projection.budget || {};
    var entryLane = {};
    (projection.lanes || []).forEach(function (lane) { entryLane[lane.entry_index] = lane.id; });
    function afterEntry(e) {
      var p = out.lanes[entryLane[e]];
      if (!p) return null;
      if (zoom === 'overview') return out.segments[p.segment].x + z.colW + z.blockGap / 2;
      return p.x + z.laneW + 2;
    }
    if (budget.budget) {
      if (budget.reached) {
        out.wall = { x: afterEntry(budget.line_after_entry), reached: true, projected: false, budget: budget.budget };
      } else {
        var remaining = budget.remaining;
        var last = out.segments[out.segments.length - 1];
        var x;
        if (zoom === 'detail') {
          var lastLane = projection.lanes.length ? out.lanes[projection.lanes[projection.lanes.length - 1].id] : null;
          x = lastLane ? lastLane.x + remaining * z.pitch + z.laneW + 2 : z.lead + (remaining - 1) * z.pitch + z.laneW + 2;
        } else {
          // Columns still to come, at the evals-per-column seen so far (10 when unknown).
          var perCol = segs.length ? Math.max(1, Math.round(budget.eval_count / segs.length)) : 10;
          var cols = Math.ceil(remaining / perCol);
          x = (last ? last.x + z.colW + z.blockGap / 2 : z.lead) + cols * (z.colW + z.blockGap);
        }
        out.wall = { x: x, reached: false, projected: true, budget: budget.budget };
      }
    }
    (budget.markers || []).forEach(function (m) {
      var x = afterEntry(m.after_entry);
      if (x !== null) out.markers.push({ evals: m.evals, x: x });
    });

    var end = Math.max(out.contentEnd, out.wall ? out.wall.x + z.blockGap : 0) + z.tail;
    out.planeW = end;
    starts.forEach(function (s, i) {
      out.regions.push({ seal: s.seal, x0: s.x0, x1: i + 1 < starts.length ? starts[i + 1].x0 : end });
    });

    out.xOfLane = function (id) { var p = out.lanes[id]; return p ? p.x : null; };
    out.xOfEntry = function (k) { return out.xOfLane(entryLane[k]); };
    out.segmentAt = function (x) {
      var best = null, dist = Infinity;
      out.segments.forEach(function (s) {
        var d = x < s.x ? s.x - x : x > s.x + s.w ? x - s.x - s.w : 0;
        if (d < dist) { dist = d; best = s; }
      });
      return best;
    };
    return out;
  }

  /* A Seal's vertical score scale: {lo, hi, y(v), ticks}. y is within the
     tier row (ROW.plotTop .. plotTop + plotH); higher scores sit higher. */
  function scaleFor(projection, seal) {
    var s = null;
    (projection.scales || []).forEach(function (c) { if (c.seal === seal) s = c; });
    var lo = s ? s.lo : 0, hi = s ? s.hi : 1;
    var span = hi - lo || 1;
    return {
      lo: lo, hi: hi, known: !!s,
      y: function (v) { return ROW.plotTop + (hi - v) / span * ROW.plotH; },
      ticks: niceTicks(lo, hi, 5)
    };
  }

  function niceTicks(lo, hi, count) {
    var span = hi - lo;
    if (!(span > 0)) return [lo];
    var raw = span / count, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    var step = [1, 2, 2.5, 5, 10].map(function (m) { return m * mag; }).filter(function (s) { return s >= raw; })[0];
    var out = [];
    for (var v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) out.push(Math.round(v / step) * step);
    return out;
  }

  Bench.geometry = {
    LABEL_W: LABEL_W, ROW: ROW, ZOOM: ZOOM,
    compute: compute, scaleFor: scaleFor, niceTicks: niceTicks
  };
})();
