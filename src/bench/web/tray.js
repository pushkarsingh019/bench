/* tray.js — ticket 10: the draft tray (#draft-tray, bottom bar).

   Left: the drafts (drafts.js), each a chip; hovering a chip highlights its
   Cut Reach Preview on the Slab (and the Lens), "Review reach" keeps the
   whole batch's reach highlighted, and the outstanding Tickets (checked,
   awaiting log) the batch would hit are listed as text. "Send" commits the
   batch in one POST /api/ui/slabs/{slug}/directives/send.
   Right: the Directives already sent, with state and delivery, and the
   user's Resolve / Reopen. Hovering one highlights its reach too.

   The reach comes from POST /api/ui/slabs/{slug}/cut-preview (read-only;
   computed by the daemon's pure `bench.directives.cut_reach`), refetched
   whenever the drafts or the slab change.

   Marks (Bench.marks; stable class names, also drawn by the Lens):
     source 'reach'       reach-target (the Cut lanes and Cut-family lanes),
                          reach-desc (their recorded descendants)
     source 'cuts-active' cut-active (lanes an active Cut names or whose
                          family it Cuts)
   Directive text, notes, ids and reasons are data: textContent only. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var enc = encodeURIComponent;

  var tray = null;
  var preview = null;          // last cut-preview payload
  var previewKey = null;       // what it was computed for
  var hovering = null;         // {kind: 'draft'|'standing', id: draft_id | directive id}
  var reviewing = false;
  var sending = false;
  var message = { text: '', error: false };
  var timer = null;
  var showResolved = false;

  function root() {
    if (!tray) {
      tray = document.getElementById('draft-tray');
      // Chips are rebuilt on every render; the tray itself persists, so leaving it always clears the hover.
      if (tray) tray.addEventListener('mouseleave', function () { if (hovering) hover(null); });
    }
    return tray;
  }

  function projection() { return Bench.state.projection; }

  function allDirectives() {
    var p = projection();
    return (p && p.directives_all) || [];
  }

  function button(text, cls, title) {
    var b = el('button', 'tray-btn' + (cls ? ' ' + cls : ''), text);
    b.type = 'button';
    if (title) b.title = title;
    return b;
  }

  // --- reach -----------------------------------------------------------------

  function previewItems() {
    var items = Bench.drafts.payload();
    // One item per sent Directive, in order, so preview.drafts[nDrafts + i]
    // is Directive i (a non-Cut type previews as an empty reach).
    allDirectives().forEach(function (d) {
      items.push(d.type === 'cut' ? { type: 'cut', lanes: d.targets.lanes, families: d.targets.families }
        : { type: d.type });
    });
    return items;
  }

  function fetchPreview() {
    var p = projection();
    if (!p) return;
    var items = previewItems();
    var key = JSON.stringify([p.slab.slug, items, p.header && p.header.entry_count, (p.tickets || []).length,
      p.directive_rev]);
    if (key === previewKey) return;
    previewKey = key;
    if (!items.length) { preview = null; applyReach(); render(); return; }
    var slug = p.slab.slug;
    Bench.api.post('/api/ui/slabs/' + enc(slug) + '/cut-preview', { drafts: items }).then(function (data) {
      if (previewKey !== key) return;
      preview = data;
      applyReach();
      render();
    }).catch(function (err) {
      if (previewKey === key) previewKey = null;
      console.warn('bench: cut preview failed', err);
    });
  }

  function schedulePreview() {
    clearTimeout(timer);
    timer = setTimeout(fetchPreview, 80);
  }

  function reachOf(entries) {
    var map = {};
    entries.forEach(function (r) {
      if (!r) return;
      (r.descendants || []).forEach(function (id) { if (!map[id]) map[id] = 'reach-desc'; });
      (r.cut_lanes || []).concat(r.family_lanes || []).forEach(function (id) { map[id] = 'reach-target'; });
    });
    return map;
  }

  function draftCount() { return Bench.state.drafts.length; }

  function applyReach() {
    var entries = [];
    if (preview) {
      if (hovering) entries = [hoveredReach()];
      else if (reviewing) entries = preview.drafts.slice(0, draftCount());
    }
    var map = reachOf(entries);
    if (Object.keys(map).length) Bench.marks.set('reach', map);
    else Bench.marks.clear('reach');
  }

  function applyActive() {
    var p = projection();
    if (!p) return;
    var lanes = {}, fams = {};
    allDirectives().forEach(function (d) {
      if (d.type !== 'cut' || d.status !== 'active') return;
      d.targets.lanes.forEach(function (id) { lanes[id] = true; });
      d.targets.families.forEach(function (f) { fams[f] = true; });
    });
    var ids = p.lanes.filter(function (l) { return lanes[l.id] || (l.family !== null && fams[l.family]); })
      .map(function (l) { return l.id; });
    if (ids.length) Bench.marks.set('cuts-active', ids, 'cut-active');
    else Bench.marks.clear('cuts-active');
  }

  /* The preview entry of the hovered chip, found by identity (drafts and
     Directives may be re-ordered or gone after a live update). */
  function hoveredReach() {
    if (!preview || !hovering) return null;
    var i;
    if (hovering.kind === 'draft') {
      for (i = 0; i < Bench.state.drafts.length; i++) {
        if (Bench.state.drafts[i].draft_id === hovering.id) return preview.drafts[i] || null;
      }
      return null;
    }
    var all = allDirectives();
    for (i = 0; i < all.length; i++) if (all[i].id === hovering.id) return preview.drafts[draftCount() + i] || null;
    return null;
  }

  function hover(kind, id) {
    hovering = kind === null ? null : { kind: kind, id: id };
    applyReach();
    renderTickets();
  }

  // --- actions ----------------------------------------------------------------

  function send() {
    var p = projection();
    if (!p || sending || !draftCount()) return;
    sending = true;
    message = { text: 'Sending…', error: false };
    render();
    var batch = 'b-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8);
    Bench.api.post('/api/ui/slabs/' + enc(p.slab.slug) + '/directives/send',
      { drafts: Bench.drafts.payload(), batch: batch }).then(function (data) {
      sending = false;
      reviewing = false;
      hovering = null;
      message = { text: 'Sent ' + data.directives.map(function (d) { return d.id; }).join(', ') +
        ' (directive_rev ' + data.rev + ')', error: false };
      Bench.drafts.clear();
      if (Bench.live && Bench.live.refresh) Bench.live.refresh(); else Bench.load(p.slab.slug);
    }).catch(function (err) {
      sending = false;
      message = { text: 'Send failed: ' + err.message, error: true };
      render();
    });
  }

  function transition(d, action) {
    var p = projection();
    if (!p) return;
    hovering = null;
    applyReach();
    Bench.api.post('/api/ui/slabs/' + enc(p.slab.slug) + '/directives/' + enc(d.id) + '/' + action, {})
      .then(function () {
        message = { text: (action === 'resolve' ? 'Resolved ' : 'Reopened ') + d.id, error: false };
        if (Bench.live && Bench.live.refresh) Bench.live.refresh(); else Bench.load(p.slab.slug);
      }).catch(function (err) {
        message = { text: action + ' ' + d.id + ' failed: ' + err.message, error: true };
        render();
      });
  }

  // --- rendering ------------------------------------------------------------------

  function draftChip(d, i) {
    var kind = (Bench.drafts.kinds[d.type] || function () { return { verb: d.type, what: '' }; })(d);
    var chip = el('span', 'tray-chip draft draft-' + d.type);
    chip.appendChild(el('span', 'chip-verb', kind.verb));
    chip.appendChild(el('span', 'chip-what', kind.what));
    if (kind.warn) chip.appendChild(el('span', 'chip-warn', kind.warn));  // ticket 11
    if (kind.title) chip.title = kind.title;
    if (kind.action) {  // ticket 11: e.g. "+ <selected lane>" on a Pin draft
      var more = button(kind.action.label, 'chip-act', kind.action.title);
      more.addEventListener('click', kind.action.run);
      chip.appendChild(more);
    }
    var r = preview && preview.drafts[i];
    if (r && r.error) {
      chip.classList.add('error');
      chip.title = r.error;
    } else if (r && d.type === 'cut') {
      var n = r.lane_ids.length, t = r.tickets.length;
      chip.appendChild(el('span', 'chip-reach', 'reach ' + n + (t ? ' · ' + t + ' ticket' + (t === 1 ? '' : 's') : '')));
      chip.title = 'reaches ' + n + ' lane' + (n === 1 ? '' : 's') + ' (' + r.descendants.length +
        ' descendant' + (r.descendants.length === 1 ? '' : 's') + ')' +
        (t ? ' and ' + t + ' open ticket' + (t === 1 ? '' : 's') : '') +
        (r.targets && r.targets.families && r.targets.families.length ? '\nfamilies: ' + r.targets.families.join(', ') : '');
    }
    var x = button('×', 'chip-x', 'Remove this draft');
    x.addEventListener('click', function () { Bench.drafts.remove(d.draft_id); });
    chip.appendChild(x);
    chip.addEventListener('mouseenter', function () { hover('draft', d.draft_id); });
    chip.addEventListener('mouseleave', function () { hover(null); });
    return chip;
  }

  function deliveryText(d) {
    if (!d.delivered) return 'not yet pulled by an agent';
    return 'delivered at entry ' + d.delivered.at_entry + ' (' + d.delivered.via + ')';
  }

  function directiveChip(d, i) {
    var chip = el('span', 'tray-chip standing ' + d.status + ' standing-' + d.type);
    chip.appendChild(el('span', 'chip-id', d.id));
    var t = d.targets || {};
    var what = [];
    if (t.lanes && t.lanes.length) what.push(t.lanes.join(', '));
    if (t.families && t.families.length) what.push('fam ' + t.families.join(', '));
    // Ticket 11: Pins and Comments read through Bench.drafts.standing[type].
    var kind = Bench.drafts.standing[d.type] ? Bench.drafts.standing[d.type](d) : null;
    chip.appendChild(el('span', 'chip-verb', kind ? kind.verb : d.type === 'cut' ? 'Cut' : d.type));
    chip.appendChild(el('span', 'chip-what', kind ? kind.what : what.join(' · ')));
    if (kind && kind.state) chip.appendChild(el('span', 'chip-obligation ' + (kind.stateCls || ''), kind.state));
    chip.appendChild(el('span', 'chip-state', d.status === 'active' ? (d.delivered ? 'delivered' : 'sent') : 'resolved'));
    chip.title = d.id + ' · ' + d.status + ' · ' + deliveryText(d) + (kind && kind.title ? '\n' + kind.title : '') +
      (d.source && d.source.kind === 'tier' ? '\nfrom tier ' + d.source.tier + ' (families frozen at Send)' : '') +
      (d.note ? '\n' + d.note : '');
    var act = d.status === 'active' ? button('Resolve', 'chip-act', 'Resolve ' + d.id +
        (d.type === 'cut' ? ': it stops blocking new work' : ''))
      : button('Reopen', 'chip-act', 'Reopen ' + d.id);
    act.addEventListener('click', function () { transition(d, d.status === 'active' ? 'resolve' : 'reopen'); });
    chip.appendChild(act);
    chip.addEventListener('mouseenter', function () { hover('standing', d.id); });
    chip.addEventListener('mouseleave', function () { hover(null); });
    return chip;
  }

  var ticketsBox = null;

  function renderTickets() {
    if (!ticketsBox) return;
    ticketsBox.textContent = '';
    var list = [];
    if (preview) {
      if (hovering) list = (hoveredReach() || {}).tickets || [];
      else if (draftCount()) {
        var seen = {};
        preview.drafts.slice(0, draftCount()).forEach(function (r) {
          (r.tickets || []).forEach(function (t) { if (!seen[t.ticket]) { seen[t.ticket] = true; list.push(t); } });
        });
      }
    }
    // The row is always there (never hidden), so hovering a chip never
    // shifts the tray under the pointer.
    if (!list.length) {
      ticketsBox.appendChild(el('span', 'tray-label', preview && (hovering || reviewing)
        ? 'no open tickets (checked, awaiting log) hit' : 'hover a Cut to preview its reach on the Slab'));
      return;
    }
    ticketsBox.appendChild(el('span', 'tray-label', 'open tickets hit'));
    list.forEach(function (t) {
      var chip = el('span', 'ticket-chip', t.id + (t.parents && t.parents.length ? ' ← ' + t.parents.join(', ') : ''));
      chip.title = t.ticket + ' · checked at directive_rev ' + t.directive_rev + ', awaiting log';
      ticketsBox.appendChild(chip);
    });
  }

  function render() {
    var node = root();
    var p = projection();
    if (!node || !p) return;
    var drafts = Bench.state.drafts;
    var directives = allDirectives();
    node.textContent = '';
    var open = drafts.length > 0 || directives.length > 0;
    node.hidden = !open;
    document.body.classList.toggle('tray-open', open);
    if (!open) return;

    var left = el('div', 'tray-drafts');
    left.appendChild(el('span', 'tray-h', 'Drafts'));
    if (!drafts.length) {
      left.appendChild(el('span', 'tray-hint', 'select a lane, then x Cut · p Pin (shift-click a 2nd lane to ' +
        'recombine) · c Comment'));
    } else {
      var chips = el('span', 'tray-chips');
      drafts.forEach(function (d, i) { chips.appendChild(draftChip(d, i)); });
      left.appendChild(chips);
      var lanesN = 0, ticketsN = 0;
      if (preview) {
        var seen = {}, tk = {};
        preview.drafts.slice(0, drafts.length).forEach(function (r) {
          r.lane_ids.forEach(function (id) { seen[id] = true; });
          r.tickets.forEach(function (t) { tk[t.ticket] = true; });
        });
        lanesN = Object.keys(seen).length;
        ticketsN = Object.keys(tk).length;
      }
      var review = button(reviewing ? 'Reviewing reach' : 'Review reach', 'review' + (reviewing ? ' on' : ''),
        'Keep the batch\'s Cut Reach Preview highlighted on the Slab');
      review.setAttribute('aria-pressed', reviewing ? 'true' : 'false');
      review.addEventListener('click', function () { reviewing = !reviewing; applyReach(); render(); });
      left.appendChild(review);
      left.appendChild(el('span', 'tray-reach', preview ? 'reach ' + lanesN + ' lane' + (lanesN === 1 ? '' : 's') +
        ' · ' + ticketsN + ' open ticket' + (ticketsN === 1 ? '' : 's') : 'reach …'));
      var sendBtn = button(sending ? 'Sending…' : 'Send ' + drafts.length, 'send',
        'Release these drafts to agents (one atomic batch; advances directive_rev)');
      sendBtn.disabled = sending || (preview && preview.drafts.slice(0, drafts.length).some(function (r) { return r.error; }));
      sendBtn.addEventListener('click', send);
      left.appendChild(sendBtn);
      var clear = button('Clear', 'clear', 'Discard every draft (nothing was sent)');
      clear.addEventListener('click', function () { Bench.drafts.clear(); });
      left.appendChild(clear);
    }
    ticketsBox = el('div', 'tray-tickets');
    left.appendChild(ticketsBox);
    node.appendChild(left);
    renderTickets();

    if (directives.length) {
      var right = el('div', 'tray-standing');
      var active = directives.filter(function (d) { return d.status === 'active'; }).length;
      right.appendChild(el('span', 'tray-h', 'Directives · ' + active + ' active · rev ' + (p.directive_rev || 0)));
      var list = el('span', 'tray-chips');
      var resolved = 0;
      directives.forEach(function (d, i) {
        if (d.status !== 'active') { resolved += 1; if (!showResolved) return; }
        list.appendChild(directiveChip(d, i));
      });
      if (resolved) {
        var toggle = button(showResolved ? 'hide resolved' : resolved + ' resolved', 'toggle-resolved');
        toggle.addEventListener('click', function () { showResolved = !showResolved; render(); });
        list.appendChild(toggle);
      }
      right.appendChild(list);
      node.appendChild(right);
    }
    if (message.text) node.appendChild(el('div', 'tray-msg' + (message.error ? ' error' : ''), message.text));
  }

  Bench.on('state:drafts', function () { render(); schedulePreview(); });
  Bench.on('slab:loaded', function () { applyActive(); render(); schedulePreview(); });

  Bench.tray = { render: render, refreshPreview: function () { previewKey = null; schedulePreview(); } };
})();
