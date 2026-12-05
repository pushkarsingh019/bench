/* sense.js — ticket 18: Private Mechanism Map, opt-in 1-click Probe Wagers,
   "Just show me" bypass, and Deep Dive (/bench-learn) handoff.

   Strictly user-seam: talks ONLY to /api/ui/slabs/{slug}/sense*.
   Never blocks Cut, Pin, Comment, or Send. All strings go through textContent. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var enc = encodeURIComponent;

  Bench.state.sense = null;

  var loadedSlug = null;
  var inflight = null;
  var activeDeepDiveCmd = null;
  var openNoteKey = null;

  var LEVEL_LABELS = [
    '0/5 unseen',
    '1/5 seen',
    '2/5 first check',
    '3/5 corroborated',
    '4/5 wave-tested',
    '5/5 edge-tested'
  ];

  // --- API & state helpers ----------------------------------------------------

  function currentSlug() {
    var p = Bench.state.projection;
    return (p && p.slab && p.slab.slug) || Bench.state.slug || null;
  }

  function isWagerMode() {
    return !!(Bench.state.sense && Bench.state.sense.wager_mode);
  }

  function calibrationText(sense) {
    var cal = (sense && sense.calibration) || { correct: 0, total: 0 };
    return cal.correct + '/' + cal.total;
  }

  function shellToken(val) {
    var s = String(val || '');
    if (!s) return "''";
    if (/^[A-Za-z0-9._\-/:@]+$/.test(s)) return s;
    return "'" + s.replace(/'/g, "'\\''") + "'";
  }

  function buildDeepDiveCommand(slug, opts) {
    opts = opts || {};
    var outDir = '/tmp/bench-export-' + slug;
    var cmd = 'bench export --slab ' + shellToken(slug) + ' --out ' + shellToken(outDir) +
      ' --force' +
      (opts.withSense === false ? '' : ' --with-sense') +
      ' && /bench-learn ' + shellToken(outDir);
    if (opts.a) cmd += ' --a ' + shellToken(opts.a);
    if (opts.b) cmd += ' --b ' + shellToken(opts.b);
    if (opts.mechanism) cmd += ' --mechanism ' + shellToken(opts.mechanism);
    return cmd;
  }

  function copyText(text, onDone) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        if (onDone) onDone(true);
      }, function () {
        fallbackCopy(text, onDone);
      });
      return;
    }
    fallbackCopy(text, onDone);
  }

  function fallbackCopy(text, onDone) {
    var ok = false;
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand('copy');
      document.body.removeChild(ta);
    } catch (e) { ok = false; }
    if (onDone) onDone(ok);
  }

  function updateMastheadBadge() {
    var wrap = document.getElementById('axis-controls');
    if (!wrap) return;
    var buttons = wrap.querySelectorAll('button.axis-pill');
    var sheetBtn = buttons.length >= 2 ? buttons[1] : null;
    if (!sheetBtn) return;
    var s = Bench.state.sense;
    var label = 'Axis Sheet & Map (m)';
    if (s) {
      var cal = s.calibration || { correct: 0, total: 0 };
      var disc = s.discovered || [];
      var rechecks = disc.filter(function (d) { return d.needs_recheck; }).length;
      if (cal.total > 0) {
        label += ' · ' + cal.correct + '/' + cal.total + (rechecks ? ' ⚠' : '');
      } else if (disc.length > 0) {
        label += ' (' + disc.length + ')';
      }
      sheetBtn.title = 'Toggle Morphological Axis Sheet & private Mechanism Map (m) · calibration ' +
        cal.correct + '/' + cal.total + (rechecks ? ' · ' + rechecks + ' re-check(s) flagged' : '');
    }
    sheetBtn.textContent = label;
  }

  function syncToggleButtons() {
    var on = isWagerMode();
    Array.prototype.forEach.call(document.querySelectorAll('.sense-wager-toggle'), function (btn) {
      btn.setAttribute('aria-pressed', String(on));
      btn.textContent = on ? 'Wager: on' : 'Wager: off';
    });
  }

  function applySense(data) {
    Bench.state.sense = data;
    loadedSlug = data && data.slug ? data.slug : currentSlug();
    syncToggleButtons();
    updateMastheadBadge();
    Bench.emit('sense:updated', data);
    // Refresh open Mechanism Map rail if Axis Sheet is open.
    var rail = document.getElementById('sense-rail');
    if (rail && Bench.state.axisSheetOpen) renderRail(rail);
  }

  function fetchSense(slug, force) {
    slug = slug || currentSlug();
    if (!slug) return Promise.resolve(null);
    if (!force && loadedSlug === slug && Bench.state.sense) {
      return Promise.resolve(Bench.state.sense);
    }
    if (!force && inflight && inflight.slug === slug) return inflight.promise;
    var p = Bench.api.get('/api/ui/slabs/' + enc(slug) + '/sense').then(function (data) {
      if (currentSlug() === slug) applySense(data);
      return data;
    }, function () {
      return null;
    });
    inflight = { slug: slug, promise: p };
    p.then(function () { if (inflight && inflight.promise === p) inflight = null; });
    return p;
  }

  function postSettings(body) {
    var slug = currentSlug();
    if (!slug) return Promise.resolve(null);
    return Bench.api.post('/api/ui/slabs/' + enc(slug) + '/sense/settings', body).then(function (data) {
      applySense(data);
      return data;
    });
  }

  function postWager(body) {
    var slug = currentSlug();
    if (!slug) return Promise.resolve(null);
    return Bench.api.post('/api/ui/slabs/' + enc(slug) + '/sense/wager', body).then(function (data) {
      applySense(data);
      return data;
    });
  }

  function findRecordedWager(wagerId) {
    var list = (Bench.state.sense && Bench.state.sense.wagers) || [];
    for (var i = list.length - 1; i >= 0; i--) {
      if (list[i].id === wagerId) return list[i];
    }
    return null;
  }

  function waveOfLane(laneId) {
    if (!laneId) return null;
    var lane = Bench.laneById(laneId);
    if (!lane) return null;
    if (typeof lane.wave === 'number' && isFinite(lane.wave)) return lane.wave;
    var p = Bench.state.projection;
    var waves = (p && p.waves) || [];
    for (var i = 0; i < waves.length; i++) {
      var ids = waves[i].lane_ids || [];
      if (ids.indexOf(laneId) >= 0) {
        return (waves[i].kind === 'wave' && typeof waves[i].number === 'number') ? waves[i].number : (i + 1);
      }
    }
    return null;
  }

  function entryIndexOfLane(laneId) {
    var lane = laneId ? Bench.laneById(laneId) : null;
    return lane && typeof lane.entry_index === 'number' ? lane.entry_index : null;
  }

  // --- Quiet Wager toggle button ----------------------------------------------

  function wagerToggle() {
    var on = isWagerMode();
    var btn = el('button', 'pair-btn sense-wager-toggle', on ? 'Wager: on' : 'Wager: off');
    btn.type = 'button';
    btn.setAttribute('aria-pressed', String(on));
    btn.title = 'Predict outcomes before seeing results (optional, private, skippable)';
    btn.addEventListener('click', function () {
      var next = !isWagerMode();
      btn.disabled = true;
      postSettings({ wager_mode: next }).then(function () {
        btn.disabled = false;
        // Re-render open pair card and/or drawer so gating updates immediately.
        if (Bench.state.pair && Bench.pair && Bench.pair.compare) {
          Bench.pair.compare(Bench.state.pair.a || Bench.state.selection, Bench.state.pair.b || Bench.state.pair);
        }
        if (Bench.state.selection && Bench.drawer && Bench.drawer.select) {
          Bench.drawer.select(Bench.state.selection);
        }
      }, function () {
        btn.disabled = false;
      });
    });
    return btn;
  }

  // --- 1-click Wager card & outcome strip -------------------------------------

  function renderOutcomeStrip(record) {
    var cls = 'sense-outcome ' + (record.skipped ? 'skipped' : (record.correct ? 'correct' : 'missed'));
    var box = el('div', cls);
    var cal = calibrationText(Bench.state.sense);
    if (record.skipped) {
      box.textContent = 'Skipped ("Just show me") · calibration unchanged (' + cal + ')';
    } else if (record.correct) {
      box.textContent = 'Correct · predicted "' + record.choice + '" · calibration ' + cal;
    } else {
      box.textContent = 'Missed · predicted "' + record.choice + '", observed "' +
        (record.expected || '—') + '" · calibration ' + cal;
    }
    return box;
  }

  function buildGate(spec, contentNode) {
    var wrap = el('div', 'sense-gate');
    var existing = findRecordedWager(spec.id);
    if (existing) {
      wrap.appendChild(renderOutcomeStrip(existing));
      contentNode.hidden = false;
      wrap.appendChild(contentNode);
      return wrap;
    }

    contentNode.hidden = true;
    var card = el('div', 'sense-wager-card');
    var head = el('div', 'sense-wager-head');
    head.appendChild(el('span', 'sense-wager-tag', 'Wager · ' + spec.mechanism));
    head.appendChild(el('span', 'sense-wager-cal', 'cal ' + calibrationText(Bench.state.sense)));
    card.appendChild(head);

    card.appendChild(el('p', 'sense-wager-prompt', spec.prompt));

    var choicesRow = el('div', 'sense-wager-choices');
    var settled = false;

    function finish(choice, skipped) {
      if (settled) return;
      settled = true;
      var payload = {
        id: spec.id,
        mechanism: spec.mechanism,
        lane_a: spec.lane_a || null,
        lane_b: spec.lane_b || null,
        wave: spec.wave !== undefined ? spec.wave : waveOfLane(spec.lane_b || spec.lane_a),
        entry_index: spec.entry_index !== undefined ? spec.entry_index : entryIndexOfLane(spec.lane_b || spec.lane_a),
        kind: spec.kind || 'contrast',
        prompt: spec.prompt,
        choice: skipped ? null : choice,
        expected: spec.expected,
        correct: skipped ? null : (choice === spec.expected),
        skipped: !!skipped
      };
      // Reveal immediately so steering/inspection is never blocked by network latency.
      contentNode.hidden = false;
      card.textContent = '';
      card.className = 'sense-outcome ' + (skipped ? 'skipped' : (payload.correct ? 'correct' : 'missed'));
      card.textContent = skipped
        ? 'Skipped ("Just show me") · revealing…'
        : (payload.correct
          ? 'Correct · predicted "' + choice + '"'
          : 'Missed · predicted "' + choice + '", observed "' + spec.expected + '"');

      postWager(payload).then(function (updated) {
        var rec = (updated && updated.recorded) || payload;
        var strip = renderOutcomeStrip(rec);
        if (card.parentNode) card.parentNode.replaceChild(strip, card);
      }, function () {
        // Keep revealed even if POST failed.
      });
    }

    spec.choices.forEach(function (opt) {
      var btn = el('button', 'sense-choice-btn', opt);
      btn.type = 'button';
      btn.addEventListener('click', function () { finish(opt, false); });
      choicesRow.appendChild(btn);
    });

    var skipBtn = el('button', 'sense-skip-btn', 'Just show me');
    skipBtn.type = 'button';
    skipBtn.title = 'Reveal immediately without scoring calibration';
    skipBtn.addEventListener('click', function () { finish(null, true); });
    choicesRow.appendChild(skipBtn);

    card.appendChild(choicesRow);
    wrap.appendChild(card);
    wrap.appendChild(contentNode);
    return wrap;
  }

  // --- Deterministic Wager generators for Probes, Sweeps, Contrasts -----------

  function probeWagerSpec(probe, ctx) {
    if (!probe || !probe.probe_id) return null;
    ctx = ctx || {};
    var mech = probe.stage || probe.probe_id;
    var pr = probe.predicate_result;
    var id = ('probe:' + probe.probe_id + ':' + (ctx.lane_a || '-') + ':' + (ctx.lane_b || '-')).slice(0, 120);

    if (pr && (pr.status === 'pass' || pr.status === 'fail') && pr.rule) {
      return {
        id: id,
        mechanism: mech,
        kind: 'probe',
        lane_a: ctx.lane_a || null,
        lane_b: ctx.lane_b || null,
        prompt: 'Does ' + probe.probe_id + ' satisfy "' + pr.rule + '"?',
        choices: ['Pass', 'Fail', 'Incomplete / mixed'],
        expected: pr.status === 'pass' ? 'Pass' : 'Fail'
      };
    }

    if (typeof probe.mean_delta === 'number' && isFinite(probe.mean_delta)) {
      var expected = probe.mean_delta > 1e-6 ? 'Increases (+)'
        : probe.mean_delta < -1e-6 ? 'Decreases (−)' : 'No change (≈0)';
      return {
        id: id,
        mechanism: mech,
        kind: 'probe',
        lane_a: ctx.lane_a || null,
        lane_b: ctx.lane_b || null,
        prompt: 'How does ' + (probe.intervention || 'the intervention') + ' shift ' + probe.probe_id + ' vs control?',
        choices: ['Increases (+)', 'Decreases (−)', 'No change (≈0)'],
        expected: expected
      };
    }
    return null;
  }

  function wrapProbe(probe, bodyNode, ctx) {
    if (!isWagerMode()) return bodyNode;
    var spec = probeWagerSpec(probe, ctx);
    if (!spec) return bodyNode;
    return buildGate(spec, bodyNode);
  }

  function sweepWagerSpec(sweep, ctx) {
    if (!sweep || !sweep.points || sweep.points.length < 2) return null;
    ctx = ctx || {};
    var vals = [];
    sweep.points.forEach(function (pt) {
      if (typeof pt.mean_delta === 'number' && isFinite(pt.mean_delta)) {
        vals.push(pt.mean_delta);
      } else if (pt.conditions && pt.conditions.length) {
        var last = pt.conditions[pt.conditions.length - 1];
        if (typeof last.mean_value === 'number' && isFinite(last.mean_value)) vals.push(last.mean_value);
      }
    });
    if (vals.length < 2) return null;

    var minV = Math.min.apply(null, vals), maxV = Math.max.apply(null, vals);
    var inc = true, dec = true;
    for (var i = 1; i < vals.length; i++) {
      if (vals[i] < vals[i - 1] - 1e-6) inc = false;
      if (vals[i] > vals[i - 1] + 1e-6) dec = false;
    }
    var expected;
    if (maxV - minV <= 1e-6) expected = 'Flat / invariant';
    else if (inc) expected = 'Increases with ' + sweep.axis;
    else if (dec) expected = 'Decreases with ' + sweep.axis;
    else expected = 'Non-monotone / peaks inside';

    return {
      id: ('sweep:' + sweep.axis + ':' + sweep.probe_id + ':' + (ctx.lane_b || '-')).slice(0, 120),
      mechanism: sweep.axis,
      kind: 'sweep',
      lane_a: null,
      lane_b: ctx.lane_b || null,
      prompt: 'Across ' + sweep.axis + ', how does ' + sweep.probe_id + ' move?',
      choices: [
        'Increases with ' + sweep.axis,
        'Decreases with ' + sweep.axis,
        'Non-monotone / peaks inside',
        'Flat / invariant'
      ],
      expected: expected
    };
  }

  function wrapSweep(sweep, contentNode, ctx) {
    if (!isWagerMode()) return contentNode;
    var spec = sweepWagerSpec(sweep, ctx);
    if (!spec) return contentNode;
    return buildGate(spec, contentNode);
  }

  function pairContrastWagerSpec(p) {
    if (!p || !p.a || !p.b || p.status !== 'ok') return null;
    var mech = null;
    if (p.axis_diff && p.axis_diff.differing && p.axis_diff.differing.length) {
      mech = p.axis_diff.differing[0].axis;
    } else if (p.lanes && p.lanes.b && p.lanes.b.family) {
      mech = p.lanes.b.family;
    } else {
      mech = 'contrast';
    }
    var id = ('contrast:' + p.a + ':' + p.b).slice(0, 120);

    // Priority 1: Which slice moves most? (when >= 2 shared slices exist with movers)
    if (p.paired && p.paired.status === 'ok' && p.paired.top_movers) {
      var allMovers = [].concat(p.paired.top_movers.gains || [], p.paired.top_movers.losses || []);
      var seen = {};
      var uniq = [];
      allMovers.forEach(function (m) {
        if (!m || !m.name || seen[m.name]) return;
        seen[m.name] = true;
        uniq.push({ name: m.name, mag: Math.abs(m.delta !== undefined ? m.delta : (m.gain || 0)) });
      });
      uniq.sort(function (x, y) { return y.mag - x.mag || (x.name < y.name ? -1 : 1); });
      if (uniq.length >= 2 && uniq[0].mag > 1e-9) {
        var top = uniq.slice(0, 4);
        var expectedName = top[0].name;
        // Sort alphabetically so option order never leaks the answer.
        var choices = top.map(function (t) { return t.name; }).sort();
        return {
          id: id,
          mechanism: mech,
          kind: 'contrast',
          lane_a: p.a,
          lane_b: p.b,
          prompt: 'Which slice moves most between ' + p.a + ' and ' + p.b + '?',
          choices: choices,
          expected: expectedName
        };
      }
    }

    // Priority 2: Broad gain vs single-slice / twin / regression
    if (p.score && p.score.status === 'ok') {
      var isTwin = !!p.behavioral_twin || !!p.baseline_twin;
      var flips = (p.paired && p.paired.stability && p.paired.stability.flips && p.paired.stability.flips.length > 0) ||
        !!(p.single_slice_alarm && p.single_slice_alarm.kills_gain);
      var expectedLabel;
      if (isTwin || p.score.outcome === 'tie') expectedLabel = 'Twin / tie';
      else if (p.score.outcome === 'loss') expectedLabel = 'Regression';
      else if (flips) expectedLabel = 'Single-slice / fragile gain';
      else expectedLabel = 'Broad gain';
      return {
        id: id,
        mechanism: mech,
        kind: 'contrast',
        lane_a: p.a,
        lane_b: p.b,
        prompt: 'What kind of change is ' + p.a + ' → ' + p.b + '?',
        choices: ['Broad gain', 'Single-slice / fragile gain', 'Twin / tie', 'Regression'],
        expected: expectedLabel
      };
    }

    return null;
  }

  function wrapPairContrast(p, revealNode) {
    if (!isWagerMode()) return revealNode;
    var spec = pairContrastWagerSpec(p);
    if (!spec) return revealNode;
    return buildGate(spec, revealNode);
  }

  // --- Deep Dive ↗ command bar & Pair Footer ----------------------------------

  function buildDeepDiveBox(cmd, labelText) {
    var box = el('div', 'sense-dd-box');
    var top = el('div', 'sense-dd-row');
    top.appendChild(el('span', 'sense-dd-label', labelText || 'Deep Dive command (/bench-learn over frozen export)'));
    var copyBtn = el('button', 'pair-btn', 'Copy');
    copyBtn.type = 'button';
    var status = el('span', 'sense-dd-status', '');
    copyBtn.addEventListener('click', function () {
      copyText(cmd, function (ok) { status.textContent = ok ? 'Copied' : 'Select & copy below'; });
    });
    top.appendChild(copyBtn);
    top.appendChild(status);
    box.appendChild(top);

    var input = document.createElement('input');
    input.type = 'text';
    input.readOnly = true;
    input.className = 'sense-dd-input';
    input.value = cmd;
    input.setAttribute('aria-label', 'Deep Dive command');
    input.addEventListener('focus', function () { input.select(); });
    box.appendChild(input);
    return { box: box, status: status };
  }

  function pairFooter(p) {
    var slug = currentSlug();
    if (!slug || !p) return null;
    var foot = el('footer', 'sense-pair-foot');
    var bar = el('div', 'sense-pair-foot-row');
    var cmd = buildDeepDiveCommand(slug, { a: p.a || null, b: p.b || null, withSense: true });

    var btn = el('button', 'pair-btn sense-dd-btn', 'Deep Dive ↗');
    btn.type = 'button';
    btn.title = 'Copy /bench-learn command for this pair over a frozen bench export';
    bar.appendChild(btn);
    bar.appendChild(el('span', 'drawer-faint', 'frozen export → /bench-learn (read-only)'));
    foot.appendChild(bar);

    var cmdWrap = el('div', 'sense-dd-holder');
    cmdWrap.hidden = true;
    var built = buildDeepDiveBox(cmd, 'Pair Deep Dive (' + (p.a || 'root') + ' → ' + p.b + ')');
    cmdWrap.appendChild(built.box);
    foot.appendChild(cmdWrap);

    btn.addEventListener('click', function () {
      cmdWrap.hidden = false;
      copyText(cmd, function (ok) {
        built.status.textContent = ok ? 'Copied' : 'Ready to copy';
      });
    });

    return foot;
  }

  // --- Private Mechanism Map rail (mounted beside #axis-sheet) ----------------

  function renderPips(level, needsRecheck) {
    var wrap = el('span', 'sense-pips');
    var tip = LEVEL_LABELS[Math.max(0, Math.min(5, level || 0))];
    if (needsRecheck) tip += ' · missed a newer-wave wager (re-check flagged)';
    wrap.title = tip;

    for (var i = 1; i <= 5; i++) {
      var cls = 'sense-pip';
      if (i <= level) {
        cls += ' filled';
        if (needsRecheck && i === level) cls += ' softened';
      } else if (needsRecheck && i === level + 1) {
        cls += ' regressed';
      }
      wrap.appendChild(el('span', cls));
    }
    wrap.appendChild(el('span', 'sense-lvl', (level || 0) + '/5'));
    return wrap;
  }

  function renderRail(container) {
    if (!container) return;
    container.textContent = '';

    var s = Bench.state.sense;
    var slug = currentSlug();

    var head = el('div', 'sense-rail-head');
    head.appendChild(el('span', 'sense-rail-title', 'Mechanism Map'));
    head.appendChild(el('span', 'sense-private-badge', 'private'));
    if (s) {
      var cal = el('span', 'sense-cal-badge', calibrationText(s));
      cal.title = 'Private wager calibration (' + s.calibration.correct + ' correct of ' +
        s.calibration.total + ' scored; ' + (s.calibration.skipped || 0) + ' skipped)';
      head.appendChild(cal);
    }
    head.appendChild(wagerToggle());
    container.appendChild(head);

    if (!slug) {
      container.appendChild(el('p', 'drawer-faint sense-empty', 'No slab loaded.'));
      return;
    }
    if (!s || loadedSlug !== slug) {
      container.appendChild(el('p', 'drawer-faint sense-empty', 'Loading Mechanism Map…'));
      fetchSense(slug, true);
      return;
    }

    var items = s.discovered || [];
    if (!items.length) {
      container.appendChild(el('p', 'drawer-faint sense-empty',
        'No recurring axes or probes discovered yet. Log --meta axis.<dim>=<val> or --probe to populate.'));
      return;
    }

    var list = el('div', 'sense-list');
    items.forEach(function (item) {
      var row = el('div', 'sense-item' + (item.needs_recheck ? ' needs-recheck' : ''));

      var top = el('div', 'sense-item-top');
      top.appendChild(el('span', 'sense-item-name', item.label || item.key));
      top.appendChild(el('span', 'sense-item-src', item.source || 'axis'));
      if (item.needs_recheck) {
        var rc = el('span', 'sense-recheck-badge', 're-check');
        rc.title = 'Missed a prediction on a newer wave; worth re-checking against recent results';
        top.appendChild(rc);
      }
      row.appendChild(top);

      var mid = el('div', 'sense-item-mid');
      mid.appendChild(renderPips(item.level || 0, !!item.needs_recheck));

      var actions = el('span', 'sense-item-actions');
      var ddBtn = el('button', 'pair-btn sense-dd-btn', 'Deep Dive ↗');
      ddBtn.type = 'button';
      ddBtn.title = 'Copy /bench-learn command for ' + item.key;
      ddBtn.addEventListener('click', function () {
        var cmd = item.deep_dive || buildDeepDiveCommand(slug, { mechanism: item.key, withSense: true });
        activeDeepDiveCmd = { key: item.key, cmd: cmd, copied: false };
        copyText(cmd, function (ok) {
          if (activeDeepDiveCmd && activeDeepDiveCmd.cmd === cmd) {
            activeDeepDiveCmd.copied = ok;
          }
          renderRail(container);
        });
      });
      actions.appendChild(ddBtn);

      var noteBtn = el('button', 'pair-btn sense-note-btn', item.note ? 'note ✎' : '+ note');
      noteBtn.type = 'button';
      noteBtn.title = 'Edit private note for ' + item.key;
      noteBtn.addEventListener('click', function () {
        openNoteKey = openNoteKey === item.key ? null : item.key;
        renderRail(container);
      });
      actions.appendChild(noteBtn);
      mid.appendChild(actions);
      row.appendChild(mid);

      if (item.distinct_values && item.distinct_values.length) {
        var valsText = item.distinct_values.slice(0, 4).join(', ') +
          (item.distinct_values.length > 4 ? ' +' + (item.distinct_values.length - 4) : '') +
          (item.lane_count ? ' · ' + item.lane_count + ' lane' + (item.lane_count === 1 ? '' : 's') : '');
        row.appendChild(el('div', 'sense-item-meta', valsText));
      }

      if (item.note && openNoteKey !== item.key) {
        row.appendChild(el('div', 'sense-item-note', item.note));
      }

      if (openNoteKey === item.key) {
        var form = el('div', 'sense-note-form');
        var inp = document.createElement('input');
        inp.type = 'text';
        inp.className = 'sense-note-input';
        inp.placeholder = 'Note on how this works…';
        inp.value = item.note || '';
        var saveBtn = el('button', 'pair-btn', 'Save');
        saveBtn.type = 'button';
        var doSave = function () {
          saveBtn.disabled = true;
          postSettings({ mechanism: item.key, note: inp.value }).then(function () {
            openNoteKey = null;
            renderRail(container);
          }, function () { saveBtn.disabled = false; });
        };
        saveBtn.addEventListener('click', doSave);
        inp.addEventListener('keydown', function (ev) {
          if (ev.key === 'Enter') { ev.preventDefault(); doSave(); }
          else if (ev.key === 'Escape') { openNoteKey = null; renderRail(container); }
        });
        form.appendChild(inp);
        form.appendChild(saveBtn);
        row.appendChild(form);
      }

      list.appendChild(row);
    });
    container.appendChild(list);

    if (activeDeepDiveCmd) {
      var ddBuilt = buildDeepDiveBox(activeDeepDiveCmd.cmd, 'Deep Dive · ' + activeDeepDiveCmd.key);
      ddBuilt.status.textContent = activeDeepDiveCmd.copied ? 'Copied' : 'Ready to copy';
      container.appendChild(ddBuilt.box);
    }
  }

  // --- Lifecycle wiring -------------------------------------------------------

  Bench.on('slab:loaded', function (projection) {
    var slug = projection && projection.slab && projection.slab.slug;
    activeDeepDiveCmd = null;
    openNoteKey = null;
    if (slug) fetchSense(slug, true);
  });

  Bench.on('slab:rendered', function () {
    updateMastheadBadge();
  });

  Bench.on('state:axisSheetOpen', function (change) {
    if (change.value) {
      var slug = currentSlug();
      if (slug) fetchSense(slug, true);
    }
  });

  function isPendingProbeWager(probe, ctx) {
    if (!isWagerMode()) return false;
    var spec = probeWagerSpec(probe, ctx);
    if (!spec) return false;
    return !findRecordedWager(spec.id);
  }

  Bench.sense = {
    fetch: fetchSense,
    isWagerMode: isWagerMode,
    isPendingProbeWager: isPendingProbeWager,
    wagerToggle: wagerToggle,
    wrapProbe: wrapProbe,
    wrapSweep: wrapSweep,
    wrapPairContrast: wrapPairContrast,
    pairFooter: pairFooter,
    renderRail: renderRail,
    buildDeepDiveCommand: buildDeepDiveCommand,
    updateMastheadBadge: updateMastheadBadge
  };
})();
