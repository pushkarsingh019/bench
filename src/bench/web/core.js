/* core.js — the Bench namespace: shared state, a tiny event hub, DOM helpers,
   and the small registries every view shares. Every other file hangs off
   window.Bench; none of them talk to each other directly.

   Events (Bench.on(name, fn)):
     'slab:loaded'   (projection)   after a slab projection is fetched
     'slab:rendered' (projection)   after the Slab is drawn or patched in place
     'lane:click'    ({lane, event})            plain click: the drawer opens
     'lane:pair'     ({lane, event, first})     shift-click: second lane for the
                                                pair card (ticket 08); never also 'lane:click'
     'selection:changed' (id | null)            drawer.js, arcs.js
     'state:<key>'   ({value, old})  after Bench.set(key, value) changed it
     'state:changed' ({key, value, old})
     'marks:changed' (source)

   Shared state (read Bench.state.x, write Bench.set('x', v)):
     selection   lane id the drawer shows            (04)
     pair        second lane id for the pair card    (08)
     hoverSlice  slice name hovered anywhere (Band, legend, Lens) or null
     asOf        entry index k for "As of this lane" (07) or null
     view        'slab' | 'lens'                     (09)
     zoom        'overview' | 'detail'               (06, zoom.js)

   Registries:
     Bench.laneDecorators.push(fn(el, lane, projection))  per lane element, at build
     Bench.marks   per-lane CSS classes owned by a named source, kept across
                   redraws and both zoom levels (see below)
     Bench.keys    the one keyboard dispatcher (see below) */
