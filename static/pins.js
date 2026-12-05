/* pins.js — ticket 11: drafting Pins, Pin marks, and the drawer's Steer section.

   A Pin draft: {draft_id, type: 'pin', parents: [id, ...]} — one parent
   prioritizes it, two or more ask for a recombination. The daemon stamps
   the deadline at Send (bench.pins); its status (open,
   satisfied_pending_check, overdue, resolved) is derived from the lanes and
   read here from the projection (directives_all[].pin_status, .obligation).

   Gestures act on shared state, so the Slab and the Lens draft alike:
     p        Pin the selected lane; with a pair lane set (shift-click a second
              lane), Pin both (recombine). Again on the same set un-drafts it.
     P        (shift+p) add the selected lane to the latest Pin draft
   The tray's Pin chip also offers "+ <selection>", and the drawer's Steer
   section has the same buttons.

   A Pin whose parent is reached by an active Cut (the parent is a Cut lane,
   in a Cut family, or descends from one) can only be met by a violating
   lane: its draft chip warns at draft time.

   Marks (Bench.marks, stable class names; the Lens mirrors them):
     source 'pin-drafts'  draft-pin       parents of drafted Pins
     source 'pins'        pin-parent      parents of active Pins
                          pin-overdue     parents of overdue active Pins
                          pin-met         parents of active Pins pending the user's check
                          pin-satisfier   the lane that satisfied an active Pin
   Lane ids and notes are data: textContent only. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;

  function projection() { return Bench.state.projection; }

  function pinDrafts() { return Bench.state.drafts.filter(function (d) { return d.type === 'pin'; }); }

  function sameSet(a, b) {
    if (a.length !== b.length) return false;
    return a.every(function (x) { return b.indexOf(x) >= 0; });
  }

  function findDraft(parents) {
    return pinDrafts().filter(function (d) { return sameSet(d.parents || [], parents); })[0] || null;
  }

  /* Draft (or un-draft) a Pin on exactly these parents. */
  function toggle(parents) {
    parents = parents.filter(function (id, i) { return id && Bench.laneById(id) && parents.indexOf(id) === i; });
    if (!parents.length) return false;
    var existing = findDraft(parents);
    if (existing) { Bench.drafts.remove(existing.draft_id); return true; }
    Bench.drafts.add({ type: 'pin', parents: parents });
    return true;
  }

  /* Add a lane to the latest Pin draft (a new single-parent Pin if none). */
  function extend(id, draftId) {
    if (!id || !Bench.laneById(id)) return false;
    var drafts = pinDrafts();
    var target = draftId ? drafts.filter(function (d) { return d.draft_id === draftId; })[0] : drafts[drafts.length - 1];
    if (!target) return toggle([id]);
    if ((target.parents || []).indexOf(id) >= 0) return false;
    if ((target.parents || []).length >= 8) return false;
    Bench.drafts.update(target.draft_id, { parents: (target.parents || []).concat([id]) });
    return true;
  }

  function currentParents() {
    var sel = Bench.state.selection, pair = Bench.state.pair;
    if (!sel) return [];
    return pair && pair !== sel && Bench.laneById(pair) ? [sel, pair] : [sel];
  }

  // --- active Cuts reaching a parent (same predicate as bench.directives.cut_hits) ----

  function activeCuts() {
    var p = projection();
    return ((p && p.directives_all) || []).filter(function (d) { return d.type === 'cut' && d.status === 'active'; });
  }

  /* Active Cuts (by id) and Cuts still in the draft tray ('drafted Cut on ...'),
     as {label, lanes, families}; a drafted Tier Cut uses the families the
     Tier holds now. */
  function cutTargets() {
    var p = projection();
    var tiers = {};
    ((p && p.tiers) || []).forEach(function (t) { tiers[t.name] = t.families || []; });
    var out = activeCuts().map(function (c) {
      return { label: c.id, lanes: c.targets.lanes, families: c.targets.families };
    });
    Bench.state.drafts.forEach(function (d) {
      if (d.type !== 'cut') return;
      var fams = (d.families || []).concat(d.tier !== undefined ? tiers[d.tier] || [] : []);
      out.push({ label: 'drafted Cut on ' + (d.tier !== undefined ? 'tier ' + d.tier : (d.lanes || []).join(', ')),
        lanes: d.lanes || [], families: fams });
    });
    return out;
  }

  function cutsReaching(parents) {
    var cuts = cutTargets();
    if (!cuts.length) return [];
    var seen = {}, stack = parents.slice(), ancestors = [];
    while (stack.length) {
      var id = stack.shift();
      if (seen[id]) continue;
      seen[id] = true;
      ancestors.push(id);
      var lane = Bench.laneById(id);
      if (lane) (lane.parents || []).forEach(function (pid) { stack.push(pid); });
    }
    return cuts.filter(function (c) {
      return ancestors.some(function (id) {
        var lane = Bench.laneById(id);
        return c.lanes.indexOf(id) >= 0 ||
          (lane && lane.family !== null && lane.family !== undefined && c.families.indexOf(lane.family) >= 0);
      });
    }).map(function (c) { return c.label; });
  }

  // --- how Pins read in the tray ----------------------------------------------

  function verb(parents) { return parents.length > 1 ? 'Recombine' : 'Pin'; }

  Bench.drafts.kinds.pin = function (d) {
    var parents = d.parents || [];
    var cuts = cutsReaching(parents);
    var sel = Bench.state.selection;
    var action = sel && parents.indexOf(sel) < 0 && parents.length < 8 && Bench.laneById(sel) ? {
      label: '+ ' + sel, title: 'Add the selected lane ' + sel + ' to this Pin (recombine)',
      run: function () { extend(sel, d.draft_id); }
    } : null;
    return {
      verb: verb(parents),
      action: action,
      what: parents.join(' + '),
      warn: cuts.length ? 'under ' + cuts.map(function (c) { return /^D\d+$/.test(c) ? 'Cut ' + c : c; }).join(', ') : null,
      title: (parents.length > 1 ? 'Ask for one lane declaring all of ' + parents.join(', ') + ' as direct parents'
        : 'Ask for a lane declaring ' + parents[0] + ' as a direct parent') +
        '; due by the next Wave (or within 5 evals when ungrouped), stamped at Send' +
        (cuts.length ? '\nWarning: ' + cuts.join(', ') + ' reaches this parent, so any child would be violated ' +
          '(only a grandfathered lane could satisfy this Pin)' : '')
    };
  };

  function deadlineText(dl) {
    if (!dl) return 'no deadline';
    if (dl.by === 'wave') return 'due W' + dl.due_wave;
    if (dl.by === 'eval') return 'due eval ' + dl.due_eval;
    return 'no deadline';
  }

  function stateText(d) {
    var ob = d.obligation || {};
    if (d.pin_status === 'resolved') return { text: 'resolved', cls: 'resolved' };
    if (d.pin_status === 'satisfied_pending_check') {
      return { text: 'met by ' + ob.satisfied_by + (ob.late ? ' (late)' : '') + ' · check', cls: 'met' };
    }
    if (d.pin_status === 'overdue') return { text: 'overdue', cls: 'overdue' };
    var left = ob.evals_left !== undefined ? ' · ' + ob.evals_left + ' eval' + (ob.evals_left === 1 ? '' : 's') + ' left' : '';
    return { text: deadlineText(d.deadline) + left, cls: 'open' };
  }

  Bench.drafts.standing.pin = function (d) {
    var parents = d.parents || (d.targets && d.targets.lanes) || [];
    var st = stateText(d);
    var ob = d.obligation || {};
    var lines = [(parents.length > 1 ? 'recombine ' : 'prioritize ') + parents.join(' + ') + ' · ' + deadlineText(d.deadline) +
      ' (stamped at Send)', 'status ' + (d.pin_status || 'open')];
    if (ob.satisfied_by) lines.push('satisfied by ' + ob.satisfied_by + ' at entry ' + ob.satisfied_at_entry + (ob.late ? ', late' : ''));
    if (ob.overdue_at_entry) lines.push('overdue since entry ' + ob.overdue_at_entry);
    if (ob.blocked_by_cuts && ob.blocked_by_cuts.length) lines.push('parent under active Cut ' + ob.blocked_by_cuts.join(', '));
    return { verb: verb(parents), what: parents.join(' + '), state: d.status === 'resolved' ? null : st.text,
      stateCls: 'pin-' + st.cls, title: lines.join('\n') };
  };

  // --- marks ----------------------------------------------------------------------

  function markDrafts() {
    var ids = [];
    pinDrafts().forEach(function (d) {
      (d.parents || []).forEach(function (id) { if (ids.indexOf(id) < 0) ids.push(id); });
    });
    if (ids.length) Bench.marks.set('pin-drafts', ids, 'draft-pin');
    else Bench.marks.clear('pin-drafts');
  }

  function add(map, id, cls) {
    map[id] = map[id] || [];
    if (map[id].indexOf(cls) < 0) map[id].push(cls);
  }

  function markActive() {
    var p = projection();
    if (!p) return;
    var map = {};
    (p.directives_all || []).forEach(function (d) {
      if (d.type !== 'pin' || d.status !== 'active') return;
      (d.parents || []).forEach(function (id) {
        add(map, id, 'pin-parent');
        if (d.pin_status === 'overdue') add(map, id, 'pin-overdue');
        if (d.pin_status === 'satisfied_pending_check') add(map, id, 'pin-met');
      });
      if (d.obligation && d.obligation.satisfied_by) add(map, d.obligation.satisfied_by, 'pin-satisfier');
    });
    if (Object.keys(map).length) Bench.marks.set('pins', map);
    else Bench.marks.clear('pins');
  }

  Bench.on('state:drafts', markDrafts);
  Bench.on('slab:loaded', function () { markActive(); markDrafts(); });

  // --- the drawer's Steer section: Pin buttons, Pins and Comments on this lane -------

  function pinLine(d, laneId) {
    var li = el('li', 'steer-item pin ' + (d.pin_status || ''));
    li.appendChild(el('span', 'steer-id', d.id));
    var role = (d.parents || []).indexOf(laneId) >= 0 ? 'pinned' : 'satisfies';
    li.appendChild(el('span', 'steer-what', verb(d.parents || []) + ' ' + (d.parents || []).join(' + ') +
      (role === 'satisfies' ? ' — met by this lane' : '')));
    var st = stateText(d);
    li.appendChild(el('span', 'chip-obligation pin-' + st.cls, st.text));
    return li;
  }

  function steerSection(lane) {
    var p = projection();
    var s = el('section', 'drawer-section steer-section');
    s.appendChild(el('h3', 'drawer-h', 'Steer'));
    var list = el('ul', 'steer-list');
    ((p && p.directives_all) || []).forEach(function (d) {
      if (d.status !== 'active') return;
      if (d.type === 'pin' && ((d.parents || []).indexOf(lane.id) >= 0 ||
          (d.obligation && d.obligation.satisfied_by === lane.id))) list.appendChild(pinLine(d, lane.id));
      if (d.type === 'comment' && Bench.comments && Bench.comments.onLane(d, lane.id)) {
        list.appendChild(Bench.comments.drawerItem(d));
      }
    });
    if (list.childNodes.length) s.appendChild(list);
    var row = el('div', 'steer-actions');
    if (Bench.drafts && Bench.drafts.toggleCutLane) {
      var cutDrafted = Bench.drafts.has && Bench.drafts.has(lane.id);
      var cutBtn = el('button', 'tray-btn steer-cut', cutDrafted ? 'Uncut (x)' : 'Cut (x)');
      cutBtn.type = 'button';
      cutBtn.addEventListener('click', function () { Bench.drafts.toggleCutLane(lane.id); });
      row.appendChild(cutBtn);
    }
    var pair = Bench.state.pair;
    var paired = pair && pair !== lane.id && Bench.laneById(pair);
    // `p` drafts the recombine Pin when a pair lane is set, so only that button names the key then.
    var pinBtn = el('button', 'tray-btn steer-pin', (findDraft([lane.id]) ? 'Unpin' : 'Pin') +
      (paired ? '' : ' (p)'));
    pinBtn.type = 'button';
    pinBtn.addEventListener('click', function () { toggle([lane.id]); });
    row.appendChild(pinBtn);
    if (paired) {
      var both = el('button', 'tray-btn steer-pin', 'Recombine with ' + pair + ' (p)');
      both.type = 'button';
      both.title = 'Draft Pin(' + lane.id + ', ' + pair + '): ask for a lane declaring both as direct parents';
      both.addEventListener('click', function () { toggle([lane.id, pair]); });
      row.appendChild(both);
    }
    var last = pinDrafts()[pinDrafts().length - 1];
    if (last && (last.parents || []).indexOf(lane.id) < 0) {
      var ext = el('button', 'tray-btn steer-pin', 'Add to Pin ' + last.parents.join(' + ') + ' (P)');
      ext.type = 'button';
      ext.addEventListener('click', function () { extend(lane.id, last.draft_id); });
      row.appendChild(ext);
    }
    if (Bench.comments) {
      var c = el('button', 'tray-btn steer-comment', 'Comment (c)');
      c.type = 'button';
      c.addEventListener('click', function () { Bench.comments.compose([{ kind: 'lane', lane: lane.id }]); });
      row.appendChild(c);
    }
    s.appendChild(row);
    return s;
  }

  function placeSection() {
    var drawer = document.getElementById('drawer');
    var id = Bench.state.selection;
    var old = drawer && drawer.querySelector('.steer-section');
    if (old) old.remove();
    if (!drawer || drawer.hidden || !id) return;
    var lane = Bench.laneById(id);
    if (!lane) return;
    var section = steerSection(lane);
    var slot = drawer.querySelector('.drawer-steer-slot');
    if (slot) { slot.appendChild(section); return; }
    var anchor = drawer.querySelector('.verdict-section') || drawer.querySelector('.drawer-claim');
    if (anchor && anchor.parentNode === drawer) drawer.insertBefore(section, anchor.nextSibling);
    else drawer.appendChild(section);
  }

  Bench.on('selection:changed', placeSection);
  // The Pin chips' "+ <selection>" follows the selection.
  Bench.on('state:selection', function () { if (pinDrafts().length && Bench.tray) Bench.tray.render(); });
  Bench.on('state:drafts', placeSection);
  Bench.on('state:pair', placeSection);

  // --- keys -------------------------------------------------------------------------

  Bench.keys.register('p', function () {
    var parents = currentParents();
    if (!parents.length) return false;
    toggle(parents);
  }, { description: 'draft (or un-draft) a Pin on the selected lane; with a shift-clicked pair lane, a recombine Pin of both' });

  Bench.keys.register('P', function () {
    var id = Bench.state.selection;
    if (!id) return false;
    extend(id);
  }, { description: 'add the selected lane to the latest Pin draft' });

  Bench.pins = { toggle: toggle, extend: extend, cutsReaching: cutsReaching, drafts: pinDrafts };
})();
