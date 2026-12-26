/* SpatialOps, LLC — FlightDeck Telegram Mini App (TMA) Lifecycle Bridge */
(function (globalScope) {
  'use strict';

  var FLIGHTDECK_BG_COLOR = '#0B0A10';
  var HUB_ROUTE = '/';
  var backHandlerBound = null;

  function logTmaWarn(context, err) {
    if (typeof console !== 'undefined' && typeof console.warn === 'function') {
      console.warn('[flightdeck-tma] ' + context + ':', err);
    }
  }

  function isActiveTelegramContext(tg) {
    if (!tg || typeof tg !== 'object') return false;
    if (typeof tg.initData === 'string' && tg.initData.length > 0) return true;
    if (
      tg.initDataUnsafe &&
      typeof tg.initDataUnsafe === 'object' &&
      Object.keys(tg.initDataUnsafe).length > 0
    ) {
      return true;
    }
    if (
      typeof tg.platform === 'string' &&
      tg.platform.length > 0 &&
      tg.platform !== 'unknown'
    ) {
      return true;
    }
    return false;
  }

  function resolveParentRoute(pathname, search) {
    var path = String(pathname || '/');
    if (path === '/' || path === '/index.html' || path === '/tma' || path === '/tma.html') {
      return null;
    }
    var query = '';
    if (typeof search === 'string' && search.length > 1) {
      try {
        var params = new URLSearchParams(search);
        var matter = params.get('matter') || params.get('matter_id');
        if (matter) {
          query = '?matter=' + encodeURIComponent(matter);
        }
      } catch (err) {
        logTmaWarn('parse search params failed', err);
        query = '';
      }
    }
    return HUB_ROUTE + query;
  }

  function applyThemeParams(tg, doc) {
    var targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!tg || !tg.themeParams || !targetDoc || !targetDoc.documentElement || !targetDoc.documentElement.style) {
      return;
    }
    var tp = tg.themeParams;
    var map = {
      bg_color: '--tg-theme-bg-color',
      secondary_bg_color: '--tg-theme-secondary-bg-color',
      section_bg_color: '--tg-theme-section-bg-color',
      text_color: '--tg-theme-text-color',
      hint_color: '--tg-theme-hint-color',
      link_color: '--tg-theme-link-color',
      button_color: '--tg-theme-button-color',
      button_text_color: '--tg-theme-button-text-color'
    };
    Object.keys(map).forEach(function (k) {
      if (typeof tp[k] === 'string' && tp[k]) {
        targetDoc.documentElement.style.setProperty(map[k], tp[k]);
      }
    });
  }

  function syncViewportHeight(tg, doc) {
    var targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    if (!tg || !targetDoc || !targetDoc.documentElement) return null;
    var rawHeight =
      typeof tg.viewportStableHeight === 'number' && isFinite(tg.viewportStableHeight) && tg.viewportStableHeight > 0
        ? tg.viewportStableHeight
        : (typeof tg.viewportHeight === 'number' && isFinite(tg.viewportHeight) && tg.viewportHeight > 0
            ? tg.viewportHeight
            : null);
    if (rawHeight === null) return null;
    var px = Math.round(rawHeight) + 'px';
    targetDoc.documentElement.style.setProperty('--tg-viewport-stable-height', px);
    return px;
  }

  function wireBackButton(tg, loc) {
    if (!tg || !tg.BackButton) return false;
    var locationObj = loc || (typeof window !== 'undefined' ? window.location : null);
    if (!locationObj) return false;

    var parentRoute = resolveParentRoute(locationObj.pathname, locationObj.search);
    try {
      if (backHandlerBound && typeof tg.BackButton.offClick === 'function') {
        tg.BackButton.offClick(backHandlerBound);
        backHandlerBound = null;
      }
      if (!parentRoute) {
        if (typeof tg.BackButton.hide === 'function') {
          tg.BackButton.hide();
        }
        return false;
      }
      backHandlerBound = function () {
        locationObj.assign(parentRoute);
      };
      if (typeof tg.BackButton.onClick === 'function') {
        tg.BackButton.onClick(backHandlerBound);
      }
      if (typeof tg.BackButton.show === 'function') {
        tg.BackButton.show();
      }
      return true;
    } catch (err) {
      logTmaWarn('BackButton wiring failed', err);
      return false;
    }
  }

  function initFlightDeckTMA(options) {
    var opts = options || {};
    var win = opts.window || globalScope;
    var doc = opts.document || (win && win.document) || null;
    var loc = opts.location || (win && win.location) || null;
    var tg =
      opts.webApp ||
      (win && win.Telegram && win.Telegram.WebApp ? win.Telegram.WebApp : null);

    if (!isActiveTelegramContext(tg)) {
      return { active: false };
    }

    if (doc && doc.documentElement && doc.documentElement.classList) {
      doc.documentElement.classList.add('fd-tma-active');
    }

    try {
      if (typeof tg.ready === 'function') {
        tg.ready();
      }
    } catch (err) {
      logTmaWarn('ready() failed', err);
    }

    try {
      if (typeof tg.expand === 'function') {
        tg.expand();
      }
    } catch (err) {
      logTmaWarn('expand() failed', err);
    }

    try {
      if (typeof tg.setHeaderColor === 'function') {
        tg.setHeaderColor(FLIGHTDECK_BG_COLOR);
      }
    } catch (err) {
      logTmaWarn('setHeaderColor() failed', err);
    }

    try {
      if (typeof tg.setBackgroundColor === 'function') {
        tg.setBackgroundColor(FLIGHTDECK_BG_COLOR);
      }
    } catch (err) {
      logTmaWarn('setBackgroundColor() failed', err);
    }

    try {
      if (typeof tg.setBottomBarColor === 'function') {
        tg.setBottomBarColor(FLIGHTDECK_BG_COLOR);
      }
    } catch (err) {
      logTmaWarn('setBottomBarColor() failed', err);
    }

    var appliedHeight = syncViewportHeight(tg, doc);
    applyThemeParams(tg, doc);

    try {
      if (typeof tg.onEvent === 'function') {
        tg.onEvent('viewportChanged', function () {
          syncViewportHeight(tg, doc);
        });
      }
    } catch (err) {
      logTmaWarn('onEvent(viewportChanged) failed', err);
    }

    var backButtonShown = wireBackButton(tg, loc);

    return {
      active: true,
      viewportStableHeight: appliedHeight,
      backButtonShown: backButtonShown,
    };
  }

  var api = {
    BG_COLOR: FLIGHTDECK_BG_COLOR,
    isActiveTelegramContext: isActiveTelegramContext,
    resolveParentRoute: resolveParentRoute,
    syncViewportHeight: syncViewportHeight,
    wireBackButton: wireBackButton,
    init: initFlightDeckTMA,
  };

  if (globalScope) {
    globalScope.FlightDeckTMA = api;
  }

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', function () {
        initFlightDeckTMA();
      });
    } else {
      initFlightDeckTMA();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
