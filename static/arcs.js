/* arcs.js — ticket 04: ancestry arcs for the selected lane.

   Absent from the default view; drawn only while a lane is selected
   ('selection:changed' from drawer.js). One arc per declared parent edge in
   the selected lane's full ancestor closure (every parent, transitively, with
   a cycle guard), so recombinations show all their parents. Primary-parent
   edges are solid, other parents dashed. Arcs may cross Seal Seams.

   Endpoints come from the lane cards' DOM boxes (data-lane-id), never from
   the layout's arithmetic, so the Slab layout (ticket 06) can change freely:
   each arc joins the two lanes' score ticks, and arcs are hidden at
   overview zoom (no lanes are drawn there) and redrawn on a zoom change.
   The SVG lives inside .slab-grid, so it scrolls with the lanes; it is
   redrawn on 'slab:rendered' and on resize. Parents that were never logged
   have no card and get no arc (the drawer lists them). */
(function () {
  'use strict';
  var Bench = window.Bench;
  var SVG_NS = 'http://www.w3.org/2000/svg';

  /* Edges {child, parent, primary} over the ancestor closure of `id`. */
  function ancestry(id, byId) {
    var edges = [], seen = {}, stack = [id];
    while (stack.length) {
      var cur = stack.pop();
      if (seen[cur] || !byId[cur]) continue;
      seen[cur] = true;
      (byId[cur].parents || []).forEach(function (pid, i) {
        edges.push({ child: cur, parent: pid, primary: i === 0 });
        stack.push(pid);
      });
    }
    return edges;
  }

  function clear(grid) {
    var old = (grid || document).querySelectorAll('svg.ancestry-arcs');
    Array.prototype.forEach.call(old, function (n) { n.remove(); });
    Array.prototype.forEach.call(document.querySelectorAll('#slab .lane.ancestor'), function (n) {
      n.classList.remove('ancestor');
    });
  }

  function card(grid, id) {
    return grid.querySelector('.lane[data-lane-id="' + CSS.escape(id) + '"]');
  }

  /* Ticket 06: an arc joins score ticks (a lane's mid-height when unscored). */
  function anchor(cardEl) {
    var mark = cardEl.querySelector('.lane-tick') || cardEl.querySelector('.lane-unscored') || cardEl;
    var r = mark.getBoundingClientRect();
    return { x: r.left + r.width / 2, y: r.top + r.height / 2 };
  }

  function svgEl(tag, attrs) {
    var node = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    return node;
  }

  function draw() {
    var grid = document.querySelector('#slab .slab-grid');
    clear(grid);
    var id = Bench.state.selection;
    var projection = Bench.state.projection;
    // Ticket 06: lanes exist only at detail zoom; in overview there is nothing to join.
    if (!grid || !id || !projection || Bench.state.zoom === 'overview') return;
    var byId = {};
    projection.lanes.forEach(function (lane) { byId[lane.id] = lane; });
    var edges = ancestry(id, byId);
    if (!edges.length) return;

    var box = grid.getBoundingClientRect();
    var s = Bench.viewport ? Bench.viewport.scale() : 1;
    var svg = svgEl('svg', {
      'class': 'ancestry-arcs', width: grid.offsetWidth, height: grid.offsetHeight,
      'aria-hidden': 'true'
    });
    var defs = svgEl('defs', {});
    var marker = svgEl('marker', { id: 'arc-head', viewBox: '0 0 8 8', refX: '7', refY: '4',
      markerWidth: '7', markerHeight: '7', orient: 'auto-start-reverse' });
    marker.appendChild(svgEl('path', { d: 'M0,0 L8,4 L0,8 z', 'class': 'arc-head' }));
    defs.appendChild(marker);
    svg.appendChild(defs);

    edges.forEach(function (e) {
      var from = card(grid, e.parent), to = card(grid, e.child);
      if (!from || !to) return;
      from.classList.add('ancestor');
      var a = anchor(from), b = anchor(to);
      var x1 = (a.x - box.left) / s, y1 = (a.y - box.top) / s;
      var x2 = (b.x - box.left) / s, y2 = (b.y - box.top) / s;
      var lift = 18 + Math.min(120, Math.abs(x2 - x1) * 0.18);
      var top = Math.max(4, Math.min(y1, y2) - lift);
      var path = svgEl('path', {
        d: 'M' + x1 + ',' + y1 + ' C' + x1 + ',' + top + ' ' + x2 + ',' + top + ' ' + x2 + ',' + y2,
        'class': 'arc' + (e.primary ? ' primary' : ' secondary'),
        'marker-end': 'url(#arc-head)'
      });
      path.dataset.child = e.child;
      path.dataset.parent = e.parent;
      svg.appendChild(path);
    });
    grid.appendChild(svg);
  }

  var pending = false;
  function schedule() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(function () { pending = false; draw(); });
  }

  Bench.on('selection:changed', draw);
  Bench.on('slab:rendered', schedule);
  Bench.on('state:zoom', schedule);
  window.addEventListener('resize', schedule);

  Bench.arcs = { draw: draw, ancestry: ancestry };
})();
