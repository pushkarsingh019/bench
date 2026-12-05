/* verdicts.js — ticket 10: verdict stamps on lanes, the drawer's Verdict
   section, and the Tier labels' "Cut tier" gesture.

   Every verdict is decided by the daemon at log time (bench.directives.judge)
   and read here from the projection's lane fields: verdict, verdict_reasons,
   pre_cut_ticket, undeclared_kin_of, ticket, ticket_valid.

   Marks (Bench.marks, source 'verdicts'; both zoom levels, the Lens too):
     verdict-violated      POLICY_VIOLATION or SEAL_DRIFT
     verdict-unverifiable  orphan / unknown parent under a Cut, or undeclared kin
     pre-cut-ticket        verified, grandfathered by a Ticket older than a Cut
     undeclared-kin        --src too similar to a Cut lane's snapshot
   Wave columns get some-<cls> / all-<cls> (core.js).

   Reasons, ids and ticket names are data: textContent only. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;

  var LABEL = {
    violated: 'violated',
    unverifiable: 'unverifiable',
    verified: 'verified'
  };

  function classesFor(lane) {
    var out = [];
    if (lane.verdict === 'violated') out.push('verdict-violated');
    if (lane.verdict === 'unverifiable') out.push('verdict-unverifiable');
    if (lane.pre_cut_ticket && lane.pre_cut_ticket.length) out.push('pre-cut-ticket');
    if (lane.undeclared_kin_of) out.push('undeclared-kin');
    return out;
  }

  function markAll(projection) {
    var map = {};
    (projection.lanes || []).forEach(function (lane) {
      var cls = classesFor(lane);
      if (cls.length) map[lane.id] = cls;
    });
    if (Object.keys(map).length) Bench.marks.set('verdicts', map);
    else Bench.marks.clear('verdicts');
  }

  /* A tooltip on the stamp itself (the lane strip is narrow). */
  Bench.laneDecorators.push(function (card, lane) {
    var cls = classesFor(lane);
    if (!cls.length) return;
    var parts = ['verdict ' + (LABEL[lane.verdict] || lane.verdict)];
    (lane.verdict_reasons || []).forEach(function (r) { parts.push(r.code + ': ' + (r.detail || '')); });
    card.dataset.verdict = parts.join('\n');
  });

  // --- the drawer's Verdict section ------------------------------------------------

  function verdictSection(lane) {
    var reasons = (lane.verdict_reasons || []).filter(function (r) { return r.code !== 'PRE_CUT_TICKET'; });
    var hasFlag = (lane.verdict && lane.verdict !== 'verified') ||
      (lane.pre_cut_ticket && lane.pre_cut_ticket.length) ||
      !!lane.undeclared_kin_of ||
      reasons.length > 0;
    if (!hasFlag) return null;
    var s = el('section', 'drawer-section verdict-section');
    s.appendChild(el('h3', 'drawer-h', 'Verdict'));
    var head = el('p', 'verdict-line');
    head.appendChild(el('span', 'verdict-stamp ' + (lane.verdict || 'verified'), LABEL[lane.verdict] || lane.verdict));
    if (lane.pre_cut_ticket && lane.pre_cut_ticket.length) {
      var b = el('span', 'verdict-badge pre-cut', 'pre_cut_ticket ' + lane.pre_cut_ticket.join(', '));
      b.title = 'grandfathered: its Ticket predates ' + lane.pre_cut_ticket.join(', ') + '; lanes descending from it are still blocked';
      head.appendChild(b);
    }
    if (lane.undeclared_kin_of) {
      var k = lane.undeclared_kin_of;
      head.appendChild(el('span', 'verdict-badge kin', 'undeclared_kin_of ' + k.lane_id + ' (' + k.directive_id + ', ' +
        Number(k.similarity).toFixed(2) + ')'));
    }
    s.appendChild(head);
    if (reasons.length) {
      var ul = el('ul', 'verdict-reasons');
      reasons.forEach(function (r) {
        var li = el('li', 'reason ' + String(r.code || '').toLowerCase());
        li.appendChild(el('span', 'reason-code', r.code));
        li.appendChild(el('span', 'reason-detail', r.detail || ''));
        ul.appendChild(li);
      });
      s.appendChild(ul);
    }
    var facts = [];
    if (lane.ticket) facts.push('ticket ' + lane.ticket + (lane.ticket_valid === false ? ' (did not bind this candidate)' : ''));
    if (lane.verdict_rev !== undefined && lane.verdict_rev !== null) facts.push('judged at directive_rev ' + lane.verdict_rev);
    if (facts.length) s.appendChild(el('p', 'drawer-note', facts.join(' · ')));
    return s;
  }

  function placeSection() {
    var drawer = document.getElementById('drawer');
    var id = Bench.state.selection;
    var old = drawer && drawer.querySelector('.verdict-section');
    if (old) old.remove();
    if (!drawer || drawer.hidden || !id) return;
    var lane = Bench.laneById(id);
    if (!lane) return;
    var section = verdictSection(lane);
    if (!section) return;
    var slot = drawer.querySelector('.drawer-steer-slot');
    if (slot) { slot.insertBefore(section, slot.firstChild); return; }
    var claim = drawer.querySelector('.drawer-claim');
    if (claim && claim.parentNode === drawer) drawer.insertBefore(section, claim.nextSibling);
    else drawer.appendChild(section);
  }

  // --- Tier labels: draft a Cut on a Tier ---------------------------------------------

  function tierButtons(projection) {
    var groups = {};
    (projection.tiers || []).forEach(function (t) { groups[t.name] = t; });
    Array.prototype.forEach.call(document.querySelectorAll('#slab .slab-row.tier[data-tier]'), function (row) {
      var label = row.querySelector('.row-label');
      if (!label) return;
      var tier = groups[row.dataset.tier];
      var btn = label.querySelector('.tier-cut');
      if (!tier || !(tier.families || []).length) { if (btn) btn.remove(); return; }
      if (!btn) {
        btn = el('button', 'tier-cut', 'Cut tier');
        btn.type = 'button';
        btn.addEventListener('click', function (event) {
          event.stopPropagation();
          Bench.drafts.addCutTier(row.dataset.tier);
        });
        label.appendChild(btn);
      }
      btn.title = 'Draft a Cut on the exact families this Tier holds (' + tier.families.join(', ') +
        '); they are frozen into the Cut at Send';
    });
  }

  Bench.on('slab:loaded', markAll);
  Bench.on('slab:rendered', tierButtons);
  Bench.on('selection:changed', placeSection);
  Bench.on('state:drafts', placeSection);
})();
