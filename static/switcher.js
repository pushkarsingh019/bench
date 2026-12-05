/* switcher.js — ticket 02: the slab switcher in the corner (#corner).

   A native <select> listing every slab with its multiplicity header, plus a
   live dot. Choosing a slab calls Bench.load(slug) and rewrites ?slab= in
   place (no navigation). Switching never touches the daemon's writers: every
   slab keeps accepting `bench log` in the background, and a slab that changes
   while another is on view gets a "•" in the list until it is opened.
   Options are updated in place (text only), so an open dropdown stays open. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;

  var select = null, dot = null;
  var active = {}; // slugs with unseen activity

  function optionText(summary) {
    var mark = active[summary.slug] ? '• ' : '';
    var header = summary.header && summary.header.text ? ' — ' + summary.header.text : '';
    return mark + summary.slug + header;
  }

  function mount() {
    if (select) return;
    var host = document.getElementById('hud-switcher');
    var liveHost = document.getElementById('hud-live');
    if (!host) return;
    var wrap = el('label', 'switcher');
    wrap.appendChild(el('span', 'switcher-label', 'slab'));
    select = el('select', 'switcher-select');
    select.id = 'slab-switcher';
    select.setAttribute('aria-label', 'Switch slab');
    select.addEventListener('change', function () {
      var slug = select.value;
      if (!slug || slug === Bench.state.slug) return;
      delete active[slug];
      try { history.replaceState(null, '', '?slab=' + encodeURIComponent(slug)); } catch (e) {}
      Bench.load(slug).catch(function (err) { console.warn('bench: could not load ' + slug, err); });
    });
    wrap.appendChild(select);
    dot = el('span', 'live-dot');
    dot.title = 'live updates: connecting';
    host.appendChild(wrap);
    if (liveHost) liveHost.appendChild(dot);
    else host.appendChild(dot);
  }

  function render() {
    mount();
    if (!select) return;
    var slabs = Bench.state.slabs || [];
    var existing = {};
    Array.prototype.forEach.call(select.options, function (o) { existing[o.value] = o; });
    slabs.forEach(function (summary, i) {
      var option = existing[summary.slug];
      if (!option) {
        option = document.createElement('option');
        option.value = summary.slug;
        select.insertBefore(option, select.options[i] || null);
      }
      delete existing[summary.slug];
      var text = optionText(summary);
      if (option.textContent !== text) option.textContent = text;
    });
    Object.keys(existing).forEach(function (slug) { existing[slug].remove(); });
    if (Bench.state.slug && select.value !== Bench.state.slug) select.value = Bench.state.slug;
  }

  Bench.on('slab:loaded', function (projection) {
    delete active[projection.slab.slug];
    render();
  });
  Bench.on('slabs:updated', render);
  Bench.on('slab:activity', function (slug) {
    active[slug] = true;
    render();
  });
  Bench.on('live:status', function (status) {
    mount();
    if (!dot) return;
    dot.classList.toggle('on', status === 'live');
    dot.title = status === 'live' ? 'live updates: connected' : 'live updates: reconnecting…';
  });
})();
