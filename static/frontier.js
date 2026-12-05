/* frontier.js — ticket 03: light Frontier / Spine / holdout / guard marks.
   Everything shown here is derived by the daemon (bench.projection); this file
   only reads the projection's per-lane fields and decorates lane cards:
     lane.frontier, lane.leader, lane.spine, lane.overturned, lane.holdout_failed,
     lane.holdout {n_obs, failed, failed_guards, score}, lane.guard_results [...],
     lane.estimate.score {n_obs, min, max, source}, lane.ineligible_reasons.
   Ticket 06 owns the full visual treatment; keep this a decorator. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;

  /* Ticket 06: lanes are narrow strips now, so this decorator only sets
     classes (skins colour the tick, crown, spine rule and holdout mark; see
     lanes.js for the glyphs) and the off-Frontier reason. Saturated colour
     is reserved for exactly these states. */
  Bench.laneDecorators.push(function (card, lane) {
    if (lane.frontier) card.classList.add('on-frontier');
    if (lane.leader) card.classList.add('frontier-leader');
    if (lane.spine) card.classList.add('on-spine');
    if (lane.holdout_failed) card.classList.add('holdout-failed');
    if (lane.holdout && lane.holdout.n_obs) card.classList.add('has-holdout');
    if (lane.overturned) card.classList.add('overturned');
    if (lane.scored && lane.ineligible_reasons && lane.ineligible_reasons.length) {
      card.dataset.offFrontier = lane.ineligible_reasons.join(' ');
    }
  });

  Bench.on('slab:rendered', function (projection) {
    var spine = projection.spine;
    if (!spine) return;
    var host = document.getElementById('spine-summary');
    var wrap = document.getElementById('tools-spine-wrap');
    if (!host) return;
    var line = document.getElementById('spine-line');
    if (!line) {
      line = el('span', 'spine-line');
      line.id = 'spine-line';
      host.appendChild(line);
    }
    var text = spine.lane_ids.length ? spine.lane_ids.join(' → ') : '—';
    if (spine.overturned_from) text += '  (overturned from ' + spine.overturned_from + ')';
    line.textContent = text;
    line.classList.toggle('overturned', !!spine.overturned_from);
    if (wrap) wrap.hidden = !spine.lane_ids.length;
  });
})();
