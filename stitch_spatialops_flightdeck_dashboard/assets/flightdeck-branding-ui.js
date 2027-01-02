/* Interactive 5-step wizard controller for White-Label Branding Onboarding Studio (/branding.html) */
(function () {
  'use strict';

  const FB = window.FlightDeckBranding;
  if (!FB) return;

  const WIZARD_STEPS = [
    { id: 'identity', key: 'identity', title: 'Business Profile', label: 'Business Profile' },
    { id: 'visuals', key: 'visuals', title: 'Brand Kit & Logos', label: 'Brand Kit & Logos' },
    { id: 'theme', key: 'theme', title: 'Theme & Typography', label: 'Theme & Typography' },
    { id: 'schemas', key: 'schemas', title: 'Website & Documents', label: 'Website & Documents' },
    { id: 'review', key: 'review', title: 'Review & Publish', label: 'Review & Publish' }
  ];

  const MAX_ASSISTANT_TURNS = 20;
  const ASSIST_SESSION_PREFIX = 'wl_assist_session_v1:';
  const MAX_SVG_BYTES = 512 * 1024;
  const MAX_RASTER_BYTES = 2 * 1024 * 1024;
  const SLUG_RE = /^[a-z0-9][a-z0-9-]{1,47}$/;
  const HEX_RE = /^#[0-9A-Fa-f]{6}$/;
  const DOMAIN_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$/;

  const STEP_TITLES = [
    '',
    'Step 1 of 5 — Business Profile',
    'Step 2 of 5 — Brand Kit & Logos',
    'Step 3 of 5 — Theme & Typography',
    'Step 4 of 5 — Website & Document Schemas',
    'Step 5 of 5 — Review & Publish'
  ];

  const DEFAULT_ASSET_STATUS_LABELS = {
    mark: 'Using generated geometric SVG emblem',
    logo: 'Using generated SVG wordmark',
    hero_graphic: 'Using generated schematic SVG backdrop'
  };
  const DEFAULT_ASSET_STATUS = DEFAULT_ASSET_STATUS_LABELS;

  function createDefaultState() {
    return {
      slug: '',
      isolation_mode: 'STANDARD',
      identity: {
        brand_name: 'Apex Field Systems',
        workspace_title: 'OPERATIONS COMMAND',
        tagline: 'Deterministic Field Engineering · Isolated Partner Dispatch',
        domain: 'ops.apexfield.example',
        footer_label: 'Apex Field Systems · Private White-Label Workspace',
        support_label: 'noc@apexfield.example',
        legal_entity: '',
        address: '',
        street_address: '',
        phone: '',
        industry: '',
        core_services: '',
        brand_tone: 'Technical & Precise'
      },
      dossier: {
        legal_entity: '',
        industry: '',
        phone: '',
        address: '',
        services: '',
        brand_tone: 'Technical Precision'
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
      schemas: {
        website_url: '',
        doc_issuer: '',
        doc_template: 'whitelabel_brand_kit',
        doc_footer_note: '',
        site_cta: ''
      },
      visuals: {
        emblem_style: 'compass-grid',
        backdrop_style: 'coordinate-grid',
        custom_assets: {}
      },
      sharedDefaults: {
        issuer_line: '',
        signatory_name: '',
        signatory_title: '',
        payment_terms: '',
        default_classification: 'CLIENT-ISOLATED'
      },
      site: {
        enabled: false,
        title: 'Apex Field Systems — Field Services',
        description: 'Deterministic Field Engineering · Isolated Partner Dispatch',
        base_url: '',
        contact_email: '',
        index_body: '## Apex Field Systems\n\nDeterministic field engineering, structured cabling, and verifiable handoff packages.',
        extra_pages: [
          {
            slug: 'services',
            title: 'Services',
            description: 'On-site infrastructure dispatch and engineering capabilities.',
            body: '## Core Field Services\n\n- Structured cabling and rack integration\n- Network cutover and hardware staging\n- As-built verification and handoff packages',
            enabled: true
          },
          {
            slug: 'contact',
            title: 'Contact',
            description: 'Dispatch desk and partner engineering inquiries.',
            body: '## Dispatch & Support\n\nReach our operations desk at **noc@apexfield.example** for scheduling and dispatch requests.',
            enabled: true
          },
          {
            slug: 'terms',
            title: 'Terms',
            description: 'Service terms, SLA scope, and data isolation policy.',
            body: '## Terms of Service\n\nAll engagements are governed by the signed Statement of Work and client-isolated artifact retention policies.',
            enabled: true
          }
        ],
        last_build: null
      },
      generative: {
        consent: false,
        persisted: null,
        isolated: false,
        statusSlug: '',
        model: 'gemini-2.5-flash-image',
        drafts: {},
        previewDraftSlot: null,
        busyAction: null
      },
      publish: {
        slug: '',
        status: 'unpublished',
        subdomain_url: '',
        sha256: null,
        published_at: null,
        publishing: false,
        site_stale: false
      }
    };
  }

  const DEFAULT_STUDIO_STATE = createDefaultState();

  function cloneDefaultSiteState() {
    return Object.assign({}, DEFAULT_STUDIO_STATE.site, {
      extra_pages: DEFAULT_STUDIO_STATE.site.extra_pages.map(function (p) {
        return Object.assign({}, p);
      }),
      last_build: null
    });
  }

  const GEN_SLOT_LABELS = {
    mark: 'Brand Mark',
    logo: 'Primary Logo',
    hero_graphic: 'Hero Graphic'
  };

  function getDraftPreviewUrl(slot, record) {
    const baseUrl = (record && record.preview_url) || (
      '/api/tenants/' + encodeURIComponent(state.slug) + '/generative/drafts/' + encodeURIComponent(slot) + '/preview'
    );
    const sep = baseUrl.indexOf('?') === -1 ? '?t=' : '&t=';
    const cacheKey = (record && record._cacheBust) || Date.now();
    return baseUrl + sep + encodeURIComponent(String(cacheKey));
  }

  const DEFAULT_DOCUMENT_SCHEMAS = [
    { id: 'discovery_brief', label: 'Discovery Brief', category: 'Intake' },
    { id: 'quote_sow', label: 'Quote & Statement of Work', category: 'Commercial' },
    { id: 'field_runsheet', label: 'Field Runsheet', category: 'Operations' },
    { id: 'handoff_signoff', label: 'Handoff & Sign-Off', category: 'Closeout' },
    { id: 'qa_audit_certificate', label: 'QA Audit Certificate', category: 'Quality' },
    { id: 'letterhead', label: 'Branded Letterhead', category: 'Identity' },
    { id: 'whitelabel_brand_kit', label: 'White-Label Brand Kit Spec', category: 'Identity' },
    { id: 'print_pack_brochure', label: 'Print Pack — Brochure', category: 'Print Pack' },
    { id: 'print_pack_datasheet', label: 'Print Pack — Datasheet', category: 'Print Pack' },
    { id: 'print_pack_cards', label: 'Print Pack — Business Cards', category: 'Print Pack' },
    { id: 'print_pack_workbook', label: 'Print Pack — Field Workbook', category: 'Print Pack' }
  ];

  const DEFAULT_SELECTED_SCHEMAS = ['discovery_brief', 'quote_sow', 'field_runsheet', 'handoff_signoff'];

  function makeDefaultState() {
    return {
      currentStep: 1,
      currentStepIndex: 0,
      activeStepIndex: 0,
      slug: DEFAULT_STUDIO_STATE.slug,
      isolation_mode: DEFAULT_STUDIO_STATE.isolation_mode,
      identity: Object.assign({}, DEFAULT_STUDIO_STATE.identity),
      dossier: Object.assign({}, DEFAULT_STUDIO_STATE.dossier),
      theme: Object.assign({}, DEFAULT_STUDIO_STATE.theme),
      schemas: Object.assign({}, DEFAULT_STUDIO_STATE.schemas),
      visuals: {
        emblem_style: DEFAULT_STUDIO_STATE.visuals.emblem_style,
        backdrop_style: DEFAULT_STUDIO_STATE.visuals.backdrop_style,
        custom_assets: {}
      },
      enabledTemplates: [],
      sharedDefaults: Object.assign({}, DEFAULT_STUDIO_STATE.sharedDefaults),
      site: cloneDefaultSiteState(),
      document_schemas: DEFAULT_SELECTED_SCHEMAS.slice(),
      latestKit: null,
      wizardDirty: false,
      sharedTemplatesDirty: false,
      perTemplateDirty: false,
      templatesDirty: false,
      isDirty: false,
      lastSelectedTenant: '',
      localAssetUrls: {},
      customAssetUrls: {},
      clearedSlots: {},
      presets: [],
      fonts: {
        display: ['Space Grotesk', 'Inter', 'Barlow', 'Lora'],
        body: ['Inter', 'Barlow', 'Lora'],
        mono: ['JetBrains Mono', 'IBM Plex Mono', 'Fira Code', 'Roboto Mono', 'Source Code Pro']
      },
      availableSchemas: DEFAULT_DOCUMENT_SCHEMAS.slice(),
      emblemStyles: ['compass-grid', 'hex-frame', 'precision-monogram', 'orbital-aperture', 'isometric-cube'],
      backdropStyles: ['coordinate-grid', 'blueprint-datum', 'circuit-matrix'],
      assistantOpen: false,
      assistantBusy: false,
      assistantTurns: [],
      pendingDossierDraft: null,
      dossierAssistBusy: false,
      templatesCatalog: [],
      selectedTemplate: '',
      activeSchema: null,
      savedTemplateDefaults: {},
      previewObjectUrl: '',
      generative: {
        consent: DEFAULT_STUDIO_STATE.generative.consent,
        persisted: null,
        isolated: false,
        statusSlug: '',
        model: DEFAULT_STUDIO_STATE.generative.model,
        drafts: {},
        previewDraftSlot: null,
        busyAction: null
      },
      publish: Object.assign({}, DEFAULT_STUDIO_STATE.publish)
    };
  }

  const state = makeDefaultState();
  let previewTimer = null;
  let previewRequestSeq = 0;
  let previewAbortController = null;
  let draftSaveTimer = null;
  let generativeStatusTimer = null;
  let generativeStatusSeq = 0;

  function $(id) {
    return document.getElementById(id);
  }

  function escapeSvgText(text) {
    return String(text || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function syncDirtyUI() {
    state.templatesDirty = Boolean(state.sharedTemplatesDirty || state.perTemplateDirty);
    state.isDirty = Boolean(state.wizardDirty || state.templatesDirty);
    const badge = $('brand-unsaved-badge');
    if (badge) badge.hidden = !state.isDirty;
    const tplIndicator = $('template-unsaved-indicator');
    if (tplIndicator) tplIndicator.hidden = !state.templatesDirty;
  }

  function setDirty(dirty) {
    const flag = Boolean(dirty);
    if (flag) {
      state.wizardDirty = true;
    } else {
      state.wizardDirty = false;
      state.sharedTemplatesDirty = false;
      state.perTemplateDirty = false;
      state.templatesDirty = false;
    }
    syncDirtyUI();
  }

  function setSharedTemplatesDirty(dirty) {
    state.sharedTemplatesDirty = Boolean(dirty);
    syncDirtyUI();
  }

  function setPerTemplateDirty(dirty) {
    state.perTemplateDirty = Boolean(dirty);
    syncDirtyUI();
  }

  function setPreviewMode(isLiveApi) {
    const lbl = $('preview-mode-label');
    if (lbl) lbl.textContent = isLiveApi ? 'Live API Mode' : 'Local SVG Mode';
  }

  function buildProceduralSvgs(payload) {
    const ident = (payload && payload.identity) || state.identity;
    const theme = (payload && payload.theme) || state.theme;
    const visuals = (payload && payload.visuals) || state.visuals;
    const primary = /^#[0-9A-Fa-f]{6}$/.test(theme.primary || '') ? theme.primary : '#38BDF8';
    const secondary = /^#[0-9A-Fa-f]{6}$/.test(theme.secondary || '') ? theme.secondary : '#818CF8';
    const canvas = /^#[0-9A-Fa-f]{6}$/.test(theme.canvas || '') ? theme.canvas : '#0B0D14';
    const surface = /^#[0-9A-Fa-f]{6}$/.test(theme.surface || '') ? theme.surface : '#111827';
    const border = FB.mixHex ? FB.mixHex(surface, '#94A3B8', 0.22) : '#1E293B';
    const rawName = String(ident.brand_name || 'Partner Workspace').trim() || 'Partner Workspace';
    const safeBrand = FB.containsParentBrand(rawName) ? 'Partner Workspace' : rawName;
    const words = safeBrand.split(/\s+/).filter(Boolean);
    const initials = escapeSvgText(((words[0] ? words[0][0] : 'P') + (words[1] ? words[1][0] : (words[0] && words[0][1] ? words[0][1] : 'W'))).toUpperCase());
    const upperBrand = escapeSvgText(safeBrand.toUpperCase().slice(0, 28));
    const emblemStyle = visuals.emblem_style || 'compass-grid';
    const backdropStyle = visuals.backdrop_style || 'coordinate-grid';

    const favicon = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
      + '<rect x="1" y="1" width="22" height="22" rx="4" fill="' + canvas + '" stroke="' + primary + '" stroke-width="1.5"/>'
      + '<circle cx="12" cy="12" r="6.5" stroke="' + primary + '" stroke-width="1.5"/>'
      + '<path d="M12 4v16M4 12h16" stroke="' + secondary + '" stroke-width="1.2" opacity="0.8"/>'
      + '<circle cx="12" cy="12" r="2.2" fill="' + primary + '"/>'
      + '</svg>';

    let emblemBody = '';
    if (emblemStyle === 'hex-frame') {
      emblemBody = '<polygon points="32,6 54,19 54,45 32,58 10,45 10,19" stroke="' + primary + '" stroke-width="2" fill="' + surface + '"/>'
        + '<polygon points="32,14 47,23 47,41 32,50 17,41 17,23" stroke="' + secondary + '" stroke-width="1.5" fill="none"/>'
        + '<circle cx="32" cy="32" r="5" fill="' + primary + '"/>';
    } else if (emblemStyle === 'precision-monogram') {
      emblemBody = '<rect x="8" y="8" width="48" height="48" rx="6" fill="' + surface + '" stroke="' + primary + '" stroke-width="2"/>'
        + '<rect x="13" y="13" width="38" height="38" rx="3" fill="none" stroke="' + secondary + '" stroke-width="1" stroke-dasharray="3 2"/>'
        + '<text x="32" y="38" text-anchor="middle" font-family="Space Grotesk, sans-serif" font-size="20" font-weight="700" fill="' + primary + '">' + initials + '</text>';
    } else if (emblemStyle === 'orbital-aperture') {
      emblemBody = '<circle cx="32" cy="32" r="24" stroke="' + primary + '" stroke-width="1.75" fill="' + surface + '"/>'
        + '<ellipse cx="32" cy="32" rx="22" ry="9" transform="rotate(-30 32 32)" stroke="' + secondary + '" stroke-width="1.5" fill="none"/>'
        + '<ellipse cx="32" cy="32" rx="22" ry="9" transform="rotate(30 32 32)" stroke="' + primary + '" stroke-width="1.2" opacity="0.7" fill="none"/>'
        + '<circle cx="32" cy="32" r="4.5" fill="' + primary + '"/>';
    } else if (emblemStyle === 'isometric-cube') {
      emblemBody = '<polygon points="32,8 53,20 53,44 32,56 11,44 11,20" fill="' + surface + '" stroke="' + primary + '" stroke-width="1.8"/>'
        + '<path d="M11 20L32 32L53 20M32 32V56" stroke="' + secondary + '" stroke-width="1.6" fill="none"/>'
        + '<circle cx="32" cy="32" r="3" fill="' + primary + '"/>';
    } else {
      emblemBody = '<circle cx="32" cy="32" r="24" stroke="' + primary + '" stroke-width="1.5" stroke-dasharray="4 3" fill="' + surface + '"/>'
        + '<circle cx="32" cy="32" r="15" stroke="' + primary + '" stroke-width="1.75" fill="none"/>'
        + '<polygon points="32,12 37,32 32,52 27,32" fill="' + primary + '" fill-opacity="0.28" stroke="' + primary + '" stroke-width="1.25"/>'
        + '<line x1="10" y1="32" x2="54" y2="32" stroke="' + secondary + '" stroke-width="1.4"/>';
    }
    const emblem = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">' + emblemBody + '</svg>';

    const cardMotif = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 16" fill="none">'
      + '<line x1="0" y1="8" x2="400" y2="8" stroke="' + border + '" stroke-width="1.2"/>'
      + '<rect x="0" y="4" width="8" height="8" fill="' + primary + '"/>'
      + '<rect x="196" y="5" width="6" height="6" fill="' + canvas + '" stroke="' + primary + '" stroke-width="1.5"/>'
      + '<rect x="392" y="4" width="8" height="8" fill="' + canvas + '" stroke="' + secondary + '" stroke-width="1.5"/>'
      + '</svg>';

    const wordmark = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 48" fill="none">'
      + '<rect x="6" y="10" width="28" height="28" rx="3" fill="' + surface + '" stroke="' + primary + '" stroke-width="1.6"/>'
      + '<line x1="6" y1="24" x2="34" y2="24" stroke="' + primary + '" stroke-width="1.3"/>'
      + '<line x1="20" y1="10" x2="20" y2="38" stroke="' + secondary + '" stroke-width="1.3"/>'
      + '<text x="46" y="30" font-family="Space Grotesk, Inter, sans-serif" font-size="16" font-weight="700" letter-spacing="1.6" fill="#F8FAFC">' + upperBrand + '</text>'
      + '</svg>';

    let bgPattern = '';
    if (backdropStyle === 'blueprint-datum') {
      bgPattern = '<line x1="0" y1="60" x2="480" y2="60" stroke="' + primary + '" stroke-opacity="0.18" stroke-dasharray="6 4"/>'
        + '<line x1="240" y1="0" x2="240" y2="180" stroke="' + secondary + '" stroke-opacity="0.18" stroke-dasharray="6 4"/>'
        + '<circle cx="240" cy="90" r="68" stroke="' + primary + '" stroke-opacity="0.16" fill="none"/>';
    } else if (backdropStyle === 'circuit-matrix') {
      bgPattern = '<path d="M24 36H120L148 64H240M456 144H340L312 116H240" stroke="' + primary + '" stroke-opacity="0.2" stroke-width="1.5" fill="none"/>'
        + '<circle cx="148" cy="64" r="3.5" fill="' + secondary + '" fill-opacity="0.45"/>'
        + '<circle cx="312" cy="116" r="3.5" fill="' + primary + '" fill-opacity="0.45"/>';
    } else {
      bgPattern = '<defs><pattern id="g" width="24" height="24" patternUnits="userSpaceOnUse">'
        + '<path d="M24 0H0V24" fill="none" stroke="' + border + '" stroke-opacity="0.45" stroke-width="1"/>'
        + '</pattern></defs><rect width="480" height="180" fill="url(#g)"/>';
    }
    const heroBackdrop = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 180" fill="none">'
      + '<rect width="480" height="180" fill="' + canvas + '"/>'
      + bgPattern
      + '</svg>';

    return {
      favicon: favicon,
      emblem: emblem,
      card_motif: cardMotif,
      wordmark: wordmark,
      hero_backdrop: heroBackdrop
    };
  }

  function buildLocalBrandKit(payload) {
    const theme = (payload && payload.theme) || state.theme;
    const canvas = /^#[0-9A-Fa-f]{6}$/.test(theme.canvas || '') ? theme.canvas : '#0B0D14';
    const surface = /^#[0-9A-Fa-f]{6}$/.test(theme.surface || '') ? theme.surface : '#111827';
    const primary = /^#[0-9A-Fa-f]{6}$/.test(theme.primary || '') ? theme.primary : '#38BDF8';
    const secondary = /^#[0-9A-Fa-f]{6}$/.test(theme.secondary || '') ? theme.secondary : '#818CF8';
    const onPrimary = FB.bestAccessibleFg ? FB.bestAccessibleFg(primary) : '#0B0A10';
    const border = FB.mixHex ? FB.mixHex(surface, '#94A3B8', 0.22) : '#1E293B';
    const textPrimary = '#F8FAFC';
    const textSecondary = '#CBD5E1';
    const textMuted = '#94A3B8';

    const pairs = [
      { label: 'Text on Canvas', fg: textPrimary, bg: canvas, min: 4.5 },
      { label: 'Text on Panel', fg: textPrimary, bg: surface, min: 4.5 },
      { label: 'Primary on Canvas', fg: primary, bg: canvas, min: 3.0 },
      { label: 'Button Label on Primary', fg: onPrimary, bg: primary, min: 4.5 }
    ];
    const checks = pairs.map(function (p) {
      const ratio = FB.contrastRatio ? FB.contrastRatio(p.fg, p.bg) : 7.0;
      const passAa = ratio >= p.min;
      return {
        label: p.label,
        ratio: ratio,
        pass_aa: passAa,
        grade: passAa ? 'AA' : 'FAIL'
      };
    });

    const assetUrls = {};
    ['mark', 'logo', 'hero_graphic'].forEach(function (slot) {
      if (!state.clearedSlots[slot] && state.customAssetUrls[slot]) {
        assetUrls[slot] = state.customAssetUrls[slot];
      }
    });

    return {
      slug: (payload && payload.slug) || state.slug || '',
      white_label: true,
      identity: Object.assign({}, (payload && payload.identity) || state.identity),
      theme: Object.assign({}, theme),
      tokens: {
        bg_canvas: canvas,
        bg_panel: surface,
        border_hairline: border,
        accent_primary: primary,
        accent_secondary: secondary,
        text_primary: textPrimary,
        text_secondary: textSecondary,
        text_muted: textMuted,
        on_primary: onPrimary,
        font_display: theme.font_display || 'Space Grotesk',
        font_body: theme.font_body || 'Inter',
        font_mono: theme.font_mono || 'JetBrains Mono'
      },
      visuals: {
        emblem_style: ((payload && payload.visuals) || state.visuals).emblem_style || 'compass-grid',
        backdrop_style: ((payload && payload.visuals) || state.visuals).backdrop_style || 'coordinate-grid',
        asset_urls: assetUrls
      },
      generated_svgs: buildProceduralSvgs(payload),
      wcag_contrast: {
        passes_aa: checks.every(function (c) { return c.pass_aa; }),
        checks: checks
      }
    };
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
    state.publish.site_stale = Boolean(publishInfo && publishInfo.site_stale);

    const pill = $('subdomain-publish-pill');
    const pillText = $('subdomain-publish-pill-text');
    if (pill) {
      pill.dataset.publishStatus = status;
      pill.className = 'fd-publish-pill ' + (status === 'published' ? 'is-published' : (status === 'stale' ? 'is-stale' : 'is-unpublished'));
      if (state.publish.published_at) {
        pill.title = 'Last published: ' + state.publish.published_at + (state.publish.sha256 ? (' Â· SHA-256 ' + String(state.publish.sha256).slice(0, 12)) : '');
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
        link.textContent = isLive ? (subdomainUrl + ' â†—') : subdomainUrl;
        link.className = 'fd-subdomain-link ' + (isLive ? 'is-live' : 'is-inactive');
        link.setAttribute('aria-label', isLive ? ('Open live subdomain ' + subdomainUrl) : ('Target subdomain ' + subdomainUrl + ' (not yet published)'));
      } else {
        link.hidden = true;
        link.href = '';
        link.textContent = '';
      }
    }

    ['btn-publish-subdomain', 'btn-review-publish-subdomain'].forEach(function (id) {
      const btn = $(id);
      if (btn) {
        btn.disabled = Boolean(state.publish.publishing);
        btn.textContent = state.publish.publishing ? 'Publishing…' : 'Publish Subdomain';
      }
    });

    renderSiteBuildResult(state.site && state.site.last_build, slug);
  }

  function showStepError(msg) {
    const box = $('wizard-step-error');
    if (box) {
      box.hidden = false;
      box.textContent = msg;
    }
    showStatus(msg, true);
  }

  function clearStepError() {
    const box = $('wizard-step-error');
    if (box) {
      box.hidden = true;
      box.textContent = '';
    }
  }

  function syncAssetStatusLabels(kit) {
    const assetUrls = (kit && kit.visuals && kit.visuals.asset_urls) || {};
    const customAssets = (kit && kit.visuals && kit.visuals.custom_assets) || (state.visuals && state.visuals.custom_assets) || {};
    ['mark', 'logo', 'hero_graphic'].forEach(function (slot) {
      const stEl = $('asset-status-' + slot);
      if (!stEl) return;
      const url = assetUrls[slot];
      const meta = customAssets[slot];
      if (url && typeof url === 'string' && url.trim()) {
        stEl.textContent = 'Custom asset active: ' + url.split('?')[0];
      } else if (meta && meta.filename) {
        stEl.textContent = 'Uploaded & sanitized: ' + meta.filename + (meta.bytes ? ' (' + meta.bytes + ' B)' : '');
      } else {
        stEl.textContent = DEFAULT_ASSET_STATUS_LABELS[slot];
      }
    });
  }

  function applyKitToState(kit) {
    if (!kit || typeof kit !== 'object') return false;
    const nextSlug = typeof kit.slug === 'string' ? kit.slug.trim().toLowerCase() : state.slug;
    const nextIdentity = Object.assign({}, DEFAULT_STUDIO_STATE.identity, kit.identity || {});
    const resolvedAddr = nextIdentity.address || nextIdentity.street_address || (kit.dossier && kit.dossier.address) || '';
    nextIdentity.address = resolvedAddr;
    nextIdentity.street_address = nextIdentity.street_address || resolvedAddr;
    const nextDossier = Object.assign({}, DEFAULT_STUDIO_STATE.dossier, kit.dossier || {});
    const nextSchemas = Object.assign({}, DEFAULT_STUDIO_STATE.schemas, kit.schemas || {});
    if (
      FB.containsParentBrand(nextSlug) ||
      FB.containsParentBrand(JSON.stringify(nextIdentity)) ||
      FB.containsParentBrand(JSON.stringify(nextDossier)) ||
      FB.containsParentBrand(JSON.stringify(nextSchemas))
    ) {
      return false;
    }
    const prevSlug = state.slug;
    state.slug = nextSlug;
    if (nextSlug !== prevSlug) {
      clearTemplatePdfPreview();
    }
    if (kit.isolation_mode === 'CLIENT-ISOLATED' || kit.isolated === true) {
      state.isolation_mode = 'CLIENT-ISOLATED';
    } else {
      state.isolation_mode = 'STANDARD';
    }
    state.identity = nextIdentity;
    state.dossier = nextDossier;
    state.theme = Object.assign({}, DEFAULT_STUDIO_STATE.theme, kit.theme || {});
    state.schemas = nextSchemas;
    state.visuals = {
      emblem_style: (kit.visuals && kit.visuals.emblem_style) || DEFAULT_STUDIO_STATE.visuals.emblem_style,
      backdrop_style: (kit.visuals && kit.visuals.backdrop_style) || DEFAULT_STUDIO_STATE.visuals.backdrop_style,
      custom_assets: Object.assign({}, (kit.visuals && kit.visuals.custom_assets) || {})
    };
    if (Array.isArray(kit.document_schemas)) {
      state.document_schemas = kit.document_schemas.slice();
    }
    if (kit.current_step) {
      state.currentStep = Math.max(1, Math.min(5, Number(kit.current_step) || 1));
    }
    const rawWeb = (kit.website && typeof kit.website === 'object') ? kit.website : {};
    const legacyWebsiteUrl = String(nextSchemas.website_url || kit.website_url || '').trim();
    if (kit.site && typeof kit.site === 'object') {
      state.site = Object.assign({
        enabled: false,
        title: '',
        description: '',
        base_url: rawWeb.base_url || kit.base_url || legacyWebsiteUrl || '',
        contact_email: rawWeb.contact_email || '',
        index_body: '',
        extra_pages: cloneDefaultSiteState().extra_pages,
        last_build: null
      }, kit.site);
      if (!state.site.base_url) {
        state.site.base_url = rawWeb.base_url || kit.base_url || legacyWebsiteUrl || '';
      }
      if (!state.site.contact_email) {
        state.site.contact_email = rawWeb.contact_email || '';
      }
      if (!kit.site.last_build) {
        state.site.last_build = null;
      }
    } else {
      state.site = {
        enabled: Boolean(rawWeb.enabled || rawWeb.website_enabled || kit.website_enabled),
        title: rawWeb.site_title || kit.site_title || '',
        description: rawWeb.site_description || rawWeb.description || kit.site_description || '',
        base_url: rawWeb.base_url || kit.base_url || legacyWebsiteUrl || '',
        contact_email: rawWeb.contact_email || '',
        index_body: rawWeb.index_body || kit.index_body || '',
        extra_pages: cloneDefaultSiteState().extra_pages,
        last_build: null
      };
    }
    const legacyDocIssuer = String(nextSchemas.doc_issuer || kit.doc_issuer || '').trim();
    if (legacyDocIssuer && !state.sharedDefaults.issuer_line && !FB.containsParentBrand(legacyDocIssuer)) {
      state.sharedDefaults.issuer_line = legacyDocIssuer;
      writeTemplateDefaultsIntoForm();
    }
    state.customAssetUrls = Object.assign({}, (kit.visuals && kit.visuals.asset_urls) || {});
    state.clearedSlots = {};
    const kitPub = (kit.publish && typeof kit.publish === 'object') ? kit.publish : null;
    const rawPubStatus = String(
      (kitPub && (kitPub.publish_status || kitPub.status)) || kit.publish_status || 'unpublished'
    ).toLowerCase();
    state.publish = {
      slug: String((kitPub && (kitPub.subdomain_slug || kitPub.slug)) || nextSlug || '').trim().toLowerCase(),
      status: (rawPubStatus === 'published' || rawPubStatus === 'stale') ? rawPubStatus : 'unpublished',
      subdomain_url: (kitPub && kitPub.subdomain_url) || buildSubdomainUrl(nextSlug),
      sha256: (kitPub && kitPub.sha256) || null,
      published_at: (kitPub && kitPub.published_at) || null,
      publishing: false,
      site_stale: Boolean(kitPub && kitPub.site_stale)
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

    const fresh = makeDefaultState();
    state.currentStep = 1;
    state.currentStepIndex = 0;
    state.activeStepIndex = 0;
    state.slug = fresh.slug;
    clearTemplatePdfPreview();
    state.isolation_mode = fresh.isolation_mode;
    state.identity = fresh.identity;
    state.dossier = fresh.dossier;
    state.theme = fresh.theme;
    state.schemas = fresh.schemas;
    state.visuals = fresh.visuals;
    state.enabledTemplates = fresh.enabledTemplates;
    state.sharedDefaults = fresh.sharedDefaults;
    state.site = fresh.site;
    state.document_schemas = fresh.document_schemas;
    state.latestKit = null;
    state.localAssetUrls = {};
    state.customAssetUrls = {};
    state.clearedSlots = {};
    state.lastSelectedTenant = '';
    state.generative = fresh.generative;
    state.publish = fresh.publish;

    const promptInput = $('gen-prompt-input');
    if (promptInput) promptInput.value = '';
    const aiSum = $('input-ai-summary');
    if (aiSum) aiSum.value = '';
    const aiStat = $('ai-autofill-status');
    if (aiStat) aiStat.textContent = '';
    ['mark', 'logo', 'hero_graphic'].forEach(function (slot) {
      const input = $('upload-' + slot);
      if (input) input.value = '';
    });

    writeStateIntoForm();
    writeTemplateDefaultsIntoForm();
    renderTemplateSwitches();
    syncAssetStatusLabels(null);
    setDirty(false);
    loadAssistantSession();
    renderGenerativePanel();
    renderPublishStatus(state.publish, state.slug);
    goToStep(1, true);
    renderLivePreview(buildLocalBrandKit(buildRequestPayload()));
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

  function val(id, fallback) {
    const el = $(id);
    return el && el.value !== undefined && el.value !== null ? String(el.value) : (fallback || '');
  }

  function setVal(id, value) {
    const el = $(id);
    if (el) el.value = value || '';
  }

  function setActiveStep(stepIndex) {
    const bounded = Math.max(0, Math.min(WIZARD_STEPS.length - 1, Number(stepIndex) || 0));
    state.currentStepIndex = bounded;
    state.activeStepIndex = bounded;
    goToStep(bounded + 1, true);
  }

  function containsScriptMarkup(text) {
    return /<\s*\/?\s*script\b|javascript\s*:/i.test(String(text || ''));
  }

  function updateSiteToggleUi() {
    const toggle = $('toggle-zola-website');
    const pill = $('site-enabled-pill');
    const hint = $('site-subdomain-hint');
    const enabled = Boolean(toggle && toggle.checked);
    if (pill) {
      pill.textContent = enabled ? 'ENABLED' : 'DISABLED';
      pill.className = 'fd-wcag-badge ' + (enabled ? 'is-pass' : 'is-fail');
    }
    if (hint) {
      const slugVal = ($('input-slug') && $('input-slug').value.trim().toLowerCase()) || state.slug || 'partner';
      hint.textContent = 'https://' + slugVal + '.fieldit.app/site/';
    }
  }

  function renderSiteBuildResult(buildInfo, slug) {
    const box = $('site-build-result');
    const summary = $('site-build-summary');
    const meta = $('site-build-meta');
    const link = $('site-preview-link');
    if (!box) return;
    const isStale = Boolean(
      (buildInfo && Object.prototype.hasOwnProperty.call(buildInfo, 'site_stale'))
        ? buildInfo.site_stale
        : (state.publish && state.publish.site_stale)
    );
    if (!buildInfo && !isStale) {
      box.hidden = true;
      box.dataset.siteStale = 'false';
      return;
    }
    box.hidden = false;
    box.dataset.siteStale = isStale ? 'true' : 'false';
    const info = buildInfo || {};
    const previewUrl = info.preview_url || ('https://' + (slug || state.slug) + '.fieldit.app/site/');
    if (link) {
      link.href = previewUrl;
      link.textContent = 'Open Live Preview (' + previewUrl + ') →';
    }
    if (summary) {
      summary.textContent = isStale
        ? 'STALE — Brand changed since last site build. Rebuild site to sync.'
        : (info.published ? 'Site compiled & atomically published' : 'Site compiled & persisted');
      summary.className = isStale ? 'text-[#F59E0B]' : 'text-[#4ADE80]';
    }
    if (meta) {
      const sha = String(info.manifest_sha256 || '').slice(0, 16);
      const pages = Array.isArray(info.pages) ? info.pages.join(', ') : '';
      const baseMeta = (info.zola_version || info.file_count || sha || pages)
        ? ('Zola ' + (info.zola_version || '0.23.6') +
          ' · ' + (info.file_count || 0) + ' files' +
          (sha ? (' · sha256=' + sha + '…') : '') +
          (pages ? (' · pages: ' + pages) : ''))
        : '';
      meta.textContent = isStale
        ? (baseMeta ? (baseMeta + ' · Rebuild required') : 'Click Build & Publish Site to rebuild with latest brand updates.')
        : baseMeta;
    }
  }

  function readFormIntoState() {
    state.identity.brand_name = val('input-brand-name').trim();
    const prevSlug = state.slug;
    const nextSlug = val('input-slug').trim().toLowerCase();
    state.slug = nextSlug;
    if (nextSlug !== prevSlug) {
      clearTemplatePdfPreview();
    }
    state.identity.workspace_title = val('input-workspace-title').trim();
    state.identity.domain = val('input-domain').trim().toLowerCase();
    state.identity.tagline = val('input-tagline').trim();
    state.identity.footer_label = val('input-footer-label').trim();
    state.identity.support_label = val('input-support-label').trim();
    state.identity.legal_entity = val('input-legal-entity').trim();
    const addrVal = (val('input-street-address') || val('input-address')).trim();
    state.identity.address = addrVal.slice(0, 160);
    state.identity.street_address = addrVal;
    state.identity.phone = val('input-phone').trim().slice(0, 40);
    state.identity.industry = val('input-industry').trim().slice(0, 80);
    state.identity.core_services = (val('input-core-services') || val('input-services')).trim();
    state.identity.brand_tone = (val('input-brand-tone') || val('select-brand-tone')).trim() || 'Technical & Precise';

    state.dossier.legal_entity = state.identity.legal_entity;
    state.dossier.industry = state.identity.industry;
    state.dossier.phone = state.identity.phone;
    state.dossier.address = state.identity.street_address;
    state.dossier.services = state.identity.core_services;
    state.dossier.brand_tone = state.identity.brand_tone;
    state.isolation_mode = val('select-isolation-mode') || 'STANDARD';

    state.theme.primary = (val('hex-primary') || '#38BDF8').trim().toUpperCase();
    state.theme.secondary = (val('hex-secondary') || '#818CF8').trim().toUpperCase();
    state.theme.canvas = (val('hex-canvas') || '#0B0D14').trim().toUpperCase();
    state.theme.surface = (val('hex-surface') || '#111827').trim().toUpperCase();
    state.theme.font_display = val('select-font-display') || 'Space Grotesk';
    state.theme.font_body = val('select-font-body') || 'Inter';
    state.theme.font_mono = val('select-font-mono') || 'JetBrains Mono';

    if ($('input-website-url')) {
      state.schemas.website_url = val('input-website-url').trim();
    }
    if ($('input-doc-issuer')) {
      state.schemas.doc_issuer = val('input-doc-issuer').trim();
    }
    state.schemas.doc_template = val('select-doc-template') || 'whitelabel_brand_kit';
    state.schemas.doc_footer_note = val('input-doc-footer-note').trim();
    state.schemas.site_cta = val('input-site-cta').trim();

    const zolaToggle = $('toggle-zola-website');
    if (zolaToggle) {
      state.site.enabled = Boolean(zolaToggle.checked);
    }
    const titleEl = $('input-zola-site-title');
    if (titleEl) state.site.title = (titleEl.value || '').trim();
    const baseUrlEl = $('input-site-base-url');
    if (baseUrlEl) state.site.base_url = (baseUrlEl.value || '').trim();
    const descEl = $('input-zola-site-description');
    if (descEl) state.site.description = (descEl.value || '').trim();
    const contactEmailEl = $('input-site-contact-email');
    if (contactEmailEl) state.site.contact_email = (contactEmailEl.value || '').trim();
    const bodyEl = $('input-site-index-body');
    if (bodyEl) state.site.index_body = (bodyEl.value || '').trim();

    state.site.extra_pages = ['services', 'contact', 'terms'].map(function (pageSlug) {
      const enEl = $('site-page-' + pageSlug + '-enabled');
      const tEl = $('site-page-' + pageSlug + '-title');
      const dEl = $('site-page-' + pageSlug + '-desc');
      const bEl = $('site-page-' + pageSlug + '-body');
      return {
        slug: pageSlug,
        enabled: enEl ? Boolean(enEl.checked) : true,
        title: tEl ? (tEl.value || '').trim() : pageSlug,
        description: dEl ? (dEl.value || '').trim() : '',
        body: bEl ? (bEl.value || '').trim() : ''
      };
    });

    const schemaChecks = Array.from(document.querySelectorAll('input[data-schema-id]'));
    if (schemaChecks.length > 0) {
      state.document_schemas = schemaChecks
        .filter(function (cb) { return cb.checked; })
        .map(function (cb) { return cb.dataset.schemaId; });
    }
  }

  function syncColorInputs(key, hex) {
    const clean = HEX_RE.test(hex || '') ? hex.toUpperCase() : '#38BDF8';
    const picker = $('color-' + key);
    const text = $('hex-' + key);
    if (picker) picker.value = clean;
    if (text) text.value = clean;
  }

  function populateFontSelect(selectId, fontList, selectedVal) {
    const sel = $(selectId);
    if (!sel || !Array.isArray(fontList) || fontList.length === 0) return;
    sel.textContent = '';
    fontList.forEach(function (fontName) {
      const opt = document.createElement('option');
      opt.value = fontName;
      opt.textContent = fontName;
      if (fontName === selectedVal) opt.selected = true;
      sel.appendChild(opt);
    });
    if (selectedVal && fontList.indexOf(selectedVal) !== -1) {
      sel.value = selectedVal;
    } else {
      sel.value = fontList[0];
    }
  }

  function updateAssetSlotLabels() {
    syncAssetStatusLabels({ visuals: { custom_assets: state.visuals.custom_assets, asset_urls: state.customAssetUrls } });
  }

  function syncZolaFieldsVisibility() {
    const toggle = $('toggle-zola-website');
    const fields = $('zola-site-fields');
    if (fields && toggle) {
      fields.hidden = !toggle.checked;
    }
  }

  function renderSchemaCheckboxes() {
    const grid = $('document-schemas-grid');
    if (!grid) return;
    grid.textContent = '';
    const selectedSet = new Set(state.document_schemas || []);
    state.availableSchemas.forEach(function (schema) {
      const lbl = document.createElement('label');
      lbl.className = 'fd-schema-item';

      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.dataset.schemaId = schema.id;
      cb.checked = selectedSet.has(schema.id);
      cb.className = 'mt-0.5';
      cb.addEventListener('change', function () {
        readFormIntoState();
        updateSchemaCount();
        scheduleDraftSave();
      });

      const textWrap = document.createElement('span');
      textWrap.className = 'flex flex-col gap-0.5';

      const nameEl = document.createElement('span');
      nameEl.className = 'font-mono text-xs text-[#F8FAFC]';
      nameEl.textContent = schema.label;

      const catEl = document.createElement('span');
      catEl.className = 'font-mono text-[10px] text-[#94A3B8]';
      catEl.textContent = schema.category + ' · ' + schema.id + '.typ';

      textWrap.appendChild(nameEl);
      textWrap.appendChild(catEl);
      lbl.appendChild(cb);
      lbl.appendChild(textWrap);
      grid.appendChild(lbl);
    });
    updateSchemaCount();
  }

  function updateSchemaCount() {
    const el = $('schemas-selected-count');
    if (!el) return;
    const count = (state.document_schemas || []).length;
    el.textContent = count + ' selected';
  }

  function writeStateIntoForm() {
    setVal('input-brand-name', state.identity.brand_name);
    setVal('input-slug', state.slug);
    setVal('input-workspace-title', state.identity.workspace_title);
    setVal('input-domain', state.identity.domain);
    setVal('input-tagline', state.identity.tagline);
    setVal('input-footer-label', state.identity.footer_label);
    setVal('input-support-label', state.identity.support_label);
    setVal('input-legal-entity', state.identity.legal_entity || state.dossier.legal_entity);
    setVal('input-street-address', state.identity.address || state.identity.street_address || state.dossier.address);
    setVal('input-phone', state.identity.phone || state.dossier.phone);
    setVal('input-industry', state.identity.industry || state.dossier.industry);
    setVal('input-core-services', state.identity.core_services || state.dossier.services);
    setVal('input-brand-tone', state.identity.brand_tone || state.dossier.brand_tone || 'Technical & Precise');
    setVal('select-isolation-mode', state.isolation_mode || 'STANDARD');

    syncColorInputs('primary', state.theme.primary);
    syncColorInputs('secondary', state.theme.secondary);
    syncColorInputs('canvas', state.theme.canvas);
    syncColorInputs('surface', state.theme.surface);

    populateFontSelect('select-font-display', state.fonts.display, state.theme.font_display || 'Space Grotesk');
    populateFontSelect('select-font-body', state.fonts.body, state.theme.font_body || 'Inter');
    populateFontSelect('select-font-mono', state.fonts.mono, state.theme.font_mono || 'JetBrains Mono');

    setVal('select-doc-template', state.schemas.doc_template || 'whitelabel_brand_kit');
    setVal('input-doc-footer-note', state.schemas.doc_footer_note);
    setVal('input-site-cta', state.schemas.site_cta);

    const zolaToggle = $('toggle-zola-website');
    if (zolaToggle) zolaToggle.checked = Boolean(state.site && state.site.enabled);
    setVal('input-zola-site-title', state.site && state.site.title);
    setVal('input-site-base-url', state.site && state.site.base_url);
    setVal('input-zola-site-description', state.site && state.site.description);
    setVal('input-site-contact-email', state.site && state.site.contact_email);
    const bodyEl = $('input-site-index-body');
    if (bodyEl) bodyEl.value = (state.site && state.site.index_body) || '';
    syncZolaFieldsVisibility();

    const pagesBySlug = {};
    ((state.site && state.site.extra_pages) || []).forEach(function (p) {
      if (p && p.slug) pagesBySlug[p.slug] = p;
    });
    ['services', 'contact', 'terms'].forEach(function (pageSlug) {
      const p = pagesBySlug[pageSlug];
      if (!p) return;
      const enEl = $('site-page-' + pageSlug + '-enabled');
      const tEl = $('site-page-' + pageSlug + '-title');
      const dEl = $('site-page-' + pageSlug + '-desc');
      const bEl = $('site-page-' + pageSlug + '-body');
      if (enEl) enEl.checked = p.enabled !== false;
      if (tEl) tEl.value = p.title || '';
      if (dEl) dEl.value = p.description || '';
      if (bEl) bEl.value = p.body || '';
    });
    updateSiteToggleUi();
    renderSiteBuildResult(state.site && state.site.last_build, state.slug);

    renderStyleChips();
    renderPresetCards();
    renderSchemaCheckboxes();
    updateAssetSlotLabels();
    syncAssistantIsolationUI();
  }

  function validateStep(stepNum) {
    readFormIntoState();

    if (stepNum === 1) {
      if (!state.identity.brand_name) {
        return 'Brand / Company Name is required before continuing.';
      }
      if (!state.slug) {
        return 'Tenant Slug is required before continuing.';
      }
      if (!SLUG_RE.test(state.slug)) {
        return 'Tenant Slug must be 2–48 lowercase letters, numbers, or hyphens (starting with a letter or number).';
      }
      if (state.identity.domain && !DOMAIN_RE.test(state.identity.domain)) {
        return 'Custom Domain format is invalid (expected e.g. ops.partner.example).';
      }
      if (FB.containsParentBrand(state.slug.replace(/-/g, ' ')) || FB.containsParentBrand(state.slug)) {
        return 'Tenant Slug contains a restricted parent-brand identifier. Use an independent white-label slug.';
      }
      const step1Fields = [
        ['Brand / Company Name', state.identity.brand_name],
        ['Workspace Title', state.identity.workspace_title],
        ['Custom Domain', state.identity.domain],
        ['Workspace Tagline', state.identity.tagline],
        ['Footer Label', state.identity.footer_label],
        ['Support Contact', state.identity.support_label],
        ['Legal Entity', state.identity.legal_entity],
        ['Street Address', state.identity.street_address],
        ['Phone', state.identity.phone],
        ['Industry', state.identity.industry],
        ['Core Services', state.identity.core_services],
        ['Brand Tone', state.identity.brand_tone]
      ];
      for (let i = 0; i < step1Fields.length; i++) {
        if (FB.containsParentBrand(step1Fields[i][1])) {
          return step1Fields[i][0] + ' contains a restricted parent-brand identifier and cannot be used.';
        }
      }
      return '';
    }

    if (stepNum === 2) {
      return '';
    }

    if (stepNum === 3) {
      const hexPairs = [
        ['Primary Accent', state.theme.primary],
        ['Secondary Accent', state.theme.secondary],
        ['Canvas Background', state.theme.canvas],
        ['Panel Surface', state.theme.surface]
      ];
      for (let i = 0; i < hexPairs.length; i++) {
        if (!HEX_RE.test(hexPairs[i][1])) {
          return hexPairs[i][0] + ' must be a valid 6-digit hex color (#RRGGBB).';
        }
      }
      return '';
    }

    if (stepNum === 4) {
      if (state.site.enabled) {
        const siteTitle = state.site.title || state.identity.brand_name;
        if (!siteTitle) {
          return 'Site Title is required when Zola Website provisioning is enabled.';
        }
        const siteFields = [
          ['Site Title', state.site.title],
          ['Site Base URL', state.site.base_url],
          ['Site Description', state.site.description],
          ['Site Contact Email', state.site.contact_email],
          ['Landing Page Markdown', state.site.index_body]
        ];
        for (let i = 0; i < siteFields.length; i++) {
          if (FB.containsParentBrand(siteFields[i][1])) {
            return siteFields[i][0] + ' contains a restricted parent-brand identifier.';
          }
        }
        if (containsScriptMarkup(JSON.stringify(state.site))) {
          return 'Raw <script> tags or javascript: URIs are forbidden in static website pages.';
        }
      }
      return '';
    }

    return '';
  }

  function validateAllSteps() {
    for (let s = 1; s <= 4; s++) {
      const err = validateStep(s);
      if (err) return { step: s, error: err };
    }
    return { step: 0, error: '' };
  }

  function renderReviewSummary() {
    readFormIntoState();
    const host = $('wizard-review-summary');

    function buildCard(titleText, rows) {
      const card = document.createElement('div');
      card.className = 'fd-review-card';

      const heading = document.createElement('span');
      heading.className = 'font-mono text-[10px] uppercase tracking-wider text-[#7DD3FC] font-semibold pb-1 fd-hairline-b';
      heading.textContent = titleText;
      card.appendChild(heading);

      rows.forEach(function (pair) {
        const row = document.createElement('div');
        row.className = 'fd-review-kv';
        const k = document.createElement('span');
        k.className = 'text-[#94A3B8] shrink-0';
        k.textContent = pair[0];
        const v = document.createElement('span');
        v.className = 'text-[#F8FAFC] text-right truncate';
        v.textContent = pair[1] || '—';
        row.appendChild(k);
        row.appendChild(v);
        card.appendChild(row);
      });
      return card;
    }

    if (host) {
      host.textContent = '';

      host.appendChild(buildCard('Identity & Dossier', [
        ['Brand', state.identity.brand_name],
        ['Slug', state.slug],
        ['Legal Entity', state.identity.legal_entity],
        ['Industry', state.identity.industry],
        ['Brand Tone', state.identity.brand_tone],
        ['Phone', state.identity.phone],
        ['Address', state.identity.street_address],
        ['Support', state.identity.support_label]
      ]));

      const wcagPass = state.latestKit && state.latestKit.wcag_contrast
        ? (state.latestKit.wcag_contrast.passes_aa ? 'PASS (WCAG 2.1 AA)' : 'WARNING')
        : 'PENDING PREVIEW';

      host.appendChild(buildCard('Theme & Typography', [
        ['WCAG Status', wcagPass],
        ['Primary / Sec', state.theme.primary + ' / ' + state.theme.secondary],
        ['Canvas / Surf', state.theme.canvas + ' / ' + state.theme.surface],
        ['Display Font', state.theme.font_display],
        ['Body Font', state.theme.font_body],
        ['Mono Font', state.theme.font_mono]
      ]));

      const customAssets = (state.visuals && state.visuals.custom_assets) || {};
      host.appendChild(buildCard('Brand Kit & Assets', [
        ['Emblem Style', state.visuals.emblem_style],
        ['Backdrop', state.visuals.backdrop_style],
        ['Mark Slot', customAssets.mark ? customAssets.mark.filename : 'Generated SVG'],
        ['Logo Slot', customAssets.logo ? customAssets.logo.filename : 'Generated SVG'],
        ['Hero Slot', customAssets.hero_graphic ? customAssets.hero_graphic.filename : 'Generated SVG']
      ]));

      const activeTemplateList = state.templatesCatalog.length > 0
        ? state.enabledTemplates
        : (state.enabledTemplates.length > 0 ? state.enabledTemplates : (state.document_schemas || []));
      const activeTemplateSummary = state.templatesCatalog.length > 0
        ? (activeTemplateList.length + ' / ' + state.templatesCatalog.length + ' enabled')
        : (String(activeTemplateList.length) + ' enabled');
      host.appendChild(buildCard('Website & Schemas', [
        ['Zola Website', state.site.enabled ? 'Enabled' : 'Disabled'],
        ['Site Title', state.site.enabled ? (state.site.title || state.identity.brand_name) : '—'],
        ['Typst Templates', activeTemplateSummary],
        ['Selected', activeTemplateList.join(', ') || 'None']
      ]));
    }

    const pill = $('review-isolation-pill');
    if (pill && FB && typeof FB.containsParentBrand === 'function') {
      const hasLeak = Boolean(FB.containsParentBrand(JSON.stringify(buildRequestPayload())));
      pill.textContent = hasLeak ? 'PARENT BRAND DETECTED' : 'ZERO PARENT MARKS';
      pill.className = 'fd-wcag-badge ' + (hasLeak ? 'is-fail' : 'is-pass');
    }
  }

  function goToStep(targetStep, skipValidation) {
    const step = Math.max(1, Math.min(5, Number(targetStep) || 1));
    if (!skipValidation && step > state.currentStep) {
      for (let s = state.currentStep; s < step; s++) {
        const err = validateStep(s);
        if (err) {
          showStepError(err);
          return false;
        }
      }
    }
    clearStepError();
    state.currentStep = step;

    const tabs = Array.from(document.querySelectorAll('.fd-brand-tab[data-step]'));
    tabs.forEach(function (t) {
      const tabStep = Number(t.dataset.step);
      const active = tabStep === step;
      const completed = tabStep < step;
      t.classList.toggle('is-active', active);
      t.classList.toggle('is-complete', completed);
      t.classList.toggle('is-completed', completed);
      t.setAttribute('aria-selected', String(active));
      t.setAttribute('tabindex', active ? '0' : '-1');
      const badge = t.querySelector('.fd-step-badge');
      if (badge) badge.textContent = completed ? '✓' : String(tabStep);
    });

    const panels = Array.from(document.querySelectorAll('[data-step-panel]'));
    panels.forEach(function (p) {
      p.hidden = Number(p.dataset.stepPanel) !== step;
    });

    const templatesTab = $('tab-templates');
    if (templatesTab) {
      templatesTab.classList.remove('is-active');
      templatesTab.setAttribute('aria-selected', 'false');
      templatesTab.setAttribute('tabindex', '-1');
    }
    const templatesPanel = $('panel-templates');
    if (templatesPanel) {
      templatesPanel.hidden = true;
    }

    const pct = Math.round((step / 5) * 100);
    const fill = $('wizard-progress-fill');
    if (fill) fill.style.width = pct + '%';
    const bar = $('wizard-progress-bar');
    if (bar) bar.setAttribute('aria-valuenow', String(step));
    const lbl = $('wizard-step-label');
    if (lbl) lbl.textContent = STEP_TITLES[step] || '';
    const pctEl = $('wizard-progress-pct');
    if (pctEl) pctEl.textContent = pct + '%';
    const indicator = $('brand-step-indicator');
    if (indicator) indicator.textContent = 'Step ' + step + ' of 5';

    const backBtn = $('btn-wizard-back');
    if (backBtn) backBtn.disabled = step <= 1;
    const nextBtn = $('btn-wizard-next');
    const nextLbl = $('btn-wizard-next-label');
    if (nextBtn) {
      nextBtn.disabled = step >= 5;
      if (nextLbl) nextLbl.textContent = step >= 5 ? 'Step 5 Complete' : 'Next Step →';
    }

    if (step === 5) {
      renderReviewSummary();
    }
    saveDraftNow(true);
    return true;
  }

  function syncPresetCardSelection() {
    const grid = $('preset-cards-grid');
    if (!grid) return;
    const children = grid.children || [];
    for (let i = 0; i < children.length; i += 1) {
      const btn = children[i];
      const presetId = (btn && btn.dataset && btn.dataset.presetId) || '';
      const active = Boolean(state.theme.preset_id) && state.theme.preset_id === presetId;
      if (btn && btn.classList && typeof btn.classList.toggle === 'function') {
        btn.classList.toggle('is-active', active);
      } else if (btn) {
        btn.className = 'fd-preset-card' + (active ? ' is-active' : '');
      }
    }
  }

  function renderPresetCards() {
    const grid = $('preset-cards-grid');
    if (!grid) return;
    const existing = grid.children || [];
    let matchesExisting = existing.length === state.presets.length;
    if (matchesExisting) {
      for (let i = 0; i < state.presets.length; i += 1) {
        const btn = existing[i];
        const presetId = (btn && btn.dataset && btn.dataset.presetId) || '';
        if (presetId !== state.presets[i].id) {
          matchesExisting = false;
          break;
        }
      }
    }
    if (matchesExisting) {
      syncPresetCardSelection();
      return;
    }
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
        readFormIntoState();
        state.theme.preset_id = preset.id;
        state.theme.canvas = preset.canvas;
        state.theme.surface = preset.surface;
        state.theme.primary = preset.primary;
        state.theme.secondary = preset.secondary;
        state.visuals.emblem_style = preset.emblem_style;
        state.visuals.backdrop_style = preset.backdrop_style;
        writeStateIntoForm();
        setDirty(true);
        schedulePreview();
        scheduleDraftSave();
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
          setDirty(true);
          schedulePreview();
          scheduleDraftSave();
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
          setDirty(true);
          schedulePreview();
          scheduleDraftSave();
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
    const fallbackSvgs = buildProceduralSvgs(kit);
    const svgs = Object.assign({}, fallbackSvgs, kit.generated_svgs || {});
    const rawAssetUrls = (kit.visuals && kit.visuals.asset_urls) || {};
    const assetUrls = {};
    ['mark', 'logo', 'hero_graphic'].forEach(function (slot) {
      if (!state.clearedSlots[slot]) {
        const resolved = state.customAssetUrls[slot] || rawAssetUrls[slot];
        if (resolved) assetUrls[slot] = resolved;
      }
    });
    const previewSlot = state.generative.previewDraftSlot;
    const previewRecord = previewSlot && state.generative.drafts && state.generative.drafts[previewSlot];
    const draftBadge = $('preview-draft-badge');
    let isPreviewingDraft = false;

    if (previewSlot && previewRecord && previewRecord.status === 'staged') {
      assetUrls[previewSlot] = getDraftPreviewUrl(previewSlot, previewRecord);
      isPreviewingDraft = true;
    } else if (previewSlot) {
      state.generative.previewDraftSlot = null;
    }

    if (draftBadge) {
      if (isPreviewingDraft) {
        const slotLabel = GEN_SLOT_LABELS[previewSlot] || previewSlot;
        draftBadge.hidden = false;
        draftBadge.textContent = 'DRAFT PREVIEW: ' + slotLabel.toUpperCase();
      } else {
        draftBadge.hidden = true;
        draftBadge.textContent = 'DRAFT PREVIEW';
      }
    }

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
    const previewSlug = state.slug || (kit.slug && kit.slug !== 'partner-preview' ? kit.slug : '') || 'new-tenant';
    setText('preview-slug-badge', previewSlug);
    setText('pv-header-workspace', ident.workspace_title || 'OPERATIONS COMMAND');
    const headerBrand = setText('pv-header-brand', (ident.brand_name || 'PARTNER').toUpperCase());
    if (headerBrand && headerBrand.style) headerBrand.style.color = tokens.accent_primary || '#38BDF8';
    setText('pv-hero-title', ident.brand_name || 'Partner Workspace');
    setText('pv-hero-workspace', ident.workspace_title || 'OPERATIONS COMMAND');
    setText('pv-hero-tagline', ident.tagline || '');
    setText('pv-footer-label', ident.footer_label || '');
    setText('pv-support-label', ident.support_label || '');

    const statusBadge = $('pv-status-badge');
    if (statusBadge) {
      statusBadge.textContent = state.isolation_mode === 'CLIENT-ISOLATED' ? '[CLIENT-ISOLATED]' : '[STANDARD]';
    }

    const toSvgDataUri = typeof FB.svgToDataUri === 'function'
      ? FB.svgToDataUri
      : function (svg) { return svg ? 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg) : ''; };

    const faviconImg = $('pv-favicon-img');
    if (faviconImg) faviconImg.src = toSvgDataUri(svgs.favicon || fallbackSvgs.favicon);

    const emblemImg = $('pv-emblem-img');
    if (emblemImg) {
      emblemImg.src = assetUrls.mark || assetUrls.logo || toSvgDataUri(svgs.emblem || fallbackSvgs.emblem);
    }

    const wordmarkImg = $('pv-wordmark-img');
    if (wordmarkImg) {
      wordmarkImg.src = assetUrls.logo || toSvgDataUri(svgs.wordmark || fallbackSvgs.wordmark);
    }

    const motifImg = $('pv-card-motif-img');
    if (motifImg) {
      motifImg.src = toSvgDataUri(svgs.card_motif || fallbackSvgs.card_motif);
    }

    const heroBanner = $('pv-hero-banner');
    if (heroBanner) {
      const bgSrc = assetUrls.hero_graphic || toSvgDataUri(svgs.hero_backdrop || fallbackSvgs.hero_backdrop);
      heroBanner.style.backgroundImage = bgSrc ? 'url("' + bgSrc + '")' : 'none';
    }

    if (kit.wcag_contrast) {
      renderWcagChecks(kit.wcag_contrast);
    }
    if (state.currentStep === 5) {
      renderReviewSummary();
    }
  }

  function buildRequestPayload() {
    readFormIntoState();
    const canonicalSite = {
      enabled: Boolean(state.site.enabled),
      title: state.site.title || '',
      description: state.site.description || '',
      base_url: state.site.base_url || '',
      contact_email: state.site.contact_email || '',
      index_body: state.site.index_body || '',
      extra_pages: (state.site.extra_pages || []).map(function (p) { return Object.assign({}, p); })
    };
    return {
      slug: state.slug || 'partner-preview',
      isolated: state.isolation_mode === 'CLIENT-ISOLATED',
      isolation_mode: state.isolation_mode,
      identity: Object.assign({}, state.identity),
      dossier: Object.assign({}, state.dossier),
      theme: Object.assign({}, state.theme),
      schemas: Object.assign({}, state.schemas),
      visuals: {
        emblem_style: state.visuals.emblem_style,
        backdrop_style: state.visuals.backdrop_style,
        custom_assets: Object.assign({}, state.visuals.custom_assets || {})
      },
      website: {
        enabled: canonicalSite.enabled,
        website_enabled: canonicalSite.enabled,
        site_title: canonicalSite.title,
        site_description: canonicalSite.description,
        description: canonicalSite.description,
        base_url: canonicalSite.base_url,
        index_body: canonicalSite.index_body,
        contact_email: canonicalSite.contact_email
      },
      site: canonicalSite,
      document_schemas: (state.document_schemas || []).slice(),
      current_step: state.currentStep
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

  function saveDraftNow(silent) {
    if (silent && !state.slug) return;
    const payload = buildRequestPayload();
    const targetSlug = state.slug || FB.getActiveTenantSlug() || 'new-tenant';
    FB.saveLocalDraft(buildDraftSnapshot(payload), targetSlug);
    if (!silent) {
      if (state.slug && !FB.containsParentBrand(state.slug)) {
        FB.setActiveTenantSlug(state.slug);
      }
      showStatus('Saved tenant draft for "' + targetSlug + '" to browser local storage.', false);
    }
  }

  function scheduleDraftSave() {
    if (draftSaveTimer) clearTimeout(draftSaveTimer);
    draftSaveTimer = setTimeout(function () {
      saveDraftNow(true);
    }, 250);
  }

  function applyDraftToState(draft) {
    if (!draft || typeof draft !== 'object') return false;
    const nextSlug = draft.slug ? String(draft.slug).trim().toLowerCase() : state.slug;
    const nextIdentity = Object.assign({}, makeDefaultState().identity, draft.identity || {});
    const draftAddr = nextIdentity.address || nextIdentity.street_address || (draft.dossier && draft.dossier.address) || '';
    nextIdentity.address = draftAddr;
    nextIdentity.street_address = nextIdentity.street_address || draftAddr;
    if (FB.containsParentBrand(nextSlug) || FB.containsParentBrand(JSON.stringify(nextIdentity))) {
      return false;
    }
    const prevSlug = state.slug;
    state.slug = nextSlug;
    if (nextSlug !== prevSlug) {
      clearTemplatePdfPreview();
    }
    state.identity = nextIdentity;
    if (draft.theme && typeof draft.theme === 'object') {
      state.theme = Object.assign({}, makeDefaultState().theme, draft.theme);
    }
    if (draft.visuals && typeof draft.visuals === 'object') {
      state.visuals = {
        emblem_style: draft.visuals.emblem_style || 'compass-grid',
        backdrop_style: draft.visuals.backdrop_style || 'coordinate-grid',
        custom_assets: Object.assign({}, draft.visuals.custom_assets || {})
      };
    }
    const draftSchemas = (draft.schemas && typeof draft.schemas === 'object') ? draft.schemas : null;
    if (draftSchemas) {
      state.schemas = Object.assign({}, makeDefaultState().schemas, draftSchemas);
    }
    const legacyDraftUrl = String((draftSchemas && draftSchemas.website_url) || draft.website_url || '').trim();
    const draftWeb = (draft.website && typeof draft.website === 'object') ? draft.website : null;
    if (draft.site && typeof draft.site === 'object') {
      state.site = Object.assign(cloneDefaultSiteState(), draft.site);
      if (draftWeb) {
        if (!state.site.base_url && draftWeb.base_url) state.site.base_url = draftWeb.base_url;
        if (!state.site.contact_email && draftWeb.contact_email) state.site.contact_email = draftWeb.contact_email;
      }
      if (!state.site.base_url && legacyDraftUrl) {
        state.site.base_url = legacyDraftUrl;
      }
    } else if (draftWeb) {
      state.site = Object.assign(cloneDefaultSiteState(), {
        enabled: Boolean(draftWeb.enabled || draftWeb.website_enabled),
        title: draftWeb.site_title || '',
        description: draftWeb.site_description || draftWeb.description || '',
        base_url: draftWeb.base_url || legacyDraftUrl || '',
        contact_email: draftWeb.contact_email || '',
        index_body: draftWeb.index_body || ''
      });
    } else if (legacyDraftUrl && !state.site.base_url) {
      state.site.base_url = legacyDraftUrl;
    }
    const legacyDraftIssuer = String((draftSchemas && draftSchemas.doc_issuer) || draft.doc_issuer || '').trim();
    if (legacyDraftIssuer && !state.sharedDefaults.issuer_line && !FB.containsParentBrand(legacyDraftIssuer)) {
      state.sharedDefaults.issuer_line = legacyDraftIssuer;
    }
    if (Array.isArray(draft.document_schemas)) {
      state.document_schemas = draft.document_schemas.slice();
    }
    if (draft.current_step) {
      state.currentStep = Math.max(1, Math.min(5, Number(draft.current_step) || 1));
    }
    state.customAssetUrls = Object.assign({}, (draft.visuals && draft.visuals.asset_urls) || {});
    return true;
  }

  function resetWizardState(clearSlug, statusMsg) {
    const slugToClear = clearSlug !== undefined ? clearSlug : state.slug;
    FB.clearLocalDraft(slugToClear);
    resetToNewTenant();
    if (statusMsg) showStatus(statusMsg, false);
  }

  function buildAndPublishSite() {
    const payload = buildRequestPayload();
    if (!payload.slug) {
      showStatus('Tenant slug is required before building a static website.', true);
      return Promise.resolve(null);
    }
    if (!payload.site.enabled) {
      showStatus('Enable the White-Label Static Website toggle before building.', true);
      return Promise.resolve(null);
    }
    const serializedSite = JSON.stringify(payload.site);
    if (FB.containsParentBrand(serializedSite)) {
      showStatus('Restricted parent-brand name detected in website copy. Remove parent marks before building.', true);
      return Promise.resolve(null);
    }
    if (containsScriptMarkup(serializedSite)) {
      showStatus('Raw <script> tags or javascript: URIs are forbidden in static website pages.', true);
      return Promise.resolve(null);
    }

    const btn = $('btn-build-site');
    if (btn) btn.disabled = true;
    showStatus('Saving brand kit and compiling Zola 0.23.6 site for "' + payload.slug + '"…', false);

    return saveBrandKit()
      .then(function (savedKit) {
        if (!savedKit) return null;
        return apiFetch('/api/tenants/' + encodeURIComponent(payload.slug) + '/site/build', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ site: payload.site, publish: true })
        });
      })
      .then(function (res) {
        if (!res) return null;
        if (!res.ok) {
          showStatus(
            (res.data && res.data.message) || res.errorMessage || 'Static site build failed.',
            true
          );
          return null;
        }
        const data = res.data || {};
        if (data.site) {
          state.site = Object.assign({}, state.site, data.site);
        }
        state.publish.site_stale = Boolean(data.published && data.published.site_stale);
        renderSiteBuildResult(
          Object.assign(
            {},
            (data.site && data.site.last_build) || {
              zola_version: data.zola_version,
              manifest_sha256: data.manifest_sha256,
              file_count: data.file_count,
              pages: data.pages,
              published: Boolean(data.published && data.published.site_published),
              preview_url: data.preview_url
            },
            { site_stale: state.publish.site_stale }
          ),
          payload.slug
        );
        showStatus(
          'Compiled & published static site for "' + payload.slug + '" (' + (data.file_count || 0) + ' files · Zola ' + (data.zola_version || '0.23.6') + ').',
          false
        );
        return data;
      })
      .catch(function (err) {
        console.warn('[branding-ui] site build failed:', err);
        showStatus('Unable to reach backend API to compile static site.', true);
        return null;
      })
      .finally(function () {
        if (btn) btn.disabled = false;
      });
  }

  function fetchPreview(opts) {
    const preserveStatus = Boolean(opts && opts.preserveStatus);
    const reqSeq = ++previewRequestSeq;
    if (previewAbortController) {
      try {
        previewAbortController.abort();
      } catch (_err) {
        console.debug('Preview abort ignored:', _err);
      }
      previewAbortController = null;
    }
    const payload = buildRequestPayload();
    if (
      FB.containsParentBrand(JSON.stringify(payload.identity)) ||
      FB.containsParentBrand(JSON.stringify(payload.dossier)) ||
      FB.containsParentBrand(JSON.stringify(payload.schemas)) ||
      FB.containsParentBrand(JSON.stringify(payload.website)) ||
      FB.containsParentBrand(JSON.stringify(payload.site)) ||
      FB.containsParentBrand(payload.slug)
    ) {
      showStatus('Restricted parent-brand name detected. White-label tenants must use independent brand names.', true);
      return;
    }
    if (!preserveStatus) hideStatus();
    renderLivePreview(buildLocalBrandKit(payload));

    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    previewAbortController = controller;
    const fetchOpts = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      skipOfflineQueue: true
    };
    if (controller) {
      fetchOpts.signal = controller.signal;
    }

    apiFetch('/api/tenants/preview', fetchOpts)
      .then(function (res) {
        if (previewAbortController === controller) {
          previewAbortController = null;
        }
        if (reqSeq !== previewRequestSeq || (controller && controller.signal && controller.signal.aborted)) {
          return;
        }
        if (!res || !res.ok) {
          setPreviewMode(false);
          if (res && (res.status === 401 || res.status === 403)) {
            if (!preserveStatus) hideStatus();
            return;
          }
          if (res && res.status === 0) {
            if (!preserveStatus) {
              showStatus('Backend preview unreachable — rendering local SVG preview.', false);
            }
            return;
          }
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Preview validation failed.', true);
          return;
        }
        if (res.data && res.data.brand_kit) {
          setPreviewMode(true);
          renderLivePreview(res.data.brand_kit);
        }
      })
      .catch(function (err) {
        if (previewAbortController === controller) {
          previewAbortController = null;
        }
        if (reqSeq !== previewRequestSeq || (controller && controller.signal && controller.signal.aborted)) {
          return;
        }
        console.warn('[branding] preview request failed, keeping local SVG preview:', err);
        setPreviewMode(false);
        renderLivePreview(buildLocalBrandKit(payload));
        if (!preserveStatus) {
          showStatus('Backend preview unreachable — rendering local SVG preview.', false);
        }
      });
  }

  function schedulePreview() {
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = setTimeout(fetchPreview, 120);
  }

  function saveBrandKit() {
    const check = validateAllSteps();
    if (check.error) {
      goToStep(check.step, true);
      showStepError(check.error);
      return Promise.resolve(null);
    }
    const payload = buildRequestPayload();
    return withBusyButtons(
      ['btn-save-kit', 'btn-apply-launchpad', 'btn-review-apply-launchpad'],
      {
        'btn-save-kit': 'Saving…',
        'btn-apply-launchpad': 'Saving…',
        'btn-review-apply-launchpad': 'Saving…'
      },
      function () {
        const clearedSlotsToRemove = Object.keys(state.clearedSlots || {}).filter(function (slot) {
          return Boolean(state.clearedSlots[slot]);
        });
        return apiFetch('/api/tenants/' + encodeURIComponent(payload.slug) + '/brand', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        })
          .then(function (res) {
            if (!res || !res.ok) {
              if (res && res.status === 0) {
                showStatus('Unable to reach backend API; saved locally as draft instead.', true);
                FB.saveLocalDraft(buildDraftSnapshot(payload), payload.slug);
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
            let latestPublish = (res.data && res.data.publish) ? Object.assign({}, res.data.publish) : null;
            let anySiteStale = Boolean(latestPublish && latestPublish.site_stale);
            const removalPromises = clearedSlotsToRemove.map(function (slot) {
              return apiFetch('/api/tenants/' + encodeURIComponent(kit.slug) + '/assets', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ slot: slot, action: 'remove' })
              })
                .then(function (rmRes) {
                  if (rmRes && rmRes.ok) {
                    delete state.clearedSlots[slot];
                    if (kit.visuals && kit.visuals.asset_urls) {
                      delete kit.visuals.asset_urls[slot];
                    }
                    if (kit.visuals && kit.visuals.custom_assets) {
                      delete kit.visuals.custom_assets[slot];
                    }
                    if (rmRes.data && rmRes.data.publish) {
                      anySiteStale = anySiteStale || Boolean(rmRes.data.publish.site_stale);
                      latestPublish = Object.assign(
                        {},
                        rmRes.data.publish,
                        anySiteStale ? { site_stale: true } : {}
                      );
                    }
                  }
                })
                .catch(function (err) {
                  console.warn('[branding] failed to remove cleared asset slot "' + slot + '":', err);
                });
            });
            return Promise.all(removalPromises).then(function () {
              renderLivePreview(kit);
              FB.setActiveTenantSlug(kit.slug);
              const pub = latestPublish
                ? Object.assign({}, latestPublish, anySiteStale ? { site_stale: true } : {})
                : null;
              renderPublishStatus(pub || kit, kit.slug);
              FB.saveLocalDraft(kit, kit.slug);
              FB.hydrateBrandingStudioChrome(kit);
              state.wizardDirty = false;
              syncDirtyUI();
              state.lastSelectedTenant = kit.slug || state.slug;
              state.generative.statusSlug = String(kit.slug || state.slug || '').trim().toLowerCase();
              state.generative.persisted = true;
              state.generative.isolated = Boolean(kit.isolated || kit.isolation_mode === 'CLIENT-ISOLATED');
              showStatus(
                'Saved white-label brand kit for "' + kit.slug + '".' +
                (pub && pub.site_stale ? ' Static site is stale — rebuild in Step 4.' : ''),
                false
              );
              loadGenerativeStatus(kit.slug);
              loadSavedTenantsList(kit.slug);
              saveTemplateDefaults(true);
              return kit;
            });
          })
          .catch(function () {
            showStatus('Unable to reach backend API; saved locally as draft instead.', true);
            FB.saveLocalDraft(buildDraftSnapshot(payload), payload.slug);
            return null;
          });
      }
    );
  }

  function validateClientAssetFile(file) {
    if (!file) return 'No file selected.';
    const name = String(file.name || '').toLowerCase();
    const type = String(file.type || '').toLowerCase();
    const isSvg = type === 'image/svg+xml' || name.endsWith('.svg');
    const isPng = type === 'image/png' || name.endsWith('.png');
    const isWebp = type === 'image/webp' || name.endsWith('.webp');
    if (!isSvg && !isPng && !isWebp) {
      return 'Unsupported file type. Allowed formats: SVG, PNG, WebP.';
    }
    if (isSvg && file.size > MAX_SVG_BYTES) {
      return 'SVG file exceeds the 512 KiB limit (' + Math.round(file.size / 1024) + ' KiB).';
    }
    if ((isPng || isWebp) && file.size > MAX_RASTER_BYTES) {
      return 'Raster image exceeds the 2 MiB limit (' + (file.size / (1024 * 1024)).toFixed(2) + ' MiB).';
    }
    return '';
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

    const needsSave = Boolean(
      state.isDirty ||
      !state.latestKit ||
      (state.latestKit.slug && state.latestKit.slug !== slug) ||
      !state.latestKit.slug
    );
    const savePromise = needsSave
      ? (showStatus('Saving brand kit before publishing "' + slug + '"…', false), saveBrandKit())
      : Promise.resolve(state.latestKit);

    return savePromise
      .then(function (savedKit) {
        if (needsSave && !savedKit) {
          state.publish.publishing = false;
          renderPublishStatus(state.publish, slug);
          showStatus('Publish aborted: unable to save pending brand kit changes.', true);
          return null;
        }
        const publishSlug = (savedKit && savedKit.slug) || slug;
        showStatus('Publishing static subdomain bundle for "' + publishSlug + '"…', false);
        return apiFetch('/api/tenants/' + encodeURIComponent(publishSlug) + '/brand/publish', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({})
        }).then(function (res) {
          state.publish.publishing = false;
          if (!res || !res.ok || !res.data) {
            renderPublishStatus(state.publish, publishSlug);
            if (res && res.status === 0) {
              showStatus('Unable to reach backend API to publish "' + publishSlug + '".', true);
              return null;
            }
            showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to publish tenant subdomain.', true);
            return null;
          }
          renderPublishStatus(res.data, res.data.subdomain_slug || publishSlug);
          if (res.data.site_stale) {
            renderSiteBuildResult(
              Object.assign({}, state.site && state.site.last_build, { site_stale: true }),
              res.data.subdomain_slug || publishSlug
            );
          }
          const shortHash = res.data.sha256 ? (' (SHA-256 ' + String(res.data.sha256).slice(0, 12) + ')') : '';
          showStatus(
            'Published subdomain ' + (res.data.subdomain_url || buildSubdomainUrl(publishSlug)) + shortHash + '.' +
            (res.data.site_stale ? ' Static site is stale — rebuild in Step 4.' : ''),
            false
          );
          return res.data;
        });
      })
      .catch(function (err) {
        console.warn('[branding] publish subdomain failed:', err);
        state.publish.publishing = false;
        renderPublishStatus(state.publish, slug);
        showStatus('Unable to reach backend API to publish "' + slug + '".', true);
        return null;
      });
  }

  function resetAssetSlot(slot) {
    const input = $('upload-' + slot);
    if (input) input.value = '';
    delete state.customAssetUrls[slot];
    state.clearedSlots[slot] = true;
    if (state.visuals && state.visuals.custom_assets) {
      delete state.visuals.custom_assets[slot];
    }
    if (state.latestKit && state.latestKit.visuals && state.latestKit.visuals.asset_urls) {
      delete state.latestKit.visuals.asset_urls[slot];
    }
    const stEl = $('asset-status-' + slot);
    if (stEl) {
      stEl.textContent = DEFAULT_ASSET_STATUS[slot] || 'Using generated procedural SVG';
    }
    setDirty(true);
    renderLivePreview(state.latestKit || buildLocalBrandKit(buildRequestPayload()));
    scheduleDraftSave();
    showStatus('Reset "' + slot + '" slot to generated SVG. Save Brand Kit to persist removal.', false);
  }

  function uploadAsset(slot, file) {
    if (!file) return;
    const validationErr = validateClientAssetFile(file);
    if (validationErr) {
      showStatus(validationErr, true);
      const inp = $('upload-' + slot);
      if (inp) inp.value = '';
      return;
    }
    readFormIntoState();
    if (!state.slug || !SLUG_RE.test(state.slug)) {
      showStatus('Enter a valid tenant slug in Step 1 before uploading custom assets.', true);
      return;
    }
    const reader = new FileReader();
    reader.onload = function () {
      const dataUrl = String(reader.result || '');
      delete state.clearedSlots[slot];
      state.customAssetUrls[slot] = dataUrl;
      setDirty(true);
      const localSt = $('asset-status-' + slot);
      if (localSt) {
        localSt.textContent = 'Local preview: ' + file.name + ' (' + (file.size || 0) + ' B)';
      }
      renderLivePreview(state.latestKit || buildLocalBrandKit(buildRequestPayload()));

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
            if (res && (res.status === 401 || res.status === 403)) {
              const localStEl = $('asset-status-' + slot);
              if (localStEl) {
                localStEl.textContent = 'Local preview: ' + file.name + ' (sign in to save)';
              }
              return;
            }
            if (res && res.status === 0) {
              showStatus('Previewing "' + file.name + '" locally â€” backend unreachable for upload.', false);
              return;
            }
            showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || ('Asset upload rejected for ' + slot), true);
            return;
          }
          if (res.data && res.data.asset) {
            const uploadedUrl = res.data.asset.url + '?t=' + Date.now();
            state.customAssetUrls[slot] = uploadedUrl;
            delete state.clearedSlots[slot];
            state.visuals.custom_assets = state.visuals.custom_assets || {};
            state.visuals.custom_assets[slot] = res.data.asset;
            updateAssetSlotLabels();
            if (state.latestKit && state.latestKit.visuals) {
              state.latestKit.visuals.asset_urls = state.latestKit.visuals.asset_urls || {};
              state.latestKit.visuals.asset_urls[slot] = uploadedUrl;
              renderLivePreview(state.latestKit);
            }
            scheduleDraftSave();
          }
          const pub = res.data && res.data.publish;
          if (pub) {
            renderPublishStatus(pub, pub.subdomain_slug || state.slug);
          }
          showStatus(
            'Uploaded and sanitized custom "' + slot + '" asset for "' + state.slug + '".' +
            (pub && pub.site_stale ? ' Static site is stale — rebuild in Step 4.' : ''),
            false
          );
        })
        .catch(function (err) {
          console.warn('[branding] asset upload failed:', err);
          const localStEl = $('asset-status-' + slot);
          if (localStEl) {
            localStEl.textContent = 'Local preview: ' + file.name + ' (offline)';
          }
          showStatus('Previewing "' + file.name + '" locally â€” upload failed due to network error.', false);
        });
    };
    reader.readAsDataURL(file);
  }

  // All AI onboarding suggestions route through Column 3 diff cards (sendAssistantRequest -> applyProposedField).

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
      pdfBtn.textContent = 'Compiling PDFâ€¦';
    }
    showStatus('Compiling White-Label Brand Kit PDFâ€¦', false);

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

    const popupWin = typeof window.open === 'function'
      ? window.open('about:blank', '_blank')
      : null;
    if (popupWin) {
      try {
        popupWin.opener = null;
      } catch (err) {
        console.warn('[branding] clear popup opener failed:', err);
      }
    }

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
          if (popupWin && !popupWin.closed && typeof popupWin.close === 'function') {
            try { popupWin.close(); } catch (err) { console.warn('[branding] close popup failed:', err); }
          }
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
        if (rawUrl) {
          if (typeof openAuthenticatedFileInTab === 'function') {
            openAuthenticatedFileInTab(rawUrl, {
              popupWindow: popupWin,
              filename: pdfFile
            });
          } else if (typeof downloadAuthenticatedFile === 'function') {
            if (popupWin && !popupWin.closed && typeof popupWin.close === 'function') {
              try { popupWin.close(); } catch (err) { console.warn('[branding] close popup failed:', err); }
            }
            downloadAuthenticatedFile(rawUrl + (rawUrl.indexOf('?') === -1 ? '?' : '&') + 'download=1', { filename: pdfFile });
          }
        } else if (popupWin && !popupWin.closed && typeof popupWin.close === 'function') {
          try { popupWin.close(); } catch (err) { console.warn('[branding] close popup failed:', err); }
        }
        const shaShort = d.pdf_sha256 ? (' Â· SHA-256 ' + String(d.pdf_sha256).slice(0, 12) + 'â€¦') : '';
        const sizeLabel = d.pdf_bytes ? (' (' + d.pdf_bytes + ' B' + shaShort + ')') : '';
        showStatus('Compiled Brand Kit PDF: ' + pdfFile + sizeLabel + '.', false);
        return d;
      })
      .catch(function (err) {
        if (popupWin && !popupWin.closed && typeof popupWin.close === 'function') {
          try { popupWin.close(); } catch (closeErr) { console.warn('[branding] close popup failed:', closeErr); }
        }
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
        opt0.textContent = 'New White-Label Tenantâ€¦';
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

  function setGenerativeBusy(action) {
    state.generative.busyAction = action || null;
    const isBusy = Boolean(state.generative.busyAction);
    const draftBtn = $('btn-gen-draft');
    const approveBtn = $('btn-gen-approve');
    const rejectBtn = $('btn-gen-reject');
    const previewLiveBtn = $('btn-gen-preview-live');
    const slotSelect = $('gen-asset-slot');

    [draftBtn, approveBtn, rejectBtn, previewLiveBtn, slotSelect].forEach(function (el) {
      if (!el) return;
      el.disabled = isBusy;
      if (isBusy) {
        el.setAttribute('aria-busy', 'true');
        el.setAttribute('aria-disabled', 'true');
      } else {
        el.removeAttribute('aria-busy');
        el.removeAttribute('aria-disabled');
      }
    });

    if (draftBtn) {
      draftBtn.textContent = action === 'generate' ? 'Generating…' : 'Generate Draft';
    }
    if (approveBtn) {
      approveBtn.textContent = action === 'approve' ? 'Approving…' : 'Approve & Freeze';
    }
    if (rejectBtn) {
      rejectBtn.textContent = action === 'reject' ? 'Rejecting…' : 'Reject Draft';
    }

    if (!isBusy) {
      renderGenerativePanel();
    }
  }

  function toggleDraftLivePreview() {
    if (state.generative.busyAction) return;
    const slotSelect = $('gen-asset-slot');
    const activeSlot = (slotSelect && slotSelect.value) || 'mark';
    const record = (state.generative.drafts && state.generative.drafts[activeSlot]) || null;
    if (!record || record.status !== 'staged') {
      state.generative.previewDraftSlot = null;
    } else if (state.generative.previewDraftSlot === activeSlot) {
      state.generative.previewDraftSlot = null;
    } else {
      state.generative.previewDraftSlot = activeSlot;
    }
    renderGenerativePanel();
    if (state.latestKit) {
      renderLivePreview(state.latestKit);
    }
  }

  function isEffectivelyIsolated() {
    const clean = (state.slug || '').trim().toLowerCase();
    const serverIso = Boolean(state.generative && state.generative.isolated && (!clean || state.generative.statusSlug === clean));
    return state.isolation_mode === 'CLIENT-ISOLATED' || serverIso;
  }

  function isUnsavedTenant() {
    const clean = (state.slug || '').trim().toLowerCase();
    if (!clean || clean === 'partner-preview') return true;
    return Boolean(state.generative && state.generative.statusSlug === clean && state.generative.persisted === false);
  }

  function renderGenerativePanel() {
    const consentPill = $('gen-consent-pill');
    const consentToggle = $('toggle-gen-consent');
    const policyNotice = $('gen-policy-notice');
    const pendingBadge = $('gen-pending-count');
    const slotSelect = $('gen-asset-slot');
    const reviewCard = $('gen-draft-review');
    const previewImg = $('gen-draft-preview-img');
    const previewLiveBtn = $('btn-gen-preview-live');
    const provBadge = $('gen-provenance-badge');
    const provHash = $('gen-provenance-hash');
    const provMeta = $('gen-provenance-meta');
    const frozenNote = $('gen-frozen-note');

    const isolated = isEffectivelyIsolated();
    const unsaved = !isolated && isUnsavedTenant();
    const optedIn = !isolated && !unsaved && Boolean(state.generative.consent);
    const hasSlug = Boolean((state.slug || '').trim());
    const genDraftBtn = $('btn-gen-draft');
    if (consentToggle) {
      consentToggle.checked = optedIn;
      consentToggle.disabled = isolated || unsaved;
    }
    if (genDraftBtn) {
      const isBusy = genDraftBtn.getAttribute('aria-busy') === 'true';
      const shouldDisable = isBusy || isolated || unsaved || !optedIn || !hasSlug;
      genDraftBtn.disabled = shouldDisable;
      genDraftBtn.setAttribute('aria-disabled', String(shouldDisable));
    }
    if (consentPill) {
      consentPill.textContent = optedIn ? 'CLOUD EGRESS OPTED IN' : (unsaved ? 'SAVE TENANT FIRST' : 'ZERO-EGRESS BLOCKED');
      consentPill.className = 'fd-wcag-badge ' + (optedIn ? 'is-pass' : 'is-fail');
    }
    if (policyNotice) {
      policyNotice.textContent = unsaved
        ? 'Save Step 1 (Brand Kit) first to enable opt-in cloud generation. Local SVG emblems and local Ollama prompt-only assist remain available.'
        : (optedIn
          ? 'Cloud egress enabled for this tenant (' + state.generative.model + '). Drafts stage in isolation until explicitly approved and SHA-256 frozen.'
          : 'Fail-closed zero-egress default for CLIENT-ISOLATED / it_whitelabel tenants. Cloud Gemini generation is blocked until explicit consent is enabled; local SVG emblems and schematic backdrops remain active offline.');
    }

    const draftsMap = state.generative.drafts || {};
    const pendingCount = Object.keys(draftsMap).filter(function (slotKey) {
      return draftsMap[slotKey] && draftsMap[slotKey].status === 'staged';
    }).length;

    if (pendingBadge) {
      if (pendingCount > 0) {
        pendingBadge.hidden = false;
        pendingBadge.textContent = pendingCount + (pendingCount === 1 ? ' DRAFT PENDING' : ' DRAFTS PENDING');
      } else {
        pendingBadge.hidden = true;
        pendingBadge.textContent = '0 PENDING';
      }
    }

    if (slotSelect) {
      Array.from(slotSelect.options || []).forEach(function (opt) {
        const baseLabel = GEN_SLOT_LABELS[opt.value] || (opt.dataset && opt.dataset.baseLabel) || String(opt.textContent || '').replace(/\s*\(Draft Pending\)$/, '');
        if (opt.dataset) opt.dataset.baseLabel = baseLabel;
        const isStaged = Boolean(draftsMap[opt.value] && draftsMap[opt.value].status === 'staged');
        opt.textContent = isStaged ? baseLabel + ' (Draft Pending)' : baseLabel;
      });
    }

    const activeSlot = (slotSelect && slotSelect.value) || 'mark';
    const record = draftsMap[activeSlot] || null;

    if (record && record.status === 'staged') {
      if (reviewCard) reviewCard.hidden = false;
      if (previewImg) {
        previewImg.src = getDraftPreviewUrl(activeSlot, record);
      }
      if (previewLiveBtn) {
        const isPreviewingActive = state.generative.previewDraftSlot === activeSlot;
        previewLiveBtn.setAttribute('aria-pressed', String(isPreviewingActive));
        previewLiveBtn.textContent = isPreviewingActive ? 'Exit Draft Preview' : 'Preview in Live Frame';
      }
      if (provBadge) {
        provBadge.textContent = 'STAGED Â· ' + String(record.provider || 'gemini').toUpperCase() + ' / ' + String(record.model || state.generative.model);
      }
      if (provHash) {
        provHash.textContent = 'SHA-256: ' + String(record.sha256 || '').slice(0, 16) + 'â€¦';
      }
      if (provMeta) {
        provMeta.textContent = 'Slot: ' + activeSlot + ' Â· ' + (record.bytes || 0) + ' B Â· Prompt hash: ' + String(record.prompt_hash || '').slice(0, 12) + 'â€¦';
      }
      if (frozenNote) frozenNote.hidden = true;
    } else {
      if (reviewCard) reviewCard.hidden = true;
      if (previewLiveBtn) {
        previewLiveBtn.setAttribute('aria-pressed', 'false');
        previewLiveBtn.textContent = 'Preview in Live Frame';
      }
      if (frozenNote) {
        if (record && record.status === 'approved') {
          frozenNote.hidden = false;
          frozenNote.textContent = 'Frozen asset active for "' + activeSlot + '" Â· SHA-256 ' + String(record.sha256 || '').slice(0, 16) + 'â€¦ Â· Approved by ' + String(record.approved_by || 'operator');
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
      state.generative.statusSlug = '';
      state.generative.persisted = false;
      state.generative.isolated = false;
      state.generative.drafts = {};
      syncAssistantIsolationUI();
      return Promise.resolve(null);
    }
    return apiFetch('/api/tenants/' + encodeURIComponent(cleanSlug) + '/generative/status')
      .then(function (res) {
        if (reqSeq !== generativeStatusSeq) return null;
        if (!res || !res.ok || !res.data) return null;
        const persisted = res.data.persisted !== false && res.data.isolation_mode !== 'UNSAVED';
        const serverIso = Boolean(res.data.isolated || res.data.isolation_mode === 'CLIENT-ISOLATED');
        state.generative.statusSlug = cleanSlug;
        state.generative.persisted = persisted;
        state.generative.isolated = serverIso;
        state.generative.consent = persisted && !serverIso && Boolean(res.data.cloud_egress_consent);
        state.generative.model = res.data.model || state.generative.model;
        state.generative.drafts = res.data.drafts || {};
        syncAssistantIsolationUI();
        return res.data;
      })
      .catch(function (err) {
        if (reqSeq !== generativeStatusSeq) return null;
        console.warn('[branding] failed loading generative staging status:', err);
        return null;
      });
  }

  function resetGenerativeState(slug) {
    Object.assign(state.generative, {
      consent: false, statusSlug: slug, persisted: false,
      isolated: false, drafts: {}, previewDraftSlot: null,
    });
  }

  function scheduleGenerativeStatusReload() {
    const slugEl = $('input-slug');
    const prevSlug = state.slug;
    const nextSlug = slugEl ? String(slugEl.value || '').trim().toLowerCase() : '';
    state.slug = nextSlug;
    if (nextSlug !== prevSlug) {
      clearTemplatePdfPreview();
      state.savedTemplateDefaults = {};
    }
    resetGenerativeState(nextSlug);
    generativeStatusSeq += 1;
    syncAssistantIsolationUI();
    if (generativeStatusTimer) clearTimeout(generativeStatusTimer);
    generativeStatusTimer = setTimeout(function () {
      generativeStatusTimer = null;
      loadGenerativeStatus(state.slug);
      if (state.slug) {
        loadTemplateDefaults(state.slug);
      } else {
        resetLocalTemplateDefaults();
      }
      loadSavedTemplateDefaults();
    }, 200);
  }

  function setGenerativeConsent(enabled) {
    readFormIntoState();
    if (isEffectivelyIsolated()) {
      state.generative.consent = false;
      syncAssistantIsolationUI();
      showStatus('CLIENT-ISOLATED mode locks cloud generative egress off.', true);
      return;
    }
    const cleanSlug = (state.slug || '').trim().toLowerCase();
    if (!cleanSlug || cleanSlug === 'partner-preview' || (Boolean(enabled) && isUnsavedTenant())) {
      state.generative.consent = false;
      syncAssistantIsolationUI();
      showStatus('Save Step 1 (Brand Kit) first before enabling cloud-egress consent. Local Ollama prompt-only assist still works.', true);
      return;
    }
    apiFetch('/api/tenants/' + encodeURIComponent(state.slug) + '/generative/consent', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cloud_egress_consent: Boolean(enabled) })
    })
      .then(function (res) {
        if (!res || !res.ok) {
          if (res && (res.status === 409 || (res.data && res.data.error === 'TENANT_NOT_SAVED'))) {
            state.generative.statusSlug = cleanSlug;
            state.generative.persisted = false;
            state.generative.consent = false;
            syncAssistantIsolationUI();
            showStatus((res.data && res.data.message) || 'Save Step 1 (Brand Kit) first before enabling cloud-egress consent.', true);
            return;
          }
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Failed to update cloud-egress consent.', true);
          renderGenerativePanel();
          return;
        }
        state.generative.statusSlug = cleanSlug;
        state.generative.persisted = true;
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
    if (state.generative.busyAction) return Promise.resolve(null);
    readFormIntoState();
    if (isEffectivelyIsolated()) {
      state.generative.consent = false;
      syncAssistantIsolationUI();
      showStatus('CLIENT-ISOLATED mode blocks cloud generative draft requests.', true);
      return Promise.resolve(null);
    }
    if (isUnsavedTenant()) {
      state.generative.consent = false;
      syncAssistantIsolationUI();
      showStatus('Save Step 1 (Brand Kit) first before generating cloud asset drafts.', true);
      return Promise.resolve(null);
    }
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
    setGenerativeBusy('generate');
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
          if (res && (res.status === 409 || (res.data && res.data.error === 'TENANT_NOT_SAVED'))) {
            state.generative.statusSlug = (state.slug || '').trim().toLowerCase();
            state.generative.persisted = false;
            state.generative.consent = false;
            syncAssistantIsolationUI();
          }
          showStatus((res && res.data && res.data.message) || (res && res.errorMessage) || 'Draft generation blocked or failed.', true);
          return null;
        }
        if (res.data && res.data.draft) {
          res.data.draft._cacheBust = Date.now();
          state.generative.drafts[slot] = res.data.draft;
          renderGenerativePanel();
          if (state.generative.previewDraftSlot === slot && state.latestKit) {
            renderLivePreview(state.latestKit);
          }
          showStatus('Staged generative draft for "' + slot + '" (unapproved). Review provenance before freezing.', false);
          return res.data.draft;
        }
        return null;
      })
      .catch(function (err) {
        console.warn('[branding] generate draft failed:', err);
        showStatus('Draft generation failed due to network error.', true);
        return null;
      })
      .finally(function () {
        setGenerativeBusy(null);
      });
  }

  function approveAndFreezeDraft() {
    if (state.generative.busyAction) return Promise.resolve(null);
    readFormIntoState();
    const slot = ($('gen-asset-slot') && $('gen-asset-slot').value) || 'mark';
    if (!state.slug) return Promise.resolve(null);
    setGenerativeBusy('approve');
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
        state.generative.previewDraftSlot = null;
        const stEl = $('asset-status-' + slot);
        if (stEl && res.data && res.data.asset) {
          stEl.textContent = 'Frozen generative asset: ' + res.data.asset.filename + ' (' + res.data.asset.bytes + ' B · SHA-256 ' + String(res.data.asset.sha256 || '').slice(0, 12) + '…)';
        }
        if (res.data && res.data.asset) {
          const frozenUrl = res.data.asset.url ? (res.data.asset.url + '?t=' + Date.now()) : '';
          if (frozenUrl) {
            state.customAssetUrls[slot] = frozenUrl;
          }
          delete state.clearedSlots[slot];
          state.visuals.custom_assets = state.visuals.custom_assets || {};
          state.visuals.custom_assets[slot] = res.data.asset;
          if (state.latestKit && state.latestKit.visuals && frozenUrl) {
            state.latestKit.visuals.asset_urls = state.latestKit.visuals.asset_urls || {};
            state.latestKit.visuals.asset_urls[slot] = frozenUrl;
          }
        }
        if (state.latestKit) {
          renderLivePreview(state.latestKit);
        }
        scheduleDraftSave();
        renderGenerativePanel();
        const pub = res.data && res.data.publish;
        if (pub) {
          renderPublishStatus(pub, pub.subdomain_slug || state.slug);
        }
        showStatus(
          'Approved and SHA-256 frozen "' + slot + '" asset for "' + state.slug + '".' +
          (pub && pub.site_stale ? ' Static site is stale — rebuild in Step 4.' : ''),
          false
        );
        return res.data;
      })
      .catch(function (err) {
        console.warn('[branding] approve draft failed:', err);
        showStatus('Failed to approve draft due to network error.', true);
        return null;
      })
      .finally(function () {
        setGenerativeBusy(null);
      });
  }

  function rejectStagedDraft() {
    if (state.generative.busyAction) return Promise.resolve(null);
    readFormIntoState();
    const slot = ($('gen-asset-slot') && $('gen-asset-slot').value) || 'mark';
    if (!state.slug) return Promise.resolve(null);
    setGenerativeBusy('reject');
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
        state.generative.previewDraftSlot = null;
        renderGenerativePanel();
        if (state.latestKit) {
          renderLivePreview(state.latestKit);
        }
        showStatus('Rejected and deleted staged draft for "' + slot + '". Active asset unchanged.', false);
        return res.data;
      })
      .catch(function (err) {
        console.warn('[branding] reject draft failed:', err);
        showStatus('Failed to reject draft due to network error.', true);
        return null;
      })
      .finally(function () {
        setGenerativeBusy(null);
      });
  }

  function loadTenantBySlug(slug) {
    if (!slug) return Promise.resolve(null);
    clearTemplatePdfPreview();
    return apiFetch('/api/tenants/' + encodeURIComponent(slug) + '/brand')
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (kit) {
        if (!kit || !applyKitToState(kit)) return null;
        state.localAssetUrls = {};
        state.generative.previewDraftSlot = null;
        state.generative.drafts = {};
        state.customAssetUrls = Object.assign({}, (kit.visuals && kit.visuals.asset_urls) || {});
        state.clearedSlots = {};
        state.lastSelectedTenant = kit.slug || '';
        FB.setActiveTenantSlug(kit.slug);
        FB.hydrateBrandingStudioChrome(kit);
        setPreviewMode(true);
        renderLivePreview(kit);
        syncAssetStatusLabels(kit);
        loadTemplateDefaults(kit.slug);
        setDirty(false);
        renderPublishStatus(kit.publish || kit, kit.slug);
        loadAssistantSession();
        loadSavedTemplateDefaults();
        loadGenerativeStatus(kit.slug);
        showStatus('Loaded saved white-label brand kit "' + kit.slug + '".', false);
        return kit;
      })
      .catch(function (err) {
        console.warn('[branding] load tenant brand kit failed:', err);
        showStatus('Failed to load tenant brand kit: ' + (err && err.message ? err.message : 'error'), true);
        return null;
      });
  }

  /* ============================
   * Multi-Turn AI Onboarding Assistant
   * ============================ */

  function assistantSessionKey() {
    const cleanSlug = (state.slug || '').trim().toLowerCase() || '__new__';
    return ASSIST_SESSION_PREFIX + cleanSlug;
  }

  function saveAssistantSession() {
    try {
      const bounded = state.assistantTurns.slice(-MAX_ASSISTANT_TURNS);
      state.assistantTurns = bounded;
      sessionStorage.setItem(assistantSessionKey(), JSON.stringify(bounded));
    } catch (err) {
      console.warn('[branding] unable to save assistant session:', err);
    }
  }

  function loadAssistantSession() {
    try {
      const raw = sessionStorage.getItem(assistantSessionKey());
      const parsed = raw ? JSON.parse(raw) : [];
      state.assistantTurns = Array.isArray(parsed) ? parsed.slice(-MAX_ASSISTANT_TURNS) : [];
    } catch (_) {
      state.assistantTurns = [];
    }
    renderAssistantMessages();
  }

  function setAssistantOpen(open) {
    state.assistantOpen = Boolean(open);
    const panel = $('onboarding-assistant-panel');
    const shell = $('brand-studio-shell');
    const toggleBtn = $('btn-toggle-assistant');
    if (panel) panel.hidden = !state.assistantOpen;
    if (shell) shell.classList.toggle('has-assistant', state.assistantOpen);
    if (toggleBtn) toggleBtn.setAttribute('aria-expanded', String(state.assistantOpen));
  }

  function syncAssistantIsolationUI() {
    const isolated = isEffectivelyIsolated();
    const unsaved = !isolated && isUnsavedTenant();
    const cloudBlocked = isolated || unsaved;
    const badge = $('assistant-isolation-badge');
    const notice = $('assistant-isolated-notice');
    const geminiToggle = $('toggle-assist-gemini');
    const urlInput = $('input-assist-url');
    const scrapeBtn = $('btn-assist-scrape');
    const genConsentToggle = $('toggle-gen-consent');
    const genDraftBtn = $('btn-gen-draft');
    const pvBadge = $('pv-status-badge');

    if (badge) {
      badge.textContent = isolated
        ? 'CLIENT-ISOLATED · LOCAL OLLAMA ONLY (ZERO EGRESS)'
        : (unsaved
          ? 'UNSAVED TENANT · SAVE STEP 1 FOR CLOUD (LOCAL OLLAMA READY)'
          : 'STANDARD · LOCAL OLLAMA / OPT-IN GEMINI');
      badge.style.color = cloudBlocked ? '#FCD34D' : '#7DD3FC';
    }
    if (notice) {
      notice.hidden = !cloudBlocked;
      if (isolated) {
        notice.textContent = 'CLIENT-ISOLATED active: Locked to local Ollama. External URL scraping and Gemini cloud inference are disabled.';
      } else if (unsaved) {
        notice.textContent = 'Save Step 1 (Brand Kit) first to unlock Gemini cloud inference and URL scraping. Local Ollama prompt-only assist works now.';
      }
    }
    if (geminiToggle) {
      if (cloudBlocked) geminiToggle.checked = false;
      geminiToggle.disabled = cloudBlocked;
    }
    if (urlInput) {
      urlInput.disabled = cloudBlocked || Boolean(state.assistantBusy);
      if (isolated) urlInput.value = '';
    }
    if (scrapeBtn) scrapeBtn.disabled = cloudBlocked || Boolean(state.assistantBusy);
    if (cloudBlocked) {
      state.generative.consent = false;
    }
    if (genConsentToggle) {
      if (cloudBlocked) genConsentToggle.checked = false;
      genConsentToggle.disabled = cloudBlocked;
    }
    if (genDraftBtn && cloudBlocked) {
      genDraftBtn.disabled = true;
      genDraftBtn.setAttribute('aria-disabled', 'true');
    }
    renderGenerativePanel();
    if (pvBadge) pvBadge.textContent = isolated ? '[CLIENT-ISOLATED]' : '[STANDARD]';
  }

  function applyProposedField(diffItem) {
    if (!diffItem || !diffItem.field) return false;
    const v = String(diffItem.proposed_value || '').trim();
    if (!v) return false;
    if (FB.containsParentBrand(v)) {
      showStatus('Blocked proposed value for "' + diffItem.label + '": parent brand identifier detected.', true);
      return false;
    }
    const f = diffItem.field;
    if (Object.prototype.hasOwnProperty.call(state.identity, f)) {
      state.identity[f] = v;
      if (Object.prototype.hasOwnProperty.call(state.dossier, f)) {
        state.dossier[f] = v;
      }
      if (f === 'street_address') state.dossier.address = v;
      if (f === 'core_services') state.dossier.services = v;
    } else if (Object.prototype.hasOwnProperty.call(state.dossier, f)) {
      state.dossier[f] = v;
      if (f === 'address') state.identity.street_address = v;
      if (f === 'services') state.identity.core_services = v;
      if (Object.prototype.hasOwnProperty.call(state.identity, f)) {
        state.identity[f] = v;
      }
    } else if (Object.prototype.hasOwnProperty.call(state.theme, f)) {
      state.theme[f] = v;
      if (f === 'primary' || f === 'secondary' || f === 'canvas' || f === 'surface') {
        state.theme.preset_id = '';
      }
    } else if (Object.prototype.hasOwnProperty.call(state.schemas, f)) {
      state.schemas[f] = v;
    } else {
      return false;
    }
    return true;
  }

  function renderAssistantMessages() {
    const host = $('assistant-messages');
    if (!host) return;
    host.textContent = '';

    if (!state.assistantTurns.length) {
      const empty = document.createElement('div');
      empty.className = 'font-mono text-[11px] text-[#94A3B8] p-2';
      empty.textContent = 'Ask the assistant to refine your brand copy, services, or colors — or paste a public https:// URL above to extract a reviewable diff.';
      host.appendChild(empty);
      return;
    }

    state.assistantTurns.forEach(function (turn, turnIdx) {
      const box = document.createElement('div');
      box.className = 'fd-assist-turn ' + (turn.role === 'user' ? 'is-user' : 'is-assistant');

      const header = document.createElement('div');
      header.className = 'flex items-center justify-between gap-2 font-mono text-[10px] text-[#94A3B8]';
      const roleSpan = document.createElement('span');
      roleSpan.textContent = turn.role === 'user' ? 'OPERATOR' : 'ASSISTANT';
      header.appendChild(roleSpan);

      if (turn.meta) {
        const metaSpan = document.createElement('span');
        metaSpan.className = 'text-[#7DD3FC]';
        metaSpan.textContent = turn.meta;
        header.appendChild(metaSpan);
      }
      box.appendChild(header);

      const body = document.createElement('div');
      body.className = 'font-mono text-xs text-[#F8FAFC] whitespace-pre-wrap break-words';
      body.textContent = turn.content || '';
      box.appendChild(body);

      if (turn.role === 'assistant' && Array.isArray(turn.proposed_diff) && turn.proposed_diff.length > 0) {
        const diffCard = document.createElement('div');
        diffCard.className = 'fd-diff-card';
        diffCard.dataset.turnIndex = String(turnIdx);

        const diffHead = document.createElement('div');
        diffHead.className = 'flex flex-wrap items-center justify-between gap-2';

        const diffTitle = document.createElement('span');
        diffTitle.className = 'font-mono text-[10px] uppercase tracking-wider text-[#00F2FF]';
        diffTitle.textContent = 'Proposed Changes (' + turn.proposed_diff.length + ')';
        diffHead.appendChild(diffTitle);

        const bulkActions = document.createElement('div');
        bulkActions.className = 'fd-diff-actions';

        const acceptAllBtn = document.createElement('button');
        acceptAllBtn.type = 'button';
        acceptAllBtn.className = 'fd-btn px-2 py-0.5 rounded bg-[#0F172A] fd-hairline-border font-mono text-[10px] text-[#4ADE80] hover:border-[#4ADE80] cursor-pointer';
        acceptAllBtn.textContent = 'Accept All';
        acceptAllBtn.dataset.action = 'accept-all';
        acceptAllBtn.addEventListener('click', function () {
          let applied = 0;
          turn.proposed_diff.forEach(function (item) {
            if (item.decision !== 'accepted' && item.decision !== 'rejected') {
              if (applyProposedField(item)) {
                item.decision = 'accepted';
                applied += 1;
              }
            }
          });
          if (applied > 0) {
            writeStateIntoForm();
            FB.saveLocalDraft(buildRequestPayload(), state.slug);
            schedulePreview();
            showStatus('Applied ' + applied + ' approved field update(s) from assistant.', false);
          }
          saveAssistantSession();
          renderAssistantMessages();
        });

        const rejectAllBtn = document.createElement('button');
        rejectAllBtn.type = 'button';
        rejectAllBtn.className = 'fd-btn px-2 py-0.5 rounded bg-[#0F172A] fd-hairline-border font-mono text-[10px] text-[#FCA5A5] hover:border-[#FF5449] cursor-pointer';
        rejectAllBtn.textContent = 'Reject All';
        rejectAllBtn.dataset.action = 'reject-all';
        rejectAllBtn.addEventListener('click', function () {
          turn.proposed_diff.forEach(function (item) {
            if (!item.decision) item.decision = 'rejected';
          });
          saveAssistantSession();
          renderAssistantMessages();
        });

        bulkActions.appendChild(acceptAllBtn);
        bulkActions.appendChild(rejectAllBtn);
        diffHead.appendChild(bulkActions);
        diffCard.appendChild(diffHead);

        turn.proposed_diff.forEach(function (item) {
          const row = document.createElement('div');
          row.className = 'fd-diff-row' +
            (item.decision === 'accepted' ? ' is-accepted' : item.decision === 'rejected' ? ' is-rejected' : '');
          row.dataset.diffField = item.field;

          const rowTop = document.createElement('div');
          rowTop.className = 'flex items-center justify-between gap-2';

          const lbl = document.createElement('span');
          lbl.className = 'font-mono text-[11px] font-semibold text-[#F8FAFC]';
          lbl.textContent = item.label || item.field;
          rowTop.appendChild(lbl);

          const statusTag = document.createElement('span');
          statusTag.className = 'font-mono text-[10px] uppercase ' +
            (item.decision === 'accepted' ? 'text-[#4ADE80]' : item.decision === 'rejected' ? 'text-[#FCA5A5]' : 'text-[#94A3B8]');
          statusTag.textContent = item.decision || 'pending';
          rowTop.appendChild(statusTag);
          row.appendChild(rowTop);

          const vals = document.createElement('div');
          vals.className = 'fd-diff-values';
          if (item.current_value) {
            const oldSpan = document.createElement('span');
            oldSpan.className = 'fd-diff-old';
            oldSpan.textContent = item.current_value;
            vals.appendChild(oldSpan);
            const arrow = document.createElement('span');
            arrow.textContent = '→';
            vals.appendChild(arrow);
          }
          const newSpan = document.createElement('span');
          newSpan.className = 'fd-diff-new';
          newSpan.textContent = item.proposed_value;
          vals.appendChild(newSpan);
          row.appendChild(vals);

          if (item.reason) {
            const reasonEl = document.createElement('span');
            reasonEl.className = 'font-mono text-[10px] text-[#94A3B8]';
            reasonEl.textContent = item.reason;
            row.appendChild(reasonEl);
          }

          if (!item.decision) {
            const rowActions = document.createElement('div');
            rowActions.className = 'fd-diff-actions pt-1';

            const accBtn = document.createElement('button');
            accBtn.type = 'button';
            accBtn.className = 'fd-btn px-2 py-0.5 rounded bg-[#0F172A] fd-hairline-border font-mono text-[10px] text-[#4ADE80] hover:border-[#4ADE80] cursor-pointer';
            accBtn.textContent = 'Accept Field';
            accBtn.dataset.action = 'accept-field';
            accBtn.dataset.field = item.field;
            accBtn.addEventListener('click', function () {
              if (applyProposedField(item)) {
                item.decision = 'accepted';
                writeStateIntoForm();
                FB.saveLocalDraft(buildRequestPayload(), state.slug);
                schedulePreview();
                showStatus('Applied approved field "' + (item.label || item.field) + '".', false);
              }
              saveAssistantSession();
              renderAssistantMessages();
            });

            const rejBtn = document.createElement('button');
            rejBtn.type = 'button';
            rejBtn.className = 'fd-btn px-2 py-0.5 rounded bg-[#0F172A] fd-hairline-border font-mono text-[10px] text-[#FCA5A5] hover:border-[#FF5449] cursor-pointer';
            rejBtn.textContent = 'Reject';
            rejBtn.dataset.action = 'reject-field';
            rejBtn.dataset.field = item.field;
            rejBtn.addEventListener('click', function () {
              item.decision = 'rejected';
              saveAssistantSession();
              renderAssistantMessages();
            });

            rowActions.appendChild(accBtn);
            rowActions.appendChild(rejBtn);
            row.appendChild(rowActions);
          }

          diffCard.appendChild(row);
        });

        box.appendChild(diffCard);
      }

      host.appendChild(box);
    });

    host.scrollTop = host.scrollHeight;
  }

  function setAssistantBusy(busy, scrapeOnly) {
    const isBusy = Boolean(busy);
    state.assistantBusy = isBusy;
    const sendBtn = $('btn-assist-send');
    const scrapeBtn = $('btn-assist-scrape');
    const promptInput = $('input-assist-prompt');
    const urlInput = $('input-assist-url');

    [sendBtn, scrapeBtn, promptInput, urlInput].forEach(function (el) {
      if (!el) return;
      if (isBusy) {
        el.disabled = true;
        el.setAttribute('aria-busy', 'true');
      } else {
        el.disabled = false;
        el.removeAttribute('aria-busy');
      }
    });

    if (sendBtn) {
      sendBtn.textContent = isBusy && !scrapeOnly ? 'Sending…' : 'Send →';
    }
    if (scrapeBtn) {
      scrapeBtn.textContent = isBusy && scrapeOnly ? 'Scraping…' : 'Scrape';
    }
    if (!isBusy) {
      syncAssistantIsolationUI();
    }
  }

  function sendAssistantRequest(options) {
    if (state.assistantBusy) return;
    readFormIntoState();

    const opts = options || {};
    const slug = state.slug || 'partner-preview';
    const isolated = isEffectivelyIsolated();
    const unsaved = !isolated && isUnsavedTenant();
    const urlVal = opts.url !== undefined ? String(opts.url || '').trim() : (($('input-assist-url') && $('input-assist-url').value) || '').trim();
    const promptVal = opts.prompt !== undefined ? String(opts.prompt || '').trim() : (($('input-assist-prompt') && $('input-assist-prompt').value) || '').trim();
    const useGemini = !isolated && !unsaved && Boolean($('toggle-assist-gemini') && $('toggle-assist-gemini').checked);
    const requestedGemini = Boolean(opts.useGemini || ($('toggle-assist-gemini') && $('toggle-assist-gemini').checked));

    if (isolated && (requestedGemini || urlVal)) {
      showStatus('CLIENT-ISOLATED mode blocks Gemini cloud inference and external URL scraping.', true);
      return;
    }
    if (unsaved && (requestedGemini || urlVal)) {
      syncAssistantIsolationUI();
      showStatus('Save Step 1 (Brand Kit) first before using Gemini cloud inference or URL scraping. Local Ollama prompt-only assist works now.', true);
      return;
    }

    if (!promptVal && !urlVal) {
      showStatus('Enter a prompt or a public https:// URL for the onboarding assistant.', true);
      return;
    }

    const userLabel = urlVal
      ? (promptVal ? promptVal + '\n[URL: ' + urlVal + ']' : 'Scrape and extract brand tokens from ' + urlVal)
      : promptVal;

    const historyForApi = state.assistantTurns.slice(-10).map(function (t) {
      return { role: t.role, content: t.content };
    });

    state.assistantTurns.push({
      role: 'user',
      content: userLabel,
      meta: useGemini ? 'opt-in gemini' : 'local ollama'
    });
    saveAssistantSession();
    renderAssistantMessages();

    if ($('input-assist-prompt') && !opts.keepPrompt) {
      $('input-assist-prompt').value = '';
    }

    setAssistantBusy(true, Boolean(opts.scrapeOnly));
    const statusText = $('assistant-status-text');
    if (statusText) statusText.textContent = urlVal ? 'Scraping public site & analyzing…' : 'Generating reviewable proposal…';

    const endpoint = opts.scrapeOnly
      ? '/api/tenants/' + encodeURIComponent(slug) + '/onboarding/scrape'
      : '/api/tenants/' + encodeURIComponent(slug) + '/onboarding/assist';

    const reqPayload = {
      prompt: promptVal,
      url: urlVal,
      use_gemini: useGemini,
      isolated: isolated,
      isolation_mode: state.isolation_mode,
      messages: historyForApi,
      current_state: buildRequestPayload()
    };

    apiFetch(endpoint, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(reqPayload)
    })
      .then(function (res) {
        if (!res || !res.ok || !res.data) {
          const isUnsavedErr = Boolean(res && (res.status === 409 || (res.data && res.data.error === 'TENANT_NOT_SAVED')));
          if (isUnsavedErr) {
            state.generative.statusSlug = String(slug || '').trim().toLowerCase();
            state.generative.persisted = false;
            syncAssistantIsolationUI();
          }
          const errMsg = (res && res.data && res.data.message) || (res && res.errorMessage) || (isUnsavedErr ? 'Save Step 1 (Brand Kit) first before using cloud assistant features.' : 'Onboarding assistant request failed.');
          state.assistantTurns.push({
            role: 'assistant',
            content: 'Error: ' + errMsg,
            meta: 'error'
          });
          showStatus(errMsg, true);
          return;
        }
        const data = res.data;
        const safeDiff = (Array.isArray(data.proposed_diff) ? data.proposed_diff : []).filter(function (item) {
          return item && item.field && !FB.containsParentBrand(item.proposed_value);
        });
        const metaParts = [data.provider || 'ollama'];
        if (data.model) metaParts.push(data.model);
        if (data.scraped && data.scraped.domain) metaParts.push('scraped: ' + data.scraped.domain);

        state.assistantTurns.push({
          role: 'assistant',
          content: data.reply || 'Review proposed changes below.',
          meta: metaParts.join(' · '),
          proposed_diff: safeDiff
        });
      })
      .catch(function (err) {
        console.warn('[branding] onboarding assistant request failed:', err);
        state.assistantTurns.push({
          role: 'assistant',
          content: 'Error: Unable to reach onboarding assistant endpoint.',
          meta: 'offline'
        });
      })
      .finally(function () {
        setAssistantBusy(false, false);
        if (statusText) statusText.textContent = 'Proposals require explicit approval';
        saveAssistantSession();
        renderAssistantMessages();
      });
  }

  function applyAndOpenLaunchpad() {
    saveBrandKit().then(function (kit) {
      if (!kit) return;
      const targetSlug = kit.slug || state.slug;
      if (targetSlug) {
        setDirty(false);
        FB.setActiveTenantSlug(targetSlug);
        const mid = getActiveMatterParam();
        const matterSuffix = mid ? ('&matter_id=' + encodeURIComponent(mid)) : '';
        window.location.href = '/?tenant=' + encodeURIComponent(targetSlug) + matterSuffix;
      }
    });
  }

  function wireWizardNavigation() {
    const tabs = Array.from(document.querySelectorAll('.fd-brand-tab[data-step]'));
    tabs.forEach(function (tab) {
      tab.addEventListener('click', function () {
        const target = Number(tab.dataset.step);
        goToStep(target, false);
      });
    });

    const backBtn = $('btn-wizard-back');
    if (backBtn) {
      backBtn.addEventListener('click', function () {
        if (state.currentStep > 1) {
          goToStep(state.currentStep - 1, true);
        }
      });
    }

    const nextBtn = $('btn-wizard-next');
    if (nextBtn) {
      nextBtn.addEventListener('click', function () {
        if (state.currentStep < 5) {
          goToStep(state.currentStep + 1, false);
        }
      });
    }

    const stepTargetMap = {
      identity: 1,
      visuals: 2,
      theme: 3,
      schemas: 4,
      review: 5
    };
    const stepBtns = Array.from(document.querySelectorAll('[data-step-target]'));
    stepBtns.forEach(function (btn) {
      btn.addEventListener('click', function () {
        const targetNum = stepTargetMap[btn.dataset.stepTarget];
        if (targetNum) {
          goToStep(targetNum, targetNum <= state.currentStep);
        }
      });
    });

    function openTemplatesTab() {
      const allTabs = Array.from(document.querySelectorAll('.fd-brand-tab[data-tab]'));
      allTabs.forEach(function (t) {
        const active = t.id === 'tab-templates';
        t.classList.toggle('is-active', active);
        t.setAttribute('aria-selected', String(active));
        t.setAttribute('tabindex', active ? '0' : '-1');
        const panel = $('panel-' + t.dataset.tab);
        if (panel) panel.hidden = !active;
      });
      loadSavedTemplateDefaults();
    }

    const templatesTab = $('tab-templates');
    if (templatesTab) {
      templatesTab.addEventListener('click', openTemplatesTab);
    }

    const openTemplatesBtn = $('btn-open-templates-tab');
    if (openTemplatesBtn) {
      openTemplatesBtn.addEventListener('click', openTemplatesTab);
    }

    const pageTabs = Array.from(document.querySelectorAll('[data-site-page]'));
    pageTabs.forEach(function (ptab) {
      ptab.addEventListener('click', function () {
        const targetPage = ptab.dataset.sitePage;
        pageTabs.forEach(function (pt) {
          const active = pt.dataset.sitePage === targetPage;
          pt.classList.toggle('is-active', active);
          pt.setAttribute('aria-selected', String(active));
          pt.setAttribute('tabindex', active ? '0' : '-1');
          const panel = $('site-page-panel-' + pt.dataset.sitePage);
          if (panel) panel.hidden = !active;
        });
      });
    });

    if (typeof window.initAccessibleTablists === 'function') {
      window.initAccessibleTablists(document);
    }

    const resetBtn = $('btn-reset-draft');
    if (resetBtn) {
      resetBtn.addEventListener('click', function () {
        const activeSlug = state.slug || FB.getActiveTenantSlug() || 'new-tenant';
        resetWizardState(activeSlug, 'Cleared draft for "' + activeSlug + '" and reset wizard inputs.');
        loadAssistantSession();
      });
    }
  }

  function getActiveTenantSlugForTemplates() {
    readFormIntoState();
    return (state.slug || '').trim().toLowerCase();
  }

  function loadTemplatesCatalog() {
    const sel = $('template-select');
    return apiFetch('/api/templates')
      .then(function (res) {
        if (!res || !res.ok || !res.data || !Array.isArray(res.data.templates)) return;
        state.templatesCatalog = res.data.templates;
        renderTemplateSwitches();
        if (!sel) return;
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
        console.warn('[branding] load templates catalog failed:', err);
        showStatus('Failed to load template catalog: ' + (err && err.message ? err.message : 'error'), true);
      });
  }

  function loadSavedTemplateDefaults() {
    const slug = getActiveTenantSlugForTemplates();
    if (!slug) {
      state.savedTemplateDefaults = {};
      return Promise.resolve();
    }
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

  function clearTemplatePdfPreview() {
    if (state.previewObjectUrl) {
      if (typeof window !== 'undefined' && window.URL && typeof window.URL.revokeObjectURL === 'function') {
        window.URL.revokeObjectURL(state.previewObjectUrl);
      }
      state.previewObjectUrl = '';
    }
    const iframe = $('template-preview-iframe');
    if (iframe) iframe.src = 'about:blank';
    const panel = $('template-pdf-preview-panel');
    if (panel) panel.hidden = true;
    const shaEl = $('template-preview-sha256');
    if (shaEl) shaEl.textContent = '—';
    const metaEl = $('template-preview-meta');
    if (metaEl) metaEl.textContent = '';
    const warnEl = $('template-preview-warnings');
    if (warnEl) {
      warnEl.textContent = '0 WARNINGS';
      warnEl.className = 'fd-wcag-badge is-pass';
    }
    const dlEl = $('template-preview-download');
    if (dlEl) {
      dlEl.setAttribute('href', '#');
      dlEl.download = 'preview.pdf';
    }
    const openTabEl = $('template-preview-open-tab');
    if (openTabEl) {
      openTabEl.setAttribute('href', '#');
    }
  }

  function selectTemplate(templateName) {
    clearTemplatePdfPreview();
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
        setPerTemplateDirty(false);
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
    input.addEventListener('input', function () {
      setPerTemplateDirty(true);
    });
    input.addEventListener('change', function () {
      setPerTemplateDirty(true);
    });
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
    if (enabledToggle) {
      enabledToggle.checked = state.enabledTemplates.indexOf(templateName) !== -1;
    }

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

  function savePerTemplateDefaults() {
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
        setTemplateEnabled(tname, enabled, { markDirty: false });
        setPerTemplateDirty(false);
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
      const openTabEl = $('template-preview-open-tab');
      if (openTabEl) {
        openTabEl.href = state.previewObjectUrl;
      }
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
      'input-legal-entity', 'input-street-address', 'input-phone',
      'input-industry', 'input-core-services', 'input-brand-tone',
      'select-font-display', 'select-font-body', 'select-font-mono',
      'select-doc-template', 'input-doc-footer-note', 'input-site-cta',
      'input-zola-site-title', 'input-site-base-url', 'input-zola-site-description', 'input-site-contact-email',
      'input-site-index-body',
      'site-page-services-title', 'site-page-services-desc', 'site-page-services-body',
      'site-page-contact-title', 'site-page-contact-desc', 'site-page-contact-body',
      'site-page-terms-title', 'site-page-terms-desc', 'site-page-terms-body'
    ].forEach(function (id) {
      const el = $(id);
      if (el) {
        el.addEventListener('input', function () {
          setDirty(true);
          clearStepError();
          schedulePreview();
          scheduleDraftSave();
        });
        if (el.tagName === 'SELECT') {
          el.addEventListener('change', function () {
            setDirty(true);
            clearStepError();
            schedulePreview();
            scheduleDraftSave();
          });
        }
      }
    });

    const isoSel = $('select-isolation-mode');
    if (isoSel) {
      isoSel.addEventListener('change', function () {
        state.isolation_mode = isoSel.value || 'STANDARD';
        syncAssistantIsolationUI();
        schedulePreview();
        scheduleDraftSave();
      });
    }

    const zolaToggle = $('toggle-zola-website');
    if (zolaToggle) {
      zolaToggle.addEventListener('change', function () {
        syncZolaFieldsVisibility();
        updateSiteToggleUi();
        readFormIntoState();
        setDirty(true);
        scheduleDraftSave();
      });
    }

    ['services', 'contact', 'terms'].forEach(function (pageSlug) {
      const enEl = $('site-page-' + pageSlug + '-enabled');
      if (enEl) {
        enEl.addEventListener('change', function () {
          readFormIntoState();
          setDirty(true);
          scheduleDraftSave();
        });
      }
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
          if (state.theme.preset_id) {
            state.theme.preset_id = '';
            syncPresetCardSelection();
          }
          setDirty(true);
          schedulePreview();
          scheduleDraftSave();
        });
        text.addEventListener('input', function () {
          const v = text.value.trim();
          if (HEX_RE.test(v)) {
            picker.value = v.toUpperCase();
            if (state.theme.preset_id) {
              state.theme.preset_id = '';
              syncPresetCardSelection();
            }
            setDirty(true);
            schedulePreview();
            scheduleDraftSave();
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

    const saveDraftBtn = $('btn-save-draft');
    if (saveDraftBtn) {
      saveDraftBtn.addEventListener('click', function () { saveDraftNow(false); });
    }

    const slugEl = $('input-slug');
    if (slugEl) {
      slugEl.addEventListener('input', function () {
        const nextSlug = (slugEl.value || '').trim().toLowerCase();
        if (nextSlug !== state.publish.slug) {
          renderPublishStatus({ status: 'unpublished', subdomain_url: buildSubdomainUrl(nextSlug), sha256: null, published_at: null }, nextSlug);
        }
      });
    }

    const saveKitBtn = $('btn-save-kit');
    if (saveKitBtn) {
      saveKitBtn.addEventListener('click', function () { saveBrandKit(); });
    }

    const suggestDossierBtn = $('btn-suggest-dossier');
    if (suggestDossierBtn) {
      suggestDossierBtn.addEventListener('click', function () { requestDossierAssist(); });
    }
    const applyDossierBtn = $('btn-apply-dossier-draft');
    if (applyDossierBtn) {
      applyDossierBtn.addEventListener('click', function () { applyDossierDraftToForm(); });
    }
    const dismissDossierBtn = $('btn-dismiss-dossier-draft');
    if (dismissDossierBtn) {
      dismissDossierBtn.addEventListener('click', function () { dismissDossierDraft(); });
    }

    if (slugEl) {
      slugEl.addEventListener('input', updateSiteToggleUi);
    }
    const buildSiteBtn = $('btn-build-site');
    if (buildSiteBtn) {
      buildSiteBtn.addEventListener('click', function () {
        buildAndPublishSite();
      });
    }

    ['btn-publish-subdomain', 'btn-review-publish-subdomain'].forEach(function (id) {
      const btn = $(id);
      if (btn) {
        btn.addEventListener('click', function () {
          publishSubdomain();
        });
      }
    });

    const exportKitBtn = $('btn-export-kit');
    if (exportKitBtn) {
      exportKitBtn.addEventListener('click', exportBrandKit);
    }

    const brandKitPdfBtn = $('btn-export-brand-kit-pdf');
    if (brandKitPdfBtn) {
      brandKitPdfBtn.addEventListener('click', function () {
        compileBrandKitPdf();
      });
    }

    ['btn-apply-launchpad', 'btn-review-apply-launchpad'].forEach(function (id) {
      const btn = $(id);
      if (btn) btn.addEventListener('click', applyAndOpenLaunchpad);
    });

    $('saved-tenants-select').addEventListener('change', function (e) {
      const val = (e.target.value || '').trim();
      const prev = state.lastSelectedTenant || '';
      if (state.isDirty && typeof openConfirmModal === 'function') {
        openConfirmModal({
          id: 'fd-branding-unsaved-modal',
          title: 'Discard Unsaved Changes?',
          message: 'You have unsaved branding edits. Discard them and switch tenants?',
          confirmLabel: 'Discard & Switch',
          cancelLabel: 'Keep Editing',
          tone: 'danger',
          triggerEl: e.target
        }).then(function (proceed) {
          if (!proceed) {
            e.target.value = prev;
            return;
          }
          setDirty(false);
          state.lastSelectedTenant = val || '';
          if (val) {
            loadTenantBySlug(val);
          } else {
            FB.setActiveTenantSlug('');
            resetToNewTenant();
          }
        });
        return;
      }
      state.lastSelectedTenant = val || '';
      if (val) {
        loadTenantBySlug(val);
      } else {
        FB.setActiveTenantSlug('');
        resetToNewTenant();
      }
    });

    if ($('btn-toggle-assistant')) {
      $('btn-toggle-assistant').addEventListener('click', function () {
        setAssistantOpen(!state.assistantOpen);
      });
    }
    if ($('btn-close-assistant')) {
      $('btn-close-assistant').addEventListener('click', function () {
        setAssistantOpen(false);
      });
    }
    if ($('btn-clear-assistant')) {
      $('btn-clear-assistant').addEventListener('click', function () {
        state.assistantTurns = [];
        saveAssistantSession();
        renderAssistantMessages();
      });
    }
    if ($('btn-assist-send')) {
      $('btn-assist-send').addEventListener('click', function () {
        sendAssistantRequest({ scrapeOnly: false });
      });
    }
    if ($('btn-assist-scrape')) {
      $('btn-assist-scrape').addEventListener('click', function () {
        sendAssistantRequest({ scrapeOnly: true });
      });
    }
    if ($('input-assist-prompt')) {
      $('input-assist-prompt').addEventListener('keydown', function (e) {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
          e.preventDefault();
          sendAssistantRequest({ scrapeOnly: false });
        }
      });
    }

    const toggleAll = $('toggle-enable-all-templates');
    if (toggleAll) {
      toggleAll.addEventListener('change', function () {
        if (toggleAll.checked) {
          state.enabledTemplates = state.templatesCatalog.map(function (t) { return t.name; });
        } else {
          state.enabledTemplates = [];
        }
        renderTemplateSwitches();
        setSharedTemplatesDirty(true);
      });
    }

    [
      'input-default-issuer-line',
      'select-default-classification',
      'input-default-signatory-name',
      'input-default-signatory-title',
      'input-default-payment-terms'
    ].forEach(function (id) {
      const el = $(id);
      if (!el) return;
      el.addEventListener('input', function () {
        readTemplateDefaultsIntoState();
        setSharedTemplatesDirty(true);
      });
      if (el.tagName === 'SELECT') {
        el.addEventListener('change', function () {
          readTemplateDefaultsIntoState();
          setSharedTemplatesDirty(true);
        });
      }
    });

    const perTplToggle = $('template-enabled-toggle');
    if (perTplToggle) {
      perTplToggle.addEventListener('change', function () {
        const tname = state.selectedTemplate || ($('template-select') && $('template-select').value) || '';
        if (tname) {
          setTemplateEnabled(tname, Boolean(perTplToggle.checked), { markDirty: true });
        } else {
          setSharedTemplatesDirty(true);
        }
      });
    }

    const btnSaveDefaults = $('btn-save-template-defaults');
    if (btnSaveDefaults) {
      btnSaveDefaults.addEventListener('click', function () {
        saveTemplateDefaults(false);
      });
    }

    const tplSelect = $('template-select');
    if (tplSelect) {
      tplSelect.addEventListener('change', function (e) {
        selectTemplate(e.target.value);
      });
    }
    const btnSavePerTpl = $('btn-save-per-template-defaults');
    if (btnSavePerTpl) btnSavePerTpl.addEventListener('click', savePerTemplateDefaults);
    const btnPreviewTpl = $('btn-preview-template-pdf');
    if (btnPreviewTpl) btnPreviewTpl.addEventListener('click', previewTemplatePdf);
    const btnResetTpl = $('btn-reset-template-defaults');
    if (btnResetTpl) {
      btnResetTpl.addEventListener('click', function () {
        if (state.selectedTemplate && state.activeSchema) {
          delete state.savedTemplateDefaults[state.selectedTemplate];
          renderSchemaForm(state.activeSchema, state.selectedTemplate);
          setPerTemplateDirty(true);
          showStatus('Reset form fields to schema defaults (save to persist).', false);
        }
      });
    }

    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('beforeunload', function (e) {
        clearTemplatePdfPreview();
        if (!state.isDirty) return;
        e.preventDefault();
        e.returnValue = '';
      });

      window.addEventListener('flightdeck:auth-retry', function () {
        fetchPreview();
        loadSavedTenantsList(state.slug);
        loadGenerativeStatus(state.slug);
        loadTemplatesCatalog();
        loadTemplateDefaults(state.slug);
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
      genSlotSelect.addEventListener('change', function () {
        state.generative.previewDraftSlot = null;
        renderGenerativePanel();
        if (state.latestKit) {
          renderLivePreview(state.latestKit);
        }
      });
    }

    const genPreviewLiveBtn = $('btn-gen-preview-live');
    if (genPreviewLiveBtn) {
      genPreviewLiveBtn.addEventListener('click', toggleDraftLivePreview);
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

  function readTemplateDefaultsIntoState() {
    const issuerEl = $('input-default-issuer-line');
    const sigNameEl = $('input-default-signatory-name');
    const sigTitleEl = $('input-default-signatory-title');
    const termsEl = $('input-default-payment-terms');
    const clsEl = $('select-default-classification');
    state.sharedDefaults = {
      issuer_line: issuerEl ? issuerEl.value.trim() : '',
      signatory_name: sigNameEl ? sigNameEl.value.trim() : '',
      signatory_title: sigTitleEl ? sigTitleEl.value.trim() : '',
      payment_terms: termsEl ? termsEl.value.trim() : '',
      default_classification: clsEl ? (clsEl.value || 'CLIENT-ISOLATED') : 'CLIENT-ISOLATED'
    };
  }

  function writeTemplateDefaultsIntoForm() {
    const d = state.sharedDefaults || {};
    const issuerEl = $('input-default-issuer-line');
    const sigNameEl = $('input-default-signatory-name');
    const sigTitleEl = $('input-default-signatory-title');
    const termsEl = $('input-default-payment-terms');
    const clsEl = $('select-default-classification');
    if (issuerEl) issuerEl.value = d.issuer_line || '';
    if (sigNameEl) sigNameEl.value = d.signatory_name || '';
    if (sigTitleEl) sigTitleEl.value = d.signatory_title || '';
    if (termsEl) termsEl.value = d.payment_terms || '';
    if (clsEl) clsEl.value = d.default_classification || 'CLIENT-ISOLATED';
  }

  function syncPerTemplateEnabledToggle() {
    const enabledToggle = $('template-enabled-toggle');
    if (!enabledToggle || !state.selectedTemplate) return;
    enabledToggle.checked = state.enabledTemplates.indexOf(state.selectedTemplate) !== -1;
  }

  function updateEnableAllState() {
    const total = state.templatesCatalog.length;
    const enabledCount = state.enabledTemplates.length;
    const label = enabledCount + ' / ' + total + ' enabled';
    const badge = $('templates-enabled-count');
    if (badge) {
      badge.textContent = label;
    }
    const step4Badge = $('step4-templates-enabled-count');
    if (step4Badge) {
      step4Badge.textContent = label;
    }
    const toggleAll = $('toggle-enable-all-templates');
    if (toggleAll) {
      toggleAll.checked = total > 0 && enabledCount === total;
      toggleAll.indeterminate = enabledCount > 0 && enabledCount < total;
    }
    syncPerTemplateEnabledToggle();
  }

  function setTemplateEnabled(templateName, enabled, options) {
    if (!templateName) return;
    const opts = options || {};
    const next = new Set(state.enabledTemplates);
    if (enabled) {
      next.add(templateName);
    } else {
      next.delete(templateName);
    }
    if (state.templatesCatalog.length > 0) {
      state.enabledTemplates = state.templatesCatalog
        .map(function (item) { return item.name; })
        .filter(function (name) { return next.has(name); });
    } else {
      state.enabledTemplates = Array.from(next);
    }
    if (state.savedTemplateDefaults[templateName]) {
      state.savedTemplateDefaults[templateName].enabled = Boolean(enabled);
    }
    renderTemplateSwitches();
    if (opts.markDirty) {
      setSharedTemplatesDirty(true);
    }
  }

  function renderTemplateSwitches() {
    const wrap = $('template-switches-list');
    if (!wrap) return;
    wrap.textContent = '';
    if (!state.templatesCatalog.length) {
      const empty = document.createElement('p');
      empty.className = 'font-mono text-xs text-[#94A3B8]';
      empty.textContent = 'No Typst templates discovered.';
      wrap.appendChild(empty);
      updateEnableAllState();
      return;
    }
    const enabledSet = new Set(state.enabledTemplates);
    state.templatesCatalog.forEach(function (tpl) {
      const isEnabled = enabledSet.has(tpl.name);
      const row = document.createElement('label');
      row.className = 'fd-template-row' + (isEnabled ? ' is-enabled' : '');

      const left = document.createElement('div');
      left.className = 'flex items-start gap-2.5 min-w-0';

      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'fd-template-checkbox fd-template-switch';
      cb.dataset.templateName = tpl.name;
      cb.checked = isEnabled;
      cb.addEventListener('change', function () {
        const next = new Set(state.enabledTemplates);
        if (cb.checked) {
          next.add(tpl.name);
        } else {
          next.delete(tpl.name);
        }
        state.enabledTemplates = state.templatesCatalog
          .map(function (item) { return item.name; })
          .filter(function (name) { return next.has(name); });
        if (state.savedTemplateDefaults[tpl.name]) {
          state.savedTemplateDefaults[tpl.name].enabled = Boolean(cb.checked);
        }
        row.classList.toggle('is-enabled', cb.checked);
        updateEnableAllState();
        setSharedTemplatesDirty(true);
      });

      const info = document.createElement('div');
      info.className = 'flex flex-col gap-0.5 min-w-0';

      const title = document.createElement('span');
      title.className = 'font-display text-xs font-semibold text-[#F8FAFC] truncate';
      title.textContent = tpl.title || tpl.name;

      const desc = document.createElement('span');
      desc.className = 'font-mono text-[10px] text-[#94A3B8]';
      desc.textContent = (tpl.filename || tpl.name) + (tpl.description ? ' — ' + tpl.description : '');

      info.appendChild(title);
      info.appendChild(desc);
      left.appendChild(cb);
      left.appendChild(info);

      const stage = document.createElement('span');
      stage.className = 'fd-template-stage';
      stage.textContent = tpl.stage || tpl.category || 'general';

      row.appendChild(left);
      row.appendChild(stage);
      wrap.appendChild(row);
    });
    updateEnableAllState();
  }

  function resetLocalTemplateDefaults() {
    const cleanDefaults = createDefaultState();
    state.enabledTemplates = [];
    state.sharedDefaults = Object.assign({}, cleanDefaults.sharedDefaults);
    writeTemplateDefaultsIntoForm();
    renderTemplateSwitches();
  }

  function resolveTemplateDefaultsTenantId(explicitSlug) {
    const slugVal = (
      explicitSlug !== undefined
        ? String(explicitSlug || '')
        : String(state.lastSelectedTenant || ($('input-slug') && $('input-slug').value) || state.slug || '')
    ).trim().toLowerCase();
    return slugVal;
  }

  function loadTemplateDefaults(explicitSlug) {
    const tid = resolveTemplateDefaultsTenantId(explicitSlug);
    const url = '/api/tenant/template-defaults' + (tid ? ('?tenant_id=' + encodeURIComponent(tid)) : '');
    const opts = tid ? { headers: { 'X-Tenant-Id': tid } } : {};
    return apiFetch(url, opts)
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (data) {
        if (!data) return;
        state.enabledTemplates = Array.isArray(data.enabled_templates) ? data.enabled_templates.slice() : [];
        const legacyDocIssuer = String((state.schemas && state.schemas.doc_issuer) || '').trim();
        state.sharedDefaults = Object.assign(
          {
            issuer_line: '',
            signatory_name: '',
            signatory_title: '',
            payment_terms: '',
            default_classification: 'CLIENT-ISOLATED'
          },
          data.shared_defaults || {}
        );
        if (!state.sharedDefaults.issuer_line && legacyDocIssuer && !FB.containsParentBrand(legacyDocIssuer)) {
          state.sharedDefaults.issuer_line = legacyDocIssuer;
        }
        writeTemplateDefaultsIntoForm();
        renderTemplateSwitches();
      })
      .catch(function (err) {
        console.warn('[branding] load template defaults failed:', err);
      });
  }

  function saveTemplateDefaults(silent) {
    readFormIntoState();
    readTemplateDefaultsIntoState();
    const activeTid = typeof getRequestTenantId === 'function' ? getRequestTenantId() : '';
    const tid = resolveTemplateDefaultsTenantId() || (activeTid && activeTid !== 'internal' ? activeTid : '');
    if (FB.containsParentBrand(JSON.stringify(state.sharedDefaults))) {
      if (!silent) {
        showStatus('Restricted parent-brand name detected in document defaults. White-label defaults must use independent brand values.', true);
      }
      return Promise.resolve(null);
    }
    const headers = { 'Content-Type': 'application/json' };
    if (tid) headers['X-Tenant-Id'] = tid;
    const payload = {
      enabled_templates: state.enabledTemplates.slice(),
      shared_defaults: Object.assign({}, state.sharedDefaults)
    };
    if (tid) payload.tenant_id = tid;

    return apiFetch('/api/tenant/template-defaults' + (tid && tid !== 'internal' ? ('?tenant_id=' + encodeURIComponent(tid)) : ''), {
      method: 'PUT',
      headers: headers,
      body: JSON.stringify(payload)
    })
      .then(function (res) {
        if (!res || !res.ok) {
          if (!silent) {
            showStatus(
              (res && res.data && (res.data.detail || res.data.message)) || (res && res.errorMessage) || 'Failed to save template defaults.',
              true
            );
          }
          return null;
        }
        if (res.data) {
          state.enabledTemplates = Array.isArray(res.data.enabled_templates) ? res.data.enabled_templates.slice() : state.enabledTemplates;
          state.sharedDefaults = Object.assign({}, state.sharedDefaults, res.data.shared_defaults || {});
          writeTemplateDefaultsIntoForm();
          renderTemplateSwitches();
        }
        setSharedTemplatesDirty(false);
        if (!silent) {
          showStatus('Saved Typst template defaults (' + state.enabledTemplates.length + ' / ' + state.templatesCatalog.length + ' templates enabled).', false);
        }
        return res.data;
      })
      .catch(function () {
        if (!silent) {
          showStatus('Unable to reach backend API while saving template defaults.', true);
        }
        return null;
      });
  }

  function renderDossierAssistReview(draft, scrubbedFields, message) {
    const banner = $('dossier-assist-review');
    const summaryEl = $('dossier-assist-review-summary');
    const listEl = $('dossier-assist-review-fields');
    if (!banner || !listEl) return;
    if (!draft || typeof draft !== 'object') {
      banner.hidden = true;
      listEl.textContent = '';
      return;
    }
    state.pendingDossierDraft = draft;
    if (summaryEl) {
      const scrubbedNote = Array.isArray(scrubbedFields) && scrubbedFields.length
        ? ' (scrubbed: ' + scrubbedFields.join(', ') + ')'
        : '';
      summaryEl.textContent = (message || 'Suggested Brand Dossier Ready for Review') + scrubbedNote;
    }
    listEl.textContent = '';
    const ident = draft.identity || {};
    const theme = draft.theme || {};
    const entries = [
      ['Brand Name', ident.brand_name],
      ['Workspace Title', ident.workspace_title],
      ['Tagline', ident.tagline],
      ['Domain', ident.domain],
      ['Industry', ident.industry],
      ['Address', ident.address],
      ['Phone', ident.phone],
      ['Support', ident.support_label],
      ['Footer', ident.footer_label],
      ['Preset', theme.preset_id],
      ['Display Font', theme.font_display],
      ['Body Font', theme.font_body],
      ['Monospace Font', theme.font_mono]
    ];
    entries.forEach(function (pair) {
      if (!pair[1]) return;
      const wrap = document.createElement('div');
      wrap.className = 'flex flex-col min-w-0';
      const dt = document.createElement('dt');
      dt.className = 'text-[10px] uppercase tracking-wider text-[#94A3B8]';
      dt.textContent = pair[0];
      const dd = document.createElement('dd');
      dd.className = 'text-[#F8FAFC] break-words';
      dd.textContent = String(pair[1]);
      wrap.appendChild(dt);
      wrap.appendChild(dd);
      listEl.appendChild(wrap);
    });
    banner.hidden = false;
  }

  function dismissDossierDraft() {
    state.pendingDossierDraft = null;
    renderDossierAssistReview(null);
  }

  function applyDossierDraftToForm() {
    const draft = state.pendingDossierDraft;
    if (!draft || typeof draft !== 'object') return;
    const ident = draft.identity || {};
    const theme = draft.theme || {};
    ['brand_name', 'workspace_title', 'tagline', 'domain', 'footer_label', 'support_label', 'industry', 'phone'].forEach(function (k) {
      if (typeof ident[k] === 'string' && ident[k].trim()) {
        state.identity[k] = ident[k].trim();
      }
    });
    if (typeof ident.address === 'string' && ident.address.trim()) {
      state.identity.address = ident.address.trim().slice(0, 160);
      state.identity.street_address = state.identity.address;
    }
    state.dossier.industry = state.identity.industry;
    state.dossier.phone = state.identity.phone;
    state.dossier.address = state.identity.address;

    if (typeof theme.preset_id === 'string' && theme.preset_id.trim()) {
      const preset = (state.presets || []).find(function (p) { return p && p.id === theme.preset_id; });
      if (preset) {
        state.theme.preset_id = preset.id;
        state.theme.canvas = preset.canvas || state.theme.canvas;
        state.theme.surface = preset.surface || state.theme.surface;
        state.theme.primary = preset.primary || state.theme.primary;
        state.theme.secondary = preset.secondary || state.theme.secondary;
      } else {
        state.theme.preset_id = theme.preset_id.trim();
      }
    }
    if (typeof theme.font_display === 'string' && state.fonts.display.indexOf(theme.font_display) !== -1) {
      state.theme.font_display = theme.font_display;
    }
    if (typeof theme.font_body === 'string' && state.fonts.body.indexOf(theme.font_body) !== -1) {
      state.theme.font_body = theme.font_body;
    }
    if (typeof theme.font_mono === 'string' && state.fonts.mono.indexOf(theme.font_mono) !== -1) {
      state.theme.font_mono = theme.font_mono;
    }

    dismissDossierDraft();
    writeStateIntoForm();
    setDirty(true);
    renderLivePreview(buildLocalBrandKit(buildRequestPayload()));
    schedulePreview();
    scheduleDraftSave();
    showStatus('Applied suggested brand dossier to form. Review and click Save Brand Kit when ready.', false);
  }

  function requestDossierAssist() {
    if (state.dossierAssistBusy) return Promise.resolve(null);
    readFormIntoState();
    const slug = (state.slug || '').trim().toLowerCase();
    if (!slug || !SLUG_RE.test(slug)) {
      showStatus('Enter a valid tenant slug (2-48 lowercase letters, numbers, or hyphens) before requesting a dossier.', true);
      return Promise.resolve(null);
    }
    const btn = $('btn-suggest-dossier');
    state.dossierAssistBusy = true;
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Generating…';
    }
    const payload = {
      brand_name: state.identity.brand_name,
      description: state.identity.core_services || state.identity.tagline,
      industry: state.identity.industry,
      address: state.identity.address,
      phone: state.identity.phone,
      workspace_title: state.identity.workspace_title,
      tagline: state.identity.tagline,
      domain: state.identity.domain,
      footer_label: state.identity.footer_label,
      support_label: state.identity.support_label
    };
    return apiFetch('/api/tenants/' + encodeURIComponent(slug) + '/assist', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
      .then(function (res) {
        if (!res || !res.ok || !res.data || !res.data.draft) {
          const msg = (res && res.data && res.data.message) || (res && res.errorMessage) || 'Local Ollama dossier assist unavailable. Continue manual editing.';
          showStatus(msg, true);
          return null;
        }
        renderDossierAssistReview(res.data.draft, res.data.scrubbed_fields || [], res.data.message);
        showStatus('Local Ollama dossier draft ready — review and click Apply to Form to populate fields.', false);
        return res.data;
      })
      .catch(function (err) {
        console.warn('[branding] dossier assist failed:', err);
        showStatus('Unable to reach local Ollama dossier assist endpoint. Manual editing remains active.', true);
        return null;
      })
      .finally(function () {
        state.dossierAssistBusy = false;
        if (btn) {
          btn.disabled = false;
          btn.textContent = 'Suggest Brand Dossier';
        }
      });
  }

  function init() {
    wireWizardNavigation();
    wireInputs();
    renderStyleChips();
    renderSchemaCheckboxes();
    renderGenerativePanel();
    renderPublishStatus(state.publish, state.slug);
    syncMatterNavLinks();
    setActiveStep(0);
    setAssistantOpen(false);
    loadTemplatesCatalog();
    renderLivePreview(buildLocalBrandKit(buildRequestPayload()));
    setDirty(false);

    apiFetch('/api/branding/presets')
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (data) {
        if (data) {
          state.presets = data.presets || [];
          state.emblemStyles = data.emblem_styles || state.emblemStyles;
          state.backdropStyles = data.backdrop_styles || state.backdropStyles;
          if (data.fonts && typeof data.fonts === 'object') {
            if (Array.isArray(data.fonts.display)) state.fonts.display = data.fonts.display;
            if (Array.isArray(data.fonts.body)) state.fonts.body = data.fonts.body;
            if (Array.isArray(data.fonts.mono)) state.fonts.mono = data.fonts.mono;
          }
          if (Array.isArray(data.document_schemas) && data.document_schemas.length > 0) {
            state.availableSchemas = data.document_schemas;
          }
          writeStateIntoForm();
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
            const draft = FB.loadLocalDraft(slugParam) || FB.loadLocalDraft();
            const draftSlug = draft && typeof draft.slug === 'string' ? draft.slug.trim().toLowerCase() : '';
            if (draft && draftSlug === slugParam && applyDraftToState(draft)) {
              writeStateIntoForm();
              goToStep(state.currentStep, true);
              loadAssistantSession();
              renderLivePreview(draft);
              showStatus('Restored local draft for "' + draftSlug + '" (saved tenant unavailable).', false);
              fetchPreview({ preserveStatus: true });
              loadTemplateDefaults(state.slug);
              loadSavedTemplateDefaults();
              loadGenerativeStatus(state.slug);
            } else {
              goToStep(1, true);
              loadAssistantSession();
              fetchPreview();
              if (state.slug) {
                loadTemplateDefaults(state.slug);
                loadSavedTemplateDefaults();
                loadGenerativeStatus(state.slug);
              } else {
                resetLocalTemplateDefaults();
              }
            }
          });
        } else {
          const draft = FB.loadLocalDraft(state.slug) || FB.loadLocalDraft();
          if (draft && applyDraftToState(draft)) {
            writeStateIntoForm();
            goToStep(state.currentStep, true);
            loadAssistantSession();
            renderLivePreview(draft);
            showStatus('Restored saved local draft' + (state.slug ? ' for "' + state.slug + '"' : '') + '.', false);
            fetchPreview({ preserveStatus: true });
            loadTemplateDefaults(state.slug);
            loadSavedTemplateDefaults();
            loadGenerativeStatus(state.slug);
          } else {
            writeStateIntoForm();
            goToStep(1, true);
            loadAssistantSession();
            fetchPreview();
            loadTemplateDefaults();
            loadSavedTemplateDefaults();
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
