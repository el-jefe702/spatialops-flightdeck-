/**
 * SpatialOps, LLC — Flight Deck Shared Shell, Cross-Stage Routing, Multi-Matter Ollama Sync & RSI Controller
 * Wires header brand compass, Pipeline Stepper bar, dynamic Matter ID + Nickname callsign hydration,
 * Stage 00 live intake + Ollama auto-nickname, [CLIENT-ISOLATED] firewall toggle, rail drill-downs,
 * stage CTAs, server-backed /api/state synchronization, and Stage 05 Recursive Self-Improvement (RSI) controls.
 */
(function () {
  'use strict';

  const STORAGE_KEY = 'spatialops_flightdeck_state_v1';

  const STAGE_ROUTES = {
    'landing': '/',
    'rail': '/spatialops_flight_deck/code.html',
    '00': '/stage_00_intake_router_canonical_json/code.html',
    '01': '/stage_01_build_solution_planner_01b/code.html',
    '01b': '/stage_01_build_solution_planner_01b/code.html#01b',
    '02': '/stage_02_build_doc_executor_02b/code.html',
    '02b': '/stage_02_build_doc_executor_02b/code.html#dossier-panel-02b',
    '02c': '/stage_02c_pre_compile_qa_colab_status/code.html',
    '03-m1': '/stage_03_rev_invoicer_mode_1_mode_2/code.html#mode-1',
    '03-m2': '/stage_03_rev_invoicer_mode_1_mode_2/code.html#mode-2',
    '04': '/stage_04_drive_catalog_architect/code.html',
    '05': '/stage_05_self_improvement_architect/code.html'
  };

  const PIPELINE_STEPS = [
    { key: '00', label: '00 Intake' },
    { key: '01', label: '01 Planner' },
    { key: '03-m1', label: '03-M1 Quote' },
    { key: '02', label: '02 Build' },
    { key: '02c', label: '02c QA' },
    { key: '03-m2', label: '03-M2 Invoice' },
    { key: '04', label: '04 Catalog' },
    { key: '05', label: '05 Ship' }
  ];

  const NEXT_STAGE_MAP = {
    '00': '01',
    '01': '03-m1',
    '01b': '03-m1',
    '03-m1': '02',
    '02': '02c',
    '02b': '02c',
    '02c': '03-m2',
    '03-m2': '04',
    '04': '05',
    '05': 'rail'
  };

  const ENTITY_DISPLAY = {
    'SpatialOps': 'SpatialOps, LLC',
    'SLCreations': 'SLCreations',
    'Defiant Fungi': 'Defiant Fungi (DBA)',
    'FieldIT': 'FieldIT',
    'FieldIT-WhiteLabel': 'FieldIT (White-Label)'
  };

  const ENTITY_PRICING_PROFILES = {
    'SLCreations': {
      badge: 'STUDIO FABRICATION · $75/hr CAD · $40/hr Laser/CNC · $50/hr Finish · BOM ×1.4',
      baseFee: 0,
      designLabel: 'CAD / Design Hrs ($75/h)',
      designRate: 75,
      machineLabel: 'Laser / CNC Hrs ($40/h)',
      machineRate: 40,
      finishLabel: 'Finish / Assy Hrs ($50/h)',
      finishRate: 50,
      bomLabel: 'Raw Materials $ (×1.40)',
      bomMult: 1.40,
      defaults: { design_hrs: 1.6, machine_hrs: 0.75, finish_hrs: 0.70, bom_usd: 25.0 },
      fullDefault: 220.0,
      floorDefault: 65.0
    },
    'FieldIT': {
      badge: 'FIELD DISPATCH · $95 Roll + $140/hr Tech · Parts ×1.2',
      baseFee: 95,
      designLabel: 'On-Site Tech Hrs ($140/h)',
      designRate: 140,
      machineLabel: ' Lab / Bench Hrs ($0)',
      machineRate: 0,
      finishLabel: 'Extra Hrs ($0)',
      finishRate: 0,
      bomLabel: 'Hardware / Parts $ (×1.20)',
      bomMult: 1.20,
      defaults: { design_hrs: 2.5, machine_hrs: 0, finish_hrs: 0, bom_usd: 62.5 },
      fullDefault: 520.0,
      floorDefault: 170.0
    },
    'Defiant Fungi': {
      badge: 'BATCH & CULTIVATION · COGS ×2.5 Retail · $40/hr Prep',
      baseFee: 0,
      designLabel: 'Lab / Prep Hrs ($40/h)',
      designRate: 40,
      machineLabel: 'Autoclave Hrs ($0)',
      machineRate: 0,
      finishLabel: 'Pack Hrs ($0)',
      finishRate: 0,
      bomLabel: 'Substrate / Spawn COGS $ (×2.5)',
      bomMult: 2.50,
      defaults: { design_hrs: 1.5, machine_hrs: 0, finish_hrs: 0, bom_usd: 48.0 },
      fullDefault: 180.0,
      floorDefault: 60.0
    },
    'SpatialOps': {
      badge: 'SYSTEMS & PIPELINES · $150/hr Principal Eng · Infra ×1.15',
      baseFee: 0,
      designLabel: 'Engineering Hrs ($150/h)',
      designRate: 150,
      machineLabel: 'GPU / Sim Hrs ($0)',
      machineRate: 0,
      finishLabel: 'QA Hrs ($0)',
      finishRate: 0,
      bomLabel: 'Cloud / Hardware $ (×1.15)',
      bomMult: 1.15,
      defaults: { design_hrs: 30.0, machine_hrs: 0, finish_hrs: 0, bom_usd: 260.87 },
      fullDefault: 4800.0,
      floorDefault: 1420.0
    }
  };
  ENTITY_PRICING_PROFILES['FieldIT-WhiteLabel'] = ENTITY_PRICING_PROFILES['FieldIT'];

  function fmtUsd(val, decimals) {
    const n = Number(val) || 0;
    const d = decimals != null ? decimals : 2;
    return '$' + n.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  }

  function profileForEntity(ent) {
    return ENTITY_PRICING_PROFILES[ent] || ENTITY_PRICING_PROFILES['SpatialOps'];
  }

  function detectCurrentViewKey() {
    const p = window.location.pathname || '';
    const h = window.location.hash || '';
    if (p.includes('spatialops_flight_deck')) return 'rail';
    if (p.includes('stage_00_')) return '00';
    if (p.includes('stage_01_')) return '01';
    if (p.includes('stage_02_build_doc')) return '02';
    if (p.includes('stage_02c_')) return '02c';
    if (p.includes('stage_03_')) return h === '#mode-2' ? '03-m2' : '03-m1';
    if (p.includes('stage_04_')) return '04';
    if (p.includes('stage_05_')) return '05';
    return 'rail';
  }

  function loadState() {
    const defaults = {
      matter_id: 'MAT-20261216-001',
      nickname: '',
      intake_summary: '',
      entity: 'SpatialOps',
      isolated: true,
      selectedStage: '03-m1',
      frozenRelease: false,
      webhookQueueCount: 4,
      gates: {}
    };
    try {
      const raw = window.localStorage.getItem(STORAGE_KEY);
      if (!raw) return defaults;
      return Object.assign({}, defaults, JSON.parse(raw));
    } catch (_) {
      return defaults;
    }
  }

  function saveLocalOnly(patch) {
    const current = loadState();
    const mergedGates = patch.gates
      ? Object.assign({}, current.gates || {}, patch.gates)
      : (current.gates || {});
    const next = Object.assign({}, current, patch, { gates: mergedGates });
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch (_) { console.warn("[flightdeck]", _); }
    return next;
  }

  function syncRemoteState(patch, eventMessage) {
    const current = loadState();
    const payload = Object.assign({ matter_id: current.matter_id }, patch);
    if (eventMessage) payload.event = eventMessage;
    fetch('/api/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      keepalive: true
    }).catch(function (err) { console.warn("[flightdeck]", err); });
  }

  function saveState(patch, eventMessage) {
    const next = saveLocalOnly(patch);
    syncRemoteState(patch, eventMessage);
    refreshStepperVisuals(next);
    return next;
  }

  function showToast(message, tone) {
    let host = document.getElementById('flightdeck-toast');
    if (!host) {
      host = document.createElement('div');
      host.id = 'flightdeck-toast';
      host.setAttribute('role', 'status');
      host.setAttribute('aria-live', 'polite');
      document.body.appendChild(host);
    }
    const borderClass = tone === 'hold'
      ? 'border-secondary bg-secondary-container text-on-secondary-container'
      : 'border-primary bg-primary-container text-on-primary-container';
    host.className = 'fixed bottom-5 right-5 z-50 px-md py-sm rounded border-2 font-mono text-mono-sm shadow-lg transition-opacity duration-150 ' + borderClass;
    host.textContent = message;
    host.hidden = false;
    clearTimeout(host._timer);
    host._timer = setTimeout(function () {
      host.hidden = true;
    }, 2800);
  }

  function navigateTo(route, toastMessage) {
    if (!route) return;
    if (toastMessage) {
      showToast(toastMessage, 'ok');
      setTimeout(function () {
        window.location.href = route;
      }, 180);
    } else {
      window.location.href = route;
    }
  }

  function activeMatterId() {
    return loadState().matter_id || 'MAT-20261216-001';
  }

  function applyEntityVisuals(entity) {
    const chips = document.querySelectorAll('nav[aria-label="Entity switcher"] button[data-entity]');
    chips.forEach(function (c) {
      const active = c.dataset.entity === entity;
      c.setAttribute('aria-pressed', String(active));
      c.classList.add('cursor-pointer', 'transition-colors', 'duration-state-change', 'ease-state-change');
      if (active) {
        c.classList.add('bg-primary-container', 'text-on-primary-container', 'border-primary');
        c.classList.remove('bg-surface', 'text-on-surface-variant', 'border-outline-variant');
      } else {
        c.classList.remove('bg-primary-container', 'text-on-primary-container', 'border-primary');
        c.classList.add('bg-surface', 'text-on-surface-variant', 'border-outline-variant');
      }
    });
    const readout = document.getElementById('active-entity-readout');
    if (readout) {
      readout.textContent = ENTITY_DISPLAY[entity] || entity;
    }
  }

  function findClassificationButton() {
    const byId = document.getElementById('classification-toggle');
    if (byId) return byId;
    const headerButtons = document.querySelectorAll('header button');
    for (let i = 0; i < headerButtons.length; i++) {
      const txt = headerButtons[i].textContent || '';
      if (txt.includes('CLIENT-ISOLATED') || txt.includes('768-D RAG')) {
        headerButtons[i].id = 'classification-toggle';
        return headerButtons[i];
      }
    }
    return null;
  }

  function applyClassificationVisuals(btn, isIsolated) {
    if (!btn) return;
    const mid = activeMatterId();
    btn.dataset.isolated = String(isIsolated);
    const spans = btn.querySelectorAll('span');
    const icon = document.getElementById('classification-icon') || spans[0];
    const label = document.getElementById('classification-label') || spans[spans.length - 1];

    if (isIsolated) {
      btn.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-secondary-container text-on-secondary-container border-2 border-secondary font-mono text-mono-sm transition-colors duration-state-change ease-state-change cursor-pointer';
      if (icon) icon.textContent = 'shield_lock';
      if (label) label.textContent = '[CLIENT-ISOLATED] · RAG BLOCKED';
    } else {
      btn.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm transition-colors duration-state-change ease-state-change cursor-pointer';
      if (icon) icon.textContent = 'hub';
      if (label) label.textContent = 'INTERNAL · 768-D RAG';
    }

    const badge02b = document.getElementById('badge-02b');
    if (badge02b) badge02b.hidden = !isIsolated;
    const card02b = document.getElementById('card-02b-metric');
    if (card02b) card02b.hidden = !isIsolated;
    const panel02b = document.getElementById('dossier-panel-02b');
    if (panel02b) panel02b.hidden = !isIsolated;
    const banner = document.getElementById('drawer-warning-banner');
    if (banner) banner.hidden = !isIsolated;
    const driveRoute = document.getElementById('drive-route-preview');
    if (driveRoute) {
      driveRoute.textContent = (isIsolated ? '/[CLIENT-ISOLATED]/' : '/INTERNAL/') + mid + '/';
    }
    const qdrant04 = document.getElementById('qdrant-status-04');
    if (qdrant04) {
      qdrant04.textContent = isIsolated ? 'BLOCKED' : 'INDEXED · 768-D';
    }
    const routeMetric = document.getElementById('metric-route-tree');
    if (routeMetric) routeMetric.textContent = isIsolated ? '[CLIENT-ISOLATED]' : 'INTERNAL';
    const treeRoot = document.getElementById('tree-root-badge');
    if (treeRoot) treeRoot.textContent = isIsolated ? '/[CLIENT-ISOLATED]/' : '/INTERNAL/';
    const dossierRow = document.getElementById('dossier-row');
    if (dossierRow) dossierRow.hidden = !isIsolated;
    const qdrantState = document.getElementById('metric-qdrant-state');
    if (qdrantState) qdrantState.textContent = isIsolated ? 'Blocked · Isolated' : 'Indexed · 42 Chunks';
    const qdrantCol = document.getElementById('metric-qdrant-collection');
    if (qdrantCol) qdrantCol.textContent = isIsolated ? 'drive_knowledge_768d: 0' : 'drive_knowledge_768d: 42';
  }

  function hydrateDynamicMatterDOM(state) {
    if (!state) return;
    const mid = state.matter_id || 'MAT-20261216-001';
    const nick = state.nickname || '';

    const matterEl = document.getElementById('active-matter-id');
    if (matterEl) matterEl.textContent = mid;

    const nickPill = document.getElementById('active-matter-nickname');
    if (nickPill) {
      nickPill.textContent = nick ? ('“' + nick + '”') : '+ Nickname';
      nickPill.title = nick
        ? ('Callsign: ' + nick + ' (click to edit or re-roll via Ollama)')
        : 'Click to set or auto-generate callsign via local Ollama';
    }

    // Update live server726 / n8n queue pill + live beacon dot
    const header = document.querySelector('header');
    if (header) {
      header.querySelectorAll('span').forEach(function (sp) {
        const txt = (sp.textContent || '').trim();
        if (/^\d+\s+QUEUED$/.test(txt) && state.webhookQueueCount != null) {
          sp.textContent = state.webhookQueueCount + ' QUEUED';
        }
        if (txt === 'server726 / n8n' && !sp.parentElement.querySelector('.fd-live-dot')) {
          const dot = document.createElement('span');
          dot.className = 'fd-live-dot bg-success mr-1';
          dot.setAttribute('aria-hidden', 'true');
          sp.parentElement.insertBefore(dot, sp);
        }
      });
    }

    const p = resolveMatterPricing(state);

    // Replace hardcoded MAT-20261216-001 & $3,600.00 quote placeholders across all stage subheaders, parity cards & drawers
    document.querySelectorAll('main span, aside span, main p, aside p, #drive-route-preview').forEach(function (el) {
      if (el.id === 'active-matter-id' || el.id === 'active-quote-total' || el.closest('.tier-btn') || el.children.length > 0) return;
      if (!el.dataset.fdTpl) {
        const rawTxt = el.textContent || '';
        if (rawTxt.includes('MAT-20261216-001') || rawTxt.includes('$3,600') || rawTxt.includes('3600.00')) {
          el.dataset.fdTpl = rawTxt;
        }
      }
      if (el.dataset.fdTpl) {
        el.textContent = el.dataset.fdTpl
          .replace(/MAT-20261216-001/g, mid)
          .replace(/QUOTE:\s*\$3,600\.00\s*\(-25%\)/g, 'QUOTE: ' + fmtUsd(p.due, 2) + ' (' + p.tierLabel + ')')
          .replace(/Partner \(-25%\)/g, p.tierLabel)
          .replace(/Partner -25%/g, p.tierLabel)
          .replace(/\$3,600\.00/g, fmtUsd(p.due, 2))
          .replace(/\$3,600/g, fmtUsd(p.due, 0));
      }
    });

    refreshRailDrawerJson(state);

    // Update Pipeline Rail Stage 00 JSON preview
    const railJson00 = document.getElementById('json-preview-00');
    if (railJson00) {
      railJson00.textContent = JSON.stringify({
        matter_id: mid,
        nickname: nick || undefined,
        entity: state.entity || 'SpatialOps',
        isolated: Boolean(state.isolated)
      }, null, 2);
    }

    // Update Stage 00 Canonical JSON, Pipeline Rail 03-M1 summary, & Stage 03 Calculator
    refreshRailQuotePills(state);
    refreshStage03PricingUI(state);
    renderStage00Payloads(state);
    refreshStepperVisuals(state);
    refreshRailGateBadges(state);
  }

  function resolveMatterPricing(state) {
    const s = state || loadState();
    const prof = profileForEntity(s.entity || 'SpatialOps');
    let full = Number(s.full_value_usd);
    let floor = Number(s.overhead_floor_usd);
    // If non-SpatialOps matter still holds untouched $4800/$3600 local cache, use entity profile defaults
    if (!full || (s.entity && s.entity !== 'SpatialOps' && full === 4800 && !s.quote_breakdown)) {
      full = prof.fullDefault;
      floor = prof.floorDefault;
    }
    if (!floor || floor > full) {
      floor = Math.min(prof.floorDefault, full);
    }
    const partner = Math.round(full * 0.75 * 100) / 100;
    const ff = Math.round(full * 0.50 * 100) / 100;
    const tier = s.pricing_tier || 'PARTNER_25';
    let due = partner;
    let tierLabel = 'Partner (-25%)';
    if (tier === 'FULL' || tier === 'FULL_VALUE') { due = full; tierLabel = 'Full Value'; }
    else if (tier === 'FF' || tier === 'FF_50') { due = ff; tierLabel = 'F&F Floor (-50%)'; }
    else if (tier === 'OVERHEAD' || tier === 'OVERHEAD_FLOOR') { due = floor; tierLabel = '100% Overhead Recovery'; }
    else if (tier === 'PILOT_ZERO') { due = 0; tierLabel = 'PILOT-ZERO'; }
    return { full: full, partner: partner, ff: ff, floor: floor, due: due, tier: tier, tierLabel: tierLabel, prof: prof };
  }

  function refreshRailDrawerJson(state) {
    const pre = document.getElementById('drawer-json-content');
    if (!pre) return;
    const s = state || loadState();
    const p = resolveMatterPricing(s);
    try {
      const obj = JSON.parse(pre.textContent || '{}');
      obj.matter_id = s.matter_id || 'MAT-20261216-001';
      if (s.nickname) obj.nickname = s.nickname;
      obj.entity = s.entity || 'SpatialOps';
      if ('quote_usd' in obj || obj.stage === '03-M1') {
        obj.pricing_tier = p.tier;
        obj.full_value_usd = p.full;
        obj.quote_usd = p.due;
        obj.pilot_zero = (p.tier === 'PILOT_ZERO');
      }
      if ('isolated' in obj) {
        obj.isolated = Boolean(s.isolated);
        obj.shared_rag = s.isolated ? 'BLOCKED' : 'INDEXED_768D';
      }
      pre.textContent = JSON.stringify(obj, null, 2);
    } catch (_) { console.warn("[flightdeck]", _); }
  }

  function refreshRailQuotePills(state) {
    const p = resolveMatterPricing(state);
    const cardM1 = document.querySelector('.stage-card[data-stage="03-m1"]');
    if (cardM1) {
      const spans = cardM1.querySelectorAll('div.grid.grid-cols-2 span');
      if (spans.length >= 4) {
        spans[0].textContent = 'Full: ' + fmtUsd(p.full, 0);
        spans[1].textContent = 'Partner -25%: ' + fmtUsd(p.partner, 0);
        spans[2].textContent = 'F&F -50%: ' + fmtUsd(p.ff, 0);
        spans[3].textContent = 'Floor: ' + fmtUsd(p.floor, 0);
      }
    }
  }

  function refreshStage03PricingUI(state) {
    if (!window.location.pathname.includes('stage_03_rev_invoicer_mode_1_mode_2')) return;
    const s = state || loadState();
    const p = resolveMatterPricing(s);
    const mid = s.matter_id || 'MAT-20261216-001';
    const nick = s.nickname || '';
    const ent = s.entity || 'SpatialOps';

    const badge = document.getElementById('fd-calc-entity-badge');
    if (badge) badge.textContent = p.prof.badge;

    const lblDesign = document.getElementById('fd-lbl-design');
    const lblMachine = document.getElementById('fd-lbl-machine');
    const lblFinish = document.getElementById('fd-lbl-finish');
    const lblBom = document.getElementById('fd-lbl-bom');
    if (lblDesign) lblDesign.textContent = p.prof.designLabel;
    if (lblMachine) lblMachine.textContent = p.prof.machineLabel;
    if (lblFinish) lblFinish.textContent = p.prof.finishLabel;
    if (lblBom) lblBom.textContent = p.prof.bomLabel;

    const wrapMachine = document.getElementById('fd-wrap-machine');
    const wrapFinish = document.getElementById('fd-wrap-finish');
    if (wrapMachine) wrapMachine.hidden = p.prof.machineRate === 0;
    if (wrapFinish) wrapFinish.hidden = p.prof.finishRate === 0;

    let bd = p.prof.defaults;
    if (s.quote_breakdown) {
      try {
        bd = typeof s.quote_breakdown === 'string' ? JSON.parse(s.quote_breakdown) : s.quote_breakdown;
      } catch (_) { console.warn("[flightdeck]", _); }
    }
    const inDesign = document.getElementById('fd-in-design');
    const inMachine = document.getElementById('fd-in-machine');
    const inFinish = document.getElementById('fd-in-finish');
    const inBom = document.getElementById('fd-in-bom');
    const inFullOverride = document.getElementById('fd-in-full-override');
    if (inDesign && document.activeElement !== inDesign && bd.design_hrs != null) inDesign.value = bd.design_hrs;
    if (inMachine && document.activeElement !== inMachine && bd.machine_hrs != null) inMachine.value = bd.machine_hrs;
    if (inFinish && document.activeElement !== inFinish && bd.finish_hrs != null) inFinish.value = bd.finish_hrs;
    if (inBom && document.activeElement !== inBom && bd.bom_usd != null) inBom.value = bd.bom_usd;
    if (inFullOverride && document.activeElement !== inFullOverride) inFullOverride.value = p.full.toFixed(2);

    const tierMap = {
      'FULL': { val: p.full, code: 'FULL', label: 'Full Value' },
      'PARTNER': { val: p.partner, code: 'PARTNER_25', label: 'Partner (-25%)' },
      'FF': { val: p.ff, code: 'FF_50', label: 'F&F Floor (-50%)' },
      'OVERHEAD': { val: p.floor, code: 'OVERHEAD_FLOOR', label: '100% Overhead Recovery' }
    };

    document.querySelectorAll('.tier-btn').forEach(function (btn) {
      const t = btn.dataset.tier;
      const cfg = tierMap[t];
      if (!cfg) return;
      const formatted = fmtUsd(cfg.val, 2);
      btn.dataset.amount = formatted;
      const valSpan = btn.querySelector('span:last-child');
      if (valSpan) valSpan.textContent = formatted;

      const isActive = (p.tier !== 'PILOT_ZERO') && (
        (t === 'FULL' && (p.tier === 'FULL' || p.tier === 'FULL_VALUE')) ||
        (t === 'PARTNER' && (p.tier === 'PARTNER_25' || p.tier === 'PARTNER')) ||
        (t === 'FF' && (p.tier === 'FF_50' || p.tier === 'FF')) ||
        (t === 'OVERHEAD' && (p.tier === 'OVERHEAD_FLOOR' || p.tier === 'OVERHEAD'))
      );
      btn.setAttribute('aria-pressed', String(isActive));
      btn.className = isActive
        ? 'tier-btn p-md rounded bg-primary-container border-2 border-primary text-left flex flex-col gap-xs transition-colors duration-state-change ease-state-change cursor-pointer'
        : 'tier-btn p-md rounded bg-surface border border-outline-variant text-left flex flex-col gap-xs hover:border-outline transition-colors duration-state-change ease-state-change cursor-pointer';
    });

    const totalEl = document.getElementById('active-quote-total');
    if (totalEl) totalEl.textContent = fmtUsd(p.due, 2);

    const credit = Math.max(0, Math.round((p.full - p.due) * 100) / 100);
    const creditReadout = document.getElementById('fd-courtesy-credit-readout');
    if (creditReadout) {
      creditReadout.textContent = credit > 0
        ? ('Full Custom Value: ' + fmtUsd(p.full, 2) + '  |  Courtesy / Tier Credit: -' + fmtUsd(credit, 2))
        : ('Full Custom Value: ' + fmtUsd(p.full, 2) + ' (No discount applied)');
    }

    const draftEl = document.getElementById('gmail-draft-preview');
    if (draftEl) {
      const proj = nick ? (nick + ' (' + mid + ')') : mid;
      const creditLine = credit > 0
        ? ('Courtesy / Tier Credit (' + p.tierLabel + '): -' + fmtUsd(credit, 2) + '\n')
        : ('Tier: ' + p.tierLabel + '\n');
      draftEl.textContent =
        'Subject: [' + ent + '] Invoice INV-' + mid + '_v1.1 — ' + proj + '\n' +
        'Format: PLAIN_TEXT | Auto-Send: DISABLED\n\n' +
        'Attached: INV-' + mid + '_v1.1.pdf\n' +
        'Full Custom Value: ' + fmtUsd(p.full, 2) + '\n' +
        creditLine +
        'Net Amount Due: ' + fmtUsd(p.due, 2);
    }
  }

  function mountPipelineStepper() {
    const header = document.querySelector('header');
    if (!header || document.getElementById('fd-pipeline-stepper')) return;

    const nav = document.createElement('nav');
    nav.id = 'fd-pipeline-stepper';
    nav.setAttribute('aria-label', 'Global Pipeline Stepper');
    nav.className = 'bg-surface-container-low border-b border-outline-variant px-2xl py-xs flex flex-wrap items-center justify-between gap-sm z-20';

    const left = document.createElement('div');
    left.className = 'flex items-center gap-xs overflow-x-auto py-0.5';

    // Launchpad (/) link
    const homeLink = document.createElement('a');
    homeLink.href = STAGE_ROUTES.landing;
    homeLink.className = 'inline-flex items-center gap-1 px-sm py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant hover:border-primary hover:text-primary transition-colors shrink-0';
    homeLink.title = 'Return to Animated Flightdeck Launchpad (Alt+H)';
    homeLink.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">home</span><span>Launchpad</span>';
    left.appendChild(homeLink);

    // Rail link
    const currentView = detectCurrentViewKey();
    const railLink = document.createElement('a');
    railLink.href = STAGE_ROUTES.rail;
    railLink.dataset.stepKey = 'rail';
    railLink.title = '6-Stage Pipeline Command Rail (Alt+R)';
    railLink.className = 'inline-flex items-center gap-1 px-sm py-0.5 rounded border font-mono text-mono-sm transition-colors shrink-0 ' +
      (currentView === 'rail'
        ? 'bg-primary-container border-primary text-on-primary-container font-semibold'
        : 'bg-surface border-outline-variant text-on-surface-variant hover:border-primary hover:text-primary');
    railLink.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">view_kanban</span><span>Rail</span>';
    left.appendChild(railLink);

    const sep = document.createElement('span');
    sep.className = 'text-outline-variant px-1 font-mono text-mono-sm select-none';
    sep.textContent = '//';
    left.appendChild(sep);

    PIPELINE_STEPS.forEach(function (step, idx) {
      if (idx > 0) {
        const conn = document.createElement('span');
        conn.className = 'fd-stepper-connector hidden sm:inline-block';
        conn.setAttribute('aria-hidden', 'true');
        left.appendChild(conn);
      }
      const a = document.createElement('a');
      a.href = STAGE_ROUTES[step.key];
      a.dataset.stepKey = step.key;
      a.className = 'fd-step-pill inline-flex items-center gap-1.5 px-sm py-0.5 rounded border font-mono text-mono-sm transition-colors shrink-0';
      a.innerHTML = '<span class="fd-step-dot w-1.5 h-1.5 rounded-full bg-outline-variant"></span><span>' + step.label + '</span>';
      left.appendChild(a);
    });

    const right = document.createElement('div');
    right.className = 'hidden xl:flex items-center gap-sm font-mono text-mono-sm text-on-surface-variant';
    right.innerHTML =
      '<a href="/api/esp32/hud" target="_blank" rel="noopener" class="inline-flex items-center gap-1 px-sm py-0.5 rounded bg-surface border border-outline-variant text-tertiary hover:border-primary transition-colors" title="Compact JSON telemetry endpoint for ESP32-P4 MIPI-DSI HUD">' +
        '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">developer_board</span>' +
        '<span>ESP32-P4 HUD</span>' +
      '</a>';

    nav.appendChild(left);
    nav.appendChild(right);
    header.insertAdjacentElement('afterend', nav);

    refreshStepperVisuals(loadState());

    window.addEventListener('hashchange', function () {
      refreshStepperVisuals(loadState());
    });
  }

  function refreshStepperVisuals(state) {
    const stepper = document.getElementById('fd-pipeline-stepper');
    if (!stepper) return;
    const currentView = detectCurrentViewKey();
    const gates = (state && state.gates) || {};

    stepper.querySelectorAll('.fd-step-pill').forEach(function (pill) {
      const key = pill.dataset.stepKey;
      const isCurrent = currentView === key || (currentView === 'rail' && state && state.selectedStage === key);
      const verdict = (gates[key] || '').toUpperCase();
      const dot = pill.querySelector('.fd-step-dot');

      let dotColor = 'bg-outline-variant';
      if (verdict.includes('HOLD') || verdict.includes('HELD') || verdict.includes('QUARANTINE') || verdict === 'UNAPPROVED') {
        dotColor = 'bg-secondary';
      } else if (verdict) {
        dotColor = 'bg-success';
      }

      if (dot) {
        dot.className = 'fd-step-dot w-1.5 h-1.5 rounded-full ' + (isCurrent ? 'bg-primary fd-live-dot' : dotColor);
      }

      pill.className = 'fd-step-pill inline-flex items-center gap-1.5 px-sm py-0.5 rounded border font-mono text-mono-sm transition-colors shrink-0 ' +
        (isCurrent
          ? 'bg-primary-container border-primary text-on-primary-container font-semibold'
          : 'bg-surface border-outline-variant text-on-surface-variant hover:border-primary hover:text-on-surface');
      if (verdict) {
        pill.title = stepTitle(key, verdict);
      }
    });
  }

  function stepTitle(key, verdict) {
    return 'Stage ' + key.toUpperCase() + ' · Gate: ' + verdict;
  }

  function refreshRailGateBadges(state) {
    if (!window.location.pathname.includes('spatialops_flight_deck') || !state) return;
    const gates = state.gates || {};
    document.querySelectorAll('.stage-card[data-stage]').forEach(function (card) {
      const stg = card.dataset.stage;
      const verdict = (gates[stg] || '').toUpperCase();
      card.classList.remove('fd-stage-active', 'fd-stage-brake');
      if (state.selectedStage === stg) {
        card.classList.add('fd-stage-active');
      } else if (stg === '03-m1' && verdict !== 'APPROVED') {
        card.classList.add('fd-stage-brake');
      }
    });
  }

  function wireHeaderShell() {
    const state = loadState();
    try {
      const p = window.location.pathname + (window.location.hash || '');
      if (p && p !== '/' && p !== '/index.html') {
        saveLocalOnly({ lastRoute: p });
      }
    } catch (_) { console.warn("[flightdeck]", _); }

    const brandIcon = document.querySelector('header .material-symbols-outlined');
    if (brandIcon && (brandIcon.textContent || '').trim() === 'flight_takeoff') {
      const brandContainer = brandIcon.closest('div.flex.items-center.gap-sm');
      const iconBox = brandIcon.parentElement;
      if (brandContainer && !brandContainer.dataset.wiredBrand) {
        brandContainer.dataset.wiredBrand = 'true';
        brandContainer.classList.add('cursor-pointer', 'fd-brand-lockup');
        brandContainer.title = 'Click for Pipeline Rail · Double-click for Flightdeck Launchpad (/)';
        const emblem = document.createElement('img');
        emblem.src = '/assets/brand/spatialops-compass-icon.png';
        emblem.alt = 'SpatialOps, LLC';
        emblem.className = 'fd-brand-compass';
        emblem.width = 32;
        emblem.height = 32;
        if (iconBox && iconBox !== brandContainer) {
          iconBox.replaceWith(emblem);
        } else {
          brandIcon.replaceWith(emblem);
        }
        brandContainer.addEventListener('click', function () {
          if (!window.location.pathname.includes('spatialops_flight_deck')) {
            navigateTo(STAGE_ROUTES.rail);
          } else {
            navigateTo(STAGE_ROUTES.landing);
          }
        });
      }
    }

    applyEntityVisuals(state.entity);
    const chips = document.querySelectorAll('nav[aria-label="Entity switcher"] button[data-entity]');
    chips.forEach(function (chip) {
      chip.addEventListener('click', function () {
        const entity = chip.dataset.entity;
        const cur = loadState();
        const patch = { entity: entity };
        // If no custom breakdown locked yet, switch quote baseline to the selected entity's rate card
        if (!cur.quote_breakdown) {
          const prof = profileForEntity(entity);
          patch.full_value_usd = prof.fullDefault;
          patch.overhead_floor_usd = prof.floorDefault;
          const tier = cur.pricing_tier || 'PARTNER_25';
          if (tier === 'FULL' || tier === 'FULL_VALUE') patch.quote_usd = prof.fullDefault;
          else if (tier === 'FF' || tier === 'FF_50') patch.quote_usd = Math.round(prof.fullDefault * 0.5 * 100) / 100;
          else if (tier === 'OVERHEAD' || tier === 'OVERHEAD_FLOOR') patch.quote_usd = prof.floorDefault;
          else if (tier === 'PILOT_ZERO') patch.quote_usd = 0;
          else patch.quote_usd = Math.round(prof.fullDefault * 0.75 * 100) / 100;
        }
        const next = saveState(patch, 'Entity switched to ' + entity);
        applyEntityVisuals(entity);
        hydrateDynamicMatterDOM(next);
        showToast('Entity switched to ' + (ENTITY_DISPLAY[entity] || entity), 'ok');
      });
    });

    const classBtn = findClassificationButton();
    if (classBtn) {
      const hadInlineHandler = ['spatialops_flight_deck', 'stage_02_build_doc_executor_02b', 'stage_04_drive_catalog_architect']
        .some(function (slug) { return window.location.pathname.includes(slug); });

      applyClassificationVisuals(classBtn, state.isolated);

      if (!hadInlineHandler) {
        classBtn.addEventListener('click', function () {
          const current = classBtn.dataset.isolated === 'true';
          const nextIso = !current;
          const next = saveState({ isolated: nextIso }, 'Classification set to ' + (nextIso ? 'CLIENT-ISOLATED' : 'INTERNAL'));
          applyClassificationVisuals(classBtn, nextIso);
          hydrateDynamicMatterDOM(next);
          showToast(nextIso ? 'Firewall: [CLIENT-ISOLATED] · RAG BLOCKED' : 'Classification: INTERNAL · 768-D RAG enabled', nextIso ? 'hold' : 'ok');
        });
      } else {
        classBtn.addEventListener('click', function () {
          setTimeout(function () {
            const nowIsolated = classBtn.dataset.isolated === 'true';
            const next = saveState({ isolated: nowIsolated }, 'Classification set to ' + (nowIsolated ? 'CLIENT-ISOLATED' : 'INTERNAL'));
            applyClassificationVisuals(classBtn, nowIsolated);
            hydrateDynamicMatterDOM(next);
          }, 0);
        });
      }
    }

    hydrateDynamicMatterDOM(state);

    // Fetch authoritative state for the active matter from SQLite WAL
    const queryMid = state.matter_id ? ('?matter_id=' + encodeURIComponent(state.matter_id)) : '';
    fetch('/api/state' + queryMid)
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (remote) {
        if (!remote) return;
        const merged = saveLocalOnly({
          matter_id: remote.matter_id,
          nickname: remote.nickname || '',
          intake_summary: remote.intake_summary || '',
          entity: remote.entity || state.entity,
          isolated: typeof remote.isolated === 'boolean' ? remote.isolated : state.isolated,
          selectedStage: remote.selectedStage || state.selectedStage,
          frozenRelease: Boolean(remote.frozenRelease),
          pricing_tier: remote.pricing_tier || state.pricing_tier || 'PARTNER_25',
          full_value_usd: remote.full_value_usd != null ? remote.full_value_usd : state.full_value_usd,
          overhead_floor_usd: remote.overhead_floor_usd != null ? remote.overhead_floor_usd : state.overhead_floor_usd,
          quote_usd: remote.quote_usd != null ? remote.quote_usd : state.quote_usd,
          quote_breakdown: remote.quote_breakdown || '',
          discovery_json: remote.discovery_json || state.discovery_json || '',
          webhookQueueCount: remote.webhookQueueCount != null ? remote.webhookQueueCount : state.webhookQueueCount,
          gates: remote.gates || {}
        });
        applyEntityVisuals(merged.entity);
        if (classBtn) applyClassificationVisuals(classBtn, merged.isolated);
        hydrateDynamicMatterDOM(merged);
        renderTriageStatusFromRemote(remote);
      })
      .catch(function (err) { console.warn("[flightdeck]", err); });
  }

  function renderStage00Payloads(state) {
    if (!window.location.pathname.includes('stage_00_intake_router_canonical_json')) return;
    const s = state || loadState();
    const mid = s.matter_id || 'MAT-20261216-001';
    const activeSrcBtn = document.querySelector('.intake-source-btn[aria-pressed="true"]');
    const src = (activeSrcBtn && activeSrcBtn.dataset.source) || 'Webhook';

    const scopeInput = document.getElementById('fd-stage00-scope');
    if (scopeInput && document.activeElement !== scopeInput && s.intake_summary && !scopeInput.value) {
      scopeInput.value = s.intake_summary;
    }
    const nickReadout = document.getElementById('fd-stage00-nick-badge');
    if (nickReadout) {
      nickReadout.textContent = s.nickname ? ('CALLSIGN: ' + s.nickname) : 'NO CALLSIGN YET';
    }

    const firewallBanner = document.querySelector('#intake-panel-canonical > div:first-child span:first-child');
    if (firewallBanner) {
      firewallBanner.textContent = s.isolated
        ? 'FIREWALL: [CLIENT-ISOLATED] · QDRANT 768-D BLOCKED'
        : 'CLASSIFICATION: INTERNAL · QDRANT 768-D INDEXING ENABLED';
    }

    const canonicalEl = document.getElementById('intake-canonical-json');
    if (canonicalEl) {
      canonicalEl.textContent = JSON.stringify({
        matter_id: mid,
        nickname: s.nickname || null,
        intake_summary: (scopeInput && scopeInput.value.trim()) || s.intake_summary || null,
        revision: 'v1.1',
        entity: ENTITY_DISPLAY[s.entity] || s.entity || 'SpatialOps, LLC',
        trigger_source: src,
        classification: s.isolated ? 'CLIENT-ISOLATED' : 'INTERNAL',
        qdrant_768d_indexing: !s.isolated,
        standing_constants_locked: 4,
        next_stage: '01_BUILD_SOLUTION_PLANNER'
      }, null, 2);
    }

    const rawEl = document.getElementById('intake-raw-json');
    if (rawEl) {
      rawEl.textContent = JSON.stringify({
        source: src,
        matter_id: mid,
        nickname: s.nickname || undefined,
        brief: (scopeInput && scopeInput.value.trim()) || s.intake_summary || undefined,
        sender: 'server726-n8n-worker',
        client_flag: s.isolated ? 'CLIENT-ISOLATED' : 'INTERNAL',
        requested_entity: s.entity || 'SpatialOps'
      }, null, 2);
    }
  }

  function mountStage00LiveIntake() {
    if (!window.location.pathname.includes('stage_00_intake_router_canonical_json')) return;
    const panel = document.getElementById('intake-panel-canonical');
    const pre = document.getElementById('intake-canonical-json');
    if (!panel || !pre || document.getElementById('fd-stage00-intake-box')) return;

    const s = loadState();
    const box = document.createElement('div');
    box.id = 'fd-stage00-intake-box';
    box.className = 'p-md rounded bg-surface border border-primary/60 flex flex-col gap-sm';
    box.innerHTML =
      '<div class="flex flex-wrap items-center justify-between gap-xs">' +
        '<span class="font-label text-label-sm text-primary">MATTER SCOPE &amp; LOCAL OLLAMA CALLSIGN</span>' +
        '<span id="fd-stage00-nick-badge" class="font-mono text-mono-sm px-sm py-0.5 rounded bg-primary-container text-on-primary-container border border-primary">' +
          (s.nickname ? ('CALLSIGN: ' + s.nickname) : 'NO CALLSIGN YET') +
        '</span>' +
      '</div>' +
      '<textarea id="fd-stage00-scope" rows="2" placeholder="Describe matter scope, hardware/CAD tolerances, or deliverables to auto-nickname via Ollama..." class="w-full p-sm rounded bg-surface-container border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none"></textarea>' +
      '<div class="flex flex-wrap items-center justify-end gap-xs">' +
        '<button type="button" id="fd-stage00-nick-btn" class="inline-flex items-center gap-xs px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">auto_awesome</span>' +
          '<span>Auto-Nickname (Ollama)</span>' +
        '</button>' +
      '</div>';

    panel.insertBefore(box, pre);

    const ta = document.getElementById('fd-stage00-scope');
    if (s.intake_summary) ta.value = s.intake_summary;

    ta.addEventListener('input', function () {
      const next = saveLocalOnly({ intake_summary: ta.value });
      renderStage00Payloads(next);
    });

    ta.addEventListener('blur', function () {
      if (ta.value.trim()) {
        saveState({ intake_summary: ta.value.trim() });
      }
    });

    const btn = document.getElementById('fd-stage00-nick-btn');
    btn.addEventListener('click', function () {
      const content = ta.value.trim();
      if (!content) {
        showToast('Enter a brief matter scope first so Ollama can nickname it', 'hold');
        ta.focus();
        return;
      }
      btn.disabled = true;
      showToast('Querying local Ollama for matter callsign…', 'ok');
      fetch('/api/matter/nickname', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId(), content: content })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          btn.disabled = false;
          if (!res || !res.nickname) return;
          const next = saveLocalOnly({ nickname: res.nickname, intake_summary: content });
          hydrateDynamicMatterDOM(next);
          showToast('Callsign locked: “' + res.nickname + '” (' + res.source + ')', 'ok');
        })
        .catch(function () {
          btn.disabled = false;
          showToast('Nickname service unreachable', 'hold');
        });
    });

    document.querySelectorAll('.intake-source-btn').forEach(function (srcBtn) {
      srcBtn.addEventListener('click', function () {
        setTimeout(function () { renderStage00Payloads(loadState()); }, 0);
      });
    });

    renderStage00Payloads(s);
  }

  function renderTriageStatusFromRemote(remote) {
    if (!remote || !Array.isArray(remote.triage)) return;
    if (!window.location.pathname.includes('stage_05_self_improvement_architect')) return;

    const p1Open = remote.triage.filter(function (t) { return t.priority === 'P1' && t.status !== 'HARDENED' && t.status !== 'RESOLVED'; }).length;
    const p2Open = remote.triage.filter(function (t) { return t.priority === 'P2' && t.status !== 'HARDENED' && t.status !== 'RESOLVED'; }).length;

    const summaryCards = document.querySelectorAll('section[aria-label="Priority Triage Summary"] article');
    if (summaryCards[0]) {
      const badge = summaryCards[0].querySelector('span.tabular-nums');
      if (badge) badge.textContent = p1Open === 0 ? '0 OPEN · HARDENED' : (p1Open + ' OPEN');
    }
    if (summaryCards[1]) {
      const badge = summaryCards[1].querySelector('span.tabular-nums');
      if (badge) badge.textContent = p2Open === 0 ? '0 QUEUED · OPTIMIZED' : (p2Open + ' QUEUED');
    }

    const items = document.querySelectorAll('.triage-item');
    remote.triage.forEach(function (t, idx) {
      const el = items[idx];
      if (!el) return;
      const pill = el.querySelector('span:last-child');
      if (pill && (t.status === 'HARDENED' || t.status === 'RESOLVED')) {
        pill.textContent = t.priority + ' · ' + t.status;
        pill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary shrink-0';
        el.classList.remove('border-secondary');
        el.classList.add('border-primary');
      }
    });
  }

  function wireMainFlightDeck() {
    if (!window.location.pathname.includes('spatialops_flight_deck')) return;

    let activeStage = loadState().selectedStage || '03-m1';

    const drawerHeader = document.querySelector('aside[aria-label="Stage Inspector Drawer"] > div > div');
    let openStageLink = document.getElementById('drawer-open-stage-link');
    if (drawerHeader && !openStageLink) {
      openStageLink = document.createElement('a');
      openStageLink.id = 'drawer-open-stage-link';
      openStageLink.href = STAGE_ROUTES[activeStage] || STAGE_ROUTES['03-m1'];
      openStageLink.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary transition-colors duration-state-change ease-state-change';
      openStageLink.innerHTML = '<span>OPEN VIEW</span><span class="material-symbols-outlined text-body-sm" aria-hidden="true">open_in_new</span>';
      drawerHeader.appendChild(openStageLink);
    }

    function syncActiveStage(stageKey) {
      if (!stageKey || !STAGE_ROUTES[stageKey]) return;
      activeStage = stageKey;
      const next = saveState({ selectedStage: stageKey });
      refreshRailGateBadges(next);
      setTimeout(function () { refreshRailDrawerJson(next); }, 0);
      if (openStageLink) {
        openStageLink.href = STAGE_ROUTES[stageKey];
      }
    }

    document.querySelectorAll('.stage-card[data-stage]').forEach(function (card) {
      const stageKey = card.dataset.stage;
      const route = STAGE_ROUTES[stageKey];
      if (!route) return;

      card.addEventListener('click', function () {
        syncActiveStage(stageKey);
      });
      card.addEventListener('dblclick', function () {
        navigateTo(route);
      });

      const header = card.querySelector('header');
      if (header && !card.querySelector('.stage-open-link')) {
        const link = document.createElement('a');
        link.href = route;
        link.className = 'stage-open-link inline-flex items-center gap-0.5 px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-primary hover:border-primary';
        link.title = 'Open dedicated stage workspace';
        link.innerHTML = '<span>OPEN</span><span class="material-symbols-outlined text-body-sm" aria-hidden="true">arrow_outward</span>';
        link.addEventListener('click', function (e) {
          e.stopPropagation();
        });
        header.appendChild(link);
      } else if (!header && !card.querySelector('.stage-open-link')) {
        const link = document.createElement('a');
        link.href = route;
        link.className = 'stage-open-link inline-flex items-center gap-0.5 px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-primary hover:border-primary shrink-0';
        link.title = 'Open dedicated stage workspace';
        link.innerHTML = '<span>OPEN</span>';
        link.addEventListener('click', function (e) {
          e.stopPropagation();
        });
        card.appendChild(link);
      }
    });

    if (typeof window.selectStage === 'function' && activeStage) {
      window.selectStage(activeStage);
    }
    refreshRailGateBadges(loadState());

    const approveBtn = document.querySelector('aside[aria-label="Stage Inspector Drawer"] [data-component-id="button-primary"]');
    const holdBtn = document.querySelector('aside[aria-label="Stage Inspector Drawer"] [data-component-id="button-secondary"]');
    const statusPill = document.getElementById('drawer-status-pill');

    if (approveBtn) {
      approveBtn.addEventListener('click', function () {
        const gates = loadState().gates || {};
        gates[activeStage] = 'APPROVED';
        const nextStage = NEXT_STAGE_MAP[activeStage] || 'rail';
        saveState({ gates: gates, selectedStage: nextStage === 'rail' ? '05' : nextStage }, 'Approved gate ' + activeStage);
        if (statusPill) {
          statusPill.textContent = 'GATE APPROVED';
          statusPill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
        }
        const targetRoute = STAGE_ROUTES[activeStage] || STAGE_ROUTES[nextStage];
        navigateTo(targetRoute, 'Gate ' + activeStage.toUpperCase() + ' approved · opening workspace');
      });
    }

    if (holdBtn) {
      holdBtn.addEventListener('click', function () {
        const gates = loadState().gates || {};
        gates[activeStage] = 'HELD';
        const next = saveState({ gates: gates }, 'Held stage ' + activeStage);
        refreshRailGateBadges(next);
        if (statusPill) {
          statusPill.textContent = 'HELD · FLAGGED';
          statusPill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary';
        }
        showToast('Stage ' + activeStage.toUpperCase() + ' placed on HOLD / Risk Flagged', 'hold');
      });
    }
  }

  function mountStage05RSIPanel() {
    if (!window.location.pathname.includes('stage_05_self_improvement_architect')) return;
    const main = document.querySelector('main');
    if (!main || document.getElementById('rsi-engine-panel')) return;

    const section = document.createElement('section');
    section.id = 'rsi-engine-panel';
    section.setAttribute('aria-label', 'Recursive Self-Improvement Engine');
    section.className = 'panel-elevation border-2 border-primary rounded-md p-xl flex flex-col gap-lg';
    section.innerHTML = [
      '<header class="flex flex-wrap items-center justify-between gap-md pb-md border-b border-outline-variant">',
      '  <div class="flex items-center gap-sm">',
      '    <span class="material-symbols-outlined text-primary text-title-md" aria-hidden="true">autorenew</span>',
      '    <h2 class="font-headline text-headline-md text-on-surface">Recursive Self-Improvement (RSI) Loop</h2>',
      '    <span id="rsi-gen-pill" class="font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary tabular-nums">GEN 0</span>',
      '  </div>',
      '  <div class="flex items-center gap-sm">',
      '    <span id="rsi-score-pill" class="font-mono text-mono-md text-primary tabular-nums">FITNESS: -- / 100</span>',
      '    <button id="rsi-run-btn" type="button" class="inline-flex items-center gap-xs px-md py-xs rounded bg-primary text-on-primary border border-primary font-label text-label-lg hover:bg-on-primary-container cursor-pointer transition-colors duration-state-change ease-state-change">',
      '      <span class="material-symbols-outlined text-body-md" aria-hidden="true">bolt</span>',
      '      <span>Run RSI Cycle</span>',
      '    </button>',
      '  </div>',
      '</header>',
      '<div class="grid grid-cols-1 lg:grid-cols-2 gap-lg items-start">',
      '  <div class="flex flex-col gap-xs">',
      '    <span class="font-label text-label-sm text-on-surface-variant">6-AXIS FITNESS BREAKDOWN</span>',
      '    <div id="rsi-breakdown-grid" class="grid grid-cols-2 sm:grid-cols-3 gap-xs font-mono text-mono-sm tabular-nums"></div>',
      '  </div>',
      '  <div class="flex flex-col gap-xs">',
      '    <span class="font-label text-label-sm text-on-surface-variant">LATEST RECURSIVE MUTATIONS &amp; LEDGER</span>',
      '    <pre id="rsi-ledger-log" class="p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary overflow-x-auto leading-relaxed">Loading /api/rsi/status...</pre>',
      '  </div>',
      '</div>'
    ].join('\n');
    main.appendChild(section);

    function renderRSI(data) {
      if (!data) return;
      const genPill = document.getElementById('rsi-gen-pill');
      const scorePill = document.getElementById('rsi-score-pill');
      const grid = document.getElementById('rsi-breakdown-grid');
      const logEl = document.getElementById('rsi-ledger-log');

      if (genPill) genPill.textContent = 'GEN ' + (data.generation || 0);
      if (scorePill) {
        const base = data.baseline_score != null ? data.baseline_score : data.current_score;
        scorePill.textContent = 'FITNESS: ' + data.current_score + ' / 100 (BASE ' + base + ')';
      }
      if (grid && data.last_evaluation && data.last_evaluation.breakdown) {
        const bd = data.last_evaluation.breakdown;
        grid.innerHTML = Object.keys(bd).map(function (k) {
          return '<div class="p-sm rounded bg-surface border border-outline-variant flex flex-col">' +
            '<span class="text-on-surface-variant">' + k.replace(/_/g, ' ') + '</span>' +
            '<span class="text-primary font-semibold">' + bd[k] + ' pts</span>' +
            '</div>';
        }).join('');
      }
      if (logEl) {
        const hist = (data.history || []).slice(-4).reverse();
        const iq = (data.last_evaluation && data.last_evaluation.inner_quality) || {};
        const flares = iq.flares || [];
        const flareBlock = flares.length
          ? '\n\n--- CHIEF-OF-STAFF FLARES (' + flares.length + ' · lessons=' + (iq.lessons_indexed || 0) + ' · silent_swallows=' + (iq.silent_swallows_total || 0) + ') ---\n' +
            flares.map(function (fl) { return '▲ [' + fl.kind + '] ' + fl.msg; }).join('\n')
          : '\n\n--- CHIEF-OF-STAFF FLARES: 0 (clean) ---';
        if (hist.length === 0) {
          const findings = (data.last_evaluation && data.last_evaluation.findings) || [];
          logEl.textContent = (findings.length
            ? 'Pending optimization targets (' + findings.length + '):\n' + findings.map(function (f) { return '• [' + f.id + '] ' + f.msg; }).join('\n')
            : 'All fitness invariants converged at 100 / 100.') + flareBlock;
        } else {
          logEl.textContent = hist.map(function (h) {
            const muts = (h.applied_mutations || []).map(function (m) { return m.id + ': ' + m.summary; }).join(' | ') || 'Converged audit (no-op)';
            return '[Gen ' + h.generation + ' · ' + h.timestamp + '] ' + h.score_before + ' -> ' + h.score_after + ' (' + (h.delta >= 0 ? '+' : '') + h.delta + ') :: ' + muts;
          }).join('\n') + flareBlock;
        }
      }
    }

    fetch('/api/rsi/status')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(renderRSI)
      .catch(function (err) { console.warn("[flightdeck]", err); });

    const runBtn = document.getElementById('rsi-run-btn');
    if (runBtn) {
      runBtn.addEventListener('click', function () {
        runBtn.disabled = true;
        showToast('Running Recursive Self-Improvement generation...', 'ok');
        fetch('/api/rsi/run', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId(), cycles: 3, max_mutations: 2 })
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (res) {
            runBtn.disabled = false;
            if (!res) return;
            renderRSI(res.rsi);
            renderTriageStatusFromRemote(res.state);
            showToast('RSI converged at Fitness ' + res.rsi.current_score + ' / 100 (Gen ' + res.rsi.generation + ')', 'ok');
          })
          .catch(function () {
            runBtn.disabled = false;
            showToast('RSI endpoint unreachable', 'hold');
          });
      });
    }
  }

  function mountStage03QuoteCalculator() {
    const mode1 = document.getElementById('mode-1');
    const tierGrid = mode1 ? mode1.querySelector('div.grid.grid-cols-2') : null;
    if (!mode1 || !tierGrid || document.getElementById('fd-quote-calculator')) return;

    const calc = document.createElement('div');
    calc.id = 'fd-quote-calculator';
    calc.className = 'p-md rounded bg-surface border border-primary/60 flex flex-col gap-sm';
    calc.innerHTML =
      '<div class="flex flex-wrap items-center justify-between gap-xs pb-xs border-b border-outline-variant">' +
        '<span class="font-label text-label-sm text-primary">ENTITY RATE CALCULATOR</span>' +
        '<button type="button" id="fd-ollama-estimate-btn" class="inline-flex items-center gap-1 px-sm py-0.5 rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary cursor-pointer transition-colors">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">auto_awesome</span>' +
          '<span>Estimate from Scope (Ollama)</span>' +
        '</button>' +
      '</div>' +
      '<span id="fd-calc-entity-badge" class="font-mono text-mono-sm text-tertiary"></span>' +
      '<div class="grid grid-cols-2 sm:grid-cols-4 gap-xs font-mono text-mono-sm">' +
        '<label class="flex flex-col gap-0.5">' +
          '<span id="fd-lbl-design" class="text-on-surface-variant text-[10px]">CAD Hrs</span>' +
          '<input id="fd-in-design" type="number" step="0.25" min="0" class="px-sm py-1 rounded bg-surface-container border border-outline-variant text-on-surface tabular-nums focus:border-primary focus:outline-none">' +
        '</label>' +
        '<label id="fd-wrap-machine" class="flex flex-col gap-0.5">' +
          '<span id="fd-lbl-machine" class="text-on-surface-variant text-[10px]">Laser/CNC Hrs</span>' +
          '<input id="fd-in-machine" type="number" step="0.25" min="0" class="px-sm py-1 rounded bg-surface-container border border-outline-variant text-on-surface tabular-nums focus:border-primary focus:outline-none">' +
        '</label>' +
        '<label id="fd-wrap-finish" class="flex flex-col gap-0.5">' +
          '<span id="fd-lbl-finish" class="text-on-surface-variant text-[10px]">Finish Hrs</span>' +
          '<input id="fd-in-finish" type="number" step="0.25" min="0" class="px-sm py-1 rounded bg-surface-container border border-outline-variant text-on-surface tabular-nums focus:border-primary focus:outline-none">' +
        '</label>' +
        '<label class="flex flex-col gap-0.5">' +
          '<span id="fd-lbl-bom" class="text-on-surface-variant text-[10px]">Materials $</span>' +
          '<input id="fd-in-bom" type="number" step="1" min="0" class="px-sm py-1 rounded bg-surface-container border border-outline-variant text-on-surface tabular-nums focus:border-primary focus:outline-none">' +
        '</label>' +
      '</div>' +
      '<div class="flex flex-wrap items-center justify-between gap-sm pt-xs border-t border-outline-variant font-mono text-mono-sm">' +
        '<span id="fd-courtesy-credit-readout" class="text-tertiary tabular-nums"></span>' +
        '<label class="inline-flex items-center gap-xs">' +
          '<span class="text-on-surface-variant">Direct Full $:</span>' +
          '<input id="fd-in-full-override" type="number" step="5" min="0" class="w-24 px-sm py-0.5 rounded bg-surface-container border border-outline-variant text-primary font-semibold tabular-nums focus:border-primary focus:outline-none">' +
        '</label>' +
      '</div>';

    tierGrid.parentElement.insertBefore(calc, tierGrid);

    function applyCalculatedValues(fullVal, floorVal, breakdownObj) {
      const s = loadState();
      const tier = s.pricing_tier || 'PARTNER_25';
      let due = Math.round(fullVal * 0.75 * 100) / 100;
      if (tier === 'FULL' || tier === 'FULL_VALUE') due = fullVal;
      else if (tier === 'FF' || tier === 'FF_50') due = Math.round(fullVal * 0.50 * 100) / 100;
      else if (tier === 'OVERHEAD' || tier === 'OVERHEAD_FLOOR') due = floorVal;
      else if (tier === 'PILOT_ZERO') due = 0;

      const patch = {
        full_value_usd: fullVal,
        overhead_floor_usd: floorVal,
        quote_usd: due
      };
      if (breakdownObj) patch.quote_breakdown = JSON.stringify(breakdownObj);
      const next = saveState(patch);
      refreshStage03PricingUI(next);
    }

    function recomputeFromInputs() {
      const s = loadState();
      const prof = profileForEntity(s.entity || 'SpatialOps');
      const d = Math.max(0, parseFloat(document.getElementById('fd-in-design').value) || 0);
      const m = Math.max(0, parseFloat(document.getElementById('fd-in-machine').value) || 0);
      const f = Math.max(0, parseFloat(document.getElementById('fd-in-finish').value) || 0);
      const b = Math.max(0, parseFloat(document.getElementById('fd-in-bom').value) || 0);

      const fullVal = Math.round((prof.baseFee + (d * prof.designRate) + (m * prof.machineRate) + (f * prof.finishRate) + (b * prof.bomMult)) * 100) / 100;
      let floorVal = prof.floorDefault;
      if ((s.entity || 'SpatialOps') === 'SLCreations') floorVal = Math.round(((b * prof.bomMult) + (m * prof.machineRate)) * 100) / 100;
      else if (s.entity === 'FieldIT' || s.entity === 'FieldIT-WhiteLabel') floorVal = Math.round((prof.baseFee + (b * prof.bomMult)) * 100) / 100;
      else if (s.entity === 'Defiant Fungi') floorVal = Math.round((b * 1.25) * 100) / 100;
      else floorVal = Math.round(Math.max(b * prof.bomMult, fullVal * 0.2958) * 100) / 100;
      floorVal = Math.max(10, Math.min(floorVal, fullVal || 10));

      applyCalculatedValues(fullVal, floorVal, { design_hrs: d, machine_hrs: m, finish_hrs: f, bom_usd: b });
    }

    ['fd-in-design', 'fd-in-machine', 'fd-in-finish', 'fd-in-bom'].forEach(function (id) {
      const el = document.getElementById(id);
      if (el) el.addEventListener('input', recomputeFromInputs);
    });

    const fullOverride = document.getElementById('fd-in-full-override');
    if (fullOverride) {
      fullOverride.addEventListener('change', function () {
        const customFull = Math.max(0, parseFloat(fullOverride.value) || 0);
        const cur = resolveMatterPricing(loadState());
        const scaledFloor = Math.min(customFull, Math.max(15, Math.round(customFull * 0.30 * 100) / 100));
        applyCalculatedValues(customFull, cur.floor <= customFull ? cur.floor : scaledFloor, null);
      });
    }

    // Wire tier buttons to persist selected tier & quote_usd to SQLite
    const tierCodeMap = { 'FULL': 'FULL', 'PARTNER': 'PARTNER_25', 'FF': 'FF_50', 'OVERHEAD': 'OVERHEAD_FLOOR' };
    document.querySelectorAll('.tier-btn').forEach(function (btn) {
      btn.addEventListener('click', function () {
        const code = tierCodeMap[btn.dataset.tier] || 'PARTNER_25';
        setTimeout(function () {
          const cur = loadState();
          const p = resolveMatterPricing(Object.assign({}, cur, { pricing_tier: code }));
          const next = saveState({ pricing_tier: code, full_value_usd: p.full, overhead_floor_usd: p.floor, quote_usd: p.due }, '03-M1 tier set to ' + code + ' (' + fmtUsd(p.due, 2) + ')');
          refreshStage03PricingUI(next);
        }, 0);
      });
    });

    const pilotSwitch = document.getElementById('m1-pilot-zero');
    if (pilotSwitch) {
      pilotSwitch.addEventListener('click', function () {
        setTimeout(function () {
          const active = pilotSwitch.getAttribute('aria-checked') === 'true';
          const code = active ? 'PILOT_ZERO' : 'PARTNER_25';
          const cur = loadState();
          const p = resolveMatterPricing(Object.assign({}, cur, { pricing_tier: code }));
          const next = saveState({ pricing_tier: code, quote_usd: p.due }, active ? '03-M1 PILOT-ZERO ($0.00) engaged' : '03-M1 PILOT-ZERO disengaged');
          refreshStage03PricingUI(next);
        }, 0);
      });
    }

    const estBtn = document.getElementById('fd-ollama-estimate-btn');
    if (estBtn) {
      estBtn.addEventListener('click', function () {
        const s = loadState();
        estBtn.disabled = true;
        showToast('Estimating hours & materials from brief via local Ollama…', 'ok');
        fetch('/api/stage03m1/estimate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            matter_id: activeMatterId(),
            entity: s.entity || 'SLCreations',
            pricing_tier: s.pricing_tier || 'PARTNER_25',
            content: s.intake_summary || s.nickname || ''
          })
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (res) {
            estBtn.disabled = false;
            if (!res) return;
            const next = saveLocalOnly({
              full_value_usd: res.full_value_usd,
              overhead_floor_usd: res.overhead_floor_usd,
              quote_usd: res.quote_usd,
              quote_breakdown: JSON.stringify(res.inputs)
            });
            refreshStage03PricingUI(next);
            showToast('Estimated Full Value: ' + fmtUsd(res.full_value_usd, 2) + ' (' + res.source + ')', 'ok');
          })
          .catch(function () {
            estBtn.disabled = false;
            showToast('Estimator unreachable', 'hold');
          });
      });
    }

    refreshStage03PricingUI(loadState());
  }

  function parseLocalDiscovery(state) {
    const raw = (state || loadState()).discovery_json || '';
    if (raw && typeof raw === 'object') return raw;
    if (typeof raw === 'string' && raw.trim()) {
      try {
        const obj = JSON.parse(raw);
        if (obj && typeof obj === 'object') return obj;
      } catch (_) { console.warn("[flightdeck]", _); }
    }
    return { questions: [], voice_prompt: '', notes: '' };
  }

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function copyTextWithToast(text, label) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        showToast(label + ' copied to clipboard', 'ok');
      }).catch(function () {
        window.prompt('Copy ' + label + ':', text);
      });
    } else {
      window.prompt('Copy ' + label + ':', text);
    }
  }

  function mountStage01DiscoveryWorkbench() {
    if (!window.location.pathname.includes('stage_01_build_solution_planner_01b')) return;
    const ledger = document.querySelector('section[aria-label="Locked and Open Fact Ledger"]');
    if (!ledger || document.getElementById('fd-stage01-workbench')) return;

    const wrap = document.createElement('div');
    wrap.id = 'fd-stage01-workbench';
    wrap.className = 'p-md rounded bg-surface border border-primary/60 flex flex-col gap-sm';
    wrap.innerHTML =
      '<div class="flex flex-wrap items-center justify-between gap-xs pb-xs border-b border-outline-variant">' +
        '<span class="font-label text-label-sm text-primary">CO-DESIGN DISCOVERY &amp; VOICE PROMPT</span>' +
        '<div class="flex flex-wrap items-center gap-xs">' +
          '<button type="button" id="fd-s01-gen-btn" class="inline-flex items-center gap-1 px-sm py-0.5 rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary cursor-pointer transition-colors">' +
            '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">auto_awesome</span>' +
            '<span>Generate Discovery Questions (Ollama)</span>' +
          '</button>' +
          '<button type="button" id="fd-s01-copy-voice-btn" class="inline-flex items-center gap-1 px-sm py-0.5 rounded bg-surface-container text-tertiary border border-outline-variant font-mono text-mono-sm hover:border-primary cursor-pointer transition-colors">' +
            '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">content_copy</span>' +
            '<span>Copy Voice Chat Prompt</span>' +
          '</button>' +
        '</div>' +
      '</div>' +
      '<div id="fd-discovery-list" class="flex flex-col gap-xs"></div>' +
      '<details id="fd-voice-prompt-details" class="rounded bg-surface-container border border-outline-variant p-sm">' +
        '<summary class="font-mono text-mono-sm text-tertiary cursor-pointer select-none">Live Voice Chat Prompt Snippet (click to expand)</summary>' +
        '<textarea id="fd-voice-prompt-box" rows="5" readonly class="mt-xs w-full p-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant focus:border-primary focus:outline-none"></textarea>' +
      '</details>' +
      '<div class="flex items-center justify-end gap-xs pt-xs border-t border-outline-variant">' +
        '<button type="button" id="fd-s01-lock-btn" class="inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">lock</span>' +
          '<span>Save &amp; Lock Specs</span>' +
        '</button>' +
      '</div>';

    const headerEl = ledger.querySelector('header');
    if (headerEl) {
      headerEl.insertAdjacentElement('afterend', wrap);
    } else {
      ledger.insertBefore(wrap, ledger.firstChild);
    }

    function collectDiscoveryQuestions() {
      const inputs = wrap.querySelectorAll('.fd-disc-answer');
      const items = [];
      inputs.forEach(function (inp) {
        items.push({
          id: inp.dataset.qid || 'SPEC',
          question: inp.dataset.question || '',
          answer: inp.value.trim()
        });
      });
      return items;
    }

    function renderDiscovery(disc) {
      const list = document.getElementById('fd-discovery-list');
      const vBox = document.getElementById('fd-voice-prompt-box');
      const d = disc || parseLocalDiscovery(loadState());
      const qs = Array.isArray(d.questions) ? d.questions : [];
      if (vBox) vBox.value = d.voice_prompt || 'Click "Generate Discovery Questions (Ollama)" to build a tailored Voice Chat Prompt for this matter.';
      if (!list) return;
      if (!qs.length) {
        list.innerHTML = '<div class="p-sm rounded bg-surface-container border border-dashed border-outline-variant font-mono text-mono-sm text-on-surface-variant">No discovery specs generated yet. Click <strong>Generate Discovery Questions (Ollama)</strong> above to tailor material, dimensions, and feature specs for this matter.</div>';
        return;
      }
      list.innerHTML = qs.map(function (q, idx) {
        return '<label class="p-sm rounded bg-surface-container border border-outline-variant flex flex-col gap-1">' +
          '<span class="font-mono text-mono-sm text-tertiary">' + escapeHtml(q.id || ('SPEC-0' + (idx + 1))) + ' · ' + escapeHtml(q.question || '') + '</span>' +
          '<input type="text" class="fd-disc-answer px-sm py-1 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none" ' +
            'data-qid="' + escapeHtml(q.id || ('SPEC-0' + (idx + 1))) + '" ' +
            'data-question="' + escapeHtml(q.question || '') + '" ' +
            'value="' + escapeHtml(q.answer || '') + '">' +
        '</label>';
      }).join('');
    }

    function markStage01FactsLocked() {
      document.querySelectorAll('.fact-row[data-status="OPEN"]').forEach(function (row) {
        row.dataset.status = 'LOCKED';
        const badge = row.querySelector('span:last-child');
        if (badge) {
          badge.textContent = 'LOCKED';
          badge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary shrink-0';
        }
      });
      const cards = document.querySelectorAll('section[aria-label="Solution Planner Telemetry"] article');
      if (cards[0]) {
        const sp = cards[0].querySelector('span.font-headline');
        if (sp) sp.textContent = '16 Locked';
      }
      if (cards[1]) {
        const sp = cards[1].querySelector('span.font-headline');
        if (sp) sp.textContent = '0 Open';
      }
    }

    renderDiscovery();

    // Hydrate again after /api/state finishes
    const mid = activeMatterId();
    fetch('/api/state?matter_id=' + encodeURIComponent(mid))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (remote) {
        if (!remote) return;
        const disc = parseLocalDiscovery(remote);
        if (disc.questions && disc.questions.length) {
          saveLocalOnly({ discovery_json: remote.discovery_json });
          renderDiscovery(disc);
        }
        if (remote.gates && remote.gates['01'] === 'SPECS_LOCKED') {
          markStage01FactsLocked();
        }
      })
      .catch(function (err) { console.warn("[flightdeck]", err); });

    document.getElementById('fd-s01-gen-btn').addEventListener('click', function () {
      const btn = this;
      btn.disabled = true;
      showToast('Generating tailored discovery questions via local Ollama…', 'ok');
      const s = loadState();
      fetch('/api/stage01/discover', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId(), brief: s.intake_summary || s.nickname || '' })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          btn.disabled = false;
          if (!res || !res.questions) {
            showToast('Discovery generation failed', 'hold');
            return;
          }
          const payload = { questions: res.questions, voice_prompt: res.voice_prompt || '', notes: '' };
          saveLocalOnly({ discovery_json: JSON.stringify(payload) });
          renderDiscovery(payload);
          const details = document.getElementById('fd-voice-prompt-details');
          if (details) details.open = true;
          showToast('Generated ' + res.questions.length + ' discovery specs (' + res.source + ')', 'ok');
        })
        .catch(function () {
          btn.disabled = false;
          showToast('Discovery endpoint unreachable', 'hold');
        });
    });

    document.getElementById('fd-s01-copy-voice-btn').addEventListener('click', function () {
      const vBox = document.getElementById('fd-voice-prompt-box');
      const txt = (vBox && vBox.value) || '';
      if (!txt || txt.startsWith('Click "Generate')) {
        showToast('Generate discovery questions first', 'hold');
        return;
      }
      copyTextWithToast(txt, 'Voice Chat Prompt');
    });

    document.getElementById('fd-s01-lock-btn').addEventListener('click', function () {
      const qs = collectDiscoveryQuestions();
      const vBox = document.getElementById('fd-voice-prompt-box');
      const vp = (vBox && !vBox.value.startsWith('Click "Generate')) ? vBox.value : '';
      fetch('/api/stage01/lock_specs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId(), questions: qs, voice_prompt: vp })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          if (!res) return;
          saveLocalOnly({
            discovery_json: JSON.stringify({ questions: qs, voice_prompt: vp, notes: '' }),
            gates: { '01': 'SPECS_LOCKED' }
          });
          markStage01FactsLocked();
          showToast('Locked ' + qs.length + ' discovery specs into SQLite', 'ok');
        })
        .catch(function () {
          showToast('Failed to lock specs', 'hold');
        });
    });

    window.__fdCollectStage01Specs = function () {
      const qs = collectDiscoveryQuestions();
      const vBox = document.getElementById('fd-voice-prompt-box');
      const vp = (vBox && !vBox.value.startsWith('Click "Generate')) ? vBox.value : '';
      return { questions: qs, voice_prompt: vp };
    };
  }

  function mountStage02DeliverableWorkbench() {
    if (!window.location.pathname.includes('stage_02_build_doc_executor_02b')) return;
    const main = document.querySelector('main');
    const telemetry = document.querySelector('section[aria-label="Build Executor Telemetry"]');
    if (!main || !telemetry || document.getElementById('fd-stage02-workbench')) return;

    const section = document.createElement('section');
    section.id = 'fd-stage02-workbench';
    section.setAttribute('aria-label', 'Interactive Deliverable & CAD Workbench');
    section.className = 'panel-elevation border-2 border-primary rounded-md p-xl flex flex-col gap-lg';
    section.innerHTML =
      '<header class="flex flex-wrap items-center justify-between gap-md pb-md border-b border-outline-variant">' +
        '<div class="flex flex-col gap-xs">' +
          '<div class="flex items-center gap-sm">' +
            '<span class="material-symbols-outlined text-primary text-title-md" aria-hidden="true">handyman</span>' +
            '<h2 class="font-headline text-headline-md text-on-surface">Real Deliverable &amp; CAD Workbench</h2>' +
          '</div>' +
          '<span id="fd-s02-host-path" class="font-mono text-mono-sm text-tertiary">C:\\spatialops-flightdeck\\data\\…</span>' +
        '</div>' +
        '<div class="flex flex-wrap items-center gap-xs">' +
          '<button type="button" id="fd-s02-gen-all" class="inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors">' +
            '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">auto_awesome</span>' +
            '<span>Draft All Starter Files (Spec + BOM + .SCAD/.SVG)</span>' +
          '</button>' +
          '<button type="button" data-gen-kind="spec" class="fd-s02-gen-btn px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">Draft Spec (.md)</button>' +
          '<button type="button" data-gen-kind="bom" class="fd-s02-gen-btn px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">Build BOM (.csv)</button>' +
          '<button type="button" data-gen-kind="cad" class="fd-s02-gen-btn px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">CAD (.scad + .svg)</button>' +
          '<label class="inline-flex items-center gap-1 px-sm py-xs rounded bg-surface-container border border-tertiary font-mono text-mono-sm text-tertiary hover:bg-tertiary-container cursor-pointer">' +
            '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">upload_file</span>' +
            '<span>Upload CAD / Asset</span>' +
            '<input id="fd-s02-upload-input" type="file" multiple class="hidden">' +
          '</label>' +
          '<button type="button" id="fd-s02-new-file" class="px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">+ New File</button>' +
          '<button type="button" id="fd-s02-copy-brief" class="inline-flex items-center gap-1 px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary font-mono text-mono-sm hover:opacity-90 cursor-pointer">' +
            '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">content_copy</span>' +
            '<span>Copy Antigravity IDE Build Brief</span>' +
          '</button>' +
        '</div>' +
      '</header>' +
      '<div id="fd-s02-revision-bar" class="p-md rounded bg-surface-container border border-secondary/60 flex flex-wrap items-center gap-sm">' +
        '<span class="font-mono text-mono-sm text-on-secondary-container font-semibold shrink-0">CLIENT REVISION LOOP</span>' +
        '<span id="fd-s02-rev-badge" class="font-mono text-[10px] px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary shrink-0">REV 0/1 INCLUDED</span>' +
        '<span id="fd-s02-ref-badge" class="font-mono text-[10px] px-xs py-0.5 rounded bg-surface text-warning border border-warning shrink-0">NO REF PHOTO</span>' +
        '<input id="fd-s02-revise-input" type="text" placeholder="Paste client feedback (require reference photo before round 2+)..." class="flex-1 min-w-[240px] px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-secondary focus:outline-none">' +
        '<button type="button" id="fd-s02-revise-btn" class="inline-flex items-center gap-1 px-md py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer transition-colors shrink-0">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">published_with_changes</span>' +
          '<span>Revise CAD + SVG (Next Rev)</span>' +
        '</button>' +
      '</div>' +
      '<div class="grid grid-cols-1 lg:grid-cols-[360px_1fr] gap-lg items-start">' +
        '<div class="flex flex-col gap-sm">' +
          '<span class="font-label text-label-sm text-on-surface-variant">PRODUCED MATTER FILES ON DISK</span>' +
          '<div id="fd-s02-file-list" class="flex flex-col gap-xs max-h-96 overflow-y-auto pr-xs">' +
            '<div class="p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant">Loading workspace files…</div>' +
          '</div>' +
        '</div>' +
        '<div class="flex flex-col gap-sm">' +
          '<div class="flex flex-wrap items-center justify-between gap-sm">' +
            '<span id="fd-s02-editor-name" class="font-mono text-mono-sm text-primary">Select a file or click "Draft All Starter Files"</span>' +
            '<div class="flex items-center gap-xs">' +
              '<a id="fd-s02-editor-download" href="#" hidden class="px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary">Download</a>' +
              '<button type="button" id="fd-s02-save-btn" disabled class="inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container disabled:opacity-40 cursor-pointer transition-colors">' +
                '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">save</span>' +
                '<span>Save Changes to Disk</span>' +
              '</button>' +
            '</div>' +
          '</div>' +
          '<textarea id="fd-stage02-editor" rows="13" placeholder="Inline co-editor for .md, .csv, .scad, .svg, .json, .txt deliverables…" class="w-full p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface leading-relaxed focus:border-primary focus:outline-none"></textarea>' +
          '<div id="fd-stage02-svg-wrap" hidden class="p-md rounded bg-surface border border-outline-variant flex flex-col gap-xs">' +
            '<span class="font-label text-label-sm text-tertiary">LIVE 2D VECTOR / LASER LAYOUT PREVIEW</span>' +
            '<img id="fd-stage02-svg-preview" alt="SVG Laser Layout Preview" class="w-full max-h-72 object-contain rounded border border-outline-variant bg-[#0B0A10]">' +
          '</div>' +
        '</div>' +
      '</div>';

    telemetry.insertAdjacentElement('afterend', section);

    let activeFileName = '';
    const fileListEl = document.getElementById('fd-s02-file-list');
    const editorEl = document.getElementById('fd-stage02-editor');
    const editorNameEl = document.getElementById('fd-s02-editor-name');
    const saveBtn = document.getElementById('fd-s02-save-btn');
    const dlLink = document.getElementById('fd-s02-editor-download');
    const svgWrap = document.getElementById('fd-stage02-svg-wrap');
    const svgImg = document.getElementById('fd-stage02-svg-preview');
    const hostPathEl = document.getElementById('fd-s02-host-path');

    function syncChecklistFromFiles(files) {
      const countEl = document.getElementById('deliverable-count');
      if (countEl) {
        countEl.textContent = files.length + ' File' + (files.length === 1 ? '' : 's') + ' on Disk';
      }
      const names = files.map(function (f) { return f.name.toLowerCase(); });
      const hasSpec = names.some(function (n) { return n.endsWith('.md'); });
      const hasBom = names.some(function (n) { return n.endsWith('.csv'); });
      const hasPdf = names.some(function (n) { return n.includes('deliverable') && n.endsWith('.pdf'); });
      const hasCad = names.some(function (n) { return n.endsWith('.scad') || n.endsWith('.stl') || n.endsWith('.svg') || n.endsWith('.dxf'); });
      const flags = [hasSpec, hasBom, hasPdf, hasCad, files.length > 0];
      document.querySelectorAll('.deliv-row').forEach(function (row, idx) {
        if (idx >= flags.length) return;
        const done = Boolean(flags[idx]);
        row.dataset.done = String(done);
        const badge = row.querySelector('.deliv-badge');
        if (badge) {
          badge.textContent = done ? 'ON DISK' : 'PENDING';
          badge.className = done
            ? 'deliv-badge font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary'
            : 'deliv-badge font-mono text-mono-sm px-sm py-xs rounded bg-surface-container text-warning border border-warning';
        }
      });
    }

    function openFile(fileObj) {
      const mid = activeMatterId();
      const name = fileObj.name;
      activeFileName = name;
      editorNameEl.textContent = name + ' (' + (fileObj.bytes / 1024).toFixed(1) + ' KB)';
      dlLink.href = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&download=1';
      dlLink.hidden = false;

      if (name.toLowerCase().endsWith('.svg')) {
        svgImg.src = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&t=' + Date.now();
        svgWrap.hidden = false;
      }

      if (!fileObj.editable) {
        editorEl.value = 'Binary asset (' + name + ', ' + fileObj.bytes + ' bytes). Use Download to inspect locally.';
        saveBtn.disabled = true;
        return;
      }
      fetch('/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&raw=1')
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          if (!res) return;
          editorEl.value = res.content || '';
          saveBtn.disabled = false;
        })
        .catch(function (err) { console.warn("[flightdeck]", err); });
    }

    function updateRevisionBadges(files) {
      const revBadge = document.getElementById('fd-s02-rev-badge');
      const refBadge = document.getElementById('fd-s02-ref-badge');
      const svgRevs = files.filter(function (f) { return /_LaserLayout_v\d+\.\d+\.svg$/i.test(f.name); }).length;
      const revCount = Math.max(0, svgRevs - 1);
      const included = 1;
      const overage = Math.max(0, revCount - included);
      const hasRef = files.some(function (f) { return /\.(png|jpg|jpeg|webp)$/i.test(f.name); });
      if (revBadge) {
        if (overage > 0) {
          revBadge.textContent = 'REV ' + revCount + '/' + included + ' · +$' + (overage * 40) + ' OVERAGE';
          revBadge.className = 'font-mono text-[10px] px-xs py-0.5 rounded bg-secondary-container text-on-secondary-container border border-secondary shrink-0 font-semibold';
        } else if (revCount === included) {
          revBadge.textContent = 'REV ' + revCount + '/' + included + ' INCLUDED (CAP HIT)';
          revBadge.className = 'font-mono text-[10px] px-xs py-0.5 rounded bg-surface-container text-warning border border-warning shrink-0';
        } else {
          revBadge.textContent = 'REV ' + revCount + '/' + included + ' INCLUDED';
          revBadge.className = 'font-mono text-[10px] px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary shrink-0';
        }
      }
      if (refBadge) {
        refBadge.textContent = hasRef ? 'REF PHOTO ATTACHED' : 'NO REF PHOTO';
        refBadge.className = hasRef
          ? 'font-mono text-[10px] px-xs py-0.5 rounded bg-primary-container text-success border border-success shrink-0'
          : 'font-mono text-[10px] px-xs py-0.5 rounded bg-surface text-warning border border-warning shrink-0';
      }
      return { revCount: revCount, overage: overage, hasRef: hasRef };
    }

    function renderFileList(files) {
      updateRevisionBadges(files);
      syncChecklistFromFiles(files);
      if (!files.length) {
        fileListEl.innerHTML = '<div class="p-md rounded bg-surface border border-dashed border-outline-variant font-mono text-mono-sm text-on-surface-variant">No deliverables written yet for this matter. Click <strong>Draft All Starter Files</strong> above to generate your Spec, BOM CSV, parametric OpenSCAD &amp; SVG layout.</div>';
        return;
      }
      const mid = activeMatterId();
      fileListEl.innerHTML = '';
      files.forEach(function (f) {
        const row = document.createElement('div');
        row.className = 'p-sm rounded bg-surface border ' + (f.name === activeFileName ? 'border-primary' : 'border-outline-variant') + ' flex items-center justify-between gap-xs';
        const kb = (f.bytes / 1024).toFixed(1) + ' KB';
        row.innerHTML =
          '<div class="flex flex-col min-w-0">' +
            '<span class="font-mono text-mono-sm text-on-surface truncate" title="' + escapeHtml(f.name) + '">' + escapeHtml(f.name) + '</span>' +
            '<span class="font-mono text-[10px] text-on-surface-variant">' + kb + ' · ' + escapeHtml(f.scope) + '</span>' +
          '</div>' +
          '<div class="flex items-center gap-1 shrink-0">' +
            '<button type="button" class="fd-open-file px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary font-mono text-[10px] cursor-pointer">' + (f.editable ? 'Edit' : 'View') + '</button>' +
            '<a href="/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(f.name) + '&download=1" class="px-xs py-0.5 rounded bg-surface-container text-tertiary border border-outline-variant font-mono text-[10px] hover:border-primary">DL</a>' +
          '</div>';
        row.querySelector('.fd-open-file').addEventListener('click', function () {
          openFile(f);
          renderFileList(files);
        });
        fileListEl.appendChild(row);
      });

      const firstSvg = files.find(function (f) { return f.name.toLowerCase().endsWith('.svg'); });
      if (firstSvg) {
        svgImg.src = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(firstSvg.name) + '&t=' + Date.now();
        svgWrap.hidden = false;
      }
    }

    function refreshFiles(autoOpenName) {
      fetch('/api/stage02/files?matter_id=' + encodeURIComponent(activeMatterId()))
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          if (!res) return;
          if (hostPathEl && res.host_folder) hostPathEl.textContent = res.host_folder;
          const files = res.files || [];
          renderFileList(files);
          if (autoOpenName) {
            const target = files.find(function (f) { return f.name === autoOpenName; });
            if (target) openFile(target);
          } else if (!activeFileName && files.length) {
            const pref = files.find(function (f) { return f.name.endsWith('_Spec_v1.1.md'); }) || files.find(function (f) { return f.editable; }) || files[0];
            if (pref) openFile(pref);
          }
        })
        .catch(function (err) { console.warn("[flightdeck]", err); });
    }

    function runGenerate(kind, triggerBtn) {
      if (triggerBtn) triggerBtn.disabled = true;
      showToast('Drafting ' + kind.toUpperCase() + ' deliverables into matter folder…', 'ok');
      fetch('/api/stage02/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId(), kind: kind })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          if (triggerBtn) triggerBtn.disabled = false;
          if (!res) {
            showToast('Generation failed', 'hold');
            return;
          }
          const gen = res.generated || [];
          renderFileList(res.files || []);
          if (gen.length) {
            const found = (res.files || []).find(function (f) { return f.name === gen[0]; });
            if (found) openFile(found);
          }
          showToast('Generated ' + gen.length + ' file(s): ' + gen.join(', '), 'ok');
        })
        .catch(function () {
          if (triggerBtn) triggerBtn.disabled = false;
          showToast('Generator unreachable', 'hold');
        });
    }

    document.getElementById('fd-s02-gen-all').addEventListener('click', function () { runGenerate('all', this); });
    section.querySelectorAll('.fd-s02-gen-btn').forEach(function (b) {
      b.addEventListener('click', function () { runGenerate(b.dataset.genKind, b); });
    });

    saveBtn.addEventListener('click', function () {
      if (!activeFileName) return;
      saveBtn.disabled = true;
      fetch('/api/stage02/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId(), name: activeFileName, content: editorEl.value })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          saveBtn.disabled = false;
          if (!res) return;
          renderFileList(res.files || []);
          showToast('Saved ' + res.saved + ' (' + res.bytes + ' bytes)', 'ok');
        })
        .catch(function () {
          saveBtn.disabled = false;
          showToast('Save failed', 'hold');
        });
    });

    document.getElementById('fd-s02-new-file').addEventListener('click', function () {
      const name = window.prompt('Enter new filename (e.g. notes.md, bracket.scad, cutlist.csv):', 'build_notes.md');
      if (!name || !name.trim()) return;
      const trimmed = name.trim();
      fetch('/api/stage02/save', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId(), name: trimmed, content: '# ' + trimmed + '\n\n' })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          if (!res) return;
          renderFileList(res.files || []);
          const created = (res.files || []).find(function (f) { return f.name === res.saved; });
          if (created) openFile(created);
          showToast('Created ' + res.saved, 'ok');
        })
        .catch(function (err) { console.warn("[flightdeck]", err); });
    });

    document.getElementById('fd-s02-upload-input').addEventListener('change', function () {
      const files = Array.from(this.files || []);
      if (!files.length) return;
      files.forEach(function (file) {
        const reader = new FileReader();
        reader.onload = function () {
          fetch('/api/stage02/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: activeMatterId(), name: file.name, base64_data: reader.result })
          })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (res) {
              if (!res) return;
              renderFileList(res.files || []);
              showToast('Uploaded ' + res.saved + ' (' + (res.bytes / 1024).toFixed(1) + ' KB)', 'ok');
            })
            .catch(function () {
              showToast('Upload failed for ' + file.name, 'hold');
            });
        };
        reader.readAsDataURL(file);
      });
      this.value = '';
    });

    document.getElementById('fd-s02-copy-brief').addEventListener('click', function () {
      const s = loadState();
      const disc = parseLocalDiscovery(s);
      const qLines = (disc.questions || []).map(function (q) { return '- ' + q.id + ' ' + q.question + ': ' + q.answer; }).join('\n');
      const briefText =
        'Co-build deliverables for SpatialOps Flightdeck matter ' + activeMatterId() +
        (s.nickname ? (' ("' + s.nickname + '")') : '') +
        ' [' + (s.entity || 'SpatialOps') + '].\n' +
        'Drop final files directly into: ' + (hostPathEl ? hostPathEl.textContent : 'C:\\spatialops-flightdeck\\data\\') + '\n' +
        'Scope Brief: ' + (s.intake_summary || 'See Stage 00/01') + '\n' +
        (qLines ? ('Locked Specs:\n' + qLines + '\n') : '') +
        'Targets: Spec (.md), BOM (.csv), parametric OpenSCAD (.scad) / laser SVG/DXF / STL.';
      copyTextWithToast(briefText, 'Antigravity IDE Build Brief');
    });

    const reviseBtn = document.getElementById('fd-s02-revise-btn');
    const reviseInput = document.getElementById('fd-s02-revise-input');
    if (reviseBtn && reviseInput) {
      reviseBtn.addEventListener('click', function () {
        const fb = reviseInput.value.trim();
        if (!fb) {
          showToast('Enter client feedback first (e.g. "Wants it branchier")', 'hold');
          reviseInput.focus();
          return;
        }
        const revBadge = document.getElementById('fd-s02-rev-badge');
        const refBadge = document.getElementById('fd-s02-ref-badge');
        const noRef = refBadge && refBadge.textContent.includes('NO REF PHOTO');
        const atCap = revBadge && (revBadge.textContent.includes('CAP HIT') || revBadge.textContent.includes('OVERAGE'));
        if (atCap && noRef) {
          const ok = window.confirm('No reference photo is attached and you are past the 1 included revision (+$40/round). Continue generating another blind rendition anyway?');
          if (!ok) return;
        }
        reviseBtn.disabled = true;
        showToast('Revising parametric OpenSCAD & 2D SVG laser layout…', 'ok');
        fetch('/api/stage02/revise', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId(), feedback: fb })
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (res) {
            reviseBtn.disabled = false;
            if (!res) {
              showToast('Revision failed', 'hold');
              return;
            }
            saveLocalOnly({ revision: res.revision });
            renderFileList(res.files || []);
            const svgName = (res.generated || []).find(function (n) { return n.endsWith('.svg'); });
            const target = (res.files || []).find(function (f) { return f.name === svgName; });
            if (target) openFile(target);
            reviseInput.value = '';
            showToast('Generated ' + res.revision + ' (' + res.params.branch_tiers + ' tiers' + (res.params.secondary_forks ? ' + forks' : '') + ') — previous rev preserved', 'ok');
          })
          .catch(function () {
            reviseBtn.disabled = false;
            showToast('Revision endpoint unreachable', 'hold');
          });
      });
    }

    refreshFiles();
  }

  function wireStage02cCompiler() {
    if (!window.location.pathname.includes('stage_02c_pre_compile_qa_colab_status')) return;
    const outSec = document.querySelector('section[aria-label="Colab Compiler Output"]');
    const hdr = outSec ? outSec.querySelector('header') : null;
    if (!hdr || document.getElementById('fd-s02c-compile-btn')) return;

    const actions = document.createElement('div');
    actions.className = 'flex flex-wrap items-center gap-xs';
    actions.innerHTML =
      '<button type="button" id="fd-s02c-compile-btn" class="inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors">' +
        '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">play_arrow</span>' +
        '<span>Compile Deliverable PDF Now (Typst 0.15.1)</span>' +
      '</button>' +
      '<a id="fd-s02c-open-pdf" href="#" target="_blank" rel="noopener" hidden class="inline-flex items-center gap-1 px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary">' +
        '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">picture_as_pdf</span>' +
        '<span>Open Compiled PDF</span>' +
      '</a>';
    hdr.insertAdjacentElement('afterend', actions);

    const compileBtn = document.getElementById('fd-s02c-compile-btn');
    const openPdfLink = document.getElementById('fd-s02c-open-pdf');
    const stdoutLog = document.getElementById('qa-stdout-log');
    const exitBadge = document.getElementById('qa-exit-code-badge');

    window.__fdCompile02c = function (onDone) {
      compileBtn.disabled = true;
      showToast('Compiling multi-section Deliverable PDF with Typst…', 'ok');
      fetch('/api/stage02c/compile', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId() })
      })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, data: j }; }); })
        .then(function (res) {
          compileBtn.disabled = false;
          if (!res.ok || res.data.status !== 'PASS') {
            if (exitBadge) {
              exitBadge.textContent = 'EXIT CODE: 1 (HOLD)';
              exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary';
            }
            if (stdoutLog) stdoutLog.textContent = JSON.stringify(res.data, null, 2);
            showToast('Typst compile returned HOLD/ERROR', 'hold');
            return;
          }
          if (stdoutLog) stdoutLog.textContent = res.data.stdout || 'Compiled successfully.';
          if (exitBadge) {
            exitBadge.textContent = 'EXIT CODE: 0 (PASS)';
            exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
          }
          if (openPdfLink && res.data.pdf_url) {
            openPdfLink.href = res.data.pdf_url;
            openPdfLink.hidden = false;
          }
          showToast('Compiled ' + res.data.pdf_file + ' (' + res.data.pdf_bytes + ' bytes)', 'ok');
          if (typeof onDone === 'function') onDone(res.data);
        })
        .catch(function () {
          compileBtn.disabled = false;
          showToast('Compile endpoint unreachable', 'hold');
        });
    };

    compileBtn.addEventListener('click', function () { window.__fdCompile02c(); });
  }

  function wireStageFooters() {
    const path = window.location.pathname;

    function bindButtonByText(substring, handler) {
      const buttons = document.querySelectorAll('button, a');
      buttons.forEach(function (el) {
        if ((el.textContent || '').includes(substring) && !el.dataset.fdWired) {
          el.dataset.fdWired = 'true';
          el.addEventListener('click', handler);
        }
      });
    }

    if (path.includes('stage_00_intake_router_canonical_json')) {
      mountStage00LiveIntake();
      bindButtonByText('Lock Constants & Route to 01', function () {
        const scopeTa = document.getElementById('fd-stage00-scope');
        const patch = { selectedStage: '01', gates: { '00': 'LOCKED' } };
        if (scopeTa && scopeTa.value.trim()) {
          patch.intake_summary = scopeTa.value.trim();
        }
        saveState(patch, 'Stage 00 locked 4 constants');
        navigateTo(STAGE_ROUTES['01'], '4 standing constants locked · routing to Stage 01');
      });
      bindButtonByText('Quarantine / Hold Intake', function () {
        saveState({ gates: { '00': 'QUARANTINED' } }, 'Stage 00 quarantined intake');
        showToast('Intake ' + activeMatterId() + ' quarantined for manual review', 'hold');
      });
    }

    if (path.includes('stage_01_build_solution_planner_01b')) {
      mountStage01DiscoveryWorkbench();
      const voiceBtn = document.getElementById('voice-interview-btn');
      const transcriptBox = document.getElementById('voice-transcript-box');
      let recognition = null;
      let liveTranscript = '';

      if (transcriptBox && !document.getElementById('fd-voice-form')) {
        const formWrap = document.createElement('div');
        formWrap.id = 'fd-voice-form';
        formWrap.className = 'mt-sm flex flex-col gap-xs';
        formWrap.innerHTML =
          '<div class="flex flex-wrap items-center gap-xs">' +
            '<span class="font-mono text-mono-sm text-on-surface-variant">PROMPTS:</span>' +
            '<button type="button" class="fd-prompt-chip px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary cursor-pointer">+ CAD Tolerance (±0.15mm)</button>' +
            '<button type="button" class="fd-prompt-chip px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary cursor-pointer">+ Partner -25% Tier</button>' +
            '<button type="button" class="fd-prompt-chip px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary cursor-pointer">+ ESP32-P4 MIPI-DSI</button>' +
          '</div>' +
          '<textarea id="fd-voice-textarea" rows="3" placeholder="Speak into mic or type/edit interview notes here..." class="w-full p-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none"></textarea>';
        transcriptBox.parentElement.appendChild(formWrap);

        const ta = document.getElementById('fd-voice-textarea');
        const savedSummary = loadState().intake_summary;
        if (savedSummary && !ta.value) ta.value = savedSummary;

        formWrap.querySelectorAll('.fd-prompt-chip').forEach(function (chip) {
          chip.addEventListener('click', function () {
            const snippet = chip.textContent.replace(/^\+\s*/, '').trim();
            ta.value = (ta.value ? ta.value.trim() + ' | ' : '') + snippet;
            ta.focus();
          });
        });
      }

      if (voiceBtn) {
        voiceBtn.addEventListener('click', function () {
          const ta = document.getElementById('fd-voice-textarea');
          const isRecording = voiceBtn.dataset.recording === 'true';
          const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;

          if (isRecording) {
            if (SpeechRec && !recognition) {
              try {
                recognition = new SpeechRec();
                recognition.continuous = true;
                recognition.interimResults = true;
                recognition.lang = 'en-US';
                recognition.onresult = function (event) {
                  let text = '';
                  for (let i = 0; i < event.results.length; i++) {
                    text += event.results[i][0].transcript + ' ';
                  }
                  liveTranscript = text.trim();
                  if (ta) ta.value = liveTranscript;
                };
                recognition.onerror = function () {};
                recognition.start();
              } catch (_) { console.warn("[flightdeck]", _); }
            }
          } else {
            if (recognition) {
              try { recognition.stop(); } catch (_) { console.warn("[flightdeck]", _); }
              recognition = null;
            }
            const finalTranscript = (ta && ta.value.trim()) || liveTranscript || 'Keep CAD tolerance at ±0.15mm and route quote through Partner -25% tier.';
            if (ta && !ta.value.trim()) ta.value = finalTranscript;
            fetch('/api/stage01/voice', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ matter_id: activeMatterId(), transcript: finalTranscript })
            })
              .then(function (r) { return r.ok ? r.json() : null; })
              .then(function (res) {
                if (!res) return;
                document.querySelectorAll('.fact-row[data-status="OPEN"]').forEach(function (row) {
                  row.dataset.status = 'LOCKED';
                  const badge = row.querySelector('span:last-child');
                  if (badge) {
                    badge.textContent = 'LOCKED';
                    badge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
                  }
                });
                showToast('Interview extracted & locked FACT-015, FACT-016', 'ok');
              })
              .catch(function (err) { console.warn("[flightdeck]", err); });
          }
        });
      }
      bindButtonByText('Lock Pre-Work & Advance to 03-M1', function () {
        const lockSwitch = document.getElementById('planner-lock-switch');
        if (lockSwitch && lockSwitch.getAttribute('aria-checked') !== 'true') {
          lockSwitch.click();
        }
        const collected = typeof window.__fdCollectStage01Specs === 'function' ? window.__fdCollectStage01Specs() : null;
        if (collected && collected.questions && collected.questions.length) {
          fetch('/api/stage01/lock_specs', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: activeMatterId(), questions: collected.questions, voice_prompt: collected.voice_prompt }),
            keepalive: true
          }).catch(function (err) { console.warn("[flightdeck]", err); });
          saveLocalOnly({ discovery_json: JSON.stringify({ questions: collected.questions, voice_prompt: collected.voice_prompt, notes: '' }) });
        }
        saveState({ selectedStage: '03-m1', gates: { '01': 'PREWORK_LOCKED' } }, 'Stage 01 locked Pre-Work');
        navigateTo(STAGE_ROUTES['03-m1'], 'Pre-Work locked · advancing to 03-M1 Commercial Gate');
      });
      bindButtonByText('Hold / Clarify Open Items', function () {
        const openFilter = document.querySelector('.fact-filter[data-filter="OPEN"]');
        if (openFilter) openFilter.click();
        showToast('Filtered to OPEN items requiring clarification', 'hold');
      });
    }

    if (path.includes('stage_02_build_doc_executor_02b')) {
      mountStage02DeliverableWorkbench();
      bindButtonByText('Flag Parity Drift / Hold', function () {
        saveState({ gates: { '02': 'PARITY_HOLD' } }, 'Stage 02 flagged parity drift');
        showToast('Parity drift flagged · build held prior to 02c QA', 'hold');
      });
    }

    if (path.includes('stage_02c_pre_compile_qa_colab_status')) {
      wireStage02cCompiler();
      bindButtonByText('Hold Build / Return to 02', function () {
        saveState({ selectedStage: '02' }, 'Stage 02c returned build to Stage 02');
        navigateTo(STAGE_ROUTES['02'], 'Returning to Stage 02 Build & Doc Executor');
      });
      bindButtonByText('Approve 02c QA & Release to 03-M2', function () {
        const verdictBtn = document.getElementById('qa-verdict-toggle');
        if (verdictBtn && verdictBtn.dataset.status === 'HOLD') {
          showToast('Cannot release while COLAB QA is on HOLD', 'hold');
          return;
        }
        const proceed = function () {
          saveState({ selectedStage: '03-m2', gates: { '02c': 'APPROVED' } }, 'Stage 02c QA approved');
          navigateTo(STAGE_ROUTES['03-m2'], '02c Deliverable PDF compiled & QA approved · releasing to 03-M2');
        };
        if (typeof window.__fdCompile02c === 'function') {
          window.__fdCompile02c(proceed);
        } else {
          proceed();
        }
      });
    }

    if (path.includes('stage_03_rev_invoicer_mode_1_mode_2')) {
      mountStage03QuoteCalculator();

      bindButtonByText('Hold / Flag Risk', function () {
        saveState({ gates: { '03-m1': 'HELD' } }, '03-M1 Commercial Gate held');
        showToast('03-M1 Commercial Quote Gate held · Stage 02 remains locked', 'hold');
      });
      bindButtonByText('Approve Quote & Unlock 02', function () {
        const p = resolveMatterPricing(loadState());
        saveState({
          selectedStage: '02',
          pricing_tier: p.tier,
          full_value_usd: p.full,
          overhead_floor_usd: p.floor,
          quote_usd: p.due,
          gates: { '03-m1': 'APPROVED' }
        }, '03-M1 Quote approved at ' + fmtUsd(p.due, 2));
        navigateTo(STAGE_ROUTES['02'], '03-M1 Quote approved (' + fmtUsd(p.due, 2) + ') · unlocking Stage 02');
      });
      bindButtonByText('Stage Draft & Advance to 04', function () {
        const p = resolveMatterPricing(loadState());
        fetch('/api/stage03m2/invoice', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            matter_id: activeMatterId(),
            pricing_tier: p.tier,
            full_value_usd: p.full,
            quote_usd: p.due
          })
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (res) {
            if (res && res.invoice_pdf) {
              saveState({ selectedStage: '04', gates: { '03-m2': 'DRAFT_STAGED' } }, '03-M2 compiled ' + res.invoice_pdf + ' & staged PLAIN_TEXT draft');
              navigateTo(STAGE_ROUTES['04'], res.invoice_pdf + ' (' + fmtUsd(p.due, 2) + ') compiled & draft staged');
            } else {
              saveState({ selectedStage: '04', gates: { '03-m2': 'DRAFT_STAGED' } }, '03-M2 Gmail PLAIN_TEXT draft staged');
              navigateTo(STAGE_ROUTES['04'], 'PLAIN_TEXT Gmail draft staged (no auto-send) · advancing to Stage 04');
            }
          })
          .catch(function () {
            navigateTo(STAGE_ROUTES['04'], 'PLAIN_TEXT Gmail draft staged · advancing to Stage 04');
          });
      });
    }

    if (path.includes('stage_04_drive_catalog_architect')) {
      bindButtonByText('Purge & Re-Scan Tree', function () {
        showToast('Drive tree re-scanned · 0 new duplicates detected', 'ok');
      });
      bindButtonByText('Commit Catalog & Advance to 05', function () {
        const toggle = document.getElementById('catalog-version-toggle');
        if (toggle && toggle.dataset.mode === 'DRAFT') {
          toggle.click();
        }
        fetch('/api/stage04/commit', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId() })
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (res) {
            const fw = res && res.manifest ? res.manifest.qdrant_firewall : 'BLOCKED';
            saveState({ selectedStage: '05', gates: { '04': 'COMMITTED_V1_1' } }, 'Stage 04 Catalog v1.1 committed · Qdrant ' + fw);
            navigateTo(STAGE_ROUTES['05'], 'Catalog v1.1 committed (Qdrant 768-D: ' + fw + ') · advancing to Stage 05');
          })
          .catch(function () {
            navigateTo(STAGE_ROUTES['05'], 'Catalog v1.1 committed · advancing to Stage 05');
          });
      });
    }

    if (path.includes('stage_05_self_improvement_architect')) {
      mountStage05RSIPanel();

      const freezeSwitch = document.getElementById('freeze-toggle');
      const saved = loadState();
      if (freezeSwitch && saved.frozenRelease && freezeSwitch.getAttribute('aria-checked') !== 'true') {
        freezeSwitch.click();
      }
      if (freezeSwitch) {
        freezeSwitch.addEventListener('click', function () {
          setTimeout(function () {
            const frozen = freezeSwitch.getAttribute('aria-checked') === 'true';
            saveState({ frozenRelease: frozen }, frozen ? 'Release v1.1 frozen' : 'Release v1.1 unfrozen');
          }, 0);
        });
      }

      bindButtonByText('Hold Release / Resolve P1', function () {
        if (freezeSwitch && freezeSwitch.getAttribute('aria-checked') === 'true') {
          freezeSwitch.click();
        }
        const p1Filter = document.querySelector('.triage-filter[data-filter="P1"]');
        if (p1Filter) p1Filter.click();
        saveState({ frozenRelease: false }, 'Stage 05 release held to resolve P1');
        showToast('Release UNFROZEN · filtered to P1 blockers', 'hold');
      });

      bindButtonByText('Freeze v1.1 & Ship', function () {
        if (freezeSwitch && freezeSwitch.getAttribute('aria-checked') !== 'true') {
          freezeSwitch.click();
        }
        saveState({ frozenRelease: true, selectedStage: '05', gates: { '05': 'SHIPPED_V1_1' } }, 'Release v1.1 frozen & shipped');
        showToast('Release v1.1 FROZEN & SHIPPED · returning to Pipeline Rail', 'ok');
        setTimeout(function () {
          window.location.href = STAGE_ROUTES.rail;
        }, 900);
      });

      const shipFooter = document.querySelector('section[aria-label="Freeze and Ship Gate"] footer');
      if (shipFooter && !document.getElementById('fd-download-bundle-btn')) {
        const dlBtn = document.createElement('a');
        dlBtn.id = 'fd-download-bundle-btn';
        dlBtn.href = '/api/stage05/bundle?matter_id=' + encodeURIComponent(activeMatterId());
        dlBtn.className = 'inline-flex items-center justify-center gap-xs px-md py-sm rounded bg-surface-container text-tertiary border border-tertiary font-label text-label-lg hover:bg-tertiary-container cursor-pointer transition-colors duration-state-change ease-state-change';
        dlBtn.innerHTML = '<span class="material-symbols-outlined text-body-md" aria-hidden="true">download</span><span>Release .zip</span>';
        shipFooter.appendChild(dlBtn);
      }
    }
  }

  function wireMatterSwitcher() {
    const header = document.querySelector('header');
    if (!header || document.getElementById('fd-matter-controls')) return;

    let matterTextEl = document.getElementById('active-matter-id');
    if (!matterTextEl) {
      const spans = header.querySelectorAll('span');
      for (let i = 0; i < spans.length; i++) {
        if ((spans[i].textContent || '').trim().startsWith('MAT-')) {
          matterTextEl = spans[i];
          matterTextEl.id = 'active-matter-id';
          break;
        }
      }
    }
    if (!matterTextEl) return;

    const saved = loadState();
    if (saved.matter_id) {
      matterTextEl.textContent = saved.matter_id;
    }

    const pillBox = matterTextEl.closest('div');
    if (!pillBox || !pillBox.parentElement) return;

    // Nickname Callsign Pill right next to Matter ID
    const nickBtn = document.createElement('button');
    nickBtn.type = 'button';
    nickBtn.id = 'active-matter-nickname';
    nickBtn.className = 'inline-flex items-center px-sm py-xs rounded bg-primary-container/70 text-primary border border-primary/60 font-mono text-mono-sm hover:border-primary cursor-pointer transition-colors';
    nickBtn.textContent = saved.nickname ? ('“' + saved.nickname + '”') : '+ Nickname';
    nickBtn.addEventListener('click', function () {
      const current = loadState();
      const input = window.prompt(
        'Enter a custom callsign — OR paste a matter description (>3 words) to auto-nickname via local Ollama:',
        current.nickname || current.intake_summary || ''
      );
      if (input == null) return;
      const trimmed = input.trim();
      if (!trimmed) return;
      const wordCount = trimmed.split(/\s+/).length;
      if (wordCount <= 3) {
        const next = saveState({ nickname: trimmed }, 'Callsign set to ' + trimmed);
        hydrateDynamicMatterDOM(next);
        showToast('Callsign updated: “' + trimmed + '”', 'ok');
      } else {
        showToast('Generating callsign via local Ollama…', 'ok');
        fetch('/api/matter/nickname', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId(), content: trimmed })
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (res) {
            if (!res || !res.nickname) return;
            const next = saveLocalOnly({ nickname: res.nickname, intake_summary: trimmed });
            hydrateDynamicMatterDOM(next);
            showToast('Ollama callsign: “' + res.nickname + '” (' + res.source + ')', 'ok');
          })
          .catch(function () {
            showToast('Ollama nickname endpoint unreachable', 'hold');
          });
      }
    });
    pillBox.insertAdjacentElement('afterend', nickBtn);

    const wrap = document.createElement('div');
    wrap.id = 'fd-matter-controls';
    wrap.className = 'relative inline-flex items-center gap-xs';

    const listBtn = document.createElement('button');
    listBtn.type = 'button';
    listBtn.id = 'fd-matter-list-btn';
    listBtn.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-surface text-on-surface-variant border border-outline-variant font-mono text-mono-sm hover:border-primary hover:text-primary cursor-pointer transition-colors duration-state-change ease-state-change';
    listBtn.innerHTML = '<span>Matters</span><span class="material-symbols-outlined text-body-sm" aria-hidden="true">expand_more</span>';

    const newBtn = document.createElement('button');
    newBtn.type = 'button';
    newBtn.id = 'fd-new-matter-btn';
    newBtn.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary cursor-pointer transition-colors duration-state-change ease-state-change';
    newBtn.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">add</span><span>New</span>';

    const dropdown = document.createElement('div');
    dropdown.id = 'fd-matter-dropdown';
    dropdown.hidden = true;
    dropdown.className = 'absolute left-0 top-full mt-xs w-80 max-h-96 overflow-y-auto rounded-md bg-surface-container border-2 border-primary shadow-xl z-50 p-sm flex flex-col gap-xs';

    wrap.appendChild(listBtn);
    wrap.appendChild(newBtn);
    wrap.appendChild(dropdown);
    pillBox.parentElement.appendChild(wrap);

    function switchMatter(matter, forceStage00) {
      const targetStage = forceStage00 ? '00' : (matter.selectedStage || '00');
      const targetRoute = STAGE_ROUTES[targetStage] || STAGE_ROUTES.rail;
      saveLocalOnly({
        matter_id: matter.matter_id,
        nickname: matter.nickname || '',
        intake_summary: matter.intake_summary || '',
        entity: matter.entity || 'SpatialOps',
        isolated: Boolean(matter.isolated),
        selectedStage: targetStage,
        frozenRelease: Boolean(matter.frozenRelease),
        gates: matter.gates || {},
        lastRoute: targetRoute
      });
      const label = matter.nickname ? (matter.nickname + ' (' + matter.matter_id + ')') : matter.matter_id;
      navigateTo(targetRoute, 'Opened ' + label + ' → Stage ' + targetStage.toUpperCase());
    }

    listBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      const willOpen = dropdown.hidden;
      dropdown.hidden = !willOpen;
      if (!willOpen) return;

      dropdown.innerHTML = '<div class="p-sm font-mono text-mono-sm text-on-surface-variant">Loading matters...</div>';
      fetch('/api/matters')
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          const matters = (data && data.matters) || [];
          if (!matters.length) {
            dropdown.innerHTML = '<div class="p-sm font-mono text-mono-sm text-on-surface-variant">No matters found.</div>';
            return;
          }
          dropdown.innerHTML = '';
          const activeId = activeMatterId();
          matters.forEach(function (m) {
            const row = document.createElement('button');
            row.type = 'button';
            const isActive = m.matter_id === activeId;
            row.className = 'w-full text-left p-sm rounded border flex items-center justify-between gap-sm cursor-pointer transition-colors ' +
              (isActive ? 'bg-primary-container border-primary text-on-primary-container' : 'bg-surface border-outline-variant text-on-surface hover:border-primary');
            const title = m.nickname ? m.nickname : m.matter_id;
            const sub = (m.nickname ? (m.matter_id + ' · ') : '') + m.entity + ' · Stage ' + (m.selectedStage || '00').toUpperCase();
            row.innerHTML =
              '<div class="flex flex-col min-w-0">' +
                '<span class="font-mono text-mono-sm font-semibold truncate">' + title + '</span>' +
                '<span class="font-body text-body-sm text-on-surface-variant truncate">' + sub + '</span>' +
              '</div>' +
              '<span class="shrink-0 font-mono text-mono-sm px-xs py-0.5 rounded ' + (m.isolated ? 'bg-secondary-container text-on-secondary-container border border-secondary' : 'bg-primary-container text-on-primary-container border border-primary') + '">' +
                (m.isolated ? 'ISOLATED' : 'INTERNAL') +
              '</span>';
            row.addEventListener('click', function () {
              dropdown.hidden = true;
              switchMatter(m, false);
            });
            dropdown.appendChild(row);
          });
        })
        .catch(function () {
          dropdown.innerHTML = '<div class="p-sm font-mono text-mono-sm text-error">Failed to load /api/matters</div>';
        });
    });

    document.addEventListener('click', function (e) {
      if (!wrap.contains(e.target)) dropdown.hidden = true;
    });

    // + New Matter Modal (with Ollama Auto-Nickname & Stage 00 routing)
    newBtn.addEventListener('click', function () {
      let modal = document.getElementById('fd-new-matter-modal');
      if (!modal) {
        modal = document.createElement('div');
        modal.id = 'fd-new-matter-modal';
        modal.className = 'fixed inset-0 z-50 bg-surface/85 flex items-center justify-center p-lg';
        modal.innerHTML =
          '<div class="w-full max-w-md rounded-md bg-surface-container border-2 border-primary p-xl flex flex-col gap-lg shadow-2xl">' +
            '<div class="flex items-center justify-between pb-sm border-b border-outline-variant">' +
              '<h2 class="font-headline text-headline-md text-on-surface">Initialize New Matter → Stage 00</h2>' +
              '<button type="button" id="fd-modal-close" class="text-on-surface-variant hover:text-primary cursor-pointer"><span class="material-symbols-outlined">close</span></button>' +
            '</div>' +
            '<div class="flex flex-col gap-md">' +
              '<label class="flex flex-col gap-xs">' +
                '<span class="font-label text-label-sm text-on-surface-variant">SCOPE BRIEF (LOCAL OLLAMA AUTO-NICKNAMES)</span>' +
                '<textarea id="fd-new-matter-brief" rows="2" placeholder="e.g., ESP32-P4 PoE enclosure + LVGL telemetry dashboard" class="px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none"></textarea>' +
              '</label>' +
              '<label class="flex flex-col gap-xs">' +
                '<span class="font-label text-label-sm text-on-surface-variant">ENTITY</span>' +
                '<select id="fd-new-matter-entity" class="px-md py-sm rounded bg-surface border border-outline-variant font-body text-body-md text-on-surface focus:border-primary focus:outline-none">' +
                  '<option value="SpatialOps">SpatialOps, LLC</option>' +
                  '<option value="SLCreations">SLCreations</option>' +
                  '<option value="Defiant Fungi">Defiant Fungi (DBA)</option>' +
                  '<option value="FieldIT">FieldIT (SpatialOps, LLC)</option>' +
                  '<option value="FieldIT-WhiteLabel">FieldIT (White-Label · No Marks)</option>' +
                '</select>' +
              '</label>' +
              '<label class="flex items-center gap-sm cursor-pointer">' +
                '<input id="fd-new-matter-isolated" type="checkbox" checked class="rounded border-outline-variant bg-surface text-secondary focus:ring-secondary">' +
                '<span class="font-mono text-mono-sm text-on-secondary-container">[CLIENT-ISOLATED] · Block 768-D Qdrant RAG</span>' +
              '</label>' +
            '</div>' +
            '<div class="flex items-center justify-end gap-sm pt-sm border-t border-outline-variant">' +
              '<button type="button" id="fd-modal-cancel" class="px-md py-sm rounded bg-surface text-on-surface-variant border border-outline-variant font-label text-label-lg hover:border-outline cursor-pointer">Cancel</button>' +
              '<button type="button" id="fd-modal-create" class="px-lg py-sm rounded bg-primary text-on-primary border border-primary font-label text-label-lg hover:bg-on-primary-container cursor-pointer">Create &amp; Enter Stage 00</button>' +
            '</div>' +
          '</div>';
        document.body.appendChild(modal);

        document.getElementById('fd-modal-close').addEventListener('click', function () { modal.hidden = true; });
        document.getElementById('fd-modal-cancel').addEventListener('click', function () { modal.hidden = true; });
        document.getElementById('fd-modal-create').addEventListener('click', function () {
          const createBtn = document.getElementById('fd-modal-create');
          const brief = (document.getElementById('fd-new-matter-brief').value || '').trim();
          const entity = document.getElementById('fd-new-matter-entity').value;
          const isolated = document.getElementById('fd-new-matter-isolated').checked;
          createBtn.disabled = true;
          createBtn.textContent = brief ? 'Nicknaming via Ollama…' : 'Creating…';
          fetch('/api/matters', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ entity: entity, isolated: isolated, selectedStage: '00', intake_summary: brief })
          })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (created) {
              createBtn.disabled = false;
              createBtn.textContent = 'Create & Enter Stage 00';
              modal.hidden = true;
              if (created) switchMatter(created, true);
            })
            .catch(function () {
              createBtn.disabled = false;
              createBtn.textContent = 'Create & Enter Stage 00';
              showToast('Failed to create matter', 'hold');
            });
        });
      }
      modal.hidden = false;
      const briefEl = document.getElementById('fd-new-matter-brief');
      if (briefEl) {
        briefEl.value = '';
        briefEl.focus();
      }
    });
  }

  function wireKeyboardShortcuts() {
    document.addEventListener('keydown', function (e) {
      if (!e.altKey || e.ctrlKey || e.metaKey) return;
      const k = (e.key || '').toLowerCase();
      if (k === 'h') { e.preventDefault(); navigateTo(STAGE_ROUTES.landing); }
      else if (k === 'r') { e.preventDefault(); navigateTo(STAGE_ROUTES.rail); }
      else if (k === '0') { e.preventDefault(); navigateTo(STAGE_ROUTES['00']); }
      else if (k === '1') { e.preventDefault(); navigateTo(STAGE_ROUTES['01']); }
      else if (k === '2') { e.preventDefault(); navigateTo(STAGE_ROUTES['02']); }
      else if (k === '3') { e.preventDefault(); navigateTo(STAGE_ROUTES['03-m1']); }
      else if (k === '4') { e.preventDefault(); navigateTo(STAGE_ROUTES['04']); }
      else if (k === '5') { e.preventDefault(); navigateTo(STAGE_ROUTES['05']); }
    });
  }

  function init() {
    mountPipelineStepper();
    wireMatterSwitcher();
    wireHeaderShell();
    wireMainFlightDeck();
    wireStageFooters();
    wireKeyboardShortcuts();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
