/* chapters.js — ticket 07: Chapter headers across the top of the Slab.

   Chapters are agent-authored narrative phase markers (`bench chapter`).
   Each one is drawn in #chapter-strip (the reserved row above the Wave
   ruler) at both zoom levels (z-overview / z-detail, like the Wave heads):
     - a Chapter stamped with --wave W sits at that Wave's first column;
     - otherwise at entry `at_entry` (the first entry it heads), via
       layout.xOfEntry; until a lane lands after it, at the right edge of
       the drawn content, dashed ("pending").
   A header runs to the next header. Chapters stamped back to back (no lane
   between) share one header. Titles and summaries are agent voice and go in
   as text only; hovering a header opens a card with the full summary.

   Live: `chapter_added` refetches the projection (events.js); this file
   redraws the strip on 'slab:rendered' and flashes Chapters it has not
   seen. During "As of this lane" (asof.js) Chapters after entry k dim. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var ZOOMS = ['overview', 'detail'];

  var seen = { slug: null, numbers: null };
  var card = null, hideTimer = null;

  function strip() { return document.getElementById('chapter-strip'); }

  function place(ch, projection, layout) {
    if (ch.wave !== null && ch.wave !== undefined) {
      var waves = projection.waves || [];
      for (var i = 0; i < waves.length; i++) {
        if (waves[i].kind === 'wave' && waves[i].number === ch.wave && layout.segments[waves[i].index]) {
          return { x: layout.segments[waves[i].index].x, pending: false };
        }
      }
    }
    var x = layout.xOfEntry(ch.at_entry);
    if (x === null || x === undefined) return { x: layout.contentEnd, pending: true };
    return { x: x, pending: false };
  }

  /* [{x, pending, chapters: [...]}] sorted by x, chapters sharing an x merged. */
  function groups(chapters, projection, layout) {
    var byX = {};
    chapters.forEach(function (ch) {
      var at = place(ch, projection, layout);
      var key = String(Math.round(at.x));
      if (!byX[key]) byX[key] = { x: at.x, pending: at.pending, chapters: [] };
      byX[key].chapters.push(ch);
      byX[key].pending = byX[key].pending && at.pending;
    });
    return Object.keys(byX).map(function (k) { return byX[k]; }).sort(function (a, b) { return a.x - b.x; });
  }

  function where(ch) {
    return ch.wave !== null && ch.wave !== undefined ? 'Wave ' + ch.wave : 'from entry #' + ch.at_entry;
  }

  function buildHead(group, zoom, width) {
    var chs = group.chapters;
    var last = chs[chs.length - 1];
    var head = el('div', 'chapter-head z-' + zoom + (group.pending ? ' pending' : ''));
    head.style.left = group.x + 'px';
    head.style.width = Math.max(18, width) + 'px';
    head.dataset.chapters = chs.map(function (c) { return c.chapter; }).join(' ');
    head.dataset.atEntry = Math.min.apply(null, chs.map(function (c) { return c.at_entry; }));
    head.appendChild(el('span', 'ch-num', '§' + chs.map(function (c) { return c.chapter; }).join(',')));
    var title = el('span', 'ch-title agent-voice', chs.map(function (c) { return c.title; }).join(' / '));
    head.appendChild(title);
    if (last.summary) head.appendChild(el('span', 'ch-summary agent-voice', last.summary));
    head.setAttribute('aria-label', 'Chapter ' + head.dataset.chapters + ': ' + title.textContent);
    if (chs.some(function (c) { return seen.numbers && !seen.numbers[c.chapter]; })) head.classList.add('fresh');
    return head;
  }

  function render(projection) {
    var root = strip();
    var layouts = Bench.slab && Bench.slab.layouts && Bench.slab.layouts();
    if (!root || !layouts) return;
    var chapters = (projection.chapters || []).slice().sort(function (a, b) { return a.chapter - b.chapter; });
    if (seen.slug !== projection.slab.slug) seen = { slug: projection.slab.slug, numbers: null };
    root.textContent = '';
    ZOOMS.forEach(function (zoom) {
      var layout = layouts[zoom];
      if (!layout) return;
      var gs = groups(chapters, projection, layout);
      gs.forEach(function (g, i) {
        var next = i + 1 < gs.length ? gs[i + 1].x : Math.max(layout.planeW, g.x + 220);
        root.appendChild(buildHead(g, zoom, next - g.x - 3));
      });
    });
    var numbers = {};
    chapters.forEach(function (c) { numbers[c.chapter] = true; });
    seen.numbers = numbers;
    markAsOf();
  }

  /* Chapters that begin after entry k dim with the lanes after k. */
  function markAsOf() {
    var k = Bench.state.asOf;
    var root = strip();
    if (!root) return;
    Array.prototype.forEach.call(root.querySelectorAll('.chapter-head'), function (head) {
      head.classList.toggle('after-k', k !== null && k !== undefined && Number(head.dataset.atEntry) > k);
    });
  }

  // --- the card: title, where, and the full summary, in agent voice ----------

  function chapterCard() {
    if (!card) {
      card = el('div', 'chapter-card');
      card.id = 'chapter-card';
      card.hidden = true;
      card.setAttribute('role', 'tooltip');
      document.body.appendChild(card);
    }
    return card;
  }

  function showCard(head) {
    if (hideTimer) { clearTimeout(hideTimer); hideTimer = null; }
    var p = Bench.state.projection;
    if (!p) return;
    var wanted = head.dataset.chapters.split(' ').map(Number);
    var chs = (p.chapters || []).filter(function (c) { return wanted.indexOf(c.chapter) >= 0; });
    var c = chapterCard();
    c.textContent = '';
    chs.forEach(function (ch) {
      var box = el('div', 'cc-chapter');
      box.appendChild(el('div', 'cc-meta', 'Chapter ' + ch.chapter + ' · ' + where(ch) +
        (head.classList.contains('pending') ? ' (no lane yet)' : '') + ' · stamped by the agent'));
      box.appendChild(el('div', 'cc-title agent-voice', ch.title));
      if (ch.summary) box.appendChild(el('div', 'cc-summary agent-voice agent-block', ch.summary));
      c.appendChild(box);
    });
    c.hidden = false;
    var r = head.getBoundingClientRect();
    var left = Math.min(Math.max(8, r.left), window.innerWidth - c.offsetWidth - 8);
    c.style.left = left + 'px';
    c.style.top = (r.bottom + 4) + 'px';
  }

  function hideSoon() {
    if (hideTimer) clearTimeout(hideTimer);
    hideTimer = setTimeout(function () { hideTimer = null; if (card) card.hidden = true; }, 120);
  }

  function wire() {
    document.addEventListener('mouseover', function (event) {
      var head = event.target.closest && event.target.closest('#chapter-strip .chapter-head');
      if (head) showCard(head);
    });
    document.addEventListener('mouseout', function (event) {
      var head = event.target.closest && event.target.closest('#chapter-strip .chapter-head');
      var to = event.relatedTarget;
      if (head && !(to && to.closest && to.closest('#chapter-strip .chapter-head') === head)) hideSoon();
    });
    window.addEventListener('scroll', function () { if (card) card.hidden = true; }, true);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();

  Bench.on('slab:rendered', render);
  Bench.on('state:asOf', markAsOf);

  Bench.chapters = { render: render };
})();
