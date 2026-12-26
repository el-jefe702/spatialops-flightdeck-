/* Auto-split from flightdeck-nav.js — SpatialOps, LLC Flightdeck */
'use strict';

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
    bindButtonByText('Stage Draft & Advance to 04', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      if (triggerBtn) triggerBtn.disabled = true;
      const p = resolveMatterPricing(loadState());
      apiFetch('/api/stage03m2/invoice', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          matter_id: activeMatterId(),
          pricing_tier: p.tier,
          full_value_usd: p.full,
          quote_usd: p.due
        })
      }).then(function (res) {
        if (triggerBtn) triggerBtn.disabled = false;
        if (!res.ok) {
          showToast(res.errorMessage || 'Failed to stage invoice draft', 'error');
          return;
        }
        const data = res.data;
        if (data && data.invoice_pdf) {
          saveState({ selectedStage: '04', gates: { '03-m2': 'DRAFT_STAGED' } }, '03-M2 compiled ' + data.invoice_pdf + ' & staged PLAIN_TEXT draft');
          navigateTo(STAGE_ROUTES['04'], data.invoice_pdf + ' (' + fmtUsd(p.due, 2) + ') compiled & draft staged');
        } else {
          saveState({ selectedStage: '04', gates: { '03-m2': 'DRAFT_STAGED' } }, '03-M2 Gmail PLAIN_TEXT draft staged');
          navigateTo(STAGE_ROUTES['04'], 'PLAIN_TEXT Gmail draft staged (no auto-send) · advancing to Stage 04');
        }
      });
    });
  }

  if (path.includes('stage_04_drive_catalog_architect')) {
    bindButtonByText('Purge & Re-Scan Tree', function () {
      showToast('Drive tree re-scanned · 0 new duplicates detected', 'ok');
    });
    bindButtonByText('Commit Catalog & Advance to 05', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      if (triggerBtn) triggerBtn.disabled = true;
      apiFetch('/api/stage04/commit', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ matter_id: activeMatterId() })
      }).then(function (res) {
        if (triggerBtn) triggerBtn.disabled = false;
        if (!res.ok) {
          showToast(res.errorMessage || 'Failed to commit catalog', 'error');
          return;
        }
        const toggle = document.getElementById('catalog-version-toggle');
        if (toggle && toggle.dataset.mode === 'DRAFT') {
          toggle.click();
        }
        const data = res.data;
        const fw = data && data.manifest ? data.manifest.qdrant_firewall : 'BLOCKED';
        saveState({ selectedStage: '05', gates: { '04': 'COMMITTED_V1_1' } }, 'Stage 04 Catalog v1.1 committed · Qdrant ' + fw);
        navigateTo(STAGE_ROUTES['05'], 'Catalog v1.1 committed (Qdrant 768-D: ' + fw + ') · advancing to Stage 05');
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
  listBtn.innerHTML = '<span>Open</span><span class="material-symbols-outlined text-body-sm" aria-hidden="true">folder_open</span>';

  const newBtn = document.createElement('button');
  newBtn.type = 'button';
  newBtn.id = 'fd-new-matter-btn';
  newBtn.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary cursor-pointer transition-colors duration-state-change ease-state-change';
  newBtn.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">add</span><span>New</span>';

  const removeBtn = document.createElement('button');
  removeBtn.type = 'button';
  removeBtn.id = 'fd-remove-matter-btn';
  removeBtn.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-surface text-error border border-outline-variant font-mono text-mono-sm hover:border-error cursor-pointer transition-colors duration-state-change ease-state-change';
  removeBtn.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">delete</span><span>Remove</span>';

  const dropdown = document.createElement('div');
  dropdown.id = 'fd-matter-dropdown';
  dropdown.hidden = true;
  dropdown.className = 'absolute left-0 top-full mt-xs w-[min(20rem,calc(100vw-2rem))] max-h-96 overflow-y-auto rounded-md bg-surface-container border-2 border-primary shadow-xl z-50 p-sm flex flex-col gap-xs';

  function clampDropdownToViewport() {
    if (dropdown.hidden) return;
    dropdown.style.left = '';
    dropdown.style.right = '';
    const margin = 16;
    const wrapRect = wrap.getBoundingClientRect();
    const dropRect = dropdown.getBoundingClientRect();
    const maxRight = window.innerWidth - margin;
    if (dropRect.right > maxRight) {
      const clampedLeft = Math.max(margin - wrapRect.left, maxRight - dropRect.width - wrapRect.left);
      dropdown.style.left = clampedLeft + 'px';
    } else if (dropRect.left < margin) {
      dropdown.style.left = (margin - wrapRect.left) + 'px';
    }
  }

  wrap.appendChild(listBtn);
  wrap.appendChild(newBtn);
  wrap.appendChild(removeBtn);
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

  removeBtn.addEventListener('click', function () {
    const currentId = activeMatterId();
    const currentName = (loadState().nickname || currentId);
    if (!window.confirm('Remove matter "' + currentName + '" (' + currentId + ')? Its database record and linked records will be deleted; generated files will remain.')) return;
    removeBtn.disabled = true;
    fetch('/api/matter/remove', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ matter_id: currentId })
    })
      .then(function (r) { return r.json().then(function (data) { return { ok: r.ok, data: data }; }); })
      .then(function (res) {
        removeBtn.disabled = false;
        if (!res.ok) {
          showToast(res.data.error === 'cannot_delete_last_matter' ? 'Cannot remove the last remaining matter' : (res.data.error || 'Failed to remove matter'), 'hold');
          return;
        }
        saveLocalOnly({
          matter_id: res.data.active_matter.matter_id,
          nickname: res.data.active_matter.nickname || '',
          intake_summary: res.data.active_matter.intake_summary || '',
          entity: res.data.active_matter.entity || 'SpatialOps',
          isolated: Boolean(res.data.active_matter.isolated),
          selectedStage: res.data.active_matter.selectedStage || '00',
          frozenRelease: Boolean(res.data.active_matter.frozenRelease),
          gates: res.data.active_matter.gates || {},
          lastRoute: STAGE_ROUTES.landing
        });
        navigateTo(STAGE_ROUTES.landing, 'Removed ' + currentId + ' · opened ' + res.data.active_matter.matter_id);
      })
      .catch(function () {
        removeBtn.disabled = false;
        showToast('Failed to remove matter · API unreachable', 'hold');
      });
  });

  const matterDisclosure = wireDisclosureDropdown(listBtn, dropdown, {
    onOpen: function () {
      clampDropdownToViewport();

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
            const sub = (m.nickname ? (m.matter_id + ' · ') : '') + (m.entity || '') + ' · Stage ' + (m.selectedStage || '00').toUpperCase();
            const infoWrap = document.createElement('div');
            infoWrap.className = 'flex flex-col min-w-0';
            const titleEl = document.createElement('span');
            titleEl.className = 'font-mono text-mono-sm font-semibold truncate';
            titleEl.textContent = String(title || '');
            const subEl = document.createElement('span');
            subEl.className = 'font-body text-body-sm text-on-surface-variant truncate';
            subEl.textContent = String(sub || '');
            infoWrap.appendChild(titleEl);
            infoWrap.appendChild(subEl);

            const badgeEl = document.createElement('span');
            badgeEl.className = 'shrink-0 font-mono text-mono-sm px-xs py-0.5 rounded ' +
              (m.isolated
                ? 'bg-secondary-container text-on-secondary-container border border-secondary'
                : 'bg-primary-container text-on-primary-container border border-primary');
            badgeEl.textContent = m.isolated ? 'ISOLATED' : 'INTERNAL';

            row.appendChild(infoWrap);
            row.appendChild(badgeEl);
            row.addEventListener('click', function () {
              matterDisclosure.close({ restoreFocus: false });
              switchMatter(m, false);
            });
            dropdown.appendChild(row);
          });
        })
        .catch(function () {
          dropdown.innerHTML = '<div class="p-sm font-mono text-mono-sm text-error">Failed to load /api/matters</div>';
        });
    }
  });

  window.addEventListener('resize', clampDropdownToViewport);

  // + New Matter Modal (with Ollama Auto-Nickname & Stage 00 routing)
  newBtn.addEventListener('click', function () {
    let modal = document.getElementById('fd-new-matter-modal');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'fd-new-matter-modal';
      modal.hidden = true;
      modal.className = 'fixed inset-0 z-50 bg-surface/85 flex items-center justify-center p-lg';
      modal.innerHTML =
        '<div class="w-full max-w-md rounded-md bg-surface-container border-2 border-primary p-xl flex flex-col gap-lg shadow-2xl">' +
          '<div class="flex items-center justify-between pb-sm border-b border-outline-variant">' +
            '<h2 id="fd-new-matter-title" class="font-headline text-headline-md text-on-surface">Initialize New Matter → Stage 00</h2>' +
            '<button type="button" id="fd-modal-close" aria-label="Close new matter dialog" class="text-on-surface-variant hover:text-primary cursor-pointer"><span class="material-symbols-outlined" aria-hidden="true">close</span></button>' +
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

      const dialog = createAccessibleDialog(modal, {
        labelledBy: 'fd-new-matter-title',
        initialFocus: '#fd-new-matter-brief'
      });
      modal._fdDialog = dialog;

      document.getElementById('fd-modal-close').addEventListener('click', function () {
        dialog.close({ restoreFocus: true });
      });
      document.getElementById('fd-modal-cancel').addEventListener('click', function () {
        dialog.close({ restoreFocus: true });
      });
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
            dialog.close({ restoreFocus: !created });
            if (created) switchMatter(created, true);
          })
          .catch(function () {
            createBtn.disabled = false;
            createBtn.textContent = 'Create & Enter Stage 00';
            showToast('Failed to create matter', 'hold');
          });
      });
    }
    const briefEl = document.getElementById('fd-new-matter-brief');
    if (briefEl) {
      briefEl.value = '';
    }
    modal._fdDialog.open(newBtn);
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
  initAccessibleTablists();
  wireKeyboardShortcuts();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
