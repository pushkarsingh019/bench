/* probing.js — ticket 16: passive behavioral probing.

   - Non-reflowing `≡ <twin_id>` Behavioral Twin glyph overlay on Slab lanes
     (Bench.laneDecorators; never changes lane x or width).
   - Honest probe coverage readout (`traces: k/N`, `sub-probes: m/N`) in the
     Slab bar and Detail Drawer.
   - Behavioral Twin callout + Contrast Ladder (Rung 1 -> Rung 2): expandable
     per-slice rows in the Detail Drawer and Pair Comparison revealing grouped
     dot-namespaced sub-slice diagnostics (`m37.*` with A -> B values and
     deltas) and an inline lightweight SVG Trace Rung plot of A vs. B (and
     optional target) + residuals/divergence markers, or plainly "no trace logged".

   All text goes in through textContent; SVG is built with createElementNS. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var enc = encodeURIComponent;
  var fmt = Bench.fmtScore;
  var SVG_NS = 'http://www.w3.org/2000/svg';

  var traceCache = {};

  function svgEl(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) { node.setAttribute(k, String(attrs[k])); });
    }
    return node;
  }

  function fmtR(r) {
    if (r === null || r === undefined || !isFinite(r)) return '—';
    return Number(r).toFixed(4);
  }

  function signed(v) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    return (v > 0 ? '+' : v < 0 ? '−' : '±') + fmt(Math.abs(v));
  }

  function fetchTrace(slug, aId, bId, sliceName) {
    var key = [slug, aId || '', bId || '', sliceName].join('\u0000');
    if (!traceCache[key]) {
      var url = '/api/ui/slabs/' + enc(slug) + '/trace?b=' + enc(bId) +
        (aId ? '&a=' + enc(aId) : '') + '&slice=' + enc(sliceName);
      traceCache[key] = Bench.api.get(url);
      traceCache[key].catch(function () { delete traceCache[key]; });
    }
    return traceCache[key];
  }

  // --- 1. Non-reflowing Behavioral Twin glyph on Slab lanes ------------------

  Bench.laneDecorators.push(function (card, lane) {
    var twins = lane.behavioral_twins || [];
    if (!twins.length) return;
    card.classList.add('has-twin');
    var top = twins[0];
    var glyph = el('span', 'twin-glyph', '≡');
    glyph.dataset.twinId = top.twin_id;
    var lines = twins.map(function (t) {
      return '≡ ' + t.twin_id + ' (r=' + fmtR(t.r) + ', ' + t.shared_points + ' pts across ' +
        (t.shared_slices || []).length + ' slice' + ((t.shared_slices || []).length === 1 ? '' : 's') +
        (t.same_family ? '' : ', different family') + ')';
    });
    glyph.title = 'Behavioral Twin (prediction correlation >= threshold):\n' + lines.join('\n');
    glyph.addEventListener('mouseenter', function () {
      var ids = [lane.id].concat(twins.map(function (t) { return t.twin_id; }));
      Bench.marks.set('twin-hover', ids, 'twin-linked');
    });
    glyph.addEventListener('mouseleave', function () {
      Bench.marks.clear('twin-hover');
    });
    card.appendChild(glyph);
  });

  // --- 2. Honest probe coverage in Slab bar ----------------------------------

  function updateCoverage(projection) {
    var host = document.getElementById('probe-summary');
    var wrap = document.getElementById('tools-probes-wrap');
    if (!host) return;
    var node = host.querySelector('.probe-coverage');
    if (!node) {
      node = el('span', 'probe-coverage');
      host.appendChild(node);
    }
    var cov = projection && projection.probing && projection.probing.coverage;
    if (!cov || !cov.total_lanes) {
      node.textContent = '';
      node.hidden = true;
      if (wrap) wrap.hidden = true;
      return;
    }
    var parts = [cov.traces_text || ('traces: ' + cov.traces + '/' + cov.total_lanes)];
    if (cov.sub_probes > 0) {
      parts.push(cov.sub_probes_text || ('sub-probes: ' + cov.sub_probes + '/' + cov.total_lanes));
    }
    node.textContent = parts.join(' · ');
    node.title = 'Honest behavioral probe coverage: ' + cov.traces + ' of ' + cov.total_lanes +
      ' lanes logged --pred traces; ' + cov.sub_probes + ' of ' + cov.total_lanes +
      ' lanes logged dot-namespaced sub-slice diagnostics.';
    node.hidden = false;
    if (wrap) wrap.hidden = false;
  }

  Bench.on('slab:rendered', updateCoverage);

  // --- 3. Concrete Trace Rung (Rung 2): inline lightweight SVG ---------------

  function buildPolylinePoints(series, xOf, yOf) {
    var segments = [];
    var current = [];
    for (var i = 0; i < series.length; i++) {
      var v = series[i];
      if (typeof v === 'number' && isFinite(v)) {
        current.push(xOf(i).toFixed(1) + ',' + yOf(v).toFixed(1));
      } else if (current.length) {
        segments.push(current.join(' '));
        current = [];
      }
    }
    if (current.length) segments.push(current.join(' '));
    return segments;
  }

  function renderTraceBody(box, trace) {
    box.textContent = '';
    if (!trace || trace.status === 'no_trace') {
      box.appendChild(el('p', 'drawer-faint probe-empty', 'no trace logged'));
      return;
    }
    if (trace.status === 'cross_seal' || trace.status === 'length_mismatch') {
      box.appendChild(el('p', 'drawer-faint probe-empty', trace.message || trace.status));
      return;
    }
    var aSeries = trace.a;
    var bSeries = trace.b;
    var tSeries = trace.target;
    var rSeries = trace.residual;
    var len = (bSeries && bSeries.length) || (aSeries && aSeries.length) || 0;
    if (!len) {
      box.appendChild(el('p', 'drawer-faint probe-empty', 'no trace logged'));
      return;
    }

    // Domain across A, B, and optional target on shared axes.
    var vals = [];
    [aSeries, bSeries, tSeries].forEach(function (arr) {
      if (!arr) return;
      for (var i = 0; i < arr.length; i++) {
        if (typeof arr[i] === 'number' && isFinite(arr[i])) vals.push(arr[i]);
      }
    });
    if (!vals.length) {
      box.appendChild(el('p', 'drawer-faint probe-empty', 'no finite trace values'));
      return;
    }
    var yMin = Math.min.apply(null, vals);
    var yMax = Math.max.apply(null, vals);
    if (yMax <= yMin) { yMin -= 0.5; yMax += 0.5; }
    var padY = (yMax - yMin) * 0.08;
    yMin -= padY;
    yMax += padY;

    var hasRes = !!(rSeries && rSeries.length === len);
    var W = 360, H = hasRes ? 154 : 108;
    var padL = 36, padR = 10, plotTop = 10, plotH = 82;
    var resTop = 106, resH = 34;
    var plotW = W - padL - padR;

    var xOf = function (i) { return padL + (len <= 1 ? plotW / 2 : (i / (len - 1)) * plotW); };
    var yOf = function (v) { return plotTop + (1 - (v - yMin) / (yMax - yMin)) * plotH; };

    var svg = svgEl('svg', {
      class: 'trace-svg',
      viewBox: '0 0 ' + W + ' ' + H,
      role: 'img',
      'aria-label': 'Prediction trace for slice ' + trace.slice
    });

    // Plot frame and y-axis ticks.
    svg.appendChild(svgEl('rect', {
      x: padL, y: plotTop, width: plotW, height: plotH, class: 'trace-frame'
    }));
    [yMax, (yMax + yMin) / 2, yMin].forEach(function (tick) {
      var y = yOf(tick);
      svg.appendChild(svgEl('line', {
        x1: padL, y1: y.toFixed(1), x2: padL + plotW, y2: y.toFixed(1), class: 'trace-grid'
      }));
      var lbl = svgEl('text', {
        x: padL - 4, y: (y + 3).toFixed(1), 'text-anchor': 'end', class: 'trace-axis-label'
      });
      lbl.textContent = fmt(tick);
      svg.appendChild(lbl);
    });

    // Divergence peak guide lines.
    var peaks = trace.divergence_peaks || [];
    peaks.forEach(function (pk) {
      if (pk.plot_index === null || pk.plot_index === undefined) return;
      var px = xOf(pk.plot_index).toFixed(1);
      svg.appendChild(svgEl('line', {
        x1: px, y1: plotTop, x2: px, y2: hasRes ? (resTop + resH) : (plotTop + plotH),
        class: 'trace-peak-line'
      }));
    });

    // Reference target series.
    if (tSeries) {
      buildPolylinePoints(tSeries, xOf, yOf).forEach(function (pts) {
        svg.appendChild(svgEl('polyline', { points: pts, class: 'trace-line target' }));
      });
    }
    // Comparison lane A.
    if (aSeries) {
      buildPolylinePoints(aSeries, xOf, yOf).forEach(function (pts) {
        svg.appendChild(svgEl('polyline', { points: pts, class: 'trace-line lane-a' }));
      });
    }
    // Focal lane B.
    if (bSeries) {
      buildPolylinePoints(bSeries, xOf, yOf).forEach(function (pts) {
        svg.appendChild(svgEl('polyline', { points: pts, class: 'trace-line lane-b' }));
      });
    }

    // Peak markers on B (and A).
    peaks.forEach(function (pk) {
      if (pk.plot_index === null || pk.plot_index === undefined) return;
      var px = xOf(pk.plot_index).toFixed(1);
      if (typeof pk.b === 'number' && isFinite(pk.b)) {
        var dot = svgEl('circle', { cx: px, cy: yOf(pk.b).toFixed(1), r: '2.8', class: 'trace-peak-dot' });
        var title = svgEl('title');
        title.textContent = 'peak @ idx ' + pk.index + ': A=' + fmt(pk.a) + ', B=' + fmt(pk.b) + ', Δ=' + signed(pk.diff);
        dot.appendChild(title);
        svg.appendChild(dot);
      }
    });

    // Residual sub-panel (B - A).
    if (hasRes) {
      var resVals = rSeries.filter(function (v) { return typeof v === 'number' && isFinite(v); });
      var maxR = Math.max.apply(null, resVals.map(function (v) { return Math.abs(v); })) || 1e-6;
      var ryOf = function (v) { return resTop + (0.5 - (v / (2.15 * maxR))) * resH; };
      var y0 = ryOf(0).toFixed(1);
      svg.appendChild(svgEl('rect', {
        x: padL, y: resTop, width: plotW, height: resH, class: 'trace-frame'
      }));
      svg.appendChild(svgEl('line', {
        x1: padL, y1: y0, x2: padL + plotW, y2: y0, class: 'trace-zero'
      }));
      var rlbl = svgEl('text', {
        x: padL - 4, y: (resTop + 9).toFixed(1), 'text-anchor': 'end', class: 'trace-axis-label'
      });
      rlbl.textContent = 'B−A';
      svg.appendChild(rlbl);
      buildPolylinePoints(rSeries, xOf, ryOf).forEach(function (pts) {
        svg.appendChild(svgEl('polyline', { points: pts, class: 'trace-line residual' }));
      });
    }

    box.appendChild(svg);

    // Legend & stats.
    var meta = el('div', 'trace-meta');
    if (bSeries) {
      var lb = el('span', 'trace-legend-item');
      lb.appendChild(el('span', 'trace-swatch lane-b'));
      lb.appendChild(document.createTextNode('B: ' + trace.b_id));
      meta.appendChild(lb);
    }
    if (aSeries) {
      var la = el('span', 'trace-legend-item');
      la.appendChild(el('span', 'trace-swatch lane-a'));
      la.appendChild(document.createTextNode('A: ' + trace.a_id));
      meta.appendChild(la);
    }
    if (tSeries) {
      var lt = el('span', 'trace-legend-item');
      lt.appendChild(el('span', 'trace-swatch target'));
      lt.appendChild(document.createTextNode('target'));
      meta.appendChild(lt);
    }
    var stats = [];
    if (trace.r !== null && trace.r !== undefined) stats.push('r=' + fmtR(trace.r));
    if (trace.max_abs_diff !== null && trace.max_abs_diff !== undefined) stats.push('max |Δ|=' + fmt(trace.max_abs_diff));
    stats.push(trace.n_points + ' pts' + (trace.downsampled ? ' (sampled ' + len + ')' : ''));
    if (peaks.length) stats.push('peaks @ ' + peaks.map(function (p) { return p.index; }).join(', '));
    meta.appendChild(el('span', 'trace-stats', stats.join(' · ')));
    box.appendChild(meta);

    if (trace.a_message) box.appendChild(el('p', 'drawer-faint probe-empty', trace.a_id + ': ' + trace.a_message));
    if (trace.b_message) box.appendChild(el('p', 'drawer-faint probe-empty', trace.b_id + ': ' + trace.b_message));
  }

  function mountTrace(container, slug, aId, bId, sliceName) {
    container.textContent = '';
    container.appendChild(el('p', 'drawer-faint', 'loading trace…'));
    fetchTrace(slug, aId, bId, sliceName).then(function (payload) {
      renderTraceBody(container, payload);
    }, function (err) {
      container.textContent = '';
      container.appendChild(el('p', 'drawer-warn', 'Could not load trace: ' + err.message));
    });
  }

  // --- 4. Grouped dot-namespaced sub-slice table -----------------------------

  function renderSubTable(rows, pairedMode) {
    if (!rows || !rows.length) return null;
    var table = el('table', 'drawer-table probe-sub-table');
    var head = el('tr');
    var cols = pairedMode ? ['probe', 'a', 'b', 'Δ'] : ['probe', 'value'];
    cols.forEach(function (h) { head.appendChild(el('th', null, h)); });
    table.appendChild(head);
    rows.forEach(function (r) {
      var tr = el('tr');
      tr.appendChild(el('td', 'probe-name', r.probe));
      if (pairedMode) {
        tr.appendChild(el('td', null, r.a === null || r.a === undefined ? '—' : fmt(r.a)));
        tr.appendChild(el('td', null, r.b === null || r.b === undefined ? '—' : fmt(r.b)));
        tr.appendChild(el('td', 'probe-delta', r.delta === null || r.delta === undefined ? '—' : signed(r.delta)));
      } else {
        tr.appendChild(el('td', null, fmt(r.value)));
      }
      table.appendChild(tr);
    });
    return table;
  }

  // --- 5. Behavioral Twin callout (Drawer & Pair Card) -----------------------

  function twinCalloutForLane(lane) {
    var twins = lane.behavioral_twins || [];
    if (!twins.length) return null;
    var box = el('div', 'twin-callout');
    box.appendChild(el('div', 'twin-callout-title',
      '≡ Behavioral Twin' + (twins.length > 1 ? 's (' + twins.length + ')' : '')));
    twins.forEach(function (t) {
      var row = el('div', 'twin-callout-row');
      var idBtn = el('button', 'drawer-parent', '≡ ' + t.twin_id);
      idBtn.type = 'button';
      idBtn.title = 'Open ' + t.twin_id + ' in the Detail Drawer';
      idBtn.addEventListener('click', function () { Bench.set('selection', t.twin_id); });
      row.appendChild(idBtn);
      row.appendChild(el('span', 'twin-callout-meta',
        ' r=' + fmtR(t.r) + ' · ' + t.shared_points + ' pts' +
        (t.same_family ? '' : ' · different family')));
      if (Bench.pair && Bench.pair.compare) {
        var cmp = el('button', 'pair-btn', 'compare ↗');
        cmp.type = 'button';
        cmp.addEventListener('click', function () { Bench.pair.compare(lane.id, t.twin_id); });
        row.appendChild(cmp);
      }
      box.appendChild(row);
    });
    return box;
  }

  function pairTwinCallout(p) {
    if (!p || !p.a || p.status === 'same_lane') return null;
    if (p.behavioral_twin) {
      var t = p.behavioral_twin;
      var box = el('div', 'twin-callout');
      box.appendChild(el('div', 'twin-callout-title', '≡ Behavioral Twin'));
      box.appendChild(el('p', 'twin-callout-text',
        p.a + ' and ' + p.b + ' produce virtually identical predictions: r = ' + fmtR(t.r) +
        ' across ' + t.shared_points + ' shared points (' + (t.shared_slices || []).join(', ') + ')' +
        (t.same_family ? '.' : ' despite different family labels.')));
      return box;
    }
    if (p.pred_r !== null && p.pred_r !== undefined) {
      return el('p', 'pair-line pair-pred-corr',
        'prediction correlation r = ' + fmtR(p.pred_r) + ' (' + p.pred_shared_points + ' pts across ' +
        (p.pred_shared_slices || []).length + ' shared slice' +
        ((p.pred_shared_slices || []).length === 1 ? '' : 's') + ')');
    }
    if (p.pred_status === 'no_trace') {
      return el('p', 'drawer-faint pair-pred-corr', 'prediction traces: no trace logged');
    }
    if (p.pred_status === 'a_no_trace') {
      return el('p', 'drawer-faint pair-pred-corr', 'prediction traces: ' + p.a + ' has no trace logged');
    }
    if (p.pred_status === 'b_no_trace') {
      return el('p', 'drawer-faint pair-pred-corr', 'prediction traces: ' + p.b + ' has no trace logged');
    }
    return null;
  }

  function pairCompactNote(p) {
    if (!p) return null;
    if (p.behavioral_twin) {
      return el('p', 'pair-twin-badge',
        '≡ Behavioral Twin vs ' + p.a + ' (r = ' + fmtR(p.behavioral_twin.r) + ')');
    }
    if (p.pred_r !== null && p.pred_r !== undefined) {
      return el('p', 'pair-line', 'prediction r = ' + fmtR(p.pred_r) + ' (' + p.pred_shared_points + ' pts)');
    }
    return null;
  }

  // --- 6. Detail Drawer section (Twins + Slices / Trace Rung) ----------------

  function drawerSection(lane, projection) {
    var s = el('section', 'drawer-section probing-drawer');
    s.appendChild(el('h3', 'drawer-h', 'Behavioral probing & slices'));
    var slug = projection.slab.slug;

    var twinBox = twinCalloutForLane(lane);
    if (twinBox) s.appendChild(twinBox);

    var cov = projection.probing && projection.probing.coverage;
    var covParts = [];
    covParts.push(lane.has_pred
      ? 'lane trace: ' + (lane.pred_slices || []).length + ' slice(s)'
      : 'lane trace: no trace logged');
    if (cov && cov.total_lanes) {
      covParts.push('slab ' + (cov.traces_text || ('traces: ' + cov.traces + '/' + cov.total_lanes)));
      if (cov.sub_probes > 0) covParts.push(cov.sub_probes_text || ('sub-probes: ' + cov.sub_probes + '/' + cov.total_lanes));
    }
    s.appendChild(el('p', 'drawer-faint probing-cov-line', covParts.join(' · ')));

    var sliceSet = {};
    Object.keys(lane.slices || {}).forEach(function (k) { sliceSet[k] = true; });
    Object.keys(lane.sub_slices || {}).forEach(function (k) { sliceSet[k] = true; });
    (lane.pred_slices || []).forEach(function (k) { sliceSet[k] = true; });
    var sliceNames = Object.keys(sliceSet).sort();
    if (!sliceNames.length) {
      s.appendChild(el('p', 'drawer-faint', 'No slices or traces logged on this lane.'));
      return s;
    }

    var primaryParent = (lane.parents && lane.parents[0] && Bench.laneById(lane.parents[0])) ? lane.parents[0] : null;
    var list = el('div', 'probe-slice-list');
    sliceNames.forEach(function (name) {
      var det = el('details', 'probe-slice');
      var sum = el('summary', 'probe-slice-summary');
      sum.appendChild(el('span', 'probe-slice-name', name));
      var val = (lane.slices || {})[name];
      if (val !== undefined && val !== null) sum.appendChild(el('span', 'probe-slice-val', fmt(val)));
      var subs = (lane.sub_slices || {})[name] || {};
      var subKeys = Object.keys(subs).sort();
      if (subKeys.length) {
        sum.appendChild(el('span', 'probe-badge', subKeys.length + ' probe' + (subKeys.length === 1 ? '' : 's')));
      }
      var hasSliceTrace = (lane.pred_slices || []).indexOf(name) >= 0;
      sum.appendChild(el('span', 'probe-badge' + (hasSliceTrace ? ' has-trace' : ' faint'),
        hasSliceTrace ? 'trace' : 'no trace logged'));
      sum.addEventListener('mouseenter', function () { Bench.set('hoverSlice', name); });
      sum.addEventListener('mouseleave', function () { if (Bench.state.hoverSlice === name) Bench.set('hoverSlice', null); });
      det.appendChild(sum);

      var body = el('div', 'probe-slice-body');
      det.appendChild(body);
      var loaded = false;
      det.addEventListener('toggle', function () {
        if (!det.open || loaded) return;
        loaded = true;
        if (subKeys.length) {
          var subRows = subKeys.map(function (k) { return { probe: k, value: subs[k] }; });
          body.appendChild(renderSubTable(subRows, false));
        }
        var traceBox = el('div', 'trace-box');
        body.appendChild(traceBox);
        mountTrace(traceBox, slug, primaryParent, lane.id, name);
      });
      list.appendChild(det);
    });
    s.appendChild(list);
    return s;
  }

  // --- 7. Pair Comparison expandable slices (Contrast Ladder Rung 1 -> 2) ----

  function pairSlicesSection(p) {
    if (!p || !p.b) return null;
    var rowByName = {};
    ((p.slices && p.slices.rows) || []).forEach(function (r) { rowByName[r.name] = r; });
    var subMap = p.sub_slices || {};
    var predShared = p.pred_shared_slices || [];

    var nameSet = {};
    ((p.slices && p.slices.shared) || []).forEach(function (n) { nameSet[n] = true; });
    ((p.slices && p.slices.only_a) || []).forEach(function (n) { nameSet[n] = true; });
    ((p.slices && p.slices.only_b) || []).forEach(function (n) { nameSet[n] = true; });
    Object.keys(subMap).forEach(function (n) { nameSet[n] = true; });
    predShared.forEach(function (n) { nameSet[n] = true; });
    var laneA = p.a ? Bench.laneById(p.a) : null;
    var laneB = Bench.laneById(p.b);
    ((laneA && laneA.pred_slices) || []).forEach(function (n) { nameSet[n] = true; });
    ((laneB && laneB.pred_slices) || []).forEach(function (n) { nameSet[n] = true; });

    var names = Object.keys(nameSet).sort();
    if (!names.length) return null;

    var wrap = el('div', 'probe-slice-list pair-slice-ladder');
    wrap.appendChild(el('div', 'pair-sub', 'inspect slice (sub-probes & concrete trace)'));
    var slug = Bench.state.projection && Bench.state.projection.slab && Bench.state.projection.slab.slug;

    names.forEach(function (name) {
      var det = el('details', 'probe-slice');
      var sum = el('summary', 'probe-slice-summary');
      sum.appendChild(el('span', 'probe-slice-name', name));
      var r = rowByName[name];
      if (r) {
        sum.appendChild(el('span', 'probe-slice-val ' + (r.outcome || ''),
          fmt(r.a) + ' → ' + fmt(r.b) + ' (' + signed(r.delta) + ')'));
      }
      var subs = subMap[name] || [];
      if (subs.length) {
        sum.appendChild(el('span', 'probe-badge', subs.length + ' probe' + (subs.length === 1 ? '' : 's')));
      }
      var hasAnyTrace = predShared.indexOf(name) >= 0 ||
        ((laneA && laneA.pred_slices) || []).indexOf(name) >= 0 ||
        ((laneB && laneB.pred_slices) || []).indexOf(name) >= 0;
      sum.appendChild(el('span', 'probe-badge' + (hasAnyTrace ? ' has-trace' : ' faint'),
        hasAnyTrace ? 'trace' : 'no trace logged'));
      sum.addEventListener('mouseenter', function () { Bench.set('hoverSlice', name); });
      sum.addEventListener('mouseleave', function () { if (Bench.state.hoverSlice === name) Bench.set('hoverSlice', null); });
      det.appendChild(sum);

      var body = el('div', 'probe-slice-body');
      det.appendChild(body);
      var loaded = false;
      det.addEventListener('toggle', function () {
        if (!det.open || loaded) return;
        loaded = true;
        if (subs.length) {
          body.appendChild(renderSubTable(subs, true));
        }
        var traceBox = el('div', 'trace-box');
        body.appendChild(traceBox);
        if (slug) mountTrace(traceBox, slug, p.a, p.b, name);
        else traceBox.appendChild(el('p', 'drawer-faint', 'no trace logged'));
      });
      wrap.appendChild(det);
    });
    return wrap;
  }

  Bench.probing = {
    drawerSection: drawerSection,
    pairTwinCallout: pairTwinCallout,
    pairCompactNote: pairCompactNote,
    pairSlicesSection: pairSlicesSection,
    renderTraceBody: renderTraceBody
  };
})();
