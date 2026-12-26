/* Auto-split from flightdeck-nav.js — SpatialOps, LLC Flightdeck */
'use strict';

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
    '    <pre id="rsi-ledger-log" tabindex="0" role="region" aria-label="Recursive self-improvement mutations and ledger log" class="p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary whitespace-pre-wrap break-words leading-relaxed">Loading /api/rsi/status...</pre>',
    '  </div>',
    '  <div class="grid grid-cols-1 lg:grid-cols-2 gap-lg">',
    '    <section class="p-md rounded bg-surface border border-outline-variant flex flex-col gap-sm">',
    '      <header class="flex items-center justify-between gap-sm"><h3 class="font-headline text-headline-md text-on-surface">Audit Report</h3><button type="button" id="rsi-audit-download" disabled class="px-sm py-xs rounded bg-surface-container border border-outline-variant font-mono text-mono-sm text-on-surface disabled:opacity-40">Download</button></header>',
    '      <pre id="rsi-audit-report" class="min-h-24 whitespace-pre-wrap font-mono text-mono-sm text-tertiary">Run RSI to generate an audit report.</pre>',
    '    </section>',
    '    <section class="p-md rounded bg-surface border border-outline-variant flex flex-col gap-sm">',
    '      <header class="flex items-center justify-between gap-sm"><h3 class="font-headline text-headline-md text-on-surface">RSI Actions Report</h3><button type="button" id="rsi-actions-download" disabled class="px-sm py-xs rounded bg-surface-container border border-outline-variant font-mono text-mono-sm text-on-surface disabled:opacity-40">Download</button></header>',
    '      <pre id="rsi-actions-report" class="min-h-24 whitespace-pre-wrap font-mono text-mono-sm text-tertiary">Run RSI to generate an actions report.</pre>',
    '    </section>',
    '  </div>',
    '</div>'
  ].join('\n');
  main.appendChild(section);

  function downloadRSIReport(filename, contents) {
    const blob = new Blob([contents], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    link.click();
    URL.revokeObjectURL(url);
  }

  function renderRSI(data) {
    if (!data) return;
    const genPill = document.getElementById('rsi-gen-pill');
    const scorePill = document.getElementById('rsi-score-pill');
    const grid = document.getElementById('rsi-breakdown-grid');
    const logEl = document.getElementById('rsi-ledger-log');
    const auditReport = document.getElementById('rsi-audit-report');
    const actionsReport = document.getElementById('rsi-actions-report');
    const auditDownload = document.getElementById('rsi-audit-download');
    const actionsDownload = document.getElementById('rsi-actions-download');

    if (genPill) genPill.textContent = 'GEN ' + (data.generation || 0);
    if (scorePill) {
      const base = data.baseline_score != null ? data.baseline_score : data.current_score;
      scorePill.textContent = 'FITNESS: ' + data.current_score + ' / 100 (BASE ' + base + ')';
    }
    if (grid && data.last_evaluation && data.last_evaluation.breakdown) {
      const bd = data.last_evaluation.breakdown;
      grid.textContent = '';
      Object.keys(bd).forEach(function (k) {
        const card = document.createElement('div');
        card.className = 'p-sm rounded bg-surface border border-outline-variant flex flex-col';

        const keySpan = document.createElement('span');
        keySpan.className = 'text-on-surface-variant';
        keySpan.textContent = String(k).replace(/_/g, ' ');

        const valSpan = document.createElement('span');
        valSpan.className = 'text-primary font-semibold';
        valSpan.textContent = String(bd[k]) + ' pts';

        card.appendChild(keySpan);
        card.appendChild(valSpan);
        grid.appendChild(card);
      });
    }
    const latest = (data.history || []).slice(-1)[0] || {};
    const evaluation = data.last_evaluation || {};
    const findings = evaluation.findings || [];
    const auditText = [
      'RSI AUDIT REPORT',
      'Generated: ' + (latest.timestamp || new Date().toISOString()),
      'Audit cycle: ' + (latest.audit_cycle != null ? latest.audit_cycle : 'not recorded'),
      'Generation: ' + (data.generation != null ? data.generation : 'not recorded'),
      'Fitness: ' + (data.current_score != null ? data.current_score : 'unknown') + ' / 100',
      'Baseline: ' + (data.baseline_score != null ? data.baseline_score : 'unknown'),
      'Findings: ' + findings.length,
      findings.length ? findings.map(function (f) { return '- [' + (f.id || 'finding') + '] ' + (f.msg || ''); }).join('\\n') : '- No findings reported.',
      'Verification: ' + (latest.verification || 'See evaluation details.')
    ].join('\\n');
    const pending = latest.pending_proposals || [];
    const applied = latest.applied_mutations || [];
    const actionsText = [
      'RSI ACTIONS REPORT',
      'Mode: ' + (latest.mode || 'audit_only'),
      'Mutations applied: ' + applied.length,
      applied.length ? applied.map(function (m) { return '- APPLIED ' + m.id + ': ' + m.summary; }).join('\\n') : '- No mutations applied.',
      'Pending proposals: ' + pending.length,
      pending.length ? pending.map(function (p) { return '- PENDING ' + p.mutation_id + ' (' + p.finding_id + '): ' + p.reason; }).join('\\n') : '- No pending proposals.',
      'Rolled back: ' + Boolean(latest.rolled_back),
      'Verification: ' + (latest.verification || 'Not reported.')
    ].join('\\n');
    if (auditReport) auditReport.textContent = auditText;
    if (actionsReport) actionsReport.textContent = actionsText;
    if (auditDownload) {
      auditDownload.disabled = false;
      auditDownload.onclick = function () { downloadRSIReport('flightdeck-rsi-audit.txt', auditText); };
    }
    if (actionsDownload) {
      actionsDownload.disabled = false;
      actionsDownload.onclick = function () { downloadRSIReport('flightdeck-rsi-actions.txt', actionsText); };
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

  function renderRSIStatusError(errorMessage) {
    const logEl = document.getElementById('rsi-ledger-log');
    if (!logEl) return;
    logEl.classList.remove('border-outline-variant');
    logEl.classList.add('border-error');
    logEl.textContent = '';
    const box = document.createElement('div');
    box.className = 'flex flex-col gap-sm whitespace-pre-wrap';
    const msg = document.createElement('span');
    msg.className = 'text-error';
    msg.textContent = 'Failed to load /api/rsi/status: ' + (errorMessage || 'Unknown error');
    const retryBtn = document.createElement('button');
    retryBtn.type = 'button';
    retryBtn.id = 'rsi-status-retry';
    retryBtn.className = 'self-start inline-flex items-center gap-1 px-sm py-xs rounded bg-error text-on-error border border-error font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer transition-colors';
    retryBtn.textContent = 'Retry';
    retryBtn.addEventListener('click', function () {
      loadRSIStatus();
    });
    box.appendChild(msg);
    box.appendChild(retryBtn);
    logEl.appendChild(box);
  }

  function loadRSIStatus() {
    const logEl = document.getElementById('rsi-ledger-log');
    if (logEl) {
      logEl.classList.remove('border-error');
      logEl.classList.add('border-outline-variant');
      logEl.textContent = 'Loading /api/rsi/status...';
    }
    return apiFetch('/api/rsi/status').then(function (res) {
      if (!res.ok) {
        renderRSIStatusError(res.errorMessage);
        return;
      }
      renderRSI(res.data);
    });
  }

  loadRSIStatus();

  const runBtn = document.getElementById('rsi-run-btn');
  if (runBtn) {
    runBtn.addEventListener('click', function () {
      withPendingButton(runBtn, {
        pendingLabel: 'Running RSI Cycle…',
        toastMessage: 'Running Recursive Self-Improvement generation...'
      }, function () {
        return apiFetch('/api/rsi/run', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId(), cycles: 3, max_mutations: 2 })
        }).then(function (res) {
          if (!res.ok) {
            showToast(res.errorMessage || 'RSI endpoint unreachable', 'error');
            return;
          }
          const data = res.data;
          if (!data) return;
          const logEl = document.getElementById('rsi-ledger-log');
          if (logEl) {
            logEl.classList.remove('border-error');
            logEl.classList.add('border-outline-variant');
          }
          renderRSI(data.rsi);
          renderTriageStatusFromRemote(data.state);
          showToast('RSI converged at Fitness ' + data.rsi.current_score + ' / 100 (Gen ' + data.rsi.generation + ')', 'ok');
        });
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
        '<input id="fd-in-full-override" type="number" step="5" min="0" class="w-32 min-w-[8rem] px-sm py-0.5 rounded bg-surface-container border border-outline-variant text-primary font-semibold tabular-nums focus:border-primary focus:outline-none">' +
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
    const draftEl = document.getElementById('gmail-draft-preview');
    if (draftEl) delete draftEl.dataset.fdStagedDraft;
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
      withPendingButton(estBtn, {
        pendingLabel: 'Estimating…',
        toastMessage: 'Estimating hours & materials from brief via local Ollama…'
      }, function () {
        return authFetch('/api/stage03m1/estimate', {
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
            if (!res) {
              showToast('Estimator returned no data', 'hold');
              return;
            }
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
            showToast('Estimator unreachable', 'hold');
          });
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

function openCopyFallbackModal(text, label) {
  const wrap = document.createElement('div');
  wrap.className = 'flex flex-col gap-xs';
  const hint = document.createElement('span');
  hint.className = 'font-label text-label-sm text-on-surface-variant';
  hint.textContent = 'PRESS CTRL+C / CMD+C TO COPY';
  const ta = document.createElement('textarea');
  ta.id = 'fd-copy-fallback-textarea';
  ta.rows = 6;
  ta.readOnly = true;
  ta.className = 'w-full px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none';
  ta.value = String(text == null ? '' : text);
  wrap.appendChild(hint);
  wrap.appendChild(ta);

  return openFlightdeckModal({
    id: 'fd-copy-fallback-modal',
    title: 'Copy ' + (label || 'Text'),
    message: 'Clipboard access is unavailable in this browser context. Select and copy the text below.',
    bodyNode: wrap,
    confirmLabel: 'Done',
    cancelLabel: null,
    initialFocus: ta,
    onOpen: function () {
      if (typeof ta.select === 'function') {
        try { ta.select(); } catch (err) { console.warn('[flightdeck]', err); }
      }
    }
  });
}

function copyTextWithToast(text, label) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(function () {
      showToast(label + ' copied to clipboard', 'ok');
    }).catch(function () {
      openCopyFallbackModal(text, label);
    });
  } else {
    openCopyFallbackModal(text, label);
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
    '<div id="fd-s01-draft-banner" hidden role="status" class="p-sm rounded bg-secondary-container border border-secondary flex flex-wrap items-center justify-between gap-sm font-mono text-mono-sm text-on-secondary-container">' +
      '<span id="fd-s01-draft-msg">Unsaved local discovery draft recovered.</span>' +
      '<div class="flex items-center gap-xs shrink-0">' +
        '<button type="button" id="fd-s01-draft-restore" class="px-sm py-0.5 rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer">Restore Draft</button>' +
        '<button type="button" id="fd-s01-draft-discard" class="px-sm py-0.5 rounded bg-surface text-on-surface border border-outline-variant font-mono text-mono-sm hover:border-error cursor-pointer">Discard</button>' +
      '</div>' +
    '</div>' +
    '<div id="fd-discovery-list" class="flex flex-col gap-xs"></div>' +
    '<details id="fd-voice-prompt-details" class="rounded bg-surface-container border border-outline-variant p-sm">' +
      '<summary class="font-mono text-mono-sm text-tertiary cursor-pointer select-none">Live Voice Chat Prompt Snippet (click to expand)</summary>' +
      '<textarea id="fd-voice-prompt-box" rows="5" readonly class="mt-xs w-full p-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant focus:border-primary focus:outline-none"></textarea>' +
    '</details>' +
    '<div class="flex items-center justify-between gap-xs pt-xs border-t border-outline-variant">' +
      '<span id="fd-s01-disc-status" class="fd-save-badge fd-save-badge--saved" role="status" aria-live="polite">Saved</span>' +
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

  let discoveryDirty = false;
  let lastServerDiscovery = parseLocalDiscovery(loadState());

  function currentVoicePromptValue() {
    const vBox = document.getElementById('fd-voice-prompt-box');
    return (vBox && vBox.value && !vBox.value.startsWith('Click "Generate')) ? vBox.value : (lastServerDiscovery.voice_prompt || '');
  }

  function currentVoiceNotesValue() {
    const voiceTa = document.getElementById('fd-voice-textarea');
    if (voiceTa && typeof voiceTa.value === 'string') return voiceTa.value;
    return parseLocalDiscovery(loadState()).notes || '';
  }

  function buildDiscoverySnapshot() {
    return {
      questions: collectDiscoveryQuestions(),
      voice_prompt: currentVoicePromptValue(),
      notes: currentVoiceNotesValue()
    };
  }

  const discTracker = window.fdDirtyRegistry
    ? window.fdDirtyRegistry.register({
        id: 'stage01:discovery',
        label: 'Stage 01 Discovery Answers',
        stage: '01',
        target: 'discovery',
        getBadgeEl: function () { return document.getElementById('fd-s01-disc-status'); },
        saveNow: function () {
          const savingMid = activeMatterId();
          const snapshot = buildDiscoverySnapshot();
          const snapshotJson = JSON.stringify(snapshot);
          // Persist draft fields via /api/state without flipping gate 01 to SPECS_LOCKED
          return syncRemoteState({ discovery_json: snapshot }).then(function (res) {
            if (!res || !res.ok) return false;
            lastServerDiscovery = snapshot;
            const currentJson = JSON.stringify(buildDiscoverySnapshot());
            if (activeMatterId() === savingMid && currentJson === snapshotJson) {
              saveLocalOnly({ discovery_json: snapshotJson });
              clearDiscoveryDirty();
              discTracker.markClean({ matterId: savingMid, target: 'discovery' });
              fdClearDraftRecoveryBanner(wrap);
              hideDiscoveryDraftBanner();
              if (typeof clearDraft === 'function') {
                clearDraft(savingMid, 'stage01_discovery');
              }
            }
            return true;
          });
        },
        onDiscard: function () {
          clearDiscoveryDirty();
          fdClearDraftRecoveryBanner(wrap);
          hideDiscoveryDraftBanner();
          if (typeof clearDraft === 'function') {
            clearDraft(activeMatterId(), 'stage01_discovery');
          }
          renderDiscovery(lastServerDiscovery);
        }
      })
    : null;

  window.__fdStage01DiscTracker = discTracker;

  let pendingDiscoveryDraft = null;
  const draftBanner = document.getElementById('fd-s01-draft-banner');
  const draftMsg = document.getElementById('fd-s01-draft-msg');
  const draftRestoreBtn = document.getElementById('fd-s01-draft-restore');
  const draftDiscardBtn = document.getElementById('fd-s01-draft-discard');

  function hideDiscoveryDraftBanner() {
    pendingDiscoveryDraft = null;
    if (draftBanner) draftBanner.hidden = true;
  }

  function saveStage01Draft() {
    if (typeof saveDraft !== 'function') return;
    const qs = collectDiscoveryQuestions();
    const vBox = document.getElementById('fd-voice-prompt-box');
    const vp = (vBox && !vBox.value.startsWith('Click "Generate')) ? vBox.value : '';
    saveDraft(activeMatterId(), 'stage01_discovery', { questions: qs, voice_prompt: vp });
  }

  function stage01DraftDiffers(draftQuestions, currentQuestions) {
    const dqs = Array.isArray(draftQuestions) ? draftQuestions : [];
    const cqs = Array.isArray(currentQuestions) ? currentQuestions : [];
    if (dqs.length !== cqs.length) return true;
    for (let i = 0; i < dqs.length; i++) {
      const dq = dqs[i] || {};
      const cq = cqs[i] || {};
      if (String(dq.id || '') !== String(cq.id || '')) return true;
      if (String(dq.answer || '').trim() !== String(cq.answer || '').trim()) return true;
    }
    return false;
  }

  function maybeShowStage01DraftBanner(currentDisc) {
    if (discoveryDirty || typeof loadDraft !== 'function') return;
    const midNow = activeMatterId();
    const draft = loadDraft(midNow, 'stage01_discovery');
    if (!draft || !Array.isArray(draft.questions) || !draft.questions.length) {
      hideDiscoveryDraftBanner();
      return;
    }
    const baseQuestions = currentDisc && Array.isArray(currentDisc.questions)
      ? currentDisc.questions
      : collectDiscoveryQuestions();
    if (stage01DraftDiffers(draft.questions, baseQuestions)) {
      pendingDiscoveryDraft = draft;
      if (draftMsg) {
        draftMsg.textContent = 'Unsaved local discovery draft recovered for ' + midNow + '.';
      }
      if (draftBanner) draftBanner.hidden = false;
    } else {
      hideDiscoveryDraftBanner();
      if (typeof clearDraft === 'function') {
        clearDraft(midNow, 'stage01_discovery');
      }
    }
  }

  if (draftRestoreBtn) {
    draftRestoreBtn.addEventListener('click', function () {
      if (!pendingDiscoveryDraft || !Array.isArray(pendingDiscoveryDraft.questions)) return;
      const vBox = document.getElementById('fd-voice-prompt-box');
      const currentVp = (vBox && !vBox.value.startsWith('Click "Generate')) ? vBox.value : '';
      const restored = {
        questions: pendingDiscoveryDraft.questions,
        voice_prompt: pendingDiscoveryDraft.voice_prompt || currentVp
      };
      renderDiscovery(restored);
      discoveryDirty = true;
      wrap.querySelectorAll('.fd-disc-answer').forEach(function (inp) {
        inp.dataset.dirty = 'true';
      });
      hideDiscoveryDraftBanner();
      showToast('Restored unsaved discovery draft', 'ok');
    });
  }

  if (draftDiscardBtn) {
    draftDiscardBtn.addEventListener('click', function () {
      if (typeof clearDraft === 'function') {
        clearDraft(activeMatterId(), 'stage01_discovery');
      }
      hideDiscoveryDraftBanner();
      showToast('Discarded local discovery draft', 'hold');
    });
  }

  wrap.addEventListener('input', function (e) {
    if (e.target && e.target.classList && e.target.classList.contains('fd-disc-answer')) {
      discoveryDirty = true;
      e.target.dataset.dirty = 'true';
      if (discTracker) {
        discTracker.markDirty(buildDiscoverySnapshot());
      }
      hideDiscoveryDraftBanner();
      saveStage01Draft();
    }
  });

  function hasActiveOrDirtyDiscoveryInput() {
    const list = document.getElementById('fd-discovery-list');
    if (!list) return false;
    const activeEl = document.activeElement;
    const hasFocus = Boolean(
      activeEl &&
      list.contains(activeEl) &&
      activeEl.classList &&
      activeEl.classList.contains('fd-disc-answer')
    );
    if (hasFocus || discoveryDirty) return true;
    return Boolean(list.querySelector('.fd-disc-answer[data-dirty="true"]'));
  }

  function clearDiscoveryDirty() {
    discoveryDirty = false;
    wrap.querySelectorAll('.fd-disc-answer[data-dirty="true"]').forEach(function (inp) {
      delete inp.dataset.dirty;
    });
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

  function questionsSignature(qs) {
    return JSON.stringify((Array.isArray(qs) ? qs : []).map(function (q) {
      return { id: q.id || '', question: q.question || '', answer: String(q.answer || '').trim() };
    }));
  }

  const initialDraft = typeof readLocalDraft === 'function' ? readLocalDraft(activeMatterId(), '01', 'discovery') : null;
  if (initialDraft && initialDraft.value && Array.isArray(initialDraft.value.questions) && initialDraft.value.questions.length) {
    renderDiscovery(initialDraft.value);
    discoveryDirty = true;
    if (discTracker) discTracker.markDirty(initialDraft.value, { skipRemote: true });
  } else {
    renderDiscovery();
    maybeShowStage01DraftBanner();
  }

  // Hydrate again after /api/state finishes
  const mid = activeMatterId();
  authFetch('/api/state?matter_id=' + encodeURIComponent(mid))
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (remote) {
      if (!remote || (remote.matter_id && remote.matter_id !== activeMatterId())) return;
      const curMid = activeMatterId();
      const disc = parseLocalDiscovery(remote);
      lastServerDiscovery = disc;
      const draft = typeof readLocalDraft === 'function' ? readLocalDraft(curMid, '01', 'discovery') : null;
      const hasNewerDraft = Boolean(
        draft &&
        draft.value &&
        Array.isArray(draft.value.questions) &&
        draft.value.questions.length &&
        isDraftNewerThanServer(draft, remote.updated_at) &&
        questionsSignature(draft.value.questions) !== questionsSignature(disc.questions)
      );
      if (hasNewerDraft) {
        renderDiscovery(draft.value);
        discoveryDirty = true;
        if (discTracker) discTracker.markDirty(draft.value, { skipRemote: true });
        if (typeof fdShowDraftRecoveryBanner === 'function') {
          const listEl = document.getElementById('fd-discovery-list');
          fdShowDraftRecoveryBanner(wrap, {
            updatedAt: draft.updated_at,
            insertBefore: listEl,
            onDiscard: function () {
              if (discTracker) {
                discTracker.discard();
              } else {
                clearLocalDraft(curMid, '01', 'discovery');
                clearDiscoveryDirty();
                renderDiscovery(disc);
              }
            }
          });
        }
      } else {
        if (draft && !isDraftNewerThanServer(draft, remote.updated_at)) {
          clearLocalDraft(curMid, '01', 'discovery');
        }
        if (disc.questions && disc.questions.length && !hasActiveOrDirtyDiscoveryInput()) {
          saveLocalOnly({ discovery_json: remote.discovery_json });
          renderDiscovery(disc);
          fdClearDraftRecoveryBanner(wrap);
          maybeShowStage01DraftBanner(disc);
        } else if (!hasActiveOrDirtyDiscoveryInput()) {
          maybeShowStage01DraftBanner(disc);
        }
      }
      if (remote.gates && remote.gates['01'] === 'SPECS_LOCKED') {
        markStage01FactsLocked();
      }
    })
    .catch(function (err) { console.warn("[flightdeck]", err); });

  document.getElementById('fd-s01-gen-btn').addEventListener('click', function () {
    const btn = this;
    const genMatter = activeMatterId();
    const s = loadState();
    withPendingButton(btn, {
      pendingLabel: 'Generating Specs…',
      toastMessage: 'Generating tailored discovery questions via local Ollama…'
    }, function () {
      return authFetch('/api/stage01/discover', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: genMatter, brief: s.intake_summary || s.nickname || '' })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          if (!res || !res.questions) {
            showToast('Discovery generation failed', 'hold');
            return;
          }
          const payload = { questions: res.questions, voice_prompt: res.voice_prompt || '', notes: currentVoiceNotesValue() };
          lastServerDiscovery = payload;
          clearDiscoveryDirty();
          if (discTracker) discTracker.markClean();
          fdClearDraftRecoveryBanner(wrap);
          hideDiscoveryDraftBanner();
          if (typeof clearDraft === 'function') {
            clearDraft(genMatter, 'stage01_discovery');
          }
          saveLocalOnly({ discovery_json: JSON.stringify(payload) });
          renderDiscovery(payload);
          const details = document.getElementById('fd-voice-prompt-details');
          if (details) details.open = true;
          showToast('Generated ' + res.questions.length + ' discovery specs (' + res.source + ')', 'ok');
        })
        .catch(function () {
          showToast('Discovery endpoint unreachable', 'hold');
        });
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
    const lockBtn = this;
    const lockingMatter = activeMatterId();
    const qs = collectDiscoveryQuestions();
    const vp = currentVoicePromptValue();
    const notes = currentVoiceNotesValue();
    withPendingButton(lockBtn, {
      pendingLabel: 'Locking Specs…',
      toastMessage: 'Locking discovery specs into SQLite…'
    }, function () {
      if (discTracker) {
        discTracker.cancelTimers();
        discTracker.setStatus('saving');
      }
      return authFetch('/api/stage01/lock_specs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: lockingMatter, questions: qs, voice_prompt: vp, notes: notes })
      })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (res) {
          if (!res) {
            if (discTracker) discTracker.setStatus('offline');
            showToast('Failed to lock specs', 'hold');
            return;
          }
          const lockedPayload = { questions: qs, voice_prompt: vp, notes: notes };
          lastServerDiscovery = lockedPayload;
          clearDiscoveryDirty();
          if (discTracker) discTracker.markClean();
          fdClearDraftRecoveryBanner(wrap);
          hideDiscoveryDraftBanner();
          if (typeof clearDraft === 'function') {
            clearDraft(lockingMatter, 'stage01_discovery');
          }
          saveLocalOnly({
            discovery_json: JSON.stringify(lockedPayload),
            gates: { '01': 'SPECS_LOCKED' }
          });
          markStage01FactsLocked();
          showToast('Locked ' + qs.length + ' discovery specs into SQLite', 'ok');
        })
        .catch(function () {
          if (discTracker) discTracker.setStatus('offline');
          showToast('Failed to lock specs', 'hold');
        });
    });
  });

  if (typeof registerDirtyGuard === 'function') {
    registerDirtyGuard(function () {
      return Boolean(discoveryDirty);
    });
  }

  window.__fdCollectStage01Specs = function () {
    const qs = collectDiscoveryQuestions();
    const vBox = document.getElementById('fd-voice-prompt-box');
    const vp = (vBox && !vBox.value.startsWith('Click "Generate')) ? vBox.value : '';
    return { questions: qs, voice_prompt: vp };
  };
}

