/* slab.js — ticket 06: the physical Slab, a bounded surface over the floor.

   X = Wave segments (overview) or Lanes (detail), at permanent addresses
   from geometry.js; Y = Tiers, one strip each, score encoded by height
   within a strip on each Seal's own scale. Both zoom levels are built and
   kept in the DOM (classes z-overview / z-detail); the zoom only flips
   .slab-grid[data-zoom] and the grid width, so marks, selection and hover
   classes are always on every element.

   Page structure (other tickets hook in here):
     #slab                       the bounded surface (not scrolling)
       .slab-bar                 zoom switch, slice legend, "Arrange tiers"
       .slab-scroll              the horizontal scroller
         .slab-grid[data-zoom]   width = label column + plane
           .slab-row.row-chapters  #chapter-strip  (ticket 07: Chapter headers,
                                   fixed height so it never pushes the Slab down)
           .slab-row.row-waves     Wave ruler, seam and budget labels
           .slab-row.tier[data-tier] ...  .row-plane holds .lane / .wave-cell
           .slab-underlay / .slab-overlay  margin tint / seams, budget wall, markers
   Mount points outside the Slab stay free: #lens (09), #draft-tray (10).

   Entry points:
     Bench.renderSlab(root, p)  full draw (first load, switching slabs, new Tier layout)
     Bench.updateSlab(root, p)  in place (live updates): keeps every node
       whose data did not change, replaces changed ones, appends new ones;
       never scrolls, never focuses, and no existing lane or Wave changes
       its x (geometry is prefix-stable).
     Bench.slab.zoomTo(zoom, anchor)  switch zoom keeping `anchor` under the
       pointer; anchor = {seg, clientX} (both optional).
     Bench.slab.layout()        the current zoom's geometry (xOfLane, xOfEntry...)
   Emits 'slab:rendered' (projection) and 'slab:layout' (layout). */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var G = Bench.geometry;
  var ZOOMS = ['overview', 'detail'];

  var current = { slug: null, layouts: null, projection: null };

  // --- header ---------------------------------------------------------------

  function renderHeader(projection) {
    document.getElementById('slab-name').textContent = projection.slab.slug;
    var mult = document.getElementById('multiplicity');
    mult.textContent = projection.header.text;
    mult.title = projection.header.probe_looks > 0
      ? 'best · evals k/N · steers · test-scope probe-looks (does not consume eval budget) · seal'
      : 'best · evals k/N · steers · seal';
    document.title = projection.slab.slug + ' · Bench';
    var note = document.getElementById('budget-note');
    if (!note) {
      note = el('span', 'budget-note');
      note.id = 'budget-note';
      var anchor = document.getElementById('multiplicity');
      anchor.parentNode.insertBefore(note, anchor.nextSibling);
    }
    var b = projection.budget || {};
    note.textContent = b.budget && b.over ? b.over + ' over budget' : '';
    note.hidden = !(b.budget && b.over);
  }

  // --- per-projection context ----------------------------------------------

  function context(projection) {
    var scales = {}, sliceNames = {}, cxMax = 0;
    projection.lanes.forEach(function (lane) {
      var seal = sealKey(lane.seal_scope);
      var names = sliceNames[seal] = sliceNames[seal] || {};
      Object.keys(lane.slices || {}).forEach(function (n) { names[n] = true; });
      var c = lane.complexity_view;
      if (c && c.source && typeof c.value === 'number' && isFinite(c.value)) cxMax = Math.max(cxMax, c.value);
    });
    Object.keys(sliceNames).forEach(function (k) { sliceNames[k] = Object.keys(sliceNames[k]).sort(); });
    return {
      projection: projection,
      complexityMax: cxMax,
      scale: function (seal) {
        var k = sealKey(seal);
        return scales[k] = scales[k] || G.scaleFor(projection, seal === undefined ? null : seal);
      },
      sliceNames: function (seal) { return sliceNames[sealKey(seal)] || []; }
    };
  }

  function sealKey(seal) { return seal === null || seal === undefined ? 'none' : String(seal); }

  function allSlices(projection) {
    var names = {};
    projection.lanes.forEach(function (lane) { Object.keys(lane.slices || {}).forEach(function (n) { names[n] = true; }); });
    return Object.keys(names).sort();
  }

  // --- reconcile: keep unchanged nodes, replace changed, append new ---------

  function reconcile(container, nodes, items, opts) {
    items.forEach(function (item) {
      var node = nodes[item.key];
      delete nodes[item.key];
      if (node && node.parentNode === container && node._sig === item.sig) return;
      var next = item.build();
      next._sig = item.sig;
      if (node && node.parentNode === container) {
        node.replaceWith(next);
      } else {
        if (node) node.remove();
        if (opts && opts.fresh) next.classList.add('fresh');
        container.appendChild(next);
      }
    });
  }

  function keyed(container, selector, keyOf) {
    var out = {};
    Array.prototype.forEach.call(container.querySelectorAll(selector), function (n) { out[keyOf(n)] = n; });
    return out;
  }

  // --- rows -------------------------------------------------------------------

  function row(cls, labelText) {
    var r = el('div', 'slab-row ' + cls);
    var label = el('div', 'row-label');
    if (labelText) label.appendChild(el('span', 'row-name', labelText));
    r.appendChild(label);
    var plane = el('div', 'row-plane');
    r.appendChild(plane);
    return r;
  }

  function tierRowHeight(tier) {
    return tier.inbox && !tier.lane_ids.length ? G.ROW.inboxEmpty : G.ROW.height;
  }

  function tierLabel(row, tier) {
    var label = row.querySelector('.row-label');
    label.textContent = '';
    var name = el('span', 'row-name', tier.inbox ? 'unsorted' : tier.name);
    label.appendChild(name);
    label.appendChild(el('span', 'row-count', tier.lane_ids.length + ' lane' + (tier.lane_ids.length === 1 ? '' : 's')));
    var fams = tier.families || [];
    var famText = tier.inbox ? (fams.length ? 'inbox: ' + fams.join(', ') : 'new families land here')
      : (fams.length === 1 && fams[0] === tier.name ? '' : fams.join(', ') || 'no families');
    if (famText) {
      var f = el('span', 'row-families', famText);
      f.title = (tier.inbox ? 'families in no Tier: ' : 'logged family ids shown here: ') + (fams.join(', ') || '—');
      label.appendChild(f);
    }
    var tiers = el('button', 'tier-arrange', tier.inbox ? (fams.length ? 'promote…' : '') : '⋯');
    tiers.type = 'button';
    tiers.dataset.tier = tier.name;
    tiers.title = tier.inbox ? 'Promote inbox families into Tiers' : 'Arrange this Tier (rename, move, merge, split)';
    if (tiers.textContent) label.appendChild(tiers);
  }

  function buildTierRow(tier) {
    var r = row('tier' + (tier.inbox ? ' inbox' : ''), null);
    r.dataset.tier = tier.name;
    r.style.height = tierRowHeight(tier) + 'px';
    tierLabel(r, tier);
    r.querySelector('.row-plane').appendChild(el('div', 'grid-layer'));
    return r;
  }

  // --- HUD zoom switch & Tools slice legend ---------------------------------

  function updateControls(projection) {
    var names = allSlices(projection);
    var legend = document.getElementById('slice-summary');
    var wrap = document.getElementById('tools-slices-wrap');
    if (wrap) wrap.hidden = !names.length;
    if (legend) {
      var sig = names.join('\u0000');
      if (legend._sig !== sig) {
        legend._sig = sig;
        legend.textContent = '';
        names.forEach(function (n) {
          var chip = el('span', 'slice-chip', n);
          chip.dataset.slice = n;
          chip.title = 'hover to trace slice ' + n + ' across the Slab';
          legend.appendChild(chip);
        });
      }
    }
    Array.prototype.forEach.call(document.querySelectorAll('#hud-zoom .zoom-btn'), function (b) {
      b.setAttribute('aria-pressed', String(b.dataset.zoom === Bench.state.zoom));
    });
  }

  // --- overlay (seams, budget wall, markers) and per-tier grid lines ---------

  function overlays(grid, projection, layouts) {
    var under = grid.querySelector('.slab-underlay'), over = grid.querySelector('.slab-overlay');
    var heads = grid.querySelector('.row-waves .row-plane');
    under.textContent = '';
    over.textContent = '';
    Array.prototype.forEach.call(heads.querySelectorAll('.seam-label, .wall-label, .marker-label'), function (n) { n.remove(); });
    var b = projection.budget || {};
    ZOOMS.forEach(function (zoom) {
      var L = layouts[zoom], zc = ' z-' + zoom;
      L.seams.forEach(function (s) {
        var line = el('div', 'seal-seam' + zc);
        line.style.left = s.x + 'px';
        line.dataset.seal = s.seal;
        over.appendChild(line);
        var label = el('span', 'seam-label' + zc, 'seal ' + s.seal + ' · ' + String(s.hash).slice(0, 8));
        label.style.left = (s.x + 4) + 'px';
        label.title = 'Seal Seam: seal ' + s.seal + ' (' + String(s.hash).slice(0, 12) + ') opens at entry ' + s.at_entry +
          (s.changed && s.changed.length ? '\nchanged: ' + s.changed.join(', ') : '') +
          '\nancestry may cross; scores are compared only within a seal';
        heads.appendChild(label);
      });
      if (L.wall) {
        var tint = el('div', 'over-margin' + zc);
        tint.style.left = L.wall.x + 'px';
        under.appendChild(tint);
        var wall = el('div', 'budget-wall' + zc + (L.wall.projected ? ' projected' : ''));
        wall.style.left = L.wall.x + 'px';
        over.appendChild(wall);
        var text = 'budget ' + b.budget + (b.over ? ' · +' + b.over + ' over' : ' · ' + b.remaining + ' left');
        var wl = el('span', 'wall-label' + zc, text);
        wl.style.left = (L.wall.x + 4) + 'px';
        wl.title = 'Budget: ' + b.budget + ' evals (unscored lanes consume none). ' + b.eval_count + ' used' +
          (L.wall.projected ? '; the wall stands where eval ' + b.budget + ' would land if every next lane is an eval' : '');
        heads.appendChild(wl);
      }
      L.markers.forEach(function (m) {
        var line = el('div', 'eval-marker' + zc);
        line.style.left = m.x + 'px';
        over.appendChild(line);
        var ml = el('span', 'marker-label' + zc, m.evals + ' evals');
        ml.style.left = (m.x + 3) + 'px';
        heads.appendChild(ml);
      });
    });
  }

  function gridLines(layer, ctx, layouts) {
    var sig = JSON.stringify(ZOOMS.map(function (z) {
      return layouts[z].regions.map(function (r) { var s = ctx.scale(r.seal); return [r.x0, r.x1, s.lo, s.hi]; });
    }));
    if (layer._sig === sig) return;
    layer._sig = sig;
    layer.textContent = '';
    ZOOMS.forEach(function (zoom) {
      var regions = layouts[zoom].regions;
      regions.forEach(function (r, i) {
        var scale = ctx.scale(r.seal);
        if (!scale.known || r.x1 <= r.x0) return;
        scale.ticks.forEach(function (t) {
          var line = el('div', 'grid-line z-' + zoom + (Math.abs(t) < 1e-12 ? ' zero' : ''));
          line.style.left = r.x0 + 'px';
          if (i === regions.length - 1) line.style.right = '0';  // the last Seal runs to the edge
          else line.style.width = (r.x1 - r.x0) + 'px';
          line.style.top = scale.y(t).toFixed(1) + 'px';
          layer.appendChild(line);
          var label = el('span', 'axis-label z-' + zoom, Bench.fmtScore(t));
          label.style.left = (r.x0 + (r.x0 ? 8 : 4)) + 'px';
          label.style.top = (scale.y(t) - 6).toFixed(1) + 'px';
          layer.appendChild(label);
        });
      });
    });
  }

  // --- the draw ---------------------------------------------------------------

  function laneSig(lane, ctx, layouts) {
    var s = ctx.scale(lane.seal_scope);
    return JSON.stringify(lane) + '|' + s.lo + ',' + s.hi + '|' + ctx.sliceNames(lane.seal_scope).join(',') +
      '|' + ctx.complexityMax + '|' + layouts.detail.lanes[lane.id].x;
  }

  function cellSig(seg, tier, ctx, layouts) {
    var s = ctx.scale(seg.seal), stats = seg.by_tier[tier];
    var fronts = (stats.frontier_ids || []).map(function (id) { var l = Bench.laneById(id); return l ? l.score : null; });
    return JSON.stringify([stats, fronts, seg.label, seg.continued, s.lo, s.hi, layouts.overview.segments[seg.index].x,
      ctx.projection.frontier && ctx.projection.frontier.leader]);
  }

  function headSig(seg, zoom, layouts) {
    var place = layouts[zoom].segments[seg.index];
    return JSON.stringify([seg.label, seg.continued, seg.lane_count, seg.best, seg.violations.length, seg.first_entry,
      seg.last_entry, seg.kind, place.x, place.w]);
  }

  function fill(grid, projection, opts) {
    var ctx = context(projection);
    var layouts = { overview: G.compute(projection, 'overview'), detail: G.compute(projection, 'detail') };
    current.layouts = layouts;
    current.projection = projection;
    grid.style.setProperty('--w-overview', (G.LABEL_W + layouts.overview.planeW) + 'px');
    grid.style.setProperty('--w-detail', (G.LABEL_W + layouts.detail.planeW) + 'px');

    // Wave ruler: one head per segment per zoom.
    var headsPlane = grid.querySelector('.row-waves .row-plane');
    var heads = keyed(headsPlane, '.wave-head', function (n) { return (n.classList.contains('z-detail') ? 'detail:' : 'overview:') + n.dataset.seg; });
    var headItems = [];
    projection.waves.forEach(function (seg) {
      ZOOMS.forEach(function (zoom) {
        headItems.push({ key: zoom + ':' + seg.index, sig: headSig(seg, zoom, layouts),
          build: function () { return Bench.buildWaveHead(seg, { projection: projection, layout: layouts[zoom] }, zoom); } });
      });
    });
    reconcile(headsPlane, heads, headItems);
    Object.keys(heads).forEach(function (k) { heads[k].remove(); });

    // Tier strips: lanes (detail) and Wave cells (overview).
    var laneNodes = keyed(grid, '.lane[data-lane-id]', function (n) { return n.dataset.laneId; });
    var cellNodes = keyed(grid, '.wave-cell', function (n) { return n.dataset.tier + '\u0000' + n.dataset.seg; });
    projection.tiers.forEach(function (tier) {
      var r = grid.querySelector('.slab-row.tier[data-tier="' + CSS.escape(tier.name) + '"]');
      r.style.height = tierRowHeight(tier) + 'px';
      var labelSig = JSON.stringify([tier.lane_ids.length, tier.families]);
      if (r._labelSig !== labelSig) { r._labelSig = labelSig; tierLabel(r, tier); }
      var plane = r.querySelector('.row-plane');
      if (tier.lane_ids.length) gridLines(plane.querySelector('.grid-layer'), ctx, layouts);
      else { plane.querySelector('.grid-layer').textContent = ''; plane.querySelector('.grid-layer')._sig = null; }
      reconcile(plane, laneNodes, tier.lane_ids.map(function (id) {
        var lane = Bench.laneById(id);
        return { key: id, sig: laneSig(lane, ctx, layouts) + '|' + tier.name, build: function () {
          return Bench.buildLane(lane, { projection: projection, layout: layouts.detail,
            scale: ctx.scale(lane.seal_scope), sliceNames: ctx.sliceNames(lane.seal_scope), complexityMax: ctx.complexityMax });
        } };
      }), opts);
      var cells = [];
      projection.waves.forEach(function (seg) {
        if (!seg.by_tier[tier.name]) return;
        cells.push({ key: tier.name + '\u0000' + seg.index, sig: cellSig(seg, tier.name, ctx, layouts), build: function () {
          return Bench.buildWaveCell(seg, tier.name, { projection: projection, layout: layouts.overview, scale: ctx.scale(seg.seal) });
        } });
      });
      reconcile(plane, cellNodes, cells, opts);
    });
    // Lanes are never deleted; anything left over is a stale node.
    Object.keys(laneNodes).forEach(function (k) { laneNodes[k].remove(); });
    Object.keys(cellNodes).forEach(function (k) { cellNodes[k].remove(); });

    overlays(grid, projection, layouts);
    updateControls(projection);
  }

  function chooseZoom(slug, layouts) {
    var saved = null;
    try { saved = localStorage.getItem('bench.zoom.' + slug); } catch (e) {}
    if (saved === 'overview' || saved === 'detail') return saved;
    var vp = document.getElementById('viewport');
    var room = (vp && vp.clientWidth) || window.innerWidth;
    return G.LABEL_W + layouts.detail.planeW <= room * 1.25 ? 'detail' : 'overview';
  }

  var wired = false;
  function ensureWired(root) {
    if (wired) return;
    wired = true;
    wire(root);
  }

  function renderSlab(root, projection) {
    renderHeader(projection);
    ensureWired(root);
    root.textContent = '';
    var grid = el('div', 'slab-grid');
    grid.dataset.slug = projection.slab.slug;
    grid.appendChild(el('div', 'slab-underlay'));
    var chapters = row('row-chapters' + ((projection.chapters || []).length ? '' : ' empty'), 'chapters');
    chapters.querySelector('.row-plane').id = 'chapter-strip';
    grid.appendChild(chapters);
    var waves = row('row-waves', 'waves');
    grid.appendChild(waves);
    projection.tiers.forEach(function (tier) { grid.appendChild(buildTierRow(tier)); });
    grid.appendChild(el('div', 'slab-overlay'));
    root.appendChild(grid);

    var fresh = current.slug !== projection.slab.slug;
    current.slug = projection.slab.slug;
    fill(grid, projection);
    if (fresh || !Bench.state.zoom) Bench.set('zoom', chooseZoom(current.slug, current.layouts));
    grid.dataset.zoom = Bench.state.zoom;
    updateControls(projection);
    Bench.emit('slab:rendered', projection);
    Bench.emit('slab:layout', layout());
  }

  function tierNames(projection) {
    return projection.tiers.map(function (t) { return t.name; }).join('\u0000');
  }

  function updateSlab(root, projection) {
    var grid = root.querySelector('.slab-grid');
    var rows = grid ? grid.querySelectorAll('.slab-row.tier[data-tier]') : [];
    var shown = Array.prototype.map.call(rows, function (r) { return r.dataset.tier; }).join('\u0000');
    if (!grid || grid.dataset.slug !== projection.slab.slug || shown !== tierNames(projection)) {
      renderSlab(root, projection);
      return;
    }
    var chRow = grid.querySelector('.row-chapters');
    if (chRow) chRow.classList.toggle('empty', !(projection.chapters || []).length);
    renderHeader(projection);
    fill(grid, projection, { fresh: true });
    Bench.emit('slab:rendered', projection);
    Bench.emit('slab:layout', layout());
  }

  // --- zoom -------------------------------------------------------------------

  function layout() {
    return current.layouts ? current.layouts[Bench.state.zoom || 'overview'] : null;
  }

  function zoomTo(zoom, anchor) {
    var root = document.getElementById('slab');
    var grid = root && root.querySelector('.slab-grid');
    if (!grid || !current.layouts || ZOOMS.indexOf(zoom) < 0) return;
    var from = Bench.state.zoom;
    var prevLayout = current.layouts[from];
    try { localStorage.setItem('bench.zoom.' + current.slug, zoom); } catch (e) {}
    if (from === zoom) return;
    Bench.set('zoom', zoom);
    grid.dataset.zoom = zoom;
    updateControls(current.projection);
    Bench.emit('slab:layout', { layout: layout(), prevLayout: prevLayout, anchor: anchor || null });
  }

  // --- input -----------------------------------------------------------------

  function wire(root) {
    root.addEventListener('click', function (event) {
      var arrange = event.target.closest('.tier-arrange');
      if (arrange) { Bench.emit('tiers:open', { tier: arrange.dataset.tier }); return; }
      var laneEl = event.target.closest('.lane[data-lane-id]');
      if (laneEl) {
        var lane = Bench.laneById(laneEl.dataset.laneId);
        if (!lane) return;
        if (event.shiftKey) {
          var first = Bench.state.selection;
          Bench.set('pair', lane.id === first ? null : lane.id);
          markPair();
          Bench.emit('lane:pair', { lane: lane, event: event, first: first });
        } else {
          Bench.emit('lane:click', { lane: lane, event: event });
        }
        return;
      }
      var cell = event.target.closest('.wave-cell, .wave-head');
      if (cell) {
        var seg = Number(cell.dataset.seg);
        var to = Bench.state.zoom === 'overview' ? 'detail' : 'overview';
        zoomTo(to, { seg: seg, clientX: event.clientX });
      }
    });
    var hudZoom = document.getElementById('hud-zoom');
    if (hudZoom) {
      hudZoom.addEventListener('click', function (event) {
        var zb = event.target.closest('.zoom-btn');
        if (zb) { zoomTo(zb.dataset.zoom); zb.blur(); }
      });
    }
  }

  function markPair() {
    Array.prototype.forEach.call(document.querySelectorAll('#slab .lane[data-lane-id]'), function (n) {
      n.classList.toggle('pair', n.dataset.laneId === Bench.state.pair);
    });
  }
  Bench.on('state:pair', markPair);

  Bench.renderSlab = renderSlab;
  Bench.updateSlab = updateSlab;
  Bench.slab = { zoomTo: zoomTo, layout: layout, layouts: function () { return current.layouts; } };
})();
