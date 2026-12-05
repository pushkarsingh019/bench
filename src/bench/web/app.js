/* app.js — boot: pick a slab (?slab=, else the first), fetch, render.
   Bench.load(slug) is the full draw (boot, switching slabs: switcher.js);
   live updates patch in place instead (events.js -> Bench.updateSlab). */
(function () {
  'use strict';
  var Bench = window.Bench;

  function showEmpty(message) {
    var empty = document.getElementById('empty');
    empty.textContent = message;
    empty.hidden = false;
  }

  Bench.load = function (slug) {
    return Bench.api.slab(slug).then(function (projection) {
      Bench.state.slug = slug;
      Bench.state.projection = projection;
      document.getElementById('empty').hidden = true;
      Bench.emit('slab:loaded', projection);
      Bench.renderSlab(document.getElementById('slab'), projection);
      return projection;
    });
  };

  function boot() {
    var wanted = null;
    try { wanted = new URLSearchParams(location.search).get('slab'); } catch (e) {}
    Bench.api.slabs().then(function (data) {
      Bench.state.slabs = data.slabs;
      if (!data.slabs.length) return showEmpty('No slabs yet. Run `bench open` to start one.');
      var slug = wanted || data.slabs[0].slug;
      return Bench.load(slug);
    }).catch(function (err) {
      showEmpty('Could not load the slab: ' + err.message);
    });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
