/* Auto-split from flightdeck-nav.js — SpatialOps, LLC Flightdeck */
'use strict';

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
        '<span id="fd-s02-host-path" class="font-mono text-mono-sm text-tertiary">Matter workspace folder</span>' +
      '</div>' +
      '<div class="flex flex-wrap items-center gap-xs">' +
        '<button type="button" id="fd-s02-gen-all" class="fd-btn-disabled-aware inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">auto_awesome</span>' +
          '<span>Draft All Starter Files (Spec + BOM + .SCAD/.SVG)</span>' +
        '</button>' +
        '<button type="button" data-gen-kind="spec" class="fd-s02-gen-btn fd-btn-disabled-aware px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">Draft Spec (.md)</button>' +
        '<button type="button" data-gen-kind="bom" class="fd-s02-gen-btn fd-btn-disabled-aware px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">Build BOM (.csv)</button>' +
        '<button type="button" data-gen-kind="cad" class="fd-s02-gen-btn fd-btn-disabled-aware px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">CAD (.scad + .svg)</button>' +
        '<label class="fd-file-upload-label relative inline-flex items-center gap-1 px-sm py-xs rounded bg-surface-container border border-tertiary font-mono text-mono-sm text-tertiary hover:bg-tertiary-container cursor-pointer">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">upload_file</span>' +
          '<span>Upload CAD / Asset</span>' +
          '<input id="fd-s02-upload-input" type="file" multiple class="sr-only">' +
        '</label>' +
        '<button type="button" id="fd-s02-reinject-btn" class="fd-btn-disabled-aware inline-flex items-center gap-1 px-sm py-xs rounded bg-surface border border-primary font-mono text-mono-sm text-primary hover:bg-primary-container hover:text-on-primary-container cursor-pointer transition-colors">' +
          '<span aria-hidden="true">↻</span>' +
          '<span>Re-inject Code / Spec</span>' +
        '</button>' +
        '<button type="button" id="fd-s02-new-file" class="fd-btn-disabled-aware px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">+ New File</button>' +
        '<button type="button" id="fd-s02-copy-brief" class="fd-btn-disabled-aware inline-flex items-center gap-1 px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary font-mono text-mono-sm hover:opacity-90 cursor-pointer">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">content_copy</span>' +
          '<span>Copy Build Brief</span>' +
        '</button>' +
      '</div>' +
    '</header>' +
    '<div id="fd-s02-revision-bar" class="p-md rounded bg-surface-container border border-secondary/60 flex flex-col gap-sm">' +
      '<div class="flex flex-wrap items-center justify-between gap-sm">' +
        '<div class="flex flex-wrap items-center gap-xs">' +
          '<span class="font-mono text-mono-sm text-on-secondary-container font-semibold shrink-0">CLIENT REVISION LOOP</span>' +
          '<span id="fd-s02-rev-badge" class="font-mono text-[10px] px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary shrink-0">REV 0/1 INCLUDED</span>' +
          '<span id="fd-s02-ref-badge" class="font-mono text-[10px] px-xs py-0.5 rounded bg-surface text-warning border border-warning shrink-0">NO REF PHOTO</span>' +
        '</div>' +
        '<div class="flex flex-wrap items-center gap-xs">' +
          '<button type="button" id="fd-s02-revise-btn" class="fd-btn-disabled-aware inline-flex items-center gap-1 px-md py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer transition-colors shrink-0">' +
            '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">published_with_changes</span>' +
            '<span>Revise CAD + SVG (Next Rev)</span>' +
          '</button>' +
          '<button type="button" id="fd-s02-fail-hard-btn" class="fd-btn-disabled-aware inline-flex items-center gap-1 px-md py-xs rounded bg-error text-on-error border border-error font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer transition-colors shrink-0" title="Flag this matter as FAILED_HARD and log a post-mortem lesson">' +
            '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">dangerous</span>' +
            '<span>FAILED HARD</span>' +
          '</button>' +
        '</div>' +
      '</div>' +
      '<div class="flex flex-col gap-xs w-full">' +
        '<label for="fd-s02-revise-input" class="font-label text-label-sm text-on-surface-variant">Client revision feedback</label>' +
        '<textarea id="fd-s02-revise-input" rows="3" placeholder="Paste multiline client revision notes (require reference photo before round 2+)..." class="fd-btn-disabled-aware w-full px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-secondary focus:outline-none"></textarea>' +
      '</div>' +
    '</div>' +
    '<div id="fd-s02-revise-error" hidden role="alert" class="fd-reinject-error"></div>' +
    '<div id="fd-s02-revise-draft-banner" hidden role="status" class="p-sm rounded bg-secondary-container border border-secondary flex flex-wrap items-center justify-between gap-sm font-mono text-mono-sm text-on-secondary-container">' +
      '<span id="fd-s02-revise-draft-msg">Unsaved revision feedback draft found.</span>' +
      '<div class="flex items-center gap-xs shrink-0">' +
        '<button type="button" id="fd-s02-revise-draft-restore" class="px-sm py-0.5 rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer">Restore Draft</button>' +
        '<button type="button" id="fd-s02-revise-draft-discard" class="px-sm py-0.5 rounded bg-surface text-on-surface border border-outline-variant font-mono text-mono-sm hover:border-error cursor-pointer">Discard</button>' +
      '</div>' +
    '</div>' +
    '<div class="grid grid-cols-1 lg:grid-cols-[360px_1fr] gap-lg items-start">' +
      '<div class="flex flex-col gap-sm">' +
        '<div id="fd-s02-dropzone-host"></div>' +
        '<span class="font-label text-label-sm text-on-surface-variant">PRODUCED MATTER FILES ON DISK</span>' +
        '<div id="fd-s02-file-list" class="flex flex-col gap-xs max-h-96 overflow-y-auto pr-xs">' +
          '<div class="p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant">Loading workspace files…</div>' +
        '</div>' +
      '</div>' +
      '<div class="flex flex-col gap-sm">' +
        '<div class="flex flex-wrap items-center justify-between gap-sm">' +
          '<span id="fd-s02-editor-name" class="font-mono text-mono-sm text-primary">Select a file or click "Draft All Starter Files"</span>' +
          '<div class="flex items-center gap-xs">' +
            '<span id="fd-s02-save-status" hidden class="fd-save-badge fd-save-badge--saved" role="status" aria-live="polite">Saved</span>' +
            '<a id="fd-s02-editor-download" href="#" hidden class="px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary">Download</a>' +
            '<button type="button" id="fd-s02-save-btn" disabled class="inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container disabled:opacity-40 cursor-pointer transition-colors">' +
              '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">save</span>' +
              '<span>Save Changes to Disk</span>' +
            '</button>' +
          '</div>' +
        '</div>' +
        '<div id="fd-s02-editor-draft-banner" hidden role="status" class="p-sm rounded bg-secondary-container border border-secondary flex flex-wrap items-center justify-between gap-sm font-mono text-mono-sm text-on-secondary-container">' +
          '<span id="fd-s02-editor-draft-msg">Unsaved local draft found.</span>' +
          '<div class="flex items-center gap-xs shrink-0">' +
            '<button type="button" id="fd-s02-editor-draft-restore" class="px-sm py-0.5 rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer">Restore Draft</button>' +
            '<button type="button" id="fd-s02-editor-draft-discard" class="px-sm py-0.5 rounded bg-surface text-on-surface border border-outline-variant font-mono text-mono-sm hover:border-error cursor-pointer">Discard</button>' +
          '</div>' +
        '</div>' +
        '<div id="fd-stage02-draft-host" class="flex flex-col gap-xs">' +
          '<label for="fd-stage02-editor" class="font-label text-label-sm text-on-surface-variant">Deliverable file editor</label>' +
          '<textarea id="fd-stage02-editor" rows="13" placeholder="Inline co-editor for .md, .csv, .scad, .svg, .json, .txt deliverables…" class="fd-btn-disabled-aware w-full p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface leading-relaxed focus:border-primary focus:outline-none"></textarea>' +
        '</div>' +
        '<div id="fd-stage02-svg-wrap" hidden class="p-md rounded bg-surface border border-outline-variant flex flex-col gap-xs">' +
          '<span class="font-label text-label-sm text-tertiary">LIVE 2D VECTOR / LASER LAYOUT PREVIEW</span>' +
          '<img id="fd-stage02-svg-preview" alt="SVG Laser Layout Preview" class="w-full max-h-72 object-contain rounded border border-outline-variant bg-[#0B0A10]">' +
        '</div>' +
      '</div>' +
    '</div>';

  telemetry.insertAdjacentElement('afterend', section);

  const STAGE02_AUTOSAVE_EXTS = {
    '.md': true,
    '.csv': true,
    '.scad': true,
    '.svg': true,
    '.txt': true,
    '.json': true,
    '.typ': true,
    '.yaml': true,
    '.yml': true
  };

  let activeFileName = '';
  let activeFileObj = null;
  let activeFileEditable = false;
  let isEditorDirty = false;
  let serverFileContent = '';
  let openFileSeq = 0;
  let activeSvgName = '';
  let latestFiles = [];
  const fileListEl = document.getElementById('fd-s02-file-list');
  const editorEl = document.getElementById('fd-stage02-editor');
  const draftHostEl = document.getElementById('fd-stage02-draft-host') || (editorEl ? editorEl.parentElement : null);
  const editorNameEl = document.getElementById('fd-s02-editor-name');
  const saveStatusEl = document.getElementById('fd-s02-save-status');
  const saveBtn = document.getElementById('fd-s02-save-btn');
  const dlLink = document.getElementById('fd-s02-editor-download');
  const svgWrap = document.getElementById('fd-stage02-svg-wrap');
  const svgImg = document.getElementById('fd-stage02-svg-preview');
  const hostPathEl = document.getElementById('fd-s02-host-path');
  const editorDraftBanner = document.getElementById('fd-s02-editor-draft-banner');
  const editorDraftMsg = document.getElementById('fd-s02-editor-draft-msg');
  const editorDraftRestoreBtn = document.getElementById('fd-s02-editor-draft-restore');
  const editorDraftDiscardBtn = document.getElementById('fd-s02-editor-draft-discard');
  const reviseDraftBanner = document.getElementById('fd-s02-revise-draft-banner');
  const reviseDraftRestoreBtn = document.getElementById('fd-s02-revise-draft-restore');
  const reviseDraftDiscardBtn = document.getElementById('fd-s02-revise-draft-discard');

  let pendingEditorDraft = null;
  let pendingEditorDraftFile = '';
  let pendingEditorDraftMatter = '';
  let pendingReviseDraft = null;

  function hideEditorDraftBanner() {
    pendingEditorDraft = null;
    pendingEditorDraftFile = '';
    pendingEditorDraftMatter = '';
    if (editorDraftBanner) editorDraftBanner.hidden = true;
  }

  function showEditorDraftBanner(mid, fileName, draftContent) {
    pendingEditorDraft = draftContent;
    pendingEditorDraftFile = fileName;
    pendingEditorDraftMatter = mid;
    if (editorDraftMsg) {
      editorDraftMsg.textContent = 'Unsaved local draft recovered for "' + fileName + '".';
    }
    if (editorDraftBanner) editorDraftBanner.hidden = false;
  }

  function hideReviseDraftBanner() {
    pendingReviseDraft = null;
    if (reviseDraftBanner) reviseDraftBanner.hidden = true;
  }

  if (editorDraftRestoreBtn) {
    editorDraftRestoreBtn.addEventListener('click', function () {
      if (pendingEditorDraft === null || activeFileName !== pendingEditorDraftFile) return;
      editorEl.value = pendingEditorDraft;
      isEditorDirty = true;
      const restoredName = pendingEditorDraftFile;
      hideEditorDraftBanner();
      showToast('Restored unsaved draft for ' + restoredName, 'ok');
    });
  }

  if (editorDraftDiscardBtn) {
    editorDraftDiscardBtn.addEventListener('click', function () {
      const targetMatter = pendingEditorDraftMatter || activeMatterId();
      const targetFile = pendingEditorDraftFile || activeFileName;
      if (targetFile && typeof clearDraft === 'function') {
        clearDraft(targetMatter, 'stage02_editor:' + targetFile);
      }
      hideEditorDraftBanner();
      showToast('Discarded local draft' + (targetFile ? (' for ' + targetFile) : ''), 'hold');
    });
  }

  function getFileExt(name) {
    const idx = String(name || '').lastIndexOf('.');
    return idx >= 0 ? String(name).slice(idx).toLowerCase() : '';
  }

  function canAutosaveStage02File(fileObj) {
    if (!fileObj || !fileObj.editable || !fileObj.name) return false;
    if (typeof isValidMatterId === 'function' && !isValidMatterId(activeMatterId())) return false;
    return Boolean(STAGE02_AUTOSAVE_EXTS[getFileExt(fileObj.name)]);
  }

  function saveActiveFile(opts) {
    const isAutosave = Boolean(opts && opts.isAutosave);
    if (!activeFileName) return Promise.resolve(false);
    if (isAutosave && !canAutosaveStage02File(activeFileObj)) {
      return Promise.resolve(false);
    }
    const savingMid = activeMatterId();
    const savingFile = activeFileName;
    const savedContent = editorEl.value;
    if (s02Tracker) {
      s02Tracker.cancelTimers();
      s02Tracker.setStatus('saving');
    }
    if (!isAutosave) {
      saveBtn.disabled = true;
    }
    return apiFetch('/api/stage02/save', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ matter_id: savingMid, name: savingFile, content: savedContent })
    }).then(function (res) {
      if (!isAutosave) {
        saveBtn.disabled = false;
      }
      if (!res.ok) {
        if (s02Tracker) s02Tracker.setStatus('offline');
        if (!isAutosave) {
          showToast(formatStage02SaveError(res, 'Save failed'), 'error');
        }
        return false;
      }
      const data = res.data || {};
      if (typeof applyServerStateLocal === 'function') {
        if (data.state && typeof data.state === 'object') {
          applyServerStateLocal(data.state);
        } else if (data.updated_at) {
          applyServerStateLocal({ matter_id: data.matter_id || savingMid, updated_at: data.updated_at });
        }
      }
      serverFileContent = savedContent;
      if (activeMatterId() === savingMid && activeFileName === savingFile && editorEl.value === savedContent) {
        isEditorDirty = false;
        if (s02Tracker) s02Tracker.markClean({ matterId: savingMid, target: savingFile });
        if (draftHostEl) fdClearDraftRecoveryBanner(draftHostEl);
        hideEditorDraftBanner();
        if (typeof clearDraft === 'function') {
          clearDraft(savingMid, 'stage02_editor:' + savingFile);
        }
      } else if (typeof loadDraft === 'function' && typeof clearDraft === 'function') {
        if (loadDraft(savingMid, 'stage02_editor:' + savingFile) === savedContent) {
          clearDraft(savingMid, 'stage02_editor:' + savingFile);
        }
      }
      if (savingFile === activeSvgName) {
        const svgUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(savingMid) + '&name=' + encodeURIComponent(activeSvgName);
        if (typeof loadAuthenticatedPreview === 'function') {
          loadAuthenticatedPreview(svgImg, svgUrl, { trackKey: svgImg });
        }
      }
      renderFileList(data.files || []);
      if (!isAutosave) {
        showToast('Saved ' + data.saved + ' (' + data.bytes + ' bytes)', 'ok');
      }
      return true;
    });
  }

  const s02Tracker = window.fdDirtyRegistry
    ? window.fdDirtyRegistry.register({
        id: 'stage02:editor',
        label: 'Stage 02 Deliverable Editor',
        stage: '02',
        getTarget: function () { return activeFileName; },
        getBadgeEl: function () { return document.getElementById('fd-s02-save-status'); },
        saveNow: function () { return saveActiveFile({ isAutosave: true }); },
        onDiscard: function () {
          isEditorDirty = false;
          editorEl.value = serverFileContent;
          if (draftHostEl) fdClearDraftRecoveryBanner(draftHostEl);
        }
      })
    : null;

  editorEl.addEventListener('input', function () {
    if (activeFileName && activeFileEditable) {
      isEditorDirty = true;
      if (s02Tracker) {
        s02Tracker.markDirty(editorEl.value, { skipRemote: !canAutosaveStage02File(activeFileObj) });
      }
      hideEditorDraftBanner();
      if (typeof saveDraft === 'function') {
        saveDraft(activeMatterId(), 'stage02_editor:' + activeFileName, editorEl.value);
      }
    }
  });
  const NO_MATTER_TOOLTIP = 'Select or create an active matter first';

  function syncMatterActionState(hasMatter) {
    const enabled = Boolean(hasMatter);
    const controls = [
      document.getElementById('fd-s02-gen-all'),
      document.getElementById('fd-s02-upload-input'),
      document.getElementById('fd-s02-reinject-btn'),
      document.getElementById('fd-s02-new-file'),
      document.getElementById('fd-s02-copy-brief'),
      document.getElementById('fd-s02-revise-input'),
      document.getElementById('fd-s02-revise-btn'),
      document.getElementById('fd-s02-fail-hard-btn'),
      editorEl
    ].concat(Array.from(section.querySelectorAll('.fd-s02-gen-btn')));

    controls.forEach(function (el) {
      if (!el) return;
      if (el.dataset && el.dataset.origTitle === undefined) {
        el.dataset.origTitle = (el.getAttribute && el.getAttribute('title')) || el.title || '';
      }
      el.disabled = !enabled;
      if (enabled) {
        if (el.removeAttribute) el.removeAttribute('aria-disabled');
        const orig = el.dataset ? el.dataset.origTitle : '';
        if (orig) {
          el.title = orig;
          if (el.setAttribute) el.setAttribute('title', orig);
        } else {
          el.title = '';
          if (el.removeAttribute) el.removeAttribute('title');
        }
      } else {
        if (el.setAttribute) el.setAttribute('aria-disabled', 'true');
        el.title = NO_MATTER_TOOLTIP;
        if (el.setAttribute) el.setAttribute('title', NO_MATTER_TOOLTIP);
      }
    });

    const uploadLabel = section.querySelector('.fd-file-upload-label');
    if (uploadLabel) {
      if (uploadLabel.classList) {
        uploadLabel.classList.toggle('opacity-40', !enabled);
        uploadLabel.classList.toggle('cursor-pointer', enabled);
      }
      if (uploadLabel.style) {
        uploadLabel.style.opacity = enabled ? '' : '0.45';
        uploadLabel.style.cursor = enabled ? '' : 'not-allowed';
      }
      if (enabled) {
        if (uploadLabel.removeAttribute) {
          uploadLabel.removeAttribute('aria-disabled');
          uploadLabel.removeAttribute('title');
        }
        uploadLabel.title = '';
      } else {
        if (uploadLabel.setAttribute) {
          uploadLabel.setAttribute('aria-disabled', 'true');
          uploadLabel.setAttribute('title', NO_MATTER_TOOLTIP);
        }
        uploadLabel.title = NO_MATTER_TOOLTIP;
      }
    }
  }

  const failHardBtn = document.getElementById('fd-s02-fail-hard-btn');
  if (failHardBtn) {
    failHardBtn.addEventListener('click', function () {
      const mid = activeMatterId();
      if (!mid) return;
      openPromptModal({
        id: 'fd-fail-hard-modal',
        title: 'Flag Matter as FAILED HARD',
        message: 'Record why ' + mid + ' failed hard. This ends the project and queues a post-mortem lesson in Stage 05.',
        label: 'FAILURE REASON',
        placeholder: 'Describe the root cause of the hard failure…',
        defaultValue: '',
        multiline: true,
        required: true,
        requiredMessage: 'Enter a failure reason to log FAILED_HARD.',
        confirmLabel: 'Log FAILED HARD',
        cancelLabel: 'Cancel',
        tone: 'error',
        triggerEl: failHardBtn
      }).then(function (reason) {
        if (!reason) return;
        withPendingButton(failHardBtn, {
          pendingLabel: 'Logging Failure…',
          toastMessage: 'Logging FAILED_HARD post-mortem…',
          toastTone: 'hold'
        }, function () {
          return apiFetch('/api/matter/fail_hard', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: mid, reason: reason })
          })
            .then(function (res) {
              if (!res || !res.ok) {
                showToast('Failed to log FAILED_HARD: ' + ((res && res.errorMessage) || 'Request failed'), 'error');
                return;
              }
              const d = res.data;
              if (d && d.status === 'failed_hard' && d.project_ended && d.selectedStage === '05') {
                const failHardPatch = buildMatterStatePatch(d.state, {
                  selectedStage: '05',
                  frozenRelease: true,
                  lastRoute: STAGE_ROUTES['05']
                });
                if (d.state && d.state.updated_at) failHardPatch.updated_at = d.state.updated_at;
                applyServerStateLocal(failHardPatch);
                isEditorDirty = false;
                if (s02Tracker) s02Tracker.markClean({ matterId: mid, target: activeFileName });
                hideEditorDraftBanner();
                hideReviseDraftBanner();
                if (typeof clearDraft === 'function') {
                  clearDraft(mid, 'stage02_revise');
                  if (activeFileName) clearDraft(mid, 'stage02_editor:' + activeFileName);
                }
                const reviseEl = document.getElementById('fd-s02-revise-input');
                if (reviseEl) reviseEl.value = '';
                navigateTo(STAGE_ROUTES['05'], 'Project ended · failure reason queued in Stage 05', 'hold');
              } else {
                showToast('Failed to log FAILED_HARD: ' + ((d && d.error) || 'unknown'), 'error');
              }
            })
            .catch(function (err) {
              showToast('FAILED_HARD error: ' + ((err && err.message) || 'Request failed'), 'error');
            });
        });
      });
    });
  }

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

  function openFile(fileObj, options) {
    if (!fileObj) return false;
    const mid = activeMatterId();
    const name = fileObj.name;
    if ((isEditorDirty || (s02Tracker && s02Tracker.isDirty())) && !(options && options.force) && name !== activeFileName) {
      fdOpenUnsavedModal({
        title: 'Unsaved edits in ' + activeFileName,
        message: 'You have unsynced edits in "' + activeFileName + '". Save or discard them before opening "' + name + '"?',
        onSaveAndSwitch: function () {
          return saveActiveFile({ isAutosave: false }).then(function (ok) {
            if (!ok) return false;
            if (openFile(fileObj, { force: true })) {
              renderFileList(latestFiles);
            }
            return true;
          });
        },
        onDiscardAndSwitch: function () {
          if (activeFileName && typeof clearDraft === 'function') {
            clearDraft(mid, 'stage02_editor:' + activeFileName);
          }
          if (s02Tracker) {
            s02Tracker.discard();
          } else {
            isEditorDirty = false;
          }
          if (openFile(fileObj, { force: true })) {
            renderFileList(latestFiles);
          }
        },
        onCancel: function () {}
      });
      return false;
    }
    if (s02Tracker) {
      s02Tracker.cancelTimers();
    }
    const prev = {
      activeFileName: activeFileName,
      activeFileObj: activeFileObj,
      activeFileEditable: activeFileEditable,
      isEditorDirty: isEditorDirty,
      serverFileContent: serverFileContent,
      editorNameText: editorNameEl ? editorNameEl.textContent : '',
      dlHref: dlLink ? dlLink.href : '#',
      dlHidden: dlLink ? dlLink.hidden : true,
      saveDisabled: saveBtn ? saveBtn.disabled : true,
      saveStatusHidden: saveStatusEl ? saveStatusEl.hidden : true,
      activeSvgName: activeSvgName,
      svgSrc: svgImg ? svgImg.src : '',
      svgHidden: svgWrap ? svgWrap.hidden : true
    };
    const reqId = ++openFileSeq;
    activeFileName = name;
    activeFileObj = fileObj;
    activeFileEditable = Boolean(fileObj.editable);
    isEditorDirty = false;
    serverFileContent = '';
    if (draftHostEl) fdClearDraftRecoveryBanner(draftHostEl);
    hideEditorDraftBanner();
    editorNameEl.textContent = name + ' (' + (fileObj.bytes / 1024).toFixed(1) + ' KB)';
    const fileDlUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&download=1';
    if (typeof bindAuthenticatedFileLink === 'function') {
      bindAuthenticatedFileLink(dlLink, { mode: 'download', url: fileDlUrl, filename: name });
    } else {
      dlLink.href = withTenantUrl(fileDlUrl);
    }
    dlLink.hidden = false;

    if (name.toLowerCase().endsWith('.svg')) {
      activeSvgName = name;
      const svgUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name);
      if (typeof loadAuthenticatedPreview === 'function') {
        loadAuthenticatedPreview(svgImg, svgUrl, { trackKey: svgImg });
      }
      svgWrap.hidden = false;
    }

    if (!fileObj.editable) {
      editorEl.value = 'Binary asset (' + name + ', ' + fileObj.bytes + ' bytes). Use Preview for inline inspection or Download to inspect locally.';
      saveBtn.disabled = true;
      if (saveStatusEl) saveStatusEl.hidden = true;
      if (s02Tracker) s02Tracker.markClean({ keepDraft: true });
      if (typeof window.openDeliverableLightbox === 'function' && (!options || options.openLightbox !== false)) {
        window.openDeliverableLightbox({
          matterId: mid,
          files: latestFiles,
          activeFileName: name,
          triggerEl: options && options.triggerEl ? options.triggerEl : null
        });
      }
      return true;
    }
    saveBtn.disabled = true;
    function rollbackOpen(errMsg) {
      activeFileName = prev.activeFileName;
      activeFileObj = prev.activeFileObj;
      activeFileEditable = prev.activeFileEditable;
      isEditorDirty = prev.isEditorDirty;
      serverFileContent = prev.serverFileContent;
      if (editorNameEl) editorNameEl.textContent = prev.editorNameText;
      if (dlLink) {
        if (typeof bindAuthenticatedFileLink === 'function') {
          bindAuthenticatedFileLink(dlLink, { mode: 'download', url: prev.dlHref || '', filename: prev.activeFileName || '' });
        } else {
          dlLink.href = prev.dlHref;
        }
        dlLink.hidden = prev.dlHidden;
      }
      if (saveBtn) saveBtn.disabled = prev.saveDisabled;
      if (saveStatusEl) saveStatusEl.hidden = prev.saveStatusHidden;
      if (name.toLowerCase().endsWith('.svg')) {
        activeSvgName = prev.activeSvgName;
        if (svgImg) {
          if (prev.activeSvgName && typeof loadAuthenticatedPreview === 'function') {
            loadAuthenticatedPreview(svgImg, '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(prev.activeSvgName), { trackKey: svgImg });
          } else {
            if (typeof revokeAuthenticatedPreviewUrl === 'function') revokeAuthenticatedPreviewUrl(svgImg);
            if (typeof svgImg.removeAttribute === 'function') svgImg.removeAttribute('src');
            else svgImg.src = '';
          }
        }
        if (svgWrap) svgWrap.hidden = prev.svgHidden;
      }
      if (latestFiles.length) renderFileList(latestFiles);
      const detail = errMsg ? (': ' + errMsg) : '';
      showToast('Failed to open ' + name + detail, 'error', {
        actionLabel: 'Retry',
        onAction: function () {
          if (openFile(fileObj, options)) renderFileList(latestFiles);
        }
      });
    }
    apiFetch('/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&raw=1')
      .then(function (apiRes) {
        if (reqId !== openFileSeq || activeFileName !== name) return;
        if (!apiRes || !apiRes.ok || !apiRes.data) {
          rollbackOpen((apiRes && apiRes.errorMessage) || 'Invalid server response');
          return;
        }
        const res = apiRes.data;
        const remoteContent = res.content || '';
        serverFileContent = remoteContent;
        const draft = typeof readLocalDraft === 'function' ? readLocalDraft(mid, '02', name) : null;
        if (draft && typeof draft.value === 'string' && isDraftNewerThanServer(draft, fileObj.updated_at) && draft.value !== remoteContent) {
          editorEl.value = draft.value;
          isEditorDirty = true;
          if (s02Tracker) s02Tracker.markDirty(draft.value, { skipRemote: true });
          if (draftHostEl && typeof fdShowDraftRecoveryBanner === 'function') {
            fdShowDraftRecoveryBanner(draftHostEl, {
              updatedAt: draft.updated_at,
              insertBefore: editorEl,
              onDiscard: function () {
                if (s02Tracker) {
                  s02Tracker.discard();
                } else {
                  clearLocalDraft(mid, '02', name);
                  editorEl.value = remoteContent;
                  isEditorDirty = false;
                }
              }
            });
          }
        } else {
          if (draft && !isDraftNewerThanServer(draft, fileObj.updated_at)) {
            clearLocalDraft(mid, '02', name);
          }
          editorEl.value = remoteContent;
          isEditorDirty = false;
          if (s02Tracker) s02Tracker.markClean({ matterId: mid, target: name });
        }
        saveBtn.disabled = false;
        if (saveStatusEl) saveStatusEl.hidden = false;
        if (typeof loadDraft === 'function') {
          const draftContent = loadDraft(mid, 'stage02_editor:' + name);
          if (typeof draftContent === 'string') {
            if (draftContent !== editorEl.value) {
              showEditorDraftBanner(mid, name, draftContent);
            } else if (typeof clearDraft === 'function') {
              clearDraft(mid, 'stage02_editor:' + name);
            }
          }
        }
      })
      .catch(function (err) {
        if (reqId !== openFileSeq || activeFileName !== name) return;
        rollbackOpen(err && err.message);
      });
    return true;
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
    latestFiles = Array.isArray(files) ? files : [];
    updateRevisionBadges(latestFiles);
    syncChecklistFromFiles(latestFiles);
    if (!latestFiles.length) {
      activeSvgName = '';
      svgWrap.hidden = true;
      if (typeof svgImg.removeAttribute === 'function') {
        svgImg.removeAttribute('src');
      } else {
        svgImg.src = '';
      }
      fileListEl.innerHTML = '<div class="p-md rounded bg-surface border border-dashed border-outline-variant font-mono text-mono-sm text-on-surface-variant">No deliverables written yet for this matter. Click <strong>Draft All Starter Files</strong> above to generate your Spec, BOM CSV, parametric OpenSCAD &amp; SVG layout.</div>';
      return;
    }
    const mid = activeMatterId();
    const existingRows = Array.from(fileListEl.querySelectorAll('.fd-s02-file-row'));
    const sameFileNames =
      existingRows.length === latestFiles.length &&
      latestFiles.every(function (f, idx) { return existingRows[idx].dataset.fileName === f.name; });

    if (sameFileNames) {
      latestFiles.forEach(function (f, idx) {
        const row = existingRows[idx];
        const isActive = f.name === activeFileName;
        if (row.classList && typeof row.classList.toggle === 'function') {
          row.classList.toggle('border-primary', isActive);
          row.classList.toggle('border-outline-variant', !isActive);
        } else {
          row.className = 'fd-s02-file-row p-sm rounded bg-surface border ' + (isActive ? 'border-primary' : 'border-outline-variant') + ' flex items-center justify-between gap-xs';
        }
        const metaEl = row.querySelector('.fd-s02-file-meta');
        if (metaEl) metaEl.textContent = (f.bytes / 1024).toFixed(1) + ' KB · ' + f.scope;
        const openBtn = row.querySelector('.fd-open-file');
        if (openBtn) openBtn.textContent = f.editable ? 'Edit' : 'View';
        const dlEl = row.querySelector('.fd-s02-file-dl');
        if (dlEl) {
          const rowDlUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(f.name) + '&download=1';
          if (typeof bindAuthenticatedFileLink === 'function') {
            bindAuthenticatedFileLink(dlEl, { mode: 'download', url: rowDlUrl, filename: f.name });
          } else {
            dlEl.href = withTenantUrl(rowDlUrl);
          }
        }
      });
    } else {
      fileListEl.innerHTML = '';
      latestFiles.forEach(function (f) {
        const row = document.createElement('div');
        row.dataset.fileName = f.name;
        row.className = 'fd-s02-file-row p-sm rounded bg-surface border ' + (f.name === activeFileName ? 'border-primary' : 'border-outline-variant') + ' flex items-center justify-between gap-xs';
        const kb = (f.bytes / 1024).toFixed(1) + ' KB';
        row.innerHTML =
          '<div class="flex flex-col min-w-0">' +
            '<span class="font-mono text-mono-sm text-on-surface truncate" title="' + escapeHtml(f.name) + '">' + escapeHtml(f.name) + '</span>' +
            '<span class="fd-s02-file-meta font-mono text-[10px] text-on-surface-variant">' + kb + ' · ' + escapeHtml(f.scope) + '</span>' +
          '</div>' +
          '<div class="flex items-center gap-1 shrink-0">' +
            '<button type="button" class="fd-preview-file px-xs py-0.5 rounded bg-surface-container text-primary border border-primary font-mono text-[10px] cursor-pointer">Preview</button>' +
            '<button type="button" class="fd-open-file px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary font-mono text-[10px] cursor-pointer">' + (f.editable ? 'Edit' : 'View') + '</button>' +
            '<a href="' + withTenantUrl('/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(f.name) + '&download=1') + '" class="fd-s02-file-dl px-xs py-0.5 rounded bg-surface-container text-tertiary border border-outline-variant font-mono text-[10px] hover:border-primary">DL</a>' +
          '</div>';
        const previewBtn = row.querySelector('.fd-preview-file');
        if (previewBtn) {
          previewBtn.addEventListener('click', function (ev) {
            if (typeof window.openDeliverableLightbox === 'function') {
              window.openDeliverableLightbox({
                matterId: mid,
                files: latestFiles,
                activeFileName: f.name,
                triggerEl: ev && ev.currentTarget ? ev.currentTarget : null
              });
            }
          });
        }
        const rowDlEl = row.querySelector('.fd-s02-file-dl');
        if (rowDlEl && typeof bindAuthenticatedFileLink === 'function') {
          bindAuthenticatedFileLink(rowDlEl, {
            mode: 'download',
            url: '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(f.name) + '&download=1',
            filename: f.name
          });
        }
        row.querySelector('.fd-open-file').addEventListener('click', function (ev) {
          const currentFile = latestFiles.find(function (item) { return item.name === f.name; }) || f;
          if (openFile(currentFile, { triggerEl: ev && ev.currentTarget ? ev.currentTarget : null })) {
            renderFileList(latestFiles);
          }
        });
        fileListEl.appendChild(row);
      });
    }

    const svgFiles = latestFiles.filter(function (f) { return f.name.toLowerCase().endsWith('.svg'); });
    if (!svgFiles.length) {
      activeSvgName = '';
      svgWrap.hidden = true;
      if (typeof revokeAuthenticatedPreviewUrl === 'function') {
        revokeAuthenticatedPreviewUrl(svgImg);
      }
      if (typeof svgImg.removeAttribute === 'function') {
        svgImg.removeAttribute('src');
      } else {
        svgImg.src = '';
      }
    } else if (!activeSvgName || !svgFiles.some(function (f) { return f.name === activeSvgName; })) {
      const firstSvg = svgFiles[0];
      activeSvgName = firstSvg.name;
      const firstSvgUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(firstSvg.name);
      if (typeof loadAuthenticatedPreview === 'function') {
        loadAuthenticatedPreview(svgImg, firstSvgUrl, { trackKey: svgImg });
      }
      svgWrap.hidden = false;
    } else {
      svgWrap.hidden = false;
    }
  }

  function renderFileListLoading() {
    fileListEl.textContent = '';
    const loadingDiv = document.createElement('div');
    loadingDiv.className = 'p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant';
    loadingDiv.textContent = 'Loading workspace files…';
    fileListEl.appendChild(loadingDiv);
  }

  function renderFileListError(errorMessage, autoOpenName) {
    fileListEl.textContent = '';
    const box = document.createElement('div');
    box.className = 'p-md rounded bg-surface border border-error flex flex-col gap-sm';
    const msg = document.createElement('span');
    msg.className = 'font-mono text-mono-sm text-error';
    msg.textContent = 'Failed to load workspace files: ' + (errorMessage || 'Unknown error');
    const retryBtn = document.createElement('button');
    retryBtn.type = 'button';
    retryBtn.id = 'fd-s02-files-retry';
    retryBtn.className = 'self-start inline-flex items-center gap-1 px-sm py-xs rounded bg-error text-on-error border border-error font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer transition-colors';
    retryBtn.textContent = 'Retry';
    retryBtn.addEventListener('click', function () {
      refreshFiles(autoOpenName);
    });
    box.appendChild(msg);
    box.appendChild(retryBtn);
    fileListEl.appendChild(box);
  }

  function formatStage02SaveError(res, fallbackLabel) {
    const data = res && res.data;
    if (data && data.error === 'disallowed_file_extension') {
      const ext = data.extension || '(none)';
      const allowed = Array.isArray(data.allowed_extensions) && data.allowed_extensions.length
        ? data.allowed_extensions.join(', ')
        : '';
      return data.error + ': ' + ext + (allowed ? ' (allowed: ' + allowed + ')' : '');
    }
    return (res && res.errorMessage) || fallbackLabel || 'Save failed';
  }

  function refreshFiles(autoOpenName) {
    const mid = activeMatterId();
    syncMatterActionState(Boolean(mid));
    if (!mid) {
      activeFileName = '';
      activeFileObj = null;
      activeFileEditable = false;
      isEditorDirty = false;
      serverFileContent = '';
      if (s02Tracker) s02Tracker.cancelTimers();
      if (editorEl) editorEl.value = '';
      if (dlLink) {
        dlLink.href = '#';
        dlLink.hidden = true;
      }
      if (saveBtn) saveBtn.disabled = true;
      if (saveStatusEl) saveStatusEl.hidden = true;
      if (editorNameEl) editorNameEl.textContent = 'Select or create a matter to edit deliverables';
      hideEditorDraftBanner();
      hideReviseDraftBanner();
      if (hostPathEl) hostPathEl.textContent = 'Matter workspace: NO ACTIVE MATTER';
      renderFileList([]);
      return Promise.resolve();
    }
    if (!activeFileName) {
      if (saveStatusEl) saveStatusEl.hidden = true;
      if (editorNameEl) editorNameEl.textContent = 'Select a file or click "Draft All Starter Files"';
    }
    renderFileListLoading();
    return apiFetch('/api/stage02/files?matter_id=' + encodeURIComponent(mid))
      .then(function (res) {
        if (!res.ok) {
          renderFileListError(res.errorMessage, autoOpenName);
          return;
        }
        const data = res.data || {};
        if (hostPathEl) hostPathEl.textContent = 'Matter workspace: ' + (data.matter_id || activeMatterId());
        const files = data.files || [];
        renderFileList(files);
        if (autoOpenName) {
          const target = files.find(function (f) { return f.name === autoOpenName; });
          if (target && openFile(target)) renderFileList(files);
        } else if (!activeFileName && files.length) {
          const pref = files.find(function (f) { return f.name.endsWith('_Spec_v1.1.md'); }) || files.find(function (f) { return f.editable; }) || files[0];
          if (pref && openFile(pref)) renderFileList(files);
        }
      });
  }

  function runGenerate(kind, triggerBtn) {
    const mid = activeMatterId();
    if (!mid) return;
    const genButtons = [document.getElementById('fd-s02-gen-all')].concat(
      Array.from(section.querySelectorAll('.fd-s02-gen-btn'))
    );
    const anchor = document.getElementById('fd-s02-gen-all') ? document.getElementById('fd-s02-gen-all').parentElement : section;
    runAsyncStageJob({
      stageKey: 'stage02-generate',
      title: 'STAGE 02 · DELIVERABLE GENERATION (' + kind.toUpperCase() + ')',
      url: '/api/stage02/generate',
      body: { matter_id: mid, kind: kind },
      lockButtons: genButtons,
      triggerBtn: triggerBtn,
      timelineId: 'fd-s02-job-timeline',
      mountAnchor: anchor,
      startToast: 'Drafting ' + kind.toUpperCase() + ' deliverables into matter folder…',
      onSuccess: function (res) {
        if (!res) {
          showToast('Generation completed with empty response', 'hold');
          return;
        }
        const gen = res.generated || [];
        renderFileList(res.files || []);
        if (gen.length) {
          const found = (res.files || []).find(function (f) { return f.name === gen[0]; });
          if (found) openFile(found);
        }
        showToast('Generated ' + gen.length + ' file(s): ' + gen.join(', '), 'ok');
      },
      onFailure: function (errMsg) {
        showToast(errMsg || 'Generation failed', 'error');
      }
    });
  }

  document.getElementById('fd-s02-gen-all').addEventListener('click', function () { runGenerate('all', this); });
  section.querySelectorAll('.fd-s02-gen-btn').forEach(function (b) {
    b.addEventListener('click', function () { runGenerate(b.dataset.genKind, b); });
  });

  saveBtn.addEventListener('click', function () {
    saveActiveFile({ isAutosave: false });
  });

  const newFileBtn = document.getElementById('fd-s02-new-file');
  newFileBtn.addEventListener('click', function () {
    if (!activeMatterId()) return;
    openPromptModal({
      id: 'fd-new-file-modal',
      title: 'Create Deliverable File',
      label: 'NEW FILENAME',
      placeholder: 'e.g. notes.md, bracket.scad, cutlist.csv',
      defaultValue: 'build_notes.md',
      required: true,
      requiredMessage: 'Enter a filename to create.',
      confirmLabel: 'Create File',
      cancelLabel: 'Cancel',
      triggerEl: newFileBtn
    }).then(function (trimmed) {
      if (!trimmed) return;
      withPendingButton(newFileBtn, { pendingLabel: 'Creating…' }, function () {
        return apiFetch('/api/stage02/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId(), name: trimmed, content: '# ' + trimmed + '\n\n' })
        }).then(function (res) {
          if (!res.ok) {
            showToast(formatStage02SaveError(res, 'Failed to create ' + trimmed), 'error');
            return;
          }
          const data = res.data || {};
          if (typeof applyServerStateLocal === 'function') {
            if (data.state && typeof data.state === 'object') {
              applyServerStateLocal(data.state);
            } else if (data.updated_at) {
              applyServerStateLocal({ matter_id: data.matter_id || activeMatterId(), updated_at: data.updated_at });
            }
          }
          renderFileList(data.files || []);
          const created = (data.files || []).find(function (f) { return f.name === data.saved; });
          if (created) openFile(created);
          showToast('Created ' + data.saved, 'ok');
        });
      });
    });
  });

  function validateStage02FileClient(file) {
    if (typeof validateStage02UploadFile === 'function') {
      return validateStage02UploadFile(file);
    }
    return { ok: true, reason: '' };
  }

  let stage02Dropzone = null;

  function uploadStage02Files(files, statusHelpers) {
    if (!activeMatterId()) return;
    const list = Array.from(files || []);
    if (!list.length) return;
    list.forEach(function (file) {
      const check = validateStage02FileClient(file);
      if (!check.ok) {
        if (statusHelpers && typeof statusHelpers.addStatusItem === 'function') {
          statusHelpers.addStatusItem(check.reason, 'error');
        }
        showToast(check.reason, 'error');
        return;
      }
      const statusItem = statusHelpers && typeof statusHelpers.addStatusItem === 'function'
        ? statusHelpers.addStatusItem('Uploading ' + file.name + '…', 'pending')
        : null;
      function markUploadError(errMsg) {
        const msg = errMsg || ('Upload failed for ' + file.name);
        if (statusItem && statusHelpers && typeof statusHelpers.updateStatusItem === 'function') {
          statusHelpers.updateStatusItem(statusItem, file.name + ': ' + msg, 'error');
        }
        showToast(msg, 'error');
      }
      const reader = new FileReader();
      reader.onerror = function () {
        const reason = reader.error && reader.error.message ? reader.error.message : 'File read error';
        markUploadError('Failed to read ' + file.name + ': ' + reason);
      };
      reader.onabort = function () {
        markUploadError('Upload read aborted for ' + file.name);
      };
      reader.onload = function () {
        apiFetch('/api/stage02/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId(), name: file.name, base64_data: reader.result })
        }).then(function (res) {
          if (!res || !res.ok) {
            markUploadError(formatStage02SaveError(res, 'Upload failed for ' + file.name));
            return;
          }
          const data = res.data || {};
          if (typeof applyServerStateLocal === 'function') {
            if (data.state && typeof data.state === 'object') {
              applyServerStateLocal(data.state);
            } else if (data.updated_at) {
              applyServerStateLocal({ matter_id: data.matter_id || activeMatterId(), updated_at: data.updated_at });
            }
          }
          const kbLabel = ((data.bytes || file.size || 0) / 1024).toFixed(1) + ' KB';
          if (statusItem && statusHelpers && typeof statusHelpers.updateStatusItem === 'function') {
            statusHelpers.updateStatusItem(statusItem, 'Uploaded ' + (data.saved || file.name) + ' (' + kbLabel + ')', 'ok');
          }
          renderFileList(data.files || []);
          showToast('Uploaded ' + (data.saved || file.name) + ' (' + kbLabel + ')', 'ok');
        }).catch(function (err) {
          markUploadError((err && err.message) || ('Upload failed for ' + file.name));
        });
      };
      reader.readAsDataURL(file);
    });
  }

  const dropzoneHost = document.getElementById('fd-s02-dropzone-host');
  if (dropzoneHost && typeof createFlightDeckDropzone === 'function') {
    stage02Dropzone = createFlightDeckDropzone({
      container: dropzoneHost,
      id: 'fd-s02-dropzone',
      title: 'Drop CAD, SVG, PDF, or JSON files here (max 10 MiB)',
      hint: 'Allowed: .scad, .svg, .pdf, .json, .md, .csv (+15 more CAD/image/archive types)',
      allowedExtensions: typeof ALLOWED_STAGE02_SAVE_EXTS !== 'undefined' ? ALLOWED_STAGE02_SAVE_EXTS : undefined,
      maxBytes: typeof MAX_STAGE02_UPLOAD_BYTES !== 'undefined' ? MAX_STAGE02_UPLOAD_BYTES : 10 * 1024 * 1024,
      multiple: true,
      ariaLabel: 'Drop CAD, SVG, PDF, or JSON files here (max 10 MiB) Browse files',
      onFilesAccepted: function (accepted, helpers) {
        uploadStage02Files(accepted, helpers);
      },
      onFilesRejected: function (rejected) {
        if (rejected && rejected.length) {
          showToast(rejected[0].reason, 'error');
        }
      }
    });
  }

  const reinjectBtn = document.getElementById('fd-s02-reinject-btn');
  if (reinjectBtn) {
    reinjectBtn.addEventListener('click', function () {
      if (!activeMatterId()) return;
      if (typeof openReinjectModal === 'function') {
        openReinjectModal({
          defaultStage: '02',
          triggerEl: reinjectBtn,
          onSuccess: function () {
            refreshFiles();
          }
        });
      } else {
        showToast('Re-inject module unavailable', 'error');
      }
    });
  }

  document.getElementById('fd-s02-upload-input').addEventListener('change', function () {
    const files = Array.from(this.files || []);
    if (!files.length) return;
    if (stage02Dropzone && typeof stage02Dropzone.handleFileList === 'function') {
      stage02Dropzone.handleFileList(files);
    } else {
      uploadStage02Files(files, null);
    }
    this.value = '';
  });

  document.getElementById('fd-s02-copy-brief').addEventListener('click', function () {
    if (!activeMatterId()) return;
    const s = loadState();
    const disc = parseLocalDiscovery(s);
    const qLines = (disc.questions || []).map(function (q) { return '- ' + q.id + ' ' + q.question + ': ' + q.answer; }).join('\n');
    const isTenant = Boolean(window.FlightDeckBranding && typeof window.FlightDeckBranding.isTenantSubdomainHost === 'function' && window.FlightDeckBranding.isTenantSubdomainHost());
    const tenantName = (window.__fdTenantBrand && window.__fdTenantBrand.display_name) || (document.documentElement && document.documentElement.dataset && document.documentElement.dataset.tenantName) || 'Operations Workspace';
    const briefWorkspace = isTenant ? tenantName : 'SpatialOps Flightdeck';
    const briefEntity = isTenant ? tenantName : (s.entity || 'SpatialOps');
    const briefText =
      'Co-build deliverables for ' + briefWorkspace + ' matter ' + activeMatterId() +
      (s.nickname ? (' ("' + s.nickname + '")') : '') +
      ' [' + briefEntity + '].\n' +
      'Drop final files directly into: ' + (hostPathEl ? hostPathEl.textContent : 'Matter workspace folder') + '\n' +
      'Scope Brief: ' + (s.intake_summary || 'See Stage 00/01') + '\n' +
      (qLines ? ('Locked Specs:\n' + qLines + '\n') : '') +
      'Targets: Spec (.md), BOM (.csv), parametric OpenSCAD (.scad) / laser SVG/DXF / STL.';
    copyTextWithToast(briefText, 'Build Brief');
  });

  const reviseBtn = document.getElementById('fd-s02-revise-btn');
  const reviseInput = document.getElementById('fd-s02-revise-input');
  const reviseErrorEl = document.getElementById('fd-s02-revise-error');

  function clearReviseError() {
    if (reviseErrorEl) {
      reviseErrorEl.textContent = '';
      reviseErrorEl.hidden = true;
    }
  }

  function showReviseError(text) {
    if (reviseErrorEl) {
      reviseErrorEl.textContent = text;
      reviseErrorEl.hidden = false;
    }
  }

  if (reviseInput) {
    reviseInput.addEventListener('input', function () {
      hideReviseDraftBanner();
      clearReviseError();
      const mid = activeMatterId();
      if (reviseInput.value.trim()) {
        if (typeof saveDraft === 'function') {
          saveDraft(mid, 'stage02_revise', reviseInput.value);
        }
      } else if (typeof clearDraft === 'function') {
        clearDraft(mid, 'stage02_revise');
      }
    });

    if (typeof loadDraft === 'function') {
      const savedReviseDraft = loadDraft(activeMatterId(), 'stage02_revise');
      if (typeof savedReviseDraft === 'string' && savedReviseDraft.trim() && reviseInput.value !== savedReviseDraft) {
        pendingReviseDraft = savedReviseDraft;
        if (reviseDraftBanner) reviseDraftBanner.hidden = false;
      }
    }
  }

  if (reviseDraftRestoreBtn && reviseInput) {
    reviseDraftRestoreBtn.addEventListener('click', function () {
      if (typeof pendingReviseDraft !== 'string') return;
      reviseInput.value = pendingReviseDraft;
      hideReviseDraftBanner();
      if (typeof reviseInput.focus === 'function') reviseInput.focus();
      showToast('Restored revision feedback draft', 'ok');
    });
  }

  if (reviseDraftDiscardBtn) {
    reviseDraftDiscardBtn.addEventListener('click', function () {
      if (typeof clearDraft === 'function') {
        clearDraft(activeMatterId(), 'stage02_revise');
      }
      hideReviseDraftBanner();
      showToast('Discarded revision feedback draft', 'hold');
    });
  }

  if (reviseBtn && reviseInput) {
    reviseBtn.addEventListener('click', function () {
      if (!activeMatterId()) return;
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
      function submitRevision() {
        const revisingMatter = activeMatterId();
        clearReviseError();
        withPendingButton(reviseBtn, {
          pendingLabel: 'Revising CAD…',
          toastMessage: 'Revising parametric OpenSCAD & 2D SVG laser layout…'
        }, function () {
          return apiFetch('/api/stage02/revise', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: revisingMatter, feedback: fb })
          })
            .then(function (apiRes) {
              if (!apiRes || !apiRes.ok) {
                const errInfo = typeof formatStructuredApiError === 'function'
                  ? formatStructuredApiError(apiRes, 'Revision failed')
                  : { fullText: (apiRes && apiRes.errorMessage) || 'Revision failed' };
                showReviseError(errInfo.fullText);
                showToast(errInfo.fullText, 'error');
                return;
              }
              const res = apiRes.data || {};
              if (res.state && typeof res.state === 'object') {
                const reviseExtras = { revision: res.revision || res.state.revision };
                if (res.state.quote_usd != null) reviseExtras.quote_usd = res.state.quote_usd;
                if (res.state.full_value_usd != null) reviseExtras.full_value_usd = res.state.full_value_usd;
                applyServerStateLocal(Object.assign({}, res.state, reviseExtras));
              } else {
                saveLocalOnly({ revision: res.revision });
              }
              renderFileList(res.files || []);
              const svgName = (res.generated || []).find(function (n) { return n.endsWith('.svg'); });
              const target = (res.files || []).find(function (f) { return f.name === svgName; });
              if (target) openFile(target);
              reviseInput.value = '';
              hideReviseDraftBanner();
              if (typeof clearDraft === 'function') {
                clearDraft(revisingMatter, 'stage02_revise');
              }
              const branchInfo = res.params
                ? (' (' + res.params.branch_tiers + ' tiers' + (res.params.secondary_forks ? ' + forks' : '') + ')')
                : '';
              showToast('Generated ' + res.revision + branchInfo + ' — previous rev preserved', 'ok');
            })
            .catch(function (err) {
              console.warn('[flightdeck-stage02] revision request failed:', err);
              const errMsg = err && err.message ? ('Revision endpoint error: ' + err.message) : 'Revision endpoint unreachable';
              showReviseError(errMsg);
              showToast(errMsg, 'error');
            });
        });
      }

      if (atCap && noRef) {
        openConfirmModal({
          id: 'fd-blind-revision-modal',
          title: 'Continue Blind CAD Revision?',
          message: 'No reference photo is attached and you are past the 1 included revision (+$40/round). Continue generating another blind rendition anyway?',
          confirmLabel: 'Continue Revision',
          cancelLabel: 'Cancel',
          tone: 'secondary',
          triggerEl: reviseBtn
        }).then(function (ok) {
          if (ok) submitRevision();
        });
        return;
      }
      submitRevision();
    });
  }

  if (typeof registerDirtyGuard === 'function') {
    registerDirtyGuard(function () {
      const hasReviseText = Boolean(reviseInput && reviseInput.value && reviseInput.value.trim());
      return Boolean(isEditorDirty || hasReviseText);
    });
  }

  syncMatterActionState(Boolean(activeMatterId()));
  refreshFiles();
}
