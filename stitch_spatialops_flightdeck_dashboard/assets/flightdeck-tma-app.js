/* SpatialOps FlightDeck — Telegram Mini App (TMA) Interactive Controller */
(function (globalScope) {
  'use strict';

  var MATTER_ID_RE = /^MAT-\d{8}-\d{3}$/;
  var TMA_PHOTO_EXTS = ['.png', '.jpg', '.jpeg', '.webp'];
  var TMA_MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
  var TMA_SAFE_TARGET_BYTES = Math.floor(9.5 * 1024 * 1024);
  var TMA_MAX_CONCURRENT_PHOTO_FETCHES = 4;
  var CANONICAL_STAGE_ORDER_FALLBACK = ['00', '01', '03-m1', '02', '02c', '03-m2', '04', '05'];
  var TMA_STAGE_META = {
    '00': {
      short: '00 Intake',
      label: 'Stage 00 · Intake Router',
      actionLabel: 'Lock Intake Constants'
    },
    '01': {
      short: '01 Lock Gate',
      label: 'Stage 01 · Pre-Work Lock Gate',
      actionLabel: 'Lock Pre-Work Specs'
    },
    '03-m1': {
      short: '03-M1 Quote',
      label: 'Stage 03-M1 · Quote Approval',
      actionLabel: 'Approve Quote & Unlock 02',
      positionHint: 'Unlocks 02 Build'
    },
    '02': {
      short: '02 Build',
      label: 'Stage 02 · Build & Doc Executor',
      actionLabel: 'Generate Deliverable Spec'
    },
    '02c': {
      short: '02c Docs',
      label: 'Stage 02c · Pre-Compile QA & PDF',
      actionLabel: 'Compile Typst Deliverable PDF'
    },
    '03-m2': {
      short: '03-M2 Invoice',
      label: 'Stage 03-M2 · Invoice & Draft',
      actionLabel: 'Generate & Stage Invoice'
    },
    '04': {
      short: '04 Catalog',
      label: 'Stage 04 · Drive & Qdrant Catalog',
      actionLabel: 'Commit Catalog Package'
    },
    '05': {
      short: '05 Audit',
      label: 'Stage 05 · RSI Self-Improvement',
      actionLabel: 'Run RSI Audit'
    }
  };

  function resolveCanonicalPipelineSteps() {
    if (globalScope && Array.isArray(globalScope.PIPELINE_STEPS) && globalScope.PIPELINE_STEPS.length) {
      return globalScope.PIPELINE_STEPS;
    }
    if (typeof PIPELINE_STEPS !== 'undefined' && Array.isArray(PIPELINE_STEPS) && PIPELINE_STEPS.length) {
      return PIPELINE_STEPS;
    }
    return CANONICAL_STAGE_ORDER_FALLBACK.map(function (key) {
      return { key: key };
    });
  }

  function buildTmaStages(sourceSteps) {
    var rawSteps = Array.isArray(sourceSteps) && sourceSteps.length
      ? sourceSteps
      : CANONICAL_STAGE_ORDER_FALLBACK;
    var seen = {};
    var stages = [];
    for (var i = 0; i < rawSteps.length; i++) {
      var entry = rawSteps[i];
      var key = String(typeof entry === 'string' ? entry : (entry && entry.key) || '').trim().toLowerCase();
      if (!key || seen[key]) continue;
      seen[key] = true;
      var meta = TMA_STAGE_META[key];
      if (meta) {
        stages.push({
          key: key,
          short: meta.short,
          label: meta.label,
          actionLabel: meta.actionLabel,
          positionHint: meta.positionHint || ''
        });
      } else {
        var fallbackShort = (entry && entry.label) ? String(entry.label) : key.toUpperCase();
        stages.push({
          key: key,
          short: fallbackShort,
          label: 'Stage ' + key.toUpperCase() + ' · ' + fallbackShort,
          actionLabel: 'Run ' + fallbackShort,
          positionHint: ''
        });
      }
    }
    if (!stages.length) {
      return CANONICAL_STAGE_ORDER_FALLBACK.map(function (key) {
        var meta = TMA_STAGE_META[key];
        return {
          key: key,
          short: meta.short,
          label: meta.label,
          actionLabel: meta.actionLabel,
          positionHint: meta.positionHint || ''
        };
      });
    }
    return stages;
  }

  var TMA_STAGES = buildTmaStages(resolveCanonicalPipelineSteps());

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
    matterFilter: 'active',
    activeMatterId: '',
    activeMatter: null,
    selectedStage: '00',
    intakeEntity: 'SpatialOps',
    intakeIsolated: true,
    intakeWorkOrderMode: false,
    files: [],
    showAllFiles: false,
    photoUploading: false,
    photoBatchProgress: null,
    pendingPhotos: [],
    photoPreviewCache: {},
    photoBlobUrls: {},
    photoInFlight: {},
    photoFetchQueue: [],
    photoFetchActiveCount: 0,
    photoPreview: { open: false, items: [], index: 0, triggerEl: null },
    closeoutSheet: { open: false, mode: 'closeout', waiveP1: false, busy: false, error: '', triggerEl: null },
    deliverablePreview: { open: false, filename: '', blobUrl: '', requestSeq: 0, triggerEl: null },
    health: null,
    whoami: null,
    inTelegram: false,
    authExpired: false,
    authErrorStatus: 0,
    authErrorMessage: '',
    authBannerDismissedKey: '',
    explicitUrlStage: false,
    helpManualOpen: null,
    whiteLabelBrandName: '',
    lastRestoredNotesKey: '',
    tmaDirty: false
  };

  var TMA_INTAKE_DRAFT_ID = 'tma_intake';
  var TMA_INTAKE_DRAFT_SCOPE = 'form';
  var overlayStack = [];
  var modalLifecycleUnsub = null;
  var tmaDirtyGuardUnsub = null;

  function hasOpenOverlay() {
    return overlayStack.length > 0;
  }

  function pushOverlay(id, closeFn) {
    var key = String(id || '').trim();
    if (!key) return;
    for (var i = overlayStack.length - 1; i >= 0; i--) {
      if (overlayStack[i].id === key) {
        overlayStack.splice(i, 1);
      }
    }
    overlayStack.push({ id: key, close: typeof closeFn === 'function' ? closeFn : null });
    syncTelegramChrome();
  }

  function removeOverlay(id) {
    var key = String(id || '').trim();
    if (!key) return false;
    var removed = false;
    for (var i = overlayStack.length - 1; i >= 0; i--) {
      if (overlayStack[i].id === key) {
        overlayStack.splice(i, 1);
        removed = true;
      }
    }
    if (removed) {
      syncTelegramChrome();
    }
    return removed;
  }

  function closeTopOverlay() {
    if (!overlayStack.length) return false;
    var top = overlayStack[overlayStack.length - 1];
    var closeRes;
    try {
      if (top && typeof top.close === 'function') {
        closeRes = top.close();
      }
    } catch (err) {
      console.warn('[tma] overlay close failed:', err);
    }
    if (closeRes !== false) {
      removeOverlay(top.id);
    }
    return true;
  }

  function hasTmaUnsavedInput() {
    var titleEl = $('tma-intake-title');
    var scopeEl = $('tma-intake-scope');
    var notesEl = $('tma-stage-action-notes');
    return Boolean(
      (titleEl && String(titleEl.value || '').trim()) ||
      (scopeEl && String(scopeEl.value || '').trim()) ||
      (notesEl && String(notesEl.value || '').trim())
    );
  }

  function syncTmaDirtyClosingConfirmation() {
    var dirty = hasTmaUnsavedInput();
    if (state.tmaDirty === dirty) return dirty;
    state.tmaDirty = dirty;
    var tg = getTg();
    if (!tg || !state.inTelegram) return dirty;
    try {
      if (dirty) {
        if (typeof tg.enableClosingConfirmation === 'function') {
          tg.enableClosingConfirmation();
        }
      } else if (typeof tg.disableClosingConfirmation === 'function') {
        tg.disableClosingConfirmation();
      }
    } catch (err) {
      console.warn('[tma] closing confirmation sync failed:', err);
    }
    return dirty;
  }

  function persistIntakeDraft() {
    var titleEl = $('tma-intake-title');
    var scopeEl = $('tma-intake-scope');
    var title = titleEl ? String(titleEl.value || '') : '';
    var scope = scopeEl ? String(scopeEl.value || '') : '';
    if (title.trim() || scope.trim()) {
      if (typeof globalScope.saveDraft === 'function') {
        globalScope.saveDraft(TMA_INTAKE_DRAFT_ID, TMA_INTAKE_DRAFT_SCOPE, { title: title, scope: scope });
      }
    } else if (typeof globalScope.clearDraft === 'function') {
      globalScope.clearDraft(TMA_INTAKE_DRAFT_ID, TMA_INTAKE_DRAFT_SCOPE);
    }
    syncTmaDirtyClosingConfirmation();
  }

  function restoreIntakeDraft() {
    if (typeof globalScope.loadDraft !== 'function') return;
    var draft = globalScope.loadDraft(TMA_INTAKE_DRAFT_ID, TMA_INTAKE_DRAFT_SCOPE);
    if (draft && typeof draft === 'object') {
      var titleEl = $('tma-intake-title');
      var scopeEl = $('tma-intake-scope');
      if (titleEl && !titleEl.value && typeof draft.title === 'string') {
        titleEl.value = draft.title;
      }
      if (scopeEl && !scopeEl.value && typeof draft.scope === 'string') {
        scopeEl.value = draft.scope;
      }
    }
    syncTmaDirtyClosingConfirmation();
  }

  function clearIntakeDraft() {
    if (typeof globalScope.clearDraft === 'function') {
      globalScope.clearDraft(TMA_INTAKE_DRAFT_ID, TMA_INTAKE_DRAFT_SCOPE);
    }
    syncTmaDirtyClosingConfirmation();
  }

  function getStageNotesDraftScope(stageKey) {
    return 'tma_stage_notes_' + normalizeStageKey(stageKey || state.selectedStage);
  }

  function persistStageNotesDraft() {
    var mid = normalizeMatterId(state.activeMatterId);
    var notesEl = $('tma-stage-action-notes');
    var val = notesEl ? String(notesEl.value || '') : '';
    if (mid) {
      var scope = getStageNotesDraftScope(state.selectedStage);
      if (val.trim()) {
        if (typeof globalScope.saveDraft === 'function') {
          globalScope.saveDraft(mid, scope, { notes: val });
        }
      } else if (typeof globalScope.clearDraft === 'function') {
        globalScope.clearDraft(mid, scope);
      }
    }
    syncTmaDirtyClosingConfirmation();
  }

  function restoreStageNotesDraftIfChanged() {
    var mid = normalizeMatterId(state.activeMatterId);
    var stageKey = normalizeStageKey(state.selectedStage);
    var draftKey = mid ? (mid + ':' + stageKey) : '';
    if (draftKey === state.lastRestoredNotesKey) return;
    state.lastRestoredNotesKey = draftKey;
    var notesEl = $('tma-stage-action-notes');
    if (!notesEl) return;
    if (!mid) {
      notesEl.value = '';
      syncTmaDirtyClosingConfirmation();
      return;
    }
    var draft = typeof globalScope.loadDraft === 'function'
      ? globalScope.loadDraft(mid, getStageNotesDraftScope(stageKey))
      : null;
    var restored = typeof draft === 'string'
      ? draft
      : (draft && typeof draft.notes === 'string' ? draft.notes : '');
    notesEl.value = restored;
    syncTmaDirtyClosingConfirmation();
  }

  function clearStageNotesDraft(matterId, stageKey) {
    var mid = normalizeMatterId(matterId || state.activeMatterId);
    if (mid && typeof globalScope.clearDraft === 'function') {
      globalScope.clearDraft(mid, getStageNotesDraftScope(stageKey || state.selectedStage));
    }
    syncTmaDirtyClosingConfirmation();
  }

  function isForcedIsolatedEntity(entityVal) {
    var ent = TMA_ENTITIES.find(function (e) { return e.value === entityVal; });
    return Boolean(ent && ent.defaultIsolated);
  }

  function isWhiteLabelSession() {
    var ds = (
      typeof document !== 'undefined' &&
      document &&
      document.documentElement &&
      document.documentElement.dataset
    ) ? document.documentElement.dataset : null;
    if (ds && (String(ds.whiteLabelTenant || '').trim() || String(ds.tenantSlug || '').trim())) {
      return true;
    }
    var branding = globalScope && globalScope.FlightDeckBranding;
    if (branding) {
      if (typeof branding.isTenantSubdomainHost === 'function' && branding.isTenantSubdomainHost()) {
        return true;
      }
      if (typeof branding.getActiveTenantSlug === 'function' && String(branding.getActiveTenantSlug() || '').trim()) {
        return true;
      }
    }
    return false;
  }

  function getWhiteLabelDisplayName() {
    var ds = (
      typeof document !== 'undefined' &&
      document &&
      document.documentElement &&
      document.documentElement.dataset
    ) ? document.documentElement.dataset : null;
    var candidates = [
      state.whiteLabelBrandName,
      ds && ds.tenantName,
      globalScope && globalScope.__fdTenantBrand && globalScope.__fdTenantBrand.display_name
    ];
    var branding = globalScope && globalScope.FlightDeckBranding;
    for (var i = 0; i < candidates.length; i++) {
      var candidate = String(candidates[i] || '').trim();
      if (!candidate) continue;
      if (branding && typeof branding.containsParentBrand === 'function' && branding.containsParentBrand(candidate)) {
        continue;
      }
      return candidate;
    }
    return '';
  }

  function getDefaultWorkOrderTitle() {
    if (isWhiteLabelSession()) {
      var brandName = getWhiteLabelDisplayName();
      return brandName ? (brandName + ' Work Order (00b)') : 'Work Order (00b)';
    }
    return 'FieldIT Work Order (00b)';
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
    if (root.classList) {
      if (tg.colorScheme === 'light') {
        if (typeof root.classList.add === 'function') root.classList.add('fd-tma-light');
      } else if (typeof root.classList.remove === 'function') {
        root.classList.remove('fd-tma-light');
      }
    }
    if (globalScope.FlightDeckTMA && typeof globalScope.FlightDeckTMA.syncBrandColors === 'function') {
      globalScope.FlightDeckTMA.syncBrandColors(tg, document, globalScope);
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

  function isAuthFailureStatus(status) {
    var code = Number(status) || 0;
    return code === 401 || code === 403;
  }

  function getAuthErrorKey(status, message) {
    var code = Number(status !== undefined ? status : state.authErrorStatus) || 401;
    var msg = String(message !== undefined ? message : (state.authErrorMessage || '')).trim();
    if (msg === ('HTTP ' + code)) msg = '';
    return code + ':' + msg;
  }

  function dismissAuthBanner() {
    state.authBannerDismissedKey = getAuthErrorKey();
    renderAuthBanner();
  }

  function renderAuthBanner() {
    var banner = $('tma-auth-banner');
    var titleEl = $('tma-auth-banner-title');
    var textEl = $('tma-auth-banner-text');
    var reopenBtn = $('tma-btn-auth-reopen');
    if (reopenBtn) {
      reopenBtn.textContent = state.inTelegram ? 'Reopen Mini App' : 'Reload Page';
    }
    if (!banner) return;
    var currentKey = state.authExpired ? getAuthErrorKey() : '';
    var isDismissed = Boolean(state.authExpired && state.authBannerDismissedKey && state.authBannerDismissedKey === currentKey);
    if (banner.dataset) {
      banner.dataset.authKey = currentKey;
    }
    banner.hidden = !state.authExpired || isDismissed;
    if (!state.authExpired || isDismissed) return;
    if (titleEl) {
      titleEl.textContent = state.authErrorStatus === 403
        ? 'Authentication Required'
        : 'Session Expired — Sign In Required';
    }
    if (textEl) {
      textEl.textContent = state.inTelegram
        ? 'Your Telegram session expired or is unauthorized. Reopen the Mini App from Telegram or enter an API token. Local drafts and queued offline work are safely preserved.'
        : 'Your session expired or requires authentication. Reload the page or enter an API token. Local drafts and queued offline work are safely preserved.';
    }
  }

  function syncTroubleshootCardVisibility(forceVisible) {
    var helpCard = $('tma-troubleshoot-card');
    var helpToggle = $('tma-btn-toggle-help');
    if (helpCard) {
      if (typeof forceVisible === 'boolean') {
        helpCard.hidden = !forceVisible;
      } else if (state.helpManualOpen !== null) {
        helpCard.hidden = !state.helpManualOpen;
      } else {
        var tg = getTg();
        var hasInit = Boolean(tg && typeof tg.initData === 'string' && tg.initData.length > 0);
        var whoamiFailed = Boolean(state.whoami && !state.whoami.ok);
        helpCard.hidden = state.inTelegram && hasInit && !state.authExpired && !whoamiFailed;
      }
    }
    if (helpToggle) {
      var isVisible = Boolean(helpCard && !helpCard.hidden);
      helpToggle.setAttribute('aria-expanded', isVisible ? 'true' : 'false');
      helpToggle.textContent = isVisible ? 'Hide Help' : 'Troubleshooting Help';
    }
  }

  function markAuthExpired(status, message) {
    state.authExpired = true;
    state.authErrorStatus = Number(status) || 401;
    state.authErrorMessage = String(message || '');
    renderAuthBanner();
    syncTroubleshootCardVisibility(true);
  }

  function clearAuthExpired() {
    if (!state.authExpired && !state.authErrorStatus && !state.authErrorMessage && !state.authBannerDismissedKey) {
      renderAuthBanner();
      return;
    }
    state.authExpired = false;
    state.authErrorStatus = 0;
    state.authErrorMessage = '';
    state.authBannerDismissedKey = '';
    renderAuthBanner();
    syncTroubleshootCardVisibility();
  }

  function observeAuthResponse(res) {
    if (res && !res.queued && isAuthFailureStatus(res.status)) {
      markAuthExpired(res.status, res.errorMessage || '');
    }
    return res;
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
      var rawToken = typeof globalScope.getAuthToken === 'function' ? globalScope.getAuthToken() : '';
      if (rawToken && !rawHeaders['Authorization'] && !rawHeaders['authorization'] && !rawHeaders['X-FlightDeck-Token']) {
        rawHeaders['Authorization'] = 'Bearer ' + rawToken;
      }
      var rawTg = getTg();
      if (rawTg && typeof rawTg.initData === 'string' && rawTg.initData.length > 0 && !rawHeaders['X-Telegram-Init-Data']) {
        rawHeaders['X-Telegram-Init-Data'] = rawTg.initData;
      }
      rawOpts.headers = rawHeaders;
      if (!rawOpts.credentials) {
        rawOpts.credentials = 'same-origin';
      }
      return fetch(url, rawOpts).then(observeAuthResponse);
    }
    if (typeof globalScope.apiFetch === 'function') {
      return globalScope.apiFetch(url, options).then(function (res) {
        var parsed = res && typeof res === 'object' ? res : { ok: false, status: 0, data: null };
        return observeAuthResponse({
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
        });
      });
    }
    if (typeof globalScope.authFetch === 'function') {
      return globalScope.authFetch(url, options).then(observeAuthResponse);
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
    return fetch(url, opts).then(observeAuthResponse);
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
          var resolvedMid = normalizeMatterId(resolution.state.matter_id || state.activeMatterId);
          prepareMatterSwitch(resolvedMid);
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

  function normalizeStageKeyIfKnown(stage) {
    var s = String(stage || '').trim().toLowerCase();
    if (!s) return '';
    if (s === '03' || s === '03-m1') return '03-m1';
    if (s === '03-m2') return '03-m2';
    if (s === '01b') return '01';
    if (s === '02b') return '02';
    for (var i = 0; i < TMA_STAGES.length; i++) {
      if (TMA_STAGES[i].key === s) return s;
    }
    return '';
  }

  function resolveTelegramStartParam(tg, loc) {
    var raw = '';
    if (tg && tg.initDataUnsafe && typeof tg.initDataUnsafe.start_param === 'string') {
      raw = tg.initDataUnsafe.start_param.trim();
    }
    var targetLoc = loc || (typeof window !== 'undefined' ? window.location : null);
    if (!raw && targetLoc && typeof targetLoc.search === 'string' && targetLoc.search) {
      try {
        var searchParams = new URLSearchParams(targetLoc.search);
        raw = String(searchParams.get('tgWebAppStartParam') || '').trim();
      } catch (err) {
        console.warn('[tma] parse tgWebAppStartParam from search failed:', err);
      }
    }
    if (!raw && targetLoc && typeof targetLoc.hash === 'string' && targetLoc.hash) {
      try {
        var hashClean = targetLoc.hash.replace(/^#+\??/, '');
        var hashParams = new URLSearchParams(hashClean);
        raw = String(hashParams.get('tgWebAppStartParam') || '').trim();
      } catch (err) {
        console.warn('[tma] parse tgWebAppStartParam from hash failed:', err);
      }
    }
    if (!raw) {
      return { matterId: '', stage: '' };
    }
    var parts = raw.split('__');
    var matterId = normalizeMatterId(parts[0]);
    if (!matterId) {
      return { matterId: '', stage: '' };
    }
    var stage = parts.length > 1 ? normalizeStageKeyIfKnown(parts[1]) : '';
    return { matterId: matterId, stage: stage };
  }

  function updateDesktopLinks() {
    var mid = state.activeMatterId;
    var deskBtn = $('tma-btn-open-desktop');
    if (deskBtn) {
      deskBtn.href = buildRouteWithMatter('/?desktop=1', mid);
    }
    var statusDeskBtn = $('tma-btn-status-desktop');
    if (statusDeskBtn) {
      statusDeskBtn.href = buildRouteWithMatter('/?desktop=1', mid);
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
      } else if (
        globalScope.FlightDeckBranding &&
        typeof globalScope.FlightDeckBranding.containsParentBrand === 'function' &&
        globalScope.FlightDeckBranding.containsParentBrand(headerSub.textContent)
      ) {
        var wlName = getWhiteLabelDisplayName();
        headerSub.textContent = wlName ? (wlName + ' Mobile Command') : 'Mobile Command';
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

    // Wire BackButton: show on non-home views or when any overlay is open
    if (tg.BackButton) {
      try {
        if (state.view === 'home' && !hasOpenOverlay()) {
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
      if (active) {
        btn.setAttribute('aria-current', 'page');
      } else {
        btn.removeAttribute('aria-current');
      }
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

  function syncMatterFilterButtons() {
    var filterWrap = $('tma-matters-filter');
    if (!filterWrap || typeof filterWrap.querySelectorAll !== 'function') return;
    filterWrap.querySelectorAll('.tma-seg-btn[data-matter-filter]').forEach(function (btn) {
      var active = btn.dataset.matterFilter === state.matterFilter;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
  }

  function setMatterFilter(nextFilter) {
    var normalized = String(nextFilter || 'active').toLowerCase();
    if (['active', 'archived', 'all'].indexOf(normalized) === -1) {
      normalized = 'active';
    }
    if (state.matterFilter === normalized) {
      syncMatterFilterButtons();
      return Promise.resolve(state.matters);
    }
    state.matterFilter = normalized;
    syncMatterFilterButtons();
    return loadMatters();
  }

  function renderMattersList() {
    var listEl = $('tma-matters-list');
    var countEl = $('tma-matters-count');
    if (!listEl) return;
    listEl.textContent = '';
    syncMatterFilterButtons();

    var allMatters = Array.isArray(state.matters) ? state.matters : [];
    var matters = allMatters.filter(function (m) {
      var isArch = Boolean(m && m.archived);
      if (state.matterFilter === 'archived') return isArch;
      if (state.matterFilter === 'active') return !isArch;
      return true;
    });

    if (countEl) {
      var suffix = state.matterFilter === 'archived'
        ? ' archived'
        : (state.matterFilter === 'all' ? ' total' : ' active');
      countEl.textContent = matters.length + suffix;
    }

    if (!matters.length) {
      var empty = document.createElement('div');
      empty.className = 'tma-mono tma-muted';
      empty.textContent = state.matterFilter === 'archived'
        ? 'No archived matters found.'
        : 'No active matters yet. Tap "+ New Matter (Stage 00)" to create one.';
      listEl.appendChild(empty);
      return;
    }

    matters.forEach(function (m) {
      var mid = m.matter_id || '';
      var isArch = Boolean(m.archived);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'tma-matter-item' + (mid === state.activeMatterId ? ' is-selected' : '');
      btn.dataset.matterId = mid;
      btn.dataset.archived = isArch ? 'true' : 'false';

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

      var badgeWrap = document.createElement('div');
      badgeWrap.className = 'tma-matter-badges';

      if (isArch) {
        var archBadge = document.createElement('span');
        archBadge.className = 'tma-badge tma-badge-warn';
        archBadge.textContent = 'ARCHIVED';
        badgeWrap.appendChild(archBadge);
      }

      var stageBadge = document.createElement('span');
      stageBadge.className = 'tma-badge tma-badge-internal';
      stageBadge.textContent = 'STG ' + String(m.selectedStage || '00').toUpperCase();
      badgeWrap.appendChild(stageBadge);

      btn.appendChild(meta);
      btn.appendChild(badgeWrap);

      btn.addEventListener('click', function () {
        haptic('light');
        prepareMatterSwitch(mid);
        state.activeMatterId = mid;
        state.activeMatter = m;
        state.explicitUrlStage = false;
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
    var url = state.matterFilter === 'active'
      ? '/api/matters?limit=20'
      : '/api/matters?limit=20&archived=all';
    return tmaApiFetch(url)
      .then(function (r) {
        if (!r.ok) {
          var httpErr = new Error('HTTP ' + r.status);
          httpErr.status = r.status;
          throw httpErr;
        }
        return r.json();
      })
      .then(function (data) {
        clearAuthExpired();
        var list = Array.isArray(data)
          ? data
          : (Array.isArray(data && data.items)
              ? data.items
              : (Array.isArray(data && data.matters) ? data.matters : []));
        state.matters = list;
        if (!state.activeMatterId && list.length > 0) {
          state.activeMatterId = list[0].matter_id || '';
          state.activeMatter = list[0];
          if (!state.explicitUrlStage) {
            state.selectedStage = normalizeStageKey(list[0].selectedStage || '00');
          }
        } else if (state.activeMatterId) {
          var found = list.find(function (m) { return m.matter_id === state.activeMatterId; });
          if (found) {
            state.activeMatter = found;
            if (!state.explicitUrlStage) {
              state.selectedStage = normalizeStageKey(found.selectedStage || '00');
            }
          }
        }
        updateDesktopLinks();
        renderMattersList();
        renderMatterSelectOptions();
        if (state.activeMatter) {
          renderPipelineView();
        }
        renderConflictUi();
        return list;
      })
      .catch(function (err) {
        console.warn('[tma] loadMatters failed:', err);
        var errStatus = err && typeof err.status === 'number' ? err.status : 0;
        var isAuthErr = errStatus === 401 || errStatus === 403 || /\b(?:HTTP\s+)?(401|403)\b/.test(String((err && err.message) || ''));
        if (isAuthErr) {
          markAuthExpired(errStatus || 401, err && err.message ? err.message : '');
        }
        if (countEl && (!state.matters.length || isAuthErr)) {
          countEl.textContent = isAuthErr ? 'Auth required' : 'Unavailable';
        }
        if (listEl && !state.matters.length) {
          listEl.textContent = '';
          var msg = document.createElement('div');
          msg.className = 'tma-mono tma-muted';
          msg.textContent = isAuthErr
            ? 'Session authentication required. Use the recovery banner above to reopen or enter an API token, or open the Status tab for diagnostics. Local drafts remain preserved.'
            : ('Unable to load matters (' + (err && err.message ? err.message : 'network error') + '). Check Diagnostics tab.');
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

  function prepareMatterSwitch(nextMatterId) {
    var targetMid = normalizeMatterId(nextMatterId);
    var prevMid = normalizeMatterId(state.activeMatterId);
    if (!targetMid || prevMid === targetMid) return false;
    cancelPendingPhotoFetches(targetMid);
    revokePhotoBlobUrls({ keepMatterId: targetMid });
    state.files = [];
    state.showAllFiles = false;
    state.explicitUrlStage = false;
    return true;
  }

  function loadMatterDetail(matterId) {
    var mid = normalizeMatterId(matterId);
    if (!mid) return Promise.resolve(null);
    cancelPendingPhotoFetches(mid);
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
      var resolvedMatterId = normalizeMatterId((remote && remote.matter_id) || mid);
      if (remote && remote.matter_id) {
        var matterChanged = Boolean(state.activeMatterId && normalizeMatterId(state.activeMatterId) !== resolvedMatterId);
        state.activeMatter = remote;
        state.activeMatterId = remote.matter_id;
        if (remote.updated_at && typeof globalScope.setMatterUpdatedAt === 'function') {
          globalScope.setMatterUpdatedAt(remote.matter_id, remote.updated_at);
        }
        if (matterChanged) {
          state.explicitUrlStage = false;
        }
        if (!state.explicitUrlStage && remote.selectedStage) {
          state.selectedStage = normalizeStageKey(remote.selectedStage);
        }
      }
      cancelPendingPhotoFetches(resolvedMatterId);
      revokePhotoBlobUrls({ keepMatterId: resolvedMatterId });
      state.files = Array.isArray(fileData && fileData.files) ? fileData.files : [];
      reconcilePendingPhotos(mid);
      updateDesktopLinks();
      renderPipelineView();
      syncTelegramChrome();
      renderConflictUi();
      return remote;
    });
  }

  function getStepperSubtitleEl(stepper) {
    var existing = $('tma-stage-stepper-position');
    if (existing) return existing;
    if (!stepper) return null;
    var parent = stepper.parentElement || stepper.parentNode;
    var header = null;
    if (parent && typeof parent.querySelector === 'function') {
      header = parent.querySelector('.tma-card-header');
    } else if (stepper.previousElementSibling) {
      header = stepper.previousElementSibling;
    }
    if (!header || typeof header.querySelector !== 'function') return null;
    var sub = header.querySelector('.tma-mono');
    if (sub) {
      sub.id = 'tma-stage-stepper-position';
      if (sub.classList && typeof sub.classList.add === 'function') {
        sub.classList.add('tma-stepper-position');
      }
      return sub;
    }
    return null;
  }

  function renderPipelineView() {
    renderMatterSelectOptions();
    restoreStageNotesDraftIfChanged();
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
      TMA_STAGES.forEach(function (stg, stepIndex) {
        var btn = document.createElement('button');
        btn.type = 'button';
        var verdict = String(gates[stg.key] || '').toUpperCase();
        var cleared = Boolean(verdict && !verdict.includes('HOLD') && !verdict.includes('QUARANTINE') && verdict !== 'UNAPPROVED');
        var isActive = state.selectedStage === stg.key;
        btn.className = 'tma-stage-btn' + (isActive ? ' is-active' : '') + (cleared ? ' is-cleared' : '');
        btn.dataset.stageKey = stg.key;
        btn.dataset.stepNumber = String(stepIndex + 1);
        if (isActive && typeof btn.setAttribute === 'function') {
          btn.setAttribute('aria-current', 'step');
        }

        var lbl = document.createElement('span');
        lbl.className = 'tma-stage-label';

        var idxEl = document.createElement('span');
        idxEl.className = 'tma-stage-index';
        idxEl.textContent = String(stepIndex + 1) + '. ';

        var shortEl = document.createElement('span');
        shortEl.className = 'tma-stage-short';
        shortEl.textContent = stg.short;

        lbl.appendChild(idxEl);
        lbl.appendChild(shortEl);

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
    var safeIdx = idx >= 0 ? idx : 0;
    var activeMeta = TMA_STAGES[safeIdx] || TMA_STAGES[0];
    var stepperSubtitle = getStepperSubtitleEl(stepper);
    if (stepperSubtitle && activeMeta) {
      stepperSubtitle.textContent = 'Step ' + (safeIdx + 1) + ' of ' + TMA_STAGES.length +
        (activeMeta.positionHint ? (' · ' + activeMeta.positionHint) : '');
    }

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
    var actionTitle = $('tma-stage-action-title');
    var actionBtn = $('tma-btn-run-stage-action');
    var notesInput = $('tma-stage-action-notes');
    if (actionTitle) actionTitle.textContent = activeMeta.label;
    if (actionBtn) actionBtn.textContent = activeMeta.actionLabel;
    if (notesInput && !notesInput.value && m.intake_summary) {
      notesInput.placeholder = 'Optional note / scope update for ' + activeMeta.short + '...';
    }

    // Site Photos card + Stage 02c reference photo warning
    renderSitePhotosSection();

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
          var fbytes = typeof f === 'object' ? Number(f.bytes || 0) : 0;
          var row = document.createElement('div');
          row.className = 'tma-file-row is-interactive';
          row.setAttribute('role', 'button');
          row.setAttribute('tabindex', '0');
          row.setAttribute('aria-label', 'Preview ' + fname);
          row.dataset.deliverableName = fname;

          var nameSpan = document.createElement('span');
          nameSpan.className = 'tma-file-name';
          nameSpan.textContent = fname;

          var openBtn = document.createElement('button');
          openBtn.type = 'button';
          openBtn.className = 'tma-btn tma-btn-compact';
          openBtn.dataset.deliverableName = fname;
          openBtn.textContent = fname.toLowerCase().endsWith('.pdf') ? 'PDF' : 'Preview';
          openBtn.addEventListener('click', function (evt) {
            if (evt && typeof evt.stopPropagation === 'function') evt.stopPropagation();
            openDeliverablePreview(fname, openBtn, fbytes);
          });

          row.addEventListener('click', function () {
            openDeliverablePreview(fname, row, fbytes);
          });
          row.addEventListener('keydown', function (evt) {
            if (evt.key === 'Enter' || evt.key === ' ') {
              evt.preventDefault();
              openDeliverablePreview(fname, row, fbytes);
            }
          });

          row.appendChild(nameSpan);
          row.appendChild(openBtn);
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

    renderLifecycleCard();
    updateDesktopLinks();
  }

  function isEmptyTmaMatterState(matter) {
    return !matter || !String(matter.matter_id || '').trim() || Boolean(matter.empty);
  }

  function computeTmaLifecycleState(matter) {
    var s = matter || {};
    if (isEmptyTmaMatterState(s)) return 'NONE';
    if (Boolean(s.archived)) return 'ARCHIVED';
    var g05 = String((s.gates && s.gates['05']) || '').toUpperCase();
    if (Boolean(s.frozenRelease) || g05 === 'SHIPPED_V1_1') return 'FROZEN';
    return 'ACTIVE';
  }

  function computeTmaCloseoutReadiness(matter, options) {
    var s = matter || {};
    var opts = options || {};
    var gates = s.gates || {};
    var revision = s.revision || 'v1.1';
    var isolated = s.isolated !== false;
    var boundaryLabel = isolated ? 'CLIENT-ISOLATED' : 'INTERNAL';
    if (isEmptyTmaMatterState(s)) {
      var emptyItems = [
        {
          key: 'catalog',
          ready: false,
          label: 'Stage 04 Drive Catalog committed (' + revision + ')',
          statusText: 'No matter'
        },
        {
          key: 'boundary',
          ready: false,
          label: 'Data Boundary verified (' + boundaryLabel + ')',
          statusText: 'No matter'
        },
        {
          key: 'manifest',
          ready: false,
          label: 'Release bundle manifest hydrated',
          statusText: 'No matter'
        },
        {
          key: 'p1',
          ready: false,
          label: 'Stage 05 P1 blockers cleared (0 open)',
          statusText: 'No matter',
          p1Open: 0
        }
      ];
      return {
        items: emptyItems,
        readyCount: 0,
        totalCount: emptyItems.length,
        p1Open: 0,
        boundaryLabel: 'NO MATTER',
        isolated: false,
        empty: true
      };
    }
    var g04 = String(gates['04'] || '').toUpperCase();
    var catalogCommitted =
      g04 === 'COMMITTED_V1_1' ||
      g04 === 'APPROVED' ||
      g04 === 'LOCKED' ||
      g04 === 'CLEARED' ||
      g04 === 'PASS';
    var upstreamKeys = ['00', '01', '03-m1', '02', '02c', '03-m2'];
    var heldOrUnapproved = upstreamKeys.filter(function (k) {
      var v = String(gates[k] || '').toUpperCase();
      return v === 'UNAPPROVED' || v.indexOf('HOLD') !== -1 || v.indexOf('HELD') !== -1 || v.indexOf('QUARANTINE') !== -1;
    });
    var manifestHydrated = Boolean(s.matter_id) && heldOrUnapproved.length === 0;
    var triageList = Array.isArray(s.triage) ? s.triage : [];
    var p1Open = triageList.filter(function (t) {
      return String((t && t.priority) || '').toUpperCase() === 'P1' &&
        String((t && t.status) || '').toUpperCase() !== 'HARDENED' &&
        String((t && t.status) || '').toUpperCase() !== 'RESOLVED';
    }).length;
    var p1Waived = Boolean(opts.waiveP1);
    var p1Ready = p1Open === 0 || p1Waived;
    var items = [
      {
        key: 'catalog',
        ready: catalogCommitted,
        label: 'Stage 04 Drive Catalog committed (' + revision + ')',
        statusText: catalogCommitted ? 'Ready' : (g04 ? g04.replace(/_/g, ' ') : 'Draft')
      },
      {
        key: 'boundary',
        ready: true,
        label: 'Data Boundary verified (' + boundaryLabel + ')',
        statusText: 'Ready'
      },
      {
        key: 'manifest',
        ready: manifestHydrated,
        label: 'Release bundle manifest hydrated',
        statusText: manifestHydrated ? 'Ready' : (heldOrUnapproved.length + ' gate(s) open')
      },
      {
        key: 'p1',
        ready: p1Ready,
        label: p1Open > 0
          ? ('Stage 05 P1 blockers cleared or waived (' + p1Open + ' open)')
          : 'Stage 05 P1 blockers cleared (0 open)',
        statusText: p1Open === 0 ? 'Ready' : (p1Waived ? 'Waived' : (p1Open + ' open')),
        p1Open: p1Open
      }
    ];
    var readyCount = items.filter(function (it) { return it.ready; }).length;
    return {
      items: items,
      readyCount: readyCount,
      totalCount: items.length,
      p1Open: p1Open,
      boundaryLabel: boundaryLabel,
      isolated: isolated
    };
  }

  function renderLifecycleCard() {
    var m = state.activeMatter || {};
    var activeId = normalizeMatterId(state.activeMatterId || m.matter_id);
    var hasMatter = Boolean(activeId) && !Boolean(m.empty);
    var effectiveMatter = hasMatter ? (m.matter_id ? m : Object.assign({}, m, { matter_id: activeId })) : {};
    var lifecycle = computeTmaLifecycleState(effectiveMatter);
    var readiness = computeTmaCloseoutReadiness(effectiveMatter);
    var isEmpty = lifecycle === 'NONE';

    var statusBadge = $('tma-lifecycle-status-badge');
    if (statusBadge) {
      statusBadge.textContent = lifecycle;
      statusBadge.className = isEmpty
        ? 'tma-badge'
        : ('tma-badge ' + (
          lifecycle === 'ARCHIVED' ? 'tma-badge-warn' : (lifecycle === 'FROZEN' ? 'tma-badge-internal' : 'tma-badge-ok')
        ));
    }

    var boundaryBadge = $('tma-lifecycle-boundary-badge');
    if (boundaryBadge) {
      boundaryBadge.textContent = isEmpty ? 'NO MATTER' : readiness.boundaryLabel;
      boundaryBadge.className = isEmpty
        ? 'tma-badge'
        : ('tma-badge ' + (readiness.isolated ? 'tma-badge-isolated' : 'tma-badge-internal'));
    }

    var countEl = $('tma-lifecycle-readiness-count');
    if (countEl) {
      countEl.textContent = readiness.readyCount + '/' + readiness.totalCount + ' Checks Ready';
    }

    var closeoutBtn = $('tma-btn-open-closeout');
    var reopenBtn = $('tma-btn-open-reopen');
    var isArchived = lifecycle === 'ARCHIVED';
    var isFrozenOrArchived = lifecycle === 'FROZEN' || isArchived;
    if (closeoutBtn) {
      closeoutBtn.hidden = isArchived;
      closeoutBtn.disabled = !hasMatter;
    }
    if (reopenBtn) {
      reopenBtn.hidden = !isFrozenOrArchived;
      reopenBtn.disabled = !hasMatter;
    }
  }

  var closeoutSheetDialog = null;

  function ensureCloseoutSheetDialog() {
    if (closeoutSheetDialog) return closeoutSheetDialog;
    var sheet = $('tma-closeout-sheet');
    if (!sheet || typeof globalScope.createAccessibleDialog !== 'function') return null;
    closeoutSheetDialog = globalScope.createAccessibleDialog(sheet, {
      labelledBy: 'tma-closeout-sheet-title',
      initialFocus: '#tma-closeout-sheet-close',
      canClose: function () { return !state.closeoutSheet.busy; },
      onClose: function () {
        state.closeoutSheet.open = false;
        state.closeoutSheet.error = '';
        removeOverlay('tma-closeout-sheet');
      }
    });
    return closeoutSheetDialog;
  }

  function renderCloseoutSheet() {
    var sheet = $('tma-closeout-sheet');
    if (!sheet) return;
    if (!state.closeoutSheet.open) {
      sheet.hidden = true;
      return;
    }
    var m = state.activeMatter || { matter_id: state.activeMatterId };
    var mid = normalizeMatterId(state.activeMatterId || m.matter_id);
    var mode = state.closeoutSheet.mode === 'reopen' ? 'reopen' : 'closeout';
    var lifecycle = computeTmaLifecycleState(m);
    var readiness = computeTmaCloseoutReadiness(m, { waiveP1: state.closeoutSheet.waiveP1 });

    var titleEl = $('tma-closeout-sheet-title');
    var metaEl = $('tma-closeout-sheet-meta');
    var bodyEl = $('tma-closeout-sheet-body');
    var confirmBtn = $('tma-closeout-confirm');
    var cancelBtn = $('tma-closeout-cancel');

    if (titleEl) {
      titleEl.textContent = mode === 'reopen' ? 'Reopen Matter' : 'Closeout & Archive';
    }
    if (metaEl) {
      metaEl.textContent = mid + ' · ' + lifecycle + ' · ' + readiness.boundaryLabel;
    }
    if (bodyEl) {
      bodyEl.textContent = '';
      if (state.closeoutSheet.error) {
        var errBox = document.createElement('div');
        errBox.className = 'tma-banner is-error';
        errBox.setAttribute('role', 'alert');
        errBox.textContent = state.closeoutSheet.error;
        bodyEl.appendChild(errBox);
      }

      if (mode === 'reopen') {
        var note = document.createElement('p');
        note.textContent = 'Reopening clears archived and frozen release status (archived: false, frozenRelease: false) and returns this matter to the active list.';
        bodyEl.appendChild(note);
      } else {
        var checkList = document.createElement('div');
        checkList.className = 'tma-check-list';
        readiness.items.forEach(function (it) {
          var row = document.createElement('div');
          row.className = 'tma-check-row';
          row.dataset.checkKey = it.key;

          var lbl = document.createElement('span');
          lbl.textContent = it.label;

          var badge = document.createElement('span');
          badge.className = 'tma-badge ' + (it.ready ? 'tma-badge-ok' : 'tma-badge-warn');
          badge.textContent = it.statusText;

          row.appendChild(lbl);
          row.appendChild(badge);
          checkList.appendChild(row);
        });
        bodyEl.appendChild(checkList);

        if (readiness.p1Open > 0) {
          var waiverLabel = document.createElement('label');
          waiverLabel.className = 'tma-waiver-row';
          var waiverCb = document.createElement('input');
          waiverCb.id = 'tma-closeout-waive-p1';
          waiverCb.type = 'checkbox';
          waiverCb.checked = Boolean(state.closeoutSheet.waiveP1);
          waiverCb.disabled = state.closeoutSheet.busy;
          waiverCb.addEventListener('change', function () {
            state.closeoutSheet.waiveP1 = Boolean(waiverCb.checked);
            renderCloseoutSheet();
          });
          var waiverText = document.createElement('span');
          waiverText.textContent = 'Waive ' + readiness.p1Open + ' open Stage 05 P1 item(s) to proceed with archive';
          waiverLabel.appendChild(waiverCb);
          waiverLabel.appendChild(waiverText);
          bodyEl.appendChild(waiverLabel);
        }
      }
    }

    if (cancelBtn) {
      cancelBtn.disabled = state.closeoutSheet.busy;
    }
    if (confirmBtn) {
      var p1Blocked = mode === 'closeout' && readiness.p1Open > 0 && !state.closeoutSheet.waiveP1;
      confirmBtn.disabled = state.closeoutSheet.busy || !mid || p1Blocked;
      if (state.closeoutSheet.busy) {
        confirmBtn.textContent = mode === 'reopen' ? 'Reopening…' : 'Archiving…';
      } else {
        confirmBtn.textContent = mode === 'reopen' ? 'Reopen Matter' : 'Closeout & Archive';
      }
    }
    sheet.hidden = false;
  }

  function openCloseoutSheet(mode, triggerEl) {
    var mid = normalizeMatterId(state.activeMatterId);
    if (!mid) {
      showTmaToast('Select or create a matter first', 'error');
      return;
    }
    state.closeoutSheet.open = true;
    state.closeoutSheet.mode = mode === 'reopen' ? 'reopen' : 'closeout';
    state.closeoutSheet.waiveP1 = false;
    state.closeoutSheet.busy = false;
    state.closeoutSheet.error = '';
    state.closeoutSheet.triggerEl = triggerEl || document.activeElement || null;
    haptic('light');
    renderCloseoutSheet();
    var dlg = ensureCloseoutSheetDialog();
    if (dlg) {
      dlg.open(state.closeoutSheet.triggerEl);
    } else {
      var closeBtn = $('tma-closeout-sheet-close');
      if (closeBtn && typeof closeBtn.focus === 'function') {
        closeBtn.focus();
      }
    }
    pushOverlay('tma-closeout-sheet', closeCloseoutSheet);
  }

  function closeCloseoutSheet() {
    if (state.closeoutSheet.busy) return false;
    var triggerEl = state.closeoutSheet.triggerEl;
    var dlg = ensureCloseoutSheetDialog();
    var sheet = $('tma-closeout-sheet');
    if (dlg && sheet && !sheet.hidden) {
      dlg.close({ restoreFocus: true });
      removeOverlay('tma-closeout-sheet');
      return;
    }
    state.closeoutSheet.open = false;
    state.closeoutSheet.error = '';
    state.closeoutSheet.triggerEl = null;
    if (sheet) sheet.hidden = true;
    removeOverlay('tma-closeout-sheet');
    if (triggerEl && typeof triggerEl.focus === 'function') {
      triggerEl.focus();
    }
  }

  function submitLifecycleChange() {
    if (state.closeoutSheet.busy) return Promise.resolve(false);
    var mid = normalizeMatterId(state.activeMatterId);
    if (!mid) return Promise.resolve(false);
    var mode = state.closeoutSheet.mode === 'reopen' ? 'reopen' : 'closeout';
    var patch = mode === 'reopen'
      ? {
          matter_id: mid,
          archived: false,
          frozenRelease: false,
          event: 'Matter reopened and release unfrozen'
        }
      : {
          matter_id: mid,
          archived: true,
          frozenRelease: true,
          event: state.closeoutSheet.waiveP1
            ? 'Matter closed out and archived (Stage 05 P1 waived)'
            : 'Matter closed out and archived'
        };

    state.closeoutSheet.busy = true;
    state.closeoutSheet.error = '';
    renderCloseoutSheet();
    haptic('medium');

    return tmaApiFetch('/api/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(patch)
    })
      .then(function (r) {
        if (r && r.queued) {
          state.activeMatter = Object.assign({}, state.activeMatter || { matter_id: mid }, {
            archived: patch.archived,
            frozenRelease: patch.frozenRelease
          });
          state.closeoutSheet.busy = false;
          renderPipelineView();
          renderConflictUi();
          closeCloseoutSheet();
          showTmaToast(
            r.errorMessage || (mode === 'reopen' ? 'Offline · queued reopen for sync' : 'Offline · queued archive for sync'),
            'ok'
          );
          return true;
        }
        return r.json().catch(function (err) {
          console.warn('[tma] lifecycle response json parse failed:', err);
          return {};
        }).then(function (data) {
          if (!r || !r.ok) {
            renderConflictUi();
            throw new Error((data && (data.message || data.error)) || (r && r.errorMessage) || ('HTTP ' + (r ? r.status : 0)));
          }
          var serverState = (data && data.state && typeof data.state === 'object') ? data.state : data;
          state.activeMatter = Object.assign({}, state.activeMatter || { matter_id: mid }, serverState || {}, {
            archived: patch.archived,
            frozenRelease: patch.frozenRelease
          });
          state.closeoutSheet.busy = false;
          renderPipelineView();
          renderConflictUi();
          closeCloseoutSheet();
          showTmaToast(
            mode === 'reopen' ? ('Reopened ' + mid) : ('Archived ' + mid),
            'ok'
          );
          loadMatters();
          return true;
        });
      })
      .catch(function (err) {
        state.closeoutSheet.busy = false;
        state.closeoutSheet.error = (err && err.message) ? err.message : 'Lifecycle update failed';
        renderCloseoutSheet();
        renderConflictUi();
        showTmaToast('Lifecycle update failed: ' + state.closeoutSheet.error, 'error');
        return false;
      });
  }

  function classifyDeliverableKind(fname) {
    var lower = String(fname || '').toLowerCase();
    var dot = lower.lastIndexOf('.');
    var ext = dot >= 0 ? lower.slice(dot) : '';
    if (['.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg'].indexOf(ext) !== -1) return 'image';
    if (ext === '.pdf') return 'pdf';
    if (['.json', '.md', '.csv', '.txt'].indexOf(ext) !== -1) return 'text';
    return 'binary';
  }

  function revokeDeliverablePreviewBlobUrl() {
    var url = state.deliverablePreview.blobUrl;
    state.deliverablePreview.blobUrl = '';
    if (url && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
      try {
        URL.revokeObjectURL(url);
        return true;
      } catch (err) {
        console.warn('[tma] revokeDeliverablePreviewBlobUrl failed:', err);
      }
    }
    return false;
  }

  var deliverableSheetDialog = null;

  function resetDeliverablePreviewState() {
    state.deliverablePreview.open = false;
    state.deliverablePreview.filename = '';
    state.deliverablePreview.requestSeq += 1;
    revokeDeliverablePreviewBlobUrl();
    var bodyEl = $('tma-deliverable-sheet-body');
    if (bodyEl) bodyEl.textContent = '';
    var extLink = $('tma-deliverable-sheet-external');
    if (extLink) {
      extLink.hidden = true;
      extLink.href = '#';
    }
    removeOverlay('tma-deliverable-sheet');
  }

  function ensureDeliverableSheetDialog() {
    if (deliverableSheetDialog) return deliverableSheetDialog;
    var sheet = $('tma-deliverable-sheet');
    if (!sheet || typeof globalScope.createAccessibleDialog !== 'function') return null;
    deliverableSheetDialog = globalScope.createAccessibleDialog(sheet, {
      labelledBy: 'tma-deliverable-sheet-title',
      initialFocus: '#tma-deliverable-sheet-close',
      onClose: resetDeliverablePreviewState
    });
    return deliverableSheetDialog;
  }

  function closeDeliverablePreview() {
    var triggerEl = state.deliverablePreview.triggerEl;
    var dlg = ensureDeliverableSheetDialog();
    var sheet = $('tma-deliverable-sheet');
    if (dlg && sheet && !sheet.hidden) {
      dlg.close({ restoreFocus: true });
      state.deliverablePreview.triggerEl = null;
      removeOverlay('tma-deliverable-sheet');
      return;
    }
    resetDeliverablePreviewState();
    state.deliverablePreview.triggerEl = null;
    if (sheet) sheet.hidden = true;
    removeOverlay('tma-deliverable-sheet');
    if (triggerEl && typeof triggerEl.focus === 'function') {
      triggerEl.focus();
    }
  }

  function openDeliverablePreview(fname, triggerEl, knownBytes) {
    var mid = normalizeMatterId(state.activeMatterId);
    var safeName = String(fname || '').trim();
    if (!mid || !safeName) {
      showTmaToast('Select a deliverable to preview', 'error');
      return Promise.resolve(false);
    }

    revokeDeliverablePreviewBlobUrl();
    state.deliverablePreview.requestSeq += 1;
    var reqSeq = state.deliverablePreview.requestSeq;
    state.deliverablePreview.open = true;
    state.deliverablePreview.filename = safeName;
    state.deliverablePreview.triggerEl = triggerEl || document.activeElement || null;

    var kind = classifyDeliverableKind(safeName);
    var sheet = $('tma-deliverable-sheet');
    var titleEl = $('tma-deliverable-sheet-title');
    var metaEl = $('tma-deliverable-sheet-meta');
    var bodyEl = $('tma-deliverable-sheet-body');
    var extLink = $('tma-deliverable-sheet-external');

    if (titleEl) titleEl.textContent = safeName;
    if (metaEl) {
      metaEl.textContent = mid + ' · ' + kind.toUpperCase() + (knownBytes > 0 ? (' · ' + formatPhotoBytes(knownBytes)) : '');
    }
    if (extLink) {
      extLink.hidden = true;
      extLink.href = '#';
    }
    if (bodyEl) {
      bodyEl.textContent = '';
      var loadingEl = document.createElement('div');
      loadingEl.className = 'tma-mono tma-muted';
      loadingEl.textContent = 'Loading authenticated preview…';
      bodyEl.appendChild(loadingEl);
    }
    if (sheet) sheet.hidden = false;
    pushOverlay('tma-deliverable-sheet', closeDeliverablePreview);

    haptic('light');
    var dlg = ensureDeliverableSheetDialog();
    if (dlg) {
      dlg.open(state.deliverablePreview.triggerEl);
    } else {
      var closeBtn = $('tma-deliverable-sheet-close');
      if (closeBtn && typeof closeBtn.focus === 'function') {
        closeBtn.focus();
      }
    }

    if (kind === 'binary') {
      if (bodyEl) {
        bodyEl.textContent = '';
        var card = document.createElement('div');
        card.className = 'tma-deliverable-meta-card';
        var dot = safeName.lastIndexOf('.');
        var extLabel = dot >= 0 ? safeName.slice(dot + 1).toUpperCase() : 'BINARY';
        var rows = [
          ['File', safeName],
          ['Format', extLabel + ' (CAD / Binary)'],
          ['Matter', mid]
        ];
        if (knownBytes > 0) {
          rows.push(['Size', formatPhotoBytes(knownBytes)]);
        }
        rows.forEach(function (pair) {
          var kv = document.createElement('div');
          kv.className = 'tma-kv-row';
          var kEl = document.createElement('span');
          kEl.className = 'tma-kv-key';
          kEl.textContent = pair[0];
          var vEl = document.createElement('span');
          vEl.className = 'tma-kv-val';
          vEl.textContent = pair[1];
          kv.appendChild(kEl);
          kv.appendChild(vEl);
          card.appendChild(kv);
        });
        var hint = document.createElement('p');
        hint.className = 'tma-deliverable-pdf-hint';
        hint.textContent = 'Binary/CAD files cannot be rendered inline on mobile. Tap Download below to save with authenticated headers.';
        card.appendChild(hint);
        bodyEl.appendChild(card);
      }
      return Promise.resolve(true);
    }

    var rawUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(safeName) + (kind === 'text' ? '&raw=1' : '');
    var fileUrl = typeof globalScope.withTenantUrl === 'function' ? globalScope.withTenantUrl(rawUrl) : rawUrl;

    return tmaApiFetch(fileUrl, { method: 'GET', rawResponse: true })
      .then(function (res) {
        if (!res || !res.ok) {
          throw new Error('HTTP ' + (res ? res.status : 'network'));
        }
        if (kind === 'text') {
          return typeof res.text === 'function' ? res.text() : '';
        }
        if (typeof res.blob === 'function') {
          return res.blob();
        }
        return null;
      })
      .then(function (payload) {
        if (!state.deliverablePreview.open || state.deliverablePreview.requestSeq !== reqSeq) {
          return false;
        }

        if (kind === 'text') {
          if (bodyEl) {
            bodyEl.textContent = '';
            var pre = document.createElement('pre');
            pre.className = 'tma-deliverable-preview-code';
            pre.textContent = String(payload || '');
            bodyEl.appendChild(pre);
          }
          return true;
        }

        if (!payload) {
          throw new Error('Empty preview response');
        }

        var blobToRender = payload;
        if (kind === 'pdf' && typeof Blob === 'function' && payload.type !== 'application/pdf') {
          blobToRender = new Blob([payload], { type: 'application/pdf' });
        }
        var objectUrl = (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function')
          ? URL.createObjectURL(blobToRender)
          : '';
        if (!state.deliverablePreview.open || state.deliverablePreview.requestSeq !== reqSeq) {
          if (objectUrl && typeof URL.revokeObjectURL === 'function') {
            URL.revokeObjectURL(objectUrl);
          }
          return false;
        }
        state.deliverablePreview.blobUrl = objectUrl;

        if (!bodyEl) return true;
        bodyEl.textContent = '';

        var stage = document.createElement('div');
        stage.className = 'tma-deliverable-preview-stage';
        if (kind === 'image') {
          var img = document.createElement('img');
          img.className = 'tma-deliverable-preview-img';
          img.alt = safeName;
          img.src = objectUrl;
          stage.appendChild(img);
          bodyEl.appendChild(stage);
        } else {
          var frame = document.createElement('iframe');
          frame.className = 'tma-deliverable-preview-frame';
          frame.title = safeName;
          frame.src = objectUrl;
          stage.appendChild(frame);
          bodyEl.appendChild(stage);

          var pdfHint = document.createElement('p');
          pdfHint.className = 'tma-deliverable-pdf-hint';
          pdfHint.textContent = 'If your mobile WebView does not display inline PDFs, tap Open Externally or Download below.';
          bodyEl.appendChild(pdfHint);

          if (extLink && objectUrl) {
            extLink.href = objectUrl;
            extLink.hidden = false;
          }
        }
        return true;
      })
      .catch(function (err) {
        if (!state.deliverablePreview.open || state.deliverablePreview.requestSeq !== reqSeq) {
          return false;
        }
        console.warn('[tma] deliverable preview failed:', err);
        if (bodyEl) {
          bodyEl.textContent = '';
          var errBanner = document.createElement('div');
          errBanner.className = 'tma-banner is-error';
          errBanner.setAttribute('role', 'alert');
          errBanner.textContent = 'Unable to load preview: ' + (err && err.message ? err.message : 'network error') + '. Use Download below to retry.';
          bodyEl.appendChild(errBanner);
        }
        return false;
      });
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

  function isReferencePhotoFile(fileEntry) {
    if (!fileEntry) return false;
    var fname = typeof fileEntry === 'string' ? fileEntry : String(fileEntry.name || fileEntry.filename || '');
    if (!fname) return false;
    var dot = fname.lastIndexOf('.');
    if (dot < 0) return false;
    var ext = fname.slice(dot).toLowerCase();
    if (TMA_PHOTO_EXTS.indexOf(ext) === -1) return false;
    if (typeof fileEntry === 'object' && fileEntry.bytes !== undefined && fileEntry.bytes !== null) {
      if (Number(fileEntry.bytes) <= 0) return false;
    }
    return true;
  }

  function getReferencePhotos(files) {
    var list = Array.isArray(files) ? files : state.files;
    if (!Array.isArray(list)) return [];
    return list.filter(isReferencePhotoFile);
  }

  function formatPhotoBytes(bytes) {
    var n = Number(bytes || 0);
    if (!isFinite(n) || n <= 0) return '0 KB';
    if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + ' MB';
    return Math.max(1, Math.round(n / 1024)) + ' KB';
  }

  function estimateBase64Bytes(dataUrl) {
    var raw = String(dataUrl || '');
    var comma = raw.indexOf(',');
    var b64 = comma >= 0 ? raw.slice(comma + 1) : raw;
    if (!b64) return 0;
    var padding = 0;
    if (b64.endsWith('==')) padding = 2;
    else if (b64.endsWith('=')) padding = 1;
    return Math.max(0, Math.floor((b64.length * 3) / 4) - padding);
  }

  function buildCompressedPhotoName(origName, mimeType) {
    var ext = mimeType === 'image/webp' ? '.webp' : '.jpg';
    var base = String(origName || '').trim();
    var slashIdx = Math.max(base.lastIndexOf('/'), base.lastIndexOf('\\'));
    if (slashIdx >= 0) base = base.slice(slashIdx + 1);
    var dotIdx = base.lastIndexOf('.');
    if (dotIdx > 0) base = base.slice(0, dotIdx);
    base = base.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64);
    if (!base) {
      base = 'site-photo-' + Date.now();
    }
    return base + ext;
  }

  function compressImageFile(file, opts) {
    var o = opts || {};
    var maxBytes = typeof o.maxBytes === 'number' ? o.maxBytes : TMA_SAFE_TARGET_BYTES;
    var maxDim = typeof o.maxDimension === 'number' ? o.maxDimension : 2048;
    var preferredMime = o.mimeType === 'image/webp' ? 'image/webp' : 'image/jpeg';

    return new Promise(function (resolve, reject) {
      if (!file) {
        reject(new Error('No photo selected.'));
        return;
      }
      var fname = String(file.name || '').toLowerCase();
      var hasImageMime = typeof file.type === 'string' && file.type.indexOf('image/') === 0;
      var hasAllowedExt = TMA_PHOTO_EXTS.some(function (ext) { return fname.endsWith(ext); });
      if (!hasImageMime && !hasAllowedExt) {
        reject(new Error('Only image files (.png, .jpg, .jpeg, .webp) are supported.'));
        return;
      }

      var objectUrl = '';
      try {
        objectUrl = URL.createObjectURL(file);
      } catch (err) {
        reject(new Error('Unable to read selected photo: ' + err.message));
        return;
      }

      var img = new Image();
      img.onload = function () {
        try {
          var srcW = img.naturalWidth || img.width || 0;
          var srcH = img.naturalHeight || img.height || 0;
          if (!srcW || !srcH) {
            throw new Error('Selected image has invalid dimensions.');
          }
          var scale = Math.min(1, maxDim / Math.max(srcW, srcH));
          var w = Math.max(1, Math.round(srcW * scale));
          var h = Math.max(1, Math.round(srcH * scale));

          var canvas = document.createElement('canvas');
          var ctx = canvas.getContext('2d');
          if (!ctx) {
            throw new Error('Canvas 2D context unavailable for photo compression.');
          }

          var mime = preferredMime;
          var dataUrl = '';
          var byteLen = 0;
          var qualities = [0.85, 0.72, 0.58, 0.45];

          for (var pass = 0; pass < 4; pass++) {
            canvas.width = w;
            canvas.height = h;
            if (mime === 'image/jpeg') {
              ctx.fillStyle = '#FFFFFF';
              ctx.fillRect(0, 0, w, h);
            } else {
              ctx.clearRect(0, 0, w, h);
            }
            ctx.drawImage(img, 0, 0, w, h);

            for (var qIdx = 0; qIdx < qualities.length; qIdx++) {
              dataUrl = canvas.toDataURL(mime, qualities[qIdx]);
              if (mime === 'image/webp' && dataUrl.indexOf('data:image/webp') !== 0) {
                mime = 'image/jpeg';
                ctx.fillStyle = '#FFFFFF';
                ctx.fillRect(0, 0, w, h);
                ctx.drawImage(img, 0, 0, w, h);
                dataUrl = canvas.toDataURL(mime, qualities[qIdx]);
              }
              byteLen = estimateBase64Bytes(dataUrl);
              if (byteLen > 0 && byteLen <= maxBytes && byteLen < TMA_MAX_UPLOAD_BYTES) {
                break;
              }
            }
            if (byteLen > 0 && byteLen <= maxBytes && byteLen < TMA_MAX_UPLOAD_BYTES) {
              break;
            }
            w = Math.max(320, Math.round(w * 0.72));
            h = Math.max(320, Math.round(h * 0.72));
          }

          if (!dataUrl || byteLen <= 0 || byteLen >= TMA_MAX_UPLOAD_BYTES) {
            throw new Error('Compressed photo still exceeds 10 MiB limit.');
          }

          resolve({
            name: buildCompressedPhotoName(file.name, mime),
            mimeType: mime,
            dataUrl: dataUrl,
            bytes: byteLen,
            width: w,
            height: h
          });
        } catch (err) {
          reject(err);
        } finally {
          if (objectUrl) {
            try { URL.revokeObjectURL(objectUrl); } catch (revErr) { console.warn('[tma] revokeObjectURL failed:', revErr); }
          }
        }
      };

      img.onerror = function () {
        if (objectUrl) {
          try { URL.revokeObjectURL(objectUrl); } catch (revErr) { console.warn('[tma] revokeObjectURL failed:', revErr); }
        }
        reject(new Error('Could not decode image. Select a valid PNG, JPEG, or WebP photo.'));
      };

      img.src = objectUrl;
    });
  }

  function createSvgElement(paths, viewBox, size, cls) {
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', viewBox || '0 0 24 24');
    svg.setAttribute('width', String(size || 18));
    svg.setAttribute('height', String(size || 18));
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    if (cls) svg.setAttribute('class', cls);
    paths.forEach(function (spec) {
      var el = document.createElementNS(ns, spec.tag);
      Object.keys(spec.attrs).forEach(function (k) {
        el.setAttribute(k, spec.attrs[k]);
      });
      svg.appendChild(el);
    });
    return svg;
  }

  function getPendingPhotosForMatter(matterId) {
    var mid = normalizeMatterId(matterId || state.activeMatterId);
    if (!mid || !Array.isArray(state.pendingPhotos)) return [];
    var syncedNames = {};
    getReferencePhotos(state.files).forEach(function (f) {
      var n = typeof f === 'string' ? f : String(f.name || f.filename || '');
      if (n) syncedNames[n] = true;
    });
    return state.pendingPhotos.filter(function (p) {
      return p && p.matter_id === mid && p.name && !syncedNames[p.name];
    });
  }

  function getCombinedGalleryPhotos(matterId) {
    var mid = normalizeMatterId(matterId || state.activeMatterId);
    var synced = getReferencePhotos(state.files).map(function (f) {
      var fname = typeof f === 'string' ? f : String(f.name || f.filename || '');
      var fbytes = typeof f === 'object' ? Number(f.bytes || 0) : 0;
      return {
        name: fname,
        bytes: fbytes,
        matter_id: mid,
        pending: false
      };
    });
    var pending = getPendingPhotosForMatter(mid).map(function (p) {
      return {
        id: p.id != null ? p.id : null,
        idempotencyKey: p.idempotencyKey || '',
        name: p.name,
        bytes: Number(p.bytes || 0),
        matter_id: mid,
        dataUrl: p.dataUrl || '',
        pending: true
      };
    });
    return synced.concat(pending);
  }

  function _parseOfflinePhotoMutation(mut) {
    if (!mut || typeof mut !== 'object') return null;
    var url = String(mut.url || '');
    if (url.indexOf('/api/stage02/save') === -1) return null;
    var parsed = null;
    try {
      parsed = typeof mut.body === 'string' ? JSON.parse(mut.body) : (mut.body && typeof mut.body === 'object' ? mut.body : null);
    } catch (_err) {
      return null;
    }
    if (!parsed || !parsed.name) return null;
    var mid = normalizeMatterId(parsed.matter_id);
    if (!mid) return null;
    var fname = String(parsed.name);
    if (!isReferencePhotoFile({ name: fname, bytes: 1 })) return null;
    var dataUrl = typeof parsed.base64_data === 'string' ? parsed.base64_data : '';
    var byteLen = dataUrl ? estimateBase64Bytes(dataUrl) : 0;
    return {
      id: mut.id != null ? mut.id : null,
      idempotencyKey: String(mut.idempotencyKey || ''),
      matter_id: mid,
      name: fname,
      bytes: byteLen,
      dataUrl: dataUrl,
      pending: true
    };
  }

  function _pendingPhotoSignature(items) {
    if (!Array.isArray(items) || !items.length) return '';
    return items.map(function (p) {
      return [
        String(p && p.matter_id || ''),
        String(p && p.name || ''),
        String(p && p.id != null ? p.id : ''),
        String(p && p.idempotencyKey || ''),
        String(p && p.bytes || 0)
      ].join('|');
    }).join('\n');
  }

  function reconcilePendingPhotos(matterId) {
    var mid = normalizeMatterId(matterId || state.activeMatterId);
    var syncedNames = {};
    if (mid && mid === normalizeMatterId(state.activeMatterId)) {
      getReferencePhotos(state.files).forEach(function (f) {
        var n = typeof f === 'string' ? f : String(f.name || f.filename || '');
        if (n) syncedNames[n] = true;
      });
      state.pendingPhotos = (state.pendingPhotos || []).filter(function (p) {
        return !(p && p.matter_id === mid && syncedNames[p.name]);
      });
    }

    var readFn = typeof globalScope.readOfflineMutations === 'function' ? globalScope.readOfflineMutations : null;
    if (!readFn) {
      return Promise.resolve(getPendingPhotosForMatter(mid));
    }

    return Promise.resolve()
      .then(function () { return readFn(); })
      .then(function (items) {
        var activeMid = normalizeMatterId(state.activeMatterId);
        var prevPendingSig = _pendingPhotoSignature(getPendingPhotosForMatter(activeMid));
        var list = Array.isArray(items) ? items : [];
        var idbPhotos = [];
        list.forEach(function (mut) {
          var parsed = _parseOfflinePhotoMutation(mut);
          if (!parsed) return;
          if (mid && parsed.matter_id === mid && syncedNames[parsed.name]) return;
          if (parsed.dataUrl) {
            state.photoPreviewCache[parsed.matter_id + ':' + parsed.name] = parsed.dataUrl;
          }
          idbPhotos.push(parsed);
        });
        if (idbPhotos.length > 0 || list.length === 0) {
          state.pendingPhotos = idbPhotos;
        } else {
          // Keep non-matching or hydrate IDs onto existing pending photos
          state.pendingPhotos = (state.pendingPhotos || []).filter(function (p) {
            return p && (!mid || p.matter_id !== mid || !syncedNames[p.name]);
          });
        }
        var nextPendingSig = _pendingPhotoSignature(getPendingPhotosForMatter(activeMid));
        if (prevPendingSig !== nextPendingSig) {
          renderSitePhotosSection();
          if (state.photoPreview.open) {
            syncPhotoPreviewModalAfterChange();
          }
        }
        return getPendingPhotosForMatter(mid);
      })
      .catch(function (err) {
        console.warn('[tma] reconcilePendingPhotos failed:', err);
        return getPendingPhotosForMatter(mid);
      });
  }

  function isPhotoStillActive(matterId, filename) {
    var mid = normalizeMatterId(matterId);
    var fname = String(filename || '').trim();
    if (!mid || !fname) return false;
    if (normalizeMatterId(state.activeMatterId) !== mid) return false;
    var refPhotos = getReferencePhotos(state.files);
    for (var i = 0; i < refPhotos.length; i++) {
      var f = refPhotos[i];
      var n = typeof f === 'string' ? f : String(f && (f.name || f.filename) || '');
      if (n === fname) return true;
    }
    return false;
  }

  function revokePhotoBlobUrls(options) {
    var opts = options && typeof options === 'object' ? options : {};
    var keepMatterId = opts.keepMatterId ? normalizeMatterId(opts.keepMatterId) : '';
    var keepPrefix = keepMatterId ? (keepMatterId + ':') : '';
    var urls = state.photoBlobUrls || {};
    var revokedCount = 0;
    Object.keys(urls).forEach(function (cacheKey) {
      if (keepPrefix && cacheKey.indexOf(keepPrefix) === 0) return;
      var url = urls[cacheKey];
      if (url) {
        try {
          if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
            URL.revokeObjectURL(url);
            revokedCount += 1;
          }
        } catch (revErr) {
          console.warn('[tma] revokeObjectURL failed:', revErr);
        }
      }
      delete urls[cacheKey];
    });
    return revokedCount;
  }

  function cancelPhotoFetchKey(cacheKey) {
    if (!cacheKey) return;
    var entry = state.photoInFlight && state.photoInFlight[cacheKey];
    if (!entry) return;
    entry.cancelled = true;
    if (!entry.started) {
      var qIdx = state.photoFetchQueue.indexOf(entry);
      if (qIdx !== -1) {
        state.photoFetchQueue.splice(qIdx, 1);
      }
      delete state.photoInFlight[cacheKey];
      if (typeof entry.resolve === 'function') {
        entry.resolve('');
      }
    }
  }

  function cancelPendingPhotoFetches(exceptMatterId) {
    var keepMid = exceptMatterId ? normalizeMatterId(exceptMatterId) : '';
    var remainingQueue = [];
    for (var i = 0; i < state.photoFetchQueue.length; i++) {
      var queued = state.photoFetchQueue[i];
      if (!queued) continue;
      if (keepMid && queued.matterId === keepMid) {
        remainingQueue.push(queued);
      } else {
        queued.cancelled = true;
        if (state.photoInFlight[queued.key] === queued) {
          delete state.photoInFlight[queued.key];
        }
        if (typeof queued.resolve === 'function') {
          queued.resolve('');
        }
      }
    }
    state.photoFetchQueue = remainingQueue;

    Object.keys(state.photoInFlight || {}).forEach(function (key) {
      var entry = state.photoInFlight[key];
      if (!entry) return;
      if (!keepMid || entry.matterId !== keepMid) {
        entry.cancelled = true;
      }
    });
  }

  function drainPhotoFetchQueue() {
    while (state.photoFetchActiveCount < TMA_MAX_CONCURRENT_PHOTO_FETCHES && state.photoFetchQueue.length > 0) {
      var entry = state.photoFetchQueue.shift();
      if (!entry || entry.cancelled) continue;

      var existingCached = state.photoPreviewCache[entry.key] || state.photoBlobUrls[entry.key];
      if (existingCached) {
        if (state.photoInFlight[entry.key] === entry) {
          delete state.photoInFlight[entry.key];
        }
        entry.resolve(existingCached);
        continue;
      }

      if (!isPhotoStillActive(entry.matterId, entry.filename)) {
        entry.cancelled = true;
        if (state.photoInFlight[entry.key] === entry) {
          delete state.photoInFlight[entry.key];
        }
        entry.resolve('');
        continue;
      }

      entry.started = true;
      state.photoFetchActiveCount += 1;

      (function (task) {
        var rawFileUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(task.matterId) + '&name=' + encodeURIComponent(task.filename);
        var fileUrl = typeof globalScope.withTenantUrl === 'function' ? globalScope.withTenantUrl(rawFileUrl) : rawFileUrl;
        tmaApiFetch(fileUrl, { method: 'GET', rawResponse: true })
          .then(function (r) {
            if (!r || !r.ok) return null;
            return r.blob();
          })
          .then(function (blob) {
            if (!blob || task.cancelled || !isPhotoStillActive(task.matterId, task.filename)) {
              return '';
            }
            if (state.photoBlobUrls[task.key]) {
              return state.photoBlobUrls[task.key];
            }
            var blobUrl = URL.createObjectURL(blob);
            state.photoBlobUrls[task.key] = blobUrl;
            return blobUrl;
          })
          .catch(function (err) {
            console.warn('[tma] photo fetch failed:', err);
            return '';
          })
          .then(function (blobUrl) {
            if (state.photoInFlight[task.key] === task) {
              delete state.photoInFlight[task.key];
            }
            state.photoFetchActiveCount = Math.max(0, state.photoFetchActiveCount - 1);
            task.resolve(blobUrl || '');
            drainPhotoFetchQueue();
          });
      })(entry);
    }
  }

  function fetchPhotoBlobUrl(matterId, filename, options) {
    var mid = normalizeMatterId(matterId);
    var fname = String(filename || '').trim();
    if (!mid || !fname) return Promise.resolve('');
    var cacheKey = mid + ':' + fname;
    var cached = state.photoPreviewCache[cacheKey] || state.photoBlobUrls[cacheKey];
    if (cached) return Promise.resolve(cached);

    var highPriority = Boolean(options && options.priority === 'high');
    var existing = state.photoInFlight[cacheKey];
    if (existing && !existing.cancelled) {
      if (highPriority && !existing.started) {
        var existingIdx = state.photoFetchQueue.indexOf(existing);
        if (existingIdx > 0) {
          state.photoFetchQueue.splice(existingIdx, 1);
          state.photoFetchQueue.unshift(existing);
        }
        existing.priority = 'high';
      }
      return existing.promise;
    }

    var entry = {
      key: cacheKey,
      matterId: mid,
      filename: fname,
      priority: highPriority ? 'high' : 'normal',
      started: false,
      cancelled: false,
      resolve: null,
      promise: null
    };
    entry.promise = new Promise(function (resolve) {
      entry.resolve = resolve;
    });
    state.photoInFlight[cacheKey] = entry;
    if (highPriority) {
      state.photoFetchQueue.unshift(entry);
    } else {
      state.photoFetchQueue.push(entry);
    }
    drainPhotoFetchQueue();
    return entry.promise;
  }

  function hydratePhotoThumbnail(thumbHost, matterId, filename, isPending, localDataUrl) {
    var cacheKey = matterId + ':' + filename;
    var cached = localDataUrl || state.photoPreviewCache[cacheKey] || state.photoBlobUrls[cacheKey];
    if (cached) {
      var imgCached = document.createElement('img');
      imgCached.className = 'tma-photo-thumb' + (isPending ? ' is-pending' : '');
      imgCached.alt = filename;
      imgCached.src = cached;
      thumbHost.textContent = '';
      thumbHost.appendChild(imgCached);
      return;
    }
    if (isPending) return;

    fetchPhotoBlobUrl(matterId, filename, { priority: 'normal' })
      .then(function (blobUrl) {
        if (!blobUrl || !thumbHost.isConnected) return;
        var img = document.createElement('img');
        img.className = 'tma-photo-thumb';
        img.alt = filename;
        img.src = blobUrl;
        thumbHost.textContent = '';
        thumbHost.appendChild(img);
      })
      .catch(function (err) {
        console.warn('[tma] photo thumbnail fetch failed:', err);
      });
  }

  function loadPhotoPreviewSource(photo) {
    if (!photo) return Promise.resolve('');
    var cacheKey = photo.matter_id + ':' + photo.name;
    var cached = photo.dataUrl || state.photoPreviewCache[cacheKey] || state.photoBlobUrls[cacheKey];
    if (cached) return Promise.resolve(cached);
    if (photo.pending) return Promise.resolve('');

    return fetchPhotoBlobUrl(photo.matter_id, photo.name, { priority: 'high' })
      .catch(function (err) {
        console.warn('[tma] photo preview fetch failed:', err);
        return '';
      });
  }

  function renderPhotoPreviewModal() {
    var modal = $('tma-photo-preview-modal');
    if (!modal) return;
    var items = state.photoPreview.items || [];
    if (!state.photoPreview.open || !items.length) {
      modal.hidden = true;
      return;
    }
    var idx = Math.max(0, Math.min(state.photoPreview.index, items.length - 1));
    state.photoPreview.index = idx;
    var item = items[idx];

    var titleEl = $('tma-photo-preview-title');
    var metaEl = $('tma-photo-preview-meta');
    var imgEl = $('tma-photo-preview-img');
    var prevBtn = $('tma-photo-preview-prev');
    var nextBtn = $('tma-photo-preview-next');
    var counterEl = $('tma-photo-preview-counter');
    var deleteBtn = $('tma-photo-preview-delete');

    if (titleEl) titleEl.textContent = item.name || 'Site Photo';
    if (metaEl) {
      metaEl.textContent = formatPhotoBytes(item.bytes) + ' · ' + (item.pending ? 'Pending Sync' : 'Ready for QA');
    }
    if (counterEl) {
      counterEl.textContent = (idx + 1) + ' / ' + items.length;
    }
    if (prevBtn) {
      prevBtn.disabled = items.length <= 1 || idx <= 0;
    }
    if (nextBtn) {
      nextBtn.disabled = items.length <= 1 || idx >= items.length - 1;
    }
    if (deleteBtn) {
      deleteBtn.textContent = item.pending ? 'Cancel Upload' : 'Delete Photo';
      deleteBtn.disabled = false;
    }
    if (imgEl) {
      imgEl.alt = item.name || 'Site Photo';
      var cacheKey = item.matter_id + ':' + item.name;
      var cached = item.dataUrl || state.photoPreviewCache[cacheKey] || state.photoBlobUrls[cacheKey] || '';
      imgEl.src = cached;
      if (!cached) {
        loadPhotoPreviewSource(item).then(function (src) {
          if (src && state.photoPreview.open && state.photoPreview.items[state.photoPreview.index] === item) {
            imgEl.src = src;
          }
        });
      }
    }
    modal.hidden = false;
  }

  var photoPreviewDialog = null;

  function resetPhotoPreviewState() {
    state.photoPreview.open = false;
    state.photoPreview.items = [];
    state.photoPreview.index = 0;
    state.photoPreview.triggerEl = null;
    removeOverlay('tma-photo-preview-modal');
  }

  function ensurePhotoPreviewDialog() {
    if (photoPreviewDialog) return photoPreviewDialog;
    var modal = $('tma-photo-preview-modal');
    if (!modal || typeof globalScope.createAccessibleDialog !== 'function') return null;
    photoPreviewDialog = globalScope.createAccessibleDialog(modal, {
      labelledBy: 'tma-photo-preview-title',
      initialFocus: '#tma-photo-preview-close',
      isActive: function () {
        return !$('tma-photo-delete-confirm-modal');
      },
      onClose: resetPhotoPreviewState
    });
    return photoPreviewDialog;
  }

  function openPhotoPreviewModal(index, triggerEl) {
    var items = getCombinedGalleryPhotos(state.activeMatterId);
    if (!items.length) return;
    state.photoPreview.open = true;
    state.photoPreview.items = items;
    state.photoPreview.index = Math.max(0, Math.min(Number(index) || 0, items.length - 1));
    state.photoPreview.triggerEl = triggerEl || document.activeElement || null;
    haptic('light');
    renderPhotoPreviewModal();
    var dlg = ensurePhotoPreviewDialog();
    if (dlg) {
      dlg.open(state.photoPreview.triggerEl);
    } else {
      var closeBtn = $('tma-photo-preview-close');
      if (closeBtn && typeof closeBtn.focus === 'function') {
        closeBtn.focus();
      }
    }
    pushOverlay('tma-photo-preview-modal', closePhotoPreviewModal);
  }

  function closePhotoPreviewModal() {
    var dlg = ensurePhotoPreviewDialog();
    var modal = $('tma-photo-preview-modal');
    if (dlg && modal && !modal.hidden) {
      dlg.close({ restoreFocus: true });
      removeOverlay('tma-photo-preview-modal');
      return;
    }
    resetPhotoPreviewState();
    if (modal) {
      modal.hidden = true;
    }
  }

  function navigatePhotoPreview(delta) {
    if (!state.photoPreview.open || !state.photoPreview.items.length) return;
    var nextIdx = state.photoPreview.index + delta;
    if (nextIdx < 0 || nextIdx >= state.photoPreview.items.length) return;
    state.photoPreview.index = nextIdx;
    haptic('light');
    renderPhotoPreviewModal();
  }

  function syncPhotoPreviewModalAfterChange() {
    if (!state.photoPreview.open) return;
    var nextItems = getCombinedGalleryPhotos(state.activeMatterId);
    if (!nextItems.length) {
      closePhotoPreviewModal();
      return;
    }
    state.photoPreview.items = nextItems;
    if (state.photoPreview.index >= nextItems.length) {
      state.photoPreview.index = nextItems.length - 1;
    }
    renderPhotoPreviewModal();
  }

  function cancelPendingSitePhoto(pendingItem) {
    if (!pendingItem) return Promise.resolve(false);
    var mid = normalizeMatterId(pendingItem.matter_id || state.activeMatterId);
    var fname = String(pendingItem.name || '');
    var idemKey = String(pendingItem.idempotencyKey || '');
    var delFn = typeof globalScope.deleteOfflineMutation === 'function' ? globalScope.deleteOfflineMutation : null;
    var readFn = typeof globalScope.readOfflineMutations === 'function' ? globalScope.readOfflineMutations : null;

    var resolveIdPromise = pendingItem.id != null
      ? Promise.resolve(pendingItem.id)
      : (readFn
          ? Promise.resolve()
              .then(function () { return readFn(); })
              .then(function (items) {
                var list = Array.isArray(items) ? items : [];
                var match = list.find(function (it) {
                  if (!it) return false;
                  if (idemKey && it.idempotencyKey === idemKey) return true;
                  var parsed = _parseOfflinePhotoMutation(it);
                  return Boolean(parsed && parsed.matter_id === mid && parsed.name === fname);
                });
                return match && match.id != null ? match.id : null;
              })
              .catch(function () { return null; })
          : Promise.resolve(null));

    haptic('light');
    return resolveIdPromise
      .then(function (mutId) {
        if (mutId != null && delFn) {
          return delFn(mutId);
        }
        if (mutId != null && typeof globalScope.discardOfflineQueueItem === 'function') {
          return globalScope.discardOfflineQueueItem('indexeddb', mutId, mid);
        }
        return null;
      })
      .then(function () {
        state.pendingPhotos = (state.pendingPhotos || []).filter(function (p) {
          if (!p) return false;
          if (idemKey && p.idempotencyKey) return p.idempotencyKey !== idemKey;
          return !(p.matter_id === mid && p.name === fname);
        });
        renderSitePhotosSection();
        syncPhotoPreviewModalAfterChange();
        showTmaToast('Cancelled pending photo ' + fname, 'ok');
        return true;
      })
      .catch(function (err) {
        console.warn('[tma] cancelPendingSitePhoto failed:', err);
        showTmaToast('Cancel failed: ' + (err && err.message ? err.message : 'Queue error'), 'error');
        return false;
      });
  }

  function deleteSitePhoto(filename) {
    var mid = normalizeMatterId(state.activeMatterId);
    var fname = String(filename || '').trim();
    if (!mid || !fname) return Promise.resolve(false);

    haptic('light');
    return tmaApiFetch('/api/stage02/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ matter_id: mid, name: fname })
    })
      .then(function (r) {
        if (r && r.queued) {
          showTmaToast(r.errorMessage || ('Offline · queued delete for ' + fname), 'ok');
          return true;
        }
        return r.json().catch(function () { return {}; }).then(function (data) {
          if (!r.ok) {
            throw new Error((data && (data.message || data.error)) || ('HTTP ' + r.status));
          }
          var cacheKey = mid + ':' + fname;
          cancelPhotoFetchKey(cacheKey);
          delete state.photoPreviewCache[cacheKey];
          if (state.photoBlobUrls[cacheKey]) {
            try {
              if (typeof URL.revokeObjectURL === 'function') {
                URL.revokeObjectURL(state.photoBlobUrls[cacheKey]);
              }
            } catch (revErr) {
              console.warn('[tma] revokeObjectURL failed:', revErr);
            }
            delete state.photoBlobUrls[cacheKey];
          }
          if (Array.isArray(data && data.files)) {
            state.files = data.files;
          } else {
            state.files = (state.files || []).filter(function (f) {
              var n = typeof f === 'string' ? f : String(f && (f.name || f.filename) || '');
              return n !== fname;
            });
          }
          renderPipelineView();
          syncPhotoPreviewModalAfterChange();
          showTmaToast('Deleted ' + fname, 'ok');
          return true;
        });
      })
      .catch(function (err) {
        console.warn('[tma] deleteSitePhoto failed:', err);
        showTmaToast('Delete failed: ' + (err && err.message ? err.message : 'Network error'), 'error');
        return false;
      });
  }

  function confirmAndDeleteSitePhoto(filename, triggerEl) {
    var mid = normalizeMatterId(state.activeMatterId);
    var fname = String(filename || '').trim();
    if (!mid || !fname) return Promise.resolve(false);

    var confirmMessage = 'Permanently delete ' + fname + ' from matter ' + mid + '? This removes the photo from storage and cannot be undone.';
    var confirmFn = typeof globalScope.openConfirmModal === 'function'
      ? globalScope.openConfirmModal
      : (typeof openConfirmModal === 'function' ? openConfirmModal : null);

    var confirmPromise;
    if (confirmFn) {
      confirmPromise = confirmFn({
        id: 'tma-photo-delete-confirm-modal',
        title: 'Delete Site Photo?',
        message: confirmMessage,
        confirmLabel: 'Delete Photo',
        cancelLabel: 'Cancel',
        tone: 'error',
        triggerEl: triggerEl || null
      });
    } else {
      var tg = getTg();
      if (tg && typeof tg.showConfirm === 'function') {
        confirmPromise = new Promise(function (resolve) {
          tg.showConfirm(confirmMessage, function (ok) {
            resolve(Boolean(ok));
          });
        });
      } else {
        confirmPromise = Promise.resolve(false);
      }
    }

    return Promise.resolve(confirmPromise).then(function (confirmed) {
      if (!confirmed) return false;
      return deleteSitePhoto(fname);
    });
  }

  function updatePhotoUploadControls() {
    var captureBtn = $('tma-btn-capture-photo');
    var captureLbl = $('tma-btn-capture-photo-label');
    if (captureBtn) {
      captureBtn.disabled = Boolean(state.photoUploading || !state.activeMatterId);
    }
    if (captureLbl) {
      if (state.photoUploading && state.photoBatchProgress && state.photoBatchProgress.total > 1) {
        captureLbl.textContent = 'Uploading ' + state.photoBatchProgress.current + ' of ' + state.photoBatchProgress.total + '…';
      } else if (state.photoUploading) {
        captureLbl.textContent = 'Compressing & Uploading…';
      } else {
        captureLbl.textContent = 'Capture or Upload Photo';
      }
    }
  }

  function renderSitePhotosSection() {
    var combined = getCombinedGalleryPhotos(state.activeMatterId);
    var count = combined.length;
    var badge = $('tma-photo-count-badge');
    var badgeText = $('tma-photo-count-text');
    var listEl = $('tma-site-photos-list');
    var warnEl = $('tma-stage02c-photo-warning');

    if (badge) {
      badge.className = 'tma-badge ' + (count > 0 ? 'tma-badge-ok' : 'tma-badge-warn');
    }
    if (badgeText) {
      badgeText.textContent = count === 1 ? '1 reference photo' : (count + ' reference photos');
    }
    if (warnEl) {
      warnEl.hidden = !(state.selectedStage === '02c' && count === 0);
    }
    updatePhotoUploadControls();

    if (!listEl) return;
    listEl.textContent = '';

    if (!count) {
      var empty = document.createElement('div');
      empty.className = 'tma-mono tma-muted';
      empty.textContent = 'No site photos attached yet. Capture or upload a reference photo before Stage 02c compile.';
      listEl.appendChild(empty);
      return;
    }

    combined.forEach(function (item, idx) {
      var fname = item.name;
      var fbytes = item.bytes;
      var isPending = Boolean(item.pending);

      var row = document.createElement('div');
      row.className = 'tma-photo-row is-interactive' + (isPending ? ' is-pending' : '');
      row.setAttribute('role', 'button');
      row.setAttribute('tabindex', '0');
      row.setAttribute('aria-label', 'Preview ' + fname);
      row.dataset.photoName = fname;
      row.dataset.photoPending = isPending ? 'true' : 'false';

      row.addEventListener('click', function () {
        openPhotoPreviewModal(idx, row);
      });
      row.addEventListener('keydown', function (evt) {
        if (evt.key === 'Enter' || evt.key === ' ') {
          evt.preventDefault();
          openPhotoPreviewModal(idx, row);
        }
      });

      var main = document.createElement('div');
      main.className = 'tma-photo-row-main';

      var thumbHost = document.createElement('div');
      thumbHost.className = 'tma-photo-thumb-fallback' + (isPending ? ' is-pending' : '');
      thumbHost.appendChild(
        createSvgElement(
          [
            { tag: 'rect', attrs: { x: '3', y: '3', width: '18', height: '18', rx: '2', ry: '2' } },
            { tag: 'circle', attrs: { cx: '8.5', cy: '8.5', r: '1.5' } },
            { tag: 'polyline', attrs: { points: '21 15 16 10 5 21' } }
          ],
          '0 0 24 24',
          18,
          'tma-svg-icon'
        )
      );

      var meta = document.createElement('div');
      meta.className = 'tma-photo-meta';

      var nameRow = document.createElement('div');
      nameRow.className = 'tma-photo-name-row';

      var nameEl = document.createElement('span');
      nameEl.className = 'tma-photo-name';
      nameEl.textContent = fname;
      nameRow.appendChild(nameEl);

      if (!isPending) {
        var cueEl = createSvgElement(
          [
            { tag: 'polyline', attrs: { points: '15 3 21 3 21 9' } },
            { tag: 'polyline', attrs: { points: '9 21 3 21 3 15' } },
            { tag: 'line', attrs: { x1: '21', y1: '3', x2: '14', y2: '10' } },
            { tag: 'line', attrs: { x1: '3', y1: '21', x2: '10', y2: '14' } }
          ],
          '0 0 24 24',
          13,
          'tma-svg-icon tma-photo-preview-cue'
        );
        nameRow.appendChild(cueEl);
      }

      var subEl = document.createElement('div');
      subEl.className = 'tma-photo-sub';

      var sizeEl = document.createElement('span');
      sizeEl.textContent = formatPhotoBytes(fbytes);

      var sepEl = document.createElement('span');
      sepEl.textContent = '·';

      var statusEl = document.createElement('span');
      if (isPending) {
        statusEl.className = 'tma-photo-pending';
        statusEl.appendChild(
          createSvgElement(
            [
              { tag: 'path', attrs: { d: 'M16 16l-4-4-4 4' } },
              { tag: 'path', attrs: { d: 'M12 12v9' } },
              { tag: 'path', attrs: { d: 'M20.39 18.39A5 5 0 0 0 18 9h-1.26A8 8 0 1 0 3 16.3' } }
            ],
            '0 0 24 24',
            13,
            'tma-svg-icon'
          )
        );
        var pendingText = document.createElement('span');
        pendingText.textContent = 'Pending Sync';
        statusEl.appendChild(pendingText);
      } else {
        statusEl.className = 'tma-photo-ready';
        statusEl.textContent = 'Ready for QA';
      }

      subEl.appendChild(sizeEl);
      subEl.appendChild(sepEl);
      subEl.appendChild(statusEl);

      meta.appendChild(nameRow);
      meta.appendChild(subEl);

      main.appendChild(thumbHost);
      main.appendChild(meta);

      var actionBtn = document.createElement('button');
      actionBtn.type = 'button';
      if (isPending) {
        actionBtn.className = 'tma-photo-action-btn tma-photo-cancel-btn';
        actionBtn.setAttribute('aria-label', 'Cancel upload ' + fname);
        actionBtn.title = 'Cancel pending upload';
        actionBtn.appendChild(
          createSvgElement(
            [
              { tag: 'line', attrs: { x1: '18', y1: '6', x2: '6', y2: '18' } },
              { tag: 'line', attrs: { x1: '6', y1: '6', x2: '18', y2: '18' } }
            ],
            '0 0 24 24',
            18,
            'tma-svg-icon'
          )
        );
        actionBtn.addEventListener('click', function (evt) {
          evt.stopPropagation();
          cancelPendingSitePhoto(item);
        });
      } else {
        actionBtn.className = 'tma-photo-action-btn tma-photo-delete-btn';
        actionBtn.setAttribute('aria-label', 'Delete ' + fname);
        actionBtn.title = 'Delete photo';
        actionBtn.appendChild(
          createSvgElement(
            [
              { tag: 'polyline', attrs: { points: '3 6 5 6 21 6' } },
              { tag: 'path', attrs: { d: 'M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6' } },
              { tag: 'path', attrs: { d: 'M10 11v6' } },
              { tag: 'path', attrs: { d: 'M14 11v6' } },
              { tag: 'path', attrs: { d: 'M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2' } }
            ],
            '0 0 24 24',
            18,
            'tma-svg-icon'
          )
        );
        actionBtn.addEventListener('click', function (evt) {
          evt.stopPropagation();
          confirmAndDeleteSitePhoto(fname, actionBtn);
        });
      }

      row.appendChild(main);
      row.appendChild(actionBtn);
      listEl.appendChild(row);

      if (state.activeMatterId && fname) {
        hydratePhotoThumbnail(thumbHost, state.activeMatterId, fname, isPending, item.dataUrl);
      }
    });
  }

  function uploadSitePhoto(file, opts) {
    var options = opts && typeof opts === 'object' ? opts : {};
    var mid = normalizeMatterId(state.activeMatterId);
    if (!mid) {
      showTmaToast('Select or create a matter first', 'error');
      return Promise.resolve(null);
    }
    if (!file) return Promise.resolve(null);

    var manageBusy = !options.inBatch;
    if (manageBusy) {
      state.photoUploading = true;
      state.photoBatchProgress = null;
      updatePhotoUploadControls();
      haptic('light');
    }

    return compressImageFile(file)
      .then(function (compressed) {
        return tmaApiFetch('/api/stage02/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            matter_id: mid,
            name: compressed.name,
            base64_data: compressed.dataUrl
          })
        }).then(function (r) {
          if (r && r.queued) {
            var idemKey = String(r.idempotencyKey || '');
            var pendingEntry = {
              id: null,
              idempotencyKey: idemKey,
              matter_id: mid,
              name: compressed.name,
              bytes: compressed.bytes,
              dataUrl: compressed.dataUrl,
              pending: true
            };
            state.photoPreviewCache[mid + ':' + compressed.name] = compressed.dataUrl;
            state.pendingPhotos = (state.pendingPhotos || []).filter(function (p) {
              if (!p) return false;
              if (idemKey && p.idempotencyKey) return p.idempotencyKey !== idemKey;
              return !(p.matter_id === mid && p.name === compressed.name);
            });
            state.pendingPhotos.push(pendingEntry);
            renderSitePhotosSection();
            reconcilePendingPhotos(mid);
            showTmaToast('Offline · queued ' + compressed.name + ' for sync', 'ok');
            return {
              queued: true,
              idempotencyKey: idemKey,
              name: compressed.name,
              bytes: compressed.bytes
            };
          }
          return r.json().catch(function () { return {}; }).then(function (data) {
            if (!r.ok) {
              var msg = (data && (data.message || data.error)) || ('HTTP ' + r.status);
              throw new Error(msg);
            }
            var savedName = (data && data.saved) || compressed.name;
            state.photoPreviewCache[mid + ':' + savedName] = compressed.dataUrl;
            state.pendingPhotos = (state.pendingPhotos || []).filter(function (p) {
              return !(p && p.matter_id === mid && p.name === savedName);
            });
            if (Array.isArray(data && data.files)) {
              state.files = data.files;
              renderPipelineView();
            }
            showTmaToast('Uploaded ' + savedName + ' (' + formatPhotoBytes((data && data.bytes) || compressed.bytes) + ')', 'ok');
            if (options.skipReload) {
              return data;
            }
            return loadMatterDetail(mid).then(function () {
              return data;
            });
          });
        });
      })
      .catch(function (err) {
        console.warn('[tma] uploadSitePhoto failed:', err);
        showTmaToast('Photo upload failed: ' + (err && err.message ? err.message : 'Network error'), 'error');
        return null;
      })
      .finally(function () {
        if (manageBusy) {
          state.photoUploading = false;
          state.photoBatchProgress = null;
          updatePhotoUploadControls();
        }
      });
  }

  function uploadSitePhotos(fileList) {
    var files = Array.prototype.slice.call(fileList || []).filter(Boolean);
    if (!files.length) return Promise.resolve([]);
    if (files.length === 1) {
      return uploadSitePhoto(files[0]).then(function (res) { return [res]; });
    }
    var mid = normalizeMatterId(state.activeMatterId);
    if (!mid) {
      showTmaToast('Select or create a matter first', 'error');
      return Promise.resolve([]);
    }

    state.photoUploading = true;
    state.photoBatchProgress = { current: 1, total: files.length };
    updatePhotoUploadControls();
    haptic('light');

    var results = [];
    var anyOnlineSuccess = false;
    return files
      .reduce(function (chain, file, idx) {
        return chain.then(function () {
          state.photoBatchProgress = { current: idx + 1, total: files.length };
          updatePhotoUploadControls();
          return uploadSitePhoto(file, { inBatch: true, skipReload: true }).then(function (res) {
            results.push(res);
            if (res && !res.queued) {
              anyOnlineSuccess = true;
            }
          });
        });
      }, Promise.resolve())
      .then(function () {
        if (anyOnlineSuccess) {
          return loadMatterDetail(mid).then(function () { return results; });
        }
        return results;
      })
      .finally(function () {
        state.photoUploading = false;
        state.photoBatchProgress = null;
        updatePhotoUploadControls();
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
    var stage00Payload = null;
    var stage00BaseUpdatedAt = '';
    if (stg === '00') {
      stage00Payload = {
        matter_id: mid,
        selectedStage: '01',
        intake_summary: notes || (state.activeMatter && state.activeMatter.intake_summary) || '',
        gates: { '00': 'LOCKED' }
      };
      var syncMeta = typeof globalScope.getMatterSyncMeta === 'function' ? globalScope.getMatterSyncMeta(mid) : null;
      stage00BaseUpdatedAt = (
        (state.activeMatter && normalizeMatterId(state.activeMatter.matter_id) === mid && state.activeMatter.updated_at) ||
        (syncMeta && syncMeta.updated_at) ||
        ''
      );
      if (stage00BaseUpdatedAt) {
        stage00Payload.base_updated_at = stage00BaseUpdatedAt;
      }
      reqPromise = tmaApiFetch('/api/state', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(stage00Payload)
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
          if (r.status === 409 && ((data && (data.code === 'STATE_CONFLICT' || data.error === 'STATE_CONFLICT' || data.server_state)) || stg === '00')) {
            var serverState = (data && data.server_state && typeof data.server_state === 'object') ? data.server_state : null;
            var conflictMsg = (data && (data.message || data.error)) || 'Sync conflict (HTTP 409) — another session updated this matter.';
            if (typeof globalScope.setMatterConflict === 'function') {
              globalScope.setMatterConflict(mid, {
                message: conflictMsg,
                serverState: serverState,
                baseUpdatedAt: (data && data.base_updated_at) || stage00BaseUpdatedAt || null,
                serverUpdatedAt: (data && data.server_updated_at) || (serverState && serverState.updated_at) || null,
                source: 'live',
                offlineMutation: stage00Payload ? { patch: stage00Payload } : null
              });
            }
            renderConflictUi();
            showTmaToast('Sync conflict — review changes before overwriting', 'error');
            openTmaConflictModal(btn, mid);
            return null;
          }
          if (!r.ok) {
            throw new Error((data && (data.message || data.error)) || ('HTTP ' + r.status));
          }
          showTmaToast('Stage ' + stg.toUpperCase() + ' action completed for ' + mid, 'ok');
          if (notesEl) notesEl.value = '';
          clearStageNotesDraft(mid, stg);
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
    var currentStage = (state.matter && state.matter.selectedStage)
      ? String(state.matter.selectedStage).trim()
      : '';
    var stagePhrase = currentStage ? (' at Stage ' + currentStage) : '';
    var confirmMessage = 'Reinject matter ' + mid + stagePhrase + '? This re-queues the matter while preserving its entity, saved metadata, and current stage.';
    var confirmFn = typeof globalScope.openConfirmModal === 'function'
      ? globalScope.openConfirmModal
      : (typeof openConfirmModal === 'function' ? openConfirmModal : null);

    var confirmPromise;
    if (confirmFn) {
      confirmPromise = confirmFn({
        id: 'tma-reinject-confirm-modal',
        title: 'Reinject Matter?',
        message: confirmMessage,
        confirmLabel: 'Reinject Matter',
        cancelLabel: 'Cancel',
        tone: 'secondary',
        triggerEl: btn
      });
    } else {
      var tg = getTg();
      if (tg && typeof tg.showConfirm === 'function') {
        confirmPromise = new Promise(function (resolve) {
          tg.showConfirm(confirmMessage, function (ok) {
            resolve(Boolean(ok));
          });
        });
      } else {
        confirmPromise = Promise.resolve(false);
      }
    }

    return Promise.resolve(confirmPromise).then(function (confirmed) {
      if (!confirmed) return;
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
    });
  }

  function renderIntakeControls() {
    var grid = $('tma-entity-grid');
    var wlActive = isWhiteLabelSession();
    var entitiesToShow = wlActive
      ? TMA_ENTITIES.filter(function (ent) {
          if (ent.value === 'FieldIT-WhiteLabel') return true;
          if (globalScope.FlightDeckBranding && typeof globalScope.FlightDeckBranding.containsParentBrand === 'function') {
            return !globalScope.FlightDeckBranding.containsParentBrand(ent.value) && ent.defaultIsolated;
          }
          return ent.defaultIsolated;
        })
      : TMA_ENTITIES;

    if (wlActive && !entitiesToShow.some(function (e) { return e.value === state.intakeEntity; })) {
      state.intakeEntity = entitiesToShow.some(function (e) { return e.value === 'FieldIT-WhiteLabel'; })
        ? 'FieldIT-WhiteLabel'
        : (entitiesToShow.length ? entitiesToShow[0].value : 'FieldIT-WhiteLabel');
    }

    var wlDisplayName = wlActive ? getWhiteLabelDisplayName() : '';

    if (grid) {
      grid.textContent = '';
      entitiesToShow.forEach(function (ent) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'tma-entity-btn' + (state.intakeEntity === ent.value ? ' is-active' : '');
        btn.dataset.entity = ent.value;

        var title = document.createElement('span');
        if (wlActive && ent.value === 'FieldIT-WhiteLabel') {
          title.textContent = wlDisplayName ? (wlDisplayName + ' (White-Label)') : 'White-Label';
        } else {
          title.textContent = ent.label;
        }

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
        ? (wlActive ? 'Isolation Locked (White-Label)' : 'Isolation Locked (Client / FieldIT)')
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
      nickname: nickname || (state.intakeWorkOrderMode ? getDefaultWorkOrderTitle() : 'New Matter'),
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
          clearIntakeDraft();
          state.intakeWorkOrderMode = false;
          if (createdId) {
            prepareMatterSwitch(createdId);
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
      syncTroubleshootCardVisibility();
    }

    var hasConflict = renderConflictUi();
    if (!hasConflict) {
      var listFn = typeof globalScope.listUnifiedOfflineQueue === 'function' ? globalScope.listUnifiedOfflineQueue : null;
      if (listFn) {
        listFn()
          .then(function (items) {
            var pending = 0, failed = 0, paused = 0;
            (Array.isArray(items) ? items : []).forEach(function (it) {
              if (!it) return;
              if (it.status === 'failed') failed += 1;
              else { pending += 1; if (it.status === 'auth_paused') paused += 1; }
            });
            if (!renderConflictUi() && queueEl) {
              if (paused > 0) queueEl.textContent = 'Auth paused (' + pending + ' preserved)';
              else if (failed > 0 && pending > 0) queueEl.textContent = pending + ' pending · ' + failed + ' failed';
              else if (failed > 0) queueEl.textContent = failed + ' failed — review queue';
              else if (pending > 0) queueEl.textContent = pending + ' pending offline';
              else queueEl.textContent = '0 pending (Synced)';
            }
          })
          .catch(function (err) {
            console.warn('[tma] listUnifiedOfflineQueue failed:', err);
            if (queueEl) queueEl.textContent = '0 pending';
          });
      } else if (typeof globalScope.getPendingMutationCount === 'function') {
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
      if (w.ok && w.data) {
        clearAuthExpired();
        syncTroubleshootCardVisibility();
      } else {
        if (isAuthFailureStatus(w.status)) {
          markAuthExpired(w.status, (w.data && (w.data.message || w.data.error)) || w.error || '');
        }
        state.helpManualOpen = null;
        if (helpCard) {
          helpCard.hidden = false;
        }
        syncTroubleshootCardVisibility(true);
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
        state.intakeEntity = isWhiteLabelSession() ? 'FieldIT-WhiteLabel' : 'SpatialOps';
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
          titleEl.value = getDefaultWorkOrderTitle();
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
          prepareMatterSwitch(mid);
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
          updateDesktopLinks();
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
          updateDesktopLinks();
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

    var capturePhotoBtn = $('tma-btn-capture-photo');
    var photoInput = $('tma-photo-input');
    if (capturePhotoBtn && photoInput) {
      capturePhotoBtn.addEventListener('click', function () {
        if (!normalizeMatterId(state.activeMatterId)) {
          showTmaToast('Select or create a matter first', 'error');
          return;
        }
        haptic('light');
        photoInput.click();
      });
      photoInput.addEventListener('change', function () {
        var selectedFiles = Array.prototype.slice.call(photoInput.files || []);
        photoInput.value = '';
        if (selectedFiles.length > 0) {
          uploadSitePhotos(selectedFiles);
        }
      });
    }

    var previewModal = $('tma-photo-preview-modal');
    ensurePhotoPreviewDialog();
    var previewCloseBtn = $('tma-photo-preview-close');
    var previewDoneBtn = $('tma-photo-preview-done');
    var previewPrevBtn = $('tma-photo-preview-prev');
    var previewNextBtn = $('tma-photo-preview-next');
    var previewDeleteBtn = $('tma-photo-preview-delete');
    if (previewCloseBtn) {
      previewCloseBtn.addEventListener('click', closePhotoPreviewModal);
    }
    if (previewDoneBtn) {
      previewDoneBtn.addEventListener('click', closePhotoPreviewModal);
    }
    if (previewPrevBtn) {
      previewPrevBtn.addEventListener('click', function () {
        navigatePhotoPreview(-1);
      });
    }
    if (previewNextBtn) {
      previewNextBtn.addEventListener('click', function () {
        navigatePhotoPreview(1);
      });
    }
    if (previewDeleteBtn) {
      previewDeleteBtn.addEventListener('click', function () {
        var cur = state.photoPreview.items[state.photoPreview.index];
        if (!cur) return;
        if (cur.pending) {
          cancelPendingSitePhoto(cur);
        } else {
          confirmAndDeleteSitePhoto(cur.name, previewDeleteBtn);
        }
      });
    }
    if (previewModal) {
      previewModal.addEventListener('click', function (evt) {
        if (evt.target === previewModal) {
          closePhotoPreviewModal();
        }
      });
    }
    if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
      document.addEventListener('keydown', function (evt) {
        if (!state.photoPreview.open) return;
        if ($('tma-photo-delete-confirm-modal')) return;
        if (evt.key === 'ArrowLeft') {
          evt.preventDefault();
          navigatePhotoPreview(-1);
        } else if (evt.key === 'ArrowRight') {
          evt.preventDefault();
          navigatePhotoPreview(1);
        }
      });
    }

    var filterWrap = $('tma-matters-filter');
    if (filterWrap && typeof filterWrap.querySelectorAll === 'function') {
      filterWrap.querySelectorAll('.tma-seg-btn[data-matter-filter]').forEach(function (btn) {
        btn.addEventListener('click', function () {
          haptic('light');
          setMatterFilter(btn.dataset.matterFilter);
        });
      });
    }

    var openCloseoutBtn = $('tma-btn-open-closeout');
    if (openCloseoutBtn) {
      openCloseoutBtn.addEventListener('click', function () {
        openCloseoutSheet('closeout', openCloseoutBtn);
      });
    }

    var openReopenBtn = $('tma-btn-open-reopen');
    if (openReopenBtn) {
      openReopenBtn.addEventListener('click', function () {
        openCloseoutSheet('reopen', openReopenBtn);
      });
    }

    var closeoutSheet = $('tma-closeout-sheet');
    ensureCloseoutSheetDialog();
    var closeoutCloseBtn = $('tma-closeout-sheet-close');
    var closeoutCancelBtn = $('tma-closeout-cancel');
    var closeoutConfirmBtn = $('tma-closeout-confirm');
    if (closeoutCloseBtn) closeoutCloseBtn.addEventListener('click', closeCloseoutSheet);
    if (closeoutCancelBtn) closeoutCancelBtn.addEventListener('click', closeCloseoutSheet);
    if (closeoutConfirmBtn) closeoutConfirmBtn.addEventListener('click', submitLifecycleChange);
    if (closeoutSheet) {
      closeoutSheet.addEventListener('click', function (evt) {
        if (evt.target === closeoutSheet) closeCloseoutSheet();
      });
    }

    var deliverableSheet = $('tma-deliverable-sheet');
    ensureDeliverableSheetDialog();
    var deliverableCloseBtn = $('tma-deliverable-sheet-close');
    var deliverableDoneBtn = $('tma-deliverable-sheet-done');
    var deliverableDlBtn = $('tma-deliverable-sheet-download');
    if (deliverableCloseBtn) deliverableCloseBtn.addEventListener('click', closeDeliverablePreview);
    if (deliverableDoneBtn) deliverableDoneBtn.addEventListener('click', closeDeliverablePreview);
    if (deliverableDlBtn) {
      deliverableDlBtn.addEventListener('click', function () {
        if (state.deliverablePreview.filename) {
          downloadDeliverable(state.deliverablePreview.filename, deliverableDlBtn);
        }
      });
    }
    if (deliverableSheet) {
      deliverableSheet.addEventListener('click', function (evt) {
        if (evt.target === deliverableSheet) closeDeliverablePreview();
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

    var intakeTitleInput = $('tma-intake-title');
    if (intakeTitleInput) {
      intakeTitleInput.addEventListener('input', persistIntakeDraft);
    }
    var intakeScopeInput = $('tma-intake-scope');
    if (intakeScopeInput) {
      intakeScopeInput.addEventListener('input', persistIntakeDraft);
    }
    var stageNotesInput = $('tma-stage-action-notes');
    if (stageNotesInput) {
      stageNotesInput.addEventListener('input', persistStageNotesDraft);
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

    var authReopenBtn = $('tma-btn-auth-reopen');
    if (authReopenBtn) {
      authReopenBtn.addEventListener('click', function () {
        haptic('medium');
        var tg = getTg();
        if (state.inTelegram && tg && typeof tg.close === 'function') {
          try {
            tg.close();
            return;
          } catch (err) {
            console.warn('[tma] tg.close() failed, falling back to reload:', err);
          }
        }
        if (globalScope.location && typeof globalScope.location.reload === 'function') {
          globalScope.location.reload();
        }
      });
    }

    var authTokenBtn = $('tma-btn-auth-token');
    if (authTokenBtn) {
      authTokenBtn.addEventListener('click', function () {
        haptic('light');
        if (typeof globalScope.toggleAuthDrawer === 'function') {
          globalScope.toggleAuthDrawer(true);
        } else {
          showTmaToast('API token drawer unavailable — reopen from Telegram', 'error');
        }
      });
    }

    var authDismissBtn = $('tma-btn-auth-dismiss');
    if (authDismissBtn) {
      authDismissBtn.addEventListener('click', function () {
        haptic('light');
        dismissAuthBanner();
      });
    }

    var helpToggleBtn = $('tma-btn-toggle-help');
    if (helpToggleBtn) {
      helpToggleBtn.addEventListener('click', function () {
        haptic('light');
        var helpCard = $('tma-troubleshoot-card');
        var nextOpen = Boolean(helpCard && helpCard.hidden);
        state.helpManualOpen = nextOpen;
        syncTroubleshootCardVisibility(nextOpen);
      });
    }

    var reviewStatusBtn = $('tma-btn-status-review-conflict');
    if (reviewStatusBtn) {
      reviewStatusBtn.addEventListener('click', function () {
        openTmaConflictModal(reviewStatusBtn);
      });
    }

    var syncBtn = $('tma-btn-sync-queue');
    if (syncBtn && syncBtn.parentElement && !$('tma-btn-inspect-queue') && typeof document.createElement === 'function') {
      var inspectBtn = document.createElement('button');
      inspectBtn.id = 'tma-btn-inspect-queue';
      inspectBtn.type = 'button';
      inspectBtn.className = 'tma-btn tma-btn-compact';
      inspectBtn.textContent = 'Inspect Queue';
      inspectBtn.addEventListener('click', function () {
        haptic('light');
        if (typeof globalScope.openOfflineQueueDrawer === 'function') {
          globalScope.openOfflineQueueDrawer({ triggerEl: inspectBtn, onUpdated: function () { runDiagnostics(); } });
        }
      });
      if (typeof syncBtn.parentElement.insertBefore === 'function') syncBtn.parentElement.insertBefore(inspectBtn, syncBtn.nextSibling);
      else if (typeof syncBtn.parentElement.appendChild === 'function') syncBtn.parentElement.appendChild(inspectBtn);
    }
    var diagQueueEl = $('tma-diag-queue');
    if (diagQueueEl) {
      if (diagQueueEl.style) diagQueueEl.style.cursor = 'pointer';
      diagQueueEl.addEventListener('click', function () {
        if (typeof globalScope.openOfflineQueueDrawer === 'function') {
          globalScope.openOfflineQueueDrawer({ triggerEl: diagQueueEl, onUpdated: function () { runDiagnostics(); } });
        }
      });
    }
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
            var pausedAuth = Boolean(replayRes.pausedAuth || (flushRes && flushRes.status === 'auth_required'));
            var droppedClientError = Number(replayRes.droppedClientError || replayRes.failedClientError) || 0;
            var flushRemaining = Number(flushRes.remaining) || 0;
            var replayRemaining = Number(replayRes.remaining) || 0;
            var totalRemaining = flushRemaining + replayRemaining;
            if (pausedAuth) {
              showTmaToast('Sync paused — sign in or reopen from Telegram. Queued edits are preserved.', 'error');
              runDiagnostics();
              return;
            }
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
            if (state.activeMatterId) {
              loadMatterDetail(state.activeMatterId);
            } else {
              reconcilePendingPhotos();
            }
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
      try { if (typeof tg.ready === 'function') tg.ready(); } catch (err) { console.warn('[tma] tg.ready() failed:', err); }
      try { if (typeof tg.expand === 'function') tg.expand(); } catch (err) { console.warn('[tma] tg.expand() failed:', err); }
      applyTelegramTheme(tg);
      try {
        if (typeof tg.onEvent === 'function') {
          tg.onEvent('themeChanged', function () {
            applyTelegramTheme(tg);
            if (globalScope.FlightDeckTMA && typeof globalScope.FlightDeckTMA.syncBrandColors === 'function') {
              globalScope.FlightDeckTMA.syncBrandColors(tg, document, globalScope);
            }
          });
        }
      } catch (err) {
        console.warn('[tma] tg.onEvent(themeChanged) failed:', err);
      }

      if (tg.BackButton && typeof tg.BackButton.onClick === 'function') {
        tg.BackButton.onClick(function () {
          if (closeTopOverlay()) {
            return;
          }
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

    // Parse deep-link query params (?view=...&matter=MAT-...) and Telegram start_param / tgWebAppStartParam
    var params = new URLSearchParams(window.location.search || '');
    var urlMatter = normalizeMatterId(params.get('matter') || params.get('matter_id'));
    var urlView = params.get('view');
    var urlStage = params.get('stage');
    var startDeepLink = resolveTelegramStartParam(tg, window.location);

    if (urlMatter) {
      state.activeMatterId = urlMatter;
    } else if (startDeepLink.matterId) {
      state.activeMatterId = startDeepLink.matterId;
    }

    var initialView = urlView || ((!urlMatter && startDeepLink.matterId) ? 'pipeline' : 'home');

    if (urlStage && String(urlStage).trim()) {
      state.selectedStage = normalizeStageKey(urlStage);
      state.explicitUrlStage = true;
    } else if (!urlMatter && startDeepLink.matterId && startDeepLink.stage) {
      state.selectedStage = startDeepLink.stage;
      state.explicitUrlStage = true;
    } else {
      state.explicitUrlStage = false;
    }

    bindEvents();
    if (!modalLifecycleUnsub && typeof globalScope.onFlightdeckModalLifecycle === 'function') {
      modalLifecycleUnsub = globalScope.onFlightdeckModalLifecycle(function (phase, detail) {
        if (!detail || !detail.id) return;
        if (phase === 'open') {
          pushOverlay(detail.id, detail.close);
        } else if (phase === 'close') {
          removeOverlay(detail.id);
        }
      });
    }
    if (!tmaDirtyGuardUnsub && typeof globalScope.registerDirtyGuard === 'function') {
      tmaDirtyGuardUnsub = globalScope.registerDirtyGuard(hasTmaUnsavedInput);
    }
    restoreIntakeDraft();
    renderAuthBanner();
    syncTroubleshootCardVisibility();
    if (typeof globalScope.hydrateTenantOnBoot === 'function') {
      globalScope.hydrateTenantOnBoot();
    }
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
      window.addEventListener('flightdeck:auth-retry', function () {
        state.authBannerDismissedKey = '';
        Promise.resolve(loadMatters()).then(function () {
          if (state.view === 'pipeline' && state.activeMatterId) {
            return loadMatterDetail(state.activeMatterId);
          }
          if (state.view === 'status') {
            return runDiagnostics();
          }
          return null;
        });
      });
      window.addEventListener('flightdeck:queue-updated', function () {
        reconcilePendingPhotos(state.activeMatterId);
      });
      window.addEventListener('flightdeck:brand-hydrated', function (evt) {
        var detail = evt && evt.detail ? evt.detail : null;
        var hydratedName = (
          detail && (detail.brandName || (detail.kit && detail.kit.identity && detail.kit.identity.brand_name))
        ) || '';
        if (hydratedName) {
          state.whiteLabelBrandName = String(hydratedName).trim();
        }
        renderIntakeControls();
        updateDesktopLinks();
      });
      var handleUnloadBlobCleanup = function () {
        cancelPendingPhotoFetches('');
        revokePhotoBlobUrls();
        revokeDeliverablePreviewBlobUrl();
      };
      window.addEventListener('pagehide', handleUnloadBlobCleanup);
      window.addEventListener('beforeunload', handleUnloadBlobCleanup);
    }
    if (typeof globalScope.subscribeSyncStatus === 'function') {
      globalScope.subscribeSyncStatus(function (syncStatus) {
        renderConflictUi(syncStatus);
      });
    } else {
      renderConflictUi();
    }
    if (isWhiteLabelSession()) {
      state.intakeEntity = 'FieldIT-WhiteLabel';
      state.intakeIsolated = true;
    }
    renderIntakeControls();
    switchView(initialView, { skipHistory: true, silent: true });
  }

  globalScope.FlightDeckTmaApp = {
    state: state,
    stages: TMA_STAGES,
    buildTmaStages: buildTmaStages,
    switchView: switchView,
    loadMatters: loadMatters,
    loadMatterDetail: loadMatterDetail,
    runDiagnostics: runDiagnostics,
    getReferencePhotos: getReferencePhotos,
    buildCompressedPhotoName: buildCompressedPhotoName,
    compressImageFile: compressImageFile,
    fetchPhotoBlobUrl: fetchPhotoBlobUrl,
    loadPhotoPreviewSource: loadPhotoPreviewSource,
    revokePhotoBlobUrls: revokePhotoBlobUrls,
    cancelPendingPhotoFetches: cancelPendingPhotoFetches,
    updatePhotoUploadControls: updatePhotoUploadControls,
    uploadSitePhoto: uploadSitePhoto,
    uploadSitePhotos: uploadSitePhotos,
    cancelPendingSitePhoto: cancelPendingSitePhoto,
    deleteSitePhoto: deleteSitePhoto,
    confirmAndDeleteSitePhoto: confirmAndDeleteSitePhoto,
    openPhotoPreviewModal: openPhotoPreviewModal,
    closePhotoPreviewModal: closePhotoPreviewModal,
    reconcilePendingPhotos: reconcilePendingPhotos,
    renderSitePhotosSection: renderSitePhotosSection,
    renderConflictUi: renderConflictUi,
    openConflictModal: openTmaConflictModal,
    renderAuthBanner: renderAuthBanner,
    markAuthExpired: markAuthExpired,
    clearAuthExpired: clearAuthExpired,
    applyTelegramTheme: applyTelegramTheme,
    resolveTelegramStartParam: resolveTelegramStartParam,
    updateDesktopLinks: updateDesktopLinks,
    setMatterFilter: setMatterFilter,
    computeTmaLifecycleState: computeTmaLifecycleState,
    computeTmaCloseoutReadiness: computeTmaCloseoutReadiness,
    renderLifecycleCard: renderLifecycleCard,
    openCloseoutSheet: openCloseoutSheet,
    closeCloseoutSheet: closeCloseoutSheet,
    submitLifecycleChange: submitLifecycleChange,
    classifyDeliverableKind: classifyDeliverableKind,
    openDeliverablePreview: openDeliverablePreview,
    closeDeliverablePreview: closeDeliverablePreview,
    revokeDeliverablePreviewBlobUrl: revokeDeliverablePreviewBlobUrl,
    syncTroubleshootCardVisibility: syncTroubleshootCardVisibility,
    hasOpenOverlay: hasOpenOverlay,
    closeTopOverlay: closeTopOverlay,
    hasUnsavedInput: hasTmaUnsavedInput,
    init: initTmaApp
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initTmaApp);
  } else {
    initTmaApp();
  }
})(typeof window !== 'undefined' ? window : globalThis);
