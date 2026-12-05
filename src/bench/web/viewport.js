/* viewport.js — Desk-style bounded spatial canvas + minimal corner HUD.

   Pans and zooms #surface inside #viewport without ever reflowing lanes or
   stealing focus on live updates. Also manages the day/night skin toggle and
   the Tools popover tucked off the main canvas. */
(function () {
  'use strict';
  var Bench = window.Bench;

  var HOME = { x: 24, y: 60, scale: 1 };
  var MIN_SCALE = 0.22;
  var MAX_SCALE = 2.5;
  var CLICK_SLOP = 4;

  var view = { x: HOME.x, y: HOME.y, scale: HOME.scale };
  var placedSlug = null;
  var pan = null;

  function $(id) { return document.getElementById(id); }

  function slabSize() {
    var slab = $('slab');
    if (!slab || slab.hidden) return { w: 0, h: 0 };
    return { w: slab.offsetWidth || 0, h: slab.offsetHeight || 0 };
  }

  function clampView(v) {
    var vp = $('viewport');
    var vw = (vp && vp.clientWidth) || window.innerWidth;
    var vh = (vp && vp.clientHeight) || window.innerHeight;
    var size = slabSize();
    var s = Math.max(MIN_SCALE, Math.min(MAX_SCALE, v.scale));
    if (!size.w || !size.h) return { x: v.x, y: v.y, scale: s };
    var sw = size.w * s;
    var sh = size.h * s;
    var marginX = 96;
    var marginY = 96;
    var minX = Math.min(marginX - sw, vw - marginX);
    var maxX = Math.max(vw - marginX, marginX);
    var minY = Math.min(marginY - sh, vh - marginY);
    var maxY = Math.max(vh - marginY, marginY);
    return {
      x: Math.max(minX, Math.min(maxX, v.x)),
      y: Math.max(minY, Math.min(maxY, v.y)),
      scale: s
    };
  }

  function applyView() {
    var surface = $('surface');
    if (surface) {
      surface.style.transform = 'translate(' + view.x.toFixed(1) + 'px, ' + view.y.toFixed(1) + 'px) scale(' + view.scale.toFixed(4) + ')';
    }
    var readout = $('zoom-readout');
    if (readout) readout.textContent = Math.round(view.scale * 100) + '%';
  }

  function setView(next) {
    view = clampView(next);
    applyView();
  }

  function home() {
    var vp = $('viewport');
    var vw = (vp && vp.clientWidth) || window.innerWidth;
    var size = slabSize();
    var x = size.w && size.w + 48 < vw ? Math.round((vw - size.w) / 2) : HOME.x;
    setView({ x: x, y: HOME.y, scale: 1 });
  }

  function fit() {
    var vp = $('viewport');
    var vw = (vp && vp.clientWidth) || window.innerWidth;
    var vh = (vp && vp.clientHeight) || window.innerHeight;
    var size = slabSize();
    if (!size.w || !size.h) { home(); return; }
    var padX = 48;
    var padTop = 64;
    var padBottom = 84;
    var availW = Math.max(200, vw - padX);
    var availH = Math.max(160, vh - padTop - padBottom);
    var s = Math.min(availW / size.w, availH / size.h, 1.15);
    s = Math.max(MIN_SCALE, Math.min(MAX_SCALE, s));
    var x = Math.round((vw - size.w * s) / 2);
    var y = Math.round(padTop + Math.max(0, (availH - size.h * s) / 2));
    setView({ x: x, y: y, scale: s });
  }

  function zoomAt(clientX, clientY, factor) {
    var vp = $('viewport');
    var rect = vp ? vp.getBoundingClientRect() : { left: 0, top: 0 };
    var px = clientX - rect.left;
    var py = clientY - rect.top;
    var nextScale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, view.scale * factor));
    var ratio = nextScale / view.scale;
    setView({
      x: px - (px - view.x) * ratio,
      y: py - (py - view.y) * ratio,
      scale: nextScale
    });
  }

  // --- Skin (day / night) ---------------------------------------------------

  function currentSkin() {
    return document.documentElement.dataset.skin === 'night' ? 'night' : 'day';
  }

  function syncSkinBtn() {
    var btn = $('btn-skin');
    if (!btn) return;
    var skin = currentSkin();
    btn.textContent = skin;
    btn.setAttribute('aria-pressed', String(skin === 'night'));
  }

  function toggleSkin() {
    var next = currentSkin() === 'day' ? 'night' : 'day';
    document.documentElement.dataset.skin = next;
    try { localStorage.setItem('bench.skin', next); } catch (e) {}
    syncSkinBtn();
  }

  // --- Tools popover --------------------------------------------------------

  function toggleTools(force) {
    var panel = $('tools-panel');
    var btn = $('btn-tools');
    if (!panel || !btn) return;
    var open = force !== undefined ? !!force : panel.hidden;
    panel.hidden = !open;
    btn.setAttribute('aria-expanded', String(open));
  }

  // --- Pointer & wheel wiring -----------------------------------------------

  function isInteractiveTarget(target) {
    if (!target || !target.closest) return false;
    return !!target.closest('.lane, .wave-cell, .wave-head, button, select, input, textarea, a, label');
  }

  function wire() {
    var vp = $('viewport');
    if (vp) {
      vp.addEventListener('pointerdown', function (e) {
        if (e.button !== 0) return;
        if (Bench.state.view === 'lens') return;
        if (isInteractiveTarget(e.target)) return;
        pan = {
          id: e.pointerId,
          startX: e.clientX,
          startY: e.clientY,
          origX: view.x,
          origY: view.y,
          active: false
        };
      });

      window.addEventListener('pointermove', function (e) {
        if (!pan || e.pointerId !== pan.id) return;
        var dx = e.clientX - pan.startX;
        var dy = e.clientY - pan.startY;
        if (!pan.active) {
          if (Math.hypot(dx, dy) < CLICK_SLOP) return;
          pan.active = true;
          vp.classList.add('panning');
        }
        setView({ x: pan.origX + dx, y: pan.origY + dy, scale: view.scale });
      });

      function endPan(e) {
        if (!pan || e.pointerId !== pan.id) return;
        if (pan.active) vp.classList.remove('panning');
        pan = null;
      }
      window.addEventListener('pointerup', endPan);
      window.addEventListener('pointercancel', endPan);

      vp.addEventListener('wheel', function (e) {
        if (Bench.state.view === 'lens') return;
        e.preventDefault();
        if (e.ctrlKey || e.metaKey) {
          var factor = Math.exp(-e.deltaY * 0.006);
          zoomAt(e.clientX, e.clientY, factor);
        } else {
          setView({ x: view.x - e.deltaX, y: view.y - e.deltaY, scale: view.scale });
        }
      }, { passive: false });
    }

    var btnHome = $('btn-home');
    if (btnHome) btnHome.addEventListener('click', function () { home(); btnHome.blur(); });

    var btnFit = $('btn-fit');
    if (btnFit) btnFit.addEventListener('click', function () { fit(); btnFit.blur(); });

    var btnSkin = $('btn-skin');
    if (btnSkin) btnSkin.addEventListener('click', function () { toggleSkin(); btnSkin.blur(); });

    var btnTools = $('btn-tools');
    if (btnTools) {
      btnTools.addEventListener('click', function (e) {
        e.stopPropagation();
        toggleTools();
        btnTools.blur();
      });
    }

    var btnTiers = $('btn-tiers');
    if (btnTiers) {
      btnTiers.addEventListener('click', function () {
        toggleTools(false);
        Bench.emit('tiers:open', { tier: null });
      });
    }

    document.addEventListener('click', function (e) {
      var panel = $('tools-panel');
      var btn = $('btn-tools');
      if (!panel || panel.hidden) return;
      if (panel.contains(e.target) || (btn && btn.contains(e.target))) return;
      toggleTools(false);
    });

    window.addEventListener('resize', function () {
      setView(view);
    });

    syncSkinBtn();
    applyView();
  }

  Bench.on('slab:rendered', function (projection) {
    var slug = projection && projection.slab && projection.slab.slug;
    if (slug && slug !== placedSlug) {
      placedSlug = slug;
      requestAnimationFrame(function () {
        var vp = $('viewport');
        var vw = (vp && vp.clientWidth) || window.innerWidth;
        var size = slabSize();
        if (size.w > vw - 48) fit();
        else home();
      });
    } else {
      requestAnimationFrame(function () { setView(view); });
    }
  });

  Bench.on('slab:layout', function (info) {
    requestAnimationFrame(function () {
      var L = info && info.layout ? info.layout : info;
      var prev = info && info.prevLayout;
      var anchor = info && info.anchor;
      if (L && prev && anchor && anchor.seg !== undefined && anchor.seg !== null &&
          L.segments && L.segments[anchor.seg] && prev.segments && prev.segments[anchor.seg]) {
        var oldSeg = prev.segments[anchor.seg];
        var newSeg = L.segments[anchor.seg];
        var dx = (newSeg.x - oldSeg.x) * view.scale;
        setView({ x: view.x - dx, y: view.y, scale: view.scale });
        return;
      }
      setView(view);
    });
  });

  Bench.keys.register('0', function () {
    if (Bench.state.view === 'lens') return false;
    home();
  }, { description: 'home view (100%)' });

  Bench.keys.register('f', function () {
    if (Bench.state.view === 'lens') return false;
    fit();
  }, { description: 'fit slab in view' });

  Bench.keys.register('s', function () {
    toggleSkin();
  }, { description: 'toggle day / night theme' });

  Bench.keys.register('Escape', function () {
    var panel = $('tools-panel');
    if (!panel || panel.hidden) return false;
    toggleTools(false);
  }, { description: 'close tools popover' });

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', wire);
  else wire();

  Bench.viewport = {
    scale: function () { return view.scale; },
    home: home,
    fit: fit,
    toggleSkin: toggleSkin,
    toggleTools: toggleTools
  };
})();
