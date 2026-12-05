/* drafts.js — ticket 10: drafted Directives, local to this browser.

   Drafts live in shared state, Bench.state.drafts (an array, always replaced
   with a new array through Bench.set('drafts', ...), so 'state:drafts'
   fires), and are saved per slab in localStorage (`bench.drafts.<slug>`) so
   a reload keeps them. Nothing about a draft reaches the daemon until the
   user presses Send (tray.js): the Cut Reach Preview is a read-only POST
   under /api/ui/*, and no agent route can see it.

   A draft: {draft_id, type: 'cut', lanes: [id]}      Cut exact lanes
            {draft_id, type: 'cut', tier: name}       Cut the exact families that
                                                     Tier holds when Send lands
   Ticket 11 adds {type: 'pin', ...} and {type: 'comment', ...}; the tray
   renders any type through Bench.drafts.kinds[type].

   Gestures act on Bench.state.selection (never on Slab DOM targets), so the
   Lens (09) drafts with the same keys:
     x      draft (or un-draft) a Cut on the selected lane
   Bench.drafts API: toggleCutLane(id), addCutTier(name), remove(draft_id),
   clear(), has(id), list(). */
(function () {
  'use strict';
  var Bench = window.Bench;

  Bench.state.drafts = [];

  function storageKey(slug) { return 'bench.drafts.' + slug; }

  function save() {
    var slug = Bench.state.slug;
    if (!slug) return;
    try {
      if (Bench.state.drafts.length) localStorage.setItem(storageKey(slug), JSON.stringify(Bench.state.drafts));
      else localStorage.removeItem(storageKey(slug));
    } catch (e) { /* private window: drafts still work, they just do not survive a reload */ }
  }

  function restore(slug) {
    var saved = [];
    try { saved = JSON.parse(localStorage.getItem(storageKey(slug)) || '[]') || []; } catch (e) { saved = []; }
    if (!Array.isArray(saved)) saved = [];
    Bench.set('drafts', saved.filter(function (d) { return d && typeof d === 'object' && d.type && d.draft_id; }));
  }

  function newId() { return 'dr-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 7); }

  function put(drafts) {
    Bench.set('drafts', drafts);
    save();
  }

  function laneDraft(id) {
    return Bench.state.drafts.filter(function (d) {
      return d.type === 'cut' && d.lanes && d.lanes.length === 1 && d.lanes[0] === id;
    })[0] || null;
  }

  var api = {
    list: function () { return Bench.state.drafts.slice(); },
    has: function (id) { return !!laneDraft(id); },
    toggleCutLane: function (id) {
      if (!id || !Bench.laneById(id)) return false;
      var existing = laneDraft(id);
      if (existing) return api.remove(existing.draft_id);
      put(Bench.state.drafts.concat([{ draft_id: newId(), type: 'cut', lanes: [id] }]));
      return true;
    },
    addCutTier: function (name) {
      var dup = Bench.state.drafts.some(function (d) { return d.type === 'cut' && d.tier === name; });
      if (dup) return false;
      put(Bench.state.drafts.concat([{ draft_id: newId(), type: 'cut', tier: name }]));
      return true;
    },
    remove: function (draftId) {
      put(Bench.state.drafts.filter(function (d) { return d.draft_id !== draftId; }));
      return true;
    },
    clear: function () { put([]); },
    /* Ticket 11: any draft kind (pins.js, comments.js). add() returns the new
       draft_id; update() replaces fields of one draft. */
    add: function (draft) {
      var d = { draft_id: newId() };
      Object.keys(draft).forEach(function (k) { if (k !== 'draft_id') d[k] = draft[k]; });
      put(Bench.state.drafts.concat([d]));
      return d.draft_id;
    },
    update: function (draftId, changes) {
      put(Bench.state.drafts.map(function (d) {
        if (d.draft_id !== draftId) return d;
        var out = {};
        Object.keys(d).forEach(function (k) { out[k] = d[k]; });
        Object.keys(changes).forEach(function (k) { out[k] = changes[k]; });
        return out;
      }));
    },
    /* The batch Send posts: drafts without their local ids. */
    payload: function () {
      return Bench.state.drafts.map(function (d) {
        var out = {};
        Object.keys(d).forEach(function (k) { if (k !== 'draft_id') out[k] = d[k]; });
        return out;
      });
    },
    /* How each draft kind reads in the tray: {verb, what, warn?, title?}.
       Ticket 11 adds pin (pins.js) and comment (comments.js). `standing`:
       the same for a sent Directive, plus {state, stateCls} (tray.js). */
    standing: {},
    kinds: {
      cut: function (d) {
        if (d.tier !== undefined) return { verb: 'Cut', what: 'tier ' + d.tier };
        return { verb: 'Cut', what: (d.lanes || []).join(', ') };
      }
    }
  };
  Bench.drafts = api;

  /* Marks: lanes drafted for a Cut (draft-cut). */
  function mark() {
    var ids = [];
    Bench.state.drafts.forEach(function (d) {
      if (d.type === 'cut') (d.lanes || []).forEach(function (id) { if (ids.indexOf(id) < 0) ids.push(id); });
    });
    if (ids.length) Bench.marks.set('drafts', ids, 'draft-cut');
    else Bench.marks.clear('drafts');
  }
  Bench.on('state:drafts', mark);

  var shownSlug = null;
  Bench.on('slab:loaded', function (projection) {
    var slug = projection && projection.slab && projection.slab.slug;
    if (slug && slug !== shownSlug) { shownSlug = slug; restore(slug); }
  });

  Bench.keys.register('x', function () {
    var id = Bench.state.selection;
    if (!id) return false;
    api.toggleCutLane(id);
  }, { description: 'draft (or un-draft) a Cut on the selected lane' });
})();
