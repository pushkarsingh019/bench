/* hover.js — ticket 06: Slice hover across the whole Slab, and the hover card.

   Slice hover is shared state: hovering a Band (or a legend chip, or, from
   ticket 09, a slice in the Lens) sets Bench.state.hoverSlice; this file
   answers 'state:hoverSlice' with ONE injected style rule, so the highlight
   reaches every lane and Wave column on the Slab, survives live updates and
   works at both zoom levels:
     .band[data-slice=S]      drawn dark and thick, every other Band faded
     .wc-slice[data-slice=S]  that Slice's range in each overview column
     .lane[data-missing~=S]   lanes that never reported S show ∅ (missing, not zero)

   The hover card (#hovercard) shows the lane under the pointer: id, score,
   Wave, family -> Tier, eval ordinal, guard status, and its claim, in the
   agent voice (.lane-claim.agent-voice; ticket 07 restyles it). All text goes
   in through textContent. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;

  var style = null, card = null, clearTimer = null;

  function rule(name) {
    if (!style) {
      style = document.createElement('style');
      style.id = 'slice-hover-rule';
      document.head.appendChild(style);
    }
    if (name === null || name === undefined) { style.textContent = ''; return; }
    var q = '"' + CSS.escape(name) + '"';
    style.textContent =
      '#slab .band { opacity: 0.18; }\n' +
      '#slab .band[data-slice=' + q + '] { opacity: 1; z-index: 2; }\n' +
      '#slab .band[data-slice=' + q + ']::before { background: var(--band-hot); height: 3px; top: 1.5px; }\n' +
      '#slab .wc-slice[data-slice=' + q + '] { display: block; }\n' +
      '#slab .wave-cell .wc-spread { opacity: 0.35; }\n' +
      '#slab .lane[data-missing~=' + q + '] .missing-mark { display: block; }\n' +
      '.slice-chip[data-slice=' + q + '] { background: var(--ink); color: var(--paper); border-color: var(--ink); }\n';
  }

  Bench.on('state:hoverSlice', function (change) { rule(change.value); });

  function setSlice(name) {
    if (clearTimer) { clearTimeout(clearTimer); clearTimer = null; }
    Bench.set('hoverSlice', name);
  }

  function clearSoon() {
    if (clearTimer) clearTimeout(clearTimer);
    clearTimer = setTimeout(function () { clearTimer = null; Bench.set('hoverSlice', null); }, 120);
  }

  // --- the hover card ---------------------------------------------------------

  function hovercard() {
    if (!card) {
      card = el('div', 'hovercard');
      card.id = 'hovercard';
      card.hidden = true;
      card.setAttribute('role', 'tooltip');
      document.body.appendChild(card);
    }
    return card;
  }

  function line(cls, text) { return el('div', 'hc-line ' + cls, text); }

  function fillLane(lane, slice) {
    var c = hovercard();
    c.textContent = '';
    c.appendChild(el('div', 'hc-id', lane.id));
    var s = lane.estimate && lane.estimate.score;
    var score = lane.scored ? 'score ' + Bench.fmtScore(lane.score) +
      (s && s.n_obs > 1 ? '  (n=' + s.n_obs + ', ' + Bench.fmtScore(s.min) + '–' + Bench.fmtScore(s.max) + ')' : '') +
      (s && s.source === 'recheck' ? '  rechecked' : '') : 'unscored (takes an entry, no eval)';
    c.appendChild(line('hc-score', score));
    if (slice) {
      var v = (lane.slices || {})[slice];
      c.appendChild(line('hc-slice', 'slice ' + slice + ': ' + (typeof v === 'number' ? Bench.fmtScore(v) : 'missing')));
    }
    c.appendChild(line('hc-meta', '#' + lane.entry_index + ' · ' + (lane.wave_label || '—') + ' · ' + (lane.family || 'no family') + ' → ' + (lane.tier || 'unsorted') +
      (lane.eval_ordinal ? ' · eval ' + lane.eval_ordinal : '')));
    var flags = [];
    if (lane.leader) flags.push('Frontier leader');
    else if (lane.frontier) flags.push('on the Frontier');
    if (lane.spine) flags.push('Spine');
    if (lane.guard_status === 'fail') flags.push('guard fail');
    if (lane.holdout_failed) flags.push('holdout failed');
    if (lane.overturned) flags.push('overturned');
    if (lane.stale_seal) flags.push('stale seal');
    if (lane.over_budget) flags.push('past the Budget');
    if (flags.length) c.appendChild(line('hc-flags', flags.join(' · ')));
    if (Bench.asOf) Bench.asOf.hoverLines(c, lane);  // ticket 07: the lane as of entry k
    if (Bench.honesty) Bench.honesty.hoverLines(c, lane);  // ticket 13: passive honesty summary
    if (Bench.comments) Bench.comments.hoverLines(c, lane);  // ticket 11: Comments anchored here
    if (lane.claim) c.appendChild(el('div', 'hc-claim lane-claim agent-voice', lane.claim));
    c.hidden = false;
  }

  function fillCell(cellEl) {
    var p = Bench.state.projection;
    var seg = p && p.waves[Number(cellEl.dataset.seg)];
    if (!seg) return;
    var tier = cellEl.dataset.tier;
    var stats = seg.by_tier[tier];
    var c = hovercard();
    c.textContent = '';
    c.appendChild(el('div', 'hc-id', seg.label + (seg.continued ? '′ (continued)' : '') + ' · ' + tier));
    c.appendChild(line('hc-score', 'best ' + Bench.fmtScore(stats.best) + (stats.best_lane ? '  ' + stats.best_lane : '')));
    if (stats.score_range) c.appendChild(line('hc-meta', 'scores ' + Bench.fmtScore(stats.score_range.min) + ' … ' + Bench.fmtScore(stats.score_range.max)));
    if (stats.slice_spread) c.appendChild(line('hc-meta', 'slices ' + Bench.fmtScore(stats.slice_spread.min) + ' … ' + Bench.fmtScore(stats.slice_spread.max)));
    var slice = Bench.state.hoverSlice;
    if (slice) {
      var r = (stats.by_slice || {})[slice];
      c.appendChild(line('hc-slice', 'slice ' + slice + ': ' + (r ? Bench.fmtScore(r.min) + ' … ' + Bench.fmtScore(r.max) : 'missing')));
    }
    c.appendChild(line('hc-meta', stats.lane_count + ' lane' + (stats.lane_count === 1 ? '' : 's') + ' (' + stats.scored_count + ' scored)' +
      ' · entries ' + seg.first_entry + '–' + seg.last_entry));
    if (stats.violations.length) c.appendChild(line('hc-flags', stats.violations.length + ' violation' + (stats.violations.length === 1 ? '' : 's') + ': ' +
      stats.violations.map(function (v) { return v.lane_id; }).join(', ')));
    c.appendChild(line('hc-hint', 'click to open its lanes'));
    c.hidden = false;
  }

  function place(event) {
    var c = hovercard();
    if (c.hidden) return;
    var x = event.clientX + 14, y = event.clientY + 16;
    var w = c.offsetWidth, h = c.offsetHeight;
    if (x + w > window.innerWidth - 8) x = event.clientX - w - 14;
    if (y + h > window.innerHeight - 8) y = event.clientY - h - 12;
    c.style.left = Math.max(4, x) + 'px';
    c.style.top = Math.max(4, y) + 'px';
  }

  function hide() { if (card) card.hidden = true; }

  function onOver(event) {
    var band = event.target.closest('.band[data-slice], .slice-chip[data-slice]');
    if (band) setSlice(band.dataset.slice);
    var laneEl = event.target.closest('.lane[data-lane-id]');
    if (laneEl) {
      var lane = Bench.laneById(laneEl.dataset.laneId);
      if (lane) { fillLane(lane, band ? band.dataset.slice : Bench.state.hoverSlice); place(event); }
      return;
    }
    var cell = event.target.closest('.wave-cell');
    if (cell) { fillCell(cell); place(event); return; }
    hide();
  }

  function onOut(event) {
    var band = event.target.closest('.band[data-slice], .slice-chip[data-slice]');
    var to = event.relatedTarget && event.relatedTarget.closest ? event.relatedTarget : null;
    if (band && !(to && to.closest('.band[data-slice], .slice-chip[data-slice]'))) clearSoon();
    if (!to || !to.closest('#slab .lane, #slab .wave-cell')) hide();
  }

  function wire() {
    var slab = document.getElementById('slab');
    if (slab) {
      slab.addEventListener('mouseover', onOver);
      slab.addEventListener('mouseout', onOut);
      slab.addEventListener('mousemove', place);
    }
    var summary = document.getElementById('slice-summary');
    if (summary) {
      summary.addEventListener('mouseover', function (event) {
        var chip = event.target.closest('.slice-chip[data-slice]');
        if (chip) setSlice(chip.dataset.slice);
      });
      summary.addEventListener('mouseout', function (event) {
        var chip = event.target.closest('.slice-chip[data-slice]');
        var to = event.relatedTarget && event.relatedTarget.closest ? event.relatedTarget : null;
        if (chip && !(to && to.closest('.slice-chip[data-slice]'))) clearSoon();
      });
    }
    window.addEventListener('scroll', hide, true);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();

  /* Ticket 09: the Lens shows the same lane hover card for a point. */
  function showLane(lane, slice, event) { fillLane(lane, slice); place(event); }

  Bench.hover = { setSlice: setSlice, hide: hide, showLane: showLane };
})();
