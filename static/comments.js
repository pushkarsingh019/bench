/* comments.js — ticket 11: Anchored Comments — drafting, the composer, and
   showing sent Comments at their anchor.

   A Comment draft: {draft_id, type: 'comment', text, lane?, slice?} (a Lane;
   a Slice/Band on a lane; or a Slice across the slab) or {draft_id, type:
   'comment', text, tier}. The daemon freezes the anchor at Send (slab, Seal,
   and for a Tier the exact family ids it holds) and stores the text
   verbatim; it is user-authored data, so it only ever goes in as
   textContent (the composer's <textarea> and every rendering below).

   Gestures:
     c        open the composer on what the pointer is over: a Band (that
              slice on that lane), a lane, else the selected lane; the
              composer's anchor menu also offers the lane alone and the slice
              across all lanes
     Tier label: a "Comment" button (next to "Cut tier")
   In the composer, Ctrl/Cmd+Enter adds the draft and Esc cancels; while it
   has focus no other shortcut fires (core.js skips keys typed in a field).

   At the anchor, without clutter:
     lanes with an active Comment on them (or on one of their Bands) carry
     mark comment-anchor (source 'comments'); drafted ones draft-comment
     (source 'comment-drafts'); the commented Band gets .comment-band; a
     slice commented across all lanes gets .comment-slice on its legend chip;
     a Tier with active Comments shows a small count badge (.tier-comment-count)
     whose title holds the text. The drawer's Steer section (pins.js) lists
     a lane's Comments in full. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var MAX = 2000;

  var composer = null;
  var options = [];

  function projection() { return Bench.state.projection; }

  function anchorLabel(a) {
    if (a.tier !== undefined && a.tier !== null) return 'tier ' + a.tier;
    if (a.slice !== undefined && a.slice !== null) {
      return 'slice ' + a.slice + (a.lane ? ' on lane ' + a.lane : ' (all lanes)');
    }
    return 'lane ' + a.lane;
  }

  function preview(text, n) {
    var one = String(text || '').replace(/\s+/g, ' ').trim();
    return one.length > n ? one.slice(0, n - 1) + '…' : one;
  }

  // --- the composer ------------------------------------------------------------

  function build() {
    composer = el('div', 'comment-composer');
    composer.id = 'comment-composer';
    composer.hidden = true;
    composer.setAttribute('role', 'dialog');
    composer.setAttribute('aria-label', 'Draft a Comment');
    var head = el('div', 'cc-head');
    head.appendChild(el('span', 'cc-title', 'Comment on'));
    var select = el('select', 'cc-anchor');
    select.setAttribute('aria-label', 'Anchor');
    head.appendChild(select);
    composer.appendChild(head);
    var area = el('textarea', 'cc-text');
    area.maxLength = MAX;
    area.rows = 4;
    area.placeholder = 'Your objection or question for the agent (sent only when you press Send)';
    composer.appendChild(area);
    var foot = el('div', 'cc-foot');
    var count = el('span', 'cc-count', '0/' + MAX);
    foot.appendChild(count);
    var cancel = el('button', 'tray-btn cc-cancel', 'Cancel');
    cancel.type = 'button';
    var add = el('button', 'tray-btn cc-add', 'Add draft');
    add.type = 'button';
    add.title = 'Add to the draft tray (Ctrl/Cmd+Enter); nothing reaches the agent until Send';
    foot.appendChild(cancel);
    foot.appendChild(add);
    composer.appendChild(foot);
    document.body.appendChild(composer);

    area.addEventListener('input', function () {
      count.textContent = area.value.length + '/' + MAX;
      add.disabled = !area.value.trim();
    });
    area.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
      else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); commit(); }
    });
    select.addEventListener('keydown', function (event) {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
    });
    cancel.addEventListener('click', close);
    add.addEventListener('click', commit);
  }

  function compose(anchors) {
    anchors = (anchors || []).filter(Boolean);
    if (!anchors.length) return false;
    if (!composer) build();
    options = anchors;
    var select = composer.querySelector('.cc-anchor');
    select.textContent = '';
    anchors.forEach(function (a, i) {
      var o = el('option', null, anchorLabel(a));
      o.value = String(i);
      select.appendChild(o);
    });
    select.disabled = anchors.length < 2;
    var area = composer.querySelector('.cc-text');
    area.value = '';
    composer.querySelector('.cc-count').textContent = '0/' + MAX;
    composer.querySelector('.cc-add').disabled = true;
    composer.hidden = false;
    document.body.classList.add('composing');
    if (Bench.hover) Bench.hover.hide();
    area.focus();
    return true;
  }

  function close() {
    if (!composer || composer.hidden) return false;
    composer.hidden = true;
    document.body.classList.remove('composing');
    return true;
  }

  function commit() {
    if (!composer) return;
    var area = composer.querySelector('.cc-text');
    var text = area.value;
    if (!text.trim()) { area.focus(); return; }
    var a = options[Number(composer.querySelector('.cc-anchor').value) || 0];
    var draft = { type: 'comment', text: text.slice(0, MAX) };
    ['lane', 'slice', 'tier'].forEach(function (k) { if (a[k] !== undefined && a[k] !== null) draft[k] = a[k]; });
    Bench.drafts.add(draft);
    close();
  }

  /* What `c` anchors on: the Band or lane under the pointer on the Slab (read
     at key time, so a hidden Slab under the Lens never answers), else the
     selected lane. */
  function contextAnchors() {
    var laneEl = Bench.state.view === 'lens' ? null : document.querySelector('#slab .lane[data-lane-id]:hover');
    var band = laneEl && laneEl.querySelector('.band[data-slice]:hover');
    var lane = laneEl ? laneEl.dataset.laneId : Bench.state.selection;
    var slice = band ? band.dataset.slice : null;
    var out = [];
    if (lane && slice) out.push({ kind: 'slice', lane: lane, slice: slice });
    if (lane) out.push({ kind: 'lane', lane: lane });
    if (slice) out.push({ kind: 'slice', slice: slice });
    return out;
  }

  // --- how Comments read in the tray ----------------------------------------------

  /* The anchor in a few characters, so a chip has room for the text. */
  function shortAnchor(a) {
    if (a.tier !== undefined && a.tier !== null) return 'tier ' + a.tier;
    if (a.slice !== undefined && a.slice !== null) return a.lane ? a.lane + '·' + a.slice : 'slice ' + a.slice;
    return a.lane;
  }

  Bench.drafts.kinds.comment = function (d) {
    return { verb: 'Comment', what: shortAnchor(d) + ' “' + preview(d.text, 60) + '”',
      title: anchorLabel(d) + '\n' + d.text };
  };

  Bench.drafts.standing.comment = function (d) {
    var a = d.anchor || {};
    var where = anchorLabel(a);
    var title = where + (a.seal !== null && a.seal !== undefined ? ' · seal ' + a.seal : '') +
      (a.kind === 'tier' && a.families ? ' · families ' + (a.families.join(', ') || 'none') + ' (frozen at Send)' : '') +
      '\n' + (d.body || '');
    return { verb: 'Comment', what: shortAnchor(a) + ' “' + preview(d.body, 60) + '”', title: title };
  };

  // --- at the anchor -------------------------------------------------------------------

  function activeComments() {
    var p = projection();
    return ((p && p.directives_all) || []).filter(function (d) { return d.type === 'comment' && d.status === 'active'; });
  }

  function onLane(d, laneId) { return !!(d.anchor && d.anchor.lane === laneId); }

  function drawerItem(d) {
    var a = d.anchor || {};
    var li = el('li', 'steer-item comment');
    li.appendChild(el('span', 'steer-id', d.id));
    li.appendChild(el('span', 'steer-what', a.kind === 'slice' ? 'on slice ' + a.slice : 'on this lane'));
    li.appendChild(el('span', 'chip-obligation', d.delivered ? 'delivered' : 'sent'));
    li.appendChild(el('p', 'steer-body user-voice', d.body || ''));
    return li;
  }

  function markLanes() {
    var ids = [];
    activeComments().forEach(function (d) {
      var lane = d.anchor && d.anchor.lane;
      if (lane && ids.indexOf(lane) < 0) ids.push(lane);
    });
    if (ids.length) Bench.marks.set('comments', ids, 'comment-anchor');
    else Bench.marks.clear('comments');
  }

  function markDrafts() {
    var ids = [];
    Bench.state.drafts.forEach(function (d) {
      if (d.type === 'comment' && d.lane && ids.indexOf(d.lane) < 0) ids.push(d.lane);
    });
    if (ids.length) Bench.marks.set('comment-drafts', ids, 'draft-comment');
    else Bench.marks.clear('comment-drafts');
  }

  function titled(node, list) {
    node.title = list.map(function (d) { return d.id + ': ' + d.body; }).join('\n\n');
  }

  /* Bands, slice chips and Tier labels are rebuilt with the Slab: decorate after each render. */
  function decorate() {
    var root = document.getElementById('slab');
    if (!root) return;
    Array.prototype.forEach.call(root.querySelectorAll('.comment-band, .comment-slice'), function (n) {
      n.classList.remove('comment-band', 'comment-slice');
    });
    Array.prototype.forEach.call(root.querySelectorAll('.tier-comment-count'), function (n) { n.remove(); });
    var bySlice = {}, byTier = {};
    activeComments().forEach(function (d) {
      var a = d.anchor || {};
      if (a.kind === 'slice' && a.lane) {
        var laneEl = root.querySelector('.lane[data-lane-id="' + CSS.escape(a.lane) + '"]');
        var band = laneEl && laneEl.querySelector('.band[data-slice="' + CSS.escape(a.slice) + '"]');
        if (band) band.classList.add('comment-band');  // the hover card shows the text
      } else if (a.kind === 'slice') {
        (bySlice[a.slice] = bySlice[a.slice] || []).push(d);
      } else if (a.kind === 'tier') {
        (byTier[a.tier] = byTier[a.tier] || []).push(d);
      }
    });
    Object.keys(bySlice).forEach(function (name) {
      Array.prototype.forEach.call(document.querySelectorAll('.slice-chip[data-slice="' + CSS.escape(name) + '"]'),
        function (chip) { chip.classList.add('comment-slice'); titled(chip, bySlice[name]); });
    });
    Array.prototype.forEach.call(root.querySelectorAll('.slab-row.tier[data-tier]'), function (row) {
      var label = row.querySelector('.row-label');
      if (!label) return;
      var list = byTier[row.dataset.tier];
      if (list) {
        var badge = el('span', 'tier-comment-count', '“ ' + list.length);
        titled(badge, list);
        var name = label.querySelector('.row-name');
        if (name && name.nextSibling) label.insertBefore(badge, name.nextSibling); else label.appendChild(badge);
      }
      if (!label.querySelector('.tier-comment')) {
        var btn = el('button', 'tier-comment', 'Comment');
        btn.type = 'button';
        btn.title = 'Draft a Comment on this Tier (it records the exact families the Tier holds at Send)';
        btn.addEventListener('click', function (event) {
          event.stopPropagation();
          compose([{ kind: 'tier', tier: row.dataset.tier }]);
        });
        label.appendChild(btn);
      }
    });
  }

  Bench.on('slab:loaded', function () { markLanes(); markDrafts(); });
  Bench.on('slab:rendered', decorate);
  Bench.on('state:drafts', markDrafts);

  // --- keys --------------------------------------------------------------------------

  Bench.keys.register('c', function () {
    var anchors = contextAnchors();
    if (!anchors.length) return false;
    compose(anchors);
  }, { description: 'draft a Comment on the hovered Band or lane, or the selected lane' });

  Bench.keys.register('Escape', function () {
    if (!close()) return false;
  }, { description: 'close the Comment composer' });

  /* The lane hover card (hover.js): this lane's active Comments, one line each. */
  function hoverLines(card, lane) {
    activeComments().forEach(function (d) {
      if (!onLane(d, lane.id)) return;
      var a = d.anchor || {};
      card.appendChild(el('div', 'hc-line hc-comment user-voice',
        '“' + (a.kind === 'slice' ? a.slice + ': ' : '') + preview(d.body, 90) + '” ' + d.id));
    });
  }

  Bench.comments = { compose: compose, close: close, onLane: onLane, drawerItem: drawerItem, hoverLines: hoverLines };
})();
