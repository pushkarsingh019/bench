/* machine.js — ticket 15: Notional Machine pipeline & Structure-Mapping analogies.

   Contrast Ladder "Fade Up" rung at the bottom of the Detail Drawer and Pair
   Comparison (after aggregate, slices, and probes — right above the unified
   --src diff):
   - Renders the compact <=5-box horizontal pipeline ([box 1] -> [box 2] -> ...).
   - Highlights ONLY stage boxes in `changed_stage_ids` (bound axes intersecting
     the pair's differing axes, or stage label/formal_note changed between A & B).
   - Renders unverified / unanchored stages visibly hollow (`◯`), never letting
     them masquerade as verified code links.
   - Renders `analogy` in distinct agent-voice styling ONLY when `analogy_visible`
     is true and both `maps` and `breaks_at` are non-empty strings.
   - Clicking any verified anchored stage scrolls/jumps straight to the matching
     file/line/token inside the unified `--src` diff (and falls back to an
     inline verified snapshot excerpt if the anchored lines were unchanged).

   All agent/source text goes in through textContent, never innerHTML. */
(function () {
  'use strict';
  var Bench = window.Bench;
  var el = Bench.el;
  var enc = encodeURIComponent;

  var ANCHOR_REASON = {
    file_not_found: 'file not in --src',
    lines_out_of_range: 'line range out of bounds',
    token_not_found: 'token not found in range',
    missing_file: 'missing file name',
    no_src: 'no --src snapshot'
  };

  function basename(path) {
    if (!path) return '';
    var parts = String(path).split('/');
    return parts[parts.length - 1];
  }

  function fileMatches(spanFile, anchor) {
    if (!spanFile || !anchor) return false;
    var resolved = anchor.resolved_file || '';
    var declared = anchor.file || '';
    if (resolved && spanFile === resolved) return true;
    if (declared && spanFile === declared) return true;
    var sb = basename(spanFile);
    if (resolved && sb === basename(resolved)) return true;
    if (declared && sb === basename(declared)) return true;
    return false;
  }

  function anchorRangeText(anchor) {
    if (!anchor) return '';
    var name = anchor.resolved_file || anchor.file || '';
    var ls = anchor.line_start;
    var le = anchor.line_end;
    if (ls !== null && ls !== undefined && le !== null && le !== undefined) {
      return name + ':' + ls + (le !== ls ? '–' + le : '');
    }
    if (ls !== null && ls !== undefined) return name + ':' + ls;
    if (anchor.matched_line) return name + ':' + anchor.matched_line;
    return name;
  }

  function clearDiffHighlights(container) {
    if (!container) return;
    Array.prototype.forEach.call(container.querySelectorAll('.drawer-diff .dl.anchor-hit, .drawer-diff .dl.anchor-hit-token'), function (node) {
      node.classList.remove('anchor-hit', 'anchor-hit-token');
    });
  }

  function highlightInDiff(container, anchor) {
    if (!container || !anchor) return { count: 0, target: null };
    var pre = container.querySelector('.drawer-diff');
    if (!pre) return { count: 0, target: null };

    clearDiffHighlights(container);
    var spans = Array.prototype.slice.call(pre.querySelectorAll('.dl'));
    var ls = anchor.line_start;
    var le = anchor.line_end;
    var hasRange = ls !== null && ls !== undefined;
    var rangeEnd = (le !== null && le !== undefined) ? le : ls;
    var token = anchor.token || '';

    var inRange = [];
    var tokenInRange = [];
    var tokenInFile = [];
    var fileHeader = null;

    spans.forEach(function (sp) {
      var f = sp.dataset.file || '';
      if (!fileMatches(f, anchor)) return;
      if (sp.classList.contains('file') && !fileHeader) {
        fileHeader = sp;
        return;
      }
      if (sp.classList.contains('hunk')) return;
      var newL = sp.dataset.newLine ? Number(sp.dataset.newLine) : null;
      var oldL = sp.dataset.oldLine ? Number(sp.dataset.oldLine) : null;
      var text = sp.textContent || '';
      var hasTok = token ? text.indexOf(token) >= 0 : false;

      if (hasTok) tokenInFile.push(sp);
      if (hasRange) {
        var hitNew = newL !== null && newL >= ls && newL <= rangeEnd;
        var hitOld = oldL !== null && oldL >= ls && oldL <= rangeEnd;
        if (hitNew || hitOld) {
          inRange.push(sp);
          if (hasTok) tokenInRange.push(sp);
        }
      }
    });

    var hits = inRange.length ? inRange : tokenInFile;
    if (!hits.length) {
      if (fileHeader) {
        fileHeader.classList.add('anchor-hit');
        return { count: 0, target: fileHeader, fileOnly: true };
      }
      return { count: 0, target: null };
    }

    hits.forEach(function (sp) { sp.classList.add('anchor-hit'); });
    var tokHits = tokenInRange.length ? tokenInRange : (token ? hits.filter(function (sp) { return (sp.textContent || '').indexOf(token) >= 0; }) : []);
    tokHits.forEach(function (sp) { sp.classList.add('anchor-hit-token'); });
    var focus = tokHits[0] || hits[0];
    return { count: hits.length, target: focus, fileOnly: false };
  }

  function fetchSourceExcerpt(slug, laneId, anchor, jumpBox) {
    var file = anchor.resolved_file || anchor.file;
    if (!slug || !laneId || !file) return;
    var url = '/api/ui/slabs/' + enc(slug) + '/artifact/' + enc(laneId) + '/src/' +
      file.split('/').map(enc).join('/');
    jumpBox.textContent = '';
    jumpBox.hidden = false;
    jumpBox.appendChild(el('p', 'drawer-faint nm-jump-status', 'Loading verified snapshot ' + anchorRangeText(anchor) + '…'));

    fetch(url).then(function (resp) {
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      return resp.text();
    }).then(function (text) {
      var lines = text.replace(/\r\n/g, '\n').split('\n');
      var start = anchor.line_start || (anchor.matched_line ? Math.max(1, anchor.matched_line - 2) : 1);
      var end = anchor.line_end || (anchor.matched_line ? Math.min(lines.length, anchor.matched_line + 4) : Math.min(lines.length, start + 12));
      start = Math.max(1, Math.min(start, lines.length));
      end = Math.max(start, Math.min(end, lines.length));
      var token = anchor.token || '';

      jumpBox.textContent = '';
      var head = el('div', 'nm-excerpt-head');
      head.appendChild(el('span', 'nm-excerpt-title', 'Verified snapshot: ' + file + ':' + start + '–' + end +
        ' (unchanged in diff)'));
      var close = el('button', 'pair-btn nm-excerpt-close', '×');
      close.type = 'button';
      close.title = 'Hide snippet';
      close.addEventListener('click', function () { jumpBox.hidden = true; jumpBox.textContent = ''; });
      head.appendChild(close);
      jumpBox.appendChild(head);

      var pre = el('pre', 'drawer-diff nm-excerpt-pre');
      for (var ln = start; ln <= end; ln++) {
        var rawLine = lines[ln - 1] !== undefined ? lines[ln - 1] : '';
        var isTok = token && rawLine.indexOf(token) >= 0;
        var row = el('span', 'dl anchor-hit' + (isTok ? ' anchor-hit-token' : ''),
          String(ln).padStart(4, ' ') + ' │ ' + rawLine + '\n');
        pre.appendChild(row);
      }
      jumpBox.appendChild(pre);
    }).catch(function () {
      jumpBox.textContent = '';
      jumpBox.appendChild(el('p', 'drawer-faint nm-jump-status',
        'Verified anchor ' + anchorRangeText(anchor) + ' is outside the changed diff hunks.'));
    });
  }

  function jumpToAnchor(container, stage, opts, jumpBox) {
    if (!stage || stage.anchor_verified !== true || !stage.src_anchor) return;
    var anchor = stage.src_anchor;
    var run = function () {
      var res = highlightInDiff(container, anchor);
      if (res.target && res.count > 0) {
        if (typeof res.target.scrollIntoView === 'function') {
          res.target.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
        if (jumpBox) {
          jumpBox.hidden = false;
          jumpBox.textContent = '';
          jumpBox.appendChild(el('p', 'drawer-note nm-jump-status',
            'Jumped to ' + anchorRangeText(anchor) + ' in --src diff (' + res.count + ' line' + (res.count === 1 ? '' : 's') + ' highlighted).'));
        }
      } else {
        if (res.target && typeof res.target.scrollIntoView === 'function') {
          res.target.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
        if (jumpBox) {
          fetchSourceExcerpt(opts.slug, opts.sourceLaneId, anchor, jumpBox);
        }
      }
    };

    if (opts && opts.diffPromise && container && !container.querySelector('.drawer-diff')) {
      opts.diffPromise.then(run, run);
    } else {
      run();
    }
  }

  function renderStageCard(stage, opts, jumpBox) {
    var changed = !!stage.changed;
    var verified = stage.anchor_verified === true;
    var hasAnchor = !!stage.src_anchor;
    var failed = stage.anchor_verified === false;
    var hollow = hasAnchor && !verified;

    var cls = 'nm-stage';
    if (changed) cls += ' nm-changed';
    if (verified) cls += ' nm-anchored';
    if (hollow) cls += ' nm-hollow';
    if (failed) cls += ' nm-unverified';

    var card = el('div', cls);
    card.dataset.stageId = stage.id;
    card.setAttribute('role', 'listitem');

    if (verified) {
      card.tabIndex = 0;
      card.title = 'Click to jump to ' + anchorRangeText(stage.src_anchor) +
        (stage.src_anchor.token ? ' (' + stage.src_anchor.token + ')' : '') + ' in --src diff';
      card.addEventListener('click', function (ev) {
        if (ev.target && ev.target.closest && ev.target.closest('button')) return;
        jumpToAnchor(opts.container, stage, opts, jumpBox);
      });
      card.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          jumpToAnchor(opts.container, stage, opts, jumpBox);
        }
      });
    }

    // Header: label + changed badge
    var head = el('div', 'nm-stage-head');
    head.appendChild(el('span', 'nm-stage-label', stage.label));
    if (changed) {
      var badge = el('span', 'nm-changed-badge', 'changed');
      if (stage.changed_axes && stage.changed_axes.length) {
        badge.title = 'Differing bound axes: ' + stage.changed_axes.join(', ');
      }
      head.appendChild(badge);
    }
    card.appendChild(head);

    // Compact I/O flow
    var ins = stage.inputs || [];
    var outs = stage.outputs || [];
    if (ins.length || outs.length) {
      var ioText = (ins.length ? ins.join(', ') : '·') + ' → ' + (outs.length ? outs.join(', ') : '·');
      card.appendChild(el('div', 'nm-io', ioText));
    }

    // Bound design axes
    var axesList = stage.axes || [];
    if (axesList.length) {
      var diffSet = {};
      (stage.changed_axes || []).forEach(function (ax) { diffSet[ax] = true; });
      var axRow = el('div', 'nm-axes');
      axesList.forEach(function (ax) {
        var isDiff = !!diffSet[ax];
        axRow.appendChild(el('span', 'nm-axis' + (isDiff ? ' nm-axis-diff' : ''), (isDiff ? 'Δ ' : '') + ax));
      });
      card.appendChild(axRow);
    }

    // Anchor verification slot
    if (hasAnchor) {
      var anchorRow = el('div', 'nm-anchor-row');
      if (verified) {
        var btn = el('button', 'nm-anchor-btn verified', '● ' + anchorRangeText(stage.src_anchor) + ' ↗');
        btn.type = 'button';
        btn.title = 'Verified in --src snapshot; click to jump to diff';
        btn.addEventListener('click', function () {
          jumpToAnchor(opts.container, stage, opts, jumpBox);
        });
        anchorRow.appendChild(btn);
      } else {
        var reason = ANCHOR_REASON[stage.anchor_status] || stage.anchor_status || 'unverified';
        var pill = el('span', 'nm-anchor-badge hollow' + (failed ? ' failed' : ''),
          '◯ ' + (stage.src_anchor.file || 'anchor') + ' · ' + reason);
        pill.title = 'Not verified against --src (' + reason + ')';
        anchorRow.appendChild(pill);
      }
      card.appendChild(anchorRow);
    }

    // Formal operational note (data face)
    if (stage.formal_note) {
      card.appendChild(el('div', 'nm-formal', stage.formal_note));
    }

    // Structure-Mapping analogy slot (agent voice) — rendered ONLY when BOTH maps & breaks_at exist
    var an = stage.analogy;
    if (stage.analogy_visible === true && an && an.label && an.maps && an.breaks_at) {
      var slot = el('div', 'nm-analogy agent-voice');
      slot.appendChild(el('div', 'nm-analogy-head', 'analogy · ' + an.label));
      var mapsLine = el('div', 'nm-analogy-line');
      mapsLine.appendChild(el('span', 'nm-analogy-k', 'maps: '));
      mapsLine.appendChild(document.createTextNode(an.maps));
      slot.appendChild(mapsLine);
      var breaksLine = el('div', 'nm-analogy-line breaks');
      breaksLine.appendChild(el('span', 'nm-analogy-k', 'breaks at: '));
      breaksLine.appendChild(document.createTextNode(an.breaks_at));
      slot.appendChild(breaksLine);
      card.appendChild(slot);
    }

    return card;
  }

  function renderDiagram(machine, opts) {
    var stages = (machine && machine.stages) || [];
    if (!stages.length) return null;

    var wrap = el('div', 'nm-wrap');
    var metaParts = [stages.length + ' stage' + (stages.length === 1 ? '' : 's')];
    var changedIds = machine.changed_stage_ids || [];
    if (changedIds.length) {
      metaParts.push(changedIds.length + ' changed');
    } else if (opts.isPair && machine.differing_axes && machine.differing_axes.length) {
      metaParts.push('0 stages bound to differing axes');
    }
    if (machine.unverified_count > 0) {
      metaParts.push(machine.unverified_count + ' unverified ◯');
    }
    if (machine.suppressed_analogies > 0) {
      metaParts.push(machine.suppressed_analogies + ' analogy suppressed (missing breaks_at/maps)');
    }
    if (machine.source_side === 'a' && machine.source_lane) {
      metaParts.push('from ' + machine.source_lane);
    }

    var meta = el('div', 'nm-meta', metaParts.join(' · '));
    wrap.appendChild(meta);

    var pipe = el('div', 'nm-pipeline');
    pipe.setAttribute('role', 'list');

    var jumpBox = el('div', 'nm-jump-box');
    jumpBox.hidden = true;

    stages.forEach(function (st, idx) {
      if (idx > 0) {
        var arrow = el('span', 'nm-arrow', '→');
        arrow.setAttribute('aria-hidden', 'true');
        pipe.appendChild(arrow);
      }
      pipe.appendChild(renderStageCard(st, opts, jumpBox));
    });

    wrap.appendChild(pipe);
    wrap.appendChild(jumpBox);
    return wrap;
  }

  function drawerSection(lane, projection) {
    var slug = projection && projection.slab && projection.slab.slug;
    var hasOwn = !!(lane && lane.machine && lane.machine.stages && lane.machine.stages.length);
    var hasParent = !!(lane && lane.parents && lane.parents.length);
    if (!hasOwn && !hasParent) return null;

    var s = el('section', 'drawer-section nm-section');
    s.appendChild(el('h3', 'drawer-h', 'Notional Machine · Fade Up'));
    var box = el('div', 'nm-box');
    s.appendChild(box);
    if (!hasOwn) s.hidden = true;

    function fill(machinePayload, diffPromise) {
      box.textContent = '';
      if (!machinePayload || !machinePayload.stages || !machinePayload.stages.length) {
        s.hidden = true;
        return;
      }
      s.hidden = false;
      var root = document.getElementById('drawer');
      var diag = renderDiagram(machinePayload, {
        container: root,
        slug: slug,
        sourceLaneId: machinePayload.source_lane || lane.id,
        isPair: hasParent,
        diffPromise: diffPromise
      });
      if (diag) box.appendChild(diag);
    }

    if (hasOwn) {
      fill(lane.machine, null);
    }

    if (hasParent && slug && Bench.pair && Bench.pair.fetch) {
      var p = Bench.pair.fetch(slug, null, lane.id);
      p.then(function (payload) {
        if (payload && payload.machine) {
          fill(payload.machine, p);
        }
      }, function () {
        // Keep own machine if already rendered.
      });
    }

    return s;
  }

  function pairSection(payload) {
    if (!payload || !payload.machine || !payload.machine.stages || !payload.machine.stages.length) {
      return null;
    }
    var slug = Bench.state.projection && Bench.state.projection.slab && Bench.state.projection.slab.slug;
    var s = el('section', 'pair-section nm-section');
    s.appendChild(el('h4', 'pair-h', 'Notional Machine · Fade Up'));
    var root = document.getElementById('pair-card');
    var diag = renderDiagram(payload.machine, {
      container: root,
      slug: slug,
      sourceLaneId: payload.machine.source_lane || payload.b,
      isPair: true,
      diffPromise: null
    });
    if (diag) s.appendChild(diag);
    return s;
  }

  Bench.machine = {
    drawerSection: drawerSection,
    pairSection: pairSection,
    renderDiagram: renderDiagram,
    jumpToAnchor: jumpToAnchor
  };
})();
