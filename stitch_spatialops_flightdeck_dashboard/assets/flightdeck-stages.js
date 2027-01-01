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
      findings.length ? findings.map(function (f) { return '- [' + (f.id || 'finding') + '] ' + (f.msg || ''); }).join('\n') : '- No findings reported.',
      'Verification: ' + (latest.verification || 'See evaluation details.')
    ].join('\n');
    const pending = latest.pending_proposals || [];
    const applied = latest.applied_mutations || [];
    const actionsText = [
      'RSI ACTIONS REPORT',
      'Mode: ' + (latest.mode || 'audit_only'),
      'Mutations applied: ' + applied.length,
      applied.length ? applied.map(function (m) { return '- APPLIED ' + m.id + ': ' + m.summary; }).join('\n') : '- No mutations applied.',
      'Pending proposals: ' + pending.length,
      pending.length ? pending.map(function (p) { return '- PENDING ' + p.mutation_id + ' (' + p.finding_id + '): ' + p.reason; }).join('\n') : '- No pending proposals.',
      'Rolled back: ' + Boolean(latest.rolled_back),
      'Verification: ' + (latest.verification || 'Not reported.')
    ].join('\n');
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
      loadRSIStatus({ refresh: true });
    });
    box.appendChild(msg);
    box.appendChild(retryBtn);
    logEl.appendChild(box);
  }

  function loadRSIStatus(opts) {
    const forceRefresh = Boolean(opts && opts.refresh);
    const url = forceRefresh ? '/api/rsi/status?refresh=1' : '/api/rsi/status';
    const logEl = document.getElementById('rsi-ledger-log');
    if (logEl) {
      logEl.classList.remove('border-error');
      logEl.classList.add('border-outline-variant');
      logEl.textContent = 'Loading /api/rsi/status...';
    }
    return apiFetch(url).then(function (res) {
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
      const logAnchor = document.getElementById('rsi-breakdown-grid') || runBtn.parentElement;
      runAsyncStageJob({
        stageKey: 'stage05-rsi',
        title: 'STAGE 05 · RECURSIVE SELF-IMPROVEMENT (3 CYCLES)',
        url: '/api/rsi/run',
        body: { matter_id: activeMatterId(), cycles: 3, max_mutations: 2 },
        lockButtons: [runBtn],
        triggerBtn: runBtn,
        timelineId: 'fd-s05-job-timeline',
        mountAnchor: logAnchor,
        startToast: 'Running Recursive Self-Improvement generation…',
        onSuccess: function (data) {
          if (!data) return;
          const logEl = document.getElementById('rsi-ledger-log');
          if (logEl) {
            logEl.classList.remove('border-error');
            logEl.classList.add('border-outline-variant');
          }
          if (data.rsi) renderRSI(data.rsi);
          if (data.state) renderTriageStatusFromRemote(data.state);
          if (data.rsi) {
            showToast('RSI converged at Fitness ' + data.rsi.current_score + ' / 100 (Gen ' + data.rsi.generation + ')', 'ok');
          }
        },
        onFailure: function (errMsg) {
          showToast(errMsg || 'RSI endpoint unreachable', 'error');
        }
      });
    });
  }
}

