/* Auto-split from flightdeck-nav.js — SpatialOps, LLC Flightdeck */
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

function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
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

function fdApiFetch(url, options) {
  const opts = Object.assign({}, options || {});
  const headers = Object.assign({}, opts.headers || {});
  if (opts.body !== undefined && opts.body !== null) {
    if (typeof opts.body === 'object' && !(typeof FormData !== 'undefined' && opts.body instanceof FormData)) {
      opts.body = JSON.stringify(opts.body);
    }
    const hasContentType = Object.keys(headers).some(function (k) {
      return k.toLowerCase() === 'content-type';
    });
    if (!hasContentType && typeof opts.body === 'string') {
      headers['Content-Type'] = 'application/json';
    }
  }
  opts.headers = headers;

  return fetch(url, opts)
    .then(function (response) {
      const status = typeof response.status === 'number' ? response.status : 0;
      const statusText = response.statusText || '';
      return response.text().then(function (rawText) {
        let parsed = null;
        let parseFailed = false;
        if (rawText && rawText.trim()) {
          try {
            parsed = JSON.parse(rawText);
          } catch (_) {
            parseFailed = true;
          }
        }
        const issues = parsed && Array.isArray(parsed.issues) ? parsed.issues : [];
        if (!response.ok) {
          const msg =
            (parsed && typeof parsed.error === 'string' && parsed.error) ||
            (parsed && typeof parsed.message === 'string' && parsed.message) ||
            (parsed && typeof parsed.detail === 'string' && parsed.detail) ||
            (issues.length ? String(issues[0]) : '') ||
            (rawText && rawText.trim() ? rawText.trim().slice(0, 240) : '') ||
            ('HTTP ' + status + (statusText ? ' ' + statusText : ''));
          const code =
            (parsed && typeof parsed.status === 'string' && parsed.status) ||
            (parsed && typeof parsed.error === 'string' && parsed.error) ||
            ('HTTP_' + status);
          return {
            ok: false,
            status: status,
            data: parsed,
            error: msg,
            code: code,
            issues: issues,
            rawText: rawText || ''
          };
        }
        if (parseFailed) {
          return {
            ok: false,
            status: status,
            data: null,
            error: 'Invalid JSON response from server (HTTP ' + status + ')',
            code: 'INVALID_JSON',
            issues: [],
            rawText: rawText || ''
          };
        }
        return {
          ok: true,
          status: status,
          data: parsed !== null ? parsed : {},
          error: null,
          code: (parsed && typeof parsed.status === 'string') ? parsed.status : null,
          issues: issues,
          rawText: rawText || ''
        };
      });
    })
    .catch(function (err) {
      const msg = (err && err.message) ? ('Network error: ' + err.message) : 'Network error: endpoint unreachable';
      return {
        ok: false,
        status: 0,
        data: null,
        error: msg,
        code: 'NETWORK_ERROR',
        issues: [],
        rawText: ''
      };
    });
}

function clearInlineAlert(container, alertId) {
  if (!container) return;
  if (typeof container === 'string') {
    const byId = document.getElementById(container);
    if (byId) byId.remove();
    return;
  }
  if (alertId) {
    const existing = container.querySelector('[data-fd-alert-id="' + alertId + '"]');
    if (existing) existing.remove();
  } else {
    container.querySelectorAll('.fd-inline-alert').forEach(function (el) { el.remove(); });
  }
}

function createFdIcon(name, size) {
  const px = size || 16;
  const svgNS = 'http://www.w3.org/2000/svg';
  const createEl = typeof document.createElementNS === 'function'
    ? function (tag) { return document.createElementNS(svgNS, tag); }
    : function (tag) { return document.createElement(tag); };
  const svg = createEl('svg');
  svg.setAttribute('width', String(px));
  svg.setAttribute('height', String(px));
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'fd-svg-icon');

  const paths = {
    warning: [
      'M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z',
      'M12 9v4',
      'M12 17h.01'
    ],
    error: [
      'M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z',
      'M12 8v4',
      'M12 16h.01'
    ],
    close: [
      'M18 6L6 18',
      'M6 6l12 12'
    ],
    refresh: [
      'M21 12a9 9 0 1 1-2.64-6.36',
      'M21 3v6h-6'
    ],
    gavel: [
      'M14 4l6 6',
      'M11 7l6 6',
      'M8 10l6 6',
      'M3 21l9-9',
      'M2 20h7'
    ],
    arrow_forward: [
      'M5 12h14',
      'M13 5l7 7-7 7'
    ],
    expand_more: [
      'M6 9l6 6 6-6'
    ],
    expand_less: [
      'M18 15l-6-6-6 6'
    ]
  };
  const dList = paths[name] || paths.error;
  dList.forEach(function (d) {
    const p = createEl('path');
    p.setAttribute('d', d);
    svg.appendChild(p);
  });
  return svg;
}

