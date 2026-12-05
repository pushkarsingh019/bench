/* events.js — ticket 02: live updates over SSE (GET /api/events).

   The daemon's first frame is `hello` {boot, types}: this file listens for
   exactly those event names, so a new server-side event type needs no change
   here. For every event it:
     - emits 'event:<type>' (payload) on the Bench hub, for later tickets;
     - refreshes the switcher's summary of the slab it concerns (no fetch);
     - if it concerns the slab on view, refetches that projection and patches
       the page in place (Bench.updateSlab: no scroll, no focus, nothing moves).
   Bursts coalesce into one fetch in flight plus one trailing fetch.

   Reconnection: the browser's EventSource retries on its own (the daemon
   sends `retry:`); if it gives up (readyState CLOSED) we start a new one. Any
   reconnect, or a new `boot` id (the daemon restarted), re-syncs the slab
   list and the slab on view, since events may have been missed meanwhile.

   Also emits: 'slabs:updated' (summaries), 'slab:activity' (slug) when a slab
   not on view changes, 'live:status' ('live' | 'reconnecting'). */
(function () {
  'use strict';
  var Bench = window.Bench;

  var source = null;
  var opened = false;       // has any stream ever opened in this page
  var lastBoot = null;
  var listening = {};       // event names with a listener on the current source
  var retryTimer = null;
  var inflight = false, pending = false;

  function setStatus(status) {
    Bench.state.live = status;
    Bench.emit('live:status', status);
  }

  /* Refetch the slab on view and patch it in place. */
  function refresh() {
    var slug = Bench.state.slug;
    if (!slug) return;
    if (inflight) { pending = true; return; }
    inflight = true;
    Bench.api.slab(slug).then(function (projection) {
      if (Bench.state.slug !== slug) return; // the user switched slabs meanwhile
      Bench.state.projection = projection;
      Bench.emit('slab:loaded', projection);
      Bench.updateSlab(document.getElementById('slab'), projection);
    }).catch(function (err) {
      console.warn('bench: live refresh failed', err);
    }).then(function () {
      inflight = false;
      if (pending) { pending = false; refresh(); }
    });
  }

  function refreshList() {
    return Bench.api.slabs().then(function (data) {
      Bench.state.slabs = data.slabs;
      Bench.emit('slabs:updated', data.slabs);
      if (!Bench.state.slug && data.slabs.length) Bench.load(data.slabs[0].slug);
    }).catch(function (err) {
      console.warn('bench: slab list refresh failed', err);
    });
  }

  function noteSummary(slug, summary) {
    var slabs = Bench.state.slabs || [];
    for (var i = 0; i < slabs.length; i++) {
      if (slabs[i].slug === slug) {
        if (summary) { slabs[i] = summary; Bench.emit('slabs:updated', slabs); }
        return;
      }
    }
    refreshList(); // a slab this tab has not seen yet
  }

  function resync() {
    refreshList();
    refresh();
  }

  function onEvent(type, message) {
    var data;
    try { data = JSON.parse(message.data); } catch (e) { return; }
    Bench.emit('event:' + type, data);
    if (!data || !data.slug) return;
    noteSummary(data.slug, data.summary);
    if (data.slug === Bench.state.slug) refresh();
    else Bench.emit('slab:activity', data.slug);
  }

  function listen(type) {
    if (listening[type] || !source) return;
    listening[type] = true;
    source.addEventListener(type, function (message) { onEvent(type, message); });
  }

  function connect() {
    if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
    if (source) source.close();
    listening = {};
    source = new EventSource('/api/events');
    source.addEventListener('hello', function (message) {
      var hello = {};
      try { hello = JSON.parse(message.data); } catch (e) {}
      (hello.types || []).forEach(listen);
      var restarted = lastBoot !== null && hello.boot !== lastBoot;
      lastBoot = hello.boot;
      setStatus('live');
      if (opened || restarted) resync();
      opened = true;
    });
    source.addEventListener('error', function () {
      setStatus('reconnecting');
      if (source.readyState === EventSource.CLOSED && !retryTimer) {
        retryTimer = setTimeout(connect, 2000);
      }
    });
  }

  Bench.live = { connect: connect, refresh: refresh, resync: resync };

  if (typeof EventSource === 'undefined') return;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', connect);
  else connect();
})();
