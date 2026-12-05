/* api.js (static demo): serves snapshotted GETs, refuses writes. */
(function () {
  'use strict';
  var Bench = window.Bench;
  try { window.EventSource = undefined; } catch (e) {}
  function file(path) {
    return 'data/' + path.replace(/^\//, '').replace(/[^A-Za-z0-9._-]/g, '_') + '.json';
  }
  function get(path) {
    return fetch(file(path)).then(function (resp) {
      if (!resp.ok) throw new Error('Not available in the static demo');
      return resp.json();
    });
  }
  function post() {
    return Promise.reject(new Error('Read-only demo: run Bench locally to steer'));
  }
  Bench.api = {
    get: get,
    post: post,
    slabs: function () { return get('/api/ui/slabs'); },
    slab: function (slug) { return get('/api/ui/slabs/' + encodeURIComponent(slug)); }
  };
})();
