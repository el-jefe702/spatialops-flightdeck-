/* Interactive controller for White-Label Branding Onboarding Studio (/branding.html) */
(function () {
  'use strict';

  const FB = window.FlightDeckBranding;
  if (!FB) return;

  const DEFAULT_STUDIO_STATE = {
    slug: 'apex-field',
    identity: {
      brand_name: 'Apex Field Systems',
      workspace_title: 'OPERATIONS COMMAND',
      tagline: 'Deterministic Field Engineering · Isolated Partner Dispatch',
      domain: 'ops.apexfield.example',
      footer_label: 'Apex Field Systems · Private White-Label Workspace',
      support_label: 'noc@apexfield.example'
    },
    theme: {
      preset_id: 'arctic-telemetry',
      canvas: '#0B0D14',
      surface: '#111827',
      primary: '#38BDF8',
      secondary: '#818CF8',
      font_display: 'Space Grotesk',
      font_body: 'Inter',
      font_mono: 'JetBrains Mono'
    },
    visuals: {
      emblem_style: 'compass-grid',
      backdrop_style: 'coordinate-grid'
    },
    generative: {
      consent: false,
      model: 'gemini-2.5-flash-image',
      drafts: {}
    },
    publish: {
      slug: 'apex-field',
      status: 'unpublished',
      subdomain_url: 'https://apex-field.fieldit.app',
      sha256: null,
      published_at: null,
      publishing: false
    }
  };

  const DEFAULT_ASSET_STATUS_LABELS = {
    mark: 'Using generated geometric SVG emblem',
    logo: 'Using generated SVG wordmark',
    hero_graphic: 'Using generated schematic SVG backdrop'
  };
  const DEFAULT_ASSET_STATUS = DEFAULT_ASSET_STATUS_LABELS;

  const state = {
    slug: DEFAULT_STUDIO_STATE.slug,
    identity: Object.assign({}, DEFAULT_STUDIO_STATE.identity),
    theme: Object.assign({}, DEFAULT_STUDIO_STATE.theme),
    visuals: Object.assign({}, DEFAULT_STUDIO_STATE.visuals),
    latestKit: null,
    localAssetUrls: {},
    presets: [],
    emblemStyles: ['compass-grid', 'hex-frame', 'precision-monogram', 'orbital-aperture', 'isometric-cube'],
    backdropStyles: ['coordinate-grid', 'blueprint-datum', 'circuit-matrix'],
    generative: {
      consent: DEFAULT_STUDIO_STATE.generative.consent,
      model: DEFAULT_STUDIO_STATE.generative.model,
      drafts: {}
    },
    publish: Object.assign({}, DEFAULT_STUDIO_STATE.publish)
  };

  let previewTimer = null;
  let generativeStatusTimer = null;
  let generativeStatusSeq = 0;

  function $(id) {
    return document.getElementById(id);
  }

  function getActiveMatterParam() {
    try {
      const params = new URLSearchParams(window.location.search || '');
      return (params.get('matter_id') || params.get('matter') || '').trim();
    } catch (_) {
      return '';
    }
  }

  function syncMatterNavLinks() {
    const mid = getActiveMatterParam();
    if (!mid) return;
    const ret = $('btn-return-launchpad');
    if (ret) ret.href = '/?matter_id=' + encodeURIComponent(mid);
    const tma = $('btn-open-tma');
    if (tma) tma.href = '/tma.html?matter=' + encodeURIComponent(mid);
  }

  function showStatus(msg, isError) {
    const banner = $('brand-status-banner');
    if (!banner) return;
    banner.hidden = false;
    banner.textContent = msg;
    banner.style.borderColor = isError ? '#FF5449' : '#00F2FF';
    banner.style.color = isError ? '#FCA5A5' : '#C4FAFF';
  }

  function hideStatus() {
    const banner = $('brand-status-banner');
    if (banner) banner.hidden = true;
  }

  function buildSubdomainUrl(slug) {
    const clean = String(slug || '').trim().toLowerCase();
    return clean ? ('https://' + clean + '.fieldit.app') : '';
  }

  function renderPublishStatus(publishInfo, slugOverride) {
    const slug = String(slugOverride || (publishInfo && (publishInfo.subdomain_slug || publishInfo.slug)) || state.slug || '').trim().toLowerCase();
    const rawStatus = String((publishInfo && (publishInfo.publish_status || publishInfo.status)) || state.publish.status || 'unpublished').toLowerCase();
    const status = (rawStatus === 'published' || rawStatus === 'stale') ? rawStatus : 'unpublished';
    const subdomainUrl = (publishInfo && publishInfo.subdomain_url) || buildSubdomainUrl(slug);

    state.publish.slug = slug;
    state.publish.status = status;
    state.publish.subdomain_url = subdomainUrl;
    if (publishInfo && Object.prototype.hasOwnProperty.call(publishInfo, 'sha256')) {
      state.publish.sha256 = publishInfo.sha256 || null;
    }
    if (publishInfo && Object.prototype.hasOwnProperty.call(publishInfo, 'published_at')) {
      state.publish.published_at = publishInfo.published_at || null;
    }

    const pill = $('subdomain-publish-pill');
    const pillText = $('subdomain-publish-pill-text');
    if (pill) {
      pill.dataset.publishStatus = status;
      pill.className = 'fd-publish-pill ' + (status === 'published' ? 'is-published' : (status === 'stale' ? 'is-stale' : 'is-unpublished'));
      if (state.publish.published_at) {
        pill.title = 'Last published: ' + state.publish.published_at + (state.publish.sha256 ? (' · SHA-256 ' + String(state.publish.sha256).slice(0, 12)) : '');
      } else {
        pill.title = 'Subdomain bundle has not been published yet.';
      }
    }
    if (pillText) {
      pillText.textContent = status === 'published'
        ? 'Published'
        : (status === 'stale' ? 'Unpublished changes' : 'Unpublished');
    }

    const link = $('subdomain-live-link');
    if (link) {
      if (subdomainUrl) {
        link.hidden = false;
        link.href = subdomainUrl;
        const isLive = status === 'published' || status === 'stale';
        link.textContent = isLive ? (subdomainUrl + ' ↗') : subdomainUrl;
        link.className = 'fd-subdomain-link ' + (isLive ? 'is-live' : 'is-inactive');
        link.setAttribute('aria-label', isLive ? ('Open live subdomain ' + subdomainUrl) : ('Target subdomain ' + subdomainUrl + ' (not yet published)'));
      } else {
        link.hidden = true;
      }
    }

    const btn = $('btn-publish-subdomain');
    if (btn) {
      btn.disabled = Boolean(state.publish.publishing);
      btn.textContent = state.publish.publishing ? 'Publishing…' : 'Publish Subdomain';
    }
  }

  function syncAssetStatusLabels(kit) {
    const assetUrls = (kit && kit.visuals && kit.visuals.asset_urls) || {};
    ['mark', 'logo', 'hero_graphic'].forEach(function (slot) {
      const stEl = $('asset-status-' + slot);
      if (!stEl) return;
      const url = assetUrls[slot];
      if (url && typeof url === 'string' && url.trim()) {
        stEl.textContent = 'Custom asset active: ' + url.split('?')[0];
      } else {
        stEl.textContent = DEFAULT_ASSET_STATUS_LABELS[slot];
      }
    });
  }

  function applyKitToState(kit) {
    if (!kit || typeof kit !== 'object') return false;
    const nextSlug = typeof kit.slug === 'string' ? kit.slug.trim().toLowerCase() : state.slug;
    const nextIdentity = Object.assign({}, DEFAULT_STUDIO_STATE.identity, kit.identity || {});
    if (FB.containsParentBrand(nextSlug) || FB.containsParentBrand(JSON.stringify(nextIdentity))) {
      return false;
    }
    state.slug = nextSlug;
    state.identity = nextIdentity;
    state.theme = Object.assign({}, DEFAULT_STUDIO_STATE.theme, kit.theme || {});
    state.visuals = {
      emblem_style: (kit.visuals && kit.visuals.emblem_style) || DEFAULT_STUDIO_STATE.visuals.emblem_style,
      backdrop_style: (kit.visuals && kit.visuals.backdrop_style) || DEFAULT_STUDIO_STATE.visuals.backdrop_style
    };
    writeStateIntoForm();
    syncAssetStatusLabels(kit);
    return true;
  }

  function resetToNewTenant() {
    if (generativeStatusTimer) {
      clearTimeout(generativeStatusTimer);
      generativeStatusTimer = null;
    }
    generativeStatusSeq += 1;

    state.slug = DEFAULT_STUDIO_STATE.slug;
    state.identity = Object.assign({}, DEFAULT_STUDIO_STATE.identity);
    state.theme = Object.assign({}, DEFAULT_STUDIO_STATE.theme);
    state.visuals = Object.assign({}, DEFAULT_STUDIO_STATE.visuals);
    state.latestKit = null;
    state.localAssetUrls = {};
    state.generative = {
      consent: DEFAULT_STUDIO_STATE.generative.consent,
      model: DEFAULT_STUDIO_STATE.generative.model,
      drafts: {}
    };
    state.publish = Object.assign({}, DEFAULT_STUDIO_STATE.publish);

    const promptInput = $('gen-prompt-input');
    if (promptInput) promptInput.value = '';
    ['mark', 'logo', 'hero_graphic'].forEach(function (slot) {
      const input = $('upload-' + slot);
      if (input) input.value = '';
    });

    writeStateIntoForm();
    syncAssetStatusLabels(null);
    renderGenerativePanel();
    renderPublishStatus(state.publish, state.slug);
    renderLivePreview({
      slug: state.slug,
      identity: Object.assign({}, state.identity),
      tokens: {},
      visuals: { asset_urls: {} },
      generated_svgs: {}
    });
    state.latestKit = null;
    fetchPreview();
    loadGenerativeStatus(state.slug);
  }

  function withBusyButtons(buttonIds, busyLabel, taskFn) {
    const entries = (Array.isArray(buttonIds) ? buttonIds : [buttonIds])
      .map(function (id) { return $(id); })
      .filter(Boolean)
      .map(function (btn, idx) {
        return {
          btn: btn,
          idx: idx,
          origDisabled: Boolean(btn.disabled),
          origLabel: btn.textContent,
          origAriaDisabled: btn.getAttribute('aria-disabled')
        };
      });

    entries.forEach(function (entry) {
      entry.btn.disabled = true;
      entry.btn.setAttribute('aria-busy', 'true');
      entry.btn.setAttribute('aria-disabled', 'true');
      const nextLabel = typeof busyLabel === 'object' && busyLabel !== null
        ? busyLabel[entry.btn.id]
        : (entry.idx === 0 ? busyLabel : null);
      if (nextLabel) {
        entry.btn.textContent = nextLabel;
      }
    });

    function restore() {
      entries.forEach(function (entry) {
        entry.btn.disabled = entry.origDisabled;
        entry.btn.removeAttribute('aria-busy');
        if (entry.origAriaDisabled === null) {
          entry.btn.removeAttribute('aria-disabled');
        } else {
          entry.btn.setAttribute('aria-disabled', entry.origAriaDisabled);
        }
        entry.btn.textContent = entry.origLabel;
      });
    }

    let result;
    try {
      result = taskFn();
    } catch (err) {
      restore();
      return Promise.reject(err);
    }
    return Promise.resolve(result).finally(restore);
  }

  function activateTab(target) {
    if (!target) return;
    const tabs = Array.from(document.querySelectorAll('.fd-brand-tab[data-tab]'));
    tabs.forEach(function (t) {
      const active = t.dataset.tab === target;
      t.classList.toggle('is-active', active);
      t.setAttribute('aria-selected', String(active));
      const panel = $('panel-' + t.dataset.tab);
      if (panel) panel.hidden = !active;
    });
  }
  function wireTabs() {
    const tabs = Array.from(document.querySelectorAll('.fd-brand-tab[data-tab]'));
    tabs.forEach(function (tab) {
      tab.addEventListener('click', function () {
        activateTab(tab.dataset.tab);
      });
    });

    const stepBtns = Array.from(document.querySelectorAll('[data-step-target]'));
    stepBtns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        activateTab(btn.dataset.stepTarget);
      });
    });
  }

  function readFormIntoState() {
    state.identity.brand_name = ($('input-brand-name').value || '').trim();
    state.slug = ($('input-slug').value || '').trim().toLowerCase();
    state.identity.workspace_title = ($('input-workspace-title').value || '').trim();
    state.identity.domain = ($('input-domain').value || '').trim().toLowerCase();
    state.identity.tagline = ($('input-tagline').value || '').trim();
    state.identity.footer_label = ($('input-footer-label').value || '').trim();
    state.identity.support_label = ($('input-support-label').value || '').trim();
    state.theme.primary = ($('hex-primary').value || '#38BDF8').trim().toUpperCase();
    state.theme.secondary = ($('hex-secondary').value || '#818CF8').trim().toUpperCase();
    state.theme.canvas = ($('hex-canvas').value || '#0B0D14').trim().toUpperCase();
    state.theme.surface = ($('hex-surface').value || '#111827').trim().toUpperCase();
    state.theme.font_display = $('select-font-display').value || 'Space Grotesk';
    state.theme.font_body = $('select-font-body').value || 'Inter';
  }

  function writeStateIntoForm() {
    $('input-brand-name').value = state.identity.brand_name || '';
    $('input-slug').value = state.slug || '';
    $('input-workspace-title').value = state.identity.workspace_title || '';
    $('input-domain').value = state.identity.domain || '';
    $('input-tagline').value = state.identity.tagline || '';
    $('input-footer-label').value = state.identity.footer_label || '';
    $('input-support-label').value = state.identity.support_label || '';

    syncColorInputs('primary', state.theme.primary);
    syncColorInputs('secondary', state.theme.secondary);
    syncColorInputs('canvas', state.theme.canvas);
    syncColorInputs('surface', state.theme.surface);

    $('select-font-display').value = state.theme.font_display || 'Space Grotesk';
    $('select-font-body').value = state.theme.font_body || 'Inter';
    renderStyleChips();
    renderPresetCards();
  }

  function syncColorInputs(key, hex) {
    const clean = /^#[0-9A-Fa-f]{6}$/.test(hex || '') ? hex.toUpperCase() : '#38BDF8';
    const picker = $('color-' + key);
    const text = $('hex-' + key);
    if (picker) picker.value = clean;
    if (text) text.value = clean;
  }

  function renderPresetCards() {
    const grid = $('preset-cards-grid');
    if (!grid) return;
    grid.textContent = '';
    state.presets.forEach(function (preset) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'fd-preset-card' + (state.theme.preset_id === preset.id ? ' is-active' : '');
      btn.dataset.presetId = preset.id;

      const row = document.createElement('div');
      row.className = 'fd-swatch-row';
      [preset.canvas, preset.surface, preset.primary, preset.secondary].forEach(function (c) {
        const dot = document.createElement('span');
        dot.className = 'fd-swatch-dot';
        dot.style.backgroundColor = c;
        row.appendChild(dot);
      });

      const title = document.createElement('span');
      title.className = 'font-display text-xs font-bold text-[#F8FAFC]';
      title.textContent = preset.name;

      const desc = document.createElement('span');
      desc.className = 'font-mono text-[10px] text-[#94A3B8]';
      desc.textContent = preset.emblem_style;

      btn.appendChild(row);
      btn.appendChild(title);
      btn.appendChild(desc);

      btn.addEventListener('click', function () {
        state.theme.preset_id = preset.id;
        state.theme.canvas = preset.canvas;
        state.theme.surface = preset.surface;
        state.theme.primary = preset.primary;
        state.theme.secondary = preset.secondary;
        state.visuals.emblem_style = preset.emblem_style;
        state.visuals.backdrop_style = preset.backdrop_style;
        writeStateIntoForm();
        schedulePreview();
      });

      grid.appendChild(btn);
    });
  }

  function renderStyleChips() {
    const embWrap = $('emblem-style-chips');
    if (embWrap) {
      embWrap.textContent = '';
      state.emblemStyles.forEach(function (st) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'fd-style-chip' + (state.visuals.emblem_style === st ? ' is-active' : '');
        btn.textContent = st;
        btn.setAttribute('aria-pressed', String(state.visuals.emblem_style === st));
        btn.addEventListener('click', function () {
          state.visuals.emblem_style = st;
          renderStyleChips();
          schedulePreview();
        });
        embWrap.appendChild(btn);
      });
    }

    const bgWrap = $('backdrop-style-chips');
    if (bgWrap) {
      bgWrap.textContent = '';
      state.backdropStyles.forEach(function (st) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'fd-style-chip' + (state.visuals.backdrop_style === st ? ' is-active' : '');
        btn.textContent = st;
        btn.setAttribute('aria-pressed', String(state.visuals.backdrop_style === st));
        btn.addEventListener('click', function () {
          state.visuals.backdrop_style = st;
          renderStyleChips();
          schedulePreview();
        });
        bgWrap.appendChild(btn);
      });
    }
  }

  function renderWcagChecks(wcag) {
    const pill = $('wcag-summary-pill');
    const grid = $('wcag-checks-grid');
    if (!wcag || !grid) return;

    if (pill) {
      pill.textContent = wcag.passes_aa ? 'ALL CHECKS PASS AA' : 'CONTRAST WARNING';
      pill.className = 'fd-wcag-badge ' + (wcag.passes_aa ? 'is-pass' : 'is-fail');
    }

    grid.textContent = '';
    (wcag.checks || []).forEach(function (chk) {
      const item = document.createElement('div');
      item.className = 'fd-wcag-item';

      const lbl = document.createElement('span');
      lbl.className = 'text-[#CBD5E1] truncate';
      lbl.textContent = chk.label;

      const badge = document.createElement('span');
      badge.className = 'fd-wcag-badge ' + (chk.pass_aa ? 'is-pass' : 'is-fail');
      badge.textContent = chk.ratio + ':1 ' + chk.grade;

      item.appendChild(lbl);
      item.appendChild(badge);
      grid.appendChild(item);
    });
  }

  function escapeXml(str) {
    return String(str || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&apos;');
  }

  function safeHex(hex, fallback) {
    const clean = String(hex || '').trim();
    return /^#[0-9A-Fa-f]{6}$/.test(clean) ? clean.toUpperCase() : fallback;
  }

  function brandInitials(name) {
    const words = String(name || 'WL')
      .replace(/[^A-Za-z0-9\s]+/g, ' ')
      .trim()
      .split(/\s+/)
      .filter(Boolean);
    if (!words.length) return 'WL';
    if (words.length === 1) return words[0].slice(0, 2).toUpperCase();
    return (words[0][0] + words[1][0]).toUpperCase();
  }

  function buildProceduralEmblemSvg(style, primary, secondary, canvas, brandName, size) {
    const p = safeHex(primary, '#38BDF8');
    const s = safeHex(secondary, '#818CF8');
    const bg = safeHex(canvas, '#0B0D14');
    const dim = size || 64;
    let body = '';

    if (style === 'hex-frame') {
      body =
        '<polygon points="32,6 54,19 54,45 32,58 10,45 10,19" fill="none" stroke="' + p + '" stroke-width="2.2"/>' +
        '<polygon points="32,14 47,23 47,41 32,50 17,41 17,23" fill="' + p + '" fill-opacity="0.14" stroke="' + s + '" stroke-width="1.5"/>' +
        '<circle cx="32" cy="32" r="4.5" fill="' + p + '"/>';
    } else if (style === 'precision-monogram') {
      const mono = escapeXml(brandInitials(brandName));
      body =
        '<rect x="7" y="7" width="50" height="50" rx="6" fill="' + bg + '" stroke="' + p + '" stroke-width="2"/>' +
        '<path d="M13 13h7M51 13h-7M13 51h7M51 51h-7" stroke="' + s + '" stroke-width="1.5"/>' +
        '<text x="32" y="39" text-anchor="middle" fill="' + p + '" font-family="Space Grotesk, sans-serif" font-size="22" font-weight="700" letter-spacing="1">' + mono + '</text>';
    } else if (style === 'orbital-aperture') {
      body =
        '<circle cx="32" cy="32" r="24" fill="none" stroke="' + p + '" stroke-width="1.8" stroke-dasharray="6 4"/>' +
        '<ellipse cx="32" cy="32" rx="22" ry="10" fill="none" stroke="' + s + '" stroke-width="1.6" transform="rotate(-30 32 32)"/>' +
        '<ellipse cx="32" cy="32" rx="22" ry="10" fill="none" stroke="' + p + '" stroke-width="1.6" transform="rotate(30 32 32)"/>' +
        '<circle cx="32" cy="32" r="5" fill="' + p + '"/>';
    } else if (style === 'isometric-cube') {
      body =
        '<polygon points="32,8 54,20 32,32 10,20" fill="' + p + '" fill-opacity="0.22" stroke="' + p + '" stroke-width="1.8"/>' +
        '<polygon points="10,20 32,32 32,56 10,44" fill="' + s + '" fill-opacity="0.18" stroke="' + s + '" stroke-width="1.8"/>' +
        '<polygon points="54,20 32,32 32,56 54,44" fill="' + p + '" fill-opacity="0.1" stroke="' + p + '" stroke-width="1.8"/>';
    } else {
      // compass-grid (default)
      body =
        '<circle cx="32" cy="32" r="24" fill="none" stroke="' + p + '" stroke-width="1.5" stroke-dasharray="3 3"/>' +
        '<circle cx="32" cy="32" r="16" fill="none" stroke="' + p + '" stroke-width="2"/>' +
        '<polygon points="32,10 38,32 32,54 26,32" fill="' + p + '" fill-opacity="0.24" stroke="' + p + '" stroke-width="1.6"/>' +
        '<line x1="10" y1="32" x2="54" y2="32" stroke="' + s + '" stroke-width="1.5"/>' +
        '<circle cx="32" cy="32" r="3.5" fill="' + p + '"/>';
    }

    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="' + dim + '" height="' + dim + '">' + body + '</svg>';
  }

  function buildProceduralCardMotifSvg(primary, secondary) {
    const p = safeHex(primary, '#38BDF8');
    const s = safeHex(secondary, '#818CF8');
    return (
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 16" width="400" height="16" preserveAspectRatio="none">' +
      '<line x1="0" y1="8" x2="400" y2="8" stroke="' + p + '" stroke-opacity="0.45" stroke-width="1.2" stroke-dasharray="5 5"/>' +
      '<rect x="0" y="5" width="44" height="6" rx="1" fill="' + p + '" fill-opacity="0.5"/>' +
      '<polygon points="56,3 65,8 56,13" fill="' + p + '"/>' +
      '<rect x="176" y="5" width="32" height="6" rx="1" fill="' + s + '" fill-opacity="0.75"/>' +
      '<circle cx="384" cy="8" r="3" fill="' + p + '"/>' +
      '</svg>'
    );
  }

  function buildProceduralWordmarkSvg(brandName, primary, secondary, textPrimary) {
    const p = safeHex(primary, '#38BDF8');
    const s = safeHex(secondary, '#818CF8');
    const fg = safeHex(textPrimary, '#F8FAFC');
    const safeTitle = escapeXml((brandName || 'PARTNER WORKSPACE').toUpperCase().slice(0, 28));
    return (
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 44" width="320" height="44">' +
      '<polygon points="22,6 36,22 22,38 8,22" fill="none" stroke="' + p + '" stroke-width="1.8"/>' +
      '<circle cx="22" cy="22" r="4.5" fill="' + p + '"/>' +
      '<line x1="3" y1="22" x2="12" y2="22" stroke="' + s + '" stroke-width="1.5"/>' +
      '<line x1="32" y1="22" x2="41" y2="22" stroke="' + s + '" stroke-width="1.5"/>' +
      '<text x="52" y="27" fill="' + fg + '" font-family="Space Grotesk, Inter, sans-serif" font-size="15" font-weight="700" letter-spacing="2.2">' + safeTitle + '</text>' +
      '</svg>'
    );
  }

  function buildProceduralBackdropSvg(style, primary, secondary) {
    const p = safeHex(primary, '#38BDF8');
    const s = safeHex(secondary, '#818CF8');
    if (style === 'blueprint-datum') {
      return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 140" width="320" height="140">' +
        '<defs><pattern id="bp" width="32" height="32" patternUnits="userSpaceOnUse">' +
        '<path d="M 32 0 L 0 0 0 32" fill="none" stroke="' + p + '" stroke-opacity="0.14" stroke-width="0.8"/>' +
        '<circle cx="0" cy="0" r="1.5" fill="' + s + '" fill-opacity="0.28"/>' +
        '</pattern></defs>' +
        '<rect width="320" height="140" fill="url(#bp)"/>' +
        '<line x1="0" y1="70" x2="320" y2="70" stroke="' + p + '" stroke-opacity="0.18" stroke-dasharray="4 4"/>' +
        '</svg>'
      );
    }
    if (style === 'circuit-matrix') {
      return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 140" width="320" height="140">' +
        '<path d="M0 28h72l14 14h64M320 34h-82l-16 16h-50M0 108h96l18-18h54M320 102h-76l-14-14h-46" fill="none" stroke="' + p + '" stroke-opacity="0.18" stroke-width="1.2"/>' +
        '<circle cx="150" cy="42" r="2.5" fill="' + s + '" fill-opacity="0.35"/>' +
        '<circle cx="168" cy="90" r="2.5" fill="' + p + '" fill-opacity="0.35"/>' +
        '</svg>'
      );
    }
    return (
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 120" width="240" height="120">' +
      '<defs><pattern id="cg" width="20" height="20" patternUnits="userSpaceOnUse">' +
      '<path d="M 20 0 L 0 0 0 20" fill="none" stroke="' + p + '" stroke-opacity="0.12" stroke-width="0.75"/>' +
      '</pattern></defs>' +
      '<rect width="240" height="120" fill="url(#cg)"/>' +
      '</svg>'
    );
  }

  function buildLocalWcagChecks(tokens) {
    const pairs = [
      { label: 'Body Text / Canvas', fg: tokens.text_primary, bg: tokens.bg_canvas, min: 4.5 },
      { label: 'Body Text / Surface', fg: tokens.text_primary, bg: tokens.bg_panel, min: 4.5 },
      { label: 'Primary Accent / Surface', fg: tokens.accent_primary, bg: tokens.bg_panel, min: 3.0 },
      { label: 'Button Label / Primary', fg: tokens.on_primary, bg: tokens.accent_primary, min: 4.5 }
    ];
    let allPass = true;
    const checks = pairs.map(function (pair) {
      const ratio = typeof FB.contrastRatio === 'function' ? FB.contrastRatio(pair.fg, pair.bg) : 7.0;
      const pass = ratio >= pair.min;
      if (!pass) allPass = false;
      return {
        label: pair.label,
        ratio: ratio.toFixed(2),
        pass_aa: pass,
        grade: ratio >= 7 ? 'AAA' : (pass ? 'AA' : 'FAIL')
      };
    });
    return { passes_aa: allPass, checks: checks };
  }

  function buildLocalFallbackKit(payload) {
    const theme = (payload && payload.theme) || state.theme;
    const ident = (payload && payload.identity) || state.identity;
    const visuals = (payload && payload.visuals) || state.visuals;
    const canvas = safeHex(theme.canvas, '#0B0D14');
    const surface = safeHex(theme.surface, '#111827');
    const primary = safeHex(theme.primary, '#38BDF8');
    const secondary = safeHex(theme.secondary, '#818CF8');
    const border = typeof FB.mixHex === 'function' ? FB.mixHex(surface, '#94A3B8', 0.22) : '#2F3B4D';
    const onPrimary = typeof FB.bestAccessibleFg === 'function' ? FB.bestAccessibleFg(primary) : '#0B0A10';
    const tokens = {
      bg_canvas: canvas,
      bg_panel: surface,
      border_hairline: border,
      accent_primary: primary,
      accent_secondary: secondary,
      text_primary: '#F8FAFC',
      text_secondary: '#CBD5E1',
      text_muted: '#94A3B8',
      on_primary: onPrimary,
      font_display: theme.font_display || 'Space Grotesk',
      font_body: theme.font_body || 'Inter',
      font_mono: theme.font_mono || 'JetBrains Mono'
    };
    const existingUrls = (state.latestKit && state.latestKit.visuals && state.latestKit.visuals.asset_urls) || {};
    const mergedUrls = Object.assign({}, existingUrls, state.localAssetUrls);
    const safeBrand = FB.containsParentBrand(ident.brand_name) ? 'Partner Workspace' : (ident.brand_name || 'Partner Workspace');
    return {
      slug: (payload && payload.slug) || state.slug || 'partner-preview',
      white_label: true,
      identity: Object.assign({}, ident, { brand_name: safeBrand }),
      theme: Object.assign({}, theme),
      tokens: tokens,
      visuals: {
        emblem_style: visuals.emblem_style || 'compass-grid',
        backdrop_style: visuals.backdrop_style || 'coordinate-grid',
        asset_urls: mergedUrls
      },
      generated_svgs: {
        favicon: buildProceduralEmblemSvg(visuals.emblem_style, primary, secondary, canvas, safeBrand, 24),
        emblem: buildProceduralEmblemSvg(visuals.emblem_style, primary, secondary, canvas, safeBrand, 64),
        card_motif: buildProceduralCardMotifSvg(primary, secondary),
        wordmark: buildProceduralWordmarkSvg(safeBrand, primary, secondary, tokens.text_primary),
        hero_backdrop: buildProceduralBackdropSvg(visuals.backdrop_style, primary, secondary)
      },
      wcag_contrast: buildLocalWcagChecks(tokens)
    };
  }

  function renderLivePreview(kit) {
    if (!kit) return;
    state.latestKit = kit;
    const frame = $('live-preview-frame');
    const tokens = kit.tokens || {};
    const ident = kit.identity || {};
    const svgs = kit.generated_svgs || {};
    const assetUrls = Object.assign({}, (kit.visuals && kit.visuals.asset_urls) || {}, state.localAssetUrls);

    if (frame) {
      frame.style.setProperty('--pv-canvas', tokens.bg_canvas || '#0B0D14');
      frame.style.setProperty('--pv-surface', tokens.bg_panel || '#111827');
      frame.style.setProperty('--pv-border', tokens.border_hairline || '#1E293B');
      frame.style.setProperty('--pv-primary', tokens.accent_primary || '#38BDF8');
      frame.style.setProperty('--pv-secondary', tokens.accent_secondary || '#818CF8');
      frame.style.setProperty('--pv-text', tokens.text_primary || '#F8FAFC');
      frame.style.setProperty('--pv-text-secondary', tokens.text_secondary || '#CBD5E1');
      frame.style.setProperty('--pv-muted', tokens.text_muted || '#94A3B8');
      frame.style.setProperty('--pv-on-primary', tokens.on_primary || '#0B0A10');
      frame.style.setProperty('--pv-font-display', "'" + (tokens.font_display || 'Space Grotesk') + "', sans-serif");
      frame.style.setProperty('--pv-font-body', "'" + (tokens.font_body || 'Inter') + "', sans-serif");
      frame.style.setProperty('--pv-font-mono', "'" + (tokens.font_mono || 'JetBrains Mono') + "', monospace");
    }

    const setText = function (id, val) {
      const el = $(id);
      if (el) el.textContent = val;
      return el;
    };
    setText('preview-slug-badge', kit.slug || state.slug);
    setText('pv-header-workspace', ident.workspace_title || 'OPERATIONS COMMAND');
    const headerBrand = setText('pv-header-brand', (ident.brand_name || 'PARTNER').toUpperCase());
    if (headerBrand) headerBrand.style.color = tokens.accent_primary || '#38BDF8';
    setText('pv-hero-title', ident.brand_name || 'Partner Workspace');
    setText('pv-hero-workspace', ident.workspace_title || 'OPERATIONS COMMAND');
    setText('pv-hero-tagline', ident.tagline || '');
    setText('pv-footer-label', ident.footer_label || '');
    setText('pv-support-label', ident.support_label || '');

    const toSvgDataUri = typeof FB.svgToDataUri === 'function'
      ? FB.svgToDataUri
      : function (svg) { return svg ? 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg) : ''; };

    const faviconImg = $('pv-favicon-img');
    if (faviconImg && svgs.favicon) faviconImg.src = toSvgDataUri(svgs.favicon);

    const emblemImg = $('pv-emblem-img');
    if (emblemImg) {
      emblemImg.src = assetUrls.mark || assetUrls.logo || toSvgDataUri(svgs.emblem || '');
    }

    const wordmarkImg = $('pv-wordmark-img');
    if (wordmarkImg) {
      wordmarkImg.src = assetUrls.logo || toSvgDataUri(svgs.wordmark || '');
    }

    const motifImg = $('pv-card-motif-img');
    if (motifImg && svgs.card_motif) {
      motifImg.src = toSvgDataUri(svgs.card_motif);
    }

    const heroBanner = $('pv-hero-banner');
    if (heroBanner) {
      const bgSrc = assetUrls.hero_graphic || toSvgDataUri(svgs.hero_backdrop || '');
      heroBanner.style.backgroundImage = bgSrc ? 'url("' + bgSrc + '")' : 'none';
    }

    if (kit.wcag_contrast) {
      renderWcagChecks(kit.wcag_contrast);
    }
  }

  function buildRequestPayload() {
    readFormIntoState();
    return {
      slug: state.slug || 'partner-preview',
      identity: Object.assign({}, state.identity),
      theme: Object.assign({}, state.theme),
      visuals: Object.assign({}, state.visuals)
    };
  }

  function buildDraftSnapshot(payload) {
    if (!state.latestKit) return payload;
    return Object.assign({}, state.latestKit, payload, {
      identity: Object.assign({}, state.latestKit.identity, payload.identity),
      theme: Object.assign({}, state.latestKit.theme, payload.theme),
      visuals: Object.assign({}, state.latestKit.visuals, payload.visuals)
    });
  }

  function fetchPreview(opts) {
    const preserveStatus = Boolean(opts && opts.preserveStatus);
    const payload = buildRequestPayload();
    if (FB.containsParentBrand(JSON.stringify(payload.identity)) || FB.containsParentBrand(payload.slug)) {
      showStatus('Restricted parent-brand name detected. White-label tenants must use independent brand names.', true);
      return;
    }
    if (!preserveStatus) hideStatus();
    renderLivePreview(buildLocalFallbackKit(payload));

    apiFetch('/api/tenants/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      skipOfflineQueue: true
    })
      .then(function (res) {
        if (!res || !res.ok) {
          renderLivePreview(buildLocalFallbackKit(payload));
          if (res && (res.status === 401 || res.status === 403)) {
            const authBannerShown =
              (typeof window.hasActiveAuthBanner === 'function' && window.hasActiveAuthBanner()) ||
              Boolean(document.getElementById('flightdeck-auth-banner'));
            if (authBannerShown) {
              if (!preserveStatus) hideStatus();
              return;
            }
          }
          if (res && res.status === 0) {
            if (!preserveStatus) {
              showStatus('Backend preview unreachable — working in local draft mode.', false);
            }
            return;
          }
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Preview validation failed.', true);
          return;
        }
        if (res.data && res.data.brand_kit) {
          renderLivePreview(res.data.brand_kit);
        }
      })
      .catch(function (err) {
        console.warn('[branding] preview request failed, keeping local SVG preview:', err);
        renderLivePreview(buildLocalFallbackKit(payload));
        if (!preserveStatus) {
          showStatus('Backend preview unreachable — working in local draft mode.', false);
        }
      });
  }

  function schedulePreview() {
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = setTimeout(fetchPreview, 120);
  }

  function saveBrandKit() {
    const payload = buildRequestPayload();
    if (!payload.slug) {
      showStatus('Tenant slug is required before saving.', true);
      return Promise.resolve(null);
    }
    return withBusyButtons(
      ['btn-save-kit', 'btn-apply-launchpad'],
      { 'btn-save-kit': 'Saving…', 'btn-apply-launchpad': 'Saving…' },
      function () {
        return apiFetch('/api/tenants/' + encodeURIComponent(payload.slug) + '/brand', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        })
          .then(function (res) {
            if (!res || !res.ok) {
              if (res && res.status === 0) {
                showStatus('Unable to reach backend API; saved locally as draft instead.', true);
                FB.saveLocalDraft(buildDraftSnapshot(payload));
                return null;
              }
              showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to save brand kit.', true);
              return null;
            }
            const kit = res.data && res.data.brand_kit;
            if (!kit) {
              showStatus('Failed to save brand kit.', true);
              return null;
            }
            renderLivePreview(kit);
            renderPublishStatus((res.data && res.data.publish) || kit, kit.slug);
            FB.saveLocalDraft(kit);
            showStatus('Saved white-label brand kit for "' + kit.slug + '".', false);
            loadSavedTenantsList(kit.slug);
            return kit;
          })
          .catch(function () {
            showStatus('Unable to reach backend API; saved locally as draft instead.', true);
            FB.saveLocalDraft(buildDraftSnapshot(payload));
            return null;
          });
      }
    );
  }

  function publishSubdomain() {
    readFormIntoState();
    const slug = state.slug;
    if (!slug) {
      showStatus('Tenant slug is required before publishing.', true);
      return Promise.resolve(null);
    }
    if (state.publish.publishing) {
      return Promise.resolve(null);
    }
    state.publish.publishing = true;
    renderPublishStatus(state.publish, slug);
    showStatus('Publishing static subdomain bundle for "' + slug + '"…', false);

    return apiFetch('/api/tenants/' + encodeURIComponent(slug) + '/brand/publish', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({})
    })
      .then(function (res) {
        state.publish.publishing = false;
        if (!res || !res.ok || !res.data) {
          renderPublishStatus(state.publish, slug);
          if (res && res.status === 0) {
            showStatus('Unable to reach backend API to publish "' + slug + '".', true);
            return null;
          }
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to publish tenant subdomain.', true);
          return null;
        }
        renderPublishStatus(res.data, res.data.subdomain_slug || slug);
        const shortHash = res.data.sha256 ? (' (SHA-256 ' + String(res.data.sha256).slice(0, 12) + ')') : '';
        showStatus('Published subdomain ' + (res.data.subdomain_url || buildSubdomainUrl(slug)) + shortHash + '.', false);
        return res.data;
      })
      .catch(function () {
        state.publish.publishing = false;
        renderPublishStatus(state.publish, slug);
        showStatus('Unable to reach backend API to publish "' + slug + '".', true);
        return null;
      });
  }

  function resetAssetSlot(slot) {
    const input = $('upload-' + slot);
    if (input) input.value = '';
    delete state.localAssetUrls[slot];
    if (state.latestKit && state.latestKit.visuals && state.latestKit.visuals.asset_urls) {
      delete state.latestKit.visuals.asset_urls[slot];
    }
    const stEl = $('asset-status-' + slot);
    if (stEl) {
      stEl.textContent = DEFAULT_ASSET_STATUS[slot] || 'Using generated SVG';
    }
    renderLivePreview(buildLocalFallbackKit(buildRequestPayload()));
  }

  function uploadAsset(slot, file) {
    if (!file) return;
    readFormIntoState();
    if (!state.slug) {
      showStatus('Enter a valid tenant slug before uploading custom assets.', true);
      return;
    }
    const reader = new FileReader();
    reader.onload = function () {
      const dataUrl = String(reader.result || '');
      apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/assets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          slot: slot,
          filename: file.name,
          content_type: file.type || '',
          content_base64: dataUrl
        }),
        skipOfflineQueue: true
      })
        .then(function (res) {
          if (!res || !res.ok) {
            if (res && (res.status === 0 || res.status === 401 || res.status === 403)) {
              if (dataUrl.startsWith('data:image/')) {
                state.localAssetUrls[slot] = dataUrl;
                const localStEl = $('asset-status-' + slot);
                if (localStEl) {
                  localStEl.textContent = 'Local preview: ' + file.name + ' (sign in to save)';
                }
                renderLivePreview(buildLocalFallbackKit(buildRequestPayload()));
                return;
              }
              showStatus('Asset upload failed due to network error.', true);
              return;
            }
            showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || ('Asset upload rejected for ' + slot), true);
            return;
          }
          delete state.localAssetUrls[slot];
          const stEl = $('asset-status-' + slot);
          if (stEl && res.data && res.data.asset) {
            stEl.textContent = 'Uploaded & sanitized: ' + res.data.asset.filename + ' (' + res.data.asset.bytes + ' B)';
          }
          showStatus('Uploaded and sanitized custom "' + slot + '" asset for "' + state.slug + '".', false);
          if (state.latestKit && state.latestKit.visuals && res.data && res.data.asset) {
            state.latestKit.visuals.asset_urls = state.latestKit.visuals.asset_urls || {};
            state.latestKit.visuals.asset_urls[slot] = res.data.asset.url + '?t=' + Date.now();
            renderLivePreview(state.latestKit);
          }
        })
        .catch(function (err) {
          console.warn('[branding] asset upload error:', err);
          if (dataUrl.startsWith('data:image/')) {
            state.localAssetUrls[slot] = dataUrl;
            const localStEl = $('asset-status-' + slot);
            if (localStEl) {
              localStEl.textContent = 'Local preview: ' + file.name + ' (offline)';
            }
            renderLivePreview(buildLocalFallbackKit(buildRequestPayload()));
            return;
          }
          showStatus('Asset upload failed due to network error.', true);
        });
    };
    reader.readAsDataURL(file);
  }

  function exportBrandKit() {
    readFormIntoState();
    if (state.slug) {
      apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/brand/export')
        .then(function (res) {
          if (!res || !res.ok || !res.data) throw new Error('not_saved');
          const serialized = typeof res.data === 'string' ? res.data : JSON.stringify(res.data, null, 2);
          return new Blob([serialized], { type: 'application/json' });
        })
        .then(function (blob) {
          triggerDownload(blob, state.slug + '-brand-kit.json');
          showStatus('Exported brand kit manifest for "' + state.slug + '".', false);
        })
        .catch(function () {
          if (state.latestKit) {
            const blob = new Blob([JSON.stringify(state.latestKit, null, 2)], { type: 'application/json' });
            triggerDownload(blob, (state.slug || 'draft') + '-brand-kit.json');
            showStatus('Exported local draft brand kit manifest.', false);
          }
        });
    }
  }

  function triggerDownload(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  }

  function compileBrandKitPdf() {
    const payload = buildRequestPayload();
    if (FB.containsParentBrand(JSON.stringify(payload.identity)) || FB.containsParentBrand(payload.slug)) {
      showStatus('Restricted parent-brand name detected. White-label tenants must use independent brand names.', true);
      return Promise.resolve(null);
    }

    const pdfBtn = $('btn-export-brand-kit-pdf');
    const origLabel = pdfBtn ? pdfBtn.textContent : '';
    if (pdfBtn) {
      pdfBtn.disabled = true;
      pdfBtn.textContent = 'Compiling PDF…';
    }
    showStatus('Compiling White-Label Brand Kit PDF…', false);

    const mid = getActiveMatterParam();
    const compileBody = {
      template: 'whitelabel_brand_kit',
      entity: 'FieldIT-WhiteLabel',
      brand_override: 'FieldIT-WhiteLabel',
      white_label: true,
      payload: {
        tenant_name: payload.identity.brand_name || 'White-Label Operations',
        tenant_tagline: payload.identity.tagline || '',
        tenant_issuer: payload.identity.footer_label || payload.identity.brand_name || 'White-Label Operations',
        white_label: true
      }
    };
    if (mid) compileBody.matter_id = mid;
    if (payload.slug) compileBody.tenant_slug = payload.slug;

    return apiFetch('/api/templates/compile', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(compileBody),
      skipOfflineQueue: true
    })
      .then(function (res) {
        if (pdfBtn) {
          pdfBtn.disabled = false;
          pdfBtn.textContent = origLabel || 'Preview / Download Brand Kit PDF';
        }
        if (!res || !res.ok || !res.data || res.data.status === 'ERROR') {
          const errMsg = (res && res.status === 0)
            ? 'Unable to compile Brand Kit PDF while offline or backend is unreachable.'
            : ((res && (res.errorMessage || (res.data && (res.data.detail || res.data.message || res.data.error)))) || 'Failed to compile Brand Kit PDF.');
          showStatus(errMsg, true);
          return null;
        }
        const d = res.data;
        const pdfFile = String(d.pdf_file || d.pdf || ((payload.slug || 'brand-kit') + '-brand-kit.pdf'));
        const rawUrl = d.pdf_url || (
          d.matter_id && pdfFile
            ? ('/api/stage02/file?matter_id=' + encodeURIComponent(d.matter_id) + '&name=' + encodeURIComponent(pdfFile))
            : ''
        );
        const resolvedUrl = rawUrl
          ? (typeof withTenantUrl === 'function' ? withTenantUrl(rawUrl) : rawUrl)
          : '';
        if (resolvedUrl) {
          const win = typeof window.open === 'function'
            ? window.open(resolvedUrl, '_blank', 'noopener,noreferrer')
            : null;
          if (!win) {
            const downloadUrl = resolvedUrl + (resolvedUrl.indexOf('?') === -1 ? '?' : '&') + 'download=1';
            const a = document.createElement('a');
            a.href = downloadUrl;
            a.download = pdfFile;
            a.target = '_blank';
            a.rel = 'noopener noreferrer';
            document.body.appendChild(a);
            a.click();
            a.remove();
          }
        }
        const shaShort = d.pdf_sha256 ? (' · SHA-256 ' + String(d.pdf_sha256).slice(0, 12) + '…') : '';
        const sizeLabel = d.pdf_bytes ? (' (' + d.pdf_bytes + ' B' + shaShort + ')') : '';
        showStatus('Compiled Brand Kit PDF: ' + pdfFile + sizeLabel + '.', false);
        return d;
      })
      .catch(function (err) {
        if (pdfBtn) {
          pdfBtn.disabled = false;
          pdfBtn.textContent = origLabel || 'Preview / Download Brand Kit PDF';
        }
        console.warn('[branding] Brand Kit PDF compile failed:', err);
        showStatus('Unable to compile Brand Kit PDF due to network error.', true);
        return null;
      });
  }

  function loadSavedTenantsList(selectedSlug) {
    const sel = $('saved-tenants-select');
    if (!sel) return;
    apiFetch('/api/tenants')
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (data) {
        if (!data || !Array.isArray(data.tenants)) return;
        sel.textContent = '';
        const opt0 = document.createElement('option');
        opt0.value = '';
        opt0.textContent = 'New White-Label Tenant…';
        sel.appendChild(opt0);

        data.tenants.forEach(function (t) {
          const opt = document.createElement('option');
          opt.value = t.slug;
          opt.textContent = t.brand_name + ' (' + t.slug + ')';
          if (selectedSlug && t.slug === selectedSlug) opt.selected = true;
          sel.appendChild(opt);
        });
      })
      .catch(function (err) {
        console.warn('[branding] load saved tenants failed:', err);
      });
  }

  function renderGenerativePanel() {
    const consentPill = $('gen-consent-pill');
    const consentToggle = $('toggle-gen-consent');
    const policyNotice = $('gen-policy-notice');
    const slotSelect = $('gen-asset-slot');
    const reviewCard = $('gen-draft-review');
    const previewImg = $('gen-draft-preview-img');
    const provBadge = $('gen-provenance-badge');
    const provHash = $('gen-provenance-hash');
    const provMeta = $('gen-provenance-meta');
    const frozenNote = $('gen-frozen-note');

    const optedIn = Boolean(state.generative.consent);
    const hasSlug = Boolean((state.slug || '').trim());
    const genDraftBtn = $('btn-gen-draft');
    if (consentToggle) consentToggle.checked = optedIn;
    if (genDraftBtn) {
      const isBusy = genDraftBtn.getAttribute('aria-busy') === 'true';
      const shouldDisable = isBusy || !optedIn || !hasSlug;
      genDraftBtn.disabled = shouldDisable;
      genDraftBtn.setAttribute('aria-disabled', String(shouldDisable));
    }
    if (consentPill) {
      consentPill.textContent = optedIn ? 'CLOUD EGRESS OPTED IN' : 'ZERO-EGRESS BLOCKED';
      consentPill.className = 'fd-wcag-badge ' + (optedIn ? 'is-pass' : 'is-fail');
    }
    if (policyNotice) {
      policyNotice.textContent = optedIn
        ? 'Cloud egress enabled for this tenant (' + state.generative.model + '). Drafts stage in isolation until explicitly approved and SHA-256 frozen.'
        : 'Fail-closed zero-egress default for CLIENT-ISOLATED / it_whitelabel tenants. Cloud Gemini generation is blocked until explicit consent is enabled; local SVG emblems and schematic backdrops remain active offline.';
    }

    const activeSlot = (slotSelect && slotSelect.value) || 'mark';
    const record = (state.generative.drafts && state.generative.drafts[activeSlot]) || null;

    if (record && record.status === 'staged') {
      if (reviewCard) reviewCard.hidden = false;
      if (previewImg) {
        previewImg.src = (record.preview_url || ('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/drafts/' + encodeURIComponent(activeSlot) + '/preview')) + '?t=' + Date.now();
      }
      if (provBadge) {
        provBadge.textContent = 'STAGED · ' + String(record.provider || 'gemini').toUpperCase() + ' / ' + String(record.model || state.generative.model);
      }
      if (provHash) {
        provHash.textContent = 'SHA-256: ' + String(record.sha256 || '').slice(0, 16) + '…';
      }
      if (provMeta) {
        provMeta.textContent = 'Slot: ' + activeSlot + ' · ' + (record.bytes || 0) + ' B · Prompt hash: ' + String(record.prompt_hash || '').slice(0, 12) + '…';
      }
      if (frozenNote) frozenNote.hidden = true;
    } else {
      if (reviewCard) reviewCard.hidden = true;
      if (frozenNote) {
        if (record && record.status === 'approved') {
          frozenNote.hidden = false;
          frozenNote.textContent = 'Frozen asset active for "' + activeSlot + '" · SHA-256 ' + String(record.sha256 || '').slice(0, 16) + '… · Approved by ' + String(record.approved_by || 'operator');
        } else {
          frozenNote.hidden = true;
        }
      }
    }
  }

  function loadGenerativeStatus(slug) {
    const cleanSlug = (slug !== undefined ? String(slug || '') : String(state.slug || '')).trim().toLowerCase();
    const reqSeq = ++generativeStatusSeq;
    if (!cleanSlug) {
      state.generative.consent = false;
      state.generative.drafts = {};
      renderGenerativePanel();
      return Promise.resolve(null);
    }
    return apiFetch('/api/tenants/' + encodeURIComponent(cleanSlug) + '/generative/status')
      .then(function (res) {
        if (reqSeq !== generativeStatusSeq) return null;
        if (!res || !res.ok || !res.data) return null;
        state.generative.consent = Boolean(res.data.cloud_egress_consent);
        state.generative.model = res.data.model || state.generative.model;
        state.generative.drafts = res.data.drafts || {};
        renderGenerativePanel();
        return res.data;
      })
      .catch(function (err) {
        if (reqSeq !== generativeStatusSeq) return null;
        console.warn('[branding] failed loading generative staging status:', err);
        return null;
      });
  }

  function scheduleGenerativeStatusReload() {
    const slugEl = $('input-slug');
    const nextSlug = slugEl ? String(slugEl.value || '').trim().toLowerCase() : '';
    state.slug = nextSlug;
    state.generative.consent = false;
    state.generative.drafts = {};
    generativeStatusSeq += 1;
    renderGenerativePanel();
    if (generativeStatusTimer) clearTimeout(generativeStatusTimer);
    generativeStatusTimer = setTimeout(function () {
      generativeStatusTimer = null;
      loadGenerativeStatus(state.slug);
    }, 200);
  }

  function setGenerativeConsent(enabled) {
    readFormIntoState();
    if (!state.slug) {
      showStatus('Enter a valid tenant slug before changing cloud-egress consent.', true);
      renderGenerativePanel();
      return;
    }
    apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/consent', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cloud_egress_consent: Boolean(enabled) })
    })
      .then(function (res) {
        if (!res || !res.ok) {
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to update cloud-egress consent.', true);
          renderGenerativePanel();
          return;
        }
        state.generative.consent = Boolean(res.data && res.data.consent && res.data.consent.cloud_egress_consent);
        renderGenerativePanel();
        showStatus(
          state.generative.consent
            ? 'Cloud generative egress opted in for "' + state.slug + '".'
            : 'Cloud generative egress disabled (zero-egress enforced) for "' + state.slug + '".',
          false
        );
      })
      .catch(function (err) {
        console.warn('[branding] consent update failed:', err);
        showStatus('Unable to update cloud-egress consent.', true);
        renderGenerativePanel();
      });
  }

  function generateStagedDraft() {
    readFormIntoState();
    const slot = ($('gen-asset-slot') && $('gen-asset-slot').value) || 'mark';
    const prompt = ($('gen-prompt-input') && $('gen-prompt-input').value || '').trim();
    if (!state.slug) {
      showStatus('Enter a valid tenant slug before generating a draft.', true);
      return Promise.resolve(null);
    }
    if (!state.generative.consent) {
      showStatus('Enable opt-in cloud egress before generating a draft.', true);
      renderGenerativePanel();
      return Promise.resolve(null);
    }
    if (!prompt) {
      showStatus('Enter style keywords before generating a draft.', true);
      return Promise.resolve(null);
    }
    return withBusyButtons(['btn-gen-draft'], 'Generating…', function () {
      return apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/draft', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          slot: slot,
          prompt: prompt,
          classification: 'CLIENT-ISOLATED',
          entity: 'it_whitelabel',
          brand_name: state.identity.brand_name || ''
        })
      })
        .then(function (res) {
          if (!res || !res.ok) {
            showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Draft generation blocked or failed.', true);
            return null;
          }
          if (res.data && res.data.draft) {
            state.generative.drafts[slot] = res.data.draft;
            renderGenerativePanel();
            showStatus('Staged generative draft for "' + slot + '" (unapproved). Review provenance before freezing.', false);
            return res.data.draft;
          }
          return null;
        })
        .catch(function (err) {
          console.warn('[branding] generate draft failed:', err);
          showStatus('Draft generation failed due to network error.', true);
          return null;
        });
    }).finally(renderGenerativePanel);
  }

  function approveAndFreezeDraft() {
    readFormIntoState();
    const slot = ($('gen-asset-slot') && $('gen-asset-slot').value) || 'mark';
    if (!state.slug) return Promise.resolve(null);
    return withBusyButtons(['btn-gen-approve', 'btn-gen-reject'], 'Approving…', function () {
      return apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/approve', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ slot: slot })
      })
        .then(function (res) {
          if (!res || !res.ok) {
            showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to approve and freeze draft.', true);
            return null;
          }
          if (res.data && res.data.provenance) {
            state.generative.drafts[slot] = res.data.provenance;
          }
          const stEl = $('asset-status-' + slot);
          if (stEl && res.data && res.data.asset) {
            stEl.textContent = 'Frozen generative asset: ' + res.data.asset.filename + ' (' + res.data.asset.bytes + ' B · SHA-256 ' + String(res.data.asset.sha256 || '').slice(0, 12) + '…)';
          }
          if (state.latestKit && state.latestKit.visuals && res.data && res.data.asset) {
            state.latestKit.visuals.asset_urls = state.latestKit.visuals.asset_urls || {};
            state.latestKit.visuals.asset_urls[slot] = res.data.asset.url + '?t=' + Date.now();
            renderLivePreview(state.latestKit);
          }
          renderGenerativePanel();
          showStatus('Approved and SHA-256 frozen "' + slot + '" asset for "' + state.slug + '".', false);
          return res.data;
        })
        .catch(function (err) {
          console.warn('[branding] approve draft failed:', err);
          showStatus('Failed to approve draft due to network error.', true);
          return null;
        });
    });
  }

  function rejectStagedDraft() {
    readFormIntoState();
    const slot = ($('gen-asset-slot') && $('gen-asset-slot').value) || 'mark';
    if (!state.slug) return Promise.resolve(null);
    return withBusyButtons(['btn-gen-reject', 'btn-gen-approve'], 'Rejecting…', function () {
      return apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/reject', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ slot: slot })
      })
        .then(function (res) {
          if (!res || !res.ok) {
            showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to reject staged draft.', true);
            return null;
          }
          delete state.generative.drafts[slot];
          renderGenerativePanel();
          showStatus('Rejected and deleted staged draft for "' + slot + '". Active asset unchanged.', false);
          return res.data;
        })
        .catch(function (err) {
          console.warn('[branding] reject draft failed:', err);
          showStatus('Failed to reject draft due to network error.', true);
          return null;
        });
    });
  }

  function loadTenantBySlug(slug) {
    if (!slug) return Promise.resolve(null);
    return apiFetch('/api/tenants/' + encodeURIComponent(slug) + '/brand')
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (kit) {
        if (!kit || !applyKitToState(kit)) return null;
        state.localAssetUrls = {};
        renderLivePreview(kit);
        syncAssetStatusLabels(kit);
        renderPublishStatus(kit.publish || kit, kit.slug);
        loadGenerativeStatus(kit.slug);
        showStatus('Loaded saved white-label brand kit "' + kit.slug + '".', false);
        return kit;
      })
      .catch(function (err) {
        console.warn('[branding] load tenant brand kit failed:', err);
        return null;
      });
  }

  function wireInputs() {
    [
      'input-brand-name', 'input-slug', 'input-workspace-title',
      'input-domain', 'input-tagline', 'input-footer-label', 'input-support-label',
      'select-font-display', 'select-font-body'
    ].forEach(function (id) {
      const el = $(id);
      if (el) el.addEventListener('input', schedulePreview);
    });

    const slugInput = $('input-slug');
    if (slugInput) {
      slugInput.addEventListener('input', scheduleGenerativeStatusReload);
    }

    ['primary', 'secondary', 'canvas', 'surface'].forEach(function (key) {
      const picker = $('color-' + key);
      const text = $('hex-' + key);
      if (picker && text) {
        picker.addEventListener('input', function () {
          text.value = picker.value.toUpperCase();
          state.theme.preset_id = '';
          renderPresetCards();
          schedulePreview();
        });
        text.addEventListener('input', function () {
          const v = text.value.trim();
          if (/^#[0-9A-Fa-f]{6}$/.test(v)) {
            picker.value = v.toUpperCase();
            state.theme.preset_id = '';
            renderPresetCards();
            schedulePreview();
          }
        });
      }
    });

    ['mark', 'logo', 'hero_graphic'].forEach(function (slot) {
      const input = $('upload-' + slot);
      if (input) {
        input.addEventListener('change', function () {
          if (input.files && input.files[0]) {
            uploadAsset(slot, input.files[0]);
          }
        });
      }
      const resetBtn = $('btn-reset-' + slot);
      if (resetBtn) {
        resetBtn.addEventListener('click', function () {
          resetAssetSlot(slot);
        });
      }
    });

    $('btn-save-draft').addEventListener('click', function () {
      const payload = buildRequestPayload();
      FB.saveLocalDraft(buildDraftSnapshot(payload));
      showStatus('Saved brand kit draft to browser local storage.', false);
    });

    const slugEl = $('input-slug');
    if (slugEl) {
      slugEl.addEventListener('input', function () {
        const nextSlug = (slugEl.value || '').trim().toLowerCase();
        if (nextSlug !== state.publish.slug) {
          renderPublishStatus({ status: 'unpublished', subdomain_url: buildSubdomainUrl(nextSlug), sha256: null, published_at: null }, nextSlug);
        }
      });
    }

    $('btn-save-kit').addEventListener('click', function () {
      saveBrandKit();
    });

    const publishBtn = $('btn-publish-subdomain');
    if (publishBtn) {
      publishBtn.addEventListener('click', function () {
        publishSubdomain();
      });
    }

    $('btn-export-kit').addEventListener('click', function () {
      exportBrandKit();
    });

    const brandKitPdfBtn = $('btn-export-brand-kit-pdf');
    if (brandKitPdfBtn) {
      brandKitPdfBtn.addEventListener('click', function () {
        compileBrandKitPdf();
      });
    }

    $('btn-apply-launchpad').addEventListener('click', function () {
      saveBrandKit().then(function (kit) {
        if (!kit || !kit.slug) return;
        FB.setActiveTenantSlug(kit.slug);
        const mid = getActiveMatterParam();
        const matterSuffix = mid ? ('&matter_id=' + encodeURIComponent(mid)) : '';
        window.location.href = '/?tenant=' + encodeURIComponent(kit.slug) + matterSuffix;
      });
    });

    $('saved-tenants-select').addEventListener('change', function (e) {
      const val = e.target.value;
      if (val) {
        loadTenantBySlug(val);
      } else {
        resetToNewTenant();
      }
    });

    const genConsentToggle = $('toggle-gen-consent');
    if (genConsentToggle) {
      genConsentToggle.addEventListener('change', function () {
        setGenerativeConsent(genConsentToggle.checked);
      });
    }

    const genSlotSelect = $('gen-asset-slot');
    if (genSlotSelect) {
      genSlotSelect.addEventListener('change', renderGenerativePanel);
    }

    const genDraftBtn = $('btn-gen-draft');
    if (genDraftBtn) {
      genDraftBtn.addEventListener('click', generateStagedDraft);
    }

    const genApproveBtn = $('btn-gen-approve');
    if (genApproveBtn) {
      genApproveBtn.addEventListener('click', approveAndFreezeDraft);
    }

    const genRejectBtn = $('btn-gen-reject');
    if (genRejectBtn) {
      genRejectBtn.addEventListener('click', rejectStagedDraft);
    }
  }

  function init() {
    wireTabs();
    wireInputs();
    renderStyleChips();
    renderGenerativePanel();
    renderPublishStatus(state.publish, state.slug);
    syncMatterNavLinks();
    renderLivePreview(buildLocalFallbackKit(buildRequestPayload()));

    apiFetch('/api/branding/presets')
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (data) {
        if (data) {
          state.presets = data.presets || [];
          state.emblemStyles = data.emblem_styles || state.emblemStyles;
          state.backdropStyles = data.backdrop_styles || state.backdropStyles;
          renderPresetCards();
          renderStyleChips();
        }
      })
      .catch(function (err) {
        console.warn('[branding] load branding presets failed:', err);
      })
      .finally(function () {
        const params = new URLSearchParams(window.location.search);
        const slugParam = (params.get('tenant') || FB.getActiveTenantSlug() || '').trim().toLowerCase();
        loadSavedTenantsList(slugParam);
        if (slugParam) {
          loadTenantBySlug(slugParam).then(function (kit) {
            if (kit) return;
            const draft = FB.loadLocalDraft();
            const draftSlug = draft && typeof draft.slug === 'string' ? draft.slug.trim().toLowerCase() : '';
            if (draft && draftSlug === slugParam && applyKitToState(draft)) {
              renderLivePreview(draft);
              showStatus('Restored local draft for "' + draftSlug + '" (saved tenant unavailable).', false);
              fetchPreview({ preserveStatus: true });
              loadGenerativeStatus(state.slug);
            } else {
              fetchPreview();
              loadGenerativeStatus(state.slug);
            }
          });
        } else {
          const draft = FB.loadLocalDraft();
          if (draft && applyKitToState(draft)) {
            renderLivePreview(draft);
            showStatus('Restored saved local draft' + (state.slug ? ' for "' + state.slug + '"' : '') + '.', false);
            fetchPreview({ preserveStatus: true });
            loadGenerativeStatus(state.slug);
          } else {
            fetchPreview();
            loadGenerativeStatus(state.slug);
          }
        }
      });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
