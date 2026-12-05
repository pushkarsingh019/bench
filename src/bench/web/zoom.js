/* zoom.js — semantic zoom keyboard shortcut (`z` toggles Waves / Lanes).
   Continuous spatial pan & pinch-zoom live in viewport.js. */
(function () {
  'use strict';
  var Bench = window.Bench;

  Bench.keys.register('z', function () {
    if (!Bench.slab || !Bench.slab.layout()) return false;
    Bench.slab.zoomTo(Bench.state.zoom === 'overview' ? 'detail' : 'overview');
  }, { description: 'toggle Waves / Lanes zoom' });
})();
