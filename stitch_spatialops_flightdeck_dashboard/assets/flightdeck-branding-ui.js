/* Interactive controller for White-Label Branding Onboarding Studio (/branding.html) */
(function () {
  'use strict';

  const FB = window.FlightDeckBranding;
  if (!FB) return;

  const state = {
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
    latestKit: null,
    presets: [],
    emblemStyles: ['compass-grid', 'hex-frame', 'precision-monogram', 'orbital-aperture', 'isometric-cube'],
    backdropStyles: ['coordinate-grid', 'blueprint-datum', 'circuit-matrix'],
    templatesCatalog: [],
    selectedTemplate: '',
    activeSchema: null,
    savedTemplateDefaults: {},
    previewObjectUrl: '',
    generative: {
      consent: false,
      model: 'gemini-2.5-flash-image',
      drafts: {}
    }
  };

  let previewTimer = null;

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

  function wireTabs() {
    const tabs = Array.from(document.querySelectorAll('.fd-brand-tab[data-tab]'));
    tabs.forEach(function (tab) {
      tab.addEventListener('click', function () {
        const target = tab.dataset.tab;
        tabs.forEach(function (t) {
          const active = t.dataset.tab === target;
          t.classList.toggle('is-active', active);
          t.setAttribute('aria-selected', String(active));
          const panel = $('panel-' + t.dataset.tab);
          if (panel) panel.hidden = !active;
        });
        if (target === 'templates') {
          loadSavedTemplateDefaults();
        }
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

  function renderLivePreview(kit) {
    if (!kit) return;
    state.latestKit = kit;
    const frame = $('live-preview-frame');
    const tokens = kit.tokens || {};
    const ident = kit.identity || {};
    const svgs = kit.generated_svgs || {};
    const assetUrls = (kit.visuals && kit.visuals.asset_urls) || {};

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

    $('preview-slug-badge').textContent = kit.slug || state.slug;
    $('pv-header-workspace').textContent = ident.workspace_title || 'OPERATIONS COMMAND';
    $('pv-header-brand').textContent = (ident.brand_name || 'PARTNER').toUpperCase();
    $('pv-header-brand').style.color = tokens.accent_primary || '#38BDF8';
    $('pv-hero-title').textContent = ident.brand_name || 'Partner Workspace';
    $('pv-hero-workspace').textContent = ident.workspace_title || 'OPERATIONS COMMAND';
    $('pv-hero-tagline').textContent = ident.tagline || '';
    $('pv-footer-label').textContent = ident.footer_label || '';
    $('pv-support-label').textContent = ident.support_label || '';

    const faviconImg = $('pv-favicon-img');
    if (faviconImg && svgs.favicon) faviconImg.src = FB.svgToDataUri(svgs.favicon);

    const emblemImg = $('pv-emblem-img');
    if (emblemImg) {
      emblemImg.src = assetUrls.mark || assetUrls.logo || FB.svgToDataUri(svgs.emblem || '');
    }

    const wordmarkImg = $('pv-wordmark-img');
    if (wordmarkImg) {
      wordmarkImg.src = assetUrls.logo || FB.svgToDataUri(svgs.wordmark || '');
    }

    const motifImg = $('pv-card-motif-img');
    if (motifImg && svgs.card_motif) {
      motifImg.src = FB.svgToDataUri(svgs.card_motif);
    }

    const heroBanner = $('pv-hero-banner');
    if (heroBanner) {
      const bgSrc = assetUrls.hero_graphic || FB.svgToDataUri(svgs.hero_backdrop || '');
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

  function fetchPreview() {
    const payload = buildRequestPayload();
    if (FB.containsParentBrand(JSON.stringify(payload.identity)) || FB.containsParentBrand(payload.slug)) {
      showStatus('Restricted parent-brand name detected. White-label tenants must use independent brand names.', true);
      return;
    }
    hideStatus();

    apiFetch('/api/tenants/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
      .then(function (res) {
        if (!res || !res.ok) {
          if (res && res.status === 0) {
            showStatus('Backend preview unreachable — working in local draft mode.', false);
            return;
          }
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Preview validation failed.', true);
          return;
        }
        if (res.data && res.data.brand_kit) {
          renderLivePreview(res.data.brand_kit);
        }
      })
      .catch(function () {
        showStatus('Backend preview unreachable — working in local draft mode.', false);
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
    return apiFetch('/api/tenants/' + encodeURIComponent(payload.slug) + '/brand', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
      .then(function (res) {
        if (!res || !res.ok) {
          if (res && res.status === 0) {
            showStatus('Unable to reach backend API; saved locally as draft instead.', true);
            if (state.latestKit) FB.saveLocalDraft(state.latestKit);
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
        FB.saveLocalDraft(kit);
        showStatus('Saved white-label brand kit for "' + kit.slug + '".', false);
        loadSavedTenantsList(kit.slug);
        return kit;
      })
      .catch(function () {
        showStatus('Unable to reach backend API; saved locally as draft instead.', true);
        if (state.latestKit) FB.saveLocalDraft(state.latestKit);
        return null;
      });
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
        })
      })
        .then(function (res) {
          if (!res || !res.ok) {
            if (res && res.status === 0) {
              showStatus('Asset upload failed due to network error.', true);
              return;
            }
            showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || ('Asset upload rejected for ' + slot), true);
            return;
          }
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
        .catch(function () {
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
      .catch(function () {});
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
    if (consentToggle) consentToggle.checked = optedIn;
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
    const cleanSlug = (slug || state.slug || '').trim().toLowerCase();
    if (!cleanSlug) return;
    apiFetch('/api/tenants/' + encodeURIComponent(cleanSlug) + '/generative/status')
      .then(function (res) {
        if (!res || !res.ok || !res.data) return;
        state.generative.consent = Boolean(res.data.cloud_egress_consent);
        state.generative.model = res.data.model || state.generative.model;
        state.generative.drafts = res.data.drafts || {};
        renderGenerativePanel();
      })
      .catch(function (err) {
        console.warn('[branding] failed loading generative staging status:', err);
      });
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
      return;
    }
    if (!prompt) {
      showStatus('Enter style keywords before generating a draft.', true);
      return;
    }
    apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/draft', {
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
          return;
        }
        if (res.data && res.data.draft) {
          state.generative.drafts[slot] = res.data.draft;
          renderGenerativePanel();
          showStatus('Staged generative draft for "' + slot + '" (unapproved). Review provenance before freezing.', false);
        }
      })
      .catch(function (err) {
        console.warn('[branding] generate draft failed:', err);
        showStatus('Draft generation failed due to network error.', true);
      });
  }

  function approveAndFreezeDraft() {
    readFormIntoState();
    const slot = ($('gen-asset-slot') && $('gen-asset-slot').value) || 'mark';
    if (!state.slug) return;
    apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/approve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slot: slot })
    })
      .then(function (res) {
        if (!res || !res.ok) {
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to approve and freeze draft.', true);
          return;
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
      })
      .catch(function (err) {
        console.warn('[branding] approve draft failed:', err);
        showStatus('Failed to approve draft due to network error.', true);
      });
  }

  function rejectStagedDraft() {
    readFormIntoState();
    const slot = ($('gen-asset-slot') && $('gen-asset-slot').value) || 'mark';
    if (!state.slug) return;
    apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/reject', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ slot: slot })
    })
      .then(function (res) {
        if (!res || !res.ok) {
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to reject staged draft.', true);
          return;
        }
        delete state.generative.drafts[slot];
        renderGenerativePanel();
        showStatus('Rejected and deleted staged draft for "' + slot + '". Active asset unchanged.', false);
      })
      .catch(function (err) {
        console.warn('[branding] reject draft failed:', err);
        showStatus('Failed to reject draft due to network error.', true);
      });
  }

  function loadTenantBySlug(slug) {
    if (!slug) return;
    apiFetch('/api/tenants/' + encodeURIComponent(slug) + '/brand')
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (kit) {
        if (!kit) return;
        state.slug = kit.slug;
        state.identity = Object.assign({}, kit.identity);
        state.theme = Object.assign({}, kit.theme);
        state.visuals = {
          emblem_style: (kit.visuals && kit.visuals.emblem_style) || 'compass-grid',
          backdrop_style: (kit.visuals && kit.visuals.backdrop_style) || 'coordinate-grid'
        };
        writeStateIntoForm();
        renderLivePreview(kit);
        loadSavedTemplateDefaults();
        loadGenerativeStatus(kit.slug);
        showStatus('Loaded saved white-label brand kit "' + kit.slug + '".', false);
      })
      .catch(function (err) {
        showStatus('Failed to load tenant brand kit: ' + (err && err.message ? err.message : 'error'), true);
      });
  }

  function getActiveTenantSlugForTemplates() {
    readFormIntoState();
    return (state.slug || 'apex-field').trim().toLowerCase();
  }

  function loadTemplatesCatalog() {
    const sel = $('template-select');
    if (!sel) return Promise.resolve();
    return apiFetch('/api/templates')
      .then(function (res) {
        if (!res || !res.ok || !res.data || !Array.isArray(res.data.templates)) return;
        state.templatesCatalog = res.data.templates;
        sel.textContent = '';
        state.templatesCatalog.forEach(function (tpl) {
          const opt = document.createElement('option');
          opt.value = tpl.name;
          opt.textContent = '[' + (tpl.category || 'template').toUpperCase() + '] ' + (tpl.title || tpl.name);
          sel.appendChild(opt);
        });
        return loadSavedTemplateDefaults().then(function () {
          if (state.templatesCatalog.length > 0) {
            const initial = state.selectedTemplate || state.templatesCatalog[0].name;
            sel.value = initial;
            return selectTemplate(initial);
          }
        });
      })
      .catch(function (err) {
        showStatus('Failed to load template catalog: ' + (err && err.message ? err.message : 'error'), true);
      });
  }

  function loadSavedTemplateDefaults() {
    const slug = getActiveTenantSlugForTemplates();
    if (!slug) return Promise.resolve();
    return apiFetch('/api/templates/defaults?tenant_slug=' + encodeURIComponent(slug))
      .then(function (res) {
        if (res && res.ok && res.data && res.data.defaults) {
          state.savedTemplateDefaults = res.data.defaults;
        } else {
          state.savedTemplateDefaults = {};
        }
        if (state.selectedTemplate && state.activeSchema) {
          renderSchemaForm(state.activeSchema, state.selectedTemplate);
        }
      })
      .catch(function (err) {
        console.warn('[branding-ui] template defaults load warning:', err);
      });
  }

  function selectTemplate(templateName) {
    if (!templateName) return Promise.resolve();
    state.selectedTemplate = templateName;
    const meta = state.templatesCatalog.find(function (t) { return t.name === templateName; }) || {};
    const descEl = $('template-description');
    if (descEl) descEl.textContent = meta.description || '';
    const badgeEl = $('template-schema-badge');
    if (badgeEl) {
      badgeEl.textContent = 'Draft-07 Schema';
      badgeEl.title = meta.schema_url || ('/api/templates/' + templateName + '/schema');
    }
    const summaryEl = $('template-validation-summary');
    if (summaryEl) summaryEl.hidden = true;

    return apiFetch('/api/templates/' + encodeURIComponent(templateName) + '/schema')
      .then(function (res) {
        if (!res || !res.ok || !res.data) {
          showStatus('Could not load JSON Schema for ' + templateName + '.', true);
          return;
        }
        state.activeSchema = res.data;
        renderSchemaForm(res.data, templateName);
      })
      .catch(function (err) {
        showStatus('Schema fetch failed: ' + (err && err.message ? err.message : 'error'), true);
      });
  }

  function buildSchemaControl(fieldPath, propSchema, currentVal) {
    const wrap = document.createElement('label');
    const isLong = propSchema.type === 'string' && !propSchema.enum && (propSchema.maxLength || 0) >= 240;
    wrap.className = 'fd-tpl-field' + (isLong ? ' is-wide' : '');

    const title = document.createElement('span');
    title.className = 'font-mono text-[10px] uppercase tracking-wider text-[#CBD5E1]';
    title.textContent = propSchema.title || fieldPath.split('.').pop();
    wrap.appendChild(title);

    let input;
    const val = currentVal !== undefined ? currentVal : propSchema.default;
    if (Array.isArray(propSchema.enum) && propSchema.enum.length > 0) {
      input = document.createElement('select');
      input.className = 'fd-input px-2.5 py-1.5 font-mono text-xs text-[#F8FAFC]';
      propSchema.enum.forEach(function (choice) {
        const opt = document.createElement('option');
        opt.value = String(choice);
        opt.textContent = choice === '' ? '(none)' : String(choice);
        input.appendChild(opt);
      });
      if (val !== undefined) input.value = String(val);
    } else if (propSchema.type === 'boolean') {
      input = document.createElement('input');
      input.type = 'checkbox';
      input.className = 'accent-[#00F2FF] mt-1';
      input.checked = Boolean(val);
    } else if (propSchema.type === 'integer' || propSchema.type === 'number') {
      input = document.createElement('input');
      input.type = 'number';
      input.className = 'fd-input px-2.5 py-1.5 font-mono text-xs';
      if (propSchema.minimum !== undefined) input.min = String(propSchema.minimum);
      if (propSchema.maximum !== undefined) input.max = String(propSchema.maximum);
      input.step = propSchema.type === 'integer' ? '1' : 'any';
      if (val !== undefined && val !== null) input.value = String(val);
    } else if (isLong) {
      input = document.createElement('textarea');
      input.rows = 2;
      input.className = 'fd-input px-2.5 py-1.5 font-mono text-xs';
      if (propSchema.maxLength) input.maxLength = propSchema.maxLength;
      input.value = val !== undefined && val !== null ? String(val) : '';
    } else {
      input = document.createElement('input');
      input.type = 'text';
      input.className = 'fd-input px-2.5 py-1.5 font-mono text-xs';
      if (propSchema.maxLength) input.maxLength = propSchema.maxLength;
      input.value = val !== undefined && val !== null ? String(val) : '';
    }

    input.dataset.schemaPath = fieldPath;
    input.dataset.schemaType = propSchema.type || 'string';
    if (propSchema.description) input.title = propSchema.description;
    wrap.appendChild(input);

    const errEl = document.createElement('span');
    errEl.className = 'fd-tpl-field-error';
    errEl.dataset.errorFor = fieldPath;
    errEl.hidden = true;
    wrap.appendChild(errEl);

    return wrap;
  }

  function renderSchemaForm(schema, templateName) {
    const container = $('template-schema-form');
    if (!container || !schema || !schema.properties) return;
    container.textContent = '';

    const savedRec = state.savedTemplateDefaults[templateName] || null;
    const savedValues = (savedRec && savedRec.defaults) ? savedRec.defaults : {};
    const enabledToggle = $('template-enabled-toggle');
    if (enabledToggle) enabledToggle.checked = savedRec ? Boolean(savedRec.enabled) : true;

    const props = schema.properties;
    Object.keys(props).forEach(function (key) {
      const propSchema = props[key];
      if (!propSchema || typeof propSchema !== 'object') return;
      if (propSchema.type === 'array') return;
      if (propSchema.type === 'object' && propSchema.properties && key !== 'brand') {
        const subKeys = Object.keys(propSchema.properties).filter(function (sk) {
          const sp = propSchema.properties[sk];
          return sp && sp.type !== 'array' && sp.type !== 'object';
        });
        if (subKeys.length === 0) return;
        const fs = document.createElement('fieldset');
        fs.className = 'fd-tpl-fieldset';
        const lg = document.createElement('legend');
        lg.textContent = propSchema.title || key;
        fs.appendChild(lg);
        const subSaved = (savedValues[key] && typeof savedValues[key] === 'object') ? savedValues[key] : {};
        subKeys.forEach(function (sk) {
          fs.appendChild(buildSchemaControl(key + '.' + sk, propSchema.properties[sk], subSaved[sk]));
        });
        container.appendChild(fs);
        return;
      }
      if (propSchema.type === 'object') return;
      container.appendChild(buildSchemaControl(key, propSchema, savedValues[key]));
    });
  }

  function collectAndValidateTemplateForm() {
    const container = $('template-schema-form');
    const schema = state.activeSchema;
    const values = {};
    const errors = [];
    if (!container || !schema || !schema.properties) return { values: values, errors: errors };

    const inputs = Array.from(container.querySelectorAll('[data-schema-path]'));
    inputs.forEach(function (el) {
      const path = el.dataset.schemaPath;
      const parts = path.split('.');
      const propSchema = parts.length === 2
        ? (schema.properties[parts[0]] && schema.properties[parts[0]].properties && schema.properties[parts[0]].properties[parts[1]])
        : schema.properties[parts[0]];
      const errEl = container.querySelector('[data-error-for="' + path + '"]');
      if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
      if (!propSchema) return;

      let parsedVal;
      let include = false;
      if (propSchema.type === 'boolean') {
        parsedVal = Boolean(el.checked);
        include = true;
      } else if (propSchema.type === 'integer' || propSchema.type === 'number') {
        const raw = (el.value || '').trim();
        if (raw !== '') {
          const num = Number(raw);
          if (Number.isNaN(num) || (propSchema.type === 'integer' && !Number.isInteger(num))) {
            errors.push(path + ': must be a valid ' + propSchema.type);
            if (errEl) { errEl.textContent = 'Invalid ' + propSchema.type; errEl.hidden = false; }
            return;
          }
          if (propSchema.minimum !== undefined && num < propSchema.minimum) {
            errors.push(path + ': minimum is ' + propSchema.minimum);
            if (errEl) { errEl.textContent = 'Minimum ' + propSchema.minimum; errEl.hidden = false; }
            return;
          }
          if (propSchema.maximum !== undefined && num > propSchema.maximum) {
            errors.push(path + ': maximum is ' + propSchema.maximum);
            if (errEl) { errEl.textContent = 'Maximum ' + propSchema.maximum; errEl.hidden = false; }
            return;
          }
          parsedVal = num;
          include = true;
        }
      } else {
        const strVal = el.value !== undefined ? String(el.value) : '';
        if (strVal !== '' || (Array.isArray(propSchema.enum) && propSchema.enum.indexOf('') !== -1)) {
          if (propSchema.maxLength && strVal.length > propSchema.maxLength) {
            errors.push(path + ': exceeds maxLength ' + propSchema.maxLength);
            if (errEl) { errEl.textContent = 'Max ' + propSchema.maxLength + ' chars'; errEl.hidden = false; }
            return;
          }
          if (Array.isArray(propSchema.enum) && propSchema.enum.indexOf(strVal) === -1) {
            errors.push(path + ': invalid option');
            if (errEl) { errEl.textContent = 'Invalid selection'; errEl.hidden = false; }
            return;
          }
          parsedVal = strVal;
          include = strVal !== '';
        }
      }

      if (!include) return;
      if (parts.length === 2) {
        if (!values[parts[0]]) values[parts[0]] = {};
        values[parts[0]][parts[1]] = parsedVal;
      } else {
        values[parts[0]] = parsedVal;
      }
    });

    const summaryEl = $('template-validation-summary');
    if (summaryEl) {
      if (errors.length > 0) {
        summaryEl.hidden = false;
        summaryEl.textContent = 'Validation failed (' + errors.length + '): ' + errors.join(' · ');
      } else {
        summaryEl.hidden = true;
      }
    }
    return { values: values, errors: errors };
  }

  function saveTemplateDefaults() {
    const tname = state.selectedTemplate;
    if (!tname) return Promise.resolve();
    const collected = collectAndValidateTemplateForm();
    if (collected.errors.length > 0) {
      showStatus('Fix schema validation errors before saving defaults.', true);
      return Promise.resolve();
    }
    const slug = getActiveTenantSlugForTemplates();
    const enabled = $('template-enabled-toggle') ? Boolean($('template-enabled-toggle').checked) : true;
    return apiFetch('/api/templates/' + encodeURIComponent(tname) + '/defaults', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        tenant_slug: slug,
        enabled: enabled,
        white_label: true,
        defaults: collected.values
      })
    }).then(function (res) {
      if (res && res.ok && res.data) {
        state.savedTemplateDefaults[tname] = res.data;
        showStatus('Saved schema-validated defaults for "' + tname + '" (' + slug + ').', false);
      } else {
        const detail = (res && res.data && (res.data.detail || res.data.error)) || 'Save failed';
        showStatus('Failed to save template defaults: ' + detail, true);
      }
    }).catch(function (err) {
      showStatus('Template defaults save error: ' + (err && err.message ? err.message : 'error'), true);
    });
  }

  function previewTemplatePdf() {
    const tname = state.selectedTemplate;
    if (!tname) return Promise.resolve();
    const collected = collectAndValidateTemplateForm();
    if (collected.errors.length > 0) {
      showStatus('Fix schema validation errors before compiling preview PDF.', true);
      return Promise.resolve();
    }
    const slug = getActiveTenantSlugForTemplates();
    const btn = $('btn-preview-template-pdf');
    if (btn) btn.disabled = true;
    showStatus('Compiling deterministic Typst 0.15.1 preview for "' + tname + '"…', false);

    return apiFetch('/api/templates/' + encodeURIComponent(tname) + '/preview', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        tenant_slug: slug,
        entity: 'it_whitelabel',
        white_label: true,
        creation_timestamp: 0,
        defaults: collected.values,
        brand_preview: {
          brand_name: state.identity.brand_name,
          tagline: state.identity.tagline,
          footer_label: state.identity.footer_label,
          primary: state.theme.primary,
          secondary: state.theme.secondary,
          canvas: state.theme.canvas,
          surface: state.theme.surface,
          font_display: state.theme.font_display,
          font_body: state.theme.font_body
        }
      })
    }).then(function (res) {
      if (!res || !res.ok || !res.data || !res.data.pdf_base64) {
        const msg = (res && res.data && (res.data.detail || res.data.error)) || 'Preview compile failed';
        showStatus('PDF preview failed: ' + msg, true);
        return;
      }
      const data = res.data;
      const binStr = window.atob(data.pdf_base64);
      const bytes = new Uint8Array(binStr.length);
      for (let i = 0; i < binStr.length; i += 1) {
        bytes[i] = binStr.charCodeAt(i);
      }
      if (state.previewObjectUrl) {
        window.URL.revokeObjectURL(state.previewObjectUrl);
      }
      const blob = new Blob([bytes], { type: 'application/pdf' });
      state.previewObjectUrl = window.URL.createObjectURL(blob);

      const panel = $('template-pdf-preview-panel');
      if (panel) panel.hidden = false;
      const iframe = $('template-preview-iframe');
      if (iframe) iframe.src = state.previewObjectUrl;
      const shaEl = $('template-preview-sha256');
      if (shaEl) shaEl.textContent = data.pdf_sha256 || '—';
      const warnEl = $('template-preview-warnings');
      if (warnEl) {
        const wc = Number(data.warning_count || 0);
        warnEl.textContent = wc + (wc === 1 ? ' WARNING' : ' WARNINGS');
        warnEl.className = 'fd-wcag-badge ' + (wc === 0 ? 'is-pass' : 'is-fail');
      }
      const metaEl = $('template-preview-meta');
      if (metaEl) metaEl.textContent = (data.pdf_bytes || 0) + ' bytes · ts=' + String(data.creation_timestamp);
      const dlEl = $('template-preview-download');
      if (dlEl) {
        dlEl.href = state.previewObjectUrl;
        dlEl.download = (slug || 'tenant') + '_' + tname + '_preview.pdf';
      }
      showStatus('Compiled ' + tname + ' preview (' + data.pdf_bytes + ' bytes · SHA-256 verified).', false);
    }).catch(function (err) {
      showStatus('PDF preview error: ' + (err && err.message ? err.message : 'error'), true);
    }).finally(function () {
      if (btn) btn.disabled = false;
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
    });

    $('btn-save-draft').addEventListener('click', function () {
      const payload = buildRequestPayload();
      FB.saveLocalDraft(state.latestKit || payload);
      showStatus('Saved brand kit draft to browser local storage.', false);
    });

    $('btn-save-kit').addEventListener('click', function () {
      saveBrandKit();
    });

    $('btn-export-kit').addEventListener('click', function () {
      exportBrandKit();
    });

    $('btn-apply-launchpad').addEventListener('click', function () {
      saveBrandKit().then(function (kit) {
        const targetSlug = (kit && kit.slug) || state.slug;
        if (targetSlug) {
          FB.setActiveTenantSlug(targetSlug);
          const mid = getActiveMatterParam();
          const matterSuffix = mid ? ('&matter_id=' + encodeURIComponent(mid)) : '';
          window.location.href = '/?tenant=' + encodeURIComponent(targetSlug) + matterSuffix;
        }
      });
    });

    $('saved-tenants-select').addEventListener('change', function (e) {
      const val = e.target.value;
      if (val) loadTenantBySlug(val);
    });

    const tplSelect = $('template-select');
    if (tplSelect) {
      tplSelect.addEventListener('change', function (e) {
        selectTemplate(e.target.value);
      });
    }
    const btnSaveTpl = $('btn-save-template-defaults');
    if (btnSaveTpl) btnSaveTpl.addEventListener('click', saveTemplateDefaults);
    const btnPreviewTpl = $('btn-preview-template-pdf');
    if (btnPreviewTpl) btnPreviewTpl.addEventListener('click', previewTemplatePdf);
    const btnResetTpl = $('btn-reset-template-defaults');
    if (btnResetTpl) {
      btnResetTpl.addEventListener('click', function () {
        if (state.selectedTemplate && state.activeSchema) {
          delete state.savedTemplateDefaults[state.selectedTemplate];
          renderSchemaForm(state.activeSchema, state.selectedTemplate);
          showStatus('Reset form fields to schema defaults (save to persist).', false);
        }
      });
    }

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
    syncMatterNavLinks();
    loadTemplatesCatalog();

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
      .catch(function () {})
      .finally(function () {
        const params = new URLSearchParams(window.location.search);
        const slugParam = (params.get('tenant') || FB.getActiveTenantSlug() || '').trim().toLowerCase();
        loadSavedTenantsList(slugParam);
        if (slugParam) {
          loadTenantBySlug(slugParam);
        } else {
          fetchPreview();
          loadGenerativeStatus(state.slug);
        }
      });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
