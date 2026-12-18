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

    const brandIcon = document.querySelector('header .material-symbols-outlined');
    if (brandIcon && (brandIcon.textContent || '').trim() === 'flight_takeoff') {
      const brandContainer = brandIcon.closest('div.flex.items-center.gap-sm');
      if (brandContainer && !brandContainer.dataset.wiredBrand) {
        brandContainer.dataset.wiredBrand = 'true';
        brandContainer.classList.add('cursor-pointer');
        brandContainer.title = 'Return to SpatialOps Pipeline Rail';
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
        saveState({ selectedStage: '04', gates: { '03-m2': 'DRAFT_STAGED' } }, '03-M2 Gmail PLAIN_TEXT draft staged');
        navigateTo(STAGE_ROUTES['04'], 'PLAIN_TEXT Gmail draft staged (no auto-send) · advancing to Stage 04');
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
        saveState({ selectedStage: '05', gates: { '04': 'COMMITTED_V1_1' } }, 'Stage 04 Catalog v1.1 committed');
        navigateTo(STAGE_ROUTES['05'], 'Catalog v1.1 committed · advancing to Stage 05 Self-Improvement');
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
    }
  }

  function init() {
    wireHeaderShell();
    wireMainFlightDeck();
    wireStageFooters();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
