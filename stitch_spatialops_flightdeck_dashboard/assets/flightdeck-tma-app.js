/* SpatialOps FlightDeck — Telegram Mini App (TMA) Interactive Controller */
(function (globalScope) {
  'use strict';

  var MATTER_ID_RE = /^MAT-\d{8}-\d{3}$/;
  var TMA_STAGES = [
    { key: '00', short: '00 Intake', label: 'Stage 00 · Intake Router', actionLabel: 'Lock Intake Constants' },
    { key: '01', short: '01 Lock Gate', label: 'Stage 01 · Pre-Work Lock Gate', actionLabel: 'Lock Pre-Work Specs' },
    { key: '02', short: '02 Build', label: 'Stage 02 · Build & Doc Executor', actionLabel: 'Generate Deliverable Spec' },
    { key: '02c', short: '02c Docs', label: 'Stage 02c · Pre-Compile QA & PDF', actionLabel: 'Compile Typst Deliverable PDF' },
    { key: '03-m1', short: '03-M1 Quote', label: 'Stage 03-M1 · Quote Approval', actionLabel: 'Approve Quote & Unlock 02' },
    { key: '03-m2', short: '03-M2 Invoice', label: 'Stage 03-M2 · Invoice & Draft', actionLabel: 'Generate & Stage Invoice' },
    { key: '04', short: '04 Catalog', label: 'Stage 04 · Drive & Qdrant Catalog', actionLabel: 'Commit Catalog Package' },
    { key: '05', short: '05 Audit', label: 'Stage 05 · RSI Self-Improvement', actionLabel: 'Run RSI Audit' }
  ];

  var TMA_ENTITIES = [
    { value: 'SpatialOps', label: 'SpatialOps', sub: 'Internal / Client', defaultIsolated: false },
    { value: 'SLCreations', label: 'SLCreations', sub: 'CAD / Fabrication', defaultIsolated: false },
    { value: 'Defiant Fungi', label: 'Defiant Fungi', sub: 'Mycology Ops', defaultIsolated: false },
    { value: 'Client', label: 'Client', sub: 'CLIENT-ISOLATED', defaultIsolated: true },
    { value: 'FieldIT-WhiteLabel', label: 'FieldIT White-Label', sub: 'CLIENT-ISOLATED', defaultIsolated: true }
  ];

  var DELIVERABLE_PREVIEW_LIMIT = 8;

  var state = {
    view: 'home',
    viewHistory: [],
    matters: [],
    activeMatterId: '',
    activeMatter: null,
    selectedStage: '00',
    intakeEntity: 'SpatialOps',
    intakeIsolated: true,
    intakeWorkOrderMode: false,
    files: [],
    showAllFiles: false,
    health: null,
    whoami: null,
    inTelegram: false
  };

  function isForcedIsolatedEntity(entityVal) {
    var ent = TMA_ENTITIES.find(function (e) { return e.value === entityVal; });
    return Boolean(ent && ent.defaultIsolated);
  }

  function isWhiteLabelSession() {
    return Boolean(
      typeof document !== 'undefined' &&
      document &&
      document.documentElement &&
      document.documentElement.dataset &&
      document.documentElement.dataset.whiteLabelTenant
    );
  }

  function $(id) {
    return document.getElementById(id);
  }

  function getTg() {
    if (globalScope && globalScope.Telegram && globalScope.Telegram.WebApp) {
      return globalScope.Telegram.WebApp;
    }
    return null;
  }

  function isTelegramHost(tg) {
    if (globalScope && globalScope.FlightDeckTMA && typeof globalScope.FlightDeckTMA.isActiveTelegramContext === 'function') {
      return globalScope.FlightDeckTMA.isActiveTelegramContext(tg);
    }
    return Boolean(tg && ((typeof tg.initData === 'string' && tg.initData.length > 0) || (tg.platform && tg.platform !== 'unknown')));
  }

  function haptic(style) {
    var tg = getTg();
    try {
      if (tg && tg.HapticFeedback && typeof tg.HapticFeedback.impactOccurred === 'function') {
        tg.HapticFeedback.impactOccurred(style || 'light');
      }
    } catch (err) {
      console.warn('[tma] haptic failed:', err);
    }
  }

  function applyTelegramTheme(tg) {
    if (!tg || !document.documentElement) return;
    var root = document.documentElement;
    var tp = tg.themeParams || {};
    var mapping = {
      bg_color: '--tg-theme-bg-color',
      secondary_bg_color: '--tg-theme-secondary-bg-color',
      section_bg_color: '--tg-theme-section-bg-color',
      text_color: '--tg-theme-text-color',
      hint_color: '--tg-theme-hint-color',
      link_color: '--tg-theme-link-color',
      button_color: '--tg-theme-button-color',
      button_text_color: '--tg-theme-button-text-color'
    };
    Object.keys(mapping).forEach(function (k) {
      if (tp[k] && typeof tp[k] === 'string') {
        root.style.setProperty(mapping[k], tp[k]);
      }
    });
    if (tg.colorScheme === 'light') {
      root.classList.add('fd-tma-light');
    } else {
      root.classList.remove('fd-tma-light');
    }
  }

  function showTmaToast(message, tone) {
    var toast = $('tma-toast');
    if (!toast) return;
    toast.textContent = String(message || '');
    toast.className = 'tma-toast' + (tone === 'error' ? ' is-error' : tone === 'ok' ? ' is-ok' : '');
    toast.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(function () {
      toast.hidden = true;
    }, 3400);
  }

  function tmaApiFetch(url, options) {
    var rawMode = Boolean(options && options.rawResponse);
    if (rawMode) {
      var rawOpts = Object.assign({}, options || {});
      delete rawOpts.rawResponse;
      var rawHeaders = Object.assign({}, rawOpts.headers || {});
      if (typeof globalScope.withTenantHeaders === 'function') {
        rawHeaders = globalScope.withTenantHeaders(rawHeaders);
      }
      var rawTg = getTg();
      if (rawTg && typeof rawTg.initData === 'string' && rawTg.initData.length > 0 && !rawHeaders['X-Telegram-Init-Data']) {
        rawHeaders['X-Telegram-Init-Data'] = rawTg.initData;
      }
      rawOpts.headers = rawHeaders;
      if (typeof globalScope.authFetch === 'function') {
        return globalScope.authFetch(url, rawOpts);
      }
      return fetch(url, rawOpts);
    }
    if (typeof globalScope.apiFetch === 'function') {
      return globalScope.apiFetch(url, options).then(function (res) {
        var parsed = res && typeof res === 'object' ? res : { ok: false, status: 0, data: null };
        return {
          ok: Boolean(parsed.ok),
          status: Number(parsed.status) || 0,
          queued: Boolean(parsed.queued),
          idempotencyKey: parsed.idempotencyKey || '',
          errorMessage: parsed.errorMessage || '',
          data: parsed.data,
          json: function () {
            if (parsed.data !== undefined && parsed.data !== null) {
              return Promise.resolve(parsed.data);
            }
            if (parsed.queued) {
              return Promise.resolve({
                queued: true,
                idempotencyKey: parsed.idempotencyKey || '',
                message: parsed.errorMessage || 'Offline · queued for sync'
              });
            }
            return Promise.resolve({
              error: parsed.errorMessage || ('HTTP ' + (Number(parsed.status) || 0)),
              message: parsed.errorMessage || ('HTTP ' + (Number(parsed.status) || 0))
            });
          }
        };
      });
    }
    if (typeof globalScope.authFetch === 'function') {
      return globalScope.authFetch(url, options);
    }
    var opts = Object.assign({}, options || {});
    var headers = Object.assign({}, opts.headers || {});
    if (typeof globalScope.withTenantHeaders === 'function') {
      headers = globalScope.withTenantHeaders(headers);
    }
    var tg = getTg();
    if (tg && typeof tg.initData === 'string' && tg.initData.length > 0) {
      headers['X-Telegram-Init-Data'] = tg.initData;
    }
    opts.headers = headers;
    return fetch(url, opts);
  }

  function normalizeMatterId(raw) {
    var s = String(raw || '').trim();
    return MATTER_ID_RE.test(s) ? s : '';
  }

  function getTmaActiveMatterId() {
    var mid = normalizeMatterId(state.activeMatterId);
    if (mid) return mid;
    if (typeof globalScope.activeMatterId === 'function') {
      return normalizeMatterId(globalScope.activeMatterId()) || '';
    }
    return '';
  }

  function getTmaSyncStatus(syncStatusOverride) {
    var mid = getTmaActiveMatterId();
    if (!mid && syncStatusOverride && syncStatusOverride.matter_id) {
      mid = normalizeMatterId(syncStatusOverride.matter_id);
    }
    if (syncStatusOverride && (!mid || syncStatusOverride.matter_id === mid)) {
      return syncStatusOverride;
    }
    if (typeof globalScope.getSyncStatus === 'function') {
      return globalScope.getSyncStatus(mid || undefined);
    }
    return null;
  }

  function renderConflictUi(syncStatusOverride) {
    var banner = $('tma-conflict-banner');
    var bannerText = $('tma-conflict-banner-text');
    var conflictRow = $('tma-diag-conflict-row');
    var conflictVal = $('tma-diag-conflict');
    var statusReviewBtn = $('tma-btn-status-review-conflict');
    var queueEl = $('tma-diag-queue');

    var status = getTmaSyncStatus(syncStatusOverride);
    var mid = (status && status.matter_id) || getTmaActiveMatterId();
    var conflict = (status && status.conflict) || (mid && typeof globalScope.getMatterConflict === 'function' ? globalScope.getMatterConflict(mid) : null);
    var hasConflict = Boolean(conflict || (status && status.state === 'conflict'));
    var pendingCount = status ? (Number(status.pendingCount) || 0) : (mid && typeof globalScope.getPendingOutboxCount === 'function' ? globalScope.getPendingOutboxCount(mid) : 0);

    if (banner) {
      banner.hidden = !hasConflict;
      banner.dataset.conflictMatterId = hasConflict ? mid : '';
    }
    if (bannerText && hasConflict) {
      bannerText.textContent = (mid ? (mid + ' · ') : '') +
        (pendingCount > 0 ? (pendingCount + ' queued edit(s) conflict with newer server state.') : 'Local edits conflict with newer server state.');
    }
    if (conflictRow) {
      conflictRow.hidden = !hasConflict;
    }
    if (conflictVal) {
      conflictVal.textContent = hasConflict
        ? ('Review required' + (pendingCount > 0 ? (' (' + pendingCount + ' queued)') : ''))
        : 'None';
    }
    if (statusReviewBtn) {
      statusReviewBtn.hidden = !hasConflict;
    }
    if (queueEl && hasConflict) {
      queueEl.textContent = 'Conflict (' + pendingCount + ' pending) — review required';
    }
    return hasConflict;
  }

  function openTmaConflictModal(triggerEl, matterIdOverride) {
    var mid = normalizeMatterId(matterIdOverride) || getTmaActiveMatterId();
    if (typeof globalScope.openConflictResolutionModal !== 'function') {
      showTmaToast('Conflict review modal unavailable', 'error');
      return Promise.resolve({ action: 'unavailable', matterId: mid });
    }
    haptic('medium');
    return globalScope.openConflictResolutionModal({
      matterId: mid || undefined,
      triggerEl: triggerEl || null,
      onResolved: function (resolution) {
        if (resolution && resolution.action === 'accept_server' && resolution.state) {
          state.activeMatter = resolution.state;
          state.activeMatterId = resolution.state.matter_id || state.activeMatterId;
          state.selectedStage = normalizeStageKey(resolution.state.selectedStage || '00');
          renderPipelineView();
        }
        renderConflictUi();
        runDiagnostics();
      }
    });
  }

  function buildRouteWithMatter(route, matterId) {
    var mid = normalizeMatterId(matterId || state.activeMatterId);
    if (typeof globalScope.buildMatterUrl === 'function' && mid) {
      return globalScope.buildMatterUrl(route, mid);
    }
    if (!mid) return route;
    var sep = route.indexOf('?') >= 0 ? '&' : '?';
    return route + sep + 'matter=' + encodeURIComponent(mid) + '&matter_id=' + encodeURIComponent(mid);
  }

  function normalizeStageKey(stage) {
    var s = String(stage || '00').trim().toLowerCase();
    if (s === '03' || s === '03-m1') return '03-m1';
    if (s === '03-m2') return '03-m2';
    if (s === '01b') return '01';
    if (s === '02b') return '02';
    for (var i = 0; i < TMA_STAGES.length; i++) {
      if (TMA_STAGES[i].key === s) return s;
    }
    return '00';
  }

  function stageRouteFor(stageKey) {
    if (globalScope.STAGE_ROUTES && globalScope.STAGE_ROUTES[stageKey]) {
      return globalScope.STAGE_ROUTES[stageKey];
    }
    var fallback = {
      '00': '/stage_00_intake_router_canonical_json/code.html',
      '01': '/stage_01_build_solution_planner_01b/code.html',
      '02': '/stage_02_build_doc_executor_02b/code.html',
      '02c': '/stage_02c_pre_compile_qa_colab_status/code.html',
      '03-m1': '/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1',
      '03-m2': '/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2',
      '04': '/stage_04_drive_catalog_architect/code.html',
      '05': '/stage_05_self_improvement_architect/code.html'
    };
    return fallback[stageKey] || '/';
  }

  function updateDesktopLinks() {
    var mid = state.activeMatterId;
    var deskBtn = $('tma-btn-open-desktop');
    if (deskBtn) {
      deskBtn.href = buildRouteWithMatter('/', mid);
    }
    var brandBtn = $('tma-btn-open-branding');
    if (brandBtn) {
      brandBtn.href = buildRouteWithMatter('/branding.html', mid);
    }
    var stageBtn = $('tma-btn-open-stage-window');
    if (stageBtn) {
      stageBtn.href = buildRouteWithMatter(stageRouteFor(state.selectedStage), mid);
    }
    var headerSub = $('tma-header-matter');
    if (headerSub) {
      if (mid) {
        headerSub.textContent = mid + ' · Stage ' + state.selectedStage.toUpperCase();
      } else if (!isWhiteLabelSession()) {
        headerSub.textContent = 'FlightDeck Mobile Command';
      }
    }
  }

  function syncUrlState() {
    try {
      var params = new URLSearchParams(window.location.search || '');
      params.set('view', state.view);
      if (state.activeMatterId) {
        params.set('matter', state.activeMatterId);
        params.set('matter_id', state.activeMatterId);
      }
      var nextUrl = window.location.pathname + '?' + params.toString();
      if (window.history && typeof window.history.replaceState === 'function') {
        window.history.replaceState(null, '', nextUrl);
      }
    } catch (err) {
      console.warn('[tma] syncUrlState failed:', err);
    }
  }

  function syncTelegramChrome() {
    var tg = getTg();
    if (!tg || !state.inTelegram) return;

    // Wire BackButton: show on non-home views, return to previous view / home
    if (tg.BackButton) {
      try {
        if (state.view === 'home') {
          if (typeof tg.BackButton.hide === 'function') tg.BackButton.hide();
        } else {
          if (typeof tg.BackButton.show === 'function') tg.BackButton.show();
        }
      } catch (err) {
        console.warn('[tma] BackButton sync failed:', err);
      }
    }

    // Wire MainButton: context-sensitive primary action
    if (tg.MainButton) {
      try {
        if (state.view === 'intake') {
          if (typeof tg.MainButton.setText === 'function') tg.MainButton.setText('CREATE MATTER (STAGE 00)');
          if (typeof tg.MainButton.show === 'function') tg.MainButton.show();
        } else if (state.view === 'pipeline') {
          var meta = TMA_STAGES.find(function (s) { return s.key === state.selectedStage; }) || TMA_STAGES[0];
          if (typeof tg.MainButton.setText === 'function') tg.MainButton.setText(meta.actionLabel.toUpperCase());
          if (typeof tg.MainButton.show === 'function') tg.MainButton.show();
        } else if (state.view === 'status') {
          if (typeof tg.MainButton.setText === 'function') tg.MainButton.setText('REFRESH HEALTH CHECK');
          if (typeof tg.MainButton.show === 'function') tg.MainButton.show();
        } else {
          if (typeof tg.MainButton.setText === 'function') tg.MainButton.setText('+ NEW MATTER (STAGE 00)');
          if (typeof tg.MainButton.show === 'function') tg.MainButton.show();
        }
      } catch (err) {
        console.warn('[tma] MainButton sync failed:', err);
      }
    }
  }

  function switchView(nextView, opts) {
    var o = opts || {};
    var normalized = String(nextView || 'home').toLowerCase();
    if (normalized === 'matter') normalized = 'pipeline';
    if (['home', 'pipeline', 'intake', 'status'].indexOf(normalized) === -1) {
      normalized = 'home';
    }
    if (!o.skipHistory && state.view && state.view !== normalized) {
      state.viewHistory.push(state.view);
    }
    state.view = normalized;

    ['home', 'pipeline', 'intake', 'status'].forEach(function (v) {
      var section = $('tma-view-' + v);
      if (section) section.hidden = (v !== normalized);
    });

    document.querySelectorAll('.tma-tab[data-view]').forEach(function (btn) {
      var active = btn.dataset.view === normalized;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', String(active));
    });

    if (!o.silent) haptic('light');
    updateDesktopLinks();
    syncUrlState();
    syncTelegramChrome();

    if (normalized === 'home') {
      loadMatters();
    } else if (normalized === 'pipeline') {
      renderPipelineView();
      if (state.activeMatterId) {
        loadMatterDetail(state.activeMatterId);
      }
    } else if (normalized === 'intake') {
      renderIntakeControls();
    } else if (normalized === 'status') {
      runDiagnostics();
    }
  }

  function renderMattersList() {
    var listEl = $('tma-matters-list');
    var countEl = $('tma-matters-count');
    if (!listEl) return;
    listEl.textContent = '';

    var matters = Array.isArray(state.matters) ? state.matters : [];
    if (countEl) countEl.textContent = matters.length + ' active';

    if (!matters.length) {
      var empty = document.createElement('div');
      empty.className = 'tma-mono tma-muted';
      empty.textContent = 'No active matters yet. Tap "+ New Matter (Stage 00)" to create one.';
      listEl.appendChild(empty);
      return;
    }

    matters.forEach(function (m) {
      var mid = m.matter_id || '';
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tma-matter-item' + (mid === state.activeMatterId ? ' is-selected' : '');
      btn.dataset.matterId = mid;

      var meta = document.createElement('div');
      meta.className = 'tma-matter-meta';

      var idEl = document.createElement('span');
      idEl.className = 'tma-matter-id';
      idEl.textContent = mid;

      var nameEl = document.createElement('span');
      nameEl.className = 'tma-matter-name';
      nameEl.textContent = m.nickname || m.intake_summary || 'Untitled Matter';

      var subEl = document.createElement('span');
      subEl.className = 'tma-matter-sub';
      subEl.textContent = (m.entity || 'SpatialOps') + ' · ' + (m.isolated ? 'CLIENT-ISOLATED' : 'INTERNAL');

      meta.appendChild(idEl);
      meta.appendChild(nameEl);
      meta.appendChild(subEl);

      var stageBadge = document.createElement('span');
      stageBadge.className = 'tma-badge tma-badge-internal';
      stageBadge.textContent = 'STG ' + String(m.selectedStage || '00').toUpperCase();

      btn.appendChild(meta);
      btn.appendChild(stageBadge);

      btn.addEventListener('click', function () {
        haptic('light');
        if (state.activeMatterId !== mid) {
          state.showAllFiles = false;
        }
        state.activeMatterId = mid;
        state.activeMatter = m;
        state.selectedStage = normalizeStageKey(m.selectedStage || '00');
        updateDesktopLinks();
        switchView('pipeline');
      });

      listEl.appendChild(btn);
    });
  }

  function loadMatters() {
    var listEl = $('tma-matters-list');
    var countEl = $('tma-matters-count');
    return tmaApiFetch('/api/matters?limit=20')
      .then(function (r) {
        if (!r.ok) {
          var httpErr = new Error('HTTP ' + r.status);
          httpErr.status = r.status;
          throw httpErr;
        }
        return r.json();
      })
      .then(function (data) {
        var list = Array.isArray(data)
          ? data
          : (Array.isArray(data && data.items)
              ? data.items
              : (Array.isArray(data && data.matters) ? data.matters : []));
        state.matters = list;
        if (!state.activeMatterId && list.length > 0) {
          state.activeMatterId = list[0].matter_id || '';
          state.activeMatter = list[0];
          state.selectedStage = normalizeStageKey(list[0].selectedStage || '00');
        } else if (state.activeMatterId) {
          var found = list.find(function (m) { return m.matter_id === state.activeMatterId; });
          if (found) {
            state.activeMatter = found;
          }
        }
        updateDesktopLinks();
        renderMattersList();
        renderMatterSelectOptions();
        renderConflictUi();
        return list;
      })
      .catch(function (err) {
        console.warn('[tma] loadMatters failed:', err);
        var errStatus = err && typeof err.status === 'number' ? err.status : 0;
        var isAuthErr = errStatus === 401 || errStatus === 403 || /\bHTTP\s+(401|403)\b/.test(String((err && err.message) || ''));
        if (countEl && !state.matters.length) {
          countEl.textContent = isAuthErr ? 'Auth required' : 'Unavailable';
        }
        if (listEl && !state.matters.length) {
          listEl.textContent = '';
          var msg = document.createElement('div');
          msg.className = 'tma-mono tma-muted';
          msg.textContent = isAuthErr
            ? 'Authentication required to load matters (' + (err && err.message ? err.message : 'HTTP 403') + '). Check Diagnostics tab.'
            : 'Unable to load matters (' + ((err && err.message) || 'offline') + '). Check Diagnostics tab.';
          listEl.appendChild(msg);
        }
        return [];
      });
  }

  function renderMatterSelectOptions() {
    var sel = $('tma-pipeline-matter-select');
    if (!sel) return;
    sel.textContent = '';
    if (!state.matters.length) {
      var emptyOpt = document.createElement('option');
      emptyOpt.value = '';
      emptyOpt.textContent = 'No matters available';
      sel.appendChild(emptyOpt);
      return;
    }
    state.matters.forEach(function (m) {
      var opt = document.createElement('option');
      opt.value = m.matter_id || '';
      opt.textContent = (m.matter_id || '') + ' — ' + (m.nickname || m.entity || 'Matter');
      if (m.matter_id === state.activeMatterId) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  function loadMatterDetail(matterId) {
    var mid = normalizeMatterId(matterId);
    if (!mid) return Promise.resolve(null);
    return Promise.all([
      tmaApiFetch('/api/state?matter_id=' + encodeURIComponent(mid))
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; }),
      tmaApiFetch('/api/stage02/files?matter_id=' + encodeURIComponent(mid))
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; })
    ]).then(function (results) {
      var remote = results[0];
      var fileData = results[1];
      if (remote && remote.matter_id) {
        state.activeMatter = remote;
        state.activeMatterId = remote.matter_id;
      }
      state.files = Array.isArray(fileData && fileData.files) ? fileData.files : [];
      renderPipelineView();
      renderConflictUi();
      return remote;
    });
  }

  function renderPipelineView() {
    renderMatterSelectOptions();
    var m = state.activeMatter || {};
    var gates = m.gates || {};
    var entityBadge = $('tma-pipeline-entity-badge');
    var isoBadge = $('tma-pipeline-iso-badge');
    var titleEl = $('tma-pipeline-matter-title');
    if (titleEl) {
      titleEl.textContent = m.matter_id ? (m.matter_id + (m.nickname ? ' · ' + m.nickname : '')) : 'Select or create a matter';
    }
    if (entityBadge) {
      entityBadge.textContent = m.entity || 'SpatialOps';
    }
    if (isoBadge) {
      var isIso = m.isolated !== false;
      isoBadge.textContent = isIso ? 'CLIENT-ISOLATED' : 'INTERNAL';
      isoBadge.className = 'tma-badge ' + (isIso ? 'tma-badge-isolated' : 'tma-badge-internal');
    }

    // Render stage stepper buttons
    var stepper = $('tma-stage-stepper');
    if (stepper) {
      stepper.textContent = '';
      TMA_STAGES.forEach(function (stg) {
        var btn = document.createElement('button');
        btn.type = 'button';
        var verdict = String(gates[stg.key] || '').toUpperCase();
        var cleared = Boolean(verdict && !verdict.includes('HOLD') && !verdict.includes('QUARANTINE') && verdict !== 'UNAPPROVED');
        btn.className = 'tma-stage-btn' + (state.selectedStage === stg.key ? ' is-active' : '') + (cleared ? ' is-cleared' : '');
        btn.dataset.stageKey = stg.key;

        var lbl = document.createElement('span');
        lbl.textContent = stg.short;

        var gateEl = document.createElement('span');
        gateEl.className = 'tma-stage-gate';
        gateEl.textContent = verdict || 'OPEN';

        btn.appendChild(lbl);
        btn.appendChild(gateEl);

        btn.addEventListener('click', function () {
          haptic('light');
          state.selectedStage = stg.key;
          renderPipelineView();
          syncTelegramChrome();
          updateDesktopLinks();
        });

        stepper.appendChild(btn);
      });
    }

    // Update Prev / Next stage buttons
    var idx = TMA_STAGES.findIndex(function (s) { return s.key === state.selectedStage; });
    var prevBtn = $('tma-btn-prev-stage');
    var nextBtn = $('tma-btn-next-stage');
    if (prevBtn) {
      prevBtn.disabled = idx <= 0;
      prevBtn.textContent = idx > 0 ? ('← ' + TMA_STAGES[idx - 1].short) : '← Start';
    }
    if (nextBtn) {
      nextBtn.disabled = idx < 0 || idx >= TMA_STAGES.length - 1;
      nextBtn.textContent = (idx >= 0 && idx < TMA_STAGES.length - 1) ? (TMA_STAGES[idx + 1].short + ' →') : 'End →';
    }

    // Stage action panel
    var activeMeta = TMA_STAGES[idx] || TMA_STAGES[0];
    var actionTitle = $('tma-stage-action-title');
    var actionBtn = $('tma-btn-run-stage-action');
    var notesInput = $('tma-stage-action-notes');
    if (actionTitle) actionTitle.textContent = activeMeta.label;
    if (actionBtn) actionBtn.textContent = activeMeta.actionLabel;
    if (notesInput && !notesInput.value && m.intake_summary) {
      notesInput.placeholder = 'Optional note / scope update for ' + activeMeta.short + '...';
    }

    // Deliverables list
    var filesWrap = $('tma-deliverables-list');
    if (filesWrap) {
      filesWrap.textContent = '';
      if (!state.files.length) {
        var none = document.createElement('div');
        none.className = 'tma-mono tma-muted';
        none.textContent = 'No deliverables generated yet. Run Stage 02 Build or 02c Docs compile.';
        filesWrap.appendChild(none);
      } else {
        var visibleFiles = state.showAllFiles ? state.files : state.files.slice(0, DELIVERABLE_PREVIEW_LIMIT);
        visibleFiles.forEach(function (f) {
          var fname = typeof f === 'string' ? f : (f.name || f.filename || '');
          if (!fname) return;
          var row = document.createElement('div');
          row.className = 'tma-file-row';

          var nameSpan = document.createElement('span');
          nameSpan.className = 'tma-file-name';
          nameSpan.textContent = fname;

          var dlBtn = document.createElement('button');
          dlBtn.type = 'button';
          dlBtn.className = 'tma-btn tma-btn-compact';
          dlBtn.dataset.deliverableName = fname;
          dlBtn.textContent = fname.toLowerCase().endsWith('.pdf') ? 'PDF' : 'Open';
          dlBtn.addEventListener('click', function () {
            downloadDeliverable(fname, dlBtn);
          });

          row.appendChild(nameSpan);
          row.appendChild(dlBtn);
          filesWrap.appendChild(row);
        });

        if (state.files.length > DELIVERABLE_PREVIEW_LIMIT) {
          var remainingCount = state.files.length - DELIVERABLE_PREVIEW_LIMIT;
          var toggleBtn = document.createElement('button');
          toggleBtn.id = 'tma-btn-toggle-deliverables';
          toggleBtn.type = 'button';
          toggleBtn.className = 'tma-btn tma-btn-compact tma-btn-full';
          toggleBtn.textContent = state.showAllFiles
            ? 'Show Fewer Deliverables'
            : ('Show All ' + state.files.length + ' Deliverables (' + remainingCount + ' more)');
          toggleBtn.addEventListener('click', function () {
            haptic('light');
            state.showAllFiles = !state.showAllFiles;
            renderPipelineView();
          });
          filesWrap.appendChild(toggleBtn);
        }
      }
    }

    updateDesktopLinks();
  }

  function downloadDeliverable(fname, triggerBtn) {
    var mid = normalizeMatterId(state.activeMatterId);
    if (!mid || !fname) {
      showTmaToast('Select a matter deliverable to download', 'error');
      return Promise.resolve();
    }
    var rawUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(fname) + '&download=1';
    var fileUrl = typeof globalScope.withTenantUrl === 'function' ? globalScope.withTenantUrl(rawUrl) : rawUrl;
    var origLabel = triggerBtn ? triggerBtn.textContent : '';
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = 'Loading…';
    }
    haptic('light');

    return tmaApiFetch(fileUrl, { method: 'GET', rawResponse: true })
      .then(function (res) {
        if (!res || !res.ok) {
          throw new Error('HTTP ' + (res ? res.status : 'network'));
        }
        if (typeof res.blob === 'function') {
          return res.blob();
        }
        if (typeof res.text === 'function') {
          return res.text().then(function (txt) {
            return typeof Blob === 'function' ? new Blob([txt]) : { text: txt };
          });
        }
        return null;
      })
      .then(function (blob) {
        if (!blob) {
          throw new Error('Empty file response');
        }
        if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function' && typeof document !== 'undefined' && document.body) {
          var objectUrl = URL.createObjectURL(blob);
          var anchor = document.createElement('a');
          anchor.href = objectUrl;
          anchor.download = fname;
          anchor.style.display = 'none';
          document.body.appendChild(anchor);
          if (typeof anchor.click === 'function') {
            anchor.click();
          }
          if (anchor.parentElement && typeof anchor.parentElement.removeChild === 'function') {
            anchor.parentElement.removeChild(anchor);
          }
          setTimeout(function () {
            try {
              if (typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(objectUrl);
            } catch (err) {
              console.warn('[tma] revokeObjectURL failed:', err);
            }
          }, 1500);
        }
        showTmaToast('Downloaded ' + fname, 'ok');
        return true;
      })
      .catch(function (err) {
        console.warn('[tma] deliverable download failed:', err);
        showTmaToast('Download failed: ' + (err && err.message ? err.message : 'network error'), 'error');
        return false;
      })
      .finally(function () {
        if (triggerBtn) {
          triggerBtn.disabled = false;
          triggerBtn.textContent = origLabel || (fname.toLowerCase().endsWith('.pdf') ? 'PDF' : 'Open');
        }
      });
  }

  function runCurrentStageAction() {
    var mid = normalizeMatterId(state.activeMatterId);
    if (!mid) {
      showTmaToast('Select or create a matter first', 'error');
      return Promise.resolve();
    }
    var notesEl = $('tma-stage-action-notes');
    var notes = notesEl ? notesEl.value.trim() : '';
    var btn = $('tma-btn-run-stage-action');
    var stg = state.selectedStage;
    var activeMeta = TMA_STAGES.find(function (s) { return s.key === stg; }) || TMA_STAGES[0];
    var origBtnText = btn ? btn.textContent : activeMeta.actionLabel;
    var tg = getTg();
    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Running ' + activeMeta.short + '…';
    }
    if (tg && tg.MainButton && typeof tg.MainButton.showProgress === 'function') {
      try {
        tg.MainButton.showProgress(true);
      } catch (err) {
        console.warn('[tma] MainButton.showProgress failed:', err);
      }
    }
    haptic('light');

    var reqPromise;
    if (stg === '00') {
      reqPromise = tmaApiFetch('/api/state', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          matter_id: mid,
          selectedStage: '01',
          intake_summary: notes || (state.activeMatter && state.activeMatter.intake_summary) || '',
          gates: { '00': 'LOCKED' }
        })
      });
    } else if (stg === '01') {
      reqPromise = tmaApiFetch('/api/stage01/lock_specs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          matter_id: mid,
          questions: [],
          voice_prompt: notes || 'Locked via Telegram Mini App',
          notes: notes || 'Pre-work specs locked from TMA'
        })
      });
    } else if (stg === '02') {
      reqPromise = tmaApiFetch('/api/stage02/generate', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: mid, kind: 'spec', notes: notes })
      });
    } else if (stg === '02c') {
      reqPromise = tmaApiFetch('/api/stage02c/compile', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: mid })
      });
    } else if (stg === '03-m1') {
      var approvePayload = { matter_id: mid };
      if (state.activeMatter) {
        if (state.activeMatter.pricing_tier) approvePayload.pricing_tier = state.activeMatter.pricing_tier;
        if (state.activeMatter.full_value_usd != null) approvePayload.full_value_usd = state.activeMatter.full_value_usd;
        if (state.activeMatter.overhead_floor_usd != null) approvePayload.overhead_floor_usd = state.activeMatter.overhead_floor_usd;
        if (state.activeMatter.quote_usd != null) approvePayload.quote_usd = state.activeMatter.quote_usd;
      }
      if (notes) approvePayload.event = notes;
      reqPromise = tmaApiFetch('/api/stage03m1/approve', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(approvePayload)
      });
    } else if (stg === '03-m2') {
      var invoicePayload = { matter_id: mid };
      if (state.activeMatter) {
        if (state.activeMatter.pricing_tier) invoicePayload.pricing_tier = state.activeMatter.pricing_tier;
        if (state.activeMatter.full_value_usd != null) invoicePayload.full_value_usd = state.activeMatter.full_value_usd;
        if (state.activeMatter.overhead_floor_usd != null) invoicePayload.overhead_floor_usd = state.activeMatter.overhead_floor_usd;
        if (state.activeMatter.quote_usd != null) invoicePayload.quote_usd = state.activeMatter.quote_usd;
      }
      if (notes) invoicePayload.notes = notes;
      reqPromise = tmaApiFetch('/api/stage03m2/invoice', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(invoicePayload)
      });
    } else if (stg === '04') {
      reqPromise = tmaApiFetch('/api/stage04/commit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: mid, notes: notes })
      });
    } else {
      reqPromise = tmaApiFetch('/api/rsi/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: mid, mode: 'audit' })
      });
    }

    return reqPromise
      .then(function (r) {
        if (r && r.queued) {
          showTmaToast(r.errorMessage || 'Offline · queued for sync', 'ok');
          return null;
        }
        return r.json().catch(function (err) {
          console.warn('[tma] stage action response json parse failed:', err);
          return {};
        }).then(function (data) {
          if (!r.ok) {
            throw new Error((data && (data.message || data.error)) || ('HTTP ' + r.status));
          }
          showTmaToast('Stage ' + stg.toUpperCase() + ' action completed for ' + mid, 'ok');
          if (notesEl) notesEl.value = '';
          return loadMatterDetail(mid);
        });
      })
      .catch(function (err) {
        showTmaToast('Stage action failed: ' + err.message, 'error');
      })
      .finally(function () {
        if (btn) {
          btn.disabled = false;
          btn.textContent = origBtnText || activeMeta.actionLabel;
        }
        if (tg && tg.MainButton && typeof tg.MainButton.hideProgress === 'function') {
          try {
            tg.MainButton.hideProgress();
          } catch (err) {
            console.warn('[tma] MainButton.hideProgress failed:', err);
          }
        }
      });
  }

  function triggerReinject() {
    var mid = normalizeMatterId(state.activeMatterId);
    if (!mid) {
      showTmaToast('Select a matter before reinjecting', 'error');
      return Promise.resolve();
    }
    var btn = $('tma-btn-reinject');
    if (btn) btn.disabled = true;
    haptic('light');

    return tmaApiFetch('/api/matters/' + encodeURIComponent(mid) + '/reinject', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ matter_id: mid, source: 'telegram-mini-app' })
    })
      .then(function (r) {
        if (r && r.queued) {
          showTmaToast(r.errorMessage || 'Offline · queued for sync', 'ok');
          return null;
        }
        return r.json().catch(function () { return {}; }).then(function (data) {
          if (!r.ok) {
            throw new Error((data && (data.message || data.error)) || ('HTTP ' + r.status));
          }
          showTmaToast('Reinject triggered for ' + mid, 'ok');
          return loadMatterDetail(mid);
        });
      })
      .catch(function (err) {
        showTmaToast('Reinject: ' + err.message, 'error');
      })
      .finally(function () {
        if (btn) btn.disabled = false;
      });
  }

  function renderIntakeControls() {
    var grid = $('tma-entity-grid');
    var wlActive = isWhiteLabelSession();
    var entitiesToShow = wlActive
      ? TMA_ENTITIES.filter(function (ent) {
          if (globalScope.FlightDeckBranding && typeof globalScope.FlightDeckBranding.containsParentBrand === 'function') {
            return !globalScope.FlightDeckBranding.containsParentBrand(ent.value);
          }
          return ent.defaultIsolated;
        })
      : TMA_ENTITIES;

    if (wlActive && !entitiesToShow.some(function (e) { return e.value === state.intakeEntity; })) {
      state.intakeEntity = entitiesToShow.length ? entitiesToShow[0].value : 'FieldIT-WhiteLabel';
    }

    if (grid) {
      grid.textContent = '';
      entitiesToShow.forEach(function (ent) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'tma-entity-btn' + (state.intakeEntity === ent.value ? ' is-active' : '');
        btn.dataset.entity = ent.value;

        var title = document.createElement('span');
        title.textContent = ent.label;

        var sub = document.createElement('span');
        sub.className = 'tma-entity-sub';
        sub.textContent = ent.sub;

        btn.appendChild(title);
        btn.appendChild(sub);

        btn.addEventListener('click', function () {
          haptic('light');
          state.intakeEntity = ent.value;
          if (ent.defaultIsolated) {
            state.intakeIsolated = true;
          }
          renderIntakeControls();
        });

        grid.appendChild(btn);
      });
    }

    var isoBadge = $('tma-intake-iso-badge');
    var isoToggle = $('tma-btn-toggle-isolation');
    var forcedIso = isForcedIsolatedEntity(state.intakeEntity) || state.intakeWorkOrderMode;
    if (forcedIso) {
      state.intakeIsolated = true;
    }
    if (isoBadge) {
      isoBadge.textContent = state.intakeIsolated ? 'CLIENT-ISOLATED' : 'INTERNAL';
      isoBadge.className = 'tma-badge ' + (state.intakeIsolated ? 'tma-badge-isolated' : 'tma-badge-internal');
    }
    if (isoToggle) {
      isoToggle.disabled = forcedIso;
      isoToggle.textContent = forcedIso
        ? 'Isolation Locked (Client / FieldIT)'
        : (state.intakeIsolated ? 'Switch to INTERNAL' : 'Switch to CLIENT-ISOLATED');
    }
  }

  function submitNewMatter(evt) {
    if (evt && typeof evt.preventDefault === 'function') evt.preventDefault();
    var titleInput = $('tma-intake-title');
    var scopeInput = $('tma-intake-scope');
    var submitBtn = $('tma-btn-submit-intake');

    var nickname = titleInput ? titleInput.value.trim() : '';
    var scope = scopeInput ? scopeInput.value.trim() : '';
    if (!nickname && !scope) {
      showTmaToast('Enter a matter title or scope brief', 'error');
      return Promise.resolve();
    }

    if (submitBtn) submitBtn.disabled = true;
    haptic('light');

    var payload = {
      entity: state.intakeEntity,
      isolated: isForcedIsolatedEntity(state.intakeEntity) ? true : Boolean(state.intakeIsolated),
      nickname: nickname || (state.intakeWorkOrderMode ? 'FieldIT Work Order (00b)' : 'New Matter'),
      intake_summary: scope || nickname,
      selectedStage: '00'
    };

    return tmaApiFetch('/api/matters', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    })
      .then(function (r) {
        if (r && r.queued) {
          showTmaToast(r.errorMessage || 'Offline · queued for sync', 'ok');
          return null;
        }
        return r.json().catch(function () { return {}; }).then(function (data) {
          if (!r.ok) {
            throw new Error((data && (data.message || data.error)) || ('HTTP ' + r.status));
          }
          var createdId = (data && data.matter_id) || (data && data.matter && data.matter.matter_id) || '';
          if (titleInput) titleInput.value = '';
          if (scopeInput) scopeInput.value = '';
          state.intakeWorkOrderMode = false;
          if (createdId) {
            state.activeMatterId = createdId;
            state.selectedStage = '00';
          }
          showTmaToast('Created ' + (createdId || 'new matter') + ' in Stage 00', 'ok');
          return loadMatters().then(function () {
            switchView('pipeline');
          });
        });
      })
      .catch(function (err) {
        showTmaToast('Intake failed: ' + err.message, 'error');
      })
      .finally(function () {
        if (submitBtn) submitBtn.disabled = false;
      });
  }

  function runDiagnostics() {
    var apiEl = $('tma-diag-api');
    var authEl = $('tma-diag-auth');
    var tgEl = $('tma-diag-telegram');
    var queueEl = $('tma-diag-queue');
    var helpCard = $('tma-troubleshoot-card');

    var tg = getTg();
    var hasInit = Boolean(tg && typeof tg.initData === 'string' && tg.initData.length > 0);
    if (tgEl) {
      var userObj = tg && tg.initDataUnsafe && tg.initDataUnsafe.user;
      var uname = userObj ? ('@' + (userObj.username || userObj.first_name || userObj.id)) : '';
      tgEl.textContent = state.inTelegram
        ? ('Active (' + (tg.platform || 'telegram') + (uname ? ' · ' + uname : '') + ')')
        : 'Preview / Desktop Browser Mode';
    }
    if (helpCard) {
      helpCard.hidden = state.inTelegram && hasInit;
    }

    var hasConflict = renderConflictUi();
    if (!hasConflict) {
      if (typeof globalScope.getPendingMutationCount === 'function') {
        globalScope.getPendingMutationCount()
          .then(function (cnt) {
            var mid = getTmaActiveMatterId();
            var outboxCnt = (mid && typeof globalScope.getPendingOutboxCount === 'function')
              ? globalScope.getPendingOutboxCount(mid)
              : 0;
            var total = (Number(cnt) || 0) + (Number(outboxCnt) || 0);
            if (!renderConflictUi() && queueEl) {
              queueEl.textContent = total > 0 ? (total + ' pending offline') : '0 pending (Synced)';
            }
          })
          .catch(function (err) {
            console.warn('[tma] getPendingMutationCount failed:', err);
            if (queueEl) queueEl.textContent = '0 pending';
          });
      } else if (queueEl) {
        queueEl.textContent = '0 pending';
      }
    }

    return Promise.all([
      tmaApiFetch('/api/health?refresh=1')
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, status: r.status, data: d }; }); })
        .catch(function (err) { return { ok: false, status: 0, error: err.message }; }),
      tmaApiFetch('/api/auth/whoami')
        .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, status: r.status, data: d }; }); })
        .catch(function (err) { return { ok: false, status: 0, error: err.message }; })
    ]).then(function (res) {
      var h = res[0];
      var w = res[1];
      state.health = h;
      state.whoami = w;

      if (apiEl) {
        apiEl.textContent = h.ok
          ? ('OK · ' + (h.data && h.data.status ? h.data.status : 'healthy'))
          : ('Error (' + (h.status || h.error || 'unreachable') + ')');
      }
      if (authEl) {
        if (w.ok && w.data) {
          authEl.textContent = (w.data.auth_method || 'verified') + ' · ' + (w.data.user_id || w.data.role || 'operator');
        } else {
          authEl.textContent = 'Unauthenticated (' + (w.status || 'check Telegram initData') + ')';
        }
      }
    });
  }

  function bindEvents() {
    document.querySelectorAll('.tma-tab[data-view]').forEach(function (tab) {
      tab.addEventListener('click', function () {
        switchView(tab.dataset.view);
      });
    });

    var newBtn = $('tma-btn-new-matter');
    if (newBtn) {
      newBtn.addEventListener('click', function () {
        state.intakeWorkOrderMode = false;
        state.intakeEntity = 'SpatialOps';
        state.intakeIsolated = true;
        switchView('intake');
      });
    }

    var woBtn = $('tma-btn-fieldit-wo');
    if (woBtn) {
      woBtn.addEventListener('click', function () {
        state.intakeWorkOrderMode = true;
        state.intakeEntity = 'FieldIT-WhiteLabel';
        state.intakeIsolated = true;
        var titleEl = $('tma-intake-title');
        if (titleEl && !titleEl.value) {
          titleEl.value = 'FieldIT Work Order (00b)';
        }
        switchView('intake');
      });
    }

    var healthBtn = $('tma-btn-health');
    if (healthBtn) {
      healthBtn.addEventListener('click', function () {
        switchView('status');
      });
    }

    var matterSel = $('tma-pipeline-matter-select');
    if (matterSel) {
      matterSel.addEventListener('change', function () {
        var mid = normalizeMatterId(matterSel.value);
        if (mid) {
          if (state.activeMatterId !== mid) {
            state.showAllFiles = false;
          }
          state.activeMatterId = mid;
          loadMatterDetail(mid);
          syncUrlState();
        }
      });
    }

    var prevBtn = $('tma-btn-prev-stage');
    if (prevBtn) {
      prevBtn.addEventListener('click', function () {
        var idx = TMA_STAGES.findIndex(function (s) { return s.key === state.selectedStage; });
        if (idx > 0) {
          haptic('light');
          state.selectedStage = TMA_STAGES[idx - 1].key;
          renderPipelineView();
          syncTelegramChrome();
        }
      });
    }

    var nextBtn = $('tma-btn-next-stage');
    if (nextBtn) {
      nextBtn.addEventListener('click', function () {
        var idx = TMA_STAGES.findIndex(function (s) { return s.key === state.selectedStage; });
        if (idx >= 0 && idx < TMA_STAGES.length - 1) {
          haptic('light');
          state.selectedStage = TMA_STAGES[idx + 1].key;
          renderPipelineView();
          syncTelegramChrome();
        }
      });
    }

    var runStageBtn = $('tma-btn-run-stage-action');
    if (runStageBtn) {
      runStageBtn.addEventListener('click', runCurrentStageAction);
    }

    var reinjectBtn = $('tma-btn-reinject');
    if (reinjectBtn) {
      reinjectBtn.addEventListener('click', triggerReinject);
    }

    var refreshFilesBtn = $('tma-btn-refresh-files');
    if (refreshFilesBtn) {
      refreshFilesBtn.addEventListener('click', function () {
        haptic('light');
        if (state.activeMatterId) {
          loadMatterDetail(state.activeMatterId).then(function () {
            showTmaToast('Deliverables refreshed', 'ok');
          });
        }
      });
    }

    var isoToggle = $('tma-btn-toggle-isolation');
    if (isoToggle) {
      isoToggle.addEventListener('click', function () {
        if (isForcedIsolatedEntity(state.intakeEntity) || state.intakeWorkOrderMode) return;
        haptic('light');
        state.intakeIsolated = !state.intakeIsolated;
        renderIntakeControls();
      });
    }

    var intakeForm = $('tma-intake-form');
    if (intakeForm) {
      intakeForm.addEventListener('submit', submitNewMatter);
    }

    var diagBtn = $('tma-btn-run-diag');
    if (diagBtn) {
      diagBtn.addEventListener('click', function () {
        haptic('light');
        runDiagnostics().then(function () {
          showTmaToast('Diagnostics refreshed', 'ok');
        });
      });
    }

    var reviewBannerBtn = $('tma-btn-review-conflict');
    if (reviewBannerBtn) {
      reviewBannerBtn.addEventListener('click', function () {
        openTmaConflictModal(reviewBannerBtn);
      });
    }

    var reviewStatusBtn = $('tma-btn-status-review-conflict');
    if (reviewStatusBtn) {
      reviewStatusBtn.addEventListener('click', function () {
        openTmaConflictModal(reviewStatusBtn);
      });
    }

    var syncBtn = $('tma-btn-sync-queue');
    if (syncBtn) {
      syncBtn.addEventListener('click', function () {
        haptic('light');
        var mid = getTmaActiveMatterId();
        var existingConflict = mid && typeof globalScope.getMatterConflict === 'function'
          ? globalScope.getMatterConflict(mid)
          : null;
        if (existingConflict) {
          renderConflictUi();
          openTmaConflictModal(syncBtn);
          return;
        }

        var flushPromise = (mid && typeof globalScope.flushOutbox === 'function' && typeof globalScope.getPendingOutboxCount === 'function' && globalScope.getPendingOutboxCount(mid) > 0)
          ? globalScope.flushOutbox(mid, { bypassBackoff: true })
          : Promise.resolve({ status: 'synced', remaining: 0 });

        var replayPromise = typeof globalScope.replayOfflineQueue === 'function'
          ? globalScope.replayOfflineQueue()
          : Promise.resolve({ replayed: 0, droppedAuth: 0, droppedClientError: 0, conflicts: 0, remaining: 0 });

        Promise.all([flushPromise, replayPromise])
          .then(function (results) {
            var flushRes = results[0] || {};
            var replayRes = results[1] || {};
            var replayConflicts = Number(replayRes.conflicts) || 0;
            var conflictMid = (replayRes && replayRes.conflictMatterId) || mid;
            var activeConflict = conflictMid && typeof globalScope.getMatterConflict === 'function'
              ? globalScope.getMatterConflict(conflictMid)
              : null;
            renderConflictUi();
            if ((flushRes && flushRes.status === 'conflict') || replayConflicts > 0 || activeConflict) {
              openTmaConflictModal(syncBtn, conflictMid);
              runDiagnostics();
              return;
            }
            var droppedAuth = Number(replayRes.droppedAuth) || 0;
            var droppedClientError = Number(replayRes.droppedClientError) || 0;
            var flushRemaining = Number(flushRes.remaining) || 0;
            var replayRemaining = Number(replayRes.remaining) || 0;
            var totalRemaining = flushRemaining + replayRemaining;
            if (droppedAuth > 0 || droppedClientError > 0) {
              var issueParts = [];
              if (droppedAuth > 0) issueParts.push(droppedAuth + ' dropped (auth required)');
              if (droppedClientError > 0) issueParts.push(droppedClientError + ' rejected by server');
              if (totalRemaining > 0) issueParts.push(totalRemaining + ' remaining');
              showTmaToast('Sync failed: ' + issueParts.join(', '), 'error');
              runDiagnostics();
              return;
            }
            if ((flushRes && (flushRes.status === 'offline' || flushRes.status === 'pending')) || totalRemaining > 0) {
              showTmaToast(
                'Sync incomplete — ' + (totalRemaining > 0 ? (totalRemaining + ' edit(s)') : 'edits') + ' remain queued offline',
                'error'
              );
              runDiagnostics();
              return;
            }
            showTmaToast('Offline queue synced', 'ok');
            runDiagnostics();
          })
          .catch(function (err) {
            console.warn('[tma] queue sync failed:', err);
            showTmaToast('Queue sync failed: ' + (err && err.message ? err.message : 'network error'), 'error');
            runDiagnostics();
          });
      });
    }
  }

  function initTmaApp() {
    var tg = getTg();
    state.inTelegram = isTelegramHost(tg);

    if (tg) {
      try { if (typeof tg.ready === 'function') tg.ready(); } catch (_) { /* noop */ }
      try { if (typeof tg.expand === 'function') tg.expand(); } catch (_) { /* noop */ }
      applyTelegramTheme(tg);
      try {
        if (typeof tg.onEvent === 'function') {
          tg.onEvent('themeChanged', function () { applyTelegramTheme(tg); });
        }
      } catch (_) { /* noop */ }

      if (tg.BackButton && typeof tg.BackButton.onClick === 'function') {
        tg.BackButton.onClick(function () {
          var prev = state.viewHistory.pop() || 'home';
          switchView(prev, { skipHistory: true });
        });
      }

      if (tg.MainButton && typeof tg.MainButton.onClick === 'function') {
        tg.MainButton.onClick(function () {
          if (state.view === 'intake') {
            submitNewMatter();
          } else if (state.view === 'pipeline') {
            runCurrentStageAction();
          } else if (state.view === 'status') {
            runDiagnostics();
          } else {
            switchView('intake');
          }
        });
      }
    }

    var modePill = $('tma-mode-pill');
    var previewBanner = $('tma-preview-banner');
    if (modePill) {
      modePill.classList.toggle('is-telegram', state.inTelegram);
      var pillText = $('tma-mode-pill-text');
      if (pillText) {
        pillText.textContent = state.inTelegram ? 'TELEGRAM TMA' : 'PREVIEW MODE';
      }
    }
    if (previewBanner) {
      previewBanner.hidden = state.inTelegram;
    }

    // Parse deep-link query params (?view=...&matter=MAT-...)
    var params = new URLSearchParams(window.location.search || '');
    var urlMatter = normalizeMatterId(params.get('matter') || params.get('matter_id'));
    if (urlMatter) {
      state.activeMatterId = urlMatter;
    }
    var initialView = params.get('view') || 'home';
    var urlStage = params.get('stage');
    if (urlStage) {
      state.selectedStage = normalizeStageKey(urlStage);
    }

    bindEvents();
    if (typeof globalScope.subscribeSyncStatus === 'function') {
      globalScope.subscribeSyncStatus(function (syncStatus) {
        renderConflictUi(syncStatus);
      });
    } else {
      renderConflictUi();
    }
    renderIntakeControls();
    switchView(initialView, { skipHistory: true, silent: true });
  }

  globalScope.FlightDeckTmaApp = {
    state: state,
    switchView: switchView,
    loadMatters: loadMatters,
    runDiagnostics: runDiagnostics,
    renderConflictUi: renderConflictUi,
    openConflictModal: openTmaConflictModal,
    init: initTmaApp
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initTmaApp);
  } else {
    initTmaApp();
  }
})(typeof window !== 'undefined' ? window : globalThis);