(function () {
  'use strict';
  var listeners = {};

  var Bench = {
    state: {
      slabs: [],          // summaries from GET /api/ui/slabs
      slug: null,         // the slab on view
      projection: null,   // GET /api/ui/slabs/{slug}
      selection: null,
      pair: null,
      hoverSlice: null,
      asOf: null,
      view: 'slab',
      zoom: null
    },
    laneDecorators: [],

    on: function (name, fn) { (listeners[name] = listeners[name] || []).push(fn); },
    off: function (name, fn) {
      listeners[name] = (listeners[name] || []).filter(function (f) { return f !== fn; });
    },
    emit: function (name, data) {
      (listeners[name] || []).slice().forEach(function (fn) {
        try { fn(data); } catch (e) { console.error('bench: listener for ' + name + ' failed', e); }
      });
    },

    /* Change one piece of shared state and tell everyone (no-op if unchanged). */
    set: function (key, value) {
      var old = Bench.state[key];
      if (old === value) return false;
      Bench.state[key] = value;
      Bench.emit('state:' + key, { value: value, old: old });
      Bench.emit('state:changed', { key: key, value: value, old: old });
      return true;
    },

    /* Build an element. Text always goes in through textContent, never innerHTML:
       claims and ids are agent-authored. */
    el: function (tag, cls, text) {
      var node = document.createElement(tag);
      if (cls) node.className = cls;
      if (text !== undefined && text !== null) node.textContent = String(text);
      return node;
    },

    laneById: function (id) {
      var p = Bench.state.projection;
      if (!p) return null;
      if (p._byId === undefined) {
        p._byId = {};
        p.lanes.forEach(function (lane) { p._byId[lane.id] = lane; });
      }
      return p._byId[id] || null;
    },

    fmtScore: function (v) {
      if (v === null || v === undefined) return '—';
      // 4 significant figures, trailing fractional zeros dropped (1000 stays 1000).
      var parts = Number(v).toPrecision(4).split('e');
      if (parts[0].indexOf('.') >= 0) parts[0] = parts[0].replace(/0+$/, '').replace(/\.$/, '');
      return parts.join('e');
    }
  };

  /* --- marks: per-lane classes from other scripts, without redrawing ---------

     Bench.marks.set(source, {laneId: 'cls other-cls', ...})   replace a source's marks
     Bench.marks.set(source, [laneId, ...], 'cls')             same, one class for all
     Bench.marks.clear(source)

     Classes land on `.lane[data-lane-id]` (detail zoom) at once and again
     whenever a lane element is rebuilt (live updates, zoom). Wave columns
     (overview cells and heads) get `some-<cls>` when any of their lanes
     carries it and `all-<cls>` when every one does, so a mark stays visible in
     overview. Examples: ticket 07 dims entries after k with
     set('asof', idsAfterK, 'after-k') + CSS `.lane.after-k, .all-after-k {opacity:.3}`;
     ticket 10 highlights a Cut's reach; ticket 09 mirrors selection. */
  var marks = {};      // source -> {laneId: [cls]}

  function classesFor(id) {
    var out = [];
    Object.keys(marks).forEach(function (source) {
      (marks[source][id] || []).forEach(function (c) { if (out.indexOf(c) < 0) out.push(c); });
    });
    return out;
  }

  function swap(node, wanted) {
    (node._benchMarks || []).forEach(function (c) { if (wanted.indexOf(c) < 0) node.classList.remove(c); });
    wanted.forEach(function (c) { node.classList.add(c); });
    node._benchMarks = wanted;
  }

  /* Lane element: its own classes. */
  function applyLane(node, id) { swap(node, classesFor(id)); }

  /* Wave element holding lanes `ids`: some-<cls> / all-<cls>. */
  function applyGroup(node, ids) {
    var counts = {};
    ids.forEach(function (id) {
      classesFor(id).forEach(function (c) { counts[c] = (counts[c] || 0) + 1; });
    });
    var wanted = [];
    Object.keys(counts).forEach(function (c) {
      wanted.push('some-' + c);
      if (counts[c] === ids.length) wanted.push('all-' + c);
    });
    swap(node, wanted);
  }

  function applyAll() {
    Array.prototype.forEach.call(document.querySelectorAll('#slab .lane[data-lane-id]'), function (n) {
      applyLane(n, n.dataset.laneId);
    });
    Array.prototype.forEach.call(document.querySelectorAll('#slab [data-lane-group]'), function (n) {
      applyGroup(n, n._laneIds || []);
    });
  }

  function normalizeMarks(map, cls) {
    var out = {};
    if (Array.isArray(map)) {
      map.forEach(function (id) { out[id] = String(cls || '').split(/\s+/).filter(Boolean); });
    } else {
      Object.keys(map || {}).forEach(function (id) {
        var v = map[id];
        out[id] = (Array.isArray(v) ? v : String(v || '').split(/\s+/)).filter(Boolean);
      });
    }
    return out;
  }

  Bench.marks = {
    set: function (source, map, cls) {
      marks[source] = normalizeMarks(map, cls);
      applyAll();
      Bench.emit('marks:changed', source);
    },
    clear: function (source) {
      if (!marks[source]) return;
      delete marks[source];
      applyAll();
      Bench.emit('marks:changed', source);
    },
    get: function (source) { return marks[source] || {}; },
    classesFor: classesFor,
    applyLane: applyLane,
    applyGroup: applyGroup,
    applyAll: applyAll
  };

  /* --- keys: one keyboard dispatcher -------------------------------------

     Bench.keys.register('z', handler, {description: 'toggle zoom'})
     Bench.keys.register('Tab', handler, {description: '...'})

     `key` is KeyboardEvent.key ('Escape', 'Tab', 'z', 't', 'x', ...). The
     handler gets the event; unless it returns false, the default action is
     prevented. Keys never fire while the user types in an input, textarea,
     select (the switcher) or contenteditable, or with Ctrl/Meta/Alt held.
     Several handlers on one key run newest first until one returns
     something other than false. Bench.keys.list() describes them all. */
  var keymap = {};

  function typing(target) {
    if (!target || !target.tagName) return false;
    var tag = target.tagName.toLowerCase();
    return tag === 'input' || tag === 'textarea' || tag === 'select' || target.isContentEditable;
  }

  Bench.keys = {
    register: function (key, handler, opts) {
      (keymap[key] = keymap[key] || []).unshift({ handler: handler, opts: opts || {} });
    },
    list: function () {
      var out = [];
      Object.keys(keymap).forEach(function (key) {
        keymap[key].forEach(function (entry) { out.push({ key: key, description: entry.opts.description || '' }); });
      });
      return out;
    }
  };

  document.addEventListener('keydown', function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (typing(event.target)) return;
    var entries = keymap[event.key] || (event.key.length === 1 ? keymap[event.key.toLowerCase()] : null);
    if (!entries) return;
    for (var i = 0; i < entries.length; i++) {
      var result;
      try { result = entries[i].handler(event); } catch (e) { console.error('bench: key ' + event.key, e); }
      if (result !== false) { event.preventDefault(); return; }
    }
  });

  window.Bench = Bench;
})();