function renderInlineAlert(container, opts) {
  if (!container) return null;
  const cfg = opts || {};
  const variant = cfg.variant === 'warning' ? 'warning' : 'error';
  const alertId = cfg.id || 'default';
  clearInlineAlert(container, alertId);

  const banner = document.createElement('div');
  banner.className = 'fd-inline-alert ' + (variant === 'warning' ? 'fd-inline-alert--warning' : 'fd-inline-alert--error');
  banner.dataset.fdAlertId = alertId;
  banner.dataset.fdAlertVariant = variant;
  if (variant === 'error') {
    banner.setAttribute('role', 'alert');
    banner.setAttribute('aria-live', 'assertive');
  } else {
    banner.setAttribute('role', 'status');
    banner.setAttribute('aria-live', 'polite');
  }

  const header = document.createElement('div');
  header.className = 'fd-inline-alert__header';

  const lead = document.createElement('div');
  lead.className = 'fd-inline-alert__lead';

  const iconWrap = document.createElement('span');
  iconWrap.className = 'fd-inline-alert__icon';
  iconWrap.setAttribute('aria-hidden', 'true');
  iconWrap.appendChild(createFdIcon(cfg.icon || (variant === 'warning' ? 'warning' : 'error'), 20));

  const content = document.createElement('div');
  content.className = 'fd-inline-alert__content';

  const titleEl = document.createElement('h3');
  titleEl.className = 'fd-inline-alert__title';
  const statusSuffix = (typeof cfg.status === 'number' && cfg.status > 0 && !(cfg.title || '').includes(String(cfg.status)))
    ? (' (HTTP ' + cfg.status + ')')
    : '';
  titleEl.textContent = (cfg.title || (variant === 'warning' ? 'Partial Degradation Warning' : 'Action Failed')) + statusSuffix;
  content.appendChild(titleEl);

  if (cfg.message) {
    const msgEl = document.createElement('p');
    msgEl.className = 'fd-inline-alert__message';
    msgEl.textContent = String(cfg.message);
    content.appendChild(msgEl);
  }

  const issues = Array.isArray(cfg.issues) ? cfg.issues.filter(Boolean) : [];
  if (issues.length) {
    const ul = document.createElement('ul');
    ul.className = 'fd-inline-alert__list';
    issues.forEach(function (item) {
      const li = document.createElement('li');
      li.textContent = String(item);
      ul.appendChild(li);
    });
    content.appendChild(ul);
  }

  lead.appendChild(iconWrap);
  lead.appendChild(content);
  header.appendChild(lead);

  if (cfg.dismissible !== false) {
    const dismissBtn = document.createElement('button');
    dismissBtn.type = 'button';
    dismissBtn.className = 'fd-inline-alert__dismiss';
    dismissBtn.setAttribute('aria-label', 'Dismiss');
    dismissBtn.title = 'Dismiss';
    dismissBtn.appendChild(createFdIcon('close', 16));
    dismissBtn.addEventListener('click', function () {
      banner.remove();
      if (typeof cfg.onDismiss === 'function') cfg.onDismiss();
    });
    header.appendChild(dismissBtn);
  }

  banner.appendChild(header);

  const actions = Array.isArray(cfg.actions) ? cfg.actions.filter(Boolean) : [];
  if (actions.length) {
    const actionBar = document.createElement('div');
    actionBar.className = 'fd-inline-alert__actions';
    actions.forEach(function (act) {
      const btn = document.createElement('button');
      btn.type = 'button';
      if (act.id) btn.id = act.id;
      btn.className = 'fd-inline-alert__btn ' +
        (act.variant === 'outline' ? 'fd-inline-alert__btn--outline' : 'fd-inline-alert__btn--primary');
      if (act.icon) {
        btn.appendChild(createFdIcon(act.icon, 14));
      }
      const lbl = document.createElement('span');
      lbl.textContent = String(act.label || 'Retry');
      btn.appendChild(lbl);
      btn.addEventListener('click', function () {
        if (typeof act.onClick !== 'function') return;
        const allActionBtns = actionBar.querySelectorAll('button');
        allActionBtns.forEach(function (b) { b.disabled = true; });
        try {
          const maybePromise = act.onClick(btn);
          if (maybePromise && typeof maybePromise.finally === 'function') {
            maybePromise.finally(function () {
              allActionBtns.forEach(function (b) { b.disabled = false; });
            });
          } else {
            allActionBtns.forEach(function (b) { b.disabled = false; });
          }
        } catch (err) {
          allActionBtns.forEach(function (b) { b.disabled = false; });
          console.warn('[flightdeck]', err);
        }
      });
      actionBar.appendChild(btn);
    });
    banner.appendChild(actionBar);
  }

  if (cfg.prepend && container.firstChild) {
    container.insertBefore(banner, container.firstChild);
  } else {
    container.appendChild(banner);
  }
  return banner;
}

function showToast(message, tone) {
  let host = document.getElementById('flightdeck-toast');
  if (!host) {
    host = document.createElement('div');
    host.id = 'flightdeck-toast';
    document.body.appendChild(host);
  }
  clearTimeout(host._timer);
  host._timer = null;

  if (tone === 'error') {
    host.setAttribute('role', 'alert');
    host.setAttribute('aria-live', 'assertive');
    host.className = 'fixed bottom-5 right-5 z-50 px-md py-sm rounded border-2 font-mono text-mono-sm shadow-lg transition-opacity duration-150 fd-toast--error';
    host.textContent = '';

    const icon = createFdIcon('error', 16);
    icon.style.color = '#FF5449';

    const msgSpan = document.createElement('span');
    msgSpan.textContent = String(message || '');

    const dismissBtn = document.createElement('button');
    dismissBtn.type = 'button';
    dismissBtn.className = 'fd-toast__dismiss';
    dismissBtn.setAttribute('aria-label', 'Dismiss');
    dismissBtn.textContent = 'Dismiss';
    dismissBtn.addEventListener('click', function () {
      host.hidden = true;
    });

    host.appendChild(icon);
    host.appendChild(msgSpan);
    host.appendChild(dismissBtn);
    host.hidden = false;
    return;
  }

  host.setAttribute('role', 'status');
  host.setAttribute('aria-live', 'polite');
  const borderClass = tone === 'hold'
    ? 'border-secondary bg-secondary-container text-on-secondary-container'
    : 'border-primary bg-primary-container text-on-primary-container';
  host.className = 'fixed bottom-5 right-5 z-50 px-md py-sm rounded border-2 font-mono text-mono-sm shadow-lg transition-opacity duration-150 ' + borderClass;
  host.textContent = String(message || '');
  host.hidden = false;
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

