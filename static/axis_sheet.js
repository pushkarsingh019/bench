/* axis_sheet.js — ticket 14: Morphological Axis Sheet ([m]), Strip Names ([n]),
   and the Confounded-Pair Guard + Isolating-Pair Redirect in Pair Comparison.

   Mounts cleanly onto the existing Bench namespace:
     - Masthead controls: `[n] Strip Names` and `[m] Axis Sheet` pills (plus
       keyboard shortcuts `n`, `m`, and `Escape` via Bench.keys).
     - Slide-down `#axis-sheet` panel above `#slab`: compact Morphological
       Matrix for the active Tier/family, hollow ◯ styling for unanchored
       values, status pills, and click-two-rows pair comparison.
     - Strip Names mode: replaces evocative IDs and family/tier labels across
       the Slab, Axis Sheet, Detail Drawer, Hover Card, and Pair Card with bare
       verified axis tuples (falling back to `#<entry_index>`), leaving
       permanent horizontal addresses untouched.
     - `Bench.axes.pairGuard(p)`: Confounded-Pair Guard banner rendered in
       `#pair-card` above agent `--claim` prose, with 1-click jumps to
       isolating pairs and inline Small Multiples sibling-bracket strips.

   All agent-authored strings go through textContent, never innerHTML. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var fmt = Bench.fmtScore;

  Bench.state.stripNames = false;
  Bench.state.axisSheetOpen = false;

  var activeGroupKey = null;
  var expandedGroups = {};   // group.key -> bool (show all varying axes beyond 6)
  var pickedLaneId = null;   // first clicked row in Axis Sheet
  var pillStrip = null;
  var pillSheet = null;
  var sheetNode = null;
  var applyingStrip = false;

  // --- Strip Names helpers ----------------------------------------------------

  function isStripped() { return !!Bench.state.stripNames; }

  function displayName(laneOrId) {
    if (!laneOrId) return '—';
    var lane = typeof laneOrId === 'string' ? Bench.laneById(laneOrId) : laneOrId;
    var id = typeof laneOrId === 'string' ? laneOrId : laneOrId.id;
    if (!isStripped()) return id || '—';
    if (lane) {
      if (lane.stripped_label) return lane.stripped_label;
      if (lane.entry_index !== undefined && lane.entry_index !== null) return '#' + lane.entry_index;
    }
    return id || '—';
  }

  function swapText(node, masked, on) {
    if (!node) return;
    if (on) {
      if (node.dataset.benchOrigText === undefined) node.dataset.benchOrigText = node.textContent;
      if (node.textContent !== masked) node.textContent = masked;
    } else if (node.dataset.benchOrigText !== undefined) {
      if (node.textContent !== node.dataset.benchOrigText) node.textContent = node.dataset.benchOrigText;
      delete node.dataset.benchOrigText;
    }
  }

  function groupDisplayLabel(group, index) {
    if (!isStripped()) return group.label;
    if (group.label === 'unsorted') return 'unsorted';
    return 'Group ' + (index + 1);
  }

  function applyStripNames() {
    if (applyingStrip) return;
    applyingStrip = true;
    try {
      var on = isStripped();
      document.body.classList.toggle('strip-names', on);
      if (pillStrip) pillStrip.setAttribute('aria-pressed', String(on));

      // 1. Slab Tier row labels (permanent horizontal addresses untouched).
      var tierRows = document.querySelectorAll('#slab .slab-row.tier');
      var tierIdx = 0;
      Array.prototype.forEach.call(tierRows, function (row) {
        var nameEl = row.querySelector('.row-name');
        if (!nameEl) return;
        if (row.classList.contains('inbox')) {
          swapText(nameEl, 'unsorted', on);
        } else {
          tierIdx += 1;
          swapText(nameEl, 'Tier ' + tierIdx, on);
        }
      });

      // 2. Detail Drawer ID, parents, family label.
      var drawer = document.getElementById('drawer');
      if (drawer && !drawer.hidden && drawer.dataset.laneId) {
        var lane = Bench.laneById(drawer.dataset.laneId);
        var idEl = drawer.querySelector('.drawer-id');
        if (idEl && lane) swapText(idEl, displayName(lane), on);
        Array.prototype.forEach.call(drawer.querySelectorAll('.drawer-parent'), function (btn) {
          var orig = btn.dataset.benchOrigText !== undefined ? btn.dataset.benchOrigText : btn.textContent;
          var pl = Bench.laneById(orig);
          if (pl) swapText(btn, displayName(pl), on);
        });
        Array.prototype.forEach.call(drawer.querySelectorAll('.drawer-facts dt'), function (dt) {
          if (dt.textContent === 'family' && dt.nextElementSibling && dt.nextElementSibling.tagName === 'DD') {
            swapText(dt.nextElementSibling, lane && lane.tier && lane.tier !== 'unsorted' ? 'tier' : '—', on);
          }
        });
      }

      // 3. Pair Card IDs and parent chips.
      var pcard = document.getElementById('pair-card');
      if (pcard && !pcard.hidden) {
        Array.prototype.forEach.call(pcard.querySelectorAll('.pair-id'), function (btn) {
          var orig = btn.dataset.benchOrigText !== undefined ? btn.dataset.benchOrigText : btn.textContent;
          var pl = Bench.laneById(orig);
          if (pl) swapText(btn, displayName(pl), on);
        });
        Array.prototype.forEach.call(pcard.querySelectorAll('.pair-chip'), function (chip) {
          var orig = chip.dataset.benchOrigText !== undefined ? chip.dataset.benchOrigText : chip.textContent;
          var suffix = orig.endsWith(' (primary)') ? ' (primary)' : '';
          var rawId = suffix ? orig.slice(0, -suffix.length) : orig;
          var pl = Bench.laneById(rawId);
          if (pl) swapText(chip, displayName(pl) + suffix, on);
        });
        Array.prototype.forEach.call(pcard.querySelectorAll('[data-strip-lane-id]'), function (n) {
          var lid = n.dataset.stripLaneId;
          var pl = Bench.laneById(lid);
          swapText(n, pl ? displayName(pl) : lid, on);
        });
      }

      // 4. Hover Card ID (if visible).
      var hc = document.getElementById('hovercard');
      if (hc && !hc.hidden) {
        var hcId = hc.querySelector('.hc-id');
        if (hcId) {
          var origHc = hcId.dataset.benchOrigText !== undefined ? hcId.dataset.benchOrigText : hcId.textContent;
          var hl = Bench.laneById(origHc);
          if (hl) swapText(hcId, displayName(hl), on);
        }
      }

      // 5. Axis Sheet re-render if open.
      if (Bench.state.axisSheetOpen) renderSheet();
    } finally {
      applyingStrip = false;
    }
  }

  // Observe drawer, pair-card, and hovercard updates so Strip Names applies immediately.
  function installObservers() {
    if (typeof MutationObserver === 'undefined') return;
    var obs = new MutationObserver(function () {
      if (isStripped() && !applyingStrip) applyStripNames();
    });
    function watch(id) {
      var node = document.getElementById(id);
      if (node && !node._stripWatched) {
        node._stripWatched = true;
        obs.observe(node, { childList: true, subtree: true, attributes: true, attributeFilter: ['hidden'] });
      }
    }
    watch('drawer');
    watch('pair-card');
    watch('hovercard');
    // Pair-card and hovercard are lazily appended to body; watch body childList lightly.
    var bodyObs = new MutationObserver(function () {
      watch('pair-card');
      watch('hovercard');
      if (isStripped() && !applyingStrip) applyStripNames();
    });
    bodyObs.observe(document.body, { childList: true });
  }

  // --- Masthead pills ---------------------------------------------------------

  function mountPills() {
    var wrap = document.getElementById('axis-controls');
    if (!wrap || wrap.dataset.mounted === '1') return;
    wrap.dataset.mounted = '1';

    pillStrip = el('button', 'axis-pill', 'Strip Names (n)');
    pillStrip.type = 'button';
    pillStrip.setAttribute('aria-pressed', 'false');
    pillStrip.title = 'Replace evocative lane names with bare verified axis tuples (n)';
    pillStrip.addEventListener('click', function () {
      Bench.set('stripNames', !Bench.state.stripNames);
      pillStrip.blur();
    });

    pillSheet = el('button', 'axis-pill', 'Axis Sheet & Map (m)');
    pillSheet.type = 'button';
    pillSheet.setAttribute('aria-pressed', 'false');
    pillSheet.title = 'Toggle Morphological Axis Sheet & private Mechanism Map (m)';
    pillSheet.addEventListener('click', function () {
      if (Bench.viewport && Bench.viewport.toggleTools) Bench.viewport.toggleTools(false);
      Bench.set('axisSheetOpen', !Bench.state.axisSheetOpen);
      pillSheet.blur();
    });

    wrap.appendChild(pillStrip);
    wrap.appendChild(pillSheet);
    if (Bench.sense && Bench.sense.updateMastheadBadge) Bench.sense.updateMastheadBadge();
  }

  // --- Slide-down Morphological Axis Sheet ------------------------------------

  function ensureSheetNode() {
    if (sheetNode && sheetNode.parentNode) return sheetNode;
    sheetNode = document.getElementById('axis-sheet');
    if (!sheetNode) {
      sheetNode = el('section', 'axis-sheet');
      sheetNode.id = 'axis-sheet';
      sheetNode.hidden = true;
      sheetNode.setAttribute('aria-label', 'Morphological Axis Sheet');
      document.body.appendChild(sheetNode);
    }
    return sheetNode;
  }

  function pickDefaultGroup(groups) {
    if (!groups.length) return null;
    // Keep current selection if still present.
    if (activeGroupKey) {
      for (var i = 0; i < groups.length; i++) {
        if (groups[i].key === activeGroupKey) return groups[i];
      }
    }
    // Prefer the selected lane's group if a lane is selected.
    var sel = Bench.state.selection ? Bench.laneById(Bench.state.selection) : null;
    if (sel) {
      for (var j = 0; j < groups.length; j++) {
        var rows = groups[j].rows || [];
        for (var k = 0; k < rows.length; k++) {
          if (rows[k].id === sel.id) { activeGroupKey = groups[j].key; return groups[j]; }
        }
      }
    }
    // Else first group with varying axes, else first group.
    for (var m = 0; m < groups.length; m++) {
      if (groups[m].varying_axes && groups[m].varying_axes.length) {
        activeGroupKey = groups[m].key;
        return groups[m];
      }
    }
    activeGroupKey = groups[0].key;
    return groups[0];
  }

  function renderAxisCell(cell) {
    var wrap = el('span', 'ax-cell');
    if (!cell || cell.value === null || cell.value === undefined) {
      wrap.appendChild(el('span', 'ax-missing', '—'));
      wrap.title = 'unknown / not logged';
      return wrap;
    }
    var valCls = 'ax-val';
    var valText = String(cell.value);
    var tip = 'status: ' + (cell.status || 'fixed');
    if (cell.anchored === false) {
      valCls += ' unanchored';
      valText = '◯ ' + valText;
      tip += ' · unanchored: literal token "' + (cell.anchor || cell.value) + '" not found in --src';
    } else if (cell.anchored === true) {
      valCls += ' anchored';
      tip += ' · verified in --src ("' + (cell.anchor || cell.value) + '")';
    } else {
      tip += ' · no --src snapshot';
    }
    var span = el('span', valCls, valText);
    span.title = tip;
    wrap.appendChild(span);

    if (cell.status && cell.status !== 'fixed') {
      wrap.appendChild(el('span', 'ax-status ax-st-' + cell.status, cell.status));
    }
    return wrap;
  }

  function clearPick() {
    pickedLaneId = null;
    Bench.marks.clear('axis-sheet');
  }

  function onRowClick(row) {
    if (!pickedLaneId) {
      pickedLaneId = row.id;
      Bench.marks.set('axis-sheet', [row.id], 'axis-pick');
      renderSheet();
      return;
    }
    if (pickedLaneId === row.id) {
      clearPick();
      renderSheet();
      return;
    }
    var first = pickedLaneId;
    clearPick();
    renderSheet();
    if (Bench.pair && Bench.pair.compare) {
      Bench.pair.compare(row.id, first);
    } else {
      Bench.set('pair', first);
      Bench.set('selection', row.id);
    }
  }

  function renderSheet() {
    var root = ensureSheetNode();
    var open = !!Bench.state.axisSheetOpen;
    if (pillSheet) pillSheet.setAttribute('aria-pressed', String(open));
    root.hidden = !open;
    if (!open) return;

    var p = Bench.state.projection;
    root.textContent = '';
    if (!p || !p.axis_sheet) {
      root.appendChild(el('p', 'drawer-faint ax-empty', 'No slab loaded.'));
      return;
    }

    var groups = p.axis_sheet.groups || [];
    var group = pickDefaultGroup(groups);

    // Header
    var head = el('div', 'ax-head');
    head.appendChild(el('span', 'ax-title', 'Axis Sheet'));

    var tabs = el('div', 'ax-tabs');
    tabs.setAttribute('role', 'tablist');
    groups.forEach(function (g, idx) {
      var label = groupDisplayLabel(g, idx) + ' (' + g.lane_count + ')';
      var tab = el('button', 'ax-tab' + (group && g.key === group.key ? ' active' : ''), label);
      tab.type = 'button';
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-selected', String(!!(group && g.key === group.key)));
      tab.addEventListener('click', function () {
        activeGroupKey = g.key;
        clearPick();
        renderSheet();
      });
      tabs.appendChild(tab);
    });
    head.appendChild(tabs);

    var right = el('span', 'ax-head-right');
    right.appendChild(el('span', 'ax-legend', 'click 2 rows to compare · ◯ unanchored in --src'));
    var closeBtn = el('button', 'drawer-close', '×');
    closeBtn.type = 'button';
    closeBtn.title = 'Close Axis Sheet (m / Esc)';
    closeBtn.setAttribute('aria-label', 'Close Axis Sheet');
    closeBtn.addEventListener('click', function () { Bench.set('axisSheetOpen', false); });
    right.appendChild(closeBtn);
    head.appendChild(right);
    root.appendChild(head);

    var layout = el('div', 'ax-layout');
    var mainCol = el('div', 'ax-main');

    if (!group) {
      mainCol.appendChild(el('p', 'drawer-faint ax-empty', 'No lanes logged on this slab yet.'));
    } else {
      // Sub-bar: constants hidden + expand >6 varying axes + active pick notice
      var sub = el('div', 'ax-sub');
      var constKeys = Object.keys(group.constant_axes || {}).sort();
      if (constKeys.length) {
        var constStr = constKeys.map(function (k) { return k + '=' + group.constant_axes[k]; }).join(' · ');
        sub.appendChild(el('span', 'ax-constants', 'constants hidden: ' + constStr));
      } else if (group.varying_axes.length) {
        sub.appendChild(el('span', 'ax-constants', group.varying_axes.length + ' varying axis' +
          (group.varying_axes.length === 1 ? '' : 'es')));
      }

      var expanded = !!expandedGroups[group.key];
      if (group.has_more_axes) {
        var moreCount = (group.hidden_varying_axes || []).length;
        var moreBtn = el('button', 'pair-btn', expanded ? 'show top ' + group.columns.length : '+' + moreCount + ' more axes');
        moreBtn.type = 'button';
        moreBtn.addEventListener('click', function () {
          expandedGroups[group.key] = !expanded;
          renderSheet();
        });
        sub.appendChild(moreBtn);
      }

      if (pickedLaneId) {
        var pickNote = el('span', 'ax-pick-note');
        pickNote.appendChild(document.createTextNode('compare from ' + displayName(pickedLaneId) + ' — click a second row '));
        var cancelPick = el('button', 'pair-btn', 'cancel');
        cancelPick.type = 'button';
        cancelPick.addEventListener('click', function () { clearPick(); renderSheet(); });
        pickNote.appendChild(cancelPick);
        sub.appendChild(pickNote);
      }

      if (sub.childNodes.length) mainCol.appendChild(sub);

      var visibleCols = expanded ? (group.varying_axes || []) : (group.columns || []);
      var sliceCols = group.slice_columns || [];

      if (!visibleCols.length) {
        mainCol.appendChild(el('p', 'drawer-faint ax-empty',
          'No varying design axes in this group yet (log --meta axis.<dim>=<val> across lanes to factor them).'));
      }

      // Table
      var scroller = el('div', 'ax-table-wrap');
      var table = el('table', 'ax-table');
      var thead = el('thead');
      var htr = el('tr');
      htr.appendChild(el('th', 'ax-col-lane', isStripped() ? 'Candidate' : 'Lane'));
      visibleCols.forEach(function (dim) { htr.appendChild(el('th', 'ax-col-dim', dim)); });
      htr.appendChild(el('th', 'ax-col-num', 'score'));
      sliceCols.forEach(function (s) { htr.appendChild(el('th', 'ax-col-slice', s)); });
      thead.appendChild(htr);
      table.appendChild(thead);

      var tbody = el('tbody');
      var pairA = Bench.state.pair;
      var pairB = Bench.state.selection;
      (group.rows || []).forEach(function (row) {
        var tr = el('tr', 'ax-row');
        tr.dataset.laneId = row.id;
        if (row.id === pickedLaneId) tr.classList.add('picked');
        if (row.leader) tr.classList.add('is-leader');
        else if (row.frontier) tr.classList.add('is-frontier');
        if (pairA && row.id === pairA) tr.classList.add('is-pair-a');
        if (pairA && pairB && row.id === pairB) tr.classList.add('is-pair-b');
        tr.addEventListener('click', function () { onRowClick(row); });

        var tdLane = el('td', 'ax-lane-cell');
        if (row.id === pickedLaneId) tdLane.appendChild(el('span', 'ax-badge pick', '1st'));
        else if (pairA && row.id === pairA) tdLane.appendChild(el('span', 'ax-badge a', 'a'));
        else if (pairA && pairB && row.id === pairB) tdLane.appendChild(el('span', 'ax-badge b', 'b'));
        if (row.leader) tdLane.appendChild(el('span', 'ax-badge leader', '★'));
        else if (row.frontier) tdLane.appendChild(el('span', 'ax-badge frontier', '▲'));

        var labelText = isStripped() ? (row.stripped_label || ('#' + row.entry_index)) : row.id;
        tdLane.appendChild(el('span', 'ax-lane-name', labelText));
        tdLane.appendChild(el('span', 'ax-entry', '#' + row.entry_index));
        tr.appendChild(tdLane);

        visibleCols.forEach(function (dim) {
          var td = el('td', 'ax-dim-cell');
          td.appendChild(renderAxisCell((row.cells || {})[dim]));
          tr.appendChild(td);
        });

        tr.appendChild(el('td', 'ax-num-cell', row.scored ? fmt(row.score) : '—'));
        sliceCols.forEach(function (s) {
          var v = (row.slices || {})[s];
          tr.appendChild(el('td', 'ax-slice-cell', v === null || v === undefined ? '—' : fmt(v)));
        });

        tbody.appendChild(tr);
      });
      table.appendChild(tbody);
      scroller.appendChild(table);
      mainCol.appendChild(scroller);
    }

    layout.appendChild(mainCol);
    if (Bench.sense && Bench.sense.renderRail) {  // ticket 18: private Mechanism Map rail
      var rail = el('aside', 'sense-rail');
      rail.id = 'sense-rail';
      rail.setAttribute('aria-label', 'Private Mechanism Map');
      Bench.sense.renderRail(rail);
      layout.appendChild(rail);
    }
    root.appendChild(layout);
  }

  // --- Confounded-Pair Guard & Isolating-Pair Redirect (for pair.js) ----------

  function fmtAxisSide(cell) {
    if (!cell || cell.value === null || cell.value === undefined) return '—';
    return (cell.anchored === false ? '◯ ' : '') + String(cell.value);
  }

  function renderBracket(br) {
    var box = el('div', 'cg-bracket');
    var hdr = el('div', 'cg-bracket-head');
    hdr.appendChild(el('span', 'cg-bracket-title', 'Small Multiples · ' + br.axis + ' sweep'));
    var fixedKeys = Object.keys(br.held_fixed || {}).sort();
    if (fixedKeys.length) {
      hdr.appendChild(el('span', 'cg-bracket-fixed',
        'fixed: ' + fixedKeys.map(function (k) { return k + '=' + br.held_fixed[k]; }).join(', ')));
    }
    box.appendChild(hdr);

    var lanes = br.lanes || [];
    var scores = lanes.map(function (l) { return l.score; }).filter(function (v) { return typeof v === 'number' && isFinite(v); });
    var minS = scores.length ? Math.min.apply(null, scores) : 0;
    var maxS = scores.length ? Math.max.apply(null, scores) : 1;
    var span = maxS - minS;

    var strip = el('div', 'cg-strip');
    lanes.forEach(function (sib) {
      var tile = el('button', 'cg-tile' + (sib.is_b ? ' is-b' : '') + (sib.is_a ? ' is-a' : '') +
        (sib.anchored === false ? ' unanchored' : ''));
      tile.type = 'button';
      var valText = (sib.value === null || sib.value === undefined) ? '—' :
        (sib.anchored === false ? '◯ ' + sib.value : String(sib.value));
      tile.appendChild(el('span', 'cg-tile-val', br.axis + '=' + valText));
      var nameSpan = el('span', 'cg-tile-id', isStripped() ? (sib.stripped_label || ('#' + sib.entry_index)) : sib.id);
      nameSpan.dataset.stripLaneId = sib.id;
      tile.appendChild(nameSpan);
      tile.appendChild(el('span', 'cg-tile-score', sib.scored ? fmt(sib.score) : 'unscored'));

      var bar = el('span', 'cg-tile-bar');
      var fill = el('span', 'cg-tile-fill');
      if (sib.scored && typeof sib.score === 'number') {
        var pct = span > 0 ? 15 + 85 * ((sib.score - minS) / span) : 70;
        fill.style.width = pct.toFixed(1) + '%';
      } else {
        fill.style.width = '0%';
      }
      bar.appendChild(fill);
      tile.appendChild(bar);

      if (sib.id === br.anchor_id) {
        tile.title = 'Anchor lane (' + sib.id + ') — click to inspect in Drawer';
        tile.addEventListener('click', function () { Bench.set('selection', sib.id); });
      } else {
        tile.title = 'Jump to 1-axis isolating pair: ' + sib.id + ' → ' + br.anchor_id;
        tile.addEventListener('click', function () {
          if (Bench.pair && Bench.pair.compare) Bench.pair.compare(br.anchor_id, sib.id);
        });
      }
      strip.appendChild(tile);
    });
    box.appendChild(strip);
    return box;
  }

  function pairGuard(p) {
    var ad = p && p.axis_diff;
    if (!ad || ad.status === 'no_axes' || ad.status === 'missing_lane' || ad.status === 'same_lane') {
      return null;
    }

    // Clean 1-axis contrast badge.
    if (!ad.confounded && ad.n_diff === 1 && ad.differing && ad.differing.length === 1) {
      var d0 = ad.differing[0];
      var okBox = el('div', 'axis-isolated');
      var fixedN = (ad.shared_fixed || []).length;
      okBox.textContent = 'Single-axis contrast · ' + d0.axis + ': ' + fmtAxisSide(d0.a) + ' → ' + fmtAxisSide(d0.b) +
        (fixedN ? ' (' + fixedN + ' held fixed)' : '');
      return okBox;
    }

    if (!ad.confounded) return null;

    var banner = el('section', 'confound-guard');
    banner.setAttribute('aria-label', 'Confounded-Pair Guard');

    var title = el('div', 'cg-title', 'Confounded (' + ad.n_diff + ' axes differ)');
    banner.appendChild(title);
    banner.appendChild(el('p', 'cg-sub',
      'Multiple design axes changed together; this pair cannot isolate a single cause.'));

    var diffs = el('div', 'cg-diffs');
    (ad.differing || []).forEach(function (d) {
      var chip = el('span', 'cg-diff-chip' + (d.a.anchored === false || d.b.anchored === false ? ' unanchored' : ''));
      chip.textContent = d.axis + ': ' + fmtAxisSide(d.a) + ' → ' + fmtAxisSide(d.b);
      diffs.appendChild(chip);
    });
    banner.appendChild(diffs);

    var isos = ad.isolating_pairs || [];
    if (isos.length) {
      var isoWrap = el('div', 'cg-isos');
      isoWrap.appendChild(el('span', 'cg-label', 'Isolate 1 axis:'));
      isos.forEach(function (ip) {
        var btn = el('button', 'cg-iso-btn');
        btn.type = 'button';
        var aTxt = isStripped() ? (ip.a_stripped || ip.a) : ip.a;
        var bTxt = isStripped() ? (ip.b_stripped || ip.b) : ip.b;
        btn.textContent = ip.axis + ' (' + (ip.a_value === null ? '—' : ip.a_value) + ' → ' +
          (ip.b_value === null ? '—' : ip.b_value) + '): ' + aTxt + ' → ' + bTxt;
        btn.title = 'Open 1-axis isolating pair ' + ip.a + ' → ' + ip.b;
        btn.addEventListener('click', function () {
          if (Bench.pair && Bench.pair.compare) Bench.pair.compare(ip.b, ip.a);
        });
        isoWrap.appendChild(btn);
      });
      banner.appendChild(isoWrap);
    } else {
      banner.appendChild(el('p', 'cg-none', 'No 1-axis isolating sibling exists in this Seal yet.'));
    }

    var brackets = ad.sibling_brackets || [];
    if (brackets.length) {
      var brWrap = el('div', 'cg-brackets');
      brackets.forEach(function (br) { brWrap.appendChild(renderBracket(br)); });
      banner.appendChild(brWrap);
    }

    return banner;
  }

  function compactConfoundNote(p) {
    var ad = p && p.axis_diff;
    if (!ad || !ad.confounded) return null;
    return el('p', 'pair-warn cg-compact', 'Confounded (' + ad.n_diff + ' axes differ: ' +
      (ad.differing || []).map(function (d) { return d.axis; }).join(', ') + ')');
  }

  // --- Wiring & keyboard shortcuts --------------------------------------------

  Bench.on('state:stripNames', applyStripNames);
  Bench.on('state:axisSheetOpen', function (change) {
    if (!change.value) clearPick();
    renderSheet();
  });
  Bench.on('slab:loaded', function () {
    activeGroupKey = null;
    clearPick();
  });
  Bench.on('slab:rendered', function () {
    mountPills();
    if (Bench.state.axisSheetOpen) renderSheet();
    if (isStripped()) applyStripNames();
  });
  Bench.on('selection:changed', function () {
    if (Bench.state.axisSheetOpen) renderSheet();
    if (isStripped()) applyStripNames();
  });
  Bench.on('state:pair', function () {
    if (Bench.state.axisSheetOpen) renderSheet();
    if (isStripped()) applyStripNames();
  });

  Bench.keys.register('n', function () {
    Bench.set('stripNames', !Bench.state.stripNames);
  }, { description: 'toggle Strip Names mode' });

  Bench.keys.register('m', function () {
    Bench.set('axisSheetOpen', !Bench.state.axisSheetOpen);
  }, { description: 'toggle Morphological Axis Sheet' });

  Bench.keys.register('Escape', function () {
    if (!Bench.state.axisSheetOpen) return false;
    Bench.set('axisSheetOpen', false);
  }, { description: 'close the Morphological Axis Sheet' });

  function boot() {
    mountPills();
    installObservers();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();

  Bench.axes = {
    displayName: displayName,
    isStripped: isStripped,
    pairGuard: pairGuard,
    compactConfoundNote: compactConfoundNote,
    renderSheet: renderSheet
  };
})();
