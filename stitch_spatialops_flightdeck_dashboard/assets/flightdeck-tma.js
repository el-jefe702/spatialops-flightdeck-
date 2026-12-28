/* SpatialOps, LLC — FlightDeck Telegram Mini App (TMA) Lifecycle Bridge */
(function (globalScope) {
  'use strict';

  var DEFAULT_BG_COLOR = '#0B0A10';
  var DEFAULT_PRIMARY_COLOR = '#00F2FF';
  var HUB_ROUTE = '/';
  var TMA_ROUTE = '/tma';
  var TMA_SDK_URL = '/assets/vendor/telegram-web-app.js';
  var STAGE_PARENT_ROUTES = [
    { prefix: '/stage_05_self_improvement_architect', parent: '/stage_04_drive_catalog_architect/code.html' },
    { prefix: '/stage_04_drive_catalog_architect', parent: '/stage_03_rev_invoicer_mode_1_mode_2/code.html' },
    { prefix: '/stage_03_rev_invoicer_mode_1_mode_2', parent: '/stage_02c_pre_compile_qa_colab_status/code.html' },
    { prefix: '/stage_02c_pre_compile_qa_colab_status', parent: '/stage_02_build_doc_executor_02b/code.html' },
    { prefix: '/stage_02_build_doc_executor_02b', parent: '/stage_01_build_solution_planner_01b/code.html' },
    { prefix: '/stage_01_build_solution_planner_01b', parent: '/stage_00_intake_router_canonical_json/code.html' },
    { prefix: '/stage_00_intake_router_canonical_json', parent: HUB_ROUTE },
    { prefix: '/branding.html', parent: HUB_ROUTE },
  ];
  var backHandlerBound = null;
  var mainButtonHandlerBound = null;
  var activeWebAppRef = null;
  var activeDocRef = null;
  var activeWinRef = null;

  function logTmaWarn(context, err) {
    if (typeof console !== 'undefined' && typeof console.warn === 'function') {
      console.warn('[flightdeck-tma] ' + context + ':', err);
    }
  }

  function isValidHexColor(value) {
    return typeof value === 'string' && /^#[0-9a-fA-F]{6}$/.test(value.trim());
  }

  function readBrandToken(doc, win, varName, fallback) {
    var targetDoc = doc || (typeof document !== 'undefined' ? document : null);
    var targetWin = win || (targetDoc && targetDoc.defaultView) || (typeof window !== 'undefined' ? window : null);
    var raw = '';
    try {
      if (targetDoc && targetDoc.documentElement) {
        if (targetWin && typeof targetWin.getComputedStyle === 'function') {
          raw = String(targetWin.getComputedStyle(targetDoc.documentElement).getPropertyValue(varName) || '').trim();
        }
        if (!raw && targetDoc.documentElement.style && typeof targetDoc.documentElement.style.getPropertyValue === 'function') {
          raw = String(targetDoc.documentElement.style.getPropertyValue(varName) || '').trim();
        }
      }
    } catch (err) {
      logTmaWarn('readBrandToken(' + varName + ') failed', err);
    }
    return isValidHexColor(raw) ? raw.toUpperCase() : fallback;
  }

  function pickContrastTextColor(bgHex) {
    var clean = String(bgHex || '').replace('#', '').trim();
    if (!/^[0-9a-fA-F]{6}$/.test(clean)) return '#0B0A10';
    var r = parseInt(clean.slice(0, 2), 16) / 255;
    var g = parseInt(clean.slice(2, 4), 16) / 255;
    var b = parseInt(clean.slice(4, 6), 16) / 255;
    var lum = 0.2126 * r + 0.7152 * g + 0.0722 * b;
    return lum > 0.45 ? '#0B0A10' : '#F8FAFC';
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

  function hasNonWebAppTelegramHostSignal(win, loc) {
    var targetWin = win || globalScope;
    var targetLoc = loc || (targetWin && targetWin.location) || null;

    if (targetWin && targetWin.TelegramWebviewProxy) {
      return true;
    }
    if (targetLoc) {
      var hash = typeof targetLoc.hash === 'string' ? targetLoc.hash : '';
      var search = typeof targetLoc.search === 'string' ? targetLoc.search : '';
      if (/(?:^|[#?&])tgWebApp[A-Za-z0-9_]*/.test(hash) || /(?:^|[?&])tgWebApp[A-Za-z0-9_]*/.test(search)) {
        return true;
      }
    }
    try {
      var storage =
        (targetWin && targetWin.sessionStorage) ||
        (typeof sessionStorage !== 'undefined' ? sessionStorage : null);
      if (storage) {
        var initParams =
          (typeof storage.getItem === 'function' ? storage.getItem('__telegram__initParams') : null) ||
          storage.__telegram__initParams;
        if (initParams && String(initParams).length > 0) {
          return true;
        }
      }
    } catch (err) {
      logTmaWarn('sessionStorage.__telegram__initParams read failed', err);
    }
    return false;
  }

  function hasTelegramHostSignal(win, loc) {
    var targetWin = win || globalScope;
    if (targetWin && targetWin.Telegram && targetWin.Telegram.WebApp) {
      return true;
    }
    return hasNonWebAppTelegramHostSignal(targetWin, loc);
  }

  function isDesktopOptOut(search) {
    if (typeof search !== 'string' || !search) return false;
    try {
      var params = new URLSearchParams(search);
      var flag = String(params.get('desktop') || '').trim().toLowerCase();
      return flag === '1' || flag === 'true';
    } catch (err) {
      logTmaWarn('parse desktop opt-out param failed', err);
      return false;
    }
  }

  function resolveRootToTmaRedirect(win, loc, tg) {
    var targetWin = win || globalScope;
    var targetLoc = loc || (targetWin && targetWin.location) || null;
    if (!targetLoc) return null;

    var pathname = typeof targetLoc.pathname === 'string' ? targetLoc.pathname : '';
    if (pathname !== '/' && pathname !== '/index.html') {
      return null;
    }

    var search = typeof targetLoc.search === 'string' ? targetLoc.search : '';
    if (isDesktopOptOut(search)) {
      return null;
    }

    var targetTg =
      tg ||
      (targetWin && targetWin.Telegram && targetWin.Telegram.WebApp
        ? targetWin.Telegram.WebApp
        : null);
    var inTelegram = targetTg
      ? (isActiveTelegramContext(targetTg) || hasNonWebAppTelegramHostSignal(targetWin, targetLoc))
      : hasTelegramHostSignal(targetWin, targetLoc);
    if (!inTelegram) {
      return null;
    }

    var hash = typeof targetLoc.hash === 'string' ? targetLoc.hash : '';
    return TMA_ROUTE + search + hash;
  }

  function maybeRedirectRootToTma(options) {
    var opts = options || {};
    var win = opts.window || globalScope;
    var loc = opts.location || (win && win.location) || null;
    var tg =
      opts.webApp ||
      (win && win.Telegram && win.Telegram.WebApp ? win.Telegram.WebApp : null);
    var target = resolveRootToTmaRedirect(win, loc, tg);
    if (!target || !loc || typeof loc.replace !== 'function') {
      return { redirected: false, target: null };
    }
    try {
      loc.replace(target);
      return { redirected: true, target: target };
    } catch (err) {
      logTmaWarn('root-to-/tma redirect failed', err);
      return { redirected: false, target: null };
    }
  }

  function ensureTelegramSdkAndInit(options) {
    var opts = options || {};
    var win = opts.window || globalScope;
    var doc = opts.document || (win && win.document) || (typeof document !== 'undefined' ? document : null);
    var loc = opts.location || (win && win.location) || null;
    var tg =
      opts.webApp ||
      (win && win.Telegram && win.Telegram.WebApp ? win.Telegram.WebApp : null);

    var redirectResult = maybeRedirectRootToTma(opts);
    if (redirectResult.redirected) {
      return { active: false, sdkInjected: false, redirected: true, target: redirectResult.target };
    }

    if (tg) {
      return initFlightDeckTMA(opts);
    }

    if (!hasTelegramHostSignal(win, loc)) {
      return { active: false, sdkInjected: false };
    }

    if (!doc || typeof doc.createElement !== 'function') {
      return { active: false, sdkInjected: false };
    }

    var existing =
      typeof doc.querySelector === 'function'
        ? doc.querySelector('script[src="' + TMA_SDK_URL + '"]')
        : null;
    if (existing) {
      if (typeof existing.addEventListener === 'function') {
        existing.addEventListener(
          'load',
          function () {
            initFlightDeckTMA(opts);
          },
          { once: true }
        );
      }
      return { active: false, sdkInjected: false, sdkPending: true };
    }

    var script = doc.createElement('script');
    script.src = TMA_SDK_URL;
    script.async = true;
    script.onload = function () {
      initFlightDeckTMA(opts);
    };
    script.onerror = function (err) {
      logTmaWarn('lazy-load ' + TMA_SDK_URL + ' failed', err);
    };
    var parentNode = doc.head || doc.documentElement || doc.body;
    if (parentNode && typeof parentNode.appendChild === 'function') {
      parentNode.appendChild(script);
      return { active: false, sdkInjected: true, sdkPending: true };
    }
    return { active: false, sdkInjected: false };
  }

  function resolveParentRoute(pathname, search) {
    var path = String(pathname || '/');
    if (path === '/' || path === '/index.html' || path === '/tma' || path === '/tma.html') {
      return null;
    }
    var baseParent = HUB_ROUTE;
    for (var i = 0; i < STAGE_PARENT_ROUTES.length; i += 1) {
      var entry = STAGE_PARENT_ROUTES[i];
      if (path === entry.prefix || path.indexOf(entry.prefix + '/') === 0) {
        baseParent = entry.parent;
        break;
      }
    }

    var query = '';
    if (typeof search === 'string' && search.length > 1) {
      try {
        var params = new URLSearchParams(search);
        var preserved = new URLSearchParams();
        var matter = params.get('matter') || params.get('matter_id');
        var tenant = params.get('tenant');
        if (matter) {
          preserved.set('matter', matter);
        }
        if (tenant) {
          preserved.set('tenant', tenant);
        }
        var qs = preserved.toString();
        if (qs) {
          query = '?' + qs;
        }
      } catch (err) {
        logTmaWarn('parse search params failed', err);
        query = '';
      }
    }
    return baseParent + query;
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

  function syncBrandColors(tg, doc, win) {
    var targetTg = tg || activeWebAppRef;
    var targetDoc = doc || activeDocRef || (typeof document !== 'undefined' ? document : null);
    var targetWin = win || activeWinRef || (typeof window !== 'undefined' ? window : null);
    var bgColor = readBrandToken(targetDoc, targetWin, '--fd-brand-bg', DEFAULT_BG_COLOR);
    var primaryColor = readBrandToken(targetDoc, targetWin, '--fd-brand-primary', DEFAULT_PRIMARY_COLOR);

    if (!targetTg) {
      return { bgColor: bgColor, primaryColor: primaryColor };
    }

    try {
      if (typeof targetTg.setHeaderColor === 'function') {
        targetTg.setHeaderColor(bgColor);
      }
    } catch (err) {
      logTmaWarn('setHeaderColor() failed', err);
    }

    try {
      if (typeof targetTg.setBackgroundColor === 'function') {
        targetTg.setBackgroundColor(bgColor);
      }
    } catch (err) {
      logTmaWarn('setBackgroundColor() failed', err);
    }

    try {
      if (typeof targetTg.setBottomBarColor === 'function') {
        targetTg.setBottomBarColor(bgColor);
      }
    } catch (err) {
      logTmaWarn('setBottomBarColor() failed', err);
    }

    if (targetTg.MainButton && typeof targetTg.MainButton.setParams === 'function') {
      try {
        targetTg.MainButton.setParams({
          color: primaryColor,
          text_color: pickContrastTextColor(primaryColor),
        });
      } catch (err) {
        logTmaWarn('MainButton.setParams() color sync failed', err);
      }
    }

    return { bgColor: bgColor, primaryColor: primaryColor };
  }

  function resolvePrimaryActionElement(doc) {
    if (!doc || typeof doc.querySelectorAll !== 'function') {
      if (doc && typeof doc.querySelector === 'function') {
        return doc.querySelector('[data-tma-primary-action]');
      }
      return null;
    }
    var candidates = doc.querySelectorAll('[data-tma-primary-action]');
    if (!candidates || !candidates.length) return null;
    for (var i = 0; i < candidates.length; i += 1) {
      var el = candidates[i];
      if (!el) continue;
      if (el.hidden) continue;
      if (typeof el.closest === 'function' && el.closest('[hidden]')) continue;
      if (!el.disabled) return el;
    }
    return candidates[0] || null;
  }

  function wireMainButton(tg, doc, win) {
    var targetTg = tg || activeWebAppRef;
    var targetDoc = doc || activeDocRef || (typeof document !== 'undefined' ? document : null);
    var targetWin = win || activeWinRef || (typeof window !== 'undefined' ? window : null);
    if (!targetTg || !targetTg.MainButton) return false;

    try {
      if (mainButtonHandlerBound && typeof targetTg.MainButton.offClick === 'function') {
        targetTg.MainButton.offClick(mainButtonHandlerBound);
        mainButtonHandlerBound = null;
      }

      var actionEl = resolvePrimaryActionElement(targetDoc);
      if (!actionEl) {
        if (typeof targetTg.MainButton.hide === 'function') {
          targetTg.MainButton.hide();
        }
        return false;
      }

      var attrLabel = typeof actionEl.getAttribute === 'function'
        ? String(actionEl.getAttribute('data-tma-primary-action') || '').trim()
        : '';
      var label = (attrLabel && attrLabel.toLowerCase() !== 'true')
        ? attrLabel
        : String(actionEl.textContent || 'Continue').replace(/\s+/g, ' ').trim();
      var primaryColor = readBrandToken(targetDoc, targetWin, '--fd-brand-primary', DEFAULT_PRIMARY_COLOR);
      var textColor = pickContrastTextColor(primaryColor);

      if (typeof targetTg.MainButton.setParams === 'function') {
        targetTg.MainButton.setParams({
          text: label,
          color: primaryColor,
          text_color: textColor,
          is_active: !actionEl.disabled,
          is_visible: true,
        });
      } else {
        if (typeof targetTg.MainButton.setText === 'function') {
          targetTg.MainButton.setText(label);
        }
        if (typeof targetTg.MainButton.show === 'function') {
          targetTg.MainButton.show();
        }
      }

      mainButtonHandlerBound = function () {
        var liveTarget = resolvePrimaryActionElement(targetDoc) || actionEl;
        if (liveTarget && !liveTarget.disabled && typeof liveTarget.click === 'function') {
          liveTarget.click();
        }
      };

      if (typeof targetTg.MainButton.onClick === 'function') {
        targetTg.MainButton.onClick(mainButtonHandlerBound);
      }
      if (typeof targetTg.MainButton.show === 'function') {
        targetTg.MainButton.show();
      }
      return true;
    } catch (err) {
      logTmaWarn('MainButton wiring failed', err);
      return false;
    }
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

    var redirectResult = maybeRedirectRootToTma(opts);
    if (redirectResult.redirected) {
      return { active: false, redirected: true, target: redirectResult.target };
    }

    if (!isActiveTelegramContext(tg)) {
      return { active: false };
    }

    activeWebAppRef = tg;
    activeDocRef = doc;
    activeWinRef = win;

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

    var appliedColors = syncBrandColors(tg, doc, win);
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
    var mainButtonShown = wireMainButton(tg, doc, win);

    return {
      active: true,
      bgColor: appliedColors.bgColor,
      primaryColor: appliedColors.primaryColor,
      viewportStableHeight: appliedHeight,
      backButtonShown: backButtonShown,
      mainButtonShown: mainButtonShown,
    };
  }

  var api = {
    BG_COLOR: DEFAULT_BG_COLOR,
    PRIMARY_COLOR: DEFAULT_PRIMARY_COLOR,
    TMA_ROUTE: TMA_ROUTE,
    TMA_SDK_URL: TMA_SDK_URL,
    isActiveTelegramContext: isActiveTelegramContext,
    hasTelegramHostSignal: hasTelegramHostSignal,
    resolveRootToTmaRedirect: resolveRootToTmaRedirect,
    maybeRedirectRootToTma: maybeRedirectRootToTma,
    ensureTelegramSdkAndInit: ensureTelegramSdkAndInit,
    readBrandToken: readBrandToken,
    resolveParentRoute: resolveParentRoute,
    syncBrandColors: syncBrandColors,
    syncViewportHeight: syncViewportHeight,
    wireBackButton: wireBackButton,
    wireMainButton: wireMainButton,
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
        ensureTelegramSdkAndInit();
      });
    } else {
      ensureTelegramSdkAndInit();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);
