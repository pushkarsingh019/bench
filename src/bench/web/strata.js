/* strata.js — ticket 07: Mechanism Stratigraphy, shown compactly.

   The daemon derives it (bench.stratigraphy, zero LLM calls): concept tokens
   from lane ids, claims and the lines each `--src` snapshot added, with the
   entry where each token first entered and whether it survived into the
   Spine. projection.stratigraphy = {version, lane_tokens, timeline, spine}.

   Two places, nothing on the Slab itself:
     .strata-line (a row of the Slab bar)  the Spine as a token sequence, root
         first: each Spine step lists the tokens it added to the chain, a
         borrowed token (first entered off this step) faint with its origin.
         Hovering a token marks the lanes that carry it (Bench.marks
         'strata': token-carrier, token-origin); clicking a step opens it.
     Drawer section "Stratigraphy"        the selected lane's tokens, each with
         the entry where it first entered (click to open that lane) and
         whether it reached the Spine.
   During "As of this lane" both read Bench.state.asOfView, so the strata
   are those known at entry k. Tokens are deterministic data, not agent
   voice: they are drawn in the data face. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var PER_STEP = 4;

  function view() { return Bench.state.asOfView || Bench.state.projection; }

  function index(strata) {
    if (!strata) return {};
    if (!strata._byToken) {
      strata._byToken = {};
      (strata.timeline || []).forEach(function (r) { strata._byToken[r.token] = r; });
    }
    return strata._byToken;
  }

  function carriers(strata, token) {
    var out = [];
    Object.keys(strata.lane_tokens || {}).forEach(function (id) {
      var t = strata.lane_tokens[id];
      if (t.id.indexOf(token) >= 0 || t.claim.indexOf(token) >= 0 || t.src.indexOf(token) >= 0) out.push(id);
    });
    return out;
  }

  function markToken(token) {
    var p = view();
    var strata = p && p.stratigraphy;
    if (!token || !strata) { Bench.marks.clear('strata'); return; }
    var row = index(strata)[token];
    var map = {};
    carriers(strata, token).forEach(function (id) { map[id] = 'token-carrier'; });
    if (row) map[row.first_lane] = 'token-carrier token-origin';
    Bench.marks.set('strata', map);
  }

  function tokenChip(t, stepEntry) {
    var borrowed = stepEntry !== undefined && t.first_entry < stepEntry;
    var chip = el('span', 'strata-tok src-' + t.source + (borrowed ? ' borrowed' : ''), t.token);
    chip.dataset.token = t.token;
    chip.title = t.token + ': first entered at #' + t.first_entry + ' (' + t.first_lane + ', from its ' + t.source + ')' +
      (borrowed ? '\nborrowed onto the Spine here' : '');
    return chip;
  }

  // --- the Spine as a token sequence (a row in the Slab bar) -------------------

  function line() {
    var host = document.getElementById('strata-summary');
    if (!host) return null;
    var node = host.querySelector('.strata-line');
    if (!node) {
      node = el('div', 'strata-line');
      node.addEventListener('mouseover', function (event) {
        var chip = event.target.closest('.strata-tok');
        markToken(chip ? chip.dataset.token : null);
      });
      node.addEventListener('mouseleave', function () { markToken(null); });
      node.addEventListener('click', function (event) {
        var step = event.target.closest('.strata-step[data-lane]');
        if (step) Bench.set('selection', step.dataset.lane);
      });
      host.appendChild(node);
    }
    return node;
  }

  function renderLine() {
    var node = line();
    var p = view();
    if (!node || !p) return;
    var strata = p.stratigraphy;
    var steps = (strata && strata.spine) || [];
    var sig = JSON.stringify([p.as_of, steps]);
    if (node._sig === sig) return;
    node._sig = sig;
    node.textContent = '';
    var label = el('span', 'strata-label', p.as_of ? 'strata as of #' + p.as_of : 'spine strata');
    label.title = 'Mechanism Stratigraphy: the tokens each Spine step added (from lane ids, claims and --src added lines),\n' +
      'root first. Faint tokens were borrowed: they first entered elsewhere. Hover a token to see the lanes carrying it.';
    node.appendChild(label);
    var shown = steps.filter(function (st) { return st.tokens.length; });
    if (!shown.length) { node.appendChild(el('span', 'strata-empty', '—')); return; }
    var seq = el('span', 'strata-seq');
    shown.forEach(function (st, i) {
      if (i) seq.appendChild(el('span', 'strata-arrow', '→'));
      var step = el('span', 'strata-step');
      step.dataset.lane = st.lane_id;
      step.title = '#' + st.entry_index + ' ' + st.lane_id + ' adds: ' + st.tokens.map(function (t) { return t.token; }).join(' ');
      step.appendChild(el('span', 'strata-entry', '#' + st.entry_index));
      st.tokens.slice(0, PER_STEP).forEach(function (t) { step.appendChild(tokenChip(t, st.entry_index)); });
      if (st.tokens.length > PER_STEP) step.appendChild(el('span', 'strata-more', '+' + (st.tokens.length - PER_STEP)));
      seq.appendChild(step);
    });
    node.appendChild(seq);
  }

  // --- the drawer breadcrumb ---------------------------------------------------

  function drawerSection(lane) {
    var p = view();
    var strata = p && p.stratigraphy;
    var mine = strata && strata.lane_tokens && strata.lane_tokens[lane.id];
    if (!strata) return null;
    var s = el('section', 'drawer-section strata-section');
    s.appendChild(el('h3', 'drawer-h', 'Stratigraphy' + (p.as_of ? ' as of #' + p.as_of : '')));
    if (!mine) {
      s.appendChild(el('p', 'drawer-faint', 'Not logged yet as of entry #' + p.as_of + '.'));
      return s;
    }
    var byToken = index(strata);
    var any = false;
    [['id', 'id'], ['claim', 'claim'], ['src', '--src added']].forEach(function (part) {
      var tokens = mine[part[0]] || [];
      if (!tokens.length) return;
      any = true;
      var row = el('div', 'strata-row');
      row.appendChild(el('span', 'strata-src', part[1]));
      tokens.forEach(function (token) {
        var r = byToken[token] || { token: token, first_entry: lane.entry_index, first_lane: lane.id, source: part[0] };
        var item = el('span', 'strata-crumb' + (r.first_lane === lane.id ? ' new-here' : '') + (r.on_spine ? ' on-spine' : ''));
        item.appendChild(el('span', 'strata-tok', token));
        if (r.first_lane === lane.id) {
          item.appendChild(el('span', 'strata-origin', 'new here'));
        } else {
          var link = el('button', 'strata-origin', '#' + r.first_entry);
          link.type = 'button';
          link.title = 'first entered at #' + r.first_entry + ': ' + r.first_lane;
          link.addEventListener('click', function () { Bench.set('selection', r.first_lane); });
          item.appendChild(link);
        }
        item.title = token + ' — first entered at #' + r.first_entry + ' (' + r.first_lane + ')' +
          (r.on_spine ? '; on the Spine from #' + r.spine_entry : '; not on the Spine');
        row.appendChild(item);
      });
      s.appendChild(row);
    });
    if (!any) s.appendChild(el('p', 'drawer-faint', 'No concept tokens in this lane’s id, claim or --src additions.'));
    return s;
  }

  Bench.on('slab:rendered', renderLine);
  Bench.on('state:asOfView', function () { renderLine(); });

  Bench.strata = { drawerSection: drawerSection, renderLine: renderLine, markToken: markToken };
})();