function mountStage03QuoteCalculator() {
  const tbody = document.getElementById('fd-line-items-tbody');
  if (!tbody || tbody.dataset.fdMounted === 'true') return;
  tbody.dataset.fdMounted = 'true';

  const CATEGORIES = ['Engineering', 'Materials', 'Fabrication', 'Services', 'Dispatch', 'Cultivation', 'Delivery', 'Other'];
  let workingItems = [];
  let persistTimer = null;
  let dragSrcIdx = null;
  let lastHydratedSignature = '';
  let quoteRequestSeq = 0;
  let lastConfirmedState = null;
  let isOptimisticRefresh = false;

  function cloneQuoteState(state) {
    if (!state || typeof state !== 'object') return null;
    try {
      return JSON.parse(JSON.stringify(state));
    } catch (_) {
      return Object.assign({}, state);
    }
  }

  function ensureConfirmedSnapshot() {
    const cur = loadState();
    if (!lastConfirmedState || (cur && lastConfirmedState.matter_id !== cur.matter_id)) {
      lastConfirmedState = cloneQuoteState(cur);
    }
  }

  function restoreConfirmedQuoteState() {
    const snap = cloneQuoteState(lastConfirmedState);
    if (!snap) return null;
    const totals = computeQuoteTotalsClient(snap);
    const restored = saveLocalOnly(
      Object.assign({}, snap, {
        full_value_usd: snap.full_value_usd != null ? snap.full_value_usd : totals.subtotal,
        overhead_floor_usd: snap.overhead_floor_usd != null ? snap.overhead_floor_usd : totals.floor,
        quote_usd: snap.quote_usd != null ? snap.quote_usd : totals.net_total,
        quote_totals: snap.quote_totals || totals
      })
    );
    workingItems = resolveInitialItems(restored);
    lastHydratedSignature = JSON.stringify(restored.quote_line_items || []);
    syncCommercialInputsFromState(restored);
    renderTable();
    refreshStage03PricingUI(restored);
    return restored;
  }

  function parseLegacyBreakdown(raw) {
    if (!raw) return null;
    if (typeof raw === 'object') return raw;
    try {
      const obj = JSON.parse(raw);
      return obj && typeof obj === 'object' ? obj : null;
    } catch (_) {
      return null;
    }
  }

  function resolveInitialItems(state) {
    if (!state || !state.matter_id || !String(state.matter_id).trim()) {
      return [];
    }
    if (Array.isArray(state.quote_line_items) && state.quote_line_items.length > 0) {
      return state.quote_line_items.map(function (it, idx) {
        return {
          id: it.id || null,
          sort_order: idx,
          title: String(it.title || 'Custom Line Item'),
          category: String(it.category || 'Services'),
          quantity: Number(it.quantity != null ? it.quantity : 1),
          unit_label: String(it.unit_label || 'hrs'),
          unit_rate: Number(it.unit_rate != null ? it.unit_rate : 0),
          taxable: it.taxable !== false
        };
      });
    }
    const legacy = parseLegacyBreakdown(state.quote_breakdown);
    return buildEntityDefaultLineItems(state.entity || 'SpatialOps', legacy);
  }

  function readCommercialFromDOM() {
    const val = function (id, def) {
      const el = document.getElementById(id);
      return el ? el.value : def;
    };
    const chk = function (id) {
      const el = document.getElementById(id);
      return el ? Boolean(el.checked) : false;
    };
    const issueDate = String(val('fd-issue-date', '') || new Date().toISOString().slice(0, 10)).slice(0, 10);
    const paymentTerms = String(val('fd-payment-terms', 'Net 15') || 'Net 15');
    const rawDue = String(val('fd-due-date', '') || '').slice(0, 10);
    const dueDate = calculateDueDateClient(issueDate, paymentTerms, rawDue);
    const dueEl = document.getElementById('fd-due-date');
    if (dueEl && paymentTerms !== 'Custom') {
      dueEl.value = dueDate;
    }
    return {
      tax_rate_pct: Math.max(0, Math.min(100, parseFloat(val('fd-tax-rate', '0')) || 0)),
      tax_exempt: chk('fd-tax-exempt'),
      deposit_type: String(val('fd-deposit-type', 'percent') || 'percent'),
      deposit_value: Math.max(0, parseFloat(val('fd-deposit-value', '0')) || 0),
      payment_terms: paymentTerms,
      issue_date: issueDate,
      due_date: dueDate,
      client_name: String(val('fd-bill-name', '') || '').trim(),
      client_company: String(val('fd-bill-company', '') || '').trim(),
      client_email: String(val('fd-bill-email', '') || '').trim(),
      client_address: String(val('fd-bill-address', '') || '').trim()
    };
  }

  function syncCommercialInputsFromState(state) {
    const setVal = function (id, v) {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el) el.value = v == null ? '' : String(v);
    };
    setVal('fd-bill-name', state.client_name || '');
    setVal('fd-bill-company', state.client_company || '');
    setVal('fd-bill-email', state.client_email || '');
    setVal('fd-bill-address', state.client_address || '');
    setVal('fd-tax-rate', state.tax_rate_pct != null ? state.tax_rate_pct : 0);
    const exemptEl = document.getElementById('fd-tax-exempt');
    if (exemptEl) exemptEl.checked = Boolean(state.tax_exempt);
    const taxInput = document.getElementById('fd-tax-rate');
    if (taxInput) taxInput.disabled = Boolean(state.tax_exempt);
    setVal('fd-deposit-type', state.deposit_type || 'percent');
    setVal('fd-deposit-value', state.deposit_value != null ? state.deposit_value : 0);
    const terms = state.payment_terms || 'Net 15';
    setVal('fd-payment-terms', terms);
    const issueDate = state.issue_date || new Date().toISOString().slice(0, 10);
    setVal('fd-issue-date', issueDate);
    const dueDate = state.due_date || calculateDueDateClient(issueDate, terms);
    setVal('fd-due-date', dueDate);
    const dueEl = document.getElementById('fd-due-date');
    if (dueEl) dueEl.readOnly = (terms !== 'Custom');
  }

  function buildPayload(eventMsg) {
    const s = loadState();
    const comm = readCommercialFromDOM();
    const normalizedItems = workingItems.map(function (it, idx) {
      const q = Math.max(0, Number(it.quantity) || 0);
      const r = Math.max(0, Number(it.unit_rate) || 0);
      return {
        sort_order: idx,
        title: String(it.title || '').trim() || 'Custom Line Item',
        category: String(it.category || 'Services'),
        quantity: q,
        unit_label: String(it.unit_label || 'hrs').trim() || 'hrs',
        unit_rate: r,
        taxable: it.taxable !== false,
        line_total: Math.round(q * r * 100) / 100
      };
    });
    const draftState = Object.assign({}, s, comm, { quote_line_items: normalizedItems });
    const totals = computeQuoteTotalsClient(draftState);
    const payload = Object.assign(
      {
        matter_id: activeMatterId(),
        pricing_tier: s.pricing_tier || 'PARTNER_25',
        overhead_floor_usd: totals.floor,
        line_items: normalizedItems
      },
      comm
    );
    if (eventMsg) payload.event = eventMsg;
    return { payload: payload, draftState: draftState, totals: totals };
  }

  function submitQuoteBuilt(built, immediate, eventMsg) {
    ensureConfirmedSnapshot();
    const nextLocal = saveLocalOnly(
      Object.assign({}, built.draftState, {
        full_value_usd: built.totals.subtotal,
        overhead_floor_usd: built.totals.floor,
        quote_usd: built.totals.net_total,
        quote_totals: built.totals
      })
    );
    lastHydratedSignature = JSON.stringify(nextLocal.quote_line_items || []);
    const draftEl = document.getElementById('gmail-draft-preview');
    if (draftEl) delete draftEl.dataset.fdStagedDraft;
    isOptimisticRefresh = true;
    try {
      refreshStage03PricingUI(nextLocal);
    } finally {
      isOptimisticRefresh = false;
    }

    const seq = ++quoteRequestSeq;
    const handleFailure = function (errMsg) {
      if (seq !== quoteRequestSeq) return;
      restoreConfirmedQuoteState();
      showToast('Quote save failed: ' + (errMsg || 'Request failed'), 'error', {
        actionLabel: 'Retry',
        onAction: function () {
          workingItems = resolveInitialItems(built.draftState);
          syncCommercialInputsFromState(built.draftState);
          renderTable();
          submitQuoteBuilt(built, true, eventMsg);
        }
      });
    };

    const doFetch = function () {
      persistTimer = null;
      apiFetch('/api/stage03m1/quote', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(built.payload),
        keepalive: true
      })
        .then(function (res) {
          if (seq !== quoteRequestSeq) return;
          if (res && res.queued === true) {
            showToast(res.errorMessage || 'Offline · quote changes queued for sync', 'hold');
            return;
          }
          if (!res || !res.ok || !res.data || !res.data.state) {
            handleFailure(res && res.errorMessage);
            return;
          }
          const merged = applyServerStateLocal(res.data.state);
          lastConfirmedState = cloneQuoteState(merged);
          lastHydratedSignature = JSON.stringify(merged.quote_line_items || []);
          refreshStage03PricingUI(merged);
        })
        .catch(function (err) {
          handleFailure(err && err.message);
        });
    };

    if (persistTimer) {
      clearTimeout(persistTimer);
      persistTimer = null;
    }
    if (immediate) {
      doFetch();
    } else {
      persistTimer = setTimeout(doFetch, 260);
    }
  }

  function commitQuoteToServer(immediate, eventMsg) {
    ensureConfirmedSnapshot();
    submitQuoteBuilt(buildPayload(eventMsg), immediate, eventMsg);
  }

  function moveRow(fromIdx, toIdx) {
    if (fromIdx === toIdx || fromIdx < 0 || toIdx < 0 || fromIdx >= workingItems.length || toIdx >= workingItems.length) return;
    const moved = workingItems.splice(fromIdx, 1)[0];
    workingItems.splice(toIdx, 0, moved);
    renderTable();
    commitQuoteToServer(true, 'Reordered Stage 03 quote line items');
  }

  function renderTable() {
    tbody.textContent = '';
    if (!workingItems.length) {
      const emptyTr = document.createElement('tr');
      emptyTr.className = 'fd-line-item-empty';
      const emptyTd = document.createElement('td');
      emptyTd.colSpan = 8;
      emptyTd.className = 'py-md px-md text-center font-mono text-mono-sm text-on-surface-variant';
      emptyTd.textContent = activeMatterId()
        ? 'No line items yet. Click "+ Add Line Item", "Reset Defaults", or "Estimate from Scope".'
        : 'No active matter selected. Create a matter or open your portfolio to build a quote.';
      emptyTr.appendChild(emptyTd);
      tbody.appendChild(emptyTr);
      return;
    }

    workingItems.forEach(function (item, idx) {
      const tr = document.createElement('tr');
      tr.className = 'fd-line-item-row';
      tr.draggable = true;
      tr.dataset.rowIdx = String(idx);

      tr.addEventListener('dragstart', function (e) {
        dragSrcIdx = idx;
        tr.classList.add('fd-dragging');
        if (e.dataTransfer) {
          e.dataTransfer.effectAllowed = 'move';
          e.dataTransfer.setData('text/plain', String(idx));
        }
      });
      tr.addEventListener('dragend', function () {
        tr.classList.remove('fd-dragging');
        tbody.querySelectorAll('.fd-drag-over').forEach(function (el) { el.classList.remove('fd-drag-over'); });
        dragSrcIdx = null;
      });
      tr.addEventListener('dragover', function (e) {
        e.preventDefault();
        tr.classList.add('fd-drag-over');
      });
      tr.addEventListener('dragleave', function () {
        tr.classList.remove('fd-drag-over');
      });
      tr.addEventListener('drop', function (e) {
        e.preventDefault();
        tr.classList.remove('fd-drag-over');
        if (dragSrcIdx != null && dragSrcIdx !== idx) {
          moveRow(dragSrcIdx, idx);
        }
      });

      // 1. Order / Reorder buttons
      const tdOrder = document.createElement('td');
      tdOrder.className = 'fd-li-cell-order py-xs px-xs text-center';
      tdOrder.dataset.label = 'Order';
      const orderWrap = document.createElement('div');
      orderWrap.className = 'fd-li-order-group inline-flex flex-nowrap items-center gap-1';

      const upBtn = document.createElement('button');
      upBtn.type = 'button';
      upBtn.className = 'fd-li-order-btn inline-flex items-center justify-center text-on-surface-variant hover:text-primary disabled:opacity-30 cursor-pointer';
      upBtn.setAttribute('aria-label', 'Move row up');
      upBtn.disabled = idx === 0;
      upBtn.textContent = '↑';
      upBtn.addEventListener('click', function () { moveRow(idx, idx - 1); });

      const downBtn = document.createElement('button');
      downBtn.type = 'button';
      downBtn.className = 'fd-li-order-btn inline-flex items-center justify-center text-on-surface-variant hover:text-primary disabled:opacity-30 cursor-pointer';
      downBtn.setAttribute('aria-label', 'Move row down');
      downBtn.disabled = idx === workingItems.length - 1;
      downBtn.textContent = '↓';
      downBtn.addEventListener('click', function () { moveRow(idx, idx + 1); });

      orderWrap.appendChild(upBtn);
      orderWrap.appendChild(downBtn);
      tdOrder.appendChild(orderWrap);
      tr.appendChild(tdOrder);

      // 2. Title input
      const tdTitle = document.createElement('td');
      tdTitle.className = 'fd-li-cell-title py-xs px-sm';
      tdTitle.dataset.label = 'Line Item';
      const titleInput = document.createElement('input');
      titleInput.type = 'text';
      titleInput.className = 'fd-li-input w-full font-body text-body-sm';
      titleInput.setAttribute('aria-label', 'Line item title');
      titleInput.placeholder = 'Description';
      titleInput.value = item.title || '';
      titleInput.addEventListener('input', function () {
        item.title = titleInput.value;
        commitQuoteToServer(false);
      });
      titleInput.addEventListener('blur', function () {
        commitQuoteToServer(true);
      });
      tdTitle.appendChild(titleInput);
      tr.appendChild(tdTitle);

      // 3. Category select
      const tdCat = document.createElement('td');
      tdCat.className = 'fd-li-cell-category py-xs px-xs';
      tdCat.dataset.label = 'Category';
      const catSelect = document.createElement('select');
      catSelect.className = 'fd-li-select w-full font-label';
      catSelect.setAttribute('aria-label', 'Line item category');
      const curCat = item.category || 'Services';
      const opts = CATEGORIES.indexOf(curCat) >= 0 ? CATEGORIES : [curCat].concat(CATEGORIES);
      opts.forEach(function (c) {
        const opt = document.createElement('option');
        opt.value = c;
        opt.textContent = c;
        if (c === curCat) opt.selected = true;
        catSelect.appendChild(opt);
      });
      catSelect.addEventListener('change', function () {
        item.category = catSelect.value;
        commitQuoteToServer(true);
      });
      tdCat.appendChild(catSelect);
      tr.appendChild(tdCat);

      // 4. Qty + Unit
      const tdQty = document.createElement('td');
      tdQty.className = 'fd-li-cell-qty py-xs px-xs';
      tdQty.dataset.label = 'Qty / Unit';
      const qtyWrap = document.createElement('div');
      qtyWrap.className = 'flex items-center justify-end gap-1';

      const qtyInput = document.createElement('input');
      qtyInput.type = 'number';
      qtyInput.min = '0';
      qtyInput.step = '0.25';
      qtyInput.className = 'fd-li-input w-14 text-right font-mono text-mono-sm tabular-nums';
      qtyInput.setAttribute('aria-label', 'Quantity');
      qtyInput.value = String(item.quantity != null ? item.quantity : 1);

      const unitInput = document.createElement('input');
      unitInput.type = 'text';
      unitInput.className = 'fd-li-input w-12 font-mono text-mono-sm text-on-surface-variant';
      unitInput.setAttribute('aria-label', 'Unit');
      unitInput.placeholder = 'hrs';
      unitInput.value = item.unit_label || 'hrs';

      qtyWrap.appendChild(qtyInput);
      qtyWrap.appendChild(unitInput);
      tdQty.appendChild(qtyWrap);
      tr.appendChild(tdQty);

      // 5. Rate
      const tdRate = document.createElement('td');
      tdRate.className = 'fd-li-cell-rate py-xs px-xs';
      tdRate.dataset.label = 'Rate ($)';
      const rateInput = document.createElement('input');
      rateInput.type = 'number';
      rateInput.min = '0';
      rateInput.step = '0.01';
      rateInput.className = 'fd-li-input w-full text-right font-mono text-mono-sm tabular-nums';
      rateInput.setAttribute('aria-label', 'Unit rate');
      rateInput.value = String(item.unit_rate != null ? item.unit_rate : 0);
      tdRate.appendChild(rateInput);
      tr.appendChild(tdRate);

      // 6. Taxable checkbox
      const tdTax = document.createElement('td');
      tdTax.className = 'fd-li-cell-tax py-xs px-xs text-center';
      tdTax.dataset.label = 'Tax';
      const taxLabel = document.createElement('label');
      taxLabel.className = 'fd-li-tax-pill';
      const taxChk = document.createElement('input');
      taxChk.type = 'checkbox';
      taxChk.className = 'w-4 h-4 rounded bg-surface-container border-outline-variant text-primary cursor-pointer focus:ring-0';
      taxChk.setAttribute('aria-label', 'Taxable');
      taxChk.checked = item.taxable !== false;
      taxChk.addEventListener('change', function () {
        item.taxable = taxChk.checked;
        commitQuoteToServer(true);
      });
      const taxText = document.createElement('span');
      taxText.className = 'fd-li-tax-label';
      taxText.textContent = 'Tax';
      taxLabel.appendChild(taxChk);
      taxLabel.appendChild(taxText);
      tdTax.appendChild(taxLabel);
      tr.appendChild(tdTax);

      // 7. Total cell
      const tdTotal = document.createElement('td');
      tdTotal.className = 'fd-li-cell-total py-xs px-sm text-right font-mono text-mono-sm text-on-surface font-semibold tabular-nums';
      tdTotal.dataset.label = 'Total';
      const updateRowTotal = function () {
        const lt = Math.round(Math.max(0, Number(item.quantity) || 0) * Math.max(0, Number(item.unit_rate) || 0) * 100) / 100;
        item.line_total = lt;
        tdTotal.textContent = fmtUsd(lt, 2);
      };
      updateRowTotal();
      tr.appendChild(tdTotal);

      qtyInput.addEventListener('input', function () {
        item.quantity = Math.max(0, parseFloat(qtyInput.value) || 0);
        updateRowTotal();
        commitQuoteToServer(false);
      });
      qtyInput.addEventListener('blur', function () { commitQuoteToServer(true); });
      unitInput.addEventListener('input', function () {
        item.unit_label = unitInput.value;
        commitQuoteToServer(false);
      });
      unitInput.addEventListener('blur', function () { commitQuoteToServer(true); });
      rateInput.addEventListener('input', function () {
        item.unit_rate = Math.max(0, parseFloat(rateInput.value) || 0);
        updateRowTotal();
        commitQuoteToServer(false);
      });
      rateInput.addEventListener('blur', function () { commitQuoteToServer(true); });

      // 8. Delete button
      const tdDel = document.createElement('td');
      tdDel.className = 'fd-li-cell-del py-xs px-xs text-center';
      tdDel.dataset.label = 'Delete';
      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'fd-li-delete-btn text-on-surface-variant hover:text-error cursor-pointer p-0.5 transition-colors';
      delBtn.setAttribute('aria-label', 'Delete line item');
      const delIcon = document.createElement('span');
      delIcon.className = 'material-symbols-outlined text-body-sm';
      delIcon.setAttribute('aria-hidden', 'true');
      delIcon.textContent = 'delete';
      delBtn.appendChild(delIcon);
      delBtn.addEventListener('click', function () {
        const removedIdx = idx;
        const removedItem = Object.assign({}, workingItems[removedIdx]);
        const deletedMatterId = activeMatterId();
        const itemLabel = String(removedItem.title || 'line item').trim() || 'line item';
        workingItems.splice(removedIdx, 1);
        renderTable();
        commitQuoteToServer(true, 'Removed quote line item');
        let undone = false;
        showToast('Removed "' + itemLabel + '"', 'hold', {
          duration: 6500,
          actionLabel: 'Undo',
          onAction: function () {
            if (undone) return;
            undone = true;
            if (activeMatterId() !== deletedMatterId) return;
            const restoreIdx = Math.min(removedIdx, workingItems.length);
            workingItems.splice(restoreIdx, 0, removedItem);
            renderTable();
            commitQuoteToServer(true, 'Restored quote line item');
          }
        });
      });
      tdDel.appendChild(delBtn);
      tr.appendChild(tdDel);

      tbody.appendChild(tr);
    });
  }

  window.__fdSyncStage03Builder = function (state) {
    if (!state) return;
    if (!isOptimisticRefresh) {
      lastConfirmedState = cloneQuoteState(state);
    }
    syncCommercialInputsFromState(state);
    const sig = JSON.stringify(state.quote_line_items || []);
    if (sig !== lastHydratedSignature) {
      workingItems = resolveInitialItems(state);
      lastHydratedSignature = sig;
      renderTable();
    }
  };

  window.__fdFlushStage03Quote = function () {
    commitQuoteToServer(true);
  };

  const addBtn = document.getElementById('fd-add-line-item-btn');
  if (addBtn) {
    addBtn.addEventListener('click', function () {
      workingItems.push({
        title: 'Custom Line Item',
        category: 'Services',
        quantity: 1,
        unit_label: 'hrs',
        unit_rate: 100,
        taxable: true
      });
      renderTable();
      commitQuoteToServer(true, 'Added custom quote line item');
      const inputs = tbody.querySelectorAll('tr:last-child input[type="text"]');
      if (inputs[0]) {
        inputs[0].focus();
        inputs[0].select();
      }
    });
  }

  const resetBtn = document.getElementById('fd-reset-defaults-btn');
  if (resetBtn) {
    resetBtn.addEventListener('click', function () {
      const s = loadState();
      const ent = s.entity || 'SpatialOps';
      openConfirmModal({
        id: 'fd-reset-defaults-modal',
        title: 'Reset Line Items to Defaults?',
        message: 'Replace all current Stage 03 quote line items with ' + ent + ' default items? Unsaved custom edits will be overwritten.',
        confirmLabel: 'Reset Defaults',
        cancelLabel: 'Cancel',
        tone: 'error',
        triggerEl: resetBtn
      }).then(function (confirmed) {
        if (!confirmed) return;
        function runResetDefaults() {
          if (persistTimer) {
            clearTimeout(persistTimer);
            persistTimer = null;
          }
          ensureConfirmedSnapshot();
          const seq = ++quoteRequestSeq;
          resetBtn.disabled = true;
          apiFetch('/api/stage03m1/quote', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: activeMatterId(), entity: ent, reset_defaults: true })
          })
            .then(function (res) {
              resetBtn.disabled = false;
              if (seq !== quoteRequestSeq) return;
              if (res && res.queued === true) {
                workingItems = buildEntityDefaultLineItems(ent);
                const built = buildPayload('Reset line items to ' + ent + ' defaults');
                const nextLocal = saveLocalOnly(
                  Object.assign({}, built.draftState, {
                    full_value_usd: built.totals.subtotal,
                    overhead_floor_usd: built.totals.floor,
                    quote_usd: built.totals.net_total,
                    quote_totals: built.totals
                  })
                );
                lastHydratedSignature = JSON.stringify(nextLocal.quote_line_items || []);
                renderTable();
                isOptimisticRefresh = true;
                try {
                  refreshStage03PricingUI(nextLocal);
                } finally {
                  isOptimisticRefresh = false;
                }
                showToast(res.errorMessage || ('Offline · reset to ' + ent + ' defaults queued for sync'), 'hold');
                return;
              }
              if (!res || !res.ok || !res.data || !res.data.state) {
                restoreConfirmedQuoteState();
                showToast('Failed to reset defaults: ' + ((res && res.errorMessage) || 'Request failed'), 'error', {
                  actionLabel: 'Retry',
                  onAction: runResetDefaults
                });
                return;
              }
              const merged = applyServerStateLocal(res.data.state);
              lastConfirmedState = cloneQuoteState(merged);
              workingItems = resolveInitialItems(merged);
              lastHydratedSignature = JSON.stringify(merged.quote_line_items || []);
              renderTable();
              refreshStage03PricingUI(merged);
              showToast('Reset line items to ' + ent + ' defaults', 'ok');
            })
            .catch(function (err) {
              resetBtn.disabled = false;
              if (seq !== quoteRequestSeq) return;
              restoreConfirmedQuoteState();
              showToast('Failed to reset defaults: ' + ((err && err.message) || 'Request failed'), 'error', {
                actionLabel: 'Retry',
                onAction: runResetDefaults
              });
            });
        }
        runResetDefaults();
      });
    });
  }

  const estBtn = document.getElementById('fd-ollama-estimate-btn');
  if (estBtn) {
    estBtn.addEventListener('click', function () {
      const s = loadState();
      withPendingButton(estBtn, {
        pendingLabel: 'Estimating…',
        toastMessage: 'Estimating line items from scope via local Ollama…'
      }, function () {
        return apiFetch('/api/stage03m1/estimate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            matter_id: activeMatterId(),
            entity: s.entity || 'SpatialOps',
            pricing_tier: s.pricing_tier || 'PARTNER_25',
            content: s.intake_summary || s.nickname || ''
          })
        })
          .then(function (resp) {
            const res = resp && resp.ok ? resp.data : null;
            if (!res) {
              showToast((resp && resp.errorMessage) || 'Estimator returned no data', 'hold');
              return;
            }
            const nextState = (res.state && typeof res.state === 'object') ? applyServerStateLocal(res.state) : saveLocalOnly({
              full_value_usd: res.full_value_usd,
              overhead_floor_usd: res.overhead_floor_usd,
              quote_usd: res.quote_usd,
              quote_breakdown: JSON.stringify(res.inputs),
              quote_line_items: res.line_items || buildEntityDefaultLineItems(s.entity || 'SpatialOps', res.inputs)
            });
            workingItems = resolveInitialItems(nextState);
            lastConfirmedState = cloneQuoteState(nextState);
            lastHydratedSignature = JSON.stringify(nextState.quote_line_items || []);
            renderTable();
            refreshStage03PricingUI(nextState);
            showToast('Populated ' + workingItems.length + ' line items (' + res.source + ' · ' + fmtUsd(res.full_value_usd, 2) + ')', 'ok');
          })
          .catch(function () {
            showToast('Estimator unreachable', 'hold');
          });
      });
    });
  }

  const tierCodeMap = { 'FULL': 'FULL', 'PARTNER': 'PARTNER_25', 'FF': 'FF_50', 'OVERHEAD': 'OVERHEAD_FLOOR' };
  document.querySelectorAll('.tier-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      const code = tierCodeMap[btn.dataset.tier] || 'PARTNER_25';
      saveLocalOnly({ pricing_tier: code });
      commitQuoteToServer(true, '03-M1 tier set to ' + code);
    });
  });

  const pilotSwitch = document.getElementById('m1-pilot-zero');
  if (pilotSwitch) {
    pilotSwitch.addEventListener('click', function () {
      const currentlyOn = pilotSwitch.getAttribute('aria-checked') === 'true';
      const nextCode = currentlyOn ? 'PARTNER_25' : 'PILOT_ZERO';
      saveLocalOnly({ pricing_tier: nextCode });
      commitQuoteToServer(true, nextCode === 'PILOT_ZERO' ? '03-M1 PILOT-ZERO ($0.00) engaged' : '03-M1 PILOT-ZERO disengaged');
    });
  }

  ['fd-bill-name', 'fd-bill-company', 'fd-bill-email', 'fd-bill-address', 'fd-tax-rate', 'fd-deposit-value'].forEach(function (id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', function () { commitQuoteToServer(false); });
    el.addEventListener('blur', function () { commitQuoteToServer(true); });
  });

  ['fd-tax-exempt', 'fd-deposit-type', 'fd-payment-terms', 'fd-issue-date', 'fd-due-date'].forEach(function (id) {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('change', function () {
      if (id === 'fd-tax-exempt') {
        const taxIn = document.getElementById('fd-tax-rate');
        if (taxIn) taxIn.disabled = el.checked;
      }
      if (id === 'fd-payment-terms') {
        const dueEl = document.getElementById('fd-due-date');
        if (dueEl) dueEl.readOnly = (el.value !== 'Custom');
      }
      commitQuoteToServer(true);
    });
  });

  const initState = loadState();
  lastConfirmedState = cloneQuoteState(initState);
  syncCommercialInputsFromState(initState);
  workingItems = resolveInitialItems(initState);
  lastHydratedSignature = JSON.stringify(initState.quote_line_items || []);
  renderTable();
  refreshStage03PricingUI(initState);
  mountStage03MobileAccordion();
}

