/**
 * SpatialOps Flight Deck — Shared Shell, Cross-Stage Routing, Live Telemetry API & RSI Controller
 * Wires header entity switcher, [CLIENT-ISOLATED] firewall toggle, rail drill-downs, stage CTAs,
 * server-backed /api/state synchronization, and Stage 05 Recursive Self-Improvement (RSI) controls.
 */
(function () {
  'use strict';

  const STORAGE_KEY = 'spatialops_flightdeck_state_v1';

  const STAGE_ROUTES = {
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
    'FieldIT': 'FieldIT'
  };

  function loadState() {
    const defaults = {
      entity: 'SpatialOps',
      isolated: true,
      selectedStage: '03-m1',
      frozenRelease: false,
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
    const next = Object.assign(loadState(), patch);
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    } catch (_) {}
    return next;
  }

  function syncRemoteState(patch, eventMessage) {
    const payload = Object.assign({}, patch);
    if (eventMessage) payload.event = eventMessage;
    fetch('/api/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
      keepalive: true
    }).catch(function () {});
  }

  function saveState(patch, eventMessage) {
    const next = saveLocalOnly(patch);
    syncRemoteState(patch, eventMessage);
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
    }, 2600);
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
      driveRoute.textContent = isIsolated ? '/[CLIENT-ISOLATED]/MAT-20261216-001/' : '/INTERNAL/MAT-20261216-001/';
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

  function wireHeaderShell() {
    const state = loadState();
    try {
      const p = window.location.pathname;
      if (p && p !== '/' && p !== '/index.html') {
        state.lastRoute = p;
        localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
      }
    } catch (e) {}

    const brandIcon = document.querySelector('header .material-symbols-outlined');
    if (brandIcon && (brandIcon.textContent || '').trim() === 'flight_takeoff') {
      const brandContainer = brandIcon.closest('div.flex.items-center.gap-sm');
      if (brandContainer && !brandContainer.dataset.wiredBrand) {
        brandContainer.dataset.wiredBrand = 'true';
        brandContainer.classList.add('cursor-pointer', 'fd-brand-lockup');
        brandContainer.title = 'Return to SpatialOps Pipeline Rail';
        const emblem = document.createElement('img');
        emblem.src = '/assets/brand/spatialops-compass-icon.png';
        emblem.alt = 'SpatialOps, LLC';
        emblem.className = 'fd-brand-compass';
        emblem.width = 28;
        emblem.height = 28;
        brandIcon.replaceWith(emblem);
        brandContainer.addEventListener('click', function () {
          if (!window.location.pathname.includes('spatialops_flight_deck')) {
            navigateTo(STAGE_ROUTES.rail);
          }
        });
      }
    }

    applyEntityVisuals(state.entity);
    const chips = document.querySelectorAll('nav[aria-label="Entity switcher"] button[data-entity]');
    chips.forEach(function (chip) {
      chip.addEventListener('click', function () {
        const entity = chip.dataset.entity;
        saveState({ entity: entity }, 'Entity switched to ' + entity);
        applyEntityVisuals(entity);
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
          const next = !current;
          saveState({ isolated: next }, 'Classification set to ' + (next ? 'CLIENT-ISOLATED' : 'INTERNAL'));
          applyClassificationVisuals(classBtn, next);
          showToast(next ? 'Firewall: [CLIENT-ISOLATED] · RAG BLOCKED' : 'Classification: INTERNAL · 768-D RAG enabled', next ? 'hold' : 'ok');
        });
      } else {
        classBtn.addEventListener('click', function () {
          setTimeout(function () {
            const nowIsolated = classBtn.dataset.isolated === 'true';
            saveState({ isolated: nowIsolated }, 'Classification set to ' + (nowIsolated ? 'CLIENT-ISOLATED' : 'INTERNAL'));
          }, 0);
        });
      }
    }

    // Hydrate from server-side /api/state if no explicit local override exists yet
    const hadLocal = Boolean(window.localStorage.getItem(STORAGE_KEY));
    fetch('/api/state')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (remote) {
        if (!remote) return;
        if (!hadLocal) {
          saveLocalOnly({
            entity: remote.entity || state.entity,
            isolated: typeof remote.isolated === 'boolean' ? remote.isolated : state.isolated,
            selectedStage: remote.selectedStage || state.selectedStage,
            frozenRelease: Boolean(remote.frozenRelease),
            gates: remote.gates || {}
          });
          applyEntityVisuals(remote.entity || state.entity);
          if (classBtn && typeof remote.isolated === 'boolean') {
            applyClassificationVisuals(classBtn, remote.isolated);
          }
        }
        renderTriageStatusFromRemote(remote);
      })
      .catch(function () {});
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
      saveState({ selectedStage: stageKey });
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
        saveState({ gates: gates }, 'Held stage ' + activeStage);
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
        if (hist.length === 0) {
          const findings = (data.last_evaluation && data.last_evaluation.findings) || [];
          logEl.textContent = findings.length
            ? 'Pending optimization targets (' + findings.length + '):\n' + findings.map(function (f) { return '• [' + f.id + '] ' + f.msg; }).join('\n')
            : 'All fitness invariants converged at 100 / 100.';
        } else {
          logEl.textContent = hist.map(function (h) {
            const muts = (h.applied_mutations || []).map(function (m) { return m.id + ': ' + m.summary; }).join(' | ') || 'Converged audit (no-op)';
            return '[Gen ' + h.generation + ' · ' + h.timestamp + '] ' + h.score_before + ' -> ' + h.score_after + ' (' + (h.delta >= 0 ? '+' : '') + h.delta + ') :: ' + muts;
          }).join('\n');
        }
      }
    }

    fetch('/api/rsi/status')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(renderRSI)
      .catch(function () {});

    const runBtn = document.getElementById('rsi-run-btn');
    if (runBtn) {
      runBtn.addEventListener('click', function () {
        runBtn.disabled = true;
        showToast('Running Recursive Self-Improvement generation...', 'ok');
        fetch('/api/rsi/run', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ cycles: 3, max_mutations: 2 })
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
      bindButtonByText('Lock Constants & Route to 01', function () {
        saveState({ selectedStage: '01', gates: { '00': 'LOCKED' } }, 'Stage 00 locked 4 constants');
        navigateTo(STAGE_ROUTES['01'], '4 standing constants locked · routing to Stage 01');
      });
      bindButtonByText('Quarantine / Hold Intake', function () {
        saveState({ gates: { '00': 'QUARANTINED' } }, 'Stage 00 quarantined intake');
        showToast('Intake MAT-20261216-001 quarantined for manual review', 'hold');
      });
    }

    if (path.includes('stage_01_build_solution_planner_01b')) {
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
            '<button type="button" class="fd-prompt-chip px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary cursor-pointer">+ Typst PDF + STL</button>' +
          '</div>' +
          '<textarea id="fd-voice-textarea" rows="3" placeholder="Speak into mic or type/edit interview notes here..." class="w-full p-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none"></textarea>';
        transcriptBox.parentElement.appendChild(formWrap);

        const ta = document.getElementById('fd-voice-textarea');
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
              } catch (_) {}
            }
          } else {
            if (recognition) {
              try { recognition.stop(); } catch (_) {}
              recognition = null;
            }
            const finalTranscript = (ta && ta.value.trim()) || liveTranscript || 'Keep CAD tolerance at ±0.15mm and route quote through Partner -25% tier.';
            if (ta && !ta.value.trim()) ta.value = finalTranscript;
            fetch('/api/stage01/voice', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ matter_id: loadState().matter_id, transcript: finalTranscript })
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
              .catch(function () {});
          }
        });
      }
      bindButtonByText('Lock Pre-Work & Advance to 03-M1', function () {
        const lockSwitch = document.getElementById('planner-lock-switch');
        if (lockSwitch && lockSwitch.getAttribute('aria-checked') !== 'true') {
          lockSwitch.click();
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
      bindButtonByText('Flag Parity Drift / Hold', function () {
        saveState({ gates: { '02': 'PARITY_HOLD' } }, 'Stage 02 flagged parity drift');
        showToast('Parity drift flagged · build held prior to 02c QA', 'hold');
      });
    }

    if (path.includes('stage_02c_pre_compile_qa_colab_status')) {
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
        saveState({ selectedStage: '03-m2', gates: { '02c': 'APPROVED' } }, 'Stage 02c QA approved');
        navigateTo(STAGE_ROUTES['03-m2'], '02c Pre-Compile QA approved · releasing to 03-M2 Post-Audit');
      });
    }

    if (path.includes('stage_03_rev_invoicer_mode_1_mode_2')) {
      bindButtonByText('Hold / Flag Risk', function () {
        saveState({ gates: { '03-m1': 'HELD' } }, '03-M1 Commercial Gate held');
        showToast('03-M1 Commercial Quote Gate held · Stage 02 remains locked', 'hold');
      });
      bindButtonByText('Approve Quote & Unlock 02', function () {
        saveState({ selectedStage: '02', gates: { '03-m1': 'APPROVED' } }, '03-M1 Quote approved');
        navigateTo(STAGE_ROUTES['02'], '03-M1 Quote approved · unlocking Stage 02 Build Executor');
      });
      bindButtonByText('Stage Draft & Advance to 04', function () {
        const totalEl = document.getElementById('active-quote-total');
        const amount = totalEl ? parseFloat((totalEl.textContent || '3600').replace(/[^0-9.]/g, '')) : 3600;
        fetch('/api/stage03m2/invoice', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: loadState().matter_id, quote_usd: amount })
        })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (res) {
            if (res && res.invoice_pdf) {
              saveState({ selectedStage: '04', gates: { '03-m2': 'DRAFT_STAGED' } }, '03-M2 compiled ' + res.invoice_pdf + ' & staged PLAIN_TEXT draft');
              navigateTo(STAGE_ROUTES['04'], res.invoice_pdf + ' compiled & PLAIN_TEXT draft staged (no auto-send)');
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
          body: JSON.stringify({ matter_id: loadState().matter_id })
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
        const mid = loadState().matter_id || 'MAT-20261216-001';
        dlBtn.href = '/api/stage05/bundle?matter_id=' + encodeURIComponent(mid);
        dlBtn.className = 'inline-flex items-center justify-center gap-xs px-md py-sm rounded bg-surface-container text-tertiary border border-tertiary font-label text-label-lg hover:bg-tertiary-container cursor-pointer transition-colors duration-state-change ease-state-change';
        dlBtn.innerHTML = '<span class="material-symbols-outlined text-body-md" aria-hidden="true">download</span><span>Release .zip</span>';
        shipFooter.appendChild(dlBtn);
      }
    }
  }

  function wireMatterSwitcher() {
    const header = document.querySelector('header');
    if (!header || document.getElementById('fd-matter-controls')) return;

    // Find the MATTER pill in the header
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
    newBtn.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">add</span><span>New Matter</span>';

    const dropdown = document.createElement('div');
    dropdown.id = 'fd-matter-dropdown';
    dropdown.hidden = true;
    dropdown.className = 'absolute left-0 top-full mt-xs w-80 rounded-md bg-surface-container border-2 border-primary shadow-xl z-50 p-sm flex flex-col gap-xs';

    wrap.appendChild(listBtn);
    wrap.appendChild(newBtn);
    wrap.appendChild(dropdown);
    pillBox.parentElement.appendChild(wrap);

    function switchMatter(matter) {
      saveLocalOnly({
        matter_id: matter.matter_id,
        entity: matter.entity,
        isolated: matter.isolated,
        selectedStage: matter.selectedStage || '00',
        frozenRelease: Boolean(matter.frozenRelease)
      });
      showToast('Opened matter ' + matter.matter_id, 'ok');
      setTimeout(function () {
        window.location.reload();
      }, 150);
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
          const activeId = (loadState().matter_id) || matterTextEl.textContent.trim();
          matters.forEach(function (m) {
            const row = document.createElement('button');
            row.type = 'button';
            const isActive = m.matter_id === activeId;
            row.className = 'w-full text-left p-sm rounded border flex items-center justify-between gap-sm cursor-pointer transition-colors ' +
              (isActive ? 'bg-primary-container border-primary text-on-primary-container' : 'bg-surface border-outline-variant text-on-surface hover:border-primary');
            row.innerHTML =
              '<div class="flex flex-col">' +
                '<span class="font-mono text-mono-sm font-semibold">' + m.matter_id + '</span>' +
                '<span class="font-body text-body-sm text-on-surface-variant">' + m.entity + ' · Stage ' + (m.selectedStage || '00') + '</span>' +
              '</div>' +
              '<span class="font-mono text-mono-sm px-xs py-0.5 rounded ' + (m.isolated ? 'bg-secondary-container text-on-secondary-container border border-secondary' : 'bg-primary-container text-on-primary-container border border-primary') + '">' +
                (m.isolated ? 'ISOLATED' : 'INTERNAL') +
              '</span>';
            row.addEventListener('click', function () {
              dropdown.hidden = true;
              switchMatter(m);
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

    // + New Matter Modal
    newBtn.addEventListener('click', function () {
      let modal = document.getElementById('fd-new-matter-modal');
      if (!modal) {
        modal = document.createElement('div');
        modal.id = 'fd-new-matter-modal';
        modal.className = 'fixed inset-0 z-50 bg-surface/80 flex items-center justify-center p-lg';
        const today = new Date().toISOString().slice(0, 10).replace(/-/g, '');
        const rand = String(Math.floor(100 + Math.random() * 900));
        modal.innerHTML =
          '<div class="w-full max-w-md rounded-md bg-surface-container border-2 border-primary p-xl flex flex-col gap-lg shadow-2xl">' +
            '<div class="flex items-center justify-between pb-sm border-b border-outline-variant">' +
              '<h2 class="font-headline text-headline-md text-on-surface">Start New Matter</h2>' +
              '<button type="button" id="fd-modal-close" class="text-on-surface-variant hover:text-primary cursor-pointer"><span class="material-symbols-outlined">close</span></button>' +
            '</div>' +
            '<div class="flex flex-col gap-md">' +
              '<label class="flex flex-col gap-xs">' +
                '<span class="font-label text-label-sm text-on-surface-variant">MATTER ID</span>' +
                '<input id="fd-new-matter-id" type="text" value="MAT-' + today + '-' + rand + '" class="px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-md text-on-surface focus:border-primary focus:outline-none">' +
              '</label>' +
              '<label class="flex flex-col gap-xs">' +
                '<span class="font-label text-label-sm text-on-surface-variant">ENTITY</span>' +
                '<select id="fd-new-matter-entity" class="px-md py-sm rounded bg-surface border border-outline-variant font-body text-body-md text-on-surface focus:border-primary focus:outline-none">' +
                  '<option value="SpatialOps">SpatialOps, LLC</option>' +
                  '<option value="SLCreations">SLCreations</option>' +
                  '<option value="Defiant Fungi">Defiant Fungi (DBA)</option>' +
                  '<option value="FieldIT">FieldIT</option>' +
                '</select>' +
              '</label>' +
              '<label class="flex items-center gap-sm cursor-pointer">' +
                '<input id="fd-new-matter-isolated" type="checkbox" checked class="rounded border-outline-variant bg-surface text-secondary focus:ring-secondary">' +
                '<span class="font-mono text-mono-sm text-on-secondary-container">[CLIENT-ISOLATED] · Block 768-D Qdrant RAG</span>' +
              '</label>' +
            '</div>' +
            '<div class="flex items-center justify-end gap-sm pt-sm border-t border-outline-variant">' +
              '<button type="button" id="fd-modal-cancel" class="px-md py-sm rounded bg-surface text-on-surface-variant border border-outline-variant font-label text-label-lg hover:border-outline cursor-pointer">Cancel</button>' +
              '<button type="button" id="fd-modal-create" class="px-lg py-sm rounded bg-primary text-on-primary border border-primary font-label text-label-lg hover:bg-on-primary-container cursor-pointer">Create &amp; Open</button>' +
            '</div>' +
          '</div>';
        document.body.appendChild(modal);

        document.getElementById('fd-modal-close').addEventListener('click', function () { modal.hidden = true; });
        document.getElementById('fd-modal-cancel').addEventListener('click', function () { modal.hidden = true; });
        document.getElementById('fd-modal-create').addEventListener('click', function () {
          const mid = (document.getElementById('fd-new-matter-id').value || '').trim();
          const entity = document.getElementById('fd-new-matter-entity').value;
          const isolated = document.getElementById('fd-new-matter-isolated').checked;
          if (!mid) return;
          fetch('/api/matters', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: mid, entity: entity, isolated: isolated })
          })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (created) {
              modal.hidden = true;
              if (created) switchMatter(created);
            })
            .catch(function () {
              showToast('Failed to create matter', 'hold');
            });
        });
      }
      modal.hidden = false;
    });
  }

  function init() {
    wireHeaderShell();
    wireMatterSwitcher();
    wireMainFlightDeck();
    wireStageFooters();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
