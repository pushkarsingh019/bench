/* api.js — the page's only door to the daemon: GET/POST under /api/ui/*.
   The page never calls /api/agent/*. */
(function () {
  'use strict';
  var Bench = window.Bench;

  function request(method, path, body) {
    var opts = { method: method, headers: {} };
    if (body !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    return fetch(path, opts).then(function (resp) {
      return resp.json().then(function (data) {
        if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
        return data;
      });
    });
  }

  Bench.api = {
    get: function (path) { return request('GET', path); },
    post: function (path, body) { return request('POST', path, body); },
    slabs: function () { return request('GET', '/api/ui/slabs'); },
    slab: function (slug) { return request('GET', '/api/ui/slabs/' + encodeURIComponent(slug)); }
  };
})();
