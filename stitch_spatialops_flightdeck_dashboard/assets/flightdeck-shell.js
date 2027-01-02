'use strict';
const RAIL_INSPECTOR_CACHE_TTL_MS = 30000;
const _railInspectorCache = {};
function _railInspectorCacheKey(matterId, tenantIdOverride) {
 const tid = tenantIdOverride !== undefined
  ? String(tenantIdOverride || '').trim()
  : (typeof getActiveTenantId === 'function' ? getActiveTenantId() : '');
 return tid + '\n' + String(matterId || '');
}
function invalidateRailInspectorCache(matterId, options) {
 const opts = options && typeof options === 'object' ? options : {};
 if (opts.preserveRailInspectorCache) return;
 const mid = matterId ? String(matterId) : '';
 if (!mid) {
  Object.keys(_railInspectorCache).forEach(function (k) {
   delete _railInspectorCache[k];
  });
  return;
 }
 const key = _railInspectorCacheKey(mid, opts.tenantId);
 delete _railInspectorCache[key];
}
if (typeof onReadCacheInvalidate === 'function') {
 onReadCacheInvalidate(invalidateRailInspectorCache);
}
function isMainFlightDeckPath() {
 const p = (window.location && window.location.pathname) || '';
 return p === '/' || p === '/index.html';
}
function isPipelineRailPath() {
 const p = (window.location && window.location.pathname) || '';
 if (p === '/pipeline.html' || p.endsWith('/pipeline.html')) return true;
 if (typeof document !== 'undefined' && document && typeof document.getElementById === 'function') {
  return Boolean(document.getElementById('pipeline-rail'));
 }
 return false;
}
function mountPipelineStepper() {
 const header = document.querySelector('header');
 if (!header || document.getElementById('fd-pipeline-stepper')) return;
 const nav = document.createElement('nav');
 nav.id = 'fd-pipeline-stepper';
 nav.setAttribute('aria-label', 'Global Pipeline Stepper');
 nav.className = 'bg-surface-container-low border-b border-outline-variant px-3 md:px-2xl py-1 flex flex-wrap items-center justify-between gap-sm z-20';
 const left = document.createElement('div');
 left.id = 'fd-pipeline-stepper-track';
 left.className = 'flex items-center gap-xs overflow-x-auto no-scrollbar py-0.5 min-w-0 flex-1';
 const activeMid = activeMatterId();
 const homeLink = document.createElement('a');
 homeLink.href = buildMatterUrl(STAGE_ROUTES.landing, activeMid);
 homeLink.dataset.stepKey = 'landing';
 homeLink.className = 'inline-flex items-center gap-1 px-sm py-1 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant hover:border-primary hover:text-primary transition-colors shrink-0';
 homeLink.title = 'Return to Launchpad (Alt+H)';
 homeLink.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">home</span><span>Launchpad</span>';
 left.appendChild(homeLink);
 const currentView = detectCurrentViewKey();
 const railLink = document.createElement('a');
 railLink.href = buildMatterUrl(STAGE_ROUTES.rail, activeMid);
 railLink.dataset.stepKey = 'rail';
 railLink.title = '6-Stage Pipeline Command Rail (Alt+R)';
 railLink.className = 'inline-flex items-center gap-1 px-sm py-1 rounded border font-mono text-mono-sm transition-colors shrink-0 ' +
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
  a.href = buildMatterUrl(STAGE_ROUTES[step.key], activeMid);
  a.dataset.stepKey = step.key;
  a.className = 'fd-step-pill inline-flex items-center gap-1.5 px-sm py-1 rounded border font-mono text-mono-sm transition-colors shrink-0';
  const dot = document.createElement('span');
  dot.className = 'fd-step-dot w-1.5 h-1.5 rounded-full bg-outline-variant';
  const labelSpan = document.createElement('span');
  labelSpan.textContent = String(step.label || '');
  a.appendChild(dot);
  a.appendChild(labelSpan);
  left.appendChild(a);
 });
 const right = document.createElement('div');
 right.id = 'fd-stepper-right';
 right.className = 'hidden md:flex items-center gap-sm font-mono text-mono-sm text-on-surface-variant shrink-0';
 right.innerHTML =
  '<button type="button" id="fd-cmdk-trigger" class="inline-flex items-center gap-1.5 px-sm py-1 rounded bg-surface border border-outline-variant text-on-surface-variant hover:border-primary hover:text-primary transition-colors cursor-pointer shrink-0" title="Open Command Palette (Cmd+K / Ctrl+K)">' +
   '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">search</span>' +
   '<span>Command</span>' +
   '<kbd class="px-1 rounded bg-surface-container border border-outline-variant text-[10px] text-primary">⌘K</kbd>' +
  '</button>';
 const cmdkBtn = right.querySelector('#fd-cmdk-trigger');
 if (cmdkBtn) {
  cmdkBtn.addEventListener('click', function () {
   if (typeof window.openCommandPalette === 'function') {
    window.openCommandPalette(cmdkBtn);
   }
  });
 }
 nav.appendChild(left);
 nav.appendChild(right);
 header.insertAdjacentElement('afterend', nav);
 let didInitialScroll = false;
 function syncStepperFade() {
  const hasOverflow = left.scrollWidth > left.clientWidth + 2;
  const atEnd = (left.scrollLeft + left.clientWidth) >= (left.scrollWidth - 2);
  if (hasOverflow && !atEnd) {
   left.classList.add('fd-stepper-scroll-fade');
  } else {
   left.classList.remove('fd-stepper-scroll-fade');
  }
 }
 function scrollActiveStepperPillIntoView(opts) {
  if (!left.clientWidth || left.scrollWidth <= left.clientWidth + 2) {
   syncStepperFade();
   return;
  }
  const active = left.querySelector('.fd-step-pill[aria-current="page"], .fd-step-pill[aria-current="step"]');
  if (!active) {
   syncStepperFade();
   return;
  }
  const reduced = typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const instant = !didInitialScroll || Boolean(opts && opts.instant) || reduced;
  didInitialScroll = true;
  const lr = left.getBoundingClientRect();
  const pr = active.getBoundingClientRect();
  const maxScroll = Math.max(0, left.scrollWidth - left.clientWidth);
  const target = Math.max(0, Math.min(maxScroll, left.scrollLeft + (pr.left - lr.left) - (left.clientWidth - pr.width) / 2));
  if (!instant && typeof left.scrollTo === 'function') {
   left.scrollTo({ left: target, behavior: 'smooth' });
  } else {
   left.scrollLeft = target;
  }
  syncStepperFade();
 }
 nav._syncStepperFade = syncStepperFade;
 nav._scrollActiveStepperPillIntoView = scrollActiveStepperPillIntoView;
 function syncStepperOnLayout() {
  scrollActiveStepperPillIntoView({ instant: true });
 }
 left.addEventListener('scroll', syncStepperFade, { passive: true });
 window.addEventListener('resize', syncStepperOnLayout, { passive: true });
 syncStepperFade();
 if (typeof window.requestAnimationFrame === 'function') {
  window.requestAnimationFrame(syncStepperOnLayout);
 }
 if (typeof window.setTimeout === 'function') {
  window.setTimeout(syncStepperOnLayout, 180);
 } else if (typeof setTimeout === 'function') {
  setTimeout(syncStepperOnLayout, 180);
 }
 if (typeof mountStageFlowNav === 'function') mountStageFlowNav();
 refreshStepperVisuals(loadState());
 mountLifecycleStatusBar();
 refreshBillingDunningStrip(loadState());
 window.addEventListener('hashchange', function () {
  refreshStepperVisuals(loadState());
 });
 window.addEventListener('popstate', function () {
  refreshStepperVisuals(loadState());
 });
}
function refreshStepperVisuals(state) {
 const stepper = document.getElementById('fd-pipeline-stepper');
 if (!stepper) return;
 const currentView = detectCurrentViewKey();
 const gates = (state && state.gates) || {};
 const mid = (state && state.matter_id) || activeMatterId();
 stepper.querySelectorAll('a[data-step-key]').forEach(function (link) {
  const key = link.dataset.stepKey;
  if (key && STAGE_ROUTES[key]) {
   link.href = buildMatterUrl(STAGE_ROUTES[key], mid);
  }
 });
 const flowNav = document.getElementById('fd-stage-flow-nav');
 if (flowNav) {
  flowNav.querySelectorAll('a[data-flow-key]').forEach(function (link) {
   const key = link.dataset.flowKey;
   if (key && STAGE_ROUTES[key]) {
    link.href = buildMatterUrl(STAGE_ROUTES[key], mid);
   }
  });
 }
 document.querySelectorAll('a[href]').forEach(function (a) {
  const rawHref = a.getAttribute('href') || '';
  if (
   rawHref === '/#pipeline-rail' ||
   rawHref === '/pipeline.html' ||
   rawHref.indexOf('/stage_') === 0 ||
   rawHref === '/branding.html' ||
   rawHref === '/tma.html'
  ) {
   a.href = buildMatterUrl(rawHref, mid);
  }
 });
 const railPill = stepper.querySelector('[data-step-key="rail"]');
 if (railPill) {
  railPill.className = 'inline-flex items-center gap-1 px-sm py-1 rounded border font-mono text-mono-sm transition-colors shrink-0 ' +
   (currentView === 'rail'
    ? 'bg-primary-container border-primary text-on-primary-container font-semibold'
    : 'bg-surface border-outline-variant text-on-surface-variant hover:border-primary hover:text-primary');
 }
 stepper.querySelectorAll('.fd-step-pill').forEach(function (pill) {
  const key = pill.dataset.stepKey;
  const isCurrent = currentView === key;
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
  pill.className = 'fd-step-pill inline-flex items-center gap-1.5 px-sm py-1 rounded border font-mono text-mono-sm transition-colors shrink-0 ' +
   (isCurrent
    ? 'is-active bg-primary-container border-primary text-on-primary-container font-semibold'
    : 'bg-surface border-outline-variant text-on-surface-variant hover:border-primary hover:text-on-surface');
  if (isCurrent) {
   pill.setAttribute('aria-current', 'page');
  } else {
   pill.removeAttribute('aria-current');
  }
  if (verdict) {
   pill.title = stepTitle(key, verdict);
  }
 });
 if (typeof stepper._scrollActiveStepperPillIntoView === 'function') {
  stepper._scrollActiveStepperPillIntoView();
 }
 refreshBillingDunningStrip(state);
}
function stepTitle(key, verdict) {
 return 'Stage ' + key.toUpperCase() + ' · Gate: ' + verdict;
}
const CLEARED_GATE_VERDICTS = new Set([
 'APPROVED',
 'LOCKED',
 'PREWORK_LOCKED',
 'SPECS_LOCKED',
 'PASS',
 'VERIFIED',
 'COMMITTED',
 'FROZEN',
 'SHIPPED'
]);
const RAIL_WORKSPACE_GATES = new Set(['01', '01b', '02', '02b', '02c', '03-m2', '04']);
function isRailStageGateCleared(stageKey, state) {
 const v = String(((state && state.gates) || {})[stageKey] || '').toUpperCase();
 if (!v) return false;
 if (CLEARED_GATE_VERDICTS.has(v) || v === 'CLEARED' || v === 'PILOT_ZERO' || v.startsWith('COMMITTED_') || v.startsWith('SHIPPED_')) return true;
 if ((stageKey === '02' || stageKey === '02b') && (v === 'FILES_PRODUCED' || v === 'COMPLETED' || v === 'DONE' || v.startsWith('REVISED_'))) return true;
 if (stageKey === '03-m2' && (v === 'DRAFT_STAGED' || v === 'INVOICED' || v === 'PAID')) return true;
 return false;
}
function refreshRailGateBadges(state) {
 if (!isPipelineRailPath() || !state) return;
 const hasMatter = Boolean(state.matter_id && String(state.matter_id).trim());
 const gates = state.gates || {};
 document.querySelectorAll('.stage-card[data-stage]').forEach(function (card) {
  const stg = card.dataset.stage;
  const verdict = (gates[stg] || '').toUpperCase();
  const isActive = state.selectedStage === stg;
  card.classList.remove('fd-stage-active', 'fd-stage-brake');
  if (isActive) {
   card.classList.add('fd-stage-active');
  } else if (hasMatter && stg === '03-m1' && verdict !== 'APPROVED') {
   card.classList.add('fd-stage-brake');
  }
  const trigger = card.querySelector('.stage-select-trigger');
  if (trigger) {
   trigger.setAttribute('aria-pressed', String(isActive));
  }
 });
 const pb = 'inline-flex items-center px-sm py-0.5 rounded-full border font-mono text-mono-sm tracking-wide ';
 const pOk = pb + 'bg-primary-container text-on-primary-container border-primary';
 const pWarn = pb + 'bg-secondary-container text-on-secondary-container border-secondary';
 const pMuted = pb + 'bg-surface text-on-surface-variant border-outline-variant';
 const preworkPill = document.getElementById('prework-lock-pill');
 if (preworkPill) {
  const g01 = hasMatter ? String(gates['01'] || '').toUpperCase() : '';
  const isLocked = hasMatter && (g01 === 'LOCKED' || g01 === 'PREWORK_LOCKED' || g01 === 'SPECS_LOCKED' || g01 === 'APPROVED');
  const isHeld = hasMatter && (g01.includes('HOLD') || g01.includes('HELD'));
  if (isLocked) {
   preworkPill.textContent = 'LOCKED · STAGE 01';
   preworkPill.className = pOk;
  } else if (isHeld) {
   preworkPill.textContent = 'HELD · STAGE 01';
   preworkPill.className = pWarn;
  } else {
   preworkPill.textContent = 'UNLOCKED · STAGE 01';
   preworkPill.className = pMuted;
  }
 }
 const mom = document.getElementById('mom-rail-badge');
 if (mom) {
  const mb = 'font-mono text-mono-sm px-sm py-xs rounded border tabular-nums ';
  const g01b = hasMatter ? String(gates['01b'] || '').toUpperCase() : '';
  const sc = hasMatter && state.viability_score != null && state.viability_score !== '' ? Number(state.viability_score) : null;
  if (!hasMatter || sc == null || isNaN(sc)) {
   mom.textContent = hasMatter ? 'NOT RUN · PENDING' : 'AWAITING SCORE';
   mom.className = mb + 'bg-surface-container text-on-surface-variant border-outline-variant';
  } else {
   const v = (g01b && g01b !== 'PENDING' ? g01b : 'SCORED').replace(/_/g, ' ');
   mom.textContent = sc.toFixed(1) + ' / 100 · ' + v;
   mom.className = mb + (v.includes('HOLD')
    ? 'bg-secondary-container text-on-secondary-container border-secondary'
    : 'bg-tertiary-container text-on-tertiary-container border-tertiary');
  }
 }
 const pilotPill = document.getElementById('pilot-zero-pill');
 if (pilotPill) {
  if (!hasMatter) {
   pilotPill.textContent = 'NO QUOTE ACTIVE';
   pilotPill.className = pMuted;
  } else {
   const p = resolveMatterPricing(state);
   if (p.tier === 'PILOT_ZERO') {
    pilotPill.textContent = 'ACTIVE · $0 PILOT';
    pilotPill.className = pOk;
   } else {
    pilotPill.textContent = 'STANDARD · ' + String(p.tierLabel || 'Partner (-25%)').toUpperCase();
    pilotPill.className = pMuted;
   }
  }
 }
 const freezePill = document.getElementById('freeze-ship-pill');
 if (freezePill) {
  if (!hasMatter) {
   freezePill.textContent = 'NO MATTER';
   freezePill.className = pMuted;
  } else if (state.frozenRelease) {
   freezePill.textContent = 'FROZEN · SHIPPED';
   freezePill.className = pOk;
  } else {
   freezePill.textContent = 'UNFROZEN · DRAFT';
   freezePill.className = pMuted;
  }
 }
 const progressFill = document.getElementById('fd-rail-progress-fill');
 const progressBar = document.getElementById('fd-rail-progress-bar');
 const progressPct = document.getElementById('fd-rail-progress-pct');
 if (progressFill && Array.isArray(PIPELINE_STEPS) && PIPELINE_STEPS.length) {
  let pct = 0;
  if (hasMatter) {
   const clearedCount = PIPELINE_STEPS.filter(function (step) {
    const v = String(gates[step.key] || '').trim().toUpperCase();
    return CLEARED_GATE_VERDICTS.has(v);
   }).length;
   pct = Math.min(100, Math.max(0, Math.round((clearedCount / PIPELINE_STEPS.length) * 100)));
  }
  progressFill.style.width = pct + '%';
  if (progressBar) progressBar.setAttribute('aria-valuenow', String(pct));
  if (progressPct) progressPct.textContent = pct + '%';
 }
}
function mountHeaderSyncPill(classBtn) {
 const header = document.querySelector('header');
 if (!header || document.getElementById('fd-sync-status-pill')) return;
 const directChildren = Array.prototype.slice.call(header.children || []);
 const leftGroup = directChildren[0] || null;
 const entityNav = header.querySelector('nav[aria-label="Entity switcher"]');
 const rightGroup = directChildren.find(function (el) {
  return el !== leftGroup && el !== entityNav;
 }) || null;
 const pill = document.createElement('div');
 pill.id = 'fd-sync-status-pill';
 pill.setAttribute('role', 'status');
 pill.setAttribute('aria-live', 'polite');
 pill.dataset.syncState = 'no_matter';
 pill.className = 'fd-sync-pill inline-flex items-center gap-xs px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant shrink-0';
 const dot = document.createElement('span');
 dot.id = 'fd-sync-status-dot';
 dot.className = 'w-2 h-2 rounded-full border border-outline-variant bg-transparent shrink-0';
 dot.setAttribute('aria-hidden', 'true');
 const label = document.createElement('span');
 label.id = 'fd-sync-status-label';
 label.className = 'tabular-nums whitespace-nowrap';
 label.textContent = 'No Matter';
 const retryBtn = document.createElement('button');
 retryBtn.type = 'button';
 retryBtn.id = 'fd-sync-retry-btn';
 retryBtn.hidden = true;
 retryBtn.textContent = 'Retry';
 retryBtn.className = 'px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary transition-colors cursor-pointer shrink-0';
 const queueBtn = document.createElement('button');
 queueBtn.type = 'button';
 queueBtn.id = 'fd-sync-queue-btn';
 queueBtn.hidden = true;
 queueBtn.textContent = 'Queue';
 queueBtn.className = 'px-xs py-0.5 rounded bg-surface text-on-surface border border-outline-variant font-mono text-mono-sm hover:border-primary transition-colors cursor-pointer shrink-0';
 const reviewBtn = document.createElement('button');
 reviewBtn.type = 'button';
 reviewBtn.id = 'fd-sync-review-btn';
 reviewBtn.hidden = true;
 reviewBtn.textContent = 'Review Conflict';
 reviewBtn.className = 'px-xs py-0.5 rounded bg-error text-on-error border border-error font-mono text-mono-sm hover:opacity-90 transition-colors cursor-pointer shrink-0';
 pill.appendChild(dot);
 pill.appendChild(label);
 pill.appendChild(retryBtn);
 pill.appendChild(queueBtn);
 pill.appendChild(reviewBtn);
 (rightGroup || header).appendChild(pill);
 function renderSyncStatus(status) {
  if (!status) return;
  pill.dataset.syncState = status.state;
  const count = Number(status.pendingCount) || 0, failed = Number(status.failedCount) || 0, conflicts = Number(status.conflictCount) || 0;
  let borderClass = 'border-outline-variant text-on-surface', dotClass = 'bg-success', text = 'Synced', showRetry = false, showQueue = count > 0 || failed > 0 || conflicts > 0, showReview = false;
  if (status.state === 'no_matter') { borderClass = 'border-outline-variant text-on-surface-variant'; dotClass = 'border border-outline-variant bg-transparent'; text = 'No Matter'; }
  else if (status.state === 'not_found') { borderClass = 'border-warning text-warning'; dotClass = 'bg-warning'; text = 'Not Found'; }
  else if (status.state === 'conflict') { borderClass = 'border-error text-error'; dotClass = 'bg-error'; text = (conflicts || count) > 0 ? ('Conflict (' + (conflicts || count) + ')') : 'Conflict'; showReview = true; reviewBtn.title = 'Inspect diverged fields before keeping local edits or accepting server state'; }
  else if (status.state === 'syncing') { borderClass = 'border-primary text-primary'; dotClass = 'bg-primary fd-live-dot'; text = 'Syncing'; }
  else if (status.state === 'auth_paused') { borderClass = 'border-warning text-warning'; dotClass = 'bg-warning'; text = 'Auth Paused (' + count + ')'; showRetry = true; retryBtn.title = 'Re-authenticate and retry queued offline edits'; }
  else if (status.state === 'failed') { borderClass = 'border-error text-error'; dotClass = 'bg-error'; text = 'Sync Failed (' + failed + ')'; showQueue = true; queueBtn.title = 'Inspect, retry, or discard failed offline edits'; }
  else if (status.state === 'offline') { borderClass = 'border-secondary text-on-secondary-container bg-secondary-container'; dotClass = 'bg-secondary'; text = count > 0 ? ('Offline (' + count + ' pending' + (failed > 0 ? (', ' + failed + ' failed') : '') + ')') : (failed > 0 ? ('Offline (' + failed + ' failed)') : 'Offline'); showRetry = count > 0; retryBtn.title = 'Retry syncing queued offline edits'; }
  else if (status.state === 'pending') { borderClass = 'border-secondary text-secondary'; dotClass = 'bg-secondary'; text = 'Offline (' + count + ' pending' + (failed > 0 ? (', ' + failed + ' failed') : '') + ')'; showRetry = true; retryBtn.title = 'Retry syncing queued edits now'; }
  pill.className = 'fd-sync-pill inline-flex items-center gap-xs px-sm py-xs rounded bg-surface border font-mono text-mono-sm shrink-0 ' + borderClass;
  dot.className = 'w-2 h-2 rounded-full shrink-0 ' + dotClass;
  label.textContent = text;
  retryBtn.hidden = !showRetry; queueBtn.hidden = !showQueue; reviewBtn.hidden = !showReview;
 }
 retryBtn.addEventListener('click', function () {
  const mid = activeMatterId();
  const curStatus = typeof getSyncStatus === 'function' ? getSyncStatus(mid) : null;
  if (curStatus && curStatus.state === 'conflict') {
   if (typeof openConflictResolutionModal === 'function') {
    openConflictResolutionModal({ matterId: mid, triggerEl: reviewBtn });
   }
   return;
  }
  if (typeof flushOfflineQueue === 'function') {
   flushOfflineQueue().then(function (res) {
    if (res && !res.pausedAuth && res.remaining === 0 && res.failed === 0 && !res.hadError) {
     showToast('Queued edits synced to server', 'ok');
    }
   });
  } else if (typeof flushOutbox === 'function') {
   flushOutbox(mid, { force: false, bypassBackoff: true }).then(function (res) {
    if (res && res.status === 'synced') showToast('Queued edits synced to server', 'ok');
   });
  }
 });
 queueBtn.addEventListener('click', function () {
  if (typeof openOfflineQueueDrawer === 'function') {
   openOfflineQueueDrawer({ triggerEl: queueBtn });
  }
 });
 reviewBtn.addEventListener('click', function () {
  const mid = activeMatterId();
  if (typeof openConflictResolutionModal !== 'function') return;
  openConflictResolutionModal({
   matterId: mid,
   triggerEl: reviewBtn,
   onResolved: function (resolution) {
    if (resolution && resolution.action === 'accept_server' && resolution.state && resolution.matterId === activeMatterId()) {
     const merged = resolution.state;
     const scopeInput = document.getElementById('fd-stage00-scope');
     if (scopeInput) scopeInput.value = merged.intake_summary || '';
     if (typeof applyEntityVisuals === 'function') applyEntityVisuals(merged.entity);
     if (classBtn && typeof applyClassificationVisuals === 'function') {
      applyClassificationVisuals(classBtn, merged.isolated);
     }
     if (typeof hydrateDynamicMatterDOM === 'function') hydrateDynamicMatterDOM(merged);
    }
   }
  });
 });
 if (typeof subscribeSyncStatus === 'function') {
  subscribeSyncStatus(renderSyncStatus);
 }
}
function _fdIsTenantSubdomain() {
 const docEl = document.documentElement;
 if (docEl && docEl.dataset && docEl.dataset.tenantSlug) {
  return true;
 }
 const host = (window.location && window.location.hostname ? window.location.hostname : '').toLowerCase();
 return host.endsWith('.fieldit.app');
}
function _fdEnt(v) {
 return v || (_fdIsTenantSubdomain() ? ((window.__fdTenantBrand && window.__fdTenantBrand.display_name) || (document.documentElement.dataset || {}).tenantName || 'Operations') : 'SpatialOps');
}
function _fdResolveTenantEmblem() {
 const docEl = document.documentElement;
 const ds = (docEl && docEl.dataset) || {};
 let cssLogo = '';
 try {
  const rawCssLogo = getComputedStyle(docEl).getPropertyValue('--fd-tenant-logo-url').trim();
  const m = rawCssLogo.match(/^url\(["']?(.+?)["']?\)$/i);
  if (m && m[1]) cssLogo = m[1];
 } catch (err) { console.warn('[flightdeck]', err); }
 return {
  src: ds.tenantLogo || cssLogo || '/favicon.svg',
  alt: ds.tenantName || 'Operations Portal'
 };
}
function isFieldItWhiteLabelState(state, tenantBrand) {
 if (_fdIsTenantSubdomain()) return true;
 const ent = String((state && state.entity) || '').trim().toLowerCase();
 if (ent === 'fieldit' || ent === 'fieldit-whitelabel' || ent === 'it_whitelabel' || ent === 'it field services') {
  return true;
 }
 return Boolean(tenantBrand && (tenantBrand.white_label_mode || tenantBrand.configured));
}
function applyTenantBrandToShell(brand) {
 if (!brand || typeof brand !== 'object') return;
 window.__fdTenantBrand = brand;
 const rootStyle = document.documentElement.style;
 if (brand.primary) rootStyle.setProperty('--fd-brand-primary', brand.primary);
 if (brand.accent) rootStyle.setProperty('--fd-brand-accent', brand.accent);
 if (brand.background) rootStyle.setProperty('--fd-brand-bg', brand.background);
 if (brand.panel) rootStyle.setProperty('--fd-brand-panel', brand.panel);
 if (brand.masthead_text) rootStyle.setProperty('--fd-brand-text', brand.masthead_text);
 const displayName = String(brand.display_name || 'White-Label Operations').trim();
 const emblem = document.querySelector('.fd-brand-compass');
 if (emblem) {
  emblem.alt = displayName;
  if (brand.logo_url) {
   emblem.src = brand.logo_url;
   emblem.hidden = false;
  }
 }
 const brandTitleEl = document.querySelector('.fd-brand-lockup h1, .fd-brand-lockup .font-display, .fd-brand-lockup .font-headline');
 if (brandTitleEl && isFieldItWhiteLabelState(loadState(), brand)) {
  brandTitleEl.textContent = displayName;
 }
 if (isFieldItWhiteLabelState(loadState(), brand)) {
  const internalEntities = ['SpatialOps', 'SLCreations', 'Defiant Fungi'];
  document.querySelectorAll('nav[aria-label="Entity switcher"] button[data-entity]').forEach(function (chip) {
   if (internalEntities.indexOf(chip.dataset.entity) !== -1) {
    chip.hidden = true;
   }
  });
 }
 if (typeof window.__fdSyncInspectorMeta === 'function') {
  window.__fdSyncInspectorMeta(loadState());
 }
}
function hydrateTenantBrandForShell() {
 if (window.__fdTenantBrandRequested) return;
 window.__fdTenantBrandRequested = true;
 if (typeof apiFetch !== 'function') return;
 apiFetch('/api/tenant/brand')
  .then(function (res) {
   if (res && res.ok && res.data) applyTenantBrandToShell(res.data);
  })
  .catch(function (err) { console.warn('[flightdeck] tenant brand fetch skipped:', err); });
}
function wireHeaderShell() {
 const state = loadState();
 const isTenant = _fdIsTenantSubdomain();
 try {
  const p = window.location.pathname + (window.location.search || '') + (window.location.hash || '');
  if (p && p !== '/' && p !== '/index.html') {
   saveLocalOnly({ lastRoute: p });
  }
 } catch (_) { console.warn("[flightdeck]", _); }
 const brandIcon = document.querySelector('header .material-symbols-outlined');
 if (brandIcon && (brandIcon.textContent || '').trim() === 'flight_takeoff') {
  const brandContainer = brandIcon.closest('div.flex.items-center.gap-sm');
  const iconBox = brandIcon.parentElement;
  if (brandContainer && !brandContainer.dataset.wiredBrand) {
   const onMainPath = isMainFlightDeckPath();
   const targetHref = onMainPath ? '#top' : STAGE_ROUTES.landing;
   const emblemInfo = _fdResolveTenantEmblem();
   const emblem = document.createElement('img');
   emblem.src = emblemInfo.src;
   emblem.alt = emblemInfo.alt;
   emblem.className = 'fd-brand-compass';
   emblem.width = 32;
   emblem.height = 32;
   if (iconBox && iconBox !== brandContainer) {
    iconBox.replaceWith(emblem);
   } else {
    brandIcon.replaceWith(emblem);
   }
   const brandLink = document.createElement('a');
   brandLink.href = targetHref;
   brandLink.dataset.wiredBrand = 'true';
   brandLink.className = (brandContainer.className ? brandContainer.className + ' ' : '') + 'fd-brand-lockup no-underline';
   brandLink.title = isTenant
    ? (onMainPath ? 'Scroll to top of Launchpad' : 'Return to Launchpad')
    : (onMainPath ? 'Scroll to top of Flightdeck Launchpad' : 'Return to Flightdeck Launchpad');
   while (brandContainer.firstChild) {
    brandLink.appendChild(brandContainer.firstChild);
   }
   if (onMainPath) {
    brandLink.addEventListener('click', function (e) {
     e.preventDefault();
     window.scrollTo({ top: 0, behavior: 'smooth' });
    });
   }
   brandContainer.replaceWith(brandLink);
  }
 }
 hydrateTenantBrandForShell();
 applyEntityVisuals(state.entity);
 const entityNav = document.querySelector('nav[aria-label="Entity switcher"]');
 if (entityNav && !entityNav.querySelector('.fd-entity-filter-cue')) {
  const cue = document.createElement('span');
  cue.className = 'fd-entity-filter-cue hidden xl:inline-flex';
  cue.innerHTML = '<span class="material-symbols-outlined" style="font-size:14px;" aria-hidden="true">filter_list</span><span>Filter portfolio</span>';
  entityNav.appendChild(cue);
 }
 const internalEntities = new Set(['SpatialOps', 'SLCreations', 'Defiant Fungi']);
 const chips = document.querySelectorAll('nav[aria-label="Entity switcher"] button[data-entity]');
 chips.forEach(function (chip) {
  const entity = chip.dataset.entity;
  if (isTenant && internalEntities.has(entity)) {
   chip.hidden = true;
   chip.setAttribute('data-internal-only', 'true');
   return;
  }
  chip.title = 'Filter Matter Portfolio by ' + (ENTITY_DISPLAY[entity] || entity) + ' (does not modify active matter)';
  chip.addEventListener('click', function (e) {
   e.preventDefault();
   e.stopPropagation();
   if (typeof window.openMatterPortfolioDrawer === 'function') {
    window.openMatterPortfolioDrawer({ entity: entity, triggerEl: chip });
   }
  });
 });
 const classBtn = findClassificationButton();
 if (classBtn) {
  applyClassificationVisuals(classBtn, state.isolated);
  classBtn.addEventListener('click', function () {
   const current = classBtn.dataset.isolated === 'true';
   const nextIso = !current;
   const next = saveState({ isolated: nextIso }, 'Classification set to ' + (nextIso ? 'CLIENT-ISOLATED' : 'INTERNAL'));
   applyClassificationVisuals(classBtn, nextIso);
   hydrateDynamicMatterDOM(next);
   showToast(nextIso ? 'Firewall: [CLIENT-ISOLATED] · RAG BLOCKED' : 'Classification: INTERNAL · 768-D RAG enabled', nextIso ? 'hold' : 'ok');
  });
 }
 hydrateDynamicMatterDOM(state);
 mountSyncStatusBadge();
 mountHeaderSyncPill(classBtn);
 wireResponsiveHeader();
 if (typeof window.mountDeliverableLightbox === 'function') {
  window.mountDeliverableLightbox();
 }
 startLiveHealthPolling();
 function renderMatterStatusBanner(mode, missingMid) {
  if (typeof document === 'undefined' || !document.querySelector) return;
  const existing = document.getElementById('fd-matter-status-banner');
  if (!mode || mode === 'clear') {
   if (existing && existing.parentNode) existing.parentNode.removeChild(existing);
   return;
  }
  const main = document.querySelector('main');
  if (!main) return;
  const banner = existing || document.createElement('div');
  banner.id = 'fd-matter-status-banner';
  banner.setAttribute('role', mode === 'not_found' ? 'alert' : 'status');
  banner.dataset.bannerMode = mode;
  const isNotFound = mode === 'not_found';
  banner.className = isNotFound
   ? 'flex flex-wrap items-center justify-between gap-md px-lg py-md rounded-md bg-surface-container border border-warning text-on-surface'
   : 'flex flex-wrap items-center justify-between gap-md px-lg py-md rounded-md bg-surface-container border border-primary text-on-surface';
  const path = (typeof window !== 'undefined' && window.location && window.location.pathname) || '';
  const emptyCopy = path.includes('stage_02c_pre_compile_qa_colab_status')
   ? 'No active matter selected. Create a matter or open your portfolio to run pre-compile checks.'
   : 'No active matter selected. Create a matter or open your portfolio to begin.';
  const messageText = isNotFound
   ? ('Matter "' + String(missingMid || '') + '" was not found (HTTP 404). Open your portfolio or create a new matter to continue.')
   : emptyCopy;
  banner.textContent = '';
  const msg = document.createElement('p');
  msg.className = 'font-body text-body-sm ' + (isNotFound ? 'text-warning' : 'text-on-surface');
  msg.textContent = messageText;
  const actions = document.createElement('div');
  actions.className = 'flex flex-wrap items-center gap-sm shrink-0';
  const newBtn = document.createElement('button');
  newBtn.type = 'button';
  newBtn.id = 'fd-banner-new-matter-btn';
  newBtn.className = 'px-md py-xs rounded bg-primary text-on-primary border border-primary font-label text-label-sm hover:bg-on-primary-container transition-colors cursor-pointer';
  newBtn.textContent = '+ New Matter';
  newBtn.addEventListener('click', function () {
   const hdrNew = document.getElementById('fd-new-matter-btn');
   if (hdrNew) {
    hdrNew.click();
   } else {
    window.location.href = '/index.html';
   }
  });
  const portfolioBtn = document.createElement('button');
  portfolioBtn.type = 'button';
  portfolioBtn.id = 'fd-banner-open-portfolio-btn';
  portfolioBtn.className = 'px-md py-xs rounded bg-surface text-on-surface border border-outline-variant font-label text-label-sm hover:border-primary hover:text-primary transition-colors cursor-pointer';
  portfolioBtn.textContent = 'Open Portfolio';
  portfolioBtn.addEventListener('click', function () {
   if (typeof window.openMatterPortfolioDrawer === 'function') {
    window.openMatterPortfolioDrawer({ triggerEl: portfolioBtn });
   } else {
    const hdrPort = document.getElementById('fd-matter-list-btn');
    if (hdrPort) hdrPort.click();
    else window.location.href = '/index.html';
   }
  });
  if (isNotFound) {
   actions.appendChild(portfolioBtn);
   actions.appendChild(newBtn);
  } else {
   actions.appendChild(newBtn);
   actions.appendChild(portfolioBtn);
  }
  banner.appendChild(msg);
  banner.appendChild(actions);
  if (!existing) {
   const firstDiv = main.firstElementChild;
   if (firstDiv && firstDiv.classList && firstDiv.classList.contains('border-b')) {
    firstDiv.insertAdjacentElement('afterend', banner);
   } else {
    main.insertBefore(banner, main.firstChild);
   }
  }
 }
 window.__fdRenderMatterStatusBanner = renderMatterStatusBanner;
 const urlMid = typeof getUrlMatterId === 'function' ? getUrlMatterId() : '';
 const activeMid = String(urlMid || state.matter_id || '').trim();
 const queryMid = activeMid ? ('?matter_id=' + encodeURIComponent(activeMid)) : '';
 if (!activeMid) {
  renderMatterStatusBanner('empty', '');
  if (typeof emitSyncStatusChange === 'function') {
   emitSyncStatusChange();
  }
  return;
 }
 function applyRemoteStateIfSafe(remote, allowMismatch) {
  if (!remote || (!allowMismatch && remote.matter_id !== activeMatterId())) return;
  const syncMeta = typeof getMatterSyncMeta === 'function'
   ? getMatterSyncMeta(remote.matter_id)
   : { lastSyncedAt: null, lastLocalEditAt: null };
  const remoteTs = typeof parseIsoTimestamp === 'function' ? parseIsoTimestamp(remote.updated_at) : NaN;
  const syncedTs = typeof parseIsoTimestamp === 'function' ? parseIsoTimestamp(syncMeta.lastSyncedAt) : NaN;
  const localEditTs = typeof parseIsoTimestamp === 'function' ? parseIsoTimestamp(syncMeta.lastLocalEditAt) : NaN;
  const hasUnsyncedLocalEdit = !isNaN(localEditTs) && (isNaN(syncedTs) || localEditTs > syncedTs);
  const trackedInOutbox = typeof applyRemoteHydration === 'function'
   && typeof hasPendingOutbox === 'function'
   && hasPendingOutbox(remote.matter_id);
  if (hasUnsyncedLocalEdit) {
   if (!isNaN(remoteTs) && !isNaN(syncedTs) && remoteTs > syncedTs) {
    if (typeof showToast === 'function' && typeof document !== 'undefined' && document.body) {
     showToast('Sync conflict: server updated while offline — local edits preserved', 'hold');
    }
    return;
   }
   if (!trackedInOutbox) {
    return;
   }
  }
  const hydrateFn = typeof applyRemoteHydration === 'function' ? applyRemoteHydration : saveLocalOnly;
  const remoteFields = {
   revision: remote.revision || 'v1.1',
   pricing_tier: remote.pricing_tier || undefined,
   full_value_usd: remote.full_value_usd != null ? remote.full_value_usd : undefined,
   overhead_floor_usd: remote.overhead_floor_usd != null ? remote.overhead_floor_usd : undefined,
   quote_usd: remote.quote_usd != null ? remote.quote_usd : undefined,
   quote_breakdown: remote.quote_breakdown || '',
   quote_line_items: Array.isArray(remote.quote_line_items) ? remote.quote_line_items : [],
   tax_rate_pct: remote.tax_rate_pct != null ? remote.tax_rate_pct : 0,
   tax_exempt: Boolean(remote.tax_exempt),
   deposit_type: remote.deposit_type || 'percent',
   deposit_value: remote.deposit_value != null ? remote.deposit_value : 0,
   payment_terms: remote.payment_terms || 'Net 15',
   issue_date: remote.issue_date || '',
   due_date: remote.due_date || '',
   client_name: remote.client_name || '',
   client_company: remote.client_company || '',
   client_email: remote.client_email || '',
   client_address: remote.client_address || '',
   payment_status: remote.payment_status || 'UNPAID',
   payment_link_url: remote.payment_link_url || '',
   deposit_paid_at: remote.deposit_paid_at || '',
   paid_at: remote.paid_at || '',
   quote_totals: remote.quote_totals || null,
   discovery_json: remote.discovery_json || '',
   viability_score: remote.viability_score ?? null,
   viability_factors: remote.viability_factors || null,
   webhookQueueCount: remote.webhookQueueCount != null ? remote.webhookQueueCount : state.webhookQueueCount,
   updated_at: remote.updated_at || undefined
  };
  const remotePatch = typeof buildMatterStatePatch === 'function'
   ? buildMatterStatePatch(remote, remoteFields, state)
   : Object.assign({ matter_id: remote.matter_id, gates: remote.gates || {} }, remoteFields);
  const merged = hydrateFn(remotePatch);
  if (!trackedInOutbox && typeof recordMatterSyncedAt === 'function') {
   recordMatterSyncedAt(remote.matter_id, remote.updated_at || new Date().toISOString());
  }
  applyEntityVisuals(merged.entity);
  if (classBtn) applyClassificationVisuals(classBtn, merged.isolated);
  hydrateDynamicMatterDOM(merged);
  if (typeof window.clearDeliverableLightboxCache === 'function') {
   window.clearDeliverableLightboxCache(merged.matter_id);
  }
  if (typeof window.__fdSyncInspectorMeta === 'function') {
   window.__fdSyncInspectorMeta(merged);
  }
  if (typeof window.__fdHydrateRailInspector === 'function') {
   window.__fdHydrateRailInspector(merged.selectedStage || '03-m1', merged);
  }
  if (typeof window.__fdHydrateStage00Scope === 'function') {
   window.__fdHydrateStage00Scope(remote);
  }
  if (remote && remote.matter_id && Array.isArray(remote.triage)) {
   window.__fdLastRemoteTriageByMatter = window.__fdLastRemoteTriageByMatter || {};
   window.__fdLastRemoteTriageByMatter[remote.matter_id] = remote.triage;
  }
  if (typeof window.__fdHydrateStage01Voice === 'function') {
   window.__fdHydrateStage01Voice(remote);
  }
  renderTriageStatusFromRemote(remote);
  refreshLifecycleStatusBar(merged);
 }
 function readRemoteState(targetMid, options) {
  const midVal = targetMid !== undefined ? targetMid : (state.matter_id || '');
  if (!midVal) return Promise.resolve(null);
  if (typeof fetchMatterState === 'function') {
   return fetchMatterState(midVal, options).then(function (remote) {
    if (!remote && typeof isMatterNotFound === 'function' && isMatterNotFound(midVal)) {
     renderMatterStatusBanner('not_found', midVal);
    }
    return remote;
   });
  }
  const q = '?matter_id=' + encodeURIComponent(midVal);
  return apiFetch('/api/state' + q).then(function (res) {
   if (res && res.status === 404) {
    if (typeof setMatterNotFound === 'function') setMatterNotFound((res.data && res.data.matter_id) || midVal, true);
    renderMatterStatusBanner('not_found', midVal);
    return null;
   }
   return res && res.ok ? res.data : null;
  });
 }
 function hydrateFromRemote() {
  if (!activeMid) return Promise.resolve();
  return readRemoteState(state.matter_id || '')
   .then(function (remote) {
    if (!remote) return;
    if (remote.empty === true || !remote.matter_id) {
     if (typeof saveLocalOnly === 'function') {
      saveLocalOnly({ matter_id: '' });
     }
     renderMatterStatusBanner('empty', '');
     refreshLifecycleStatusBar(loadState());
     if (typeof emitSyncStatusChange === 'function') emitSyncStatusChange();
     return;
    }
    renderMatterStatusBanner('clear', '');
    if (remote.matter_id !== activeMatterId()) {
     if (!urlMid) return;
     let fallbackMid = remote.matter_id;
     try {
      const storageKey = typeof getTenantStorageKey === 'function' ? getTenantStorageKey() : null;
      const raw = storageKey ? window.localStorage.getItem(storageKey) : null;
      const stored = raw ? JSON.parse(raw) : null;
      if (stored && stored.matter_id && stored.matter_id !== urlMid) {
       fallbackMid = stored.matter_id;
      }
     } catch (err) {
      console.warn('[flightdeck]', err);
     }
     if (window.history && typeof window.history.replaceState === 'function') {
      const cleanUrl = buildMatterUrl(window.location.pathname + (window.location.hash || ''), fallbackMid);
      window.history.replaceState(null, '', cleanUrl);
     }
     if (fallbackMid !== remote.matter_id) {
      return readRemoteState(fallbackMid)
       .then(function (fallbackRemote) {
        if (!fallbackRemote) return;
        applyRemoteStateIfSafe(fallbackRemote, true);
       })
       .catch(function (err) { console.warn('[flightdeck]', err); });
     }
     applyRemoteStateIfSafe(remote, true);
     return;
    }
    const trackedInOutbox = typeof applyRemoteHydration === 'function'
     && typeof hasPendingOutbox === 'function'
     && hasPendingOutbox(remote.matter_id);
    if (!trackedInOutbox) {
     if (typeof hasIndexedDB === 'function' && !hasIndexedDB()) {
      if (typeof hasSynchronousPendingQueue === 'function' && hasSynchronousPendingQueue(remote.matter_id)) {
       return;
      }
      applyRemoteStateIfSafe(remote);
      return;
     }
     if (typeof getOfflineQueueCount === 'function') {
      return getOfflineQueueCount(remote.matter_id).then(function (pendingCount) {
       if (pendingCount > 0) return;
       applyRemoteStateIfSafe(remote);
      });
     }
    }
    applyRemoteStateIfSafe(remote);
   })
   .catch(function (err) { console.warn('[flightdeck]', err); });
 }
 const hasPending = typeof hasPendingOutbox === 'function' && hasPendingOutbox(state.matter_id);
 if (hasPending && typeof isBrowserOnline === 'function' && !isBrowserOnline()) {
  return;
 }
 if (hasPending && typeof flushOutbox === 'function') {
  const meta = typeof getMatterSyncMeta === 'function' ? getMatterSyncMeta(state.matter_id) : null;
  const syncedTs = meta && typeof parseIsoTimestamp === 'function' ? parseIsoTimestamp(meta.lastSyncedAt) : NaN;
  let bootSyncPromise;
  if (!isNaN(syncedTs)) {
   bootSyncPromise = readRemoteState(state.matter_id || '')
    .then(function (remote) {
     const remoteTs = remote && typeof parseIsoTimestamp === 'function'
      ? parseIsoTimestamp(remote.updated_at)
      : NaN;
     if (!isNaN(remoteTs) && remoteTs > syncedTs) {
      if (typeof showToast === 'function' && typeof document !== 'undefined' && document.body) {
       showToast('Sync conflict: server updated while offline — local queued changes preserved', 'hold');
      }
      return { conflicted: true, remote: remote };
     }
     return flushOutbox(state.matter_id).then(function (flushRes) {
      return { conflicted: false, flushResult: flushRes };
     });
    })
    .catch(function (err) {
     console.warn('[flightdeck]', err);
     return { conflicted: false, error: err };
    });
  } else {
   bootSyncPromise = flushOutbox(state.matter_id).then(function (flushRes) {
    return { conflicted: false, flushResult: flushRes };
   });
  }
  if (typeof registerMatterBootSync === 'function') {
   bootSyncPromise = registerMatterBootSync(state.matter_id, bootSyncPromise);
  }
  bootSyncPromise.then(function (syncRes) {
   if (syncRes && syncRes.conflicted) return;
   return hydrateFromRemote();
  }, function () {
   return hydrateFromRemote();
  });
 } else {
  hydrateFromRemote();
 }
}
function mountSyncStatusBadge() {
 const header = document.querySelector('header');
 if (!header || document.getElementById('fd-sync-status-badge')) return;
 if (typeof document.createElement !== 'function') return;
 ensureShellLiveRegion();
 const badge = document.createElement('button');
 badge.type = 'button';
 badge.id = 'fd-sync-status-badge';
 badge.className = 'fd-sync-badge';
 badge.dataset.syncState = 'online';
 badge.dataset.pendingCount = '0';
 badge.title = 'Connectivity and offline sync queue status';
 const dot = document.createElement('span');
 dot.className = 'fd-sync-dot';
 dot.setAttribute('aria-hidden', 'true');
 const label = document.createElement('span');
 label.className = 'fd-sync-label';
 label.textContent = 'ONLINE';
 badge.appendChild(dot);
 badge.appendChild(label);
 const directChildren = Array.prototype.slice.call(header.children || []);
 const leftGroup = directChildren[0] || null;
 const entityNav = header.querySelector('nav[aria-label="Entity switcher"]');
 const rightGroup = directChildren.find(function (el) {
  return el !== leftGroup && el !== entityNav;
 }) || null;
 if (rightGroup) {
  rightGroup.insertBefore(badge, rightGroup.firstChild);
 } else {
  header.appendChild(badge);
 }
 let lastSyncStatusKey = null;
 function renderBadge(info) {
  const status = (info && info.status) || 'online';
  const pending = Number(info && info.pendingCount) || 0;
  const failed = Number(info && info.failedCount) || 0;
  const conflicts = Number(info && info.conflictCount) || 0;
  badge.dataset.syncState = status;
  badge.dataset.pendingCount = String(pending);
  badge.dataset.failedCount = String(failed);
  badge.dataset.conflictCount = String(conflicts);
  if (status === 'syncing') {
   label.textContent = pending > 0 ? ('SYNCING · ' + pending) : 'SYNCING';
   badge.title = 'Replaying ' + pending + ' queued offline update(s)';
  } else if (status === 'conflict') {
   label.textContent = conflicts > 0 ? ('CONFLICT · ' + conflicts) : 'CONFLICT';
   badge.title = 'Sync conflict · click to inspect and resolve';
  } else if (status === 'auth_paused') {
   label.textContent = 'AUTH PAUSED · ' + pending;
   badge.title = 'Session expired · click to inspect ' + pending + ' preserved update(s)';
  } else if (status === 'failed') {
   label.textContent = 'SYNC FAILED · ' + failed;
   badge.title = 'Click to inspect, retry, or discard ' + failed + ' failed update(s)';
  } else if (status === 'offline') {
   label.textContent = pending > 0 ? ('OFFLINE · ' + pending + ' QUEUED') : (failed > 0 ? ('OFFLINE · ' + failed + ' FAILED') : 'OFFLINE');
   badge.title = (pending + failed) > 0
    ? ('Offline mode · ' + pending + ' queued, ' + failed + ' failed')
    : 'Offline mode · cached stages available';
  } else if (pending > 0) {
   label.textContent = 'ONLINE · ' + pending + ' PENDING' + (failed > 0 ? (' · ' + failed + ' FAILED') : '');
   badge.title = 'Click to retry syncing ' + pending + ' pending update(s)';
  } else {
   label.textContent = 'ONLINE';
   badge.title = 'Online · state synced';
  }
  const statusKey = status + ':' + label.textContent;
  if (lastSyncStatusKey !== null && statusKey !== lastSyncStatusKey) {
   announceStatus('Sync status: ' + label.textContent, 'polite');
  }
  lastSyncStatusKey = statusKey;
 }
 badge.addEventListener('click', function () {
  const state = typeof getSyncBadgeState === 'function' ? getSyncBadgeState() : null;
  if (state && (state.conflictCount > 0 || state.failedCount > 0 || state.authPaused || !state.online)) {
   if (typeof openOfflineQueueDrawer === 'function') openOfflineQueueDrawer({ triggerEl: badge });
   return;
  }
  if (typeof isBrowserOnline === 'function' && isBrowserOnline() && typeof flushOfflineQueue === 'function') {
   flushOfflineQueue();
  }
 });
 if (typeof onSyncStatusChange === 'function') {
  onSyncStatusChange(renderBadge);
 }
 if (typeof refreshOfflineQueueCount === 'function') {
  refreshOfflineQueueCount();
 }
}
function wireResponsiveHeader() {
 const header = document.querySelector('header');
 if (!header || header.dataset.fdResponsiveWired) return;
 header.dataset.fdResponsiveWired = 'true';
 header.classList.add('fd-responsive-header', 'z-40');
 header.classList.remove('z-20', 'z-30');
 const directChildren = Array.prototype.slice.call(header.children);
 const leftGroup = directChildren[0] || null;
 const entityNav = header.querySelector('nav[aria-label="Entity switcher"]');
 const rightGroup = directChildren.find(function (el) {
  return el !== leftGroup && el !== entityNav;
 }) || null;
 if (!leftGroup) return;
 leftGroup.classList.add('min-w-0', 'flex-1', 'md:flex-initial', 'md:flex-wrap');
 if (entityNav) entityNav.classList.add('flex-wrap');
 if (rightGroup) rightGroup.classList.add('flex-wrap');
 const brandLockup = leftGroup.querySelector('.fd-brand-lockup') || leftGroup.firstElementChild;
 if (brandLockup) {
  brandLockup.classList.add('shrink-0');
  if (brandLockup.classList.contains('pr-lg')) {
   brandLockup.classList.remove('pr-lg');
   brandLockup.classList.add('md:pr-lg');
  }
  if (brandLockup.classList.contains('border-r')) {
   brandLockup.classList.remove('border-r');
   brandLockup.classList.add('md:border-r');
  }
  const brandTextWrap = brandLockup.querySelector('div.flex.flex-col');
  if (brandTextWrap) {
   brandTextWrap.classList.add('hidden', 'md:flex');
  }
 }
 const matterIdEl = document.getElementById('active-matter-id');
 const matterPillBox = matterIdEl ? matterIdEl.closest('div') : null;
 const matterRow = matterPillBox ? matterPillBox.parentElement : null;
 const matterControls = document.getElementById('fd-matter-controls');
 if (matterPillBox) {
  const matterLabel = matterPillBox.querySelector('span:first-child');
  if (matterLabel && matterLabel !== matterIdEl && (matterLabel.textContent || '').trim() === 'MATTER') {
   matterLabel.classList.add('hidden', 'md:inline');
  }
 }
 if (matterRow) {
  matterRow.classList.add('fd-mobile-matter-pill', 'md:flex-wrap');
  Array.prototype.slice.call(matterRow.children).forEach(function (child) {
   if (child.tagName === 'SPAN' && /^v\d+/i.test((child.textContent || '').trim())) {
    child.classList.add('hidden', 'md:inline-flex');
   }
  });
  const nickBtn = document.getElementById('active-matter-nickname');
  if (nickBtn && !matterRow.querySelector('.fd-mobile-matter-sep')) {
   const sepDot = document.createElement('span');
   sepDot.className = 'fd-mobile-matter-sep md:hidden text-outline-variant text-xs shrink-0';
   sepDot.setAttribute('aria-hidden', 'true');
   sepDot.textContent = '·';
   matterRow.insertBefore(sepDot, nickBtn);
  }
 }
 const actionsBtn = document.createElement('button');
 actionsBtn.type = 'button';
 actionsBtn.id = 'fd-header-actions-btn';
 actionsBtn.className = 'md:hidden inline-flex items-center gap-1 px-2.5 py-1.5 rounded bg-surface border border-outline-variant font-label text-label-sm text-on-surface hover:border-primary hover:text-primary transition-colors shrink-0 cursor-pointer';
 actionsBtn.setAttribute('aria-expanded', 'false');
 actionsBtn.setAttribute('aria-controls', 'fd-header-actions-popover');
 actionsBtn.setAttribute('aria-haspopup', 'true');
 actionsBtn.innerHTML =
  '<span>Actions</span>' +
  '<svg class="fd-actions-chevron w-3.5 h-3.5 text-on-surface-variant shrink-0 transition-transform" fill="currentColor" viewBox="0 0 20 20" aria-hidden="true">' +
   '<path fill-rule="evenodd" clip-rule="evenodd" d="M5.23 7.21a.75.75 0 011.06.02L10 11.168l3.71-3.938a.75.75 0 111.08 1.04l-4.25 4.5a.75.75 0 01-1.08 0l-4.25-4.5a.75.75 0 01.02-1.06z"/>' +
  '</svg>';
 header.appendChild(actionsBtn);
 const popover = document.createElement('div');
 popover.id = 'fd-header-actions-popover';
 popover.setAttribute('role', 'region');
 popover.setAttribute('aria-label', 'Header actions and status');
 popover.hidden = true;
 popover.className = 'fd-popover-panel md:hidden rounded-md bg-surface-container border border-primary p-md flex flex-col gap-md';
 const matterSection = document.createElement('div');
 matterSection.className = 'flex flex-col gap-xs';
 const matterHeading = document.createElement('span');
 matterHeading.className = 'font-mono text-mono-sm text-on-surface-variant uppercase tracking-wider';
 matterHeading.textContent = 'Matter Actions';
 matterSection.appendChild(matterHeading);
 const entitySection = document.createElement('div');
 entitySection.className = 'flex flex-col gap-xs pt-sm border-t border-outline-variant';
 const entityHeading = document.createElement('span');
 entityHeading.className = 'font-mono text-mono-sm text-on-surface-variant uppercase tracking-wider';
 entityHeading.textContent = 'Entity Switcher';
 entitySection.appendChild(entityHeading);
 const statusSection = document.createElement('div');
 statusSection.id = 'fd-header-status-section';
 statusSection.className = 'flex flex-col gap-xs pt-sm border-t border-outline-variant';
 const statusHeading = document.createElement('span');
 statusHeading.className = 'font-mono text-mono-sm text-on-surface-variant uppercase tracking-wider';
 statusHeading.textContent = 'Firewall & Queue Status';
 statusSection.appendChild(statusHeading);
 popover.appendChild(matterSection);
 popover.appendChild(entitySection);
 popover.appendChild(statusSection);
 header.appendChild(popover);
  function setPopoverOpen(open, restoreFocus) {
    popover.hidden = !open;
    actionsBtn.setAttribute('aria-expanded', String(open));
    const chevron = actionsBtn.querySelector('.fd-actions-chevron');
    if (chevron) chevron.classList.toggle('rotate-180', open);
    if (open) {
      const firstFocusable = popover.querySelector(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'
      );
      if (firstFocusable && typeof firstFocusable.focus === 'function') {
        firstFocusable.focus();
      }
    } else if (restoreFocus) {
      actionsBtn.focus();
    }
  }
 const isStickyHeader = Boolean(
  (header.classList && header.classList.contains('sticky')) ||
  (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function' && window.getComputedStyle(header).position === 'sticky')
 );
 function syncHeaderHeightVar() {
  if (!isStickyHeader || !document.documentElement || typeof header.getBoundingClientRect !== 'function') return;
  const h = Math.round(header.getBoundingClientRect().height);
  if (Number.isFinite(h) && h > 0) {
   document.documentElement.style.setProperty('--fd-header-height', h + 'px');
  }
 }
 const mobileMq = window.matchMedia('(max-width: 767px)');
 function syncHeaderSlotPlacement(isMobile) {
  const nickBtn = document.getElementById('active-matter-nickname');
  const sepDot = matterRow ? matterRow.querySelector('.fd-mobile-matter-sep') : null;
  const lifecycleBar = document.getElementById('fd-lifecycle-status-bar');
  const stepperRight = document.getElementById('fd-stepper-right');
  const cmdkTrigger = document.getElementById('fd-cmdk-trigger');
  if (isMobile) {
   if (sepDot) sepDot.hidden = true;
   if (nickBtn) matterSection.appendChild(nickBtn);
   if (matterControls) matterSection.appendChild(matterControls);
   if (entityNav) entitySection.appendChild(entityNav);
   if (rightGroup) statusSection.appendChild(rightGroup);
   if (lifecycleBar) statusSection.appendChild(lifecycleBar);
   setPopoverOpen(false, false);
  } else {
   setPopoverOpen(false, false);
   if (sepDot) sepDot.hidden = false;
   if (nickBtn && matterRow) {
    if (matterControls && matterControls.parentElement === matterRow) {
     matterRow.insertBefore(nickBtn, matterControls);
    } else {
     matterRow.appendChild(nickBtn);
    }
   }
   if (matterControls && matterRow) matterRow.appendChild(matterControls);
   if (entityNav) header.insertBefore(entityNav, actionsBtn);
   if (rightGroup) header.insertBefore(rightGroup, actionsBtn);
   if (lifecycleBar && stepperRight) {
    if (cmdkTrigger && cmdkTrigger.parentElement === stepperRight) {
     stepperRight.insertBefore(lifecycleBar, cmdkTrigger);
    } else {
     stepperRight.appendChild(lifecycleBar);
    }
   }
  }
  const stepperNav = document.getElementById('fd-pipeline-stepper');
  if (stepperNav) {
   if (typeof stepperNav._syncStepperFade === 'function') stepperNav._syncStepperFade();
   if (typeof stepperNav._scrollActiveStepperPillIntoView === 'function') stepperNav._scrollActiveStepperPillIntoView({ instant: true });
  }
  syncHeaderHeightVar();
 }
 syncHeaderSlotPlacement(mobileMq.matches);
 if (isStickyHeader) {
  if (typeof ResizeObserver === 'function') {
   const headerResizeObserver = new ResizeObserver(function () {
    syncHeaderHeightVar();
   });
   headerResizeObserver.observe(header);
  } else if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
   window.addEventListener('resize', syncHeaderHeightVar);
  }
 }
 if (typeof mobileMq.addEventListener === 'function') {
  mobileMq.addEventListener('change', function (e) { syncHeaderSlotPlacement(e.matches); });
 } else if (typeof mobileMq.addListener === 'function') {
  mobileMq.addListener(function (e) { syncHeaderSlotPlacement(e.matches); });
 }
 actionsBtn.addEventListener('click', function () {
  setPopoverOpen(popover.hidden, false);
 });
 document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape' && !popover.hidden) {
   e.preventDefault();
   setPopoverOpen(false, true);
  }
 });
 document.addEventListener('click', function (e) {
  if (popover.hidden) return;
  const modal = document.getElementById('fd-new-matter-modal');
  if (popover.contains(e.target) || actionsBtn.contains(e.target) || (modal && modal.contains(e.target))) {
   return;
  }
  setPopoverOpen(false, false);
 });
}
function renderStage00Payloads(state) {
 if (!window.location.pathname.includes('stage_00_intake_router_canonical_json')) return;
 const s = state || loadState();
 const mid = s.matter_id || '';
 const activeSrcBtn = document.querySelector('.intake-source-btn[aria-pressed="true"]');
 const src = (activeSrcBtn && activeSrcBtn.dataset.source) || 'Webhook';
 const scopeInput = document.getElementById('fd-stage00-scope');
 const scopeDirty = Boolean(window.fdDirtyRegistry && window.fdDirtyRegistry.isEditorDirty('stage00:scope'));
 if (scopeInput && document.activeElement !== scopeInput && !scopeDirty && !scopeInput.dataset.fdUserTouched && s.intake_summary && !scopeInput.value) {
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
 const resolvedScope = scopeInput
  ? (scopeInput.dataset.fdUserTouched === 'true' ? scopeInput.value.trim() : (scopeInput.value.trim() || s.intake_summary || ''))
  : (s.intake_summary || '');
 const canonicalEl = document.getElementById('intake-canonical-json');
 if (canonicalEl) {
  canonicalEl.textContent = JSON.stringify({
   matter_id: mid,
   nickname: s.nickname || null,
   intake_summary: resolvedScope || null,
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
   brief: resolvedScope || undefined,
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
   '<div class="flex flex-wrap items-center gap-xs">' +
    '<span id="fd-stage00-scope-status" class="fd-save-badge fd-save-badge--saved" role="status" aria-live="polite">Saved</span>' +
    '<span id="fd-stage00-nick-badge" class="font-mono text-mono-sm px-sm py-0.5 rounded bg-primary-container text-on-primary-container border border-primary"></span>' +
   '</div>' +
  '</div>' +
  '<div class="flex flex-col gap-xs">' +
   '<label for="fd-stage00-scope" class="font-label text-label-sm text-on-surface-variant">Matter scope and deliverables</label>' +
   '<textarea id="fd-stage00-scope" rows="2" placeholder="Describe matter scope, hardware/CAD tolerances, or deliverables to auto-nickname via Ollama..." class="w-full p-sm rounded bg-surface-container border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none"></textarea>' +
  '</div>' +
  '<div class="flex flex-wrap items-center justify-end gap-xs">' +
   '<button type="button" id="fd-stage00-nick-btn" class="inline-flex items-center gap-xs px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors">' +
    '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">auto_awesome</span>' +
    '<span>Auto-Nickname (Ollama)</span>' +
   '</button>' +
  '</div>';
 const nickBadge = box.querySelector('#fd-stage00-nick-badge');
 if (nickBadge) {
  nickBadge.textContent = s.nickname ? ('CALLSIGN: ' + s.nickname) : 'NO CALLSIGN YET';
 }
 panel.insertBefore(box, pre);
 const ta = document.getElementById('fd-stage00-scope');
 let serverScopeValue = s.intake_summary || '';
 if (serverScopeValue) ta.value = serverScopeValue;
 const scopeTracker = window.fdDirtyRegistry
  ? window.fdDirtyRegistry.register({
    id: 'stage00:scope',
    label: 'Stage 00 Matter Scope',
    stage: '00',
    target: 'scope',
    getBadgeEl: function () { return document.getElementById('fd-stage00-scope-status'); },
    saveNow: function () {
     const savingMid = activeMatterId();
     const valToSave = ta.value;
     return syncRemoteState({ intake_summary: valToSave }).then(function (res) {
      if (!res || !res.ok) return false;
      serverScopeValue = valToSave;
      if (activeMatterId() === savingMid && ta.value === valToSave) {
       saveLocalOnly({ intake_summary: valToSave });
       scopeTracker.markClean({ matterId: savingMid, target: 'scope' });
       fdClearDraftRecoveryBanner(box);
      }
      return true;
     });
    },
    onDiscard: function () {
     ta.value = serverScopeValue;
     delete ta.dataset.fdUserTouched;
     fdClearDraftRecoveryBanner(box);
     renderStage00Payloads(saveLocalOnly({ intake_summary: serverScopeValue }));
    }
   })
  : null;
 const initialDraft = typeof readLocalDraft === 'function' ? readLocalDraft(activeMatterId(), '00', 'scope') : null;
 if (initialDraft && typeof initialDraft.value === 'string' && initialDraft.value !== serverScopeValue) {
  ta.value = initialDraft.value;
  ta.dataset.fdUserTouched = 'true';
  if (scopeTracker) {
   scopeTracker.markDirty(initialDraft.value, { skipRemote: true });
  }
 }
 window.__fdHydrateStage00Scope = function (remote) {
  if (!remote || (remote.matter_id && remote.matter_id !== activeMatterId())) return;
  const mid = activeMatterId();
  const remoteVal = typeof remote.intake_summary === 'string' ? remote.intake_summary : '';
  serverScopeValue = remoteVal;
  const draft = typeof readLocalDraft === 'function' ? readLocalDraft(mid, '00', 'scope') : null;
  if (draft && typeof draft.value === 'string' && isDraftNewerThanServer(draft, remote.updated_at) && draft.value !== remoteVal) {
   if (document.activeElement !== ta) {
    ta.value = draft.value;
   }
   ta.dataset.fdUserTouched = 'true';
   if (scopeTracker) {
    scopeTracker.markDirty(ta.value, { skipRemote: true });
   }
   if (typeof fdShowDraftRecoveryBanner === 'function') {
    fdShowDraftRecoveryBanner(box, {
     updatedAt: draft.updated_at,
     insertBefore: ta,
     onDiscard: function () {
      if (scopeTracker) {
       scopeTracker.discard();
      } else {
       clearLocalDraft(mid, '00', 'scope');
       ta.value = remoteVal;
      }
     }
    });
   }
   renderStage00Payloads(loadState());
   return;
  }
  if (draft && !isDraftNewerThanServer(draft, remote.updated_at)) {
   clearLocalDraft(mid, '00', 'scope');
  }
  if (document.activeElement !== ta && (!scopeTracker || !scopeTracker.isDirty()) && !(typeof hasPendingOutboxField === 'function' && hasPendingOutboxField(mid, 'intake_summary'))) {
   ta.value = remoteVal;
   delete ta.dataset.fdUserTouched;
   fdClearDraftRecoveryBanner(box);
   renderStage00Payloads(loadState());
  }
 };
 window.__fdStage00ScopeTracker = scopeTracker;
 ta.addEventListener('input', function () {
  ta.dataset.fdUserTouched = 'true';
  const next = saveLocalOnly({ intake_summary: ta.value });
  if (typeof isBrowserOffline === 'function' && isBrowserOffline() && typeof enqueueOutboxMutation === 'function') {
   enqueueOutboxMutation(activeMatterId(), { intake_summary: ta.value });
  }
  renderStage00Payloads(next);
  if (scopeTracker) {
   scopeTracker.markDirty(ta.value);
  }
 });
 ta.addEventListener('blur', function () {
  if (scopeTracker && scopeTracker.isDirty()) {
   scopeTracker.flushSave();
  } else if (!scopeTracker && ta.value !== serverScopeValue) {
   saveState({ intake_summary: ta.value });
  } else if (typeof hasPendingOutbox === 'function' && hasPendingOutbox(activeMatterId()) && typeof flushOutbox === 'function') {
   flushOutbox(activeMatterId());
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
  apiFetch('/api/matter/nickname', {
   method: 'POST',
   headers: { 'Content-Type': 'application/json' },
   body: JSON.stringify({ matter_id: activeMatterId(), content: content })
  })
   .then(function (res) {
    btn.disabled = false;
    const d = res && res.ok ? res.data : null;
    if (!d || !d.nickname) {
     if (res && !res.ok) showToast(res.errorMessage || 'Nickname generation failed', 'hold');
     return;
    }
    serverScopeValue = content;
    if (scopeTracker) scopeTracker.markClean();
    fdClearDraftRecoveryBanner(box);
    const next = (d.state && typeof d.state === 'object')
     ? applyServerStateLocal(Object.assign({}, d.state, { nickname: d.nickname, intake_summary: content }))
     : saveLocalOnly({ nickname: d.nickname, intake_summary: content });
    hydrateDynamicMatterDOM(next);
    showToast('Callsign locked: “' + d.nickname + '” (' + d.source + ')', 'ok');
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
 if (remote.matter_id) {
  window.__fdLastRemoteTriageByMatter = window.__fdLastRemoteTriageByMatter || {};
  window.__fdLastRemoteTriageByMatter[remote.matter_id] = remote.triage;
 }
 if (!window.location.pathname.includes('stage_05_self_improvement_architect')) {
  refreshLifecycleStatusBar(loadState());
  return;
 }
 const isOpen = function (t) { return t.status !== 'HARDENED' && t.status !== 'RESOLVED'; };
 const p1Open = remote.triage.filter(function (t) { return t.priority === 'P1' && isOpen(t); }).length;
 const p2Open = remote.triage.filter(function (t) { return t.priority === 'P2' && isOpen(t); }).length;
 const p3Open = remote.triage.filter(function (t) { return t.priority === 'P3' && isOpen(t); }).length;
 const summaryCards = document.querySelectorAll('section[aria-label="Priority Triage Summary"] article');
 if (summaryCards[0]) {
  const badge = summaryCards[0].querySelector('span.tabular-nums');
  if (badge) badge.textContent = p1Open === 0 ? '0 OPEN · HARDENED' : (p1Open + ' OPEN');
 }
 if (summaryCards[1]) {
  const badge = summaryCards[1].querySelector('span.tabular-nums');
  if (badge) badge.textContent = p2Open === 0 ? '0 QUEUED · OPTIMIZED' : (p2Open + ' QUEUED');
 }
 if (summaryCards[2]) {
  const badge = summaryCards[2].querySelector('span.tabular-nums');
  if (badge) badge.textContent = p3Open === 0 ? '0 LOGGED · CLEAN' : (p3Open + ' LOGGED');
 }
 const manifestEl = document.getElementById('stage05-release-manifest');
 if (manifestEl) {
  const savedState = loadState();
  const matterId = remote.matter_id || savedState.matter_id || null;
  const isIsolated = typeof remote.isolated === 'boolean' ? remote.isolated : Boolean(savedState.isolated);
  manifestEl.textContent = JSON.stringify({
   matter_id: matterId,
   release_tag: remote.revision || 'v1.1',
   classification: isIsolated ? 'CLIENT-ISOLATED' : 'INTERNAL',
   qdrant_768d_leakage: 0,
   triage_counts: { P1: p1Open, P2: p2Open, P3: p3Open },
   gmail_auto_send: false
  }, null, 2);
 }
 const dlBtn = document.getElementById('fd-download-bundle-btn');
 if (dlBtn && remote.matter_id) {
  dlBtn.href = withTenantUrl('/api/stage05/bundle?matter_id=' + encodeURIComponent(remote.matter_id));
  if (typeof bindBundleDownloadButton === 'function') bindBundleDownloadButton(dlBtn);
 }
 const queue = document.getElementById('stage05-triage-queue-list') || document.querySelector('section[aria-label="Triage Queue"] > div.flex.flex-col');
 if (!queue) return;
 const existingEmpty = document.getElementById('stage05-triage-empty');
 if (existingEmpty && remote.triage.length > 0) {
  existingEmpty.remove();
 }
 const existingItems = Array.from(queue.querySelectorAll('.triage-item'));
 const matchedEls = new Set();
 remote.triage.forEach(function (t) {
  let el = existingItems.find(function (item) {
   if (matchedEls.has(item)) return false;
   const itemId = item.dataset.triageId || '';
   if (!itemId || !t.id) return false;
   return itemId === t.id || t.id.endsWith('-' + itemId) || itemId.endsWith('-' + t.id);
  });
  if (!el) {
   el = document.createElement('div');
   el.className = 'triage-item p-md rounded bg-surface border border-outline-variant flex items-center justify-between gap-md';
   el.innerHTML = '<div class="flex flex-col gap-xs"><span class="font-label text-label-lg text-on-surface"></span><span class="font-mono text-mono-sm text-on-surface-variant"></span></div><span class="font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary shrink-0"></span>';
   queue.appendChild(el);
  }
  matchedEls.add(el);
  el.dataset.triageId = t.id;
  el.dataset.priority = t.priority;
  const text = el.querySelectorAll(':scope > div > span');
  if (text[0]) text[0].textContent = t.title;
  if (text[1]) text[1].textContent = t.detail;
  const pill = el.querySelector(':scope > span:last-child');
  if (pill) {
   pill.textContent = t.priority + (t.status && t.status !== t.priority ? ' · ' + t.status : '');
   const resolved = t.status === 'HARDENED' || t.status === 'RESOLVED';
   pill.className = 'font-mono text-mono-sm px-sm py-xs rounded shrink-0 ' + (resolved
    ? 'bg-primary-container text-on-primary-container border border-primary'
    : 'bg-secondary-container text-on-secondary-container border border-secondary');
  }
 });
 existingItems.forEach(function (item) {
  if (!matchedEls.has(item)) {
   item.remove();
  }
 });
 if (remote.triage.length === 0 && !document.getElementById('stage05-triage-empty')) {
  const emptyEl = document.createElement('div');
  emptyEl.id = 'stage05-triage-empty';
  emptyEl.className = 'p-lg rounded bg-surface border border-outline-variant flex flex-col items-center justify-center text-center gap-xs';
  const titleSpan = document.createElement('span');
  titleSpan.className = 'font-label text-label-lg text-on-surface';
  titleSpan.textContent = 'No triage items queued';
  const subSpan = document.createElement('span');
  subSpan.className = 'font-mono text-mono-sm text-on-surface-variant';
  subSpan.textContent = 'No P1–P3 triage items logged for this matter yet.';
  emptyEl.appendChild(titleSpan);
  emptyEl.appendChild(subSpan);
  queue.appendChild(emptyEl);
 }
 const activeFilterBtn = document.querySelector('.triage-filter[aria-pressed="true"]');
 const activeFilter = (activeFilterBtn && activeFilterBtn.dataset.filter) || 'ALL';
 queue.querySelectorAll('.triage-item').forEach(function (item) {
  item.hidden = activeFilter !== 'ALL' && item.dataset.priority !== activeFilter;
 });
 refreshLifecycleStatusBar(loadState());
}
const RAIL_STAGE_META = {
 '00': { code: '00', title: 'Intake Router', defaultStatus: 'CLEARED' },
 '01': { code: '01', title: 'Build & Solution Planner', defaultStatus: 'LOCKED' },
 '01b': { code: '01b', title: 'Million-O-Meter', defaultStatus: 'PENDING' },
 '03-m1': { code: '03 · M1', title: 'Rev-Invoicer (Pre-Work)', defaultStatus: 'UNAPPROVED' },
 '02': { code: '02', title: 'Build & Doc Executor', defaultStatus: 'ACTIVE' },
 '02b': { code: '02b', title: 'Client Dossier', defaultStatus: 'ISOLATED' },
 '02c': { code: '02c', title: 'Verified Doc + Pre-Compile QA', defaultStatus: 'PENDING' },
 '03-m2': { code: '03 · M2', title: 'Rev-Invoicer (Post-Audit)', defaultStatus: 'DRAFT_READY' },
 '04': { code: '04', title: 'Drive Catalog Architect', defaultStatus: 'DRAFT_V1_1' },
 '05': { code: '05', title: 'Self-Improvement Architect', defaultStatus: 'TRIAGE_OPEN' }
};
function buildInspectorChecklistRows(stageKey, state, fileCount) {
 const hasMatter = Boolean(state && state.matter_id && String(state.matter_id).trim());
 if (!hasMatter) {
  return [
   { label: 'Active matter required for Stage ' + String(stageKey || '').toUpperCase(), badge: 'NO MATTER', tone: 'muted' },
   { label: 'Live gate verification & pricing math', badge: '—', tone: 'muted' },
   { label: 'Downstream handoff readiness', badge: 'NO MATTER', tone: 'muted' }
  ];
 }
 const gates = (state && state.gates) || {};
 const p = resolveMatterPricing(state);
 const isolated = Boolean(state && state.isolated);
 const g00 = String(gates['00'] || 'CLEARED').toUpperCase();
 const g01 = String(gates['01'] || 'LOCKED').toUpperCase();
 const g01b = String(gates['01b'] || 'PENDING').toUpperCase();
 const g03m1 = String(gates['03-m1'] || 'UNAPPROVED').toUpperCase();
 const g02 = String(gates['02'] || 'ACTIVE').toUpperCase();
 const g02c = String(gates['02c'] || 'PENDING').toUpperCase();
 const g03m2 = String(gates['03-m2'] || 'DRAFT_READY').toUpperCase();
 const g04 = String(gates['04'] || 'DRAFT_V1_1').toUpperCase();
 const g05 = String(gates['05'] || 'TRIAGE_OPEN').toUpperCase();
 const filesLoaded = typeof fileCount === 'number';
 const filesTone = filesLoaded && fileCount > 0 ? 'ok' : 'muted';
 const filesBadge = filesLoaded ? (fileCount + ' FILE' + (fileCount === 1 ? '' : 'S')) : 'CHECKING';
 function gateTone(verdict) {
  if (!verdict || verdict === 'PENDING' || verdict === 'TRIAGE_OPEN') return 'muted';
  if (verdict.includes('HOLD') || verdict.includes('HELD') || verdict.includes('QUARANTINE') || verdict === 'UNAPPROVED') return 'warn';
  return 'ok';
 }
 switch (stageKey) {
  case '00':
   return [
    { label: 'Canonical Matter ID (' + (state.matter_id || 'No Matter') + ')', badge: state.matter_id ? 'LOCKED' : 'PENDING', tone: state.matter_id ? 'ok' : 'muted' },
    { label: 'Entity & classification (' + _fdEnt(state.entity) + ')', badge: isolated ? 'ISOLATED' : 'INTERNAL', tone: isolated ? 'warn' : 'info' },
    { label: 'Intake Router gate status', badge: g00, tone: gateTone(g00) }
   ];
  case '01':
   return [
    { label: 'Scope brief captured', badge: state.intake_summary ? 'PRESENT' : 'EMPTY', tone: state.intake_summary ? 'ok' : 'muted' },
    { label: 'Pre-Work Lock Gate (Stage 01)', badge: g01, tone: gateTone(g01) },
    { label: 'Downstream 03-M1 quote readiness', badge: g03m1 === 'APPROVED' ? 'CLEARED' : 'AWAITING 03-M1', tone: g03m1 === 'APPROVED' ? 'ok' : 'info' }
   ];
  case '01b':
   return [
    { label: 'Viability branch verdict', badge: g01b, tone: gateTone(g01b) },
    { label: 'Operating entity rate profile', badge: _fdEnt(state.entity).toUpperCase(), tone: 'info' },
    { label: 'Stage 01 Pre-Work Lock dependency', badge: g01, tone: gateTone(g01) }
   ];
  case '03-m1':
   return [
    { label: 'Pre-Work Lock from Stage 01', badge: (g01 === 'LOCKED' || g01 === 'PREWORK_LOCKED' || g01 === 'SPECS_LOCKED' || g01 === 'APPROVED') ? 'PASS' : g01, tone: gateTone(g01) },
    { label: p.tierLabel + ' tier math (' + fmtUsd(p.due, 2) + ')', badge: 'VERIFIED', tone: 'info' },
    { label: 'Commercial sign-off before Stage 02', badge: g03m1 === 'APPROVED' ? 'APPROVED' : 'PENDING', tone: g03m1 === 'APPROVED' ? 'ok' : 'warn' }
   ];
  case '02':
   return [
    { label: 'Commercial Quote Gate (03-M1)', badge: g03m1, tone: gateTone(g03m1) },
    { label: 'Build deliverable files in workspace', badge: filesBadge, tone: filesTone },
    { label: 'Stage 02 execution gate', badge: g02, tone: gateTone(g02) }
   ];
  case '02b':
   return [
    { label: 'Client isolation firewall', badge: isolated ? 'CLIENT-ISOLATED' : 'INTERNAL', tone: isolated ? 'warn' : 'ok' },
    { label: 'Shared 768-D Qdrant RAG indexing', badge: isolated ? 'BLOCKED' : 'ENABLED', tone: isolated ? 'warn' : 'ok' },
    { label: 'Matter boundary scope', badge: state.matter_id || 'NO MATTER', tone: 'info' }
   ];
  case '02c':
   return [
    { label: 'Deliverable files available for compile', badge: filesBadge, tone: filesTone },
    { label: 'Pre-Compile QA & Typst 0.15.1 verdict', badge: g02c, tone: gateTone(g02c) },
    { label: 'Release handoff to 03-M2', badge: (g02c === 'PASS' || g02c === 'APPROVED') ? 'READY' : 'BLOCKED', tone: (g02c === 'PASS' || g02c === 'APPROVED') ? 'ok' : 'warn' }
   ];
  case '03-m2':
   return [
    { label: 'Stage 02c QA verification', badge: g02c, tone: gateTone(g02c) },
    { label: 'Final invoice amount (' + p.tierLabel + ')', badge: fmtUsd(p.due, 2), tone: 'info' },
    { label: 'Gmail PLAIN_TEXT draft gate', badge: g03m2, tone: gateTone(g03m2) }
   ];
  case '04':
   return [
    { label: 'Cataloged matter artifacts', badge: filesBadge, tone: filesTone },
    { label: 'drive_knowledge_768d firewall', badge: isolated ? 'BLOCKED' : 'INDEXED', tone: isolated ? 'warn' : 'ok' },
    { label: 'Drive catalog commit gate', badge: g04, tone: gateTone(g04) }
   ];
  case '05':
   return [
    { label: 'Stage 04 Catalog v1.1 dependency', badge: g04, tone: gateTone(g04) },
    { label: 'Release freeze lock', badge: state.frozenRelease ? 'FROZEN' : 'UNFROZEN', tone: state.frozenRelease ? 'ok' : 'muted' },
    { label: 'Ship & self-improvement gate', badge: g05, tone: gateTone(g05) }
   ];
  default:
   return [
    { label: 'Matter state synced from /api/state', badge: 'LIVE', tone: 'ok' }
   ];
 }
}
function buildInspectorStageJson(stageKey, state, fileCount) {
 const s = state || loadState();
 const hasMatter = Boolean(s && s.matter_id && String(s.matter_id).trim());
 const gates = s.gates || {};
 const p = resolveMatterPricing(s);
 const payload = {
  stage: stageKey.toUpperCase(),
  matter_id: hasMatter ? s.matter_id : null,
  entity: _fdEnt(s.entity),
  isolated: Boolean(s.isolated),
  gate_verdict: hasMatter
   ? String(gates[stageKey] || (RAIL_STAGE_META[stageKey] && RAIL_STAGE_META[stageKey].defaultStatus) || 'PENDING')
   : 'NO_MATTER'
 };
 if (hasMatter && s.nickname) payload.nickname = s.nickname;
 if (stageKey === '01') {
  payload.pre_work_lock = hasMatter && ['LOCKED', 'PREWORK_LOCKED', 'SPECS_LOCKED', 'APPROVED'].includes(payload.gate_verdict.toUpperCase());
  payload.has_intake_summary = hasMatter && Boolean(s.intake_summary);
 } else if (stageKey === '01b') {
  const sc = hasMatter && s.viability_score != null && s.viability_score !== '' ? Number(s.viability_score) : null;
  payload.viability_score = sc != null && !isNaN(sc) ? sc : null;
  payload.viability_factors = hasMatter && s.viability_factors && typeof s.viability_factors === 'object' ? s.viability_factors : null;
 } else if (stageKey === '03-m1' || stageKey === '03-m2') {
  payload.pricing_tier = hasMatter ? p.tier : null;
  payload.full_value_usd = hasMatter ? p.full : 0;
  payload.quote_usd = hasMatter ? p.due : 0;
  payload.pilot_zero = hasMatter && p.tier === 'PILOT_ZERO';
 } else if (stageKey === '02' || stageKey === '02c' || stageKey === '04') {
  payload.file_count = hasMatter && typeof fileCount === 'number' ? fileCount : 0;
  payload.qdrant_768d = s.isolated ? 'BLOCKED' : 'INDEXED';
 } else if (stageKey === '02b') {
  payload.shared_rag = s.isolated ? 'BLOCKED' : 'INDEXED_768D';
 } else if (stageKey === '05') {
  payload.frozen_release = hasMatter && Boolean(s.frozenRelease);
 }
 return payload;
}
function renderInspectorChecklist(stageKey, state, fileCount) {
 const panel = document.getElementById('panel-checklist');
 if (!panel) return;
 panel.textContent = '';
 const rows = buildInspectorChecklistRows(stageKey, state, fileCount);
 rows.forEach(function (item) {
  const row = document.createElement('div');
  const borderCls = item.tone === 'warn' ? 'border-secondary' : 'border-outline-variant';
  row.className = 'p-md rounded bg-surface border ' + borderCls + ' flex items-center justify-between gap-sm';
  const labelSpan = document.createElement('span');
  labelSpan.className = 'font-body text-body-sm text-on-surface';
  labelSpan.textContent = item.label;
  const badgeSpan = document.createElement('span');
  let toneCls = 'text-on-surface-variant';
  if (item.tone === 'ok') toneCls = 'text-success';
  else if (item.tone === 'info') toneCls = 'text-tertiary';
  else if (item.tone === 'warn') toneCls = 'text-secondary';
  badgeSpan.className = 'font-mono text-mono-sm shrink-0 ' + toneCls;
  badgeSpan.textContent = item.badge;
  row.appendChild(labelSpan);
  row.appendChild(badgeSpan);
  panel.appendChild(row);
 });
 const caption = document.createElement('p');
 caption.className = 'font-mono text-mono-sm text-on-surface-variant mt-xs';
 caption.textContent = 'Live state synced · Edit gates in Stage View';
 panel.appendChild(caption);
}
function renderInspectorArtifacts(files, matterId, errMsg) {
 const panel = document.getElementById('panel-artifacts');
 if (!panel) return;
 panel.textContent = '';
 if (errMsg) {
  const errEl = document.createElement('div');
  errEl.className = 'p-md rounded bg-surface border border-secondary font-mono text-mono-sm text-secondary';
  errEl.textContent = errMsg;
  panel.appendChild(errEl);
  return;
 }
 if (!Array.isArray(files) || files.length === 0) {
  const empty = document.createElement('div');
  empty.className = 'p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant';
  empty.textContent = 'No artifacts generated yet for ' + matterId + '. Open Stage 02 Build to generate deliverables.';
  panel.appendChild(empty);
  return;
 }
 files.forEach(function (f) {
  const row = document.createElement('div');
  row.className = 'p-md rounded bg-surface border border-outline-variant flex items-center justify-between gap-sm';
  const link = document.createElement('a');
  const artifactUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(matterId) + '&name=' + encodeURIComponent(f.name || '');
  if (typeof bindAuthenticatedFileLink === 'function') {
   bindAuthenticatedFileLink(link, { mode: 'tab', url: artifactUrl, filename: String(f.name || '') });
  } else {
   link.href = withTenantUrl(artifactUrl);
  }
  link.target = '_blank';
  link.rel = 'noopener';
  link.className = 'font-mono text-mono-sm text-primary hover:underline truncate';
  link.textContent = String(f.name || '');
  const rightWrap = document.createElement('div');
  rightWrap.className = 'flex items-center gap-sm shrink-0';
  const meta = document.createElement('span');
  meta.className = 'font-mono text-mono-sm text-tertiary shrink-0 tabular-nums';
  meta.textContent = fmtBytes(f.bytes) + ' · ' + String(f.scope || 'workspace').toUpperCase();
  const previewBtn = document.createElement('button');
  previewBtn.type = 'button';
  previewBtn.className = 'fd-preview-trigger-btn';
  previewBtn.textContent = 'Preview';
  previewBtn.setAttribute('aria-label', 'Preview ' + String(f.name || 'artifact'));
  previewBtn.addEventListener('click', function () {
   if (typeof window.openDeliverableLightbox === 'function') {
    window.openDeliverableLightbox({
     matterId: matterId,
     files: files,
     activeFileName: f.name,
     triggerEl: previewBtn
    });
   }
  });
  rightWrap.appendChild(meta);
  rightWrap.appendChild(previewBtn);
  row.appendChild(link);
  row.appendChild(rightWrap);
  panel.appendChild(row);
 });
}
function renderInspectorLogs(events, stageKey, matterId, errMsg) {
 const panel = document.getElementById('panel-logs');
 if (!panel) return;
 panel.textContent = '';
 if (errMsg) {
  const errEl = document.createElement('div');
  errEl.className = 'p-sm rounded bg-surface border border-secondary text-secondary';
  errEl.textContent = errMsg;
  panel.appendChild(errEl);
  return;
 }
 if (!Array.isArray(events) || events.length === 0) {
  const empty = document.createElement('div');
  empty.className = 'p-md rounded bg-surface border border-outline-variant text-on-surface-variant';
  empty.textContent = 'No gate events recorded yet for ' + matterId + '.';
  panel.appendChild(empty);
  return;
 }
 const needle = String(stageKey || '').toLowerCase();
 const stageMatches = events.filter(function (ev) {
  return String(ev.msg || '').toLowerCase().includes(needle);
 });
 const header = document.createElement('div');
 header.className = 'text-on-surface-variant pb-xs';
 header.textContent = 'Stage ' + needle.toUpperCase() + ' · ' + stageMatches.length + ' matching / ' + events.length + ' matter event' + (events.length === 1 ? '' : 's');
 panel.appendChild(header);
 const ordered = stageMatches.concat(events.filter(function (ev) {
  return stageMatches.indexOf(ev) === -1;
 })).slice(0, 15);
 ordered.forEach(function (ev) {
  const isStageMatch = stageMatches.indexOf(ev) !== -1;
  const row = document.createElement('div');
  row.className = 'p-sm rounded bg-surface border ' + (isStageMatch ? 'border-primary text-on-surface' : 'border-outline-variant text-on-surface-variant');
  const tsSpan = document.createElement('span');
  tsSpan.className = isStageMatch ? 'text-primary' : 'text-tertiary';
  const rawTs = String(ev.ts || '');
  const timePart = rawTs.includes('T') ? rawTs.split('T')[1].replace('Z', '') : rawTs;
  tsSpan.textContent = '[' + (timePart || '—') + '] ';
  const msgSpan = document.createElement('span');
  msgSpan.textContent = String(ev.msg || '');
  row.appendChild(tsSpan);
  row.appendChild(msgSpan);
  panel.appendChild(row);
 });
}
function wireMainFlightDeck() {
 if (!isPipelineRailPath()) return;
 let activeStage = loadState().selectedStage || '03-m1';
 let inspectorFetchSeq = 0;
 const drawerHeader = document.querySelector('aside[aria-label="Stage Inspector Drawer"] > div > div');
 let openStageLink = document.getElementById('drawer-open-stage-link');
 if (drawerHeader && !openStageLink) {
  openStageLink = document.createElement('a');
  openStageLink.id = 'drawer-open-stage-link';
  openStageLink.href = buildMatterUrl(STAGE_ROUTES[activeStage] || STAGE_ROUTES['03-m1']);
  openStageLink.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary transition-colors duration-state-change ease-state-change';
  openStageLink.innerHTML = '<span>OPEN VIEW</span><span class="material-symbols-outlined text-body-sm" aria-hidden="true">open_in_new</span>';
  drawerHeader.appendChild(openStageLink);
 }
 const approveBtn = document.querySelector('aside[aria-label="Stage Inspector Drawer"] [data-component-id="button-primary"]');
 const holdBtn = document.querySelector('aside[aria-label="Stage Inspector Drawer"] [data-component-id="button-secondary"]');
 const statusPill = document.getElementById('drawer-status-pill');
 mountInspectorEntityMetadata();
 function hydrateRailInspector(stageKey, stateOverride, options) {
  const key = (stageKey && RAIL_STAGE_META[stageKey]) ? stageKey : (activeStage || '03-m1');
  activeStage = key;
  const s = stateOverride || loadState();
  const meta = RAIL_STAGE_META[key];
  const gates = s.gates || {};
  const rawVerdict = String(gates[key] || meta.defaultStatus).toUpperCase();
  const mid = s.matter_id ? String(s.matter_id).trim() : '';
  const codeEl = document.getElementById('drawer-stage-code');
  const titleEl = document.getElementById('drawer-stage-title');
  if (codeEl) codeEl.textContent = meta.code;
  if (titleEl) titleEl.textContent = meta.title;
  if (statusPill) {
   if (!mid) {
    statusPill.textContent = 'NO MATTER';
    statusPill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-surface text-on-surface-variant border border-outline-variant';
   } else {
    const displayStatus = (key === '03-m1' && rawVerdict === 'UNAPPROVED') ? 'GATE UNAPPROVED' : rawVerdict.replace(/_/g, ' ');
    statusPill.textContent = displayStatus;
    const isWarn = rawVerdict === 'UNAPPROVED' || rawVerdict.includes('HOLD') || rawVerdict.includes('HELD') || rawVerdict.includes('QUARANTINE');
    const isOk = CLEARED_GATE_VERDICTS.has(rawVerdict) || rawVerdict === 'CLEARED' || rawVerdict === 'COMMITTED_V1_1' || rawVerdict === 'SHIPPED_V1_1';
    if (isWarn) {
     statusPill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary';
    } else if (isOk) {
     statusPill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
    } else {
     statusPill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-surface text-on-surface-variant border border-outline-variant';
    }
   }
  }
  const banner = document.getElementById('drawer-warning-banner');
  const bannerText = document.getElementById('drawer-warning-text');
  if (banner && bannerText) {
   if (!mid) {
    banner.hidden = true;
   } else {
    const quoteBlocked = key === '03-m1' && rawVerdict !== 'APPROVED';
    const stageHeld = rawVerdict.includes('HOLD') || rawVerdict.includes('HELD') || rawVerdict.includes('QUARANTINE');
    if (quoteBlocked && s.isolated) {
     banner.hidden = false;
     bannerText.textContent = 'Commercial quote gate is unapproved and [CLIENT-ISOLATED] blocks shared 768-D Qdrant indexing.';
    } else if (quoteBlocked) {
     banner.hidden = false;
     bannerText.textContent = 'Commercial quote gate is unapproved. Stage 02 execution remains blocked until 03-M1 clears.';
    } else if (stageHeld) {
     banner.hidden = false;
     bannerText.textContent = 'Stage ' + meta.code + ' is currently ' + rawVerdict + '. Resolve in Stage View before advancing.';
    } else if (s.isolated) {
     banner.hidden = false;
     bannerText.textContent = '[CLIENT-ISOLATED] active: shared 768-D Qdrant indexing is blocked for ' + mid + '.';
    } else {
     banner.hidden = true;
    }
   }
  }
  if (openStageLink && STAGE_ROUTES[key]) {
   openStageLink.href = buildMatterUrl(STAGE_ROUTES[key], mid);
  }
  if (approveBtn) {
   const nextStg = NEXT_STAGE_MAP[key] || 'rail';
   const labelEl = approveBtn.querySelector('span') || approveBtn;
   if (key === '03-m1') {
    labelEl.textContent = 'Approve Quote & Advance to ' + nextStg.toUpperCase();
   } else if (RAIL_WORKSPACE_GATES.has(key)) {
    labelEl.textContent = isRailStageGateCleared(key, s)
     ? ('Advance to ' + nextStg.toUpperCase())
     : ('Open Stage ' + meta.code + ' Workspace');
   } else {
    labelEl.textContent = nextStg === 'rail'
     ? 'Approve Gate'
     : ('Advance to ' + nextStg.toUpperCase());
   }
   approveBtn.disabled = !mid;
   approveBtn.setAttribute('aria-disabled', String(!mid));
  }
  if (holdBtn) {
   holdBtn.disabled = !mid;
   holdBtn.setAttribute('aria-disabled', String(!mid));
  }
  renderInspectorChecklist(key, s, null);
  const jsonPre = document.getElementById('drawer-json-content');
  if (jsonPre) {
   jsonPre.textContent = JSON.stringify(buildInspectorStageJson(key, s, null), null, 2);
  }
  const seq = ++inspectorFetchSeq;
  if (!mid) {
   renderInspectorArtifacts([], '', 'No active matter selected.');
   renderInspectorLogs([], key, '', 'No active matter selected.');
   return;
  }
  const midQuery = '?matter_id=' + encodeURIComponent(mid);
  const forceRefresh = Boolean(options && options.forceRefresh);
  const cacheKey = _railInspectorCacheKey(mid);
  const now = Date.now();
  const cached = !forceRefresh && _railInspectorCache[cacheKey] ? _railInspectorCache[cacheKey] : null;
  const fetchOpts = forceRefresh ? { forceRefresh: true } : undefined;
  if (cached && cached.files && (now - cached.files.fetchedAt) < RAIL_INSPECTOR_CACHE_TTL_MS) {
   const cachedFiles = cached.files.data;
   renderInspectorArtifacts(cachedFiles, mid, '');
   renderInspectorChecklist(key, loadState(), cachedFiles.length);
   if (jsonPre) {
    jsonPre.textContent = JSON.stringify(buildInspectorStageJson(key, loadState(), cachedFiles.length), null, 2);
   }
  } else {
   apiFetch('/api/stage02/files' + midQuery, fetchOpts).then(function (res) {
    if (!res.ok || !res.data) {
     if (seq !== inspectorFetchSeq) return;
     renderInspectorArtifacts([], mid, 'Unable to load artifacts from /api/stage02/files');
     return;
    }
    const files = Array.isArray(res.data.files) ? res.data.files : [];
    if (!_railInspectorCache[cacheKey]) _railInspectorCache[cacheKey] = {};
    _railInspectorCache[cacheKey].files = { data: files, fetchedAt: Date.now() };
    if (seq !== inspectorFetchSeq) return;
    renderInspectorArtifacts(files, mid, '');
    renderInspectorChecklist(key, loadState(), files.length);
    if (jsonPre) {
     jsonPre.textContent = JSON.stringify(buildInspectorStageJson(key, loadState(), files.length), null, 2);
    }
   });
  }
  if (cached && cached.events && (now - cached.events.fetchedAt) < RAIL_INSPECTOR_CACHE_TTL_MS) {
   renderInspectorLogs(cached.events.data, key, mid, '');
  } else {
   apiFetch('/api/events' + midQuery + '&limit=50', fetchOpts).then(function (res) {
    if (!res.ok || !res.data) {
     if (seq !== inspectorFetchSeq) return;
     renderInspectorLogs([], key, mid, 'Unable to load gate logs from /api/events');
     return;
    }
    const events = Array.isArray(res.data.events) ? res.data.events : [];
    if (!_railInspectorCache[cacheKey]) _railInspectorCache[cacheKey] = {};
    _railInspectorCache[cacheKey].events = { data: events, fetchedAt: Date.now() };
    if (seq !== inspectorFetchSeq) return;
    renderInspectorLogs(events, key, mid, '');
   });
  }
 }
 window.__fdHydrateRailInspector = hydrateRailInspector;
 function syncActiveStage(stageKey) {
  if (!stageKey || !STAGE_ROUTES[stageKey]) return;
  activeStage = stageKey;
  const next = saveState({ selectedStage: stageKey }, undefined, { preserveRailInspectorCache: true });
  refreshRailGateBadges(next);
  if (typeof window.selectStage !== 'function') {
   hydrateRailInspector(stageKey, next);
  }
  if (openStageLink) {
   openStageLink.href = buildMatterUrl(STAGE_ROUTES[stageKey]);
  }
 }
 document.querySelectorAll('.stage-card[data-stage]').forEach(function (card, idx) {
  const stageKey = card.dataset.stage;
  const route = STAGE_ROUTES[stageKey];
  if (!route) return;
  if (!card.dataset.fdRevealWired) {
   card.dataset.fdRevealWired = 'true';
   card.style.setProperty('--fd-stagger-index', String(idx));
   card.classList.add('fd-rail-card-reveal');
  }
  const trigger = card.querySelector('.stage-select-trigger');
  if (trigger) {
   trigger.addEventListener('click', function () {
    syncActiveStage(stageKey);
   });
   trigger.addEventListener('dblclick', function () {
    navigateTo(route);
   });
  }
  const openSpanId = 'stage-open-' + stageKey;
  const titleId = trigger && trigger.id;
  const titleText = trigger ? trigger.textContent.trim() : stageKey;
  const header = card.querySelector('header');
  if (header && !card.querySelector('.stage-open-link')) {
   const link = document.createElement('a');
   link.href = buildMatterUrl(route);
   link.className = 'stage-open-link inline-flex items-center gap-0.5 px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-primary hover:border-primary';
   link.title = 'Open ' + titleText + ' workspace';
   link.innerHTML = '<span id="' + openSpanId + '">OPEN</span><span class="material-symbols-outlined text-body-sm fd-arrow-icon" aria-hidden="true">arrow_outward</span>';
   if (titleId) {
    link.setAttribute('aria-labelledby', openSpanId + ' ' + titleId);
   } else {
    link.setAttribute('aria-label', 'Open ' + titleText);
   }
   header.appendChild(link);
  } else if (!header && !card.querySelector('.stage-open-link')) {
   const link = document.createElement('a');
   link.href = buildMatterUrl(route);
   link.className = 'stage-open-link inline-flex items-center gap-0.5 px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-primary hover:border-primary shrink-0';
   link.title = 'Open ' + titleText + ' workspace';
   link.innerHTML = '<span id="' + openSpanId + '">OPEN</span>';
   if (titleId) {
    link.setAttribute('aria-labelledby', openSpanId + ' ' + titleId);
   } else {
    link.setAttribute('aria-label', 'Open ' + titleText);
   }
   card.appendChild(link);
  }
 });
 if (typeof window.selectStage === 'function' && activeStage) {
  window.selectStage(activeStage);
 } else {
  hydrateRailInspector(activeStage, loadState());
 }
 refreshRailGateBadges(loadState());
 if (approveBtn) {
  approveBtn.addEventListener('click', function () {
   if (approveBtn.disabled) return;
   const nextStage = NEXT_STAGE_MAP[activeStage] || 'rail';
   const targetStage = nextStage === 'rail' ? '05' : nextStage;
   const targetRoute = STAGE_ROUTES[nextStage] || STAGE_ROUTES[activeStage];
   function finishRailAdvance(next, msg) {
    if (nextStage === 'rail') {
     refreshRailGateBadges(next);
     hydrateRailInspector(activeStage, next, { forceRefresh: true });
     showToast(msg, 'ok');
     return;
    }
    navigateTo(targetRoute, msg);
   }
   if (activeStage === '03-m1') {
    approveBtn.disabled = true;
    const p = resolveMatterPricing(loadState());
    apiFetch('/api/stage03m1/approve', {
     method: 'POST',
     headers: { 'Content-Type': 'application/json' },
     body: JSON.stringify({ matter_id: activeMatterId(), pricing_tier: p.tier, full_value_usd: p.full, overhead_floor_usd: p.floor, quote_usd: p.due })
    }).then(function (res) {
     if (!res || !res.ok) {
      approveBtn.disabled = false;
      showToast((res && res.errorMessage) || 'Failed to approve 03-M1 quote', 'error');
      return;
     }
     const st = (res.data && res.data.state && typeof res.data.state === 'object') ? res.data.state : {};
     const g03 = (st.gates && st.gates['03-m1']) || (p.tier === 'PILOT_ZERO' ? 'PILOT_ZERO' : 'APPROVED');
     applyServerStateLocal(Object.assign({}, st, { gates: Object.assign({}, st.gates || {}, { '03-m1': g03 }) }));
     return advanceSelectedStage(targetStage, 'Approved gate ' + activeStage, {
      errorMessage: 'Failed to advance to ' + targetStage.toUpperCase(),
      onSuccess: function (next) {
       approveBtn.disabled = false;
       if (statusPill) {
        statusPill.textContent = 'GATE APPROVED';
        statusPill.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
       }
       finishRailAdvance(next, 'Gate ' + activeStage.toUpperCase() + ' approved · advancing to ' + nextStage.toUpperCase());
      },
      onError: function () { approveBtn.disabled = false; }
     });
    });
    return;
   }
   if (RAIL_WORKSPACE_GATES.has(activeStage) && !isRailStageGateCleared(activeStage, loadState())) {
    navigateTo(STAGE_ROUTES[activeStage], 'Open Stage ' + activeStage.toUpperCase() + ' workspace to complete gate');
    return;
   }
   approveBtn.disabled = true;
   advanceSelectedStage(targetStage, 'Advanced stage ' + activeStage, {
    errorMessage: 'Failed to advance to ' + targetStage.toUpperCase(),
    onSuccess: function (next) {
     approveBtn.disabled = false;
     finishRailAdvance(next, nextStage === 'rail'
      ? ('Gate ' + activeStage.toUpperCase() + ' synced · pipeline rail updated')
      : ('Stage ' + activeStage.toUpperCase() + ' cleared · advancing to ' + nextStage.toUpperCase()));
    },
    onError: function () { approveBtn.disabled = false; }
   });
  });
 }
 if (holdBtn) {
  holdBtn.addEventListener('click', function () {
   const gates = loadState().gates || {};
   gates[activeStage] = 'HELD';
   const next = saveState({ gates: gates }, 'Held stage ' + activeStage);
   refreshRailGateBadges(next);
   hydrateRailInspector(activeStage, next, { forceRefresh: true });
   showToast('Stage ' + activeStage.toUpperCase() + ' placed on HOLD / Risk Flagged', 'hold');
  });
 }
}
function mountInspectorEntityMetadata() {
 const inspectorAside = document.querySelector('aside[aria-label="Stage Inspector Drawer"]');
 if (!inspectorAside || document.getElementById('fd-inspector-entity-meta')) return;
 const warningBanner = document.getElementById('drawer-warning-banner');
 const anchor = warningBanner || inspectorAside.querySelector('div > div');
 if (!anchor) return;
 const box = document.createElement('section');
 box.id = 'fd-inspector-entity-meta';
 box.setAttribute('aria-label', 'Active Matter Metadata and Entity Reassignment');
 box.className = 'fd-inspector-meta';
 const topRow = document.createElement('div');
 topRow.className = 'flex flex-wrap items-center justify-between gap-xs';
 const heading = document.createElement('span');
 heading.className = 'font-mono text-mono-sm text-tertiary';
 heading.textContent = 'MATTER METADATA // ENTITY REASSIGNMENT';
 const archiveBtn = document.createElement('button');
 archiveBtn.type = 'button';
 archiveBtn.id = 'fd-inspector-archive-btn';
 archiveBtn.className = 'px-xs py-0.5 rounded border border-outline-variant bg-surface-container font-mono text-mono-sm text-on-surface-variant hover:border-primary hover:text-primary cursor-pointer shrink-0';
 topRow.appendChild(heading);
 topRow.appendChild(archiveBtn);
 const controlsRow = document.createElement('div');
 controlsRow.className = 'flex items-center gap-xs';
 const select = document.createElement('select');
 select.id = 'fd-inspector-entity-select';
 select.setAttribute('aria-label', 'Reassign matter operating entity');
 select.className = 'flex-1 px-sm py-xs rounded bg-surface-container border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none';
 function populateEntityOptions(state) {
  const tenantBrand = window.__fdTenantBrand || null;
  const wlMode = isFieldItWhiteLabelState(state, tenantBrand);
  const tenantLabel = (tenantBrand && tenantBrand.display_name) ? String(tenantBrand.display_name) : 'White-Label Operations';
  const options = wlMode
   ? [
     ['FieldIT', tenantLabel],
     ['FieldIT-WhiteLabel', tenantLabel + ' (White-Label)']
    ]
   : [
     ['SpatialOps', 'SpatialOps, LLC'],
     ['SLCreations', 'SLCreations'],
     ['Defiant Fungi', 'Defiant Fungi (DBA)'],
     ['FieldIT', 'FieldIT'],
     ['FieldIT-WhiteLabel', 'FieldIT (White-Label)']
    ];
  select.textContent = '';
  options.forEach(function (pair) {
   const opt = document.createElement('option');
   opt.value = pair[0];
   opt.textContent = pair[1];
   select.appendChild(opt);
  });
 }
 populateEntityOptions(loadState());
 const applyBtn = document.createElement('button');
 applyBtn.type = 'button';
 applyBtn.id = 'fd-inspector-entity-apply';
 applyBtn.className = 'px-sm py-xs rounded bg-surface-container border border-outline-variant font-mono text-mono-sm text-primary hover:border-primary cursor-pointer shrink-0';
 applyBtn.textContent = 'Reassign';
 controlsRow.appendChild(select);
 controlsRow.appendChild(applyBtn);
 const confirmBox = document.createElement('div');
 confirmBox.id = 'fd-inspector-entity-confirm';
 confirmBox.hidden = true;
 confirmBox.className = 'fd-inspector-meta-confirm';
 const confirmMsg = document.createElement('div');
 confirmMsg.id = 'fd-inspector-entity-confirm-msg';
 const confirmActions = document.createElement('div');
 confirmActions.className = 'flex items-center justify-end gap-xs';
 const cancelConfirmBtn = document.createElement('button');
 cancelConfirmBtn.type = 'button';
 cancelConfirmBtn.id = 'fd-inspector-entity-cancel';
 cancelConfirmBtn.className = 'px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant hover:border-outline cursor-pointer';
 cancelConfirmBtn.textContent = 'Cancel';
 const okConfirmBtn = document.createElement('button');
 okConfirmBtn.type = 'button';
 okConfirmBtn.id = 'fd-inspector-entity-confirm-btn';
 okConfirmBtn.className = 'px-sm py-xs rounded bg-secondary text-on-secondary border border-secondary font-mono text-mono-sm font-semibold cursor-pointer';
 okConfirmBtn.textContent = 'Confirm Reassignment';
 confirmActions.appendChild(cancelConfirmBtn);
 confirmActions.appendChild(okConfirmBtn);
 confirmBox.appendChild(confirmMsg);
 confirmBox.appendChild(confirmActions);
 box.appendChild(topRow);
 box.appendChild(controlsRow);
 box.appendChild(confirmBox);
 anchor.insertAdjacentElement('afterend', box);
 let pendingEntity = null;
 function computeEntityPatch(cur, newEntity) {
  const patch = { entity: newEntity };
  let rateCardChanges = false;
  let oldQuote = Number(cur.quote_usd || 0);
  let newQuote = oldQuote;
  if (!cur.quote_breakdown) {
   const oldProf = profileForEntity(cur.entity || 'SpatialOps');
   const newProf = profileForEntity(newEntity);
   patch.full_value_usd = newProf.fullDefault;
   patch.overhead_floor_usd = newProf.floorDefault;
   newQuote = computeTierQuote(newProf.fullDefault, newProf.floorDefault, cur.pricing_tier);
   patch.quote_usd = newQuote;
   rateCardChanges = (oldProf.fullDefault !== newProf.fullDefault || oldProf.floorDefault !== newProf.floorDefault);
  }
  return { patch: patch, rateCardChanges: rateCardChanges, oldQuote: oldQuote, newQuote: newQuote };
 }
 function syncMeta(state) {
  const s = state || loadState();
  populateEntityOptions(s);
  const targetVal = s.entity || 'SpatialOps';
  const hasOpt = Array.from(select.options).some(function (o) { return o.value === targetVal; });
  select.value = hasOpt ? targetVal : (select.options[0] ? select.options[0].value : 'FieldIT-WhiteLabel');
  archiveBtn.textContent = s.archived ? 'Unarchive' : 'Archive';
  archiveBtn.title = s.archived ? 'Restore archived matter to active portfolio' : 'Archive this matter (hidden by default in portfolio)';
  confirmBox.hidden = true;
  pendingEntity = null;
 }
 window.__fdSyncInspectorMeta = syncMeta;
 syncMeta(loadState());
 applyBtn.addEventListener('click', function () {
  const cur = loadState();
  const targetEntity = select.value;
  if (!targetEntity || targetEntity === _fdEnt(cur.entity)) {
   showToast('Matter is already assigned to ' + (ENTITY_DISPLAY[targetEntity] || targetEntity), 'ok');
   return;
  }
  const plan = computeEntityPatch(cur, targetEntity);
  pendingEntity = targetEntity;
  if (plan.rateCardChanges) {
   confirmMsg.textContent =
    'Reassign ' + cur.matter_id + ' from ' + _fdEnt(cur.entity) + ' to ' + targetEntity +
    '? Rate-card defaults will update quote from ' + fmtUsd(plan.oldQuote, 2) + ' to ' + fmtUsd(plan.newQuote, 2) + '.';
  } else {
   confirmMsg.textContent =
    'Reassign ' + cur.matter_id + ' from ' + _fdEnt(cur.entity) + ' to ' + targetEntity + '?';
  }
  confirmBox.hidden = false;
 });
 cancelConfirmBtn.addEventListener('click', function () {
  syncMeta(loadState());
 });
 okConfirmBtn.addEventListener('click', function () {
  if (!pendingEntity) return;
  const cur = loadState();
  const plan = computeEntityPatch(cur, pendingEntity);
  const next = saveState(plan.patch, 'Entity reassigned to ' + pendingEntity);
  applyEntityVisuals(pendingEntity);
  hydrateDynamicMatterDOM(next);
  syncMeta(next);
  showToast('Matter reassigned to ' + (ENTITY_DISPLAY[pendingEntity] || pendingEntity), 'ok');
 });
 archiveBtn.addEventListener('click', function () {
  const cur = loadState();
  if (_isEmptyMatterState(cur)) {
   showToast('Select or create an active matter before opening closeout.', 'hold');
   return;
  }
  openMatterCloseoutModal({
   mode: cur.archived ? 'reopen' : 'closeout',
   matterId: cur.matter_id,
   stateSnapshot: cur,
   triggerEl: archiveBtn
  });
 });
}
function startLiveHealthPolling() {
 if (typeof refreshLiveHealthTelemetry === 'function') {
 refreshLiveHealthTelemetry(false);
 }
 if (!window.__fdHealthPollTimer && typeof window.setInterval === 'function') {
 window.__fdHealthPollTimer = window.setInterval(function () {
 if (typeof document !== 'undefined' && document.hidden) return;
 refreshLiveHealthTelemetry(false);
 }, 15000);
 }
}
async function refreshLiveHealthTelemetry(forceRefresh) {
 const url = forceRefresh ? '/api/health?refresh=1' : '/api/health';
 try {
 const res = await apiFetch(url, { method: 'GET' });
 if (res && res.ok && res.data) {
 if (typeof applyHealthTelemetryToUI === 'function') {
  applyHealthTelemetryToUI(res.data);
 }
 return res.data;
 }
 const offline = {
 status: 'offline',
 dependencies_status: 'offline',
 dependencies: {
  n8n: { status: 'offline', detail: (res && res.error) || 'Backend unreachable' },
  colab: { status: 'offline', detail: 'Backend unreachable' },
  ollama_generate: { status: 'offline', cooldown_remaining_s: 0 },
  ollama_embed: { status: 'offline', cooldown_remaining_s: 0 },
  gemini_embed: { status: 'offline', cooldown_remaining_s: 0 }
 },
 pending_queues: { total_pending: 0, vault_nomic: { pending_count: 0 }, shared_gemini: { pending_count: 0 } }
 };
 if (typeof applyHealthTelemetryToUI === 'function') {
 applyHealthTelemetryToUI(offline);
 }
 return offline;
 } catch (err) {
 console.warn('[flightdeck] health poll failed', err);
 return null;
 }
}
window.refreshLiveHealthTelemetry = refreshLiveHealthTelemetry;
function _diagToneClass(status) {
 const s = String(status || 'unknown').toLowerCase();
 if (s === 'ok' || s === 'closed' || s === 'connected') return 'fd-tone-ok';
 if (s === 'degraded' || s === 'open' || s === 'cooldown') return 'fd-tone-degraded';
 if (s === 'offline' || s === 'error') return 'fd-tone-offline';
 return 'fd-tone-unconfigured';
}
function _triggerDownloadUrl(url, fallbackFilename) {
 const a = document.createElement('a');
 a.href = url;
 a.download = fallbackFilename;
 a.rel = 'noopener';
 document.body.appendChild(a);
 a.click();
 a.remove();
}
function ensureShellLiveRegion() {
 let region = document.getElementById('fd-shell-live-region');
 if (!region && document.body) {
 region = document.createElement('div');
 region.id = 'fd-shell-live-region';
 region.className = 'sr-only';
 region.setAttribute('role', 'status');
 region.setAttribute('aria-live', 'polite');
 region.setAttribute('aria-atomic', 'true');
 document.body.appendChild(region);
 }
 return region;
}
window.ensureShellLiveRegion = ensureShellLiveRegion;
function announceStatus(message, politeness) {
 const region = ensureShellLiveRegion();
 if (!region) return;
 const text = String(message == null ? '' : message).trim();
 if (!text) return;
 if (politeness === 'assertive' || politeness === 'polite') {
 region.setAttribute('aria-live', politeness);
 } else {
 region.setAttribute('aria-live', 'polite');
 }
 region.textContent = '';
 const commit = function () {
 region.textContent = text;
 };
 if (typeof window.requestAnimationFrame === 'function') {
 window.requestAnimationFrame(commit);
 } else {
 setTimeout(commit, 16);
 }
}
window.announceStatus = announceStatus;
function createShellAccessibleDialog(modal, options) {
 return createAccessibleDialog(modal, options);
}
window.createShellAccessibleDialog = createShellAccessibleDialog;
function openSystemDiagnosticsDrawer(triggerEl) {
 let backdrop = document.getElementById('fd-diagnostics-backdrop');
 if (!backdrop) {
 backdrop = document.createElement('div');
 backdrop.id = 'fd-diagnostics-backdrop';
 backdrop.className = 'fd-diag-backdrop';
 backdrop.hidden = true;
 backdrop.innerHTML =
 '<aside id="fd-diagnostics-drawer" class="fd-diag-drawer" role="dialog" aria-modal="true" aria-labelledby="fd-diag-title" hidden>' +
  '<div class="fd-portfolio-header">' +
  '<div class="fd-portfolio-title-wrap">' +
   '<span class="material-symbols-outlined text-primary" aria-hidden="true">monitor_heart</span>' +
   '<h2 id="fd-diag-title" class="fd-portfolio-title">System Diagnostics</h2>' +
   '<span id="fd-diag-overall-badge" class="fd-portfolio-count">CHECKING</span>' +
  '</div>' +
  '<div class="flex items-center gap-2">' +
   '<button id="fd-diag-refresh-btn" type="button" class="fd-portfolio-page-btn" title="Force live dependency probe">Refresh Probes</button>' +
   '<button id="fd-diag-close-btn" type="button" class="fd-portfolio-close" aria-label="Close System Diagnostics">' +
   '<span class="material-symbols-outlined text-[18px]" aria-hidden="true">close</span>' +
   '</button>' +
  '</div>' +
  '</div>' +
  '<div id="fd-diag-body" class="fd-diag-body">' +
  '<div class="text-xs font-mono text-slate-400">Loading live dependency telemetry...</div>' +
  '</div>' +
  '<div class="fd-portfolio-footer">' +
  '<div class="flex flex-wrap items-center gap-2">' +
   '<button id="fd-diag-download-events" type="button" class="fd-portfolio-page-btn">Download Events (JSONL)</button>' +
   '<button id="fd-diag-download-bundle" type="button" class="fd-portfolio-page-btn">Download Diagnostics JSON</button>' +
  '</div>' +
  '<span id="fd-diag-updated-at" class="text-[10px] font-mono text-slate-400"></span>' +
  '</div>' +
 '</aside>';
 document.body.appendChild(backdrop);
 const drawer = backdrop.querySelector('#fd-diagnostics-drawer') || backdrop;
 const dialog = createShellAccessibleDialog(drawer, {
 labelledBy: 'fd-diag-title',
 initialFocus: '#fd-diag-close-btn',
 onClose: function () {
  backdrop.hidden = true;
  announceStatus('System Diagnostics closed');
 }
 });
 backdrop._fdDialog = dialog;
 const closeDrawer = function () {
 dialog.close({ restoreFocus: true });
 };
 backdrop.addEventListener('click', function (ev) {
 if (ev.target === backdrop) closeDrawer();
 });
 const closeBtn = backdrop.querySelector('#fd-diag-close-btn');
 if (closeBtn) closeBtn.addEventListener('click', closeDrawer);
 const refreshBtn = backdrop.querySelector('#fd-diag-refresh-btn');
 if (refreshBtn) {
 refreshBtn.addEventListener('click', async function () {
  refreshBtn.disabled = true;
  refreshBtn.textContent = 'Probing...';
  const data = await refreshLiveHealthTelemetry(true);
  renderDiagnosticsBody(backdrop, data);
  refreshBtn.disabled = false;
  refreshBtn.textContent = 'Refresh Probes';
  announceStatus('System Diagnostics probes refreshed');
 });
 }
 const dlEventsBtn = backdrop.querySelector('#fd-diag-download-events');
 if (dlEventsBtn) {
 dlEventsBtn.addEventListener('click', function () {
  _triggerDownloadUrl('/api/events?format=jsonl', 'flightdeck_events.jsonl');
 });
 }
 const dlBundleBtn = backdrop.querySelector('#fd-diag-download-bundle');
 if (dlBundleBtn) {
 dlBundleBtn.addEventListener('click', function () {
  _triggerDownloadUrl('/api/diagnostics/export', 'flightdeck_diagnostics.json');
 });
 }
 }
 backdrop.hidden = false;
 if (backdrop._fdDialog) {
 backdrop._fdDialog.open(triggerEl || document.activeElement);
 }
 announceStatus('System Diagnostics opened');
 if (window.__fdLastHealth) {
 renderDiagnosticsBody(backdrop, window.__fdLastHealth);
 }
 refreshLiveHealthTelemetry(false).then(function (data) {
 if (data && !backdrop.hidden) {
 renderDiagnosticsBody(backdrop, data);
 }
 });
}
window.openSystemDiagnosticsDrawer = openSystemDiagnosticsDrawer;
function renderDiagnosticsBody(backdrop, health) {
 const body = backdrop.querySelector('#fd-diag-body');
 const overallBadge = backdrop.querySelector('#fd-diag-overall-badge');
 const updatedAt = backdrop.querySelector('#fd-diag-updated-at');
 if (!body || !health) return;
 const overall = String(health.dependencies_status || health.status || 'unknown').toUpperCase();
 if (overallBadge) {
 overallBadge.textContent = overall;
 overallBadge.className = 'fd-portfolio-count ' + _diagToneClass(overall);
 }
 if (updatedAt) {
 updatedAt.textContent = health.checked_at ? ('Checked: ' + health.checked_at) : '';
 }
 const deps = health.dependencies || {};
 const queues = deps.pending_queues || health.pending_queues || {};
 const vaultCount = Number(
 queues.vault_nomic_pending != null
 ? queues.vault_nomic_pending
 : ((queues.vault_nomic && queues.vault_nomic.pending_count) || 0)
 );
 const sharedCount = Number(
 queues.shared_gemini_pending != null
 ? queues.shared_gemini_pending
 : ((queues.shared_gemini && queues.shared_gemini.pending_count) || 0)
 );
 const totalPending = Number(queues.total_pending != null ? queues.total_pending : (vaultCount + sharedCount));
 const breakerRows = [
 { label: 'Ollama Generate', info: deps.ollama_generate || {} },
 { label: 'Ollama Embed', info: deps.ollama_embed || {} },
 { label: 'Gemini Embed', info: deps.gemini_embed || {} }
 ].map(function (item) {
 const st = String(item.info.status || 'unknown');
 const cd = Number(item.info.cooldown_remaining_s || 0);
 const cdText = cd > 0 ? ('Cooldown: ' + Math.ceil(cd) + 's') : 'Ready';
 const detail = item.info.detail || item.info.last_error || '';
 return (
 '<div class="flex items-center justify-between gap-2 text-xs font-mono py-1 border-b border-slate-800/80 last:border-b-0">' +
  '<div>' +
  '<span class="text-slate-200 font-semibold">' + escapeHtml(item.label) + '</span>' +
  (detail ? '<div class="text-[10px] text-slate-400">' + escapeHtml(detail) + '</div>' : '') +
  '</div>' +
  '<div class="text-right shrink-0">' +
  '<span class="' + _diagToneClass(st) + ' font-bold uppercase">' + escapeHtml(st) + '</span>' +
  '<div class="text-[10px] text-slate-400">' + escapeHtml(cdText) + '</div>' +
  '</div>' +
 '</div>'
 );
 }).join('');
 const n8n = deps.n8n || {};
 const colab = deps.colab || {};
 const depRows = [
 {
 label: 'server726 / n8n',
 status: n8n.status || 'unconfigured',
 meta: n8n.latency_ms != null ? (n8n.latency_ms + 'ms') : (n8n.detail || 'Not configured')
 },
 {
 label: 'Colab Runtime',
 status: colab.status || 'unconfigured',
 meta: (colab.gpu ? (colab.gpu + ' · ') : '') + (colab.latency_ms != null ? (colab.latency_ms + 'ms') : (colab.detail || 'Not configured'))
 }
 ].map(function (d) {
 return (
 '<div class="flex items-center justify-between gap-2 text-xs font-mono py-1 border-b border-slate-800/80 last:border-b-0">' +
  '<span class="text-slate-200 font-semibold">' + escapeHtml(d.label) + '</span>' +
  '<div class="text-right">' +
  '<span class="' + _diagToneClass(d.status) + ' font-bold uppercase">' + escapeHtml(d.status) + '</span>' +
  '<div class="text-[10px] text-slate-400">' + escapeHtml(d.meta) + '</div>' +
  '</div>' +
 '</div>'
 );
 }).join('');
 body.innerHTML =
 '<section class="fd-diag-card">' +
 '<div class="text-[11px] font-mono uppercase tracking-wider text-slate-400">Circuit Breakers</div>' +
 breakerRows +
 '</section>' +
 '<section class="fd-diag-card">' +
 '<div class="text-[11px] font-mono uppercase tracking-wider text-slate-400">External Dependencies</div>' +
 depRows +
 '</section>' +
 '<section class="fd-diag-card">' +
 '<div class="flex items-center justify-between gap-2">' +
  '<div class="text-[11px] font-mono uppercase tracking-wider text-slate-400">Pending Vector Queues</div>' +
  '<span class="text-xs font-mono ' + (totalPending > 0 ? 'fd-tone-degraded' : 'fd-tone-ok') + '">' + totalPending + ' staged</span>' +
 '</div>' +
 '<div class="text-xs font-mono text-slate-300 flex justify-between">' +
  '<span>vault_nomic_pending.json</span><span>' + vaultCount + '</span>' +
 '</div>' +
 '<div class="text-xs font-mono text-slate-300 flex justify-between">' +
  '<span>shared_gemini_pending.json</span><span>' + sharedCount + '</span>' +
 '</div>' +
 '<div class="flex items-center justify-between gap-2 pt-1">' +
  '<button id="fd-diag-replay-btn" type="button" class="fd-portfolio-page-btn">Replay Pending Queues</button>' +
  '<span id="fd-diag-replay-result" class="text-[10px] font-mono text-slate-400"></span>' +
 '</div>' +
 '</section>';
 const replayBtn = body.querySelector('#fd-diag-replay-btn');
 const replayResult = body.querySelector('#fd-diag-replay-result');
 if (replayBtn) {
 replayBtn.addEventListener('click', async function () {
 replayBtn.disabled = true;
 replayBtn.textContent = 'Replaying...';
 if (replayResult) replayResult.textContent = '';
 const res = await apiFetch('/api/diagnostics/replay-pending', {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify({})
 });
 replayBtn.disabled = false;
 replayBtn.textContent = 'Replay Pending Queues';
 if (!res.ok) {
  if (replayResult) replayResult.textContent = 'Error: ' + (res.error || ('HTTP ' + res.status));
  showToast('Replay failed: ' + (res.error || res.status), 'hold');
  return;
 }
 const d = res.data || {};
 const replayedTotal = Number((d.replayed_vault || 0) + (d.replayed_shared || 0));
 const blockedCount = Array.isArray(d.blocked_isolated_matters) ? d.blocked_isolated_matters.length : Number(d.blocked_isolated || 0);
 const remainingTotal = Number((d.remaining_vault || 0) + (d.remaining_shared || 0));
 const msg = 'Replayed ' + replayedTotal + ' · Blocked isolated ' + blockedCount + ' · Remaining ' + remainingTotal;
 if (replayResult) replayResult.textContent = msg;
 showToast('Pending queue replay complete (' + replayedTotal + ' replayed)', 'ok');
 const fresh = await refreshLiveHealthTelemetry(false);
 if (fresh && !backdrop.hidden) {
  renderDiagnosticsBody(backdrop, fresh);
 }
 });
 }
}
function isLifecycleSurfacePath() {
 const p = (window.location && window.location.pathname) || '';
 return (
 isMainFlightDeckPath() ||
 p.includes('stage_04_drive_catalog_architect') ||
 p.includes('stage_05_self_improvement_architect')
 );
}
function _isEmptyMatterState(state) {
 const s = state;
 return !s || !String(s.matter_id || '').trim() || Boolean(s.empty);
}
function computeMatterLifecycleState(state) {
 const s = state || {};
 if (_isEmptyMatterState(s)) return 'NONE';
 if (Boolean(s.archived)) return 'ARCHIVED';
 const g05 = String((s.gates && s.gates['05']) || '').toUpperCase();
 if (Boolean(s.frozenRelease) || g05 === 'SHIPPED_V1_1') return 'FROZEN';
 return 'ACTIVE';
}
window.computeMatterLifecycleState = computeMatterLifecycleState;
function _resolveTriageListForMatter(state) {
 const s = state || {};
 if (Array.isArray(s.triage)) return s.triage;
 const mid = s.matter_id || '';
 const cache = window.__fdLastRemoteTriageByMatter || {};
 if (mid && Array.isArray(cache[mid])) return cache[mid];
 if (typeof document !== 'undefined' && window.location && window.location.pathname.includes('stage_05_self_improvement_architect')) {
 const items = Array.from(document.querySelectorAll('.triage-item'));
 if (items.length) {
 return items.map(function (el) {
  const pill = el.querySelector(':scope > span:last-child');
  const pillText = pill ? String(pill.textContent || '').toUpperCase() : '';
  const resolved = pillText.includes('HARDENED') || pillText.includes('RESOLVED');
  return {
  id: el.dataset.triageId || '',
  priority: String(el.dataset.priority || 'P3').toUpperCase(),
  status: resolved ? 'RESOLVED' : 'OPEN'
  };
 });
 }
 }
 return [];
}
function computeCloseoutReadiness(state, options) {
 const s = state || {};
 const opts = options || {};
 const gates = s.gates || {};
 const revision = s.revision || 'v1.1';
 const g04 = String(gates['04'] || '').toUpperCase();
 const catalogCommitted =
 g04 === 'COMMITTED_V1_1' ||
 g04 === 'APPROVED' ||
 g04 === 'LOCKED' ||
 g04 === 'CLEARED' ||
 g04 === 'PASS';
 const isolated = Boolean(s.isolated);
 const boundaryLabel = isolated ? '[CLIENT-ISOLATED]' : 'INTERNAL';
 if (_isEmptyMatterState(s)) {
  const emptyItems = [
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
   boundaryLabel: boundaryLabel,
   isolated: isolated
  };
 }
 const upstreamKeys = ['00', '01', '03-m1', '02', '02c', '03-m2'];
 const heldOrUnapproved = upstreamKeys.filter(function (k) {
 const v = String(gates[k] || '').toUpperCase();
 return v === 'UNAPPROVED' || v.includes('HOLD') || v.includes('HELD') || v.includes('QUARANTINE');
 });
 const manifestHydrated = Boolean(s.matter_id) && heldOrUnapproved.length === 0;
 const triageList = _resolveTriageListForMatter(s);
 const p1Open = triageList.filter(function (t) {
 return String(t.priority || '').toUpperCase() === 'P1' &&
 String(t.status || '').toUpperCase() !== 'HARDENED' &&
 String(t.status || '').toUpperCase() !== 'RESOLVED';
 }).length;
 const p1Waived = Boolean(opts.waiveP1);
 const p1Ready = p1Open === 0 || p1Waived;
 const items = [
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
 const readyCount = items.filter(function (it) { return it.ready; }).length;
 return {
 items: items,
 readyCount: readyCount,
 totalCount: items.length,
 p1Open: p1Open,
 boundaryLabel: boundaryLabel,
 isolated: isolated
 };
}
window.computeCloseoutReadiness = computeCloseoutReadiness;
function mountLifecycleStatusBar() {
 if (!isLifecycleSurfacePath()) return;
 if (document.getElementById('fd-lifecycle-status-bar')) {
 refreshLifecycleStatusBar(loadState());
 return;
 }
 const anchor = document.getElementById('fd-pipeline-stepper') || document.querySelector('header');
 if (!anchor) return;
 const bar = document.createElement('section');
 bar.id = 'fd-lifecycle-status-bar';
 bar.className = 'fd-lifecycle-bar';
 bar.setAttribute('aria-label', 'Matter Lifecycle Status');
 const left = document.createElement('div');
 left.className = 'fd-lifecycle-group';
 const pill = document.createElement('span');
 pill.id = 'fd-lifecycle-pill';
 pill.className = 'fd-lifecycle-pill is-active';
 const pillDot = document.createElement('span');
 pillDot.className = 'fd-lifecycle-pill-dot';
 pillDot.setAttribute('aria-hidden', 'true');
 const pillText = document.createElement('span');
 pillText.id = 'fd-lifecycle-pill-text';
 pillText.textContent = 'LIFECYCLE: ACTIVE';
 pill.appendChild(pillDot);
 pill.appendChild(pillText);
 const midEl = document.createElement('span');
 midEl.id = 'fd-lifecycle-matter-id';
 midEl.className = 'fd-lifecycle-mid';
 const boundaryEl = document.createElement('span');
 boundaryEl.id = 'fd-lifecycle-boundary-pill';
 boundaryEl.className = 'fd-lifecycle-boundary is-isolated';
 left.appendChild(pill);
 left.appendChild(midEl);
 left.appendChild(boundaryEl);
 const right = document.createElement('div');
 right.className = 'fd-lifecycle-group';
 const readinessEl = document.createElement('span');
 readinessEl.id = 'fd-lifecycle-readiness';
 readinessEl.className = 'fd-lifecycle-readiness';
 const rDot = document.createElement('span');
 rDot.className = 'fd-lifecycle-readiness-dot';
 rDot.setAttribute('aria-hidden', 'true');
 const rText = document.createElement('span');
 rText.id = 'fd-lifecycle-readiness-text';
 readinessEl.appendChild(rDot);
 readinessEl.appendChild(rText);
 const closeoutBtn = document.createElement('button');
 closeoutBtn.type = 'button';
 closeoutBtn.id = 'fd-lifecycle-closeout-btn';
 closeoutBtn.className = 'fd-lifecycle-btn-primary';
 closeoutBtn.textContent = 'Closeout & Archive';
 closeoutBtn.addEventListener('click', function () {
 const cur = loadState();
 if (_isEmptyMatterState(cur)) {
  showToast('Select or create an active matter before opening closeout.', 'hold');
  return;
 }
 openMatterCloseoutModal({
 mode: 'closeout',
 matterId: cur.matter_id,
 stateSnapshot: cur,
 triggerEl: closeoutBtn
 });
 });
 const reopenBtn = document.createElement('button');
 reopenBtn.type = 'button';
 reopenBtn.id = 'fd-lifecycle-reopen-btn';
 reopenBtn.className = 'fd-lifecycle-btn-secondary';
 reopenBtn.textContent = 'Reopen Matter';
 reopenBtn.addEventListener('click', function () {
 const cur = loadState();
 if (_isEmptyMatterState(cur)) {
  showToast('Select or create an active matter before reopening.', 'hold');
  return;
 }
 openMatterCloseoutModal({
 mode: 'reopen',
 matterId: cur.matter_id,
 stateSnapshot: cur,
 triggerEl: reopenBtn
 });
 });
 right.appendChild(readinessEl);
 right.appendChild(closeoutBtn);
 right.appendChild(reopenBtn);
 bar.appendChild(left);
 bar.appendChild(right);
 const stepperRight = document.getElementById('fd-stepper-right');
 const cmdkTrigger = document.getElementById('fd-cmdk-trigger');
 const statusSection = document.getElementById('fd-header-status-section');
 const isMobileViewport = typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 767px)').matches;
 if (stepperRight) {
 bar.classList.add('fd-lifecycle-inline');
 if (isMobileViewport && statusSection) {
 statusSection.appendChild(bar);
 } else if (cmdkTrigger && cmdkTrigger.parentElement === stepperRight) {
 stepperRight.insertBefore(bar, cmdkTrigger);
 } else {
 stepperRight.appendChild(bar);
 }
 } else {
 anchor.insertAdjacentElement('afterend', bar);
 }
 refreshLifecycleStatusBar(loadState());
 const stepperNav = document.getElementById('fd-pipeline-stepper');
 if (stepperNav) {
 if (typeof stepperNav._syncStepperFade === 'function') stepperNav._syncStepperFade();
 if (typeof stepperNav._scrollActiveStepperPillIntoView === 'function') stepperNav._scrollActiveStepperPillIntoView({ instant: true });
 }
}
function refreshLifecycleStatusBar(state) {
 const bar = document.getElementById('fd-lifecycle-status-bar');
 if (!bar) return;
 const s = state || loadState();
 const pill = document.getElementById('fd-lifecycle-pill');
 const pillText = document.getElementById('fd-lifecycle-pill-text');
 const midEl = document.getElementById('fd-lifecycle-matter-id');
 const boundaryEl = document.getElementById('fd-lifecycle-boundary-pill');
 const readinessEl = document.getElementById('fd-lifecycle-readiness');
 const rText = document.getElementById('fd-lifecycle-readiness-text');
 const closeoutBtn = document.getElementById('fd-lifecycle-closeout-btn');
 const reopenBtn = document.getElementById('fd-lifecycle-reopen-btn');
 if (_isEmptyMatterState(s)) {
  bar.hidden = true;
  if (pill && pillText) {
   pill.className = 'fd-lifecycle-pill';
   pillText.textContent = 'LIFECYCLE: NONE';
  }
  if (midEl) midEl.textContent = 'NO ACTIVE MATTER';
  if (readinessEl && rText) {
   readinessEl.className = 'fd-lifecycle-readiness';
   rText.textContent = '';
  }
  if (closeoutBtn) closeoutBtn.hidden = true;
  if (reopenBtn) reopenBtn.hidden = true;
  const stepperNavEmpty = document.getElementById('fd-pipeline-stepper');
  if (stepperNavEmpty && typeof stepperNavEmpty._syncStepperFade === 'function') stepperNavEmpty._syncStepperFade();
  return;
 }
 bar.hidden = false;
 const lifecycle = computeMatterLifecycleState(s);
 const readiness = computeCloseoutReadiness(s);
 if (pill && pillText) {
 pill.className = 'fd-lifecycle-pill ' + (
 lifecycle === 'ARCHIVED' ? 'is-archived' : (lifecycle === 'FROZEN' ? 'is-frozen' : 'is-active')
 );
 pillText.textContent = 'LIFECYCLE: ' + lifecycle;
 }
 if (midEl) midEl.textContent = s.matter_id || 'NO ACTIVE MATTER';
 if (boundaryEl) {
 boundaryEl.textContent = readiness.boundaryLabel;
 boundaryEl.className = 'fd-lifecycle-boundary ' + (readiness.isolated ? 'is-isolated' : 'is-internal');
 }
 if (readinessEl && rText) {
 const allReady = readiness.readyCount === readiness.totalCount;
 readinessEl.className = 'fd-lifecycle-readiness' + (allReady ? ' is-all-ready' : '');
 rText.textContent = readiness.readyCount + '/' + readiness.totalCount + ' Checks Ready';
 }
 const isArchived = Boolean(s.archived);
 const isFrozenOrArchived = Boolean(s.frozenRelease) || isArchived || lifecycle === 'FROZEN';
 if (closeoutBtn) {
 closeoutBtn.hidden = isArchived;
 }
 if (reopenBtn) {
 reopenBtn.hidden = !isFrozenOrArchived;
 }
 const stepperNavActive = document.getElementById('fd-pipeline-stepper');
 if (stepperNavActive && typeof stepperNavActive._syncStepperFade === 'function') stepperNavActive._syncStepperFade();
}
window.__fdRefreshLifecycleBar = refreshLifecycleStatusBar;
function openMatterCloseoutModal(options) {
 const opts = options || {};
 const initialState = opts.stateSnapshot || loadState();
 const hasExplicitMid = Object.prototype.hasOwnProperty.call(opts, 'matterId');
 const targetMid = hasExplicitMid
  ? String(opts.matterId || '').trim()
  : (_isEmptyMatterState(initialState) ? '' : String(initialState.matter_id || activeMatterId() || '').trim());
 if (!targetMid || Boolean(initialState && initialState.empty)) {
  if (typeof showToast === 'function') {
   showToast('Select or create an active matter before opening closeout.', 'hold');
  }
  return;
 }
 let currentMode = opts.mode || (initialState.archived ? 'reopen' : 'closeout');
 let modalState = Object.assign({}, initialState, { matter_id: targetMid });
 let waiveP1 = false;
 let busy = false;
 let errorMsg = '';
 let fetchSeq = 0;
 let backdrop = document.getElementById('fd-closeout-modal-backdrop');
 if (!backdrop) {
 backdrop = document.createElement('div');
 backdrop.id = 'fd-closeout-modal-backdrop';
 backdrop.className = 'fd-closeout-backdrop fd-modal-backdrop';
 backdrop.hidden = true;
 backdrop.innerHTML =
 '<div id="fd-closeout-modal" class="fd-closeout-panel fd-modal-panel" hidden role="dialog" aria-modal="true" aria-labelledby="fd-closeout-modal-title">' +
  '<div class="fd-closeout-header">' +
  '<div class="fd-closeout-title-wrap">' +
   '<span class="fd-closeout-title-dot" aria-hidden="true"></span>' +
   '<h2 id="fd-closeout-modal-title" class="fd-closeout-title">Closeout &amp; Archive</h2>' +
  '</div>' +
  '<button id="fd-closeout-close-btn" type="button" class="fd-closeout-close" aria-label="Close modal">&times;</button>' +
  '</div>' +
  '<div id="fd-closeout-modal-body" class="fd-closeout-body"></div>' +
  '<div id="fd-closeout-modal-footer" class="fd-closeout-footer"></div>' +
 '</div>';
 document.body.appendChild(backdrop);
 const panelEl = backdrop.querySelector('#fd-closeout-modal');
 backdrop._fdDialog = createAccessibleDialog(panelEl, {
 labelledBy: 'fd-closeout-modal-title',
 initialFocus: '#fd-closeout-close-btn',
 canClose: function () {
  return typeof backdrop._canClose === 'function' ? backdrop._canClose() : true;
 },
 onClose: function () {
  backdrop.hidden = true;
 }
 });
 backdrop.addEventListener('click', function (ev) {
 if (ev.target === backdrop && typeof backdrop._close === 'function') {
  backdrop._close();
 }
 });
 const closeBtn = backdrop.querySelector('#fd-closeout-close-btn');
 if (closeBtn) {
 closeBtn.addEventListener('click', function () {
  if (typeof backdrop._close === 'function') backdrop._close();
 });
 }
 }
 const titleEl = backdrop.querySelector('#fd-closeout-modal-title');
 const bodyEl = backdrop.querySelector('#fd-closeout-modal-body');
 const footerEl = backdrop.querySelector('#fd-closeout-modal-footer');
 backdrop._canClose = function () { return !busy; };
 function closeModal() {
 backdrop._fdDialog.close({ restoreFocus: true });
 }
 backdrop._close = closeModal;
 function applyPersistedState(serverState, localPatch) {
 const isActive = targetMid === activeMatterId();
 const updated = serverState && serverState.matter_id
 ? Object.assign({}, modalState, serverState, localPatch || {})
 : Object.assign({}, modalState, localPatch || {});
 if (isActive) {
 const localSyncPatch = Object.assign({}, localPatch || {});
 if (updated.gates && typeof updated.gates === 'object') {
  localSyncPatch.gates = updated.gates;
 }
 if (typeof updated.archived === 'boolean') {
  localSyncPatch.archived = updated.archived;
 }
 if (typeof updated.frozenRelease === 'boolean') {
  localSyncPatch.frozenRelease = updated.frozenRelease;
 }
 if (updated.updated_at) {
  localSyncPatch.updated_at = updated.updated_at;
 }
 const merged = saveLocalOnly(localSyncPatch);
 if (typeof recordMatterSyncedAt === 'function') {
  recordMatterSyncedAt(targetMid, updated.updated_at || new Date().toISOString());
 }
 refreshStepperVisuals(merged);
 refreshRailGateBadges(merged);
 refreshLifecycleStatusBar(merged);
 if (typeof _syncStage05FreezeVisuals === 'function') _syncStage05FreezeVisuals(merged);
 if (typeof window.__fdSyncInspectorMeta === 'function') {
  window.__fdSyncInspectorMeta(merged);
 }
 if (typeof window.__fdHydrateRailInspector === 'function') {
  window.__fdHydrateRailInspector(merged.selectedStage || '03-m1', merged, { forceRefresh: true });
 }
 }
 if (typeof window.__fdRefreshLaunchpadMatters === 'function') {
 window.__fdRefreshLaunchpadMatters();
 }
 if (typeof opts.onSuccess === 'function') {
 opts.onSuccess(updated);
 }
 return updated;
 }
 function postStateUpdate(payload, successToast, tone) {
 if (!targetMid || busy) return;
 busy = true;
 errorMsg = '';
 renderModal();
 const reqBody = Object.assign({ matter_id: targetMid }, payload);
 apiFetch('/api/state', {
 method: 'POST',
 headers: { 'Content-Type': 'application/json' },
 body: JSON.stringify(reqBody)
 })
 .then(function (res) {
  busy = false;
  if (!res || !res.ok) {
  errorMsg = 'Lifecycle update failed: ' + ((res && (res.errorMessage || (res.data && (res.data.message || res.data.error)))) || ('HTTP ' + (res ? res.status : 0)));
  showToast(errorMsg, 'error');
  renderModal();
  return;
  }
  const serverState = (res.data && res.data.state) ? res.data.state : res.data;
  applyPersistedState(serverState, payload);
  showToast(successToast, tone || 'ok');
  closeModal();
 })
 .catch(function (err) {
  busy = false;
  errorMsg = 'Lifecycle update error: ' + (err && err.message ? err.message : 'network error');
  showToast(errorMsg, 'error');
  renderModal();
 });
 }
 function postFailHard(reason) {
 if (!targetMid || busy) return;
 busy = true;
 errorMsg = '';
 renderModal();
 apiFetch('/api/matter/fail_hard', {
 method: 'POST',
 headers: { 'Content-Type': 'application/json' },
 body: JSON.stringify({ matter_id: targetMid, reason: reason })
 })
 .then(function (res) {
  busy = false;
  if (!res || !res.ok || !res.data || res.data.status !== 'failed_hard') {
  errorMsg = 'Fail Hard failed: ' + ((res && (res.errorMessage || (res.data && (res.data.message || res.data.error)))) || ('HTTP ' + (res ? res.status : 0)));
  showToast(errorMsg, 'error');
  renderModal();
  return;
  }
  applyPersistedState(res.data.state || {}, {
  selectedStage: '05',
  frozenRelease: true
  });
  showToast('Matter ' + targetMid + ' marked FAILED_HARD · post-mortem logged in Stage 05', 'hold');
  closeModal();
 })
 .catch(function (err) {
  busy = false;
  errorMsg = 'Fail Hard error: ' + (err && err.message ? err.message : 'network error');
  showToast(errorMsg, 'error');
  renderModal();
 });
 }
 function renderModal() {
 const lifecycle = computeMatterLifecycleState(modalState);
 const readiness = computeCloseoutReadiness(modalState, { waiveP1: waiveP1 });
 if (titleEl) {
 titleEl.textContent = (currentMode === 'reopen' ? 'Reopen Matter — ' : 'Closeout & Archive — ') + targetMid;
 }
 bodyEl.textContent = '';
 footerEl.textContent = '';
 if (errorMsg) {
 const errBanner = document.createElement('div');
 errBanner.id = 'fd-closeout-error';
 errBanner.setAttribute('role', 'alert');
 errBanner.className = 'fd-closeout-row is-warn font-mono text-xs';
 errBanner.textContent = errorMsg;
 bodyEl.appendChild(errBanner);
 }
 const cancelBtn = document.createElement('button');
 cancelBtn.type = 'button';
 cancelBtn.id = 'fd-closeout-cancel-btn';
 cancelBtn.className = 'fd-closeout-btn-cancel';
 cancelBtn.textContent = 'Cancel';
 cancelBtn.disabled = busy;
 cancelBtn.addEventListener('click', closeModal);
 if (currentMode === 'reopen') {
 const summaryLabel = document.createElement('div');
 summaryLabel.className = 'fd-closeout-section-label';
 summaryLabel.textContent = 'Matter Lifecycle Restoration';
 bodyEl.appendChild(summaryLabel);
 const summaryRow = document.createElement('div');
 summaryRow.className = 'fd-closeout-row';
 const leftInfo = document.createElement('div');
 leftInfo.className = 'fd-closeout-row-left';
 const statusBadge = document.createElement('span');
 statusBadge.className = 'fd-lifecycle-pill ' + (lifecycle === 'ARCHIVED' ? 'is-archived' : 'is-frozen');
 statusBadge.textContent = lifecycle;
 const desc = document.createElement('span');
 desc.className = 'fd-closeout-row-label';
 desc.textContent = _fdEnt(modalState.entity) + ' · ' + readiness.boundaryLabel;
 leftInfo.appendChild(statusBadge);
 leftInfo.appendChild(desc);
 summaryRow.appendChild(leftInfo);
 bodyEl.appendChild(summaryRow);
 const note = document.createElement('p');
 note.className = 'text-xs text-on-surface-variant m-0';
 note.textContent = 'Reopening clears archived status (archived: false) and returns this matter to the active portfolio.';
 bodyEl.appendChild(note);
 const unfreezeRow = document.createElement('label');
 unfreezeRow.className = 'fd-closeout-row cursor-pointer';
 const unfreezeLeft = document.createElement('span');
 unfreezeLeft.className = 'fd-closeout-row-left';
 const unfreezeInput = document.createElement('input');
 unfreezeInput.type = 'checkbox';
 unfreezeInput.id = 'fd-closeout-unfreeze-checkbox';
 unfreezeInput.checked = Boolean(modalState.frozenRelease);
 const unfreezeText = document.createElement('span');
 unfreezeText.className = 'fd-closeout-row-label';
 unfreezeText.textContent = 'Also unfreeze release (set frozenRelease: false)';
 unfreezeLeft.appendChild(unfreezeInput);
 unfreezeLeft.appendChild(unfreezeText);
 unfreezeRow.appendChild(unfreezeLeft);
 bodyEl.appendChild(unfreezeRow);
 const actionsWrap = document.createElement('div');
 actionsWrap.className = 'fd-closeout-footer-actions';
 const reopenConfirmBtn = document.createElement('button');
 reopenConfirmBtn.type = 'button';
 reopenConfirmBtn.id = 'fd-closeout-reopen-confirm-btn';
 reopenConfirmBtn.className = 'fd-lifecycle-btn-primary';
 reopenConfirmBtn.textContent = busy ? 'Reopening…' : 'Reopen Matter';
 reopenConfirmBtn.disabled = busy;
 reopenConfirmBtn.addEventListener('click', function () {
  const shouldUnfreeze = Boolean(unfreezeInput.checked);
  const patch = { archived: false };
  if (shouldUnfreeze) {
  patch.frozenRelease = false;
  }
  patch.event = shouldUnfreeze
  ? 'Matter reopened and release unfrozen'
  : 'Matter restored from archive';
  postStateUpdate(
  patch,
  shouldUnfreeze ? ('Matter ' + targetMid + ' reopened & unfrozen') : ('Matter ' + targetMid + ' restored to active portfolio'),
  'ok'
  );
 });
 actionsWrap.appendChild(reopenConfirmBtn);
 footerEl.appendChild(cancelBtn);
 footerEl.appendChild(actionsWrap);
 return;
 }
 const sectionLabel = document.createElement('div');
 sectionLabel.className = 'fd-closeout-section-label';
 sectionLabel.textContent = 'Pre-Closeout Deliverable Readiness Checklist';
 bodyEl.appendChild(sectionLabel);
 const list = document.createElement('div');
 list.className = 'fd-closeout-checklist';
 list.id = 'fd-closeout-checklist';
 readiness.items.forEach(function (item) {
 const row = document.createElement('div');
 row.className = 'fd-closeout-row' + (item.ready ? '' : ' is-warn');
 row.dataset.checkKey = item.key;
 const leftWrap = document.createElement('div');
 leftWrap.className = 'fd-closeout-row-left';
 const icon = document.createElement('span');
 icon.className = 'fd-closeout-icon ' + (item.ready ? 'is-ready' : 'is-warn');
 icon.setAttribute('aria-hidden', 'true');
 icon.textContent = item.ready ? '✓' : '!';
 const labelSpan = document.createElement('span');
 labelSpan.className = 'fd-closeout-row-label';
 labelSpan.textContent = item.label;
 leftWrap.appendChild(icon);
 leftWrap.appendChild(labelSpan);
 row.appendChild(leftWrap);
 if (item.key === 'p1' && item.p1Open > 0) {
  const waiveLabel = document.createElement('label');
  waiveLabel.className = 'fd-closeout-waive-label';
  const cb = document.createElement('input');
  cb.type = 'checkbox';
  cb.id = 'fd-closeout-waive-p1';
  cb.checked = waiveP1;
  cb.addEventListener('change', function () {
  waiveP1 = cb.checked;
  renderModal();
  });
  const cbTxt = document.createElement('span');
  cbTxt.textContent = 'Waive P1';
  waiveLabel.appendChild(cb);
  waiveLabel.appendChild(cbTxt);
  row.appendChild(waiveLabel);
 } else {
  const statusSpan = document.createElement('span');
  statusSpan.className = 'fd-closeout-row-status' + (item.ready ? '' : ' is-warn');
  statusSpan.textContent = item.statusText;
  row.appendChild(statusSpan);
 }
 list.appendChild(row);
 });
 bodyEl.appendChild(list);
 const dangerDetails = document.createElement('details');
 dangerDetails.id = 'fd-closeout-fail-hard-details';
 dangerDetails.className = 'fd-closeout-danger-details';
 const dangerSummary = document.createElement('summary');
 dangerSummary.className = 'fd-closeout-danger-summary';
 dangerSummary.textContent = 'Hard-Stop / Fail Hard (Abort Matter)';
 dangerDetails.appendChild(dangerSummary);
 const dangerBody = document.createElement('div');
 dangerBody.className = 'fd-closeout-danger-body';
 const dangerHint = document.createElement('p');
 dangerHint.className = 'text-xs text-on-surface-variant m-0';
 dangerHint.textContent = 'Use only to abort a compromised or canceled matter. Logs a FAILED_HARD post-mortem to Stage 05.';
 dangerBody.appendChild(dangerHint);
 const reasonInput = document.createElement('textarea');
 reasonInput.id = 'fd-closeout-fail-reason';
 reasonInput.rows = 2;
 reasonInput.placeholder = 'Enter mandatory failure reason for FAILED_HARD post-mortem…';
 reasonInput.setAttribute('aria-label', 'Failure reason');
 reasonInput.className = 'w-full px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface';
 dangerBody.appendChild(reasonInput);
 const confirmWrap = document.createElement('label');
 confirmWrap.className = 'flex items-center gap-xs text-xs text-on-surface cursor-pointer';
 const confirmCb = document.createElement('input');
 confirmCb.type = 'checkbox';
 confirmCb.id = 'fd-closeout-fail-confirm';
 const confirmTxt = document.createElement('span');
 confirmTxt.textContent = 'Confirm permanent hard-stop for ' + targetMid;
 confirmWrap.appendChild(confirmCb);
 confirmWrap.appendChild(confirmTxt);
 dangerBody.appendChild(confirmWrap);
 const failBtn = document.createElement('button');
 failBtn.type = 'button';
 failBtn.id = 'fd-closeout-fail-hard-btn';
 failBtn.className = 'fd-closeout-btn-danger';
 failBtn.textContent = busy ? 'Logging Fail Hard…' : 'Fail Hard';
 failBtn.disabled = true;
 function syncFailHardBtn() {
 failBtn.disabled = busy || !confirmCb.checked || !reasonInput.value.trim();
 }
 reasonInput.addEventListener('input', syncFailHardBtn);
 confirmCb.addEventListener('change', syncFailHardBtn);
 failBtn.addEventListener('click', function () {
 const reason = reasonInput.value.trim();
 if (!reason || !confirmCb.checked) return;
 postFailHard(reason);
 });
 dangerBody.appendChild(failBtn);
 dangerDetails.appendChild(dangerBody);
 bodyEl.appendChild(dangerDetails);
 const actionsWrap = document.createElement('div');
 actionsWrap.className = 'fd-closeout-footer-actions';
 const freezeBtn = document.createElement('button');
 freezeBtn.type = 'button';
 freezeBtn.id = 'fd-closeout-freeze-btn';
 freezeBtn.className = 'fd-lifecycle-btn-secondary';
 freezeBtn.textContent = busy ? 'Saving…' : 'Freeze Release Only';
 freezeBtn.disabled = busy;
 freezeBtn.addEventListener('click', function () {
 postStateUpdate(
  {
  frozenRelease: true,
  gates: { '05': 'SHIPPED_V1_1' },
  event: waiveP1 ? 'Release v1.1 frozen via Closeout Modal (P1 waived)' : 'Release v1.1 frozen via Closeout Modal'
  },
  'Release v1.1 frozen for ' + targetMid,
  'ok'
 );
 });
 const archiveBtn = document.createElement('button');
 archiveBtn.type = 'button';
 archiveBtn.id = 'fd-closeout-archive-btn';
 archiveBtn.className = 'fd-lifecycle-btn-primary';
 archiveBtn.textContent = busy ? 'Archiving…' : 'Freeze & Archive Matter';
 archiveBtn.disabled = busy;
 archiveBtn.addEventListener('click', function () {
 postStateUpdate(
  {
  frozenRelease: true,
  archived: true,
  gates: { '05': 'SHIPPED_V1_1' },
  event: waiveP1 ? 'Matter frozen & archived via Closeout Modal (P1 waived)' : 'Matter frozen & archived via Closeout Modal'
  },
  'Matter ' + targetMid + ' frozen & archived',
  'ok'
 );
 });
 actionsWrap.appendChild(freezeBtn);
 actionsWrap.appendChild(archiveBtn);
 footerEl.appendChild(cancelBtn);
 footerEl.appendChild(actionsWrap);
 }
 renderModal();
 backdrop.hidden = false;
 backdrop._fdDialog.open(opts.triggerEl || document.activeElement);
 if (!targetMid) return;
 const seq = ++fetchSeq;
 apiFetch('/api/state?matter_id=' + encodeURIComponent(targetMid))
 .then(function (res) { return res && res.ok ? res.data : null; })
 .then(function (remote) {
 if (seq !== fetchSeq || backdrop.hidden || !remote || remote.matter_id !== targetMid) return;
 if (Array.isArray(remote.triage)) {
  window.__fdLastRemoteTriageByMatter = window.__fdLastRemoteTriageByMatter || {};
  window.__fdLastRemoteTriageByMatter[targetMid] = remote.triage;
 }
 modalState = Object.assign({}, modalState, remote);
 renderModal();
 })
 .catch(function (err) {
 console.warn('[flightdeck] closeout modal hydration failed:', err);
 });
}
window.openMatterCloseoutModal = openMatterCloseoutModal;
const _INTERNAL_BILLING_ENTITIES = {
 spatialops: true,
 'spatialops, llc': true,
 'spatialops llc': true,
 slcreations: true,
 'slcreations, llc': true,
 'slcreations llc': true,
 'defiant fungi': true,
 defiant_fungi: true,
 defiantfungi: true
};
let _billingDunningCacheKey = '';
let _billingDunningInFlightKey = '';
let _billingDunningFetchSeq = 0;
function isInternalBillingEntity(entity) {
 if (entity == null) return true;
 const normalized = String(entity).trim().toLowerCase();
 if (!normalized) return true;
 if (_INTERNAL_BILLING_ENTITIES[normalized]) return true;
 const compact = normalized.replace(/[^a-z0-9]+/g, '');
 return compact === 'spatialops' || compact === 'spatialopsllc' ||
 compact === 'slcreations' || compact === 'slcreationsllc' ||
 compact === 'defiantfungi';
}
window.isInternalBillingEntity = isInternalBillingEntity;
function _formatGraceDeadlineUtc(rawIso) {
 if (!rawIso) return 'expiry';
 const str = String(rawIso).trim();
 if (!str) return 'expiry';
 const m = str.match(/^(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})(?::\d{2})?(?:\.\d+)?(?:Z|\+00:00)$/i);
 if (m) return m[1] + ' ' + m[2] + ' UTC';
 const parsed = Date.parse(str);
 if (!isNaN(parsed)) {
 const d = new Date(parsed);
 const pad = function (n) { return n < 10 ? '0' + n : String(n); };
 return d.getUTCFullYear() + '-' + pad(d.getUTCMonth() + 1) + '-' + pad(d.getUTCDate()) +
 ' ' + pad(d.getUTCHours()) + ':' + pad(d.getUTCMinutes()) + ' UTC';
 }
 return str;
}
function _openStripePortalViaApi(triggerBtn, onError) {
 const origText = triggerBtn ? triggerBtn.textContent : '';
 if (triggerBtn) {
 triggerBtn.disabled = true;
 triggerBtn.textContent = 'Opening Portal…';
 }
 const returnUrl = (window.location && window.location.href) || '/';
 return apiFetch('/api/billing/portal', {
 method: 'POST',
 headers: { 'Content-Type': 'application/json' },
 body: JSON.stringify({ return_url: returnUrl }),
 skipBillingModal: true,
 skipOfflineQueue: true
 }).then(function (res) {
 const url = res && res.ok && res.data && res.data.url ? String(res.data.url) : '';
 if (url && /^https?:\/\//i.test(url)) {
 window.location.href = url;
 return res;
 }
 const msg = (res && res.data && (res.data.message || res.data.error)) ||
 (res && res.errorMessage) ||
 'Unable to open Stripe Billing Portal. View Plans on Launchpad to activate or manage billing.';
 if (triggerBtn) {
 triggerBtn.disabled = false;
 triggerBtn.textContent = origText;
 }
 if (typeof onError === 'function') {
 onError(msg);
 } else if (typeof showToast === 'function') {
 showToast(msg, 'error', { force: true });
 }
 return res;
 }).catch(function (err) {
 console.warn('[flightdeck] billing portal request failed:', err);
 if (triggerBtn) {
 triggerBtn.disabled = false;
 triggerBtn.textContent = origText;
 }
 const msg = 'Network error while opening Stripe Billing Portal.';
 if (typeof onError === 'function') {
 onError(msg);
 } else if (typeof showToast === 'function') {
 showToast(msg, 'error', { force: true });
 }
 return null;
 });
}
function _hideBillingDunningStrip() {
 const existing = document.getElementById('fd-billing-dunning-strip');
 if (existing) {
 existing.hidden = true;
 }
}
function _renderBillingDunningStrip(statusData) {
 const ent = statusData && statusData.entitlement ? statusData.entitlement : null;
 if (!ent || !ent.in_grace_period) {
 _hideBillingDunningStrip();
 return;
 }
 const stepper = document.getElementById('fd-pipeline-stepper');
 if (!stepper) return;
 let strip = document.getElementById('fd-billing-dunning-strip');
 if (!strip) {
 strip = document.createElement('div');
 strip.id = 'fd-billing-dunning-strip';
 strip.className = 'fd-dunning-strip';
 strip.setAttribute('role', 'status');
 strip.setAttribute('aria-live', 'polite');
 const left = document.createElement('div');
 left.className = 'fd-dunning-left';
 left.innerHTML =
 '<svg class="fd-dunning-icon" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
  '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>' +
  '<line x1="12" y1="9" x2="12" y2="13"/>' +
  '<line x1="12" y1="17" x2="12.01" y2="17"/>' +
 '</svg>';
 const msgEl = document.createElement('p');
 msgEl.id = 'fd-dunning-message';
 msgEl.className = 'fd-dunning-text';
 left.appendChild(msgEl);
 const portalBtn = document.createElement('button');
 portalBtn.type = 'button';
 portalBtn.id = 'fd-dunning-portal-btn';
 portalBtn.className = 'fd-dunning-btn';
 portalBtn.textContent = 'Update Payment Method';
 portalBtn.addEventListener('click', function () {
 _openStripePortalViaApi(portalBtn, function (errMsg) {
  if (typeof showToast === 'function') {
  showToast(errMsg, 'error', { force: true });
  }
 });
 });
 strip.appendChild(left);
 strip.appendChild(portalBtn);
 stepper.insertAdjacentElement('afterend', strip);
 }
 const msgEl = strip.querySelector('#fd-dunning-message');
 if (msgEl) {
 const deadlineText = _formatGraceDeadlineUtc(ent.grace_until || (statusData.subscription && statusData.subscription.grace_until));
 const graceHours = Number(statusData.offline_grace_hours) || 72;
 msgEl.textContent = '';
 const prefix = document.createTextNode('Payment past due — ' + graceHours + '-hour grace window active until ');
 const deadlineSpan = document.createElement('span');
 deadlineSpan.id = 'fd-dunning-deadline';
 deadlineSpan.className = 'fd-dunning-deadline tabular-nums';
 deadlineSpan.textContent = deadlineText;
 msgEl.appendChild(prefix);
 msgEl.appendChild(deadlineSpan);
 }
 strip.hidden = false;
}
function refreshBillingDunningStrip(state, options) {
 if (isMainFlightDeckPath()) return Promise.resolve(null);
 const stepper = document.getElementById('fd-pipeline-stepper');
 if (!stepper) return Promise.resolve(null);
 const cur = state && typeof state === 'object' ? state : (typeof loadState === 'function' ? loadState() : {});
 const entity = cur && cur.entity ? String(cur.entity).trim() : '';
 if (isInternalBillingEntity(entity)) {
 _hideBillingDunningStrip();
 return Promise.resolve(null);
 }
 const tid = typeof getRequestTenantId === 'function'
 ? getRequestTenantId()
 : (typeof getActiveTenantId === 'function' ? getActiveTenantId() : 'default');
 const cacheKey = tid + '::' + entity.toLowerCase();
 const force = Boolean(options && options.force);
 if (!force && window.__fdBillingStatusCache && _billingDunningCacheKey === cacheKey) {
 _renderBillingDunningStrip(window.__fdBillingStatusCache);
 return Promise.resolve(window.__fdBillingStatusCache);
 }
 if (!force && _billingDunningInFlightKey === cacheKey) {
 return Promise.resolve(null);
 }
 _billingDunningInFlightKey = cacheKey;
 const seq = ++_billingDunningFetchSeq;
 return apiFetch('/api/billing/status?entity=' + encodeURIComponent(entity), {
 skipBillingModal: true
 }).then(function (res) {
 if (_billingDunningInFlightKey === cacheKey) {
 _billingDunningInFlightKey = '';
 }
 if (seq !== _billingDunningFetchSeq) return null;
 if (res && res.ok && res.data && res.data.ok) {
 window.__fdBillingStatusCache = res.data;
 _billingDunningCacheKey = cacheKey;
 _renderBillingDunningStrip(res.data);
 return res.data;
 }
 _hideBillingDunningStrip();
 return null;
 }).catch(function (err) {
 if (_billingDunningInFlightKey === cacheKey) {
 _billingDunningInFlightKey = '';
 }
 console.warn('[flightdeck] billing status check failed:', err);
 return null;
 });
}
window.refreshBillingDunningStrip = refreshBillingDunningStrip;
function _resolvePaywallCopy(status, data) {
 const code = Number(status) || 402;
 const errKey = String((data && (data.error || data.reason)) || '').toLowerCase();
 let eyebrow = 'HTTP ' + code + ' // BILLING REQUIRED';
 let title = 'Billing Action Required';
 let fallbackMsg = 'Your FieldIT workspace requires an active subscription or updated payment method to continue.';
 if (errKey === 'monthly_compile_quota_exceeded') {
 eyebrow = 'HTTP 402 // QUOTA EXCEEDED';
 title = 'Monthly Compile Quota Reached';
 fallbackMsg = 'Your workspace has reached its monthly compile quota. Upgrade your plan in Stripe Billing Portal to continue.';
 } else if (errKey === 'monthly_matter_quota_exceeded') {
 eyebrow = 'HTTP 402 // QUOTA EXCEEDED';
 title = 'Monthly Matter Quota Reached';
 fallbackMsg = 'Your workspace has reached its monthly matter quota. Upgrade your plan in Stripe Billing Portal to continue.';
 } else if (errKey === 'payment_past_due') {
 eyebrow = 'HTTP 402 // PAYMENT PAST DUE';
 title = 'Subscription Payment Past Due';
 fallbackMsg = 'Subscription payment is past due and the grace period has expired. Update your payment method in Stripe Billing Portal.';
 } else if (errKey === 'subscription_expired') {
 eyebrow = 'HTTP 402 // SUBSCRIPTION EXPIRED';
 title = 'Subscription Grace Window Expired';
 fallbackMsg = 'Your cached subscription period and offline grace window have expired. Update billing to resume mutations.';
 } else if (errKey === 'subscription_required' || errKey === 'subscription_inactive' || errKey === 'plan_not_found') {
 eyebrow = 'HTTP 402 // SUBSCRIPTION REQUIRED';
 title = 'FieldIT Subscription Required';
 fallbackMsg = 'An active FieldIT subscription is required before creating or mutating matters.';
 } else if (errKey === 'seat_limit_exceeded' || code === 403) {
 eyebrow = 'HTTP 403 // SEAT LIMIT EXCEEDED';
 title = 'Plan Seat Limit Exceeded';
 fallbackMsg = 'Active workspace seats exceed your current plan seat limit. Upgrade your plan in Stripe Billing Portal.';
 }
 const message = (data && typeof data.message === 'string' && data.message.trim())
 ? data.message.trim()
 : fallbackMsg;
 let planName = (data && (data.plan_name || data.plan_display_name)) || '';
 if (!planName && window.__fdBillingStatusCache && window.__fdBillingStatusCache.plan) {
 planName = window.__fdBillingStatusCache.plan.name || window.__fdBillingStatusCache.plan.display_name || '';
 }
 if (!planName && message) {
 const planMatch = message.match(/\bon\s+(FieldIT(?:\s+[A-Za-z0-9_-]+)?)/i);
 if (planMatch) planName = planMatch[1].trim();
 }
 let metricLabel = '';
 let metricValue = '';
 if (data && data.compiles_used != null && data.monthly_compile_quota != null) {
 metricLabel = 'Compiles:';
 metricValue = data.compiles_used + ' / ' + data.monthly_compile_quota;
 } else if (data && data.matters_used != null && data.monthly_matter_quota != null) {
 metricLabel = 'Matters:';
 metricValue = data.matters_used + ' / ' + data.monthly_matter_quota;
 } else if (data && data.active_seats != null && data.seat_limit != null) {
 metricLabel = 'Seats:';
 metricValue = data.active_seats + ' / ' + data.seat_limit;
 } else if (data && data.status) {
 metricLabel = 'Status:';
 metricValue = String(data.status).replace(/_/g, ' ').toUpperCase();
 }
 return {
 eyebrow: eyebrow,
 title: title,
 message: message,
 planName: planName || 'FieldIT',
 metricLabel: metricLabel,
 metricValue: metricValue
 };
}
function closeBillingRecoveryModal() {
 const backdrop = document.getElementById('fd-billing-recovery-backdrop');
 if (!backdrop || backdrop.hidden) return;
 backdrop.hidden = true;
 if (backdrop._returnFocus && typeof backdrop._returnFocus.focus === 'function') {
 try {
 backdrop._returnFocus.focus();
 } catch (err) {
 console.warn('[flightdeck] unable to restore billing modal focus:', err);
 }
 }
}
window.closeBillingRecoveryModal = closeBillingRecoveryModal;
function openBillingRecoveryModal(resOrPayload, opts) {
 if (typeof document === 'undefined' || !document || !document.body) return null;
 const isResWrapper = Boolean(resOrPayload && typeof resOrPayload === 'object' && ('status' in resOrPayload || 'data' in resOrPayload));
 const status = isResWrapper ? (resOrPayload.status || 402) : 402;
 const data = isResWrapper ? (resOrPayload.data || {}) : (resOrPayload || {});
 const copy = _resolvePaywallCopy(status, data);
 let backdrop = document.getElementById('fd-billing-recovery-backdrop');
 if (!backdrop) {
 backdrop = document.createElement('div');
 backdrop.id = 'fd-billing-recovery-backdrop';
 backdrop.className = 'fd-billing-recovery-backdrop fd-modal-backdrop';
 backdrop.hidden = true;
 const modal = document.createElement('div');
 modal.id = 'fd-billing-recovery-modal';
 modal.className = 'fd-billing-recovery-modal fd-modal-panel';
 modal.setAttribute('role', 'dialog');
 modal.setAttribute('aria-modal', 'true');
 modal.setAttribute('aria-labelledby', 'fd-billing-recovery-title');
 const header = document.createElement('div');
 header.className = 'fd-billing-recovery-header';
 const iconWrap = document.createElement('div');
 iconWrap.className = 'fd-billing-recovery-icon';
 iconWrap.setAttribute('aria-hidden', 'true');
 iconWrap.innerHTML =
 '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
  '<circle cx="12" cy="12" r="10"/>' +
  '<line x1="12" y1="8" x2="12" y2="12"/>' +
  '<line x1="12" y1="16" x2="12.01" y2="16"/>' +
 '</svg>';
 const titleWrap = document.createElement('div');
 titleWrap.className = 'fd-billing-recovery-title-wrap';
 const eyebrowEl = document.createElement('span');
 eyebrowEl.id = 'fd-billing-recovery-eyebrow';
 eyebrowEl.className = 'fd-billing-recovery-eyebrow';
 const titleEl = document.createElement('h2');
 titleEl.id = 'fd-billing-recovery-title';
 titleEl.className = 'fd-billing-recovery-title';
 titleWrap.appendChild(eyebrowEl);
 titleWrap.appendChild(titleEl);
 header.appendChild(iconWrap);
 header.appendChild(titleWrap);
 const body = document.createElement('div');
 body.className = 'fd-billing-recovery-body';
 const msgEl = document.createElement('p');
 msgEl.id = 'fd-billing-recovery-message';
 msgEl.className = 'fd-billing-recovery-message';
 body.appendChild(msgEl);
 const summary = document.createElement('div');
 summary.id = 'fd-billing-recovery-summary';
 summary.className = 'fd-billing-recovery-summary';
 const planPair = document.createElement('div');
 planPair.className = 'fd-billing-recovery-pair';
 const planLbl = document.createElement('span');
 planLbl.className = 'fd-billing-recovery-k';
 planLbl.textContent = 'Plan:';
 const planVal = document.createElement('span');
 planVal.id = 'fd-billing-recovery-plan';
 planVal.className = 'fd-billing-recovery-v';
 planPair.appendChild(planLbl);
 planPair.appendChild(planVal);
 const divider = document.createElement('span');
 divider.id = 'fd-billing-recovery-divider';
 divider.className = 'fd-billing-recovery-divider';
 divider.setAttribute('aria-hidden', 'true');
 const metricPair = document.createElement('div');
 metricPair.id = 'fd-billing-recovery-metric-pair';
 metricPair.className = 'fd-billing-recovery-pair';
 const metricLbl = document.createElement('span');
 metricLbl.id = 'fd-billing-recovery-metric-label';
 metricLbl.className = 'fd-billing-recovery-k';
 const metricVal = document.createElement('span');
 metricVal.id = 'fd-billing-recovery-metric-value';
 metricVal.className = 'fd-billing-recovery-v is-alert tabular-nums';
 metricPair.appendChild(metricLbl);
 metricPair.appendChild(metricVal);
 summary.appendChild(planPair);
 summary.appendChild(divider);
 summary.appendChild(metricPair);
 body.appendChild(summary);
 const feedbackEl = document.createElement('div');
 feedbackEl.id = 'fd-billing-recovery-feedback';
 feedbackEl.className = 'fd-billing-recovery-feedback';
 feedbackEl.setAttribute('role', 'alert');
 feedbackEl.hidden = true;
 body.appendChild(feedbackEl);
 const footer = document.createElement('div');
 footer.className = 'fd-billing-recovery-footer';
 const dismissBtn = document.createElement('button');
 dismissBtn.type = 'button';
 dismissBtn.id = 'fd-billing-recovery-dismiss';
 dismissBtn.className = 'fd-billing-recovery-btn-ghost';
 dismissBtn.textContent = 'Dismiss';
 dismissBtn.addEventListener('click', function () {
 closeBillingRecoveryModal();
 });
 const plansLink = document.createElement('a');
 plansLink.id = 'fd-billing-recovery-plans';
 plansLink.className = 'fd-billing-recovery-btn-secondary';
 plansLink.href = '/?billing=open';
 plansLink.textContent = 'View Plans on Launchpad';
 const portalBtn = document.createElement('button');
 portalBtn.type = 'button';
 portalBtn.id = 'fd-billing-recovery-portal';
 portalBtn.className = 'fd-billing-recovery-btn-primary';
 portalBtn.textContent = 'Open Billing Portal';
 portalBtn.addEventListener('click', function () {
 const fb = backdrop.querySelector('#fd-billing-recovery-feedback');
 if (fb) {
  fb.hidden = true;
  fb.textContent = '';
 }
 _openStripePortalViaApi(portalBtn, function (errMsg) {
  if (fb) {
  fb.hidden = false;
  fb.textContent = errMsg;
  }
 });
 });
 footer.appendChild(dismissBtn);
 footer.appendChild(plansLink);
 footer.appendChild(portalBtn);
 modal.appendChild(header);
 modal.appendChild(body);
 modal.appendChild(footer);
 backdrop.appendChild(modal);
 document.body.appendChild(backdrop);
 backdrop.addEventListener('click', function (ev) {
 if (ev.target === backdrop) {
  closeBillingRecoveryModal();
 }
 });
 document.addEventListener('keydown', function (ev) {
 if (backdrop.hidden) return;
 if (ev.key === 'Escape') {
  ev.preventDefault();
  closeBillingRecoveryModal();
  return;
 }
 if (ev.key === 'Tab' && typeof window.trapTabFocus === 'function') {
  window.trapTabFocus(ev, modal);
 }
 });
 }
 const eyebrowEl = backdrop.querySelector('#fd-billing-recovery-eyebrow');
 const titleEl = backdrop.querySelector('#fd-billing-recovery-title');
 const msgEl = backdrop.querySelector('#fd-billing-recovery-message');
 const summaryEl = backdrop.querySelector('#fd-billing-recovery-summary');
 const planEl = backdrop.querySelector('#fd-billing-recovery-plan');
 const dividerEl = backdrop.querySelector('#fd-billing-recovery-divider');
 const metricPairEl = backdrop.querySelector('#fd-billing-recovery-metric-pair');
 const metricLblEl = backdrop.querySelector('#fd-billing-recovery-metric-label');
 const metricValEl = backdrop.querySelector('#fd-billing-recovery-metric-value');
 const feedbackEl = backdrop.querySelector('#fd-billing-recovery-feedback');
 const portalBtn = backdrop.querySelector('#fd-billing-recovery-portal');
 if (eyebrowEl) eyebrowEl.textContent = copy.eyebrow;
 if (titleEl) titleEl.textContent = copy.title;
 if (msgEl) msgEl.textContent = copy.message;
 if (planEl) planEl.textContent = copy.planName;
 if (summaryEl) {
 const hasSummary = Boolean(copy.planName || copy.metricValue);
 summaryEl.hidden = !hasSummary;
 }
 if (dividerEl) dividerEl.hidden = !copy.metricValue;
 if (metricPairEl) metricPairEl.hidden = !copy.metricValue;
 if (metricLblEl) metricLblEl.textContent = copy.metricLabel;
 if (metricValEl) metricValEl.textContent = copy.metricValue;
 if (feedbackEl) {
 feedbackEl.hidden = true;
 feedbackEl.textContent = '';
 }
 if (portalBtn) {
 portalBtn.disabled = false;
 portalBtn.textContent = 'Open Billing Portal';
 }
 if (backdrop.hidden) {
 backdrop._returnFocus = (opts && opts.triggerEl) || document.activeElement || null;
 }
 backdrop.hidden = false;
 if (portalBtn && typeof portalBtn.focus === 'function') {
 portalBtn.focus();
 }
 return backdrop;
}
window.openBillingRecoveryModal = openBillingRecoveryModal;
