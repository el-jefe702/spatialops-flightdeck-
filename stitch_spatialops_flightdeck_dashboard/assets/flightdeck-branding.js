/* White-label runtime theme token hydrator, WCAG AA helper, and SVG preview generator */
(function () {
  'use strict';

  const ACTIVE_TENANT_KEY = 'flightdeck_active_tenant_v1';
  const ACTIVE_TENANT_PREFIX = 'flightdeck_active_tenant_v1:';
  const DRAFT_BRAND_KEY = 'flightdeck_brand_draft_v1';
  const DRAFT_BRAND_PREFIX = 'flightdeck_brand_draft_v1:';
  const LAST_DRAFT_SLUG_KEY = 'wl_brand_last_draft_slug_v2';
  const PARENT_BRAND_RE = /SpatialOps(?:\s*,?\s*LLC)?|SLCreations(?:\s*,?\s*LLC)?|Defiant[\s_-]*Fungi|Flight\s*Deck|FieldIT|FlightDeck|FieldIT/i;
  const TENANT_HOST_RE = /^([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.fieldit\.app$/i;
  const CURTAIN_ID = 'fd-wl-hydration-curtain';
  const CURTAIN_STYLE_ID = 'fd-wl-hydration-curtain-style';

  function _hostScope() {
    try {
      const host = (window.location && window.location.host ? window.location.host : 'local').toLowerCase();
      return host.replace(/[^a-z0-9.-]/g, '_') || 'local';
    } catch (_) {
      return 'local';
    }
  }

  function activeTenantStorageKey() {
    return ACTIVE_TENANT_PREFIX + _hostScope();
  }

  function draftStorageKey(slug) {
    const clean = String(slug || '').trim().toLowerCase().replace(/[^a-z0-9-]/g, '');
    return DRAFT_BRAND_PREFIX + (clean || 'new-tenant');
  }

  function isTenantSubdomainHost() {
    try {
      const host = (window.location && window.location.hostname ? window.location.hostname : '').toLowerCase();
      return TENANT_HOST_RE.test(host);
    } catch (_) {
      return false;
    }
  }

  function ensureFailClosedCurtain(mode, detailMessage) {
    if (typeof document === 'undefined' || !document.documentElement) return;
    const state = mode || 'pending';
    document.documentElement.dataset.wlHydrationState = state;

    if (!document.getElementById(CURTAIN_STYLE_ID)) {
      const style = document.createElement('style');
      style.id = CURTAIN_STYLE_ID;
      style.textContent =
        'html[data-wl-hydration-state="pending"] body > *:not(#' + CURTAIN_ID + '), ' +
        'html[data-wl-hydration-state="error"] body > *:not(#' + CURTAIN_ID + ') { display: none !important; }\n' +
        '#' + CURTAIN_ID + ' { position: fixed; inset: 0; z-index: 2147483647; display: flex; align-items: center; ' +
        'justify-content: center; padding: 24px; background: var(--fd-bg-canvas, #0B0D14); ' +
        'color: var(--fd-text-primary, #F8FAFC); font-family: Inter, system-ui, -apple-system, sans-serif; }\n' +
        '#' + CURTAIN_ID + ' .fd-wl-curtain-card { max-width: 440px; width: 100%; border-radius: 12px; ' +
        'border: 1px solid var(--fd-border-hairline, #1E293B); background: var(--fd-bg-panel, #0F172A); ' +
        'padding: 24px; text-align: center; box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45); }\n' +
        '#' + CURTAIN_ID + ' .fd-wl-curtain-title { margin: 0 0 8px; font-size: 18px; font-weight: 700; }\n' +
        '#' + CURTAIN_ID + ' .fd-wl-curtain-msg { margin: 0 0 16px; font-size: 14px; line-height: 1.5; ' +
        'color: var(--fd-text-muted, #94A3B8); }\n' +
        '#' + CURTAIN_ID + ' .fd-wl-curtain-btn { appearance: none; border: 1px solid var(--fd-brand-primary, #38BDF8); ' +
        'background: transparent; color: var(--fd-text-primary, #F8FAFC); border-radius: 8px; padding: 8px 16px; ' +
        'font-size: 13px; font-weight: 600; cursor: pointer; }';
      (document.head || document.documentElement).appendChild(style);
    }

    if (!document.body) return;

    let curtain = document.getElementById(CURTAIN_ID);
    if (!curtain) {
      curtain = document.createElement('div');
      curtain.id = CURTAIN_ID;
      document.body.appendChild(curtain);
    }
    curtain.textContent = '';

    const card = document.createElement('div');
    card.className = 'fd-wl-curtain-card';
    card.setAttribute('role', state === 'error' ? 'alert' : 'status');
    card.setAttribute('aria-live', state === 'error' ? 'assertive' : 'polite');

    const title = document.createElement('h1');
    title.className = 'fd-wl-curtain-title';
    title.textContent = state === 'error' ? 'Workspace Unavailable' : 'Loading Workspace';
    card.appendChild(title);

    const msg = document.createElement('p');
    msg.className = 'fd-wl-curtain-msg';
    msg.textContent = detailMessage || (
      state === 'error'
        ? 'Unable to load workspace configuration. Please check your connection and try again.'
        : 'Loading workspace branding configuration...'
    );
    card.appendChild(msg);

    if (state === 'error') {
      const retryBtn = document.createElement('button');
      retryBtn.type = 'button';
      retryBtn.className = 'fd-wl-curtain-btn';
      retryBtn.textContent = 'Retry';
      retryBtn.addEventListener('click', function () {
        if (window.location && typeof window.location.reload === 'function') {
          window.location.reload();
        }
      });
      card.appendChild(retryBtn);
    }

    curtain.appendChild(card);
  }

  function removeFailClosedCurtain() {
    if (typeof document === 'undefined' || !document.documentElement) return;
    document.documentElement.dataset.wlHydrationState = 'ready';
    const curtain = document.getElementById(CURTAIN_ID);
    if (curtain && curtain.parentNode) {
      curtain.parentNode.removeChild(curtain);
    }
    const style = document.getElementById(CURTAIN_STYLE_ID);
    if (style && style.parentNode) {
      style.parentNode.removeChild(style);
    }
  }

  function containsParentBrand(text) {
    return PARENT_BRAND_RE.test(String(text || ''));
  }

  function svgToDataUri(svgText) {
    if (!svgText) return '';
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(String(svgText));
  }

  function hexToRgb(hex) {
    const clean = String(hex || '').replace('#', '').trim();
    if (!/^[0-9a-fA-F]{6}$/.test(clean)) return [11, 13, 20];
    return [
      parseInt(clean.slice(0, 2), 16),
      parseInt(clean.slice(2, 4), 16),
      parseInt(clean.slice(4, 6), 16)
    ];
  }

  function rgbToHex(r, g, b) {
    const clamp = function (v) {
      return Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0').toUpperCase();
    };
    return '#' + clamp(r) + clamp(g) + clamp(b);
  }

  function mixHex(hexA, hexB, weightB) {
    const a = hexToRgb(hexA);
    const b = hexToRgb(hexB);
    const w = Math.max(0, Math.min(1, Number(weightB) || 0));
    return rgbToHex(
      a[0] * (1 - w) + b[0] * w,
      a[1] * (1 - w) + b[1] * w,
      a[2] * (1 - w) + b[2] * w
    );
  }

  function relativeLuminance(hex) {
    const rgb = hexToRgb(hex).map(function (c) {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
  }

  function contrastRatio(fgHex, bgHex) {
    const l1 = relativeLuminance(fgHex);
    const l2 = relativeLuminance(bgHex);
    const lighter = Math.max(l1, l2);
    const darker = Math.min(l1, l2);
    return Math.round(((lighter + 0.05) / (darker + 0.05)) * 100) / 100;
  }

  function bestAccessibleFg(bgHex) {
    const dark = '#0B0A10';
    const light = '#F8FAFC';
    return contrastRatio(dark, bgHex) >= contrastRatio(light, bgHex) ? dark : light;
  }

  function applyBrandTokens(kit) {
    if (!kit || typeof kit !== 'object') return;
    const root = document.documentElement;
    const cssVars = kit.css_variables || {};
    Object.keys(cssVars).forEach(function (k) {
      if (k.startsWith('--fd-')) {
        root.style.setProperty(k, String(cssVars[k]));
      }
    });
    if (kit.tokens && kit.tokens.bg_canvas) {
      root.style.setProperty('--fd-brand-bg', kit.tokens.bg_canvas);
      document.body.style.backgroundColor = kit.tokens.bg_canvas;
      const metaTheme = document.querySelector('meta[name="theme-color"]');
      if (metaTheme) metaTheme.setAttribute('content', kit.tokens.bg_canvas);
    }
    if (kit.tokens && kit.tokens.bg_panel) {
      root.style.setProperty('--fd-brand-panel', kit.tokens.bg_panel);
    }
    if (kit.tokens && kit.tokens.accent_primary) {
      root.style.setProperty('--fd-brand-primary', kit.tokens.accent_primary);
    }
    if (kit.tokens && kit.tokens.accent_secondary) {
      root.style.setProperty('--fd-brand-accent', kit.tokens.accent_secondary);
    }
    if (kit.tokens && kit.tokens.border_hairline) {
      root.style.setProperty('--fd-brand-border', kit.tokens.border_hairline);
    }
    if (kit.tokens && kit.tokens.text_primary) {
      root.style.setProperty('--fd-brand-masthead-text', kit.tokens.text_primary);
      root.style.setProperty('--fd-brand-text', kit.tokens.text_primary);
    }
    if (kit.tokens && kit.tokens.text_muted) {
      root.style.setProperty('--fd-brand-muted', kit.tokens.text_muted);
    }
    if (kit.tokens && kit.tokens.font_body) {
      document.body.style.fontFamily = "'" + kit.tokens.font_body + "', sans-serif";
    }
    root.dataset.whiteLabelTenant = kit.slug || '';
    const hydratedBrandName = (kit.identity && kit.identity.brand_name) ? String(kit.identity.brand_name).trim() : '';
    if (hydratedBrandName) {
      root.dataset.tenantName = hydratedBrandName;
    }
    document.querySelectorAll('[data-internal-only="true"]').forEach(function (el) {
      el.hidden = true;
    });
    if (window.FlightDeckTMA && typeof window.FlightDeckTMA.syncBrandColors === 'function') {
      try {
        window.FlightDeckTMA.syncBrandColors();
      } catch (err) {
        console.warn('[flightdeck-branding] TMA brand color sync failed:', err);
      }
    }
    if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
      try {
        const detail = {
          slug: kit.slug || '',
          brandName: hydratedBrandName,
          kit: kit
        };
        const evt = typeof CustomEvent === 'function'
          ? new CustomEvent('flightdeck:brand-hydrated', { detail: detail })
          : (typeof Event === 'function' ? Object.assign(new Event('flightdeck:brand-hydrated'), { detail: detail }) : null);
        if (evt) {
          window.dispatchEvent(evt);
        }
      } catch (err) {
        console.warn('[flightdeck-branding] brand-hydrated event dispatch failed:', err);
      }
    }
  }

  function applyFavicon(svgText) {
    if (!svgText) return;
    const uri = svgToDataUri(svgText);
    let link = document.querySelector('link[rel="icon"][type="image/svg+xml"]');
    if (!link) {
      link = document.createElement('link');
      link.rel = 'icon';
      link.type = 'image/svg+xml';
      document.head.appendChild(link);
    }
    link.href = uri;
  }

  function hydrateWhiteLabelLaunchpad(kit) {
    if (!kit || !kit.identity) return;
    applyBrandTokens(kit);

    const ident = kit.identity;
    const svgs = kit.generated_svgs || {};
    const visuals = kit.visuals || {};
    const assetUrls = visuals.asset_urls || {};
    const brandName = ident.brand_name || 'Operations Partner';
    const workspaceTitle = ident.workspace_title || 'OPERATIONS COMMAND';
    const tagline = ident.tagline || 'Deterministic Engineering Pipeline';
    const footerLabel = ident.footer_label || (brandName + ' · Private Workspace');

    document.title = brandName + ' — ' + workspaceTitle;
    if (svgs.favicon) applyFavicon(svgs.favicon);

    const topbarTitle = document.querySelector('[data-brand-slot="header_title"], [data-brand-slot="topbar-title"]');
    if (topbarTitle) {
      topbarTitle.textContent = (brandName + ' // ' + workspaceTitle).toUpperCase();
    }

    const topbarSubtitle = document.querySelector('[data-brand-slot="header_subtitle"], [data-brand-slot="topbar-subtitle"]');
    if (topbarSubtitle) {
      topbarSubtitle.textContent = tagline;
    }

    const topSrc = assetUrls.mark || assetUrls.logo || svgToDataUri(svgs.emblem || '');
    const topbarEmblem = document.querySelector('[data-brand-slot="topbar-emblem"]');
    if (topbarEmblem && topSrc) {
      topbarEmblem.textContent = '';
      const topImg = document.createElement('img');
      topImg.alt = brandName + ' emblem';
      topImg.style.width = '24px';
      topImg.style.height = '24px';
      topImg.style.objectFit = 'contain';
      topImg.src = topSrc;
      topbarEmblem.appendChild(topImg);
    }
    const shellCompass = document.querySelector('header .fd-brand-compass');
    if (shellCompass && topSrc) {
      shellCompass.src = topSrc;
      shellCompass.alt = brandName + ' emblem';
    }

    const hubEl = document.querySelector('[data-brand-slot="hub_label"], [data-brand-slot="header-hub"]');
    if (hubEl) hubEl.textContent = workspaceTitle;

    const orgEl = document.querySelector('[data-brand-slot="display_name"], [data-brand-slot="header-org"]');
    if (orgEl) {
      orgEl.textContent = brandName.toUpperCase();
      if (kit.tokens && kit.tokens.accent_primary) {
        orgEl.style.color = kit.tokens.accent_primary;
      }
    }

    // Enforce white-label isolation in unified topbar entity switcher & pipeline rail readouts
    document.querySelectorAll('nav[aria-label="Entity switcher"] button[data-entity]').forEach(function (btn) {
      const val = btn.dataset.entity || '';
      const isWhiteLabelBtn = val === 'FieldIT-WhiteLabel' || val === 'FieldIT' || val === 'it_whitelabel';
      if (!isWhiteLabelBtn && containsParentBrand(val)) {
        btn.remove();
      } else {
        btn.setAttribute('aria-pressed', 'true');
        const lbl = btn.querySelector('span');
        if (lbl) lbl.textContent = brandName;
      }
    });

    const activeEntityReadout = document.getElementById('active-entity-readout');
    if (activeEntityReadout) {
      activeEntityReadout.textContent = brandName;
    }

    const jsonPreview00 = document.getElementById('json-preview-00');
    if (jsonPreview00 && jsonPreview00.textContent && PARENT_BRAND_RE.test(jsonPreview00.textContent)) {
      jsonPreview00.textContent = jsonPreview00.textContent.replace(
        new RegExp(PARENT_BRAND_RE.source, 'gi'),
        brandName
      );
    }

    const heroSection = document.querySelector('[data-brand-slot="hero-section"]');
    if (heroSection) {
      heroSection.setAttribute('aria-label', brandName + ' ' + workspaceTitle);
    }

    const emblemSlot = document.querySelector('[data-brand-slot="hero-emblem"], #brand-hero-emblem');
    if (emblemSlot) {
      emblemSlot.textContent = '';
      const img = document.createElement('img');
      img.alt = brandName + ' emblem';
      img.className = 'fd-hero-compass';
      img.style.objectFit = 'contain';
      img.src = assetUrls.mark || assetUrls.logo || svgToDataUri(svgs.emblem || '');
      emblemSlot.appendChild(img);
    }

    const titleEl = document.querySelector('[data-brand-slot="hero_title"], [data-brand-slot="hero-title"]');
    if (titleEl) titleEl.textContent = brandName;

    const wsEl = document.querySelector('[data-brand-slot="hero_subtitle"], [data-brand-slot="hero-workspace"]');
    if (wsEl) {
      wsEl.textContent = workspaceTitle;
      if (kit.tokens && kit.tokens.accent_primary) {
        wsEl.style.color = kit.tokens.accent_primary;
      }
    }

    const taglineEl = document.querySelector('[data-brand-slot="tagline"], [data-brand-slot="hero-tagline"]');
    if (taglineEl) taglineEl.textContent = tagline;

    const backdropSlot = document.querySelector('[data-brand-slot="hero-backdrop"]');
    if (backdropSlot) {
      const bgSrc = assetUrls.hero_graphic || svgToDataUri(svgs.hero_backdrop || '');
      if (bgSrc) {
        backdropSlot.style.backgroundImage = 'url("' + bgSrc + '")';
        backdropSlot.style.backgroundSize = 'cover';
        backdropSlot.style.backgroundPosition = 'center';
      }
    }

    const footerBrand = document.querySelector('[data-brand-slot="footer-brand"]');
    if (footerBrand) {
      footerBrand.hidden = false;
      footerBrand.textContent = ident.support_label
        ? footerLabel + ' · ' + ident.support_label
        : footerLabel;
    }

    // Enforce white-label isolation in Launchpad controls (zero parent brand options/chips)
    const entitySelect = document.getElementById('new-matter-entity');
    if (entitySelect) {
      Array.from(entitySelect.options).forEach(function (opt) {
        if (opt.value !== 'FieldIT-WhiteLabel') {
          opt.remove();
        } else {
          opt.textContent = brandName + ' (White-Label)';
        }
      });
      entitySelect.value = 'FieldIT-WhiteLabel';
      entitySelect.dispatchEvent(new Event('change'));
    }

    const tplEntityLbl = document.getElementById('launchpad-template-entity');
    if (tplEntityLbl) tplEntityLbl.textContent = brandName;

    const entityChips = document.getElementById('launchpad-entity-chips');
    if (entityChips) {
      Array.from(entityChips.querySelectorAll('button[data-lp-entity]')).forEach(function (btn) {
        const val = btn.dataset.lpEntity || '';
        if (val === 'FieldIT-WhiteLabel' || val === 'it_whitelabel') {
          btn.textContent = brandName;
          btn.setAttribute('aria-label', 'Filter matters by ' + brandName);
        } else if (val && containsParentBrand(val)) {
          btn.remove();
        }
      });
    }

    const obStep1 = document.querySelector('[data-onboarding-step="entitySelected"] span:last-child');
    if (obStep1) {
      obStep1.textContent = 'Confirm your white-label dispatch workspace (' + brandName + ')';
    }

    // Scrub parent-brand entity strings from dynamically populated matter cards, pipeline rail, and shell-injected controls
    function scrubNodeText(rootEl) {
      scrubContainerForBrand(rootEl, brandName);
    }

    function enforceDynamicWhiteLabelIsolation() {
      const desiredWlLabel = brandName + ' (White-Label)';
      const inspectorSelect = document.getElementById('fd-inspector-entity-select');
      if (inspectorSelect) {
        Array.from(inspectorSelect.options).forEach(function (opt) {
          if (opt.value === 'FieldIT-WhiteLabel' || opt.value === 'FieldIT' || opt.value === 'it_whitelabel') {
            if (opt.textContent !== desiredWlLabel) {
              opt.textContent = desiredWlLabel;
            }
          } else if (containsParentBrand(opt.value) || containsParentBrand(opt.textContent)) {
            opt.remove();
          }
        });
      }

      const newMatterSelect = document.getElementById('fd-new-matter-entity');
      if (newMatterSelect) {
        Array.from(newMatterSelect.options).forEach(function (opt) {
          if (opt.value === 'FieldIT-WhiteLabel' || opt.value === 'it_whitelabel') {
            if (opt.textContent !== desiredWlLabel) {
              opt.textContent = desiredWlLabel;
            }
          } else if (containsParentBrand(opt.value) || containsParentBrand(opt.textContent)) {
            opt.remove();
          }
        });
      }

      const portfolioChips = document.getElementById('fd-portfolio-entity-chips');
      if (portfolioChips) {
        Array.from(portfolioChips.querySelectorAll('button')).forEach(function (btn) {
          const ent = (btn.dataset && (btn.dataset.filterEntity || btn.dataset.entity)) || '';
          if (ent === 'FieldIT-WhiteLabel' || ent === 'it_whitelabel') {
            if (btn.textContent !== brandName) btn.textContent = brandName;
          } else if (containsParentBrand(btn.textContent) || containsParentBrand(ent)) {
            btn.remove();
          }
        });
      }

      [
        document.querySelector('header'),
        document.querySelector('main'),
        document.getElementById('active-resume-card'),
        document.getElementById('recent-matters-list'),
        document.getElementById('active-entity-readout'),
        document.getElementById('json-preview-00'),
        document.getElementById('drawer-json-content'),
        document.getElementById('fd-new-matter-modal')
      ].forEach(scrubNodeText);
    }

    enforceDynamicWhiteLabelIsolation();

    if (typeof MutationObserver === 'function' && !document.body.dataset.wlBodyObserved) {
      document.body.dataset.wlBodyObserved = 'true';
      const obsOpts = { childList: true, subtree: true, characterData: true };
      const obs = new MutationObserver(function () {
        obs.disconnect();
        try {
          enforceDynamicWhiteLabelIsolation();
        } finally {
          obs.observe(document.body, obsOpts);
        }
      });
      obs.observe(document.body, obsOpts);
    }
  }

  function getActiveTenantSlug() {
    try {
      const params = new URLSearchParams(window.location.search);
      const fromUrl = (params.get('tenant') || '').trim().toLowerCase();
      if (fromUrl) return fromUrl;
    } catch (err) {
      console.warn('[flightdeck-branding] URL tenant param parse failed:', err);
    }
    try {
      const dsSlug = (document.documentElement && document.documentElement.dataset && document.documentElement.dataset.tenantSlug) || '';
      if (dsSlug.trim()) return dsSlug.trim().toLowerCase();
    } catch (err) {
      console.warn('[flightdeck-branding] dataset tenantSlug read failed:', err);
    }
    try {
      const host = (window.location && window.location.hostname ? window.location.hostname : '').toLowerCase();
      const hostMatch = host.match(/^([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.fieldit\.app$/);
      if (hostMatch && hostMatch[1]) return hostMatch[1];
    } catch (err) {
      console.warn('[flightdeck-branding] hostname tenant match failed:', err);
    }
    try {
      return (localStorage.getItem(activeTenantStorageKey()) || '').trim().toLowerCase();
    } catch (_) {
      return '';
    }
  }

  function setActiveTenantSlug(slug) {
    try {
      if (slug) {
        localStorage.setItem(activeTenantStorageKey(), String(slug).trim().toLowerCase());
      } else {
        localStorage.removeItem(activeTenantStorageKey());
      }
    } catch (err) {
      console.warn('[flightdeck-branding] unable to persist active tenant slug:', err);
    }
  }

  function draftKeyForTenant(slug) {
    return getDraftBrandKey(slug) || draftStorageKey(slug);
  }

  function getDraftBrandKey(slugOrDraft) {
    let rawSlug = '';
    if (typeof slugOrDraft === 'string') {
      rawSlug = slugOrDraft;
    } else if (slugOrDraft && typeof slugOrDraft === 'object' && typeof slugOrDraft.slug === 'string') {
      rawSlug = slugOrDraft.slug;
    }
    const resolved = String(rawSlug || getActiveTenantSlug() || '').trim().toLowerCase().replace(/[^a-z0-9-]/g, '');
    return resolved ? (DRAFT_BRAND_PREFIX + resolved) : '';
  }

  function loadLocalDraft(slug) {
    try {
      const key = getDraftBrandKey(slug);
      if (!key) return null;
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    } catch (_) {
      return null;
    }
  }

  function saveLocalDraft(draft, slug) {
    try {
      const key = getDraftBrandKey(slug || draft);
      if (!key) return false;
      localStorage.setItem(key, JSON.stringify(draft));
      return true;
    } catch (err) {
      console.warn('[flightdeck-branding] unable to save local brand draft:', err);
      return false;
    }
  }

  function clearLocalDraft(slug) {
    try {
      const targetSlug = String(slug !== undefined && slug !== null ? slug : getActiveTenantSlug()).trim().toLowerCase();
      localStorage.removeItem(draftStorageKey(targetSlug));
      const lastSlug = (localStorage.getItem(LAST_DRAFT_SLUG_KEY) || '').trim().toLowerCase();
      if (!targetSlug || lastSlug === targetSlug) {
        localStorage.removeItem(LAST_DRAFT_SLUG_KEY);
      }
      const rawLegacy = localStorage.getItem(DRAFT_BRAND_KEY);
      if (rawLegacy) {
        const parsed = JSON.parse(rawLegacy);
        const legacySlug = String((parsed && parsed.slug) || '').trim().toLowerCase();
        if (!targetSlug || legacySlug === targetSlug) {
          localStorage.removeItem(DRAFT_BRAND_KEY);
        }
      }
    } catch (err) {
      console.warn('[flightdeck-branding] unable to clear local brand draft:', err);
    }
  }

  function scrubElementAttrs(el, brandName) {
    if (!el || typeof el.getAttribute !== 'function' || typeof el.setAttribute !== 'function') return;
    const re = new RegExp(PARENT_BRAND_RE.source, 'gi');
    ['title', 'aria-label', 'placeholder'].forEach(function (attr) {
      const val = el.getAttribute(attr);
      if (val && PARENT_BRAND_RE.test(val)) {
        el.setAttribute(attr, val.replace(re, brandName));
      }
    });
  }

  function scrubElementValue(el, brandName, re) {
    if (!el || typeof el.value !== 'string') return;
    const tag = String(el.tagName || '').toUpperCase();
    if (tag !== 'INPUT' && tag !== 'TEXTAREA') return;
    if (tag === 'INPUT' && String(el.type || '').toLowerCase() === 'file') return;
    if (el.value && PARENT_BRAND_RE.test(el.value)) {
      el.value = el.value.replace(re, brandName);
    }
  }

  function scrubContainerForBrand(rootEl, brandName) {
    if (!rootEl) return;
    const re = new RegExp(PARENT_BRAND_RE.source, 'gi');
    const walker = document.createTreeWalker(rootEl, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = walker.nextNode())) {
      if (node.parentElement && node.parentElement.tagName === 'SCRIPT') continue;
      if (node.nodeValue && PARENT_BRAND_RE.test(node.nodeValue)) {
        node.nodeValue = node.nodeValue.replace(re, brandName);
      }
    }
    scrubElementAttrs(rootEl, brandName);
    scrubElementValue(rootEl, brandName, re);
    if (typeof rootEl.querySelectorAll === 'function') {
      Array.from(rootEl.querySelectorAll('[title],[aria-label],[placeholder]')).forEach(function (el) {
        scrubElementAttrs(el, brandName);
      });
      Array.from(rootEl.querySelectorAll('input,textarea')).forEach(function (el) {
        scrubElementValue(el, brandName, re);
      });
    }
  }

  function hydrateBrandingStudioChrome(kit) {
    if (!kit || !kit.identity) return;
    applyBrandTokens(kit);
    const ident = kit.identity;
    const svgs = kit.generated_svgs || {};
    const brandName = ident.brand_name || 'Partner Workspace';
    document.title = 'Branding Studio — ' + brandName;
    if (svgs.favicon) applyFavicon(svgs.favicon);

    const studioTitle = document.querySelector('[data-brand-slot="studio-title"], [data-brand-slot="topbar-title"]');
    if (studioTitle) {
      studioTitle.textContent = brandName.toUpperCase() + ' BRAND STUDIO';
    }
    const studioFooter = document.querySelector('[data-brand-slot="studio-footer"]');
    if (studioFooter) {
      studioFooter.textContent = ident.footer_label || (brandName + ' · Isolated White-Label Workspace');
    }
    if (isTenantSubdomainHost()) {
      function scrubStudioDom() {
        [
          document.querySelector('header'),
          document.querySelector('main'),
          document.querySelector('footer')
        ].forEach(function (el) { scrubContainerForBrand(el, brandName); });
      }
      scrubStudioDom();
      if (typeof MutationObserver === 'function' && document.body && !document.body.dataset.wlBodyObserved) {
        document.body.dataset.wlBodyObserved = 'true';
        const obsOpts = { childList: true, subtree: true, characterData: true };
        const obs = new MutationObserver(function () {
          obs.disconnect();
          try {
            scrubStudioDom();
          } finally {
            obs.observe(document.body, obsOpts);
          }
        });
        obs.observe(document.body, obsOpts);
      }
    }
  }
  function normalizePublicBrandJson(meta, fallbackSlug) {
    if (!meta || typeof meta !== 'object') return null;
    const brandName = meta.display_name || meta.brand_name || 'Operations Partner';
    const slug = meta.subdomain_slug || meta.slug || fallbackSlug || '';
    return {
      slug: slug,
      white_label: meta.white_label !== false,
      identity: {
        brand_name: brandName,
        workspace_title: meta.workspace_title || 'OPERATIONS COMMAND',
        tagline: meta.tagline || 'Deterministic Engineering Pipeline',
        footer_label: meta.issuer_line || (brandName + ' · Private Workspace'),
        support_label: meta.support_label || ''
      },
      tokens: {
        bg_canvas: meta.background || '#0B0A10',
        bg_panel: meta.panel || '#0F172A',
        accent_primary: meta.primary || '#00F2FF',
        accent_secondary: meta.accent || '#D030F0',
        border_hairline: meta.border || '#1E293B',
        text_primary: meta.masthead_text || meta.text || '#F8FAFC',
        text_muted: meta.muted || '#94A3B8',
        font_body: meta.font_body || 'Inter'
      },
      visuals: {
        asset_urls: meta.logo_url ? { mark: meta.logo_url, logo: meta.logo_url } : {}
      },
      generated_svgs: {}
    };
  }

  function hydrateActiveTenantIfPresent() {
    const slug = getActiveTenantSlug();
    const isStudio = Boolean(document.body && document.body.dataset && document.body.dataset.brandingStudio);
    const applyFn = isStudio ? hydrateBrandingStudioChrome : hydrateWhiteLabelLaunchpad;
    const tenantSubdomain = isTenantSubdomainHost();
    if (!slug) {
      if (tenantSubdomain && !isStudio) {
        ensureFailClosedCurtain('error');
      } else {
        removeFailClosedCurtain();
      }
      return Promise.resolve(null);
    }
    if (tenantSubdomain && !isStudio) {
      ensureFailClosedCurtain('pending');
    }

    const requestKit = (typeof window.apiFetch === 'function'
      ? Promise.resolve()
          .then(function () {
            return window.apiFetch('/api/tenants/' + encodeURIComponent(slug) + '/brand');
          })
          .then(function (res) { return res && res.ok ? res.data : null; })
      : Promise.resolve()
          .then(function () {
            return fetch('/api/tenants/' + encodeURIComponent(slug) + '/brand');
          })
          .then(function (r) { return r && r.ok ? r.json() : null; })
    ).catch(function () { return null; });

    return requestKit
      .then(function (kit) {
        if (kit && kit.white_label) {
          applyFn(kit);
          removeFailClosedCurtain();
          return kit;
        }
        return Promise.resolve()
          .then(function () { return fetch('/brand.json'); })
          .then(function (r) { return r && r.ok ? r.json() : null; })
          .then(function (meta) {
            const normalized = normalizePublicBrandJson(meta, slug);
            if (normalized && normalized.white_label) {
              applyFn(normalized);
              removeFailClosedCurtain();
              return normalized;
            }
            return null;
          })
          .catch(function () { return null; });
      })
      .then(function (resolved) {
        if (resolved) return resolved;
        const draft = loadLocalDraft(slug);
        if (draft && draft.slug === slug && draft.white_label) {
          applyFn(draft);
          removeFailClosedCurtain();
          return draft;
        }
        if (tenantSubdomain && !isStudio) {
          ensureFailClosedCurtain('error');
        } else if (isStudio) {
          removeFailClosedCurtain();
        }
        return null;
      });
  }

  window.FlightDeckBranding = {
    ACTIVE_TENANT_KEY: ACTIVE_TENANT_KEY,
    ACTIVE_TENANT_PREFIX: ACTIVE_TENANT_PREFIX,
    DRAFT_BRAND_KEY: DRAFT_BRAND_KEY,
    DRAFT_BRAND_PREFIX: DRAFT_BRAND_PREFIX,
    activeTenantStorageKey: activeTenantStorageKey,
    draftStorageKey: draftStorageKey,
    draftKeyForTenant: draftKeyForTenant,
    containsParentBrand: containsParentBrand,
    isTenantSubdomainHost: isTenantSubdomainHost,
    svgToDataUri: svgToDataUri,
    contrastRatio: contrastRatio,
    bestAccessibleFg: bestAccessibleFg,
    mixHex: mixHex,
    applyBrandTokens: applyBrandTokens,
    applyFavicon: applyFavicon,
    hydrateWhiteLabelLaunchpad: hydrateWhiteLabelLaunchpad,
    hydrateBrandingStudioChrome: hydrateBrandingStudioChrome,
    getActiveTenantSlug: getActiveTenantSlug,
    setActiveTenantSlug: setActiveTenantSlug,
    getDraftBrandKey: getDraftBrandKey,
    loadLocalDraft: loadLocalDraft,
    saveLocalDraft: saveLocalDraft,
    clearLocalDraft: clearLocalDraft,
    hydrateActiveTenantIfPresent: hydrateActiveTenantIfPresent
  };

  if (isTenantSubdomainHost()) {
    ensureFailClosedCurtain('pending');
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () {
      hydrateActiveTenantIfPresent();
    });
  } else {
    hydrateActiveTenantIfPresent();
  }
})();
