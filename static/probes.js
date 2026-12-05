/* probes.js — ticket 17: Interventional Probe Rung (Rung 3) & discrete
   snapping scrubber + Small Multiples strip.

   Renders inside the Detail Drawer (Bench.probes.drawerSection) and Pair
   Comparison (Bench.probes.pairSection), after Slices/Traces (Rung 1-2) and
   before Notional Machine / --src diff (Rung 4).

   Rules:
   - Explicit scope badge (synthetic / train / test) on every probe; `test`
     is visually distinct because only `test`-scope probes increment the
     masthead's `probe-looks` multiplicity counter.
   - Failed and missing condition rows are ALWAYS rendered visibly — never
     silently dropped.
   - Discrete snapping scrubber (<input type="range" step="1">) + Small
     Multiples SVG strip on shared scales snap strictly to logged discrete
     conditions or single-axis family sibling lanes — NEVER interpolating
     between logged points.
   - Incompatible fixtures across lanes A and B are surfaced explicitly as
     a warning rather than compared.

   All text goes in through textContent; SVG is built via createElementNS. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var fmt = Bench.fmtScore;
  var SVG_NS = 'http://www.w3.org/2000/svg';

  function svgEl(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (k) { node.setAttribute(k, String(attrs[k])); });
    }
    return node;
  }

  function signed(v) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    return (v > 0 ? '+' : v < 0 ? '−' : '±') + fmt(Math.abs(v));
  }

  function shortDigest(d) {
    if (!d) return 'no fixture digest';
    var s = String(d);
    return s.length > 20 ? s.slice(0, 18) + '…' : s;
  }

  function scopeBadge(scope) {
    var label = scope || 'unknown';
    var b = el('span', 'iprobe-scope iprobe-scope-' + label, label);
    if (label === 'test') {
      b.title = 'test-scope probe: counts as +1 probe-look in the multiplicity header (does not consume eval budget)';
    } else {
      b.title = label + '-scope probe: 0 probe-look cost';
    }
    return b;
  }

  function predicateSummaryText(pr) {
    if (!pr || pr.status === 'none' || !pr.rule) return null;
    var obs = pr.observed || {};
    var parts = [pr.rule];
    if (obs.max_abs_diff !== undefined && obs.max_abs_diff !== null) {
      parts.push('obs max |Δ|=' + fmt(obs.max_abs_diff));
    } else if (obs.mean_delta !== undefined && obs.mean_delta !== null) {
      parts.push('obs mean Δ=' + signed(obs.mean_delta));
    } else if (obs.direction) {
      parts.push('obs ' + obs.direction);
    }
    var counts = [];
    if (pr.n_paired !== undefined) counts.push(pr.n_paired + ' paired');
    if (pr.n_failed) counts.push(pr.n_failed + ' failed');
    if (pr.n_missing) counts.push(pr.n_missing + ' missing');
    if (counts.length) parts.push('(' + counts.join(', ') + ')');
    return parts.join(' · ');
  }

  function predicateBadge(pr) {
    if (!pr || pr.status === 'none' || !pr.rule) return null;
    var st = pr.status || 'unsupported';
    var badge = el('span', 'iprobe-pred iprobe-pred-' + st, st);
    badge.title = predicateSummaryText(pr) || st;
    return badge;
  }

  function cellText(cell) {
    if (!cell) return 'missing';
    if (cell.status === 'ok' && cell.value !== null && cell.value !== undefined) {
      return fmt(cell.value);
    }
    if (cell.status === 'missing') return 'missing';
    if (cell.status === 'missing_value') return 'null';
    return cell.status || 'failed';
  }

  function cellClass(cell) {
    if (!cell || cell.status === 'missing' || cell.status === 'missing_value') return 'iprobe-cell missing';
    if (cell.status !== 'ok') return 'iprobe-cell failed';
    return 'iprobe-cell ok';
  }

  // --- Shared-scale Small Multiples SVG + snapping discrete scrubber ---------

  function domainOf(yDomain) {
    if (!yDomain || !isFinite(yDomain.min) || !isFinite(yDomain.max)) {
      return { lo: 0, hi: 1, empty: true };
    }
    var lo = yDomain.min, hi = yDomain.max;
    if (hi <= lo) { lo -= 0.5; hi += 0.5; }
    var pad = (hi - lo) * 0.12;
    return { lo: lo - pad, hi: hi + pad, empty: false };
  }

  /* Build a Small Multiples SVG strip over discrete logged conditions on one
     shared y-scale. Each discrete condition gets its own framed tile; points
     are plotted strictly at logged values (never interpolated). */
  function buildProbeSmallMultiples(probe, activeIdx, onPick) {
    var conds = probe.conditions || [];
    var dom = domainOf(probe.y_domain);
    var n = conds.length;
    var padL = 34, tileW = Math.max(44, Math.min(72, Math.floor(310 / Math.max(1, n))));
    var gap = 5, topPad = 14, plotH = 54, botPad = 18;
    var W = padL + n * tileW + Math.max(0, n - 1) * gap + 6;
    var H = topPad + plotH + botPad;

    var yOf = function (v) {
      return topPad + (1 - (v - dom.lo) / (dom.hi - dom.lo)) * plotH;
    };

    var svg = svgEl('svg', {
      class: 'iprobe-sm-svg',
      viewBox: '0 0 ' + W + ' ' + H,
      role: 'img',
      'aria-label': 'Discrete condition small multiples for ' + probe.probe_id
    });

    // Shared Y-axis tick labels once on the left.
    if (!dom.empty) {
      [dom.hi, (dom.hi + dom.lo) / 2, dom.lo].forEach(function (tick) {
        var y = yOf(tick);
        var lbl = svgEl('text', {
          x: padL - 4, y: (y + 3).toFixed(1), 'text-anchor': 'end', class: 'iprobe-axis-lbl'
        });
        lbl.textContent = fmt(tick);
        svg.appendChild(lbl);
      });
    }

    var tileNodes = [];
    conds.forEach(function (c, idx) {
      var x0 = padL + idx * (tileW + gap);
      var g = svgEl('g', {
        class: 'iprobe-sm-tile' + (idx === activeIdx ? ' active' : '') + (c.is_control ? ' is-control' : ''),
        'data-cond-index': idx
      });
      g.style.cursor = 'pointer';
      g.addEventListener('click', function () { onPick(idx); });

      g.appendChild(svgEl('rect', {
        x: x0, y: topPad, width: tileW, height: plotH, rx: 2, class: 'iprobe-sm-frame'
      }));

      // Mean bar (horizontal tick) when finite.
      if (!dom.empty && c.mean_value !== null && c.mean_value !== undefined && isFinite(c.mean_value)) {
        var my = yOf(c.mean_value).toFixed(1);
        g.appendChild(svgEl('line', {
          x1: x0 + 4, y1: my, x2: x0 + tileW - 4, y2: my, class: 'iprobe-sm-mean'
        }));
      }

      // Individual logged case points inside this discrete tile (never connected across tiles).
      var rows = c.rows || [];
      var m = rows.length;
      rows.forEach(function (r, rIdx) {
        var cx = x0 + (m <= 1 ? tileW / 2 : 7 + (rIdx / (m - 1)) * (tileW - 14));
        if (r.status === 'ok' && r.value !== null && r.value !== undefined && isFinite(r.value) && !dom.empty) {
          var dot = svgEl('circle', {
            cx: cx.toFixed(1), cy: yOf(r.value).toFixed(1), r: '2.7',
            class: 'iprobe-sm-dot' + (c.is_control ? ' ctrl' : '')
          });
          var t = svgEl('title');
          t.textContent = r.case + (r.x ? ' · ' + r.x : '') + ' @ ' + c.label + ' = ' + fmt(r.value);
          dot.appendChild(t);
          g.appendChild(dot);
        } else {
          // Failed or missing row shown visibly at bottom of tile.
          var badY = topPad + plotH - 5;
          var mark = svgEl('text', {
            x: cx.toFixed(1), y: badY.toFixed(1), 'text-anchor': 'middle',
            class: 'iprobe-sm-bad ' + (r.status === 'missing' || r.status === 'missing_value' ? 'missing' : 'failed')
          });
          mark.textContent = (r.status === 'missing' || r.status === 'missing_value') ? '?' : '×';
          var bt = svgEl('title');
          bt.textContent = r.case + (r.x ? ' · ' + r.x : '') + ' @ ' + c.label + ': ' + r.status + (r.error ? ' (' + r.error + ')' : '');
          mark.appendChild(bt);
          g.appendChild(mark);
        }
      });

      // Condition label beneath tile.
      var clbl = svgEl('text', {
        x: (x0 + tileW / 2).toFixed(1), y: (topPad + plotH + 12).toFixed(1),
        'text-anchor': 'middle', class: 'iprobe-sm-lbl'
      });
      clbl.textContent = c.label.length > 10 ? c.label.slice(0, 9) + '…' : c.label;
      var fullTitle = svgEl('title');
      fullTitle.textContent = c.label + (c.is_control ? ' (control)' : '') +
        (c.mean_value !== null && c.mean_value !== undefined ? ' · mean ' + fmt(c.mean_value) : '') +
        (c.n_failed ? ' · ' + c.n_failed + ' failed' : '') +
        (c.n_missing ? ' · ' + c.n_missing + ' missing' : '');
      g.appendChild(fullTitle);
      g.appendChild(clbl);

      svg.appendChild(g);
      tileNodes.push(g);
    });

    return {
      svg: svg,
      setActive: function (idx) {
        tileNodes.forEach(function (node, i) { node.classList.toggle('active', i === idx); });
      }
    };
  }

  /* Snapping discrete scrubber + Small Multiples for one probe with >= 2 conditions. */
  function buildProbeScrubber(probe) {
    var conds = probe.conditions || [];
    if (conds.length < 2) return null;

    var wrap = el('div', 'iprobe-scrubber');
    var activeIdx = conds.length - 1;

    var sm = buildProbeSmallMultiples(probe, activeIdx, function (idx) { update(idx); });
    wrap.appendChild(sm.svg);

    var controls = el('div', 'iprobe-scrub-bar');
    var prevBtn = el('button', 'iprobe-step-btn', '◀');
    prevBtn.type = 'button';
    prevBtn.title = 'Previous logged condition';
    var range = document.createElement('input');
    range.type = 'range';
    range.className = 'iprobe-range';
    range.min = '0';
    range.max = String(conds.length - 1);
    range.step = '1';
    range.value = String(activeIdx);
    range.setAttribute('aria-label', 'Discrete condition scrubber for ' + probe.probe_id);
    var nextBtn = el('button', 'iprobe-step-btn', '▶');
    nextBtn.type = 'button';
    nextBtn.title = 'Next logged condition';
    var readout = el('span', 'iprobe-scrub-readout');

    controls.appendChild(prevBtn);
    controls.appendChild(range);
    controls.appendChild(nextBtn);
    controls.appendChild(readout);
    wrap.appendChild(controls);

    var ticks = el('div', 'iprobe-ticks');
    var tickBtns = conds.map(function (c, i) {
      var btn = el('button', 'iprobe-tick' + (c.is_control ? ' is-control' : ''), c.label);
      btn.type = 'button';
      btn.title = 'Snap to logged condition ' + c.label;
      btn.addEventListener('click', function () { update(i); });
      ticks.appendChild(btn);
      return btn;
    });
    wrap.appendChild(ticks);

    var detail = el('div', 'iprobe-scrub-detail');
    wrap.appendChild(detail);

    function update(nextIdx) {
      activeIdx = Math.max(0, Math.min(conds.length - 1, Math.round(nextIdx)));
      range.value = String(activeIdx);
      sm.setActive(activeIdx);
      tickBtns.forEach(function (b, i) {
        b.classList.toggle('active', i === activeIdx);
        b.setAttribute('aria-pressed', String(i === activeIdx));
      });
      prevBtn.disabled = activeIdx === 0;
      nextBtn.disabled = activeIdx === conds.length - 1;

      var c = conds[activeIdx];
      var summary = (activeIdx + 1) + '/' + conds.length + ' · ' + c.label +
        (c.is_control ? ' (control)' : '') +
        (c.mean_value !== null && c.mean_value !== undefined ? ' · mean ' + fmt(c.mean_value) : '');
      readout.textContent = summary;

      detail.textContent = '';
      var ctrl = conds.filter(function (item) { return item.is_control; })[0] || conds[0];
      var ctrlByKey = {};
      (ctrl && ctrl.rows || []).forEach(function (r) { ctrlByKey[r.case + '\u0000' + (r.x || '')] = r; });

      var tbl = el('table', 'drawer-table iprobe-table');
      var head = el('tr');
      var cols = c.is_control ? ['case', 'x', c.label, 'status'] : ['case', 'x', ctrl.label, c.label, 'Δ'];
      cols.forEach(function (h) { head.appendChild(el('th', null, h)); });
      tbl.appendChild(head);

      (c.rows || []).forEach(function (r) {
        var tr = el('tr', r.status === 'ok' ? '' : (r.status === 'missing' || r.status === 'missing_value' ? 'row-missing' : 'row-failed'));
        tr.appendChild(el('td', 'iprobe-case', r.case));
        tr.appendChild(el('td', 'iprobe-x', r.x || '—'));
        if (c.is_control) {
          tr.appendChild(el('td', cellClass(r), cellText(r)));
          var stTd = el('td', cellClass(r), r.status + (r.error ? ': ' + r.error : ''));
          tr.appendChild(stTd);
        } else {
          var cr = ctrlByKey[r.case + '\u0000' + (r.x || '')];
          tr.appendChild(el('td', cellClass(cr), cellText(cr)));
          var valTd = el('td', cellClass(r), cellText(r));
          if (r.error) valTd.title = r.error;
          tr.appendChild(valTd);
          var d = (r.status === 'ok' && cr && cr.status === 'ok' && r.value !== null && cr.value !== null)
            ? (r.value - cr.value) : null;
          tr.appendChild(el('td', 'iprobe-delta', d === null ? (r.status !== 'ok' ? r.status : '—') : signed(d)));
        }
        tbl.appendChild(tr);
      });
      detail.appendChild(tbl);
    }

    range.addEventListener('input', function () { update(Number(range.value)); });
    prevBtn.addEventListener('click', function () { update(activeIdx - 1); });
    nextBtn.addEventListener('click', function () { update(activeIdx + 1); });

    update(activeIdx);
    return wrap;
  }

  /* Shared-scale paired table for a single probe (compact overview of control vs
     primary intervention, or all conditions, with visible failed/missing rows). */
  function buildSingleProbeTable(probe) {
    var rows = probe.paired_rows || [];
    if (!rows.length) return el('p', 'drawer-faint', 'No rows logged in this probe.');
    var dom = domainOf(probe.y_domain);
    var ctrlLabel = probe.control_condition || 'control';
    var intLabel = probe.primary_intervention;

    var tbl = el('table', 'drawer-table iprobe-table');
    var head = el('tr');
    var cols = intLabel ? ['case', 'x', ctrlLabel, intLabel, 'Δ', 'scale'] : ['case', 'x', ctrlLabel, 'status'];
    cols.forEach(function (h) { head.appendChild(el('th', null, h)); });
    tbl.appendChild(head);

    rows.forEach(function (r) {
      var tr = el('tr', r.pair_status === 'ok' ? '' : ('row-' + r.pair_status));
      tr.appendChild(el('td', 'iprobe-case', r.case));
      tr.appendChild(el('td', 'iprobe-x', r.x || '—'));
      var cCell = r.conditions && r.conditions[ctrlLabel];
      var cTd = el('td', cellClass(cCell), cellText(cCell));
      if (cCell && cCell.error) cTd.title = cCell.error;
      tr.appendChild(cTd);
      if (intLabel) {
        var iCell = r.conditions && r.conditions[intLabel];
        var iTd = el('td', cellClass(iCell), cellText(iCell));
        if (iCell && iCell.error) iTd.title = iCell.error;
        tr.appendChild(iTd);
        tr.appendChild(el('td', 'iprobe-delta', r.delta === null || r.delta === undefined ? r.pair_status : signed(r.delta)));

        var barTd = el('td', 'iprobe-bar-cell');
        if (!dom.empty && (r.control_value !== null || r.intervention_value !== null)) {
          var track = el('span', 'iprobe-track');
          var pct = function (v) { return Math.max(0, Math.min(100, ((v - dom.lo) / (dom.hi - dom.lo)) * 100)); };
          if (r.control_value !== null && r.intervention_value !== null) {
            var p1 = pct(r.control_value), p2 = pct(r.intervention_value);
            var seg = el('span', 'iprobe-seg');
            seg.style.left = Math.min(p1, p2).toFixed(1) + '%';
            seg.style.width = Math.max(1.5, Math.abs(p2 - p1)).toFixed(1) + '%';
            track.appendChild(seg);
          }
          if (r.control_value !== null) {
            var m1 = el('span', 'iprobe-dot ctrl');
            m1.style.left = pct(r.control_value).toFixed(1) + '%';
            m1.title = ctrlLabel + ': ' + fmt(r.control_value);
            track.appendChild(m1);
          }
          if (r.intervention_value !== null) {
            var m2 = el('span', 'iprobe-dot int');
            m2.style.left = pct(r.intervention_value).toFixed(1) + '%';
            m2.title = intLabel + ': ' + fmt(r.intervention_value);
            track.appendChild(m2);
          }
          barTd.appendChild(track);
        } else {
          barTd.appendChild(el('span', 'drawer-faint', r.pair_status));
        }
        tr.appendChild(barTd);
      } else {
        tr.appendChild(el('td', 'drawer-faint', r.pair_status));
      }
      tbl.appendChild(tr);
    });
    return tbl;
  }

  function renderProbeCard(probe, openDefault, ctx) {
    var det = el('details', 'iprobe-card');
    if (openDefault) det.open = true;

    var sum = el('summary', 'iprobe-summary');
    sum.appendChild(scopeBadge(probe.scope));
    sum.appendChild(el('span', 'iprobe-id', probe.probe_id));
    if (probe.stage) sum.appendChild(el('span', 'iprobe-stage', probe.stage));
    var pendingWager = !!(Bench.sense && Bench.sense.isPendingProbeWager && Bench.sense.isPendingProbeWager(probe, ctx));
    var pBadge = pendingWager ? el('span', 'iprobe-pred', 'predict…') : predicateBadge(probe.predicate_result);
    if (pBadge) sum.appendChild(pBadge);
    if (probe.n_failed) sum.appendChild(el('span', 'iprobe-warn-pill failed', probe.n_failed + ' failed'));
    if (probe.n_missing) sum.appendChild(el('span', 'iprobe-warn-pill missing', probe.n_missing + ' missing'));
    det.appendChild(sum);

    var body = el('div', 'iprobe-body');
    var meta = el('div', 'iprobe-meta');
    if (probe.intervention || probe.control) {
      meta.appendChild(el('span', 'iprobe-meta-item',
        'intervention: ' + (probe.intervention || '—') + ' vs control: ' + (probe.control || '—')));
    }
    if (probe.held_fixed && probe.held_fixed.length) {
      meta.appendChild(el('span', 'iprobe-meta-item', 'held fixed: ' + probe.held_fixed.join(', ')));
    }
    if (probe.fixture_digest) {
      var fd = el('span', 'iprobe-meta-item iprobe-digest', shortDigest(probe.fixture_digest));
      fd.title = 'fixture_digest: ' + probe.fixture_digest;
      meta.appendChild(fd);
    }
    body.appendChild(meta);

    var pText = predicateSummaryText(probe.predicate_result);
    if (pText) {
      var pLine = el('p', 'iprobe-pred-line iprobe-pred-' + probe.predicate_result.status);
      pLine.appendChild(el('strong', null, probe.predicate_result.status.toUpperCase() + ': '));
      pLine.appendChild(document.createTextNode(pText));
      if (probe.predicate_result.preceded_outcome === true) {
        pLine.appendChild(el('span', 'iprobe-pre', 'pre-registered'));
      } else if (probe.predicate_result.preceded_outcome === false) {
        pLine.appendChild(el('span', 'iprobe-pre post', 'post-hoc'));
      }
      body.appendChild(pLine);
    }

    if (probe.has_scrubber) {
      var scrub = buildProbeScrubber(probe);
      if (scrub) body.appendChild(scrub);
    } else {
      body.appendChild(buildSingleProbeTable(probe));
    }

    det.appendChild(Bench.sense && Bench.sense.wrapProbe ? Bench.sense.wrapProbe(probe, body, ctx) : body);
    return det;
  }

  // --- Single-axis family discrete probe sweep scrubber ----------------------

  function renderFamilySweep(sweep, currentLaneId) {
    var pts = sweep.points || [];
    if (pts.length < 2) return null;

    var box = el('div', 'iprobe-family-sweep');
    var head = el('div', 'iprobe-sweep-head');
    head.appendChild(scopeBadge(sweep.scope));
    head.appendChild(el('span', 'iprobe-sweep-title',
      'Discrete sweep · ' + sweep.axis + ' (' + pts.length + ' logged lanes) · ' + sweep.probe_id));
    var fixedKeys = Object.keys(sweep.held_fixed || {});
    if (fixedKeys.length) {
      head.appendChild(el('span', 'drawer-faint', 'fixed: ' + fixedKeys.map(function (k) {
        return k + '=' + sweep.held_fixed[k];
      }).join(', ')));
    }
    box.appendChild(head);

    var activeIdx = 0;
    pts.forEach(function (pt, idx) { if (pt.lane_id === currentLaneId) activeIdx = idx; });

    // Small Multiples SVG strip across logged sibling lanes on shared y-scale.
    var dom = domainOf(sweep.y_domain);
    var n = pts.length;
    var padL = 34, tileW = Math.max(46, Math.min(72, Math.floor(310 / Math.max(1, n))));
    var gap = 5, topPad = 14, plotH = 48, botPad = 18;
    var W = padL + n * tileW + Math.max(0, n - 1) * gap + 6;
    var H = topPad + plotH + botPad;
    var yOf = function (v) { return topPad + (1 - (v - dom.lo) / (dom.hi - dom.lo)) * plotH; };

    var svg = svgEl('svg', {
      class: 'iprobe-sm-svg',
      viewBox: '0 0 ' + W + ' ' + H,
      role: 'img',
      'aria-label': 'Discrete single-axis sweep over ' + sweep.axis
    });
    if (!dom.empty) {
      [dom.hi, dom.lo].forEach(function (tick) {
        var lbl = svgEl('text', {
          x: padL - 4, y: (yOf(tick) + 3).toFixed(1), 'text-anchor': 'end', class: 'iprobe-axis-lbl'
        });
        lbl.textContent = fmt(tick);
        svg.appendChild(lbl);
      });
    }

    var tiles = [];
    pts.forEach(function (pt, idx) {
      var x0 = padL + idx * (tileW + gap);
      var g = svgEl('g', { class: 'iprobe-sm-tile' + (idx === activeIdx ? ' active' : '') });
      g.style.cursor = 'pointer';
      g.addEventListener('click', function () { update(idx); });
      g.appendChild(svgEl('rect', {
        x: x0, y: topPad, width: tileW, height: plotH, rx: 2, class: 'iprobe-sm-frame'
      }));
      var conds = pt.conditions || [];
      conds.forEach(function (c, cIdx) {
        if (dom.empty || c.mean_value === null || c.mean_value === undefined || !isFinite(c.mean_value)) return;
        var cx = x0 + (conds.length <= 1 ? tileW / 2 : 9 + (cIdx / (conds.length - 1)) * (tileW - 18));
        var dot = svgEl('circle', {
          cx: cx.toFixed(1), cy: yOf(c.mean_value).toFixed(1), r: '3',
          class: 'iprobe-sm-dot' + (c.is_control ? ' ctrl' : '')
        });
        g.appendChild(dot);
      });
      var lbl = svgEl('text', {
        x: (x0 + tileW / 2).toFixed(1), y: (topPad + plotH + 12).toFixed(1),
        'text-anchor': 'middle', class: 'iprobe-sm-lbl'
      });
      lbl.textContent = pt.axis_value;
      g.appendChild(lbl);
      svg.appendChild(g);
      tiles.push(g);
    });
    box.appendChild(svg);

    var bar = el('div', 'iprobe-scrub-bar');
    var prevBtn = el('button', 'iprobe-step-btn', '◀');
    prevBtn.type = 'button';
    var range = document.createElement('input');
    range.type = 'range';
    range.className = 'iprobe-range';
    range.min = '0';
    range.max = String(pts.length - 1);
    range.step = '1';
    range.value = String(activeIdx);
    range.setAttribute('aria-label', 'Discrete axis scrubber for ' + sweep.axis);
    var nextBtn = el('button', 'iprobe-step-btn', '▶');
    nextBtn.type = 'button';
    var readout = el('span', 'iprobe-scrub-readout');
    bar.appendChild(prevBtn);
    bar.appendChild(range);
    bar.appendChild(nextBtn);
    bar.appendChild(readout);
    box.appendChild(bar);

    var detail = el('div', 'iprobe-sweep-detail');
    box.appendChild(detail);

    function update(idx) {
      activeIdx = Math.max(0, Math.min(pts.length - 1, Math.round(idx)));
      range.value = String(activeIdx);
      tiles.forEach(function (t, i) { t.classList.toggle('active', i === activeIdx); });
      prevBtn.disabled = activeIdx === 0;
      nextBtn.disabled = activeIdx === pts.length - 1;

      var pt = pts[activeIdx];
      readout.textContent = sweep.axis + '=' + pt.axis_value + ' · ' + pt.lane_id +
        (pt.score !== null && pt.score !== undefined ? ' · score ' + fmt(pt.score) : '');

      detail.textContent = '';
      var info = el('div', 'iprobe-sweep-row');
      var st = pt.predicate_result && pt.predicate_result.status;
      if (st && st !== 'none') info.appendChild(el('span', 'iprobe-pred iprobe-pred-' + st, st));
      if (pt.mean_delta !== null && pt.mean_delta !== undefined) {
        info.appendChild(el('span', 'iprobe-delta', 'mean Δ ' + signed(pt.mean_delta)));
      }
      if (pt.max_abs_diff !== null && pt.max_abs_diff !== undefined) {
        info.appendChild(el('span', 'drawer-faint', 'max |Δ| ' + fmt(pt.max_abs_diff)));
      }
      if (pt.lane_id !== currentLaneId) {
        var openBtn = el('button', 'pair-btn', 'open ' + pt.lane_id);
        openBtn.type = 'button';
        openBtn.addEventListener('click', function () { Bench.set('selection', pt.lane_id); });
        info.appendChild(openBtn);
        if (currentLaneId && Bench.pair && Bench.pair.compare) {
          var cmpBtn = el('button', 'pair-btn', 'compare ↗');
          cmpBtn.type = 'button';
          cmpBtn.addEventListener('click', function () { Bench.pair.compare(currentLaneId, pt.lane_id); });
          info.appendChild(cmpBtn);
        }
      } else {
        info.appendChild(el('span', 'drawer-faint', '(this lane)'));
      }
      detail.appendChild(info);
    }

    range.addEventListener('input', function () { update(Number(range.value)); });
    prevBtn.addEventListener('click', function () { update(activeIdx - 1); });
    nextBtn.addEventListener('click', function () { update(activeIdx + 1); });
    update(activeIdx);
    return box;
  }

  // --- Detail Drawer section (Rung 3) ----------------------------------------

  function drawerSection(lane, projection) {
    var list = (lane && lane.probes) || [];
    var sweeps = (lane && lane.probe_sweeps) || [];
    if (!list.length && !sweeps.length) return null;

    var s = el('section', 'drawer-section iprobe-drawer');
    var h = el('h3', 'drawer-h', 'Interventional probes (Rung 3 · ' + list.length + ')');
    s.appendChild(h);

    list.forEach(function (probe, idx) {
      s.appendChild(renderProbeCard(probe, idx === 0, { lane_b: lane.id }));
    });

    sweeps.forEach(function (sw) {
      var swEl = renderFamilySweep(sw, lane.id);
      if (swEl) s.appendChild(Bench.sense && Bench.sense.wrapSweep ? Bench.sense.wrapSweep(sw, swEl, { lane_b: lane.id }) : swEl);
    });

    return s;
  }

  // --- Pair Comparison section (Rung 3, cross-lane A vs B) -------------------

  function buildPairProbeScrubber(item, aId, bId) {
    var conds = item.shared_conditions || [];
    if (conds.length < 2) return null;

    var wrap = el('div', 'iprobe-scrubber pair-iprobe-scrubber');
    var activeIdx = conds.length - 1;
    var rows = item.paired_rows || [];

    var controls = el('div', 'iprobe-scrub-bar');
    var prevBtn = el('button', 'iprobe-step-btn', '◀');
    prevBtn.type = 'button';
    var range = document.createElement('input');
    range.type = 'range';
    range.className = 'iprobe-range';
    range.min = '0';
    range.max = String(conds.length - 1);
    range.step = '1';
    range.value = String(activeIdx);
    range.setAttribute('aria-label', 'Paired discrete condition scrubber for ' + item.probe_id);
    var nextBtn = el('button', 'iprobe-step-btn', '▶');
    nextBtn.type = 'button';
    var readout = el('span', 'iprobe-scrub-readout');
    controls.appendChild(prevBtn);
    controls.appendChild(range);
    controls.appendChild(nextBtn);
    controls.appendChild(readout);
    wrap.appendChild(controls);

    var ticks = el('div', 'iprobe-ticks');
    var tickBtns = conds.map(function (c, i) {
      var btn = el('button', 'iprobe-tick', c);
      btn.type = 'button';
      btn.addEventListener('click', function () { update(i); });
      ticks.appendChild(btn);
      return btn;
    });
    wrap.appendChild(ticks);

    var tblBox = el('div', 'iprobe-scrub-detail');
    wrap.appendChild(tblBox);

    function update(idx) {
      activeIdx = Math.max(0, Math.min(conds.length - 1, Math.round(idx)));
      range.value = String(activeIdx);
      tickBtns.forEach(function (b, i) {
        b.classList.toggle('active', i === activeIdx);
        b.setAttribute('aria-pressed', String(i === activeIdx));
      });
      prevBtn.disabled = activeIdx === 0;
      nextBtn.disabled = activeIdx === conds.length - 1;
      var cond = conds[activeIdx];
      readout.textContent = (activeIdx + 1) + '/' + conds.length + ' · condition ' + cond;

      tblBox.textContent = '';
      var tbl = el('table', 'drawer-table iprobe-table');
      var head = el('tr');
      ['case', 'x', aId + ' (' + cond + ')', bId + ' (' + cond + ')', 'B−A'].forEach(function (h) {
        head.appendChild(el('th', null, h));
      });
      tbl.appendChild(head);
      rows.forEach(function (r) {
        var pairCell = r.by_condition && r.by_condition[cond];
        var ca = pairCell && pairCell.a;
        var cb = pairCell && pairCell.b;
        var tr = el('tr');
        tr.appendChild(el('td', 'iprobe-case', r.case));
        tr.appendChild(el('td', 'iprobe-x', r.x || '—'));
        tr.appendChild(el('td', cellClass(ca), cellText(ca)));
        tr.appendChild(el('td', cellClass(cb), cellText(cb)));
        tr.appendChild(el('td', 'iprobe-delta', pairCell && pairCell.diff !== null && pairCell.diff !== undefined ? signed(pairCell.diff) : '—'));
        tbl.appendChild(tr);
      });
      tblBox.appendChild(tbl);
    }

    range.addEventListener('input', function () { update(Number(range.value)); });
    prevBtn.addEventListener('click', function () { update(activeIdx - 1); });
    nextBtn.addEventListener('click', function () { update(activeIdx + 1); });
    update(activeIdx);
    return wrap;
  }

  function pairSection(p) {
    var payload = p && p.probes;
    if (!payload || !payload.items || !payload.items.length) return null;

    var s = el('section', 'pair-section iprobe-pair');
    s.appendChild(el('h4', 'pair-h', 'Interventional probes (Rung 3)'));

    payload.items.forEach(function (item) {
      var card = el('div', 'iprobe-pair-item status-' + item.status);
      var head = el('div', 'iprobe-pair-head');
      head.appendChild(scopeBadge(item.scope));
      head.appendChild(el('span', 'iprobe-id', item.probe_id));
      if (item.stage) head.appendChild(el('span', 'iprobe-stage', item.stage));
      if (item.predicate_transition) {
        head.appendChild(el('span', 'iprobe-trans trans-' + item.predicate_transition, item.predicate_transition));
      }
      card.appendChild(head);

      if (item.status === 'incompatible_fixture') {
        card.appendChild(el('p', 'pair-warn iprobe-incompat',
          'Not compared — ' + (item.message || 'incompatible fixture_digest') +
          ' (' + (p.a || 'A') + ': ' + shortDigest(item.fixture_digest_a) +
          ' vs ' + (p.b || 'B') + ': ' + shortDigest(item.fixture_digest_b) + ')'));
        s.appendChild(card);
        return;
      }

      if (item.status === 'cross_seal' || item.status === 'incompatible_conditions') {
        card.appendChild(el('p', 'drawer-faint', item.message || item.status));
        s.appendChild(card);
        return;
      }

      if (item.status === 'a_only' || item.status === 'b_only') {
        card.appendChild(el('p', 'drawer-faint', item.message || item.status));
        var onlyProbe = item.status === 'b_only' ? item.b : item.a;
        if (onlyProbe) card.appendChild(renderProbeCard(onlyProbe, false, { lane_a: p.a, lane_b: p.b }));
        s.appendChild(card);
        return;
      }

      // Compatible paired comparison (status === 'ok').
      var revealBox = el('div', 'iprobe-pair-body');
      var pa = item.a && item.a.predicate_result;
      var pb = item.b && item.b.predicate_result;
      if ((pa && pa.rule) || (pb && pb.rule)) {
        var predRow = el('div', 'iprobe-pair-pred');
        predRow.appendChild(el('span', 'drawer-faint', 'predicate: ' + ((pb && pb.rule) || (pa && pa.rule)) + ' · '));
        if (pa && pa.status !== 'none') {
          predRow.appendChild(el('span', 'iprobe-pred iprobe-pred-' + pa.status, (p.a || 'A') + ': ' + pa.status));
        }
        predRow.appendChild(document.createTextNode(' → '));
        if (pb && pb.status !== 'none') {
          predRow.appendChild(el('span', 'iprobe-pred iprobe-pred-' + pb.status, (p.b || 'B') + ': ' + pb.status));
        }
        revealBox.appendChild(predRow);
      }

      var scrub = buildPairProbeScrubber(item, p.a || 'A', p.b || 'B');
      if (scrub) {
        revealBox.appendChild(scrub);
      }
      var onlyA = item.only_a_conditions || [];
      var onlyB = item.only_b_conditions || [];
      if (onlyA.length || onlyB.length) {
        var unshared = [];
        if (onlyA.length) unshared.push((p.a || 'A') + ' only: ' + onlyA.join(', '));
        if (onlyB.length) unshared.push((p.b || 'B') + ' only: ' + onlyB.join(', '));
        revealBox.appendChild(el('p', 'iprobe-warn-line', 'Unshared conditions (missing on other lane): ' + unshared.join(' · ')));
      }
      if (!scrub && item.paired_rows && item.paired_rows.length) {
        var tbl = el('table', 'drawer-table iprobe-table');
        var thr = el('tr');
        ['case', 'x', (p.a || 'A') + ' Δ', (p.b || 'B') + ' Δ', 'Δ(B−A)'].forEach(function (h) {
          thr.appendChild(el('th', null, h));
        });
        tbl.appendChild(thr);
        item.paired_rows.forEach(function (r) {
          var tr = el('tr');
          tr.appendChild(el('td', 'iprobe-case', r.case));
          tr.appendChild(el('td', 'iprobe-x', r.x || '—'));
          tr.appendChild(el('td', r.a_status === 'ok' ? 'iprobe-cell ok' : 'iprobe-cell ' + r.a_status,
            r.a_delta === null ? r.a_status : signed(r.a_delta)));
          tr.appendChild(el('td', r.b_status === 'ok' ? 'iprobe-cell ok' : 'iprobe-cell ' + r.b_status,
            r.b_delta === null ? r.b_status : signed(r.b_delta)));
          tr.appendChild(el('td', 'iprobe-delta', r.delta_diff === null ? '—' : signed(r.delta_diff)));
          tbl.appendChild(tr);
        });
        revealBox.appendChild(tbl);
      }
      var probeForWager = item.b || item.a;
      card.appendChild(
        Bench.sense && Bench.sense.wrapProbe && probeForWager
          ? Bench.sense.wrapProbe(probeForWager, revealBox, { lane_a: p.a, lane_b: p.b })
          : revealBox
      );
      s.appendChild(card);
    });

    return s;
  }

  Bench.probes = {
    drawerSection: drawerSection,
    pairSection: pairSection,
    renderProbeCard: renderProbeCard
  };
})();
