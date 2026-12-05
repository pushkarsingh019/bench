/* tiers.js — ticket 06: the user arranges Tiers (display only).

   A small panel (#tier-panel), opened from "Arrange tiers" above the Slab or
   a Tier label's ⋯ / promote… button ('tiers:open' {tier}). Every edit is
   one POST /api/ui/slabs/{slug}/tiers (see bench/tiers.py for the ops) made
   against the layout revision on screen; the daemon broadcasts
   `tiers_updated` and every tab redraws its Tier strips. Logged `family`
   values are never touched: a Tier only lists which exact family ids it shows.

     inbox (unsorted)  promote a family into a new Tier or an existing one
     each Tier         move up / down, rename, dissolve (families back to
                       the inbox), split checked families into a new Tier,
                       merge with another Tier
     new Tier          create an empty Tier (then promote or split into it) */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;

  var panel = null, focusTier = null, shownSig = null, pendingRender = false;

  function ensure() {
    if (panel) return panel;
    panel = el('aside', 'tier-panel');
    panel.id = 'tier-panel';
    panel.hidden = true;
    panel.setAttribute('aria-label', 'Arrange tiers');
    document.body.appendChild(panel);
    panel.addEventListener('focusout', function () {
      setTimeout(function () { if (pendingRender && !panel.contains(document.activeElement)) render(); }, 0);
    });
    return panel;
  }

  function lanes(g) { return g.lane_ids.length + ' lane' + (g.lane_ids.length === 1 ? '' : 's'); }

  function layoutOf(p) { return p.tier_layout || { rev: 0, tiers: [] }; }

  function groupOf(p, name) {
    for (var i = 0; i < p.tiers.length; i++) if (p.tiers[i].name === name) return p.tiers[i];
    return { lane_ids: [], families: [] };
  }

  function button(text, cls, title) {
    var b = el('button', 'tp-btn' + (cls ? ' ' + cls : ''), text);
    b.type = 'button';
    if (title) b.title = title;
    return b;
  }

  function send(op) {
    var p = Bench.state.projection;
    if (!p) return;
    op.rev = layoutOf(p).rev;
    status('', false);
    Bench.api.post('/api/ui/slabs/' + encodeURIComponent(p.slab.slug) + '/tiers', op).then(function () {
      if (Bench.live && Bench.live.refresh) Bench.live.refresh();
      else Bench.load(p.slab.slug);
    }).catch(function (err) {
      status(err.message, true);
      if (Bench.live && Bench.live.refresh) Bench.live.refresh();
    });
  }

  function status(text, isError) {
    var s = panel && panel.querySelector('.tp-status');
    if (!s) return;
    s.textContent = text;
    s.classList.toggle('error', !!isError);
  }

  function select(options, cls) {
    var s = el('select', 'tp-select' + (cls ? ' ' + cls : ''));
    options.forEach(function (o) {
      var opt = el('option', null, o[1]);
      opt.value = o[0];
      s.appendChild(opt);
    });
    return s;
  }

  function input(placeholder) {
    var i = el('input', 'tp-input');
    i.type = 'text';
    i.placeholder = placeholder;
    i.maxLength = 64;
    return i;
  }

  function inbox(p, names) {
    var g = groupOf(p, 'unsorted');
    var box = el('section', 'tp-tier tp-inbox');
    var head = el('div', 'tp-head');
    head.appendChild(el('span', 'tp-name', 'unsorted (inbox)'));
    head.appendChild(el('span', 'tp-count', lanes(g)));
    box.appendChild(head);
    if (!g.families.length) {
      box.appendChild(el('p', 'tp-note', 'No emergent families. New families land here until you promote them.'));
      return box;
    }
    g.families.forEach(function (fam) {
      var r = el('div', 'tp-row');
      r.appendChild(el('span', 'tp-fam', fam));
      var target = select([['', 'into a new tier']].concat(names.map(function (n) { return [n, 'into ' + n]; })));
      r.appendChild(target);
      var go = button('Promote', 'primary', 'Show family ' + fam + ' in a Tier (its logged family stays ' + fam + ')');
      go.addEventListener('click', function () {
        send(target.value ? { op: 'promote', family: fam, into: target.value } : { op: 'promote', family: fam });
      });
      r.appendChild(go);
      box.appendChild(r);
    });
    return box;
  }

  function tierBox(p, tier, index, names) {
    var g = groupOf(p, tier.name);
    var box = el('section', 'tp-tier');
    box.dataset.tier = tier.name;
    if (tier.name === focusTier) box.classList.add('focus');
    var head = el('div', 'tp-head');
    head.appendChild(el('span', 'tp-name', tier.name));
    head.appendChild(el('span', 'tp-count', lanes(g)));
    var up = button('↑', 'icon', 'Move up'), down = button('↓', 'icon', 'Move down');
    up.disabled = index === 0;
    down.disabled = index === names.length - 1;
    function move(delta) {
      var order = names.slice();
      var j = index + delta;
      order.splice(index, 1);
      order.splice(j, 0, tier.name);
      send({ op: 'reorder', order: order });
    }
    up.addEventListener('click', function () { move(-1); });
    down.addEventListener('click', function () { move(1); });
    head.appendChild(up);
    head.appendChild(down);
    var dissolve = button('Dissolve', 'quiet', 'Remove this Tier; its families go back to the inbox');
    dissolve.addEventListener('click', function () { send({ op: 'dissolve', tier: tier.name }); });
    head.appendChild(dissolve);
    box.appendChild(head);

    var fams = el('div', 'tp-fams');
    var checks = [];
    if (!tier.families.length) fams.appendChild(el('span', 'tp-note', 'no families yet'));
    tier.families.forEach(function (fam) {
      var lab = el('label', 'tp-check');
      var cb = el('input');
      cb.type = 'checkbox';
      cb.value = fam;
      checks.push(cb);
      lab.appendChild(cb);
      lab.appendChild(el('span', 'tp-fam', fam));
      fams.appendChild(lab);
    });
    box.appendChild(fams);

    // Rename / split / merge sit behind one disclosure, open for the Tier
    // the user came from, so the panel stays calm.
    var more = el('details', 'tp-more');
    if (tier.name === focusTier) more.open = true;
    more.appendChild(el('summary', null, 'rename · split · merge'));
    box.appendChild(more);
    var rename = el('div', 'tp-row');
    var newName = input('rename to…');
    var renameBtn = button('Rename');
    renameBtn.addEventListener('click', function () {
      if (newName.value.trim()) send({ op: 'rename', tier: tier.name, name: newName.value.trim() });
    });
    rename.appendChild(newName);
    rename.appendChild(renameBtn);
    more.appendChild(rename);

    if (tier.families.length) {
      var split = el('div', 'tp-row');
      var splitName = input('new tier for checked…');
      var splitBtn = button('Split', null, 'Move the checked families into a new Tier right after this one');
      splitBtn.addEventListener('click', function () {
        var picked = checks.filter(function (c) { return c.checked; }).map(function (c) { return c.value; });
        if (!picked.length) { status('Check one or more families to split off.', true); return; }
        send({ op: 'split', tier: tier.name, families: picked, name: splitName.value.trim() });
      });
      split.appendChild(splitName);
      split.appendChild(splitBtn);
      more.appendChild(split);
    }

    var others = names.filter(function (n) { return n !== tier.name; });
    if (others.length) {
      var merge = el('div', 'tp-row');
      var withSel = select(others.map(function (n) { return [n, 'merge ' + n + ' into this']; }));
      var mergeBtn = button('Merge', null, 'One Tier holding both family sets, here');
      mergeBtn.addEventListener('click', function () { send({ op: 'merge', tiers: [tier.name, withSel.value] }); });
      merge.appendChild(withSel);
      merge.appendChild(mergeBtn);
      more.appendChild(merge);
    }
    return box;
  }

  function signature(p) {
    return JSON.stringify([p.slab.slug, layoutOf(p), groupOf(p, 'unsorted').families,
      p.tiers.map(function (t) { return t.lane_ids.length; }), focusTier]);
  }

  function render() {
    var p = Bench.state.projection;
    if (!panel || panel.hidden || !p) return;
    // Never rebuild under a user who is typing a name or picking an option.
    var active = document.activeElement;
    if (panel.contains(active) && (active.matches('input[type="text"], select') && active.value)) { pendingRender = true; return; }
    pendingRender = false;
    var sig = signature(p);
    if (sig === shownSig) return;
    shownSig = sig;
    var keepScroll = panel.scrollTop;
    var keepStatus = panel.querySelector('.tp-status');
    panel.textContent = '';
    var head = el('div', 'tp-title');
    head.appendChild(el('span', null, 'Tiers'));
    var close = button('×', 'icon tp-close', 'Close (Esc)');
    close.addEventListener('click', closePanel);
    head.appendChild(close);
    panel.appendChild(head);
    panel.appendChild(el('p', 'tp-note', 'Display only: a Tier lists the exact logged family ids it shows. ' +
      'Lanes keep their logged family; past Cuts keep the families they locked.'));
    var st = el('p', 'tp-status');
    if (keepStatus) { st.textContent = keepStatus.textContent; st.className = keepStatus.className; }
    panel.appendChild(st);
    var layout = layoutOf(p);
    var names = layout.tiers.map(function (t) { return t.name; });
    panel.appendChild(inbox(p, names));
    layout.tiers.forEach(function (tier, i) { panel.appendChild(tierBox(p, tier, i, names)); });
    var create = el('div', 'tp-row tp-create');
    var name = input('new tier name…');
    var go = button('Create tier', 'primary');
    go.addEventListener('click', function () { if (name.value.trim()) send({ op: 'create', name: name.value.trim() }); });
    create.appendChild(name);
    create.appendChild(go);
    panel.appendChild(create);
    panel.scrollTop = keepScroll;
    if (focusTier) {
      var target = panel.querySelector('.tp-tier[data-tier="' + CSS.escape(focusTier) + '"]') ||
        (focusTier === 'unsorted' ? panel.querySelector('.tp-inbox') : null);
      if (target) target.scrollIntoView({ block: 'nearest' });
    }
  }

  function openPanel(data) {
    ensure();
    focusTier = data && data.tier ? data.tier : null;
    panel.hidden = false;
    shownSig = null;
    render();
  }

  function closePanel() {
    if (!panel) return;
    panel.hidden = true;
    panel.textContent = '';
    shownSig = null;
  }

  Bench.on('tiers:open', openPanel);
  Bench.on('slab:loaded', function () { render(); });
  Bench.keys.register('Escape', function () {
    if (!panel || panel.hidden) return false;
    closePanel();
  }, { description: 'close the Tier panel' });

  Bench.tiers = { open: openPanel, close: closePanel, send: send };
})();
