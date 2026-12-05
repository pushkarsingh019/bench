/* honesty.js — ticket 13: Passive honesty overlays.
   Calm, non-reflowing overlays derived deterministically by the daemon
   (bench.honesty):
     * Baseline / Shortcut Twin: compact `≈.92` overlay on the lane strip,
       full `≈ <baseline> (r=0.92)` badge + pinned comparison reference in the
       Detail Drawer and Pair Card.
     * Wave Sibling Noise Band: muted neutral ink on Frontier ticks and pair
       scores whose gain sits inside the wave's sibling noise band, plus a
       compact Δ vs ε / sibling-band indicator.
     * Auto-LOSO single-slice alarm: compact `1-slice` pip on the lane strip
       (zero reflow) and default LOSO dropped aggregate in pair comparisons.
     * Devil's Advocate strip: deterministic counter-evidence rendered at the
       top of the Detail Drawer and Pair Comparison *before* agent-voice claims.

   All text goes in via textContent (Bench.el), never innerHTML. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var fmt = Bench.fmtScore;

  function signed(v) {
    if (v === null || v === undefined || !isFinite(v)) return '—';
    return (v > 0 ? '+' : v < 0 ? '−' : '±') + fmt(Math.abs(v));
  }

  function fmtR(r) {
    if (r === null || r === undefined || !isFinite(r)) return '—';
    return Number(r).toFixed(2);
  }

  function pct(share) {
    if (share === null || share === undefined || !isFinite(share)) return '—';
    return Math.round(share * 100) + '%';
  }

  // --- 1. Non-reflowing Slab lane overlays (Bench.laneDecorators) -----------

  Bench.laneDecorators.push(function (card, lane) {
    var bt = lane.baseline_twin;
    if (bt) {
      card.classList.add('baseline-twin');
      card.dataset.baselineTwin = bt.baseline_id;
      var badge = el('span', 'honesty-twin-badge', '≈');
      badge.title = 'Baseline twin: ≈ ' + bt.baseline_id + ' (r=' + fmtR(bt.r) +
        ' across ' + bt.shared_slices + ' slices; threshold ' + fmtR(bt.threshold) + ')';
      card.appendChild(badge);
    }

    var alarm = lane.single_slice_alarm;
    if (alarm) {
      card.classList.add('single-slice-alarm');
      card.dataset.losoSlice = alarm.dominant_slice;
      var pip = el('span', 'honesty-loso-pip' + (alarm.kills_gain ? ' kills' : ''));
      pip.title = '1-slice alarm: ' + alarm.dominant_slice + ' drives ' + pct(alarm.share) +
        ' of Δ vs ' + alarm.reference_id + '; dropping it leaves Δ ' + signed(alarm.dropped_delta) +
        ' (mean ' + fmt(alarm.dropped_score) + ')';
      var pips = card.querySelector('.lane-foot .pips');
      if (pips) pips.appendChild(pip);
      else card.appendChild(pip);
    }

    var nb = lane.noise_band;
    if (nb && nb.sub_noise_gain) {
      card.classList.add('sub-noise-gain');
      card.dataset.withinNoiseBand = 'true';
    }
  });

  // --- 2. Hover card honesty lines (before agent-voice claim) ---------------

  function hoverLines(container, lane) {
    var parts = [];
    if (lane.baseline_twin) {
      parts.push('≈ ' + lane.baseline_twin.baseline_id + ' (r=' + fmtR(lane.baseline_twin.r) + ')');
    }
    if (lane.single_slice_alarm) {
      var a = lane.single_slice_alarm;
      parts.push('1-slice: ' + a.dominant_slice + ' (' + pct(a.share) + ', drop Δ ' + signed(a.dropped_delta) + ')');
    }
    if (lane.noise_band && lane.noise_band.sub_noise_gain) {
      var nb = lane.noise_band;
      parts.push('within ' + (nb.wave_label || 'wave') + ' noise (±' + fmt(nb.band) + ', n=' + nb.n_siblings + ')');
    }
    if (parts.length) {
      container.appendChild(el('div', 'hc-line hc-honesty', parts.join(' · ')));
    }
  }

  // --- 3. Noise-band visual indicator --------------------------------------

  function noiseBandBar(nb) {
    if (!nb || nb.delta === null || nb.delta === undefined) return null;
    var wrap = el('div', 'honesty-noise' + (nb.within_noise_band ? ' within' : ' clear'));
    var absD = Math.abs(nb.delta);
    var refMax = Math.max(absD, nb.band || 0, nb.epsilon || 0, 1e-9);

    var meta = el('div', 'honesty-noise-text');
    var verdict = nb.sub_noise_gain ? 'inside wave noise'
      : nb.within_noise_band ? 'within noise band'
      : 'clears wave noise';
    var scope = (nb.wave_label || 'wave') + (nb.group ? ' · ' + nb.group : '');
    meta.appendChild(el('span', 'honesty-noise-verdict', verdict));
    meta.appendChild(el('span', 'honesty-noise-vals',
      'Δ ' + signed(nb.delta) + ' vs band ±' + fmt(nb.band) +
      (nb.epsilon ? ' · ε ' + fmt(nb.epsilon) : '') +
      ' (' + scope + ', n=' + nb.n_siblings + ', range ' + fmt(nb.range) + ')'));
    wrap.appendChild(meta);

    var track = el('div', 'honesty-noise-track');
    track.title = 'Sibling noise band (' + nb.metric + ' ' + fmt(nb.band) + ', half-range ' +
      fmt(nb.half_range) + ', MAD ' + fmt(nb.mad) + ') vs |Δ| ' + fmt(absD);
    var bandFill = el('span', 'honesty-noise-band');
    bandFill.style.width = Math.min(100, (100 * (nb.band || 0) / refMax)).toFixed(1) + '%';
    track.appendChild(bandFill);
    if (nb.epsilon > 0) {
      var epsTick = el('span', 'honesty-noise-eps');
      epsTick.style.left = Math.min(100, (100 * nb.epsilon / refMax)).toFixed(1) + '%';
      epsTick.title = 'Contract ε ' + fmt(nb.epsilon);
      track.appendChild(epsTick);
    }
    var dMark = el('span', 'honesty-noise-delta');
    dMark.style.left = Math.min(100, (100 * absD / refMax)).toFixed(1) + '%';
    track.appendChild(dMark);
    wrap.appendChild(track);
    return wrap;
  }

  // --- 4. Auto-LOSO dropped aggregate callout -------------------------------

  function losoBox(alarm) {
    if (!alarm) return null;
    var box = el('div', 'honesty-loso' + (alarm.kills_gain ? ' kills' : ''));
    var head = el('div', 'honesty-loso-head');
    head.appendChild(el('span', 'honesty-chip loso', '1-slice'));
    head.appendChild(el('span', 'honesty-loso-title',
      alarm.dominant_slice + ' accounts for ' + pct(alarm.share) + ' of Δ vs ' + alarm.reference_id));
    box.appendChild(head);
    var detail = 'Without ' + alarm.dominant_slice + ': Δ ' + signed(alarm.dropped_delta) +
      ' · mean ' + fmt(alarm.dropped_score) + ' (' + alarm.dropped_outcome + ')';
    if (alarm.drops_below_guard && alarm.failed_guards && alarm.failed_guards.length) {
      detail += ' · breaks guard ' + alarm.failed_guards.join(', ');
    }
    var line = el('div', 'honesty-loso-detail', detail);
    box.appendChild(line);
    box.addEventListener('mouseenter', function () { Bench.set('hoverSlice', alarm.dominant_slice); });
    box.addEventListener('mouseleave', function () {
      if (Bench.state.hoverSlice === alarm.dominant_slice) Bench.set('hoverSlice', null);
    });
    return box;
  }

  // --- 5. Devil's Advocate Strip (Drawer & Pair Card) -----------------------

  function baselinePinRow(laneId, bt) {
    var row = el('div', 'da-pin');
    row.appendChild(el('span', 'honesty-chip twin', '≈ ' + bt.baseline_id + ' (r=' + fmtR(bt.r) + ')'));
    var actions = el('span', 'da-pin-actions');
    if (Bench.pair && laneId && laneId !== bt.baseline_id) {
      var cmp = el('button', 'pair-btn da-btn', 'compare vs ' + bt.baseline_id + ' ↗');
      cmp.type = 'button';
      cmp.title = 'Compare ' + laneId + ' against its pinned baseline twin ' + bt.baseline_id;
      cmp.addEventListener('click', function () { Bench.pair.compare(laneId, bt.baseline_id); });
      actions.appendChild(cmp);
    }
    if (Bench.drawer) {
      var open = el('button', 'pair-btn da-btn', 'open baseline');
      open.type = 'button';
      open.title = 'Open baseline lane ' + bt.baseline_id;
      open.addEventListener('click', function () { Bench.drawer.select(bt.baseline_id); });
      actions.appendChild(open);
    }
    row.appendChild(actions);
    return row;
  }

  function buildStrip(items, opts) {
    opts = opts || {};
    var bt = opts.baselineTwin || null;
    var nb = opts.noiseBand || null;
    var alarm = opts.singleSliceAlarm || null;
    var laneId = opts.laneId || null;
    if ((!items || !items.length) && !bt && !alarm) return null;

    var top = items && items.length ? items[0] : null;
    var strip = el('section', 'da-strip' + (opts.compact ? ' pair-da' : '') + (top ? ' sev-' + top.severity : ''));
    strip.setAttribute('aria-label', 'Counter-evidence');

    var head = el('div', 'da-head');
    head.appendChild(el('span', 'da-label', 'Counter-evidence'));
    var badges = el('span', 'da-badges');
    if (bt) badges.appendChild(el('span', 'honesty-chip twin', '≈ ' + bt.baseline_id + ' (r=' + fmtR(bt.r) + ')'));
    if (alarm) badges.appendChild(el('span', 'honesty-chip loso' + (alarm.kills_gain ? ' kills' : ''), '1-slice'));
    if (nb && nb.sub_noise_gain) badges.appendChild(el('span', 'honesty-chip noise', 'within noise'));
    head.appendChild(badges);
    strip.appendChild(head);

    if (items && items.length) {
      var list = el('ul', 'da-list');
      items.forEach(function (item, idx) {
        var li = el('li', 'da-item da-' + item.kind + ' sev-' + item.severity + (idx === 0 ? ' primary' : ''));
        li.appendChild(el('span', 'da-item-title', item.title + ': '));
        li.appendChild(el('span', 'da-item-text', item.summary));
        var sliceName = item.detail && (item.detail.dominant_slice || item.detail.slice);
        if (sliceName) {
          li.classList.add('has-slice');
          li.addEventListener('mouseenter', function () { Bench.set('hoverSlice', sliceName); });
          li.addEventListener('mouseleave', function () {
            if (Bench.state.hoverSlice === sliceName) Bench.set('hoverSlice', null);
          });
        }
        list.appendChild(li);
      });
      strip.appendChild(list);
    }

    if (bt && !opts.hideBaselinePin) {
      strip.appendChild(baselinePinRow(laneId, bt));
    }
    if (opts.includeNoiseBar && nb && nb.delta !== null && nb.delta !== undefined) {
      var bar = noiseBandBar(nb);
      if (bar) strip.appendChild(bar);
    }
    return strip;
  }

  function drawerStrip(lane) {
    if (!lane) return null;
    return buildStrip(lane.devils_advocate || [], {
      laneId: lane.id,
      baselineTwin: lane.baseline_twin,
      noiseBand: lane.noise_band,
      singleSliceAlarm: lane.single_slice_alarm,
      includeNoiseBar: true
    });
  }

  function pairStrip(p) {
    if (!p) return null;
    return buildStrip(p.devils_advocate || [], {
      laneId: p.b,
      baselineTwin: p.baseline_twin,
      noiseBand: p.noise_band,
      singleSliceAlarm: p.single_slice_alarm,
      compact: true,
      hideBaselinePin: p.baseline_twin && p.a === p.baseline_twin.baseline_id
    });
  }

  function enhancePairScore(scoreEl, p) {
    if (!scoreEl || !p) return null;
    var nb = p.noise_band;
    if (nb && nb.sub_noise_gain) {
      scoreEl.classList.add('sub-noise-gain');
    }
    return nb && nb.delta !== null && nb.delta !== undefined ? noiseBandBar(nb) : null;
  }

  function appendPairHonesty(container, p) {
    if (!container || !p) return;
    var box = losoBox(p.single_slice_alarm);
    if (box) container.appendChild(box);
  }

  function appendCompactHonesty(box, p) {
    if (!box || !p) return;
    if (p.noise_band && p.noise_band.delta !== null && p.noise_band.delta !== undefined) {
      var nb = noiseBandBar(p.noise_band);
      if (nb) box.appendChild(nb);
    }
    var lb = losoBox(p.single_slice_alarm);
    if (lb) box.appendChild(lb);
  }

  Bench.honesty = {
    drawerStrip: drawerStrip,
    pairStrip: pairStrip,
    enhancePairScore: enhancePairScore,
    appendPairHonesty: appendPairHonesty,
    appendCompactHonesty: appendCompactHonesty,
    hoverLines: hoverLines,
    noiseBandBar: noiseBandBar,
    losoBox: losoBox
  };
})();