function mountStage03MobileAccordion() {
  const headers = document.querySelectorAll('.fd-step-card-header[aria-controls]');
  if (!headers.length) return;
  headers.forEach(function (btn) {
    if (btn.dataset.fdAccordionWired === 'true') return;
    btn.dataset.fdAccordionWired = 'true';
    btn.addEventListener('click', function () {
      const bodyId = btn.getAttribute('aria-controls');
      const body = bodyId ? document.getElementById(bodyId) : null;
      if (!body) return;
      const nextExpanded = btn.getAttribute('aria-expanded') !== 'true';
      btn.setAttribute('aria-expanded', String(nextExpanded));
      body.dataset.collapsed = nextExpanded ? 'false' : 'true';
      const titleEl = btn.querySelector('.fd-step-card-title');
      if (typeof window.announceStatus === 'function' && titleEl) {
        window.announceStatus(titleEl.textContent.trim() + (nextExpanded ? ' expanded' : ' collapsed'));
      }
    });
  });
}

function mountStage03ModeSwitcher() {
  if (!window.location.pathname.includes('stage_03_rev_invoicer_mode_1_mode_2')) return;
  const tabM1 = document.getElementById('stage03-tab-m1');
  const tabM2 = document.getElementById('stage03-tab-m2');
  const panelM1 = document.getElementById('mode-1');
  const panelM2 = document.getElementById('mode-2');
  if (!tabM1 || !tabM2 || !panelM1 || !panelM2 || tabM1.dataset.fdModeWired) return;

  tabM1.dataset.fdModeWired = 'true';
  tabM2.dataset.fdModeWired = 'true';

  function applyActiveMode(mode, updateHistory) {
    const active = mode === '2' ? '2' : '1';
    const isM1 = active === '1';

    panelM1.hidden = !isM1;
    panelM2.hidden = isM1;
    const stickyBar = document.getElementById('fd-s03-sticky-bar');
    if (stickyBar) {
      stickyBar.hidden = !isM1;
    }
    if (document.body) {
      document.body.classList.toggle('fd-has-sticky-bar', isM1);
    }

    tabM1.setAttribute('aria-selected', String(isM1));
    tabM2.setAttribute('aria-selected', String(!isM1));
    tabM1.tabIndex = isM1 ? 0 : -1;
    tabM2.tabIndex = isM1 ? -1 : 0;

    tabM1.classList.toggle('fd-s03-tab-active', isM1);
    tabM2.classList.toggle('fd-s03-tab-active', !isM1);

    if (updateHistory && window.history && typeof window.history.pushState === 'function') {
      const baseRoute = isM1 ? STAGE_ROUTES['03-m1'] : STAGE_ROUTES['03-m2'];
      const targetUrl = typeof buildMatterUrl === 'function' ? buildMatterUrl(baseRoute) : baseRoute;
      const currentUrl = (window.location.pathname || '') + (window.location.search || '') + (window.location.hash || '');
      if (currentUrl !== targetUrl) {
        window.history.pushState({ stage03Mode: active }, '', targetUrl);
      }
    }

    try {
      saveLocalOnly({ lastRoute: isM1 ? STAGE_ROUTES['03-m1'] : STAGE_ROUTES['03-m2'] });
    } catch (_) { console.warn('[flightdeck]', _); }

    if (typeof refreshStepperVisuals === 'function') {
      refreshStepperVisuals(loadState());
    }
    if (typeof refreshStage03Mode2GateUI === 'function') {
      refreshStage03Mode2GateUI(loadState());
    }
  }

  // Normalize legacy #mode-1 / #mode-2 hash bookmarks into ?mode=1 / ?mode=2 without fragment scroll
  const initialMode = typeof detectStage03Mode === 'function' ? detectStage03Mode() : '1';
  if (window.location.hash === '#mode-1' || window.location.hash === '#mode-2') {
    const baseClean = initialMode === '2' ? STAGE_ROUTES['03-m2'] : STAGE_ROUTES['03-m1'];
    const cleanUrl = typeof buildMatterUrl === 'function' ? buildMatterUrl(baseClean) : baseClean;
    if (window.history && typeof window.history.replaceState === 'function') {
      window.history.replaceState({ stage03Mode: initialMode }, '', cleanUrl);
    }
    if (typeof window.scrollTo === 'function') {
      window.scrollTo(0, 0);
    }
  }

  applyActiveMode(initialMode, false);

  tabM1.addEventListener('click', function () {
    applyActiveMode('1', true);
  });
  tabM2.addEventListener('click', function () {
    applyActiveMode('2', true);
  });

  [tabM1, tabM2].forEach(function (tab, idx) {
    tab.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const nextTab = idx === 0 ? tabM2 : tabM1;
        applyActiveMode(idx === 0 ? '2' : '1', true);
        nextTab.focus();
      }
    });
  });

  const nextStageLink = document.getElementById('stage03-m2-next-stage-link');
  if (nextStageLink && !nextStageLink.dataset.fdWired) {
    nextStageLink.dataset.fdWired = 'true';
    nextStageLink.addEventListener('click', function (e) {
      if (nextStageLink.dataset.targetStage === '03-m1') {
        e.preventDefault();
        applyActiveMode('1', true);
        if (typeof window.scrollTo === 'function') {
          window.scrollTo(0, 0);
        }
      }
    });
  }

  window.addEventListener('popstate', function () {
    applyActiveMode(typeof detectStage03Mode === 'function' ? detectStage03Mode() : '1', false);
  });
  window.addEventListener('hashchange', function () {
    const mode = typeof detectStage03Mode === 'function' ? detectStage03Mode() : '1';
    if (window.location.hash === '#mode-1' || window.location.hash === '#mode-2') {
      const cleanUrl = mode === '2' ? STAGE_ROUTES['03-m2'] : STAGE_ROUTES['03-m1'];
      if (window.history && typeof window.history.replaceState === 'function') {
        window.history.replaceState({ stage03Mode: mode }, '', cleanUrl);
      }
      if (typeof window.scrollTo === 'function') {
        window.scrollTo(0, 0);
      }
    }
    applyActiveMode(mode, false);
  });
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
        try {
          ta.select();
        } catch (err) {
          if (typeof console !== 'undefined' && console.warn) {
            console.warn('[flightdeck-stages] Unable to select copy fallback text:', err);
          }
        }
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
      '<label for="fd-voice-prompt-box" class="block mt-sm font-label text-label-sm text-on-surface-variant">Live voice chat prompt</label>' +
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
      if (currentDisc && typeof clearDraft === 'function') {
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
    }
  });

  wrap.addEventListener('focusout', function (e) {
    if (!e.target || !e.target.classList || !e.target.classList.contains('fd-disc-answer')) return;
    if (discTracker && discTracker.isDirty()) {
      discTracker.flushSave();
    } else if (!discTracker && discoveryDirty) {
      saveState({
        discovery_json: JSON.stringify(buildDiscoverySnapshot())
      });
    } else if (typeof hasPendingOutbox === 'function' && hasPendingOutbox(activeMatterId()) && typeof flushOutbox === 'function') {
      flushOutbox(activeMatterId());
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
    const lockedRows = document.querySelectorAll('.fact-row[data-status="LOCKED"]').length;
    const openRows = document.querySelectorAll('.fact-row[data-status="OPEN"]').length;
    const lockedEl = document.getElementById('s01-metric-locked-count');
    const openEl = document.getElementById('s01-metric-open-count');
    if (lockedEl) lockedEl.textContent = lockedRows + ' Locked';
    if (openEl) openEl.textContent = openRows + ' Open';
    const filterOpen = document.getElementById('s01-filter-open');
    if (filterOpen) filterOpen.textContent = 'OPEN (' + openRows + ')';
    const filterLocked = document.getElementById('s01-filter-locked');
    if (filterLocked) filterLocked.textContent = 'LOCKED (' + lockedRows + ')';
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

  // Flush pending outbox entries before hydrating Stage 01 discovery from /api/state
  const mid = activeMatterId();
  function hydrateStage01Discovery() {
    if (!mid) return Promise.resolve();
    const statePromise = typeof fetchMatterState === 'function'
      ? fetchMatterState(mid)
      : apiFetch('/api/state?matter_id=' + encodeURIComponent(mid))
        .then(function (res) { return res && res.ok ? res.data : null; });
    return statePromise
      .then(function (remote) {
        if (!remote || (remote.matter_id && remote.matter_id !== activeMatterId())) return;
        const curMid = activeMatterId();
        const disc = parseLocalDiscovery(remote);
        lastServerDiscovery = disc;
        const pendingDisc = typeof hasPendingOutboxField === 'function' && hasPendingOutboxField(curMid, 'discovery_json');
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
          if (disc.questions && disc.questions.length && !hasActiveOrDirtyDiscoveryInput() && !pendingDisc) {
            saveLocalOnly({ discovery_json: remote.discovery_json });
            renderDiscovery(disc);
            fdClearDraftRecoveryBanner(wrap);
            maybeShowStage01DraftBanner(disc);
          } else if (!hasActiveOrDirtyDiscoveryInput() && !pendingDisc) {
            maybeShowStage01DraftBanner(disc);
          }
        }
        if (remote.gates && remote.gates['01'] === 'SPECS_LOCKED') {
          markStage01FactsLocked();
        }
      })
      .catch(function (err) { console.warn("[flightdeck]", err); });
  }

  const activeBootSync = typeof getMatterBootSync === 'function' ? getMatterBootSync(mid) : null;
  if (activeBootSync) {
    activeBootSync.then(function (syncRes) {
      if (syncRes && syncRes.conflicted) return;
      return hydrateStage01Discovery();
    }, hydrateStage01Discovery);
  } else if (typeof hasPendingOutbox === 'function' && hasPendingOutbox(mid) && typeof flushOutbox === 'function') {
    flushOutbox(mid).then(hydrateStage01Discovery, hydrateStage01Discovery);
  } else {
    hydrateStage01Discovery();
  }

  document.getElementById('fd-s01-gen-btn').addEventListener('click', function () {
    const btn = this;
    const genMatter = activeMatterId();
    const s = loadState();
    withPendingButton(btn, {
      pendingLabel: 'Generating Specs…',
      toastMessage: 'Generating tailored discovery questions via local Ollama…'
    }, function () {
      return apiFetch('/api/stage01/discover', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: genMatter, brief: s.intake_summary || s.nickname || '' })
      })
        .then(function (resp) {
          const res = resp && resp.ok ? resp.data : null;
          if (!res || !res.questions) {
            showToast((resp && resp.errorMessage) || 'Discovery generation failed', 'hold');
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
          if (res.state && typeof res.state === 'object') {
            applyServerStateLocal(Object.assign({}, res.state, { discovery_json: JSON.stringify(payload) }));
          } else {
            saveLocalOnly({ discovery_json: JSON.stringify(payload) });
          }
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
      return apiFetch('/api/stage01/lock_specs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: lockingMatter, questions: qs, voice_prompt: vp, notes: notes })
      })
        .then(function (resp) {
          if (!resp || !resp.ok) {
            if (discTracker) discTracker.setStatus('offline');
            showToast((resp && resp.errorMessage) || 'Failed to lock specs', 'hold');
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
          const lockData = resp.data || {};
          if (lockData.state && typeof lockData.state === 'object') {
            applyServerStateLocal(Object.assign({}, lockData.state, {
              discovery_json: JSON.stringify(lockedPayload),
              gates: Object.assign({}, lockData.state.gates || {}, { '01': 'SPECS_LOCKED' })
            }));
          } else {
            saveLocalOnly({
              discovery_json: JSON.stringify(lockedPayload),
              gates: { '01': 'SPECS_LOCKED' }
            });
          }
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

function hydrateStage01Telemetry(state) {
  if (!window.location.pathname.includes('stage_01_build_solution_planner_01b')) return;
  const s = state || loadState();
  const gates = (s && s.gates) || {};
  const gate01 = String(gates['01'] || 'PENDING').toUpperCase();
  const gate01b = String(gates['01b'] || '').toUpperCase();

  const mid = s && s.matter_id ? String(s.matter_id).trim() : '';
  let lockedCount = 0;
  let openCount = 0;
  let discoveryQuestions = [];
  if (mid && s && s.discovery_json) {
    try {
      const parsed = typeof s.discovery_json === 'string' ? JSON.parse(s.discovery_json) : s.discovery_json;
      const qs = Array.isArray(parsed && parsed.questions) ? parsed.questions : [];
      discoveryQuestions = qs;
      qs.forEach(function (q) {
        if (q && String(q.answer || '').trim()) lockedCount += 1;
        else openCount += 1;
      });
    } catch (err) {
      console.warn('[flightdeck] unable to parse discovery_json for Stage 01 telemetry:', err);
    }
  }

  const ledgerList = document.getElementById('s01-fact-ledger-list') || document.querySelector('section[aria-label="Locked and Open Fact Ledger"] > div.flex.flex-col');
  if (ledgerList) {
    ledgerList.textContent = '';
    if (!mid || discoveryQuestions.length === 0) {
      const emptyEl = document.createElement('div');
      emptyEl.id = 's01-fact-ledger-empty';
      emptyEl.className = 'p-lg rounded bg-surface border border-outline-variant flex flex-col items-center justify-center text-center gap-xs';
      const titleSpan = document.createElement('span');
      titleSpan.className = 'font-label text-label-lg text-on-surface';
      titleSpan.textContent = 'No scope facts locked yet';
      const subSpan = document.createElement('span');
      subSpan.className = 'font-mono text-mono-sm text-on-surface-variant';
      subSpan.textContent = mid
        ? 'Run discovery or add specs to populate the Scope & Fact Ledger.'
        : 'Create or select an active matter and run discovery to populate the Scope & Fact Ledger.';
      emptyEl.appendChild(titleSpan);
      emptyEl.appendChild(subSpan);
      ledgerList.appendChild(emptyEl);
    } else {
      const activeFilterBtn = document.querySelector('.fact-filter[aria-pressed="true"]');
      const activeFilter = (activeFilterBtn && activeFilterBtn.dataset.filter) || 'ALL';
      discoveryQuestions.forEach(function (q, idx) {
        const answer = q && String(q.answer || '').trim();
        const isLockedFact = Boolean(answer);
        const status = isLockedFact ? 'LOCKED' : 'OPEN';
        const row = document.createElement('div');
        row.dataset.status = status;
        row.className = 'fact-row p-md rounded bg-surface border ' + (isLockedFact ? 'border-outline-variant' : 'border-warning') + ' flex items-center justify-between gap-md';
        row.hidden = activeFilter !== 'ALL' && activeFilter !== status;
        const left = document.createElement('div');
        left.className = 'flex flex-col gap-xs';
        const titleEl = document.createElement('span');
        titleEl.className = 'font-label text-label-lg text-on-surface';
        titleEl.textContent = String((q && (q.question || q.title || q.text)) || ('Scope Item ' + (idx + 1)));
        const metaEl = document.createElement('span');
        metaEl.className = 'font-mono text-mono-sm ' + (isLockedFact ? 'text-tertiary' : 'text-on-surface-variant');
        const factId = String((q && q.id) || ('FACT-' + String(idx + 1).padStart(3, '0')));
        metaEl.textContent = isLockedFact ? (factId + ' · ' + answer) : (factId + ' · Awaiting specification');
        left.appendChild(titleEl);
        left.appendChild(metaEl);
        const badge = document.createElement('span');
        badge.className = isLockedFact
          ? 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary shrink-0'
          : 'font-mono text-mono-sm px-sm py-xs rounded bg-surface-container text-warning border border-warning shrink-0';
        badge.textContent = status;
        row.appendChild(left);
        row.appendChild(badge);
        ledgerList.appendChild(row);
      });
    }
  }

  const lockedEl = document.getElementById('s01-metric-locked-count');
  const lockedSubEl = document.getElementById('s01-metric-locked-sub');
  if (lockedEl) lockedEl.textContent = lockedCount + ' Locked';
  if (lockedSubEl) {
    const isLocked = gate01 === 'PREWORK_LOCKED' || gate01 === 'LOCKED' || gate01 === 'SPECS_LOCKED' || gate01 === 'APPROVED';
    lockedSubEl.textContent = isLocked ? 'PRE-WORK LOCKED' : (lockedCount > 0 ? 'SCOPE BASELINE SET' : 'PENDING');
    lockedSubEl.className = 'font-mono text-mono-sm ' + (isLocked || lockedCount > 0 ? 'text-success' : 'text-on-surface-variant');
  }

  const openEl = document.getElementById('s01-metric-open-count');
  const openSubEl = document.getElementById('s01-metric-open-sub');
  if (openEl) openEl.textContent = openCount + ' Open';
  if (openSubEl) {
    openSubEl.textContent = openCount > 0 ? 'RESOLVE OR WAIVE' : 'PENDING';
    openSubEl.className = 'font-mono text-mono-sm ' + (openCount > 0 ? 'text-warning' : 'text-on-surface-variant');
  }

  const filterOpen = document.getElementById('s01-filter-open');
  if (filterOpen) filterOpen.textContent = 'OPEN (' + openCount + ')';
  const filterLocked = document.getElementById('s01-filter-locked');
  if (filterLocked) filterLocked.textContent = 'LOCKED (' + lockedCount + ')';

  const voiceEl = document.getElementById('voice-metric-state');
  if (voiceEl) {
    if (gate01 === 'FACTS_EXTRACTED') {
      voiceEl.textContent = 'Extracted';
    } else if (s && s.discovery_json && String(s.discovery_json).includes('"notes"')) {
      voiceEl.textContent = 'Notes Saved';
    } else {
      voiceEl.textContent = 'Not Run';
    }
  }

  const momScoreEl = document.getElementById('s01-metric-mom-score');
  const momVerdictEl = document.getElementById('s01-metric-mom-verdict');
  const momBadgeEl = document.getElementById('s01-mom-badge');
  const momWeightedEl = document.getElementById('s01-mom-weighted');
  const scoreVal = s && s.viability_score != null && s.viability_score !== '' ? Number(s.viability_score) : null;
  const hasScore = scoreVal != null && !isNaN(scoreVal);
  const scoreText = hasScore ? (scoreVal.toFixed(1) + ' / 100') : '— / 100';
  if (momScoreEl) momScoreEl.textContent = scoreText;
  if (momWeightedEl) momWeightedEl.textContent = scoreText;
  const verdictText = hasScore ? (gate01b && gate01b !== 'PENDING' ? gate01b : 'SCORED').replace(/_/g, ' ') : 'NOT RUN';
  if (momVerdictEl) {
    momVerdictEl.textContent = verdictText;
    momVerdictEl.className = 'font-mono text-mono-sm ' + (
      verdictText.includes('PASS') ? 'text-success' : (verdictText.includes('HOLD') ? 'text-warning' : 'text-on-surface-variant')
    );
  }
  if (momBadgeEl) {
    if (hasScore) {
      momBadgeEl.textContent = scoreText + ' · ' + verdictText;
      momBadgeEl.className = 'font-mono text-mono-sm px-sm py-xs rounded border tabular-nums ' + (
        verdictText.includes('HOLD')
          ? 'bg-secondary-container text-on-secondary-container border-secondary'
          : 'bg-tertiary-container text-on-tertiary-container border-tertiary'
      );
    } else {
      momBadgeEl.textContent = 'NOT RUN · PENDING';
      momBadgeEl.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-surface-container text-on-surface-variant border border-outline-variant tabular-nums';
    }
  }
  const vf = s && s.viability_factors && typeof s.viability_factors === 'object' ? s.viability_factors : null;
  [['s01-mom-margin', 'margin'], ['s01-mom-repeatability', 'repeatability'], ['s01-mom-speed', 'speed']].forEach(function (pair) {
    const el = document.getElementById(pair[0]);
    if (el && document.activeElement !== el) el.value = (vf && vf[pair[1]] != null) ? String(vf[pair[1]]) : '';
  });
  const momBtn = document.getElementById('s01-mom-run-btn');
  if (momBtn && momBtn.getAttribute('aria-busy') !== 'true') momBtn.disabled = Boolean(s && s.frozenRelease);

  const lockSwitch = document.getElementById('planner-lock-switch');
  if (lockSwitch) {
    const isLocked = gate01 === 'PREWORK_LOCKED' || gate01 === 'LOCKED' || gate01 === 'SPECS_LOCKED' || gate01 === 'APPROVED';
    lockSwitch.setAttribute('aria-checked', String(isLocked));
    const thumb = lockSwitch.querySelector('.switch-thumb');
    if (isLocked) {
      lockSwitch.classList.remove('bg-surface-container', 'border-outline-variant');
      lockSwitch.classList.add('bg-primary-container', 'border-primary');
      if (thumb) {
        thumb.classList.remove('bg-outline', 'translate-x-0.5');
        thumb.classList.add('bg-primary', 'translate-x-5');
      }
    } else {
      lockSwitch.classList.add('bg-surface-container', 'border-outline-variant');
      lockSwitch.classList.remove('bg-primary-container', 'border-primary');
      if (thumb) {
        thumb.classList.add('bg-outline', 'translate-x-0.5');
        thumb.classList.remove('bg-primary', 'translate-x-5');
      }
    }
  }
}

function hydrateStage02Telemetry(state) {
  if (!window.location.pathname.includes('stage_02_build_doc_executor_02b')) return;
  const s = state || loadState();
  const mid = s && s.matter_id ? String(s.matter_id).trim() : '';
  const gates = (s && s.gates) || {};
  const g03m1 = String(gates['03-m1'] || 'UNAPPROVED').toUpperCase();
  const g02c = String(gates['02c'] || 'PENDING').toUpperCase();
  const p = resolveMatterPricing(s);
  const quoteApproved = Boolean(mid && g03m1 === 'APPROVED');

  const parityPill = document.getElementById('s02-parity-pill');
  if (parityPill) {
    parityPill.textContent = quoteApproved ? 'PARITY: LOCKED' : 'PARITY: PENDING';
    parityPill.className = quoteApproved
      ? 'font-mono text-mono-sm px-md py-xs rounded bg-primary-container text-on-primary-container border border-primary'
      : 'font-mono text-mono-sm px-md py-xs rounded bg-surface-container text-on-surface-variant border border-outline-variant';
  }

  const qaPill = document.getElementById('s02-qa-pill');
  const qaPillText = document.getElementById('s02-qa-pill-text');
  if (qaPill && qaPillText) {
    const isPass = g02c === 'PASS' || g02c === 'APPROVED';
    const isHold = g02c.includes('HOLD') || g02c.includes('FAIL') || g02c.includes('ERR');
    qaPillText.textContent = '02c COLAB QA: ' + (isPass ? 'PASS' : (isHold ? 'HOLD' : 'PENDING'));
    qaPill.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-surface-container border font-mono text-mono-sm hover:border-primary transition-colors duration-state-change ease-state-change ' + (
      isPass ? 'text-success border-primary' : (isHold ? 'text-warning border-secondary' : 'text-on-surface-variant border-outline-variant')
    );
  }

  const parityMetric = document.getElementById('s02-metric-parity');
  const paritySub = document.getElementById('s02-metric-parity-sub');
  if (parityMetric) parityMetric.textContent = quoteApproved ? 'Locked' : 'Pending';
  if (paritySub) paritySub.textContent = quoteApproved ? ('03-M1 LOCK: ' + fmtUsd(p.due, 2)) : '03-M1 LOCK: PENDING';

  const dossierMetric = document.getElementById('s02-metric-dossier');
  if (dossierMetric) {
    dossierMetric.textContent = !mid ? 'Pending' : (s.isolated ? 'Active · Isolated' : 'Internal');
  }

  const qaStatus = document.getElementById('s02-metric-qa-status');
  const qaSub = document.getElementById('s02-metric-qa-sub');
  if (qaStatus && qaSub) {
    const isPass = g02c === 'PASS' || g02c === 'APPROVED';
    const isHold = g02c.includes('HOLD') || g02c.includes('FAIL') || g02c.includes('ERR');
    qaStatus.textContent = isPass ? 'Typst 0.15.1 Verified' : (isHold ? 'QA Hold' : 'Pending');
    qaSub.textContent = isPass ? 'COLAB QA: PASS' : (isHold ? 'COLAB QA: HOLD' : 'COLAB QA: NOT RUN');
    qaSub.className = 'font-mono text-mono-sm ' + (
      isPass ? 'text-success' : (isHold ? 'text-warning' : 'text-on-surface-variant')
    );
  }

  const parityHeld = String(gates['02'] || '').trim().toUpperCase() === 'PARITY_HOLD';
  const guardBadge = document.getElementById('stage02-parity-guard-badge') || document.getElementById('s02-parity-guard-badge');
  const guardDesc = document.getElementById('stage02-parity-guard-copy') || document.getElementById('s02-parity-guard-desc');
  if (!parityHeld) {
    if (guardBadge) {
      guardBadge.textContent = quoteApproved ? 'LOCKED' : 'PENDING';
      guardBadge.className = 'font-mono text-mono-sm ' + (quoteApproved ? 'text-success' : 'text-on-surface-variant');
    }
    if (guardDesc) {
      guardDesc.textContent = quoteApproved
        ? ('Deliverables align with locked 03-M1 ' + p.tierLabel + ' quote (' + fmtUsd(p.due, 2) + ').')
        : 'Awaiting 03-M1 quote lock and Stage 02c compile verification.';
    }
  }
}

function hydrateStage02cTelemetry(state, compileResult) {
  if (!window.location.pathname.includes('stage_02c_pre_compile_qa_colab_status')) return;
  const s = state || loadState();
  const mid = s && s.matter_id ? String(s.matter_id).trim() : '';
  const gates = (s && s.gates) || {};
  const g03m1 = String(gates['03-m1'] || 'UNAPPROVED').toUpperCase();
  const g02c = String(gates['02c'] || 'PENDING').toUpperCase();
  const p = resolveMatterPricing(s);
  const quoteApproved = Boolean(mid && g03m1 === 'APPROVED');

  const compileSummaryEl = document.getElementById('s02c-compile-summary');
  if (compileSummaryEl) {
    if (compileResult && typeof compileResult === 'object') {
      const dur = compileResult.duration_sec != null ? (Number(compileResult.duration_sec).toFixed(2) + 's') : null;
      const errCount = compileResult.status === 'PASS' ? (Number(compileResult.warning_count) || 0) : 1;
      if (compileResult.status === 'PASS') {
        compileSummaryEl.textContent = 'COMPILE: ' + (dur || 'OK') + ' · ' + errCount + (errCount === 1 && compileResult.warning_count ? ' WARN' : ' ERR');
        compileSummaryEl.className = 'font-mono text-mono-sm text-success tabular-nums';
      } else {
        compileSummaryEl.textContent = 'COMPILE: ' + (dur ? (dur + ' · ') : '') + 'HOLD';
        compileSummaryEl.className = 'font-mono text-mono-sm text-warning tabular-nums';
      }
    } else if (mid && (g02c === 'PASS' || g02c === 'APPROVED')) {
      compileSummaryEl.textContent = 'COMPILED · PASS';
      compileSummaryEl.className = 'font-mono text-mono-sm text-success tabular-nums';
    } else if (mid && (g02c.includes('HOLD') || g02c.includes('FAIL'))) {
      compileSummaryEl.textContent = 'LAST RUN: HOLD';
      compileSummaryEl.className = 'font-mono text-mono-sm text-warning tabular-nums';
    } else {
      compileSummaryEl.textContent = 'NOT RUN YET';
      compileSummaryEl.className = 'font-mono text-mono-sm text-on-surface-variant tabular-nums';
    }
  }

  const parityStatusEl = document.getElementById('s02c-parity-status');
  const paritySubEl = document.getElementById('s02c-parity-sub');
  if (parityStatusEl) parityStatusEl.textContent = quoteApproved ? 'Locked' : 'Pending';
  if (paritySubEl) {
    paritySubEl.textContent = quoteApproved
      ? ('QUOTE: ' + fmtUsd(p.due, 2) + ' (' + p.tierLabel + ')')
      : 'NO QUOTE LOCKED';
    paritySubEl.className = 'font-mono text-mono-sm tabular-nums ' + (quoteApproved ? 'text-tertiary' : 'text-on-surface-variant');
  }

  const isoStatusEl = document.getElementById('s02c-isolation-status');
  const isoBadgeEl = document.getElementById('s02c-isolation-badge');
  if (isoStatusEl) {
    isoStatusEl.textContent = !mid ? 'Awaiting Matter' : (s.isolated ? '02b Dossier Locked' : 'Internal Workspace');
  }
  if (isoBadgeEl) {
    isoBadgeEl.textContent = (!mid || s.isolated) ? 'SHARED RAG: BLOCKED' : 'SHARED RAG: ENABLED';
  }

  const checksSummaryEl = document.getElementById('s02c-checks-summary');
  const checkRows = document.querySelectorAll('[data-qa-check]');
  if (!checkRows.length) return;

  let checkMode = 'not_run';
  if (compileResult && typeof compileResult === 'object') {
    checkMode = compileResult.status === 'PASS' ? 'pass' : 'hold';
  } else if (mid && (g02c === 'PASS' || g02c === 'APPROVED')) {
    checkMode = 'pass';
  } else if (mid && (g02c.includes('HOLD') || g02c.includes('FAIL'))) {
    checkMode = 'hold';
  }

  const errText = compileResult && (compileResult.error || compileResult.message || compileResult.stdout)
    ? String(compileResult.error || compileResult.message || compileResult.stdout).toLowerCase()
    : '';

  let passedCount = 0;
  checkRows.forEach(function (row) {
    const key = row.dataset.qaCheck;
    const sub = row.querySelector('[data-qa-check-sub]');
    const badge = row.querySelector('[data-qa-check-badge]');
    if (!badge) return;

    if (checkMode === 'not_run') {
      badge.textContent = 'NOT RUN';
      badge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-surface-container text-on-surface-variant border border-outline-variant shrink-0';
      if (sub) sub.textContent = 'Run compile on an active matter to verify';
      return;
    }

    if (checkMode === 'pass') {
      passedCount += 1;
      badge.textContent = 'PASS';
      badge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary shrink-0';
      if (sub) {
        if (key === 'placeholder') sub.textContent = 'Zero outstanding TODOs or placeholder tokens';
        else if (key === 'images') sub.textContent = 'Embedded assets verified by Typst compiler';
        else if (key === 'drive_paths') sub.textContent = 'Zero raw /content/drive/MyDrive path leaks';
        else if (key === 'quote_parity') sub.textContent = quoteApproved ? (p.tierLabel + ' · ' + fmtUsd(p.due, 2) + ' verified') : 'Compiled with current matter pricing';
        else if (key === 'watermark') sub.textContent = s.isolated ? '[CLIENT-ISOLATED] boundary enforced' : 'INTERNAL classification applied';
      }
      return;
    }

    // HOLD / ERROR mode: mark specific failing check if identifiable, otherwise HOLD
    const failedThis =
      (key === 'placeholder' && (errText.includes('todo') || errText.includes('placeholder') || errText.includes('forbidden'))) ||
      (key === 'images' && (errText.includes('image') || errText.includes('resolution') || errText.includes('svg'))) ||
      (key === 'drive_paths' && (errText.includes('mydrive') || errText.includes('drive'))) ||
      (key === 'quote_parity' && (errText.includes('quote') || errText.includes('03-m1') || errText.includes('parity'))) ||
      (key === 'watermark' && (errText.includes('isolat') || errText.includes('watermark') || errText.includes('brand'))) ||
      !errText;

    if (failedThis) {
      badge.textContent = 'HOLD';
      badge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary shrink-0';
      if (sub) sub.textContent = 'Blocked during pre-compile QA — inspect compiler output';
    } else {
      badge.textContent = 'CHECKED';
      badge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-surface-container text-on-surface-variant border border-outline-variant shrink-0';
      if (sub) sub.textContent = 'Compile halted before full clearance';
    }
  });

  if (checksSummaryEl) {
    if (checkMode === 'pass') {
      checksSummaryEl.textContent = passedCount + ' / ' + checkRows.length + ' CLEARED';
      checksSummaryEl.className = 'font-mono text-mono-sm text-success tabular-nums';
    } else if (checkMode === 'hold') {
      checksSummaryEl.textContent = 'HOLD · REVIEW LOG';
      checksSummaryEl.className = 'font-mono text-mono-sm text-warning tabular-nums';
    } else {
      checksSummaryEl.textContent = '0 / ' + checkRows.length + ' CHECKED';
      checksSummaryEl.className = 'font-mono text-mono-sm text-on-surface-variant tabular-nums';
    }
  }
}

function hydrateStage04Telemetry(state) {
  if (!window.location.pathname.includes('stage_04_drive_catalog_architect')) return;
  const s = state || loadState();
  const mid = s && s.matter_id ? String(s.matter_id).trim() : '';
  const gates = (s && s.gates) || {};
  const g04 = String(gates['04'] || 'DRAFT_V1_1').toUpperCase();
  const rev = (s && s.revision) || 'v1.1';

  const routePathEl = document.getElementById('metric-route-path');
  if (routePathEl) routePathEl.textContent = mid ? (mid + '/') : '—';

  const toggle = document.getElementById('catalog-version-toggle');
  const toggleLabel = document.getElementById('catalog-version-label');
  if (toggle && toggleLabel) {
    const isMaster = g04.includes('MASTER') || g04.includes('COMMITTED');
    const mode = isMaster ? 'MASTER' : 'DRAFT';
    toggle.dataset.mode = mode;
    toggleLabel.textContent = 'CATALOG: ' + mode + ' ' + rev;
  }
}

function hydrateStage05Telemetry(state) {
  if (!window.location.pathname.includes('stage_05_self_improvement_architect')) return;
  const s = state || loadState();
  const mid = s && s.matter_id ? String(s.matter_id).trim() : '';
  const cachedByMatter = window.__fdLastRemoteTriageByMatter || {};
  const triage = (mid && Array.isArray(cachedByMatter[mid])) ? cachedByMatter[mid] : null;
  if (mid && triage && triage.length > 0 && typeof renderTriageStatusFromRemote === 'function') {
    renderTriageStatusFromRemote({
      matter_id: mid,
      triage: triage,
      revision: s.revision || 'v1.1',
      isolated: Boolean(s.isolated)
    });
    return;
  }
  const p1El = document.getElementById('stage05-p1-count');
  const p2El = document.getElementById('stage05-p2-count');
  const p3El = document.getElementById('stage05-p3-count');
  if (p1El) p1El.textContent = '0 OPEN';
  if (p2El) p2El.textContent = '0 QUEUED';
  if (p3El) p3El.textContent = '0 LOGGED';
  const queue = document.getElementById('stage05-triage-queue-list') || document.querySelector('section[aria-label="Triage Queue"] > div.flex.flex-col');
  if (queue) {
    queue.textContent = '';
    const emptyEl = document.createElement('div');
    emptyEl.id = 'stage05-triage-empty';
    emptyEl.className = 'p-lg rounded bg-surface border border-outline-variant flex flex-col items-center justify-center text-center gap-xs';
    const titleSpan = document.createElement('span');
    titleSpan.className = 'font-label text-label-lg text-on-surface';
    titleSpan.textContent = 'No triage items queued';
    const subSpan = document.createElement('span');
    subSpan.className = 'font-mono text-mono-sm text-on-surface-variant';
    subSpan.textContent = mid
      ? 'No P1–P3 triage items logged for ' + mid + ' yet.'
      : 'Select or create an active matter to inspect live P1–P3 triage items.';
    emptyEl.appendChild(titleSpan);
    emptyEl.appendChild(subSpan);
    queue.appendChild(emptyEl);
  }
}

function mountStageFlowNav() {
  if (isMainFlightDeckPath()) return;
  if (document.getElementById('fd-stage-flow-nav')) return;
  const currentView = detectCurrentViewKey();
  if (!currentView || currentView === 'landing' || currentView === 'rail') return;

  const prevKey = (typeof PREV_STAGE_MAP !== 'undefined' && PREV_STAGE_MAP[currentView]) || 'landing';
  const nextKey = (typeof NEXT_STAGE_MAP !== 'undefined' && NEXT_STAGE_MAP[currentView]) || 'rail';
  const activeMid = activeMatterId();

  function stageNavLabel(key) {
    if (key === 'landing') return 'Launchpad';
    if (key === 'rail') return 'Pipeline Rail';
    const found = Array.isArray(PIPELINE_STEPS) ? PIPELINE_STEPS.find(function (s) { return s.key === key; }) : null;
    return found ? found.label : ('Stage ' + String(key).toUpperCase());
  }

  const bar = document.createElement('nav');
  bar.id = 'fd-stage-flow-nav';
  bar.setAttribute('aria-label', 'Stage-to-stage navigation');
  bar.className = 'w-full px-3 md:px-2xl py-sm border-t border-outline-variant bg-surface-container-low flex flex-wrap items-center justify-between gap-sm font-mono text-mono-sm';

  const prevLink = document.createElement('a');
  prevLink.id = 'fd-stage-prev-link';
  prevLink.dataset.flowKey = prevKey;
  prevLink.href = buildMatterUrl(STAGE_ROUTES[prevKey] || STAGE_ROUTES.landing, activeMid);
  prevLink.className = 'inline-flex items-center gap-1.5 px-md py-xs rounded bg-surface border border-outline-variant text-on-surface-variant hover:border-primary hover:text-primary transition-colors';
  prevLink.textContent = '← Previous: ' + stageNavLabel(prevKey);

  const centerGroup = document.createElement('div');
  centerGroup.className = 'flex flex-wrap items-center gap-xs';

  const hubLink = document.createElement('a');
  hubLink.id = 'fd-stage-hub-link';
  hubLink.dataset.flowKey = 'landing';
  hubLink.href = buildMatterUrl(STAGE_ROUTES.landing, activeMid);
  hubLink.className = 'inline-flex items-center gap-1 px-sm py-xs rounded bg-surface border border-outline-variant text-on-surface-variant hover:border-primary hover:text-primary transition-colors';
  hubLink.textContent = 'Dashboard / Launchpad';

  const tmaLink = document.createElement('a');
  tmaLink.id = 'fd-stage-tma-link';
  tmaLink.dataset.flowKey = 'tma';
  tmaLink.href = buildMatterUrl((STAGE_ROUTES && STAGE_ROUTES.tma) || '/tma.html', activeMid);
  tmaLink.className = 'inline-flex items-center gap-1 px-sm py-xs rounded bg-surface border border-outline-variant text-on-surface-variant hover:border-primary hover:text-primary transition-colors';
  tmaLink.textContent = 'Mini App';

  centerGroup.appendChild(hubLink);
  centerGroup.appendChild(tmaLink);

  const nextLink = document.createElement('a');
  nextLink.id = 'fd-stage-next-link';
  nextLink.dataset.flowKey = nextKey;
  nextLink.href = buildMatterUrl(STAGE_ROUTES[nextKey] || STAGE_ROUTES.rail, activeMid);
  nextLink.className = 'inline-flex items-center gap-1.5 px-md py-xs rounded bg-primary-container border border-primary text-on-primary-container font-semibold hover:bg-primary hover:text-on-primary transition-colors';
  nextLink.textContent = 'Next: ' + stageNavLabel(nextKey) + ' →';

  bar.appendChild(prevLink);
  bar.appendChild(centerGroup);
  bar.appendChild(nextLink);

  const footer = document.querySelector('footer');
  const mainEl = document.querySelector('main');
  if (footer && footer.parentElement) {
    footer.parentElement.insertBefore(bar, footer);
  } else if (mainEl && mainEl.parentElement) {
    mainEl.insertAdjacentElement('afterend', bar);
  } else if (document.body) {
    document.body.appendChild(bar);
  }
}

function _syncStage05FreezeVisuals(state) {
  if (!window.location || !window.location.pathname.includes('stage_05_self_improvement_architect')) return;
  const freezeSwitch = document.getElementById('freeze-toggle');
  const badge = document.getElementById('ship-status-badge');
  const frozen = Boolean(state && state.frozenRelease);
  if (freezeSwitch) {
    freezeSwitch.setAttribute('aria-checked', String(frozen));
    const thumb = freezeSwitch.querySelector('.switch-thumb');
    if (frozen) {
      freezeSwitch.classList.remove('bg-surface-container', 'border-outline-variant');
      freezeSwitch.classList.add('bg-primary-container', 'border-primary');
      if (thumb) {
        thumb.classList.remove('bg-outline', 'translate-x-0.5');
        thumb.classList.add('bg-primary', 'translate-x-5');
      }
    } else {
      freezeSwitch.classList.add('bg-surface-container', 'border-outline-variant');
      freezeSwitch.classList.remove('bg-primary-container', 'border-primary');
      if (thumb) {
        thumb.classList.add('bg-outline', 'translate-x-0.5');
        thumb.classList.remove('bg-primary', 'translate-x-5');
      }
    }
  }
  if (badge) {
    if (frozen) {
      badge.textContent = 'RELEASE: FROZEN v1.1 · READY TO SHIP';
      badge.className = 'font-mono text-mono-sm px-md py-xs rounded bg-primary-container border border-primary text-on-primary-container';
    } else {
      badge.textContent = 'RELEASE: UNFROZEN';
      badge.className = 'font-mono text-mono-sm px-md py-xs rounded bg-surface-container border border-outline-variant text-warning';
    }
  }
}
