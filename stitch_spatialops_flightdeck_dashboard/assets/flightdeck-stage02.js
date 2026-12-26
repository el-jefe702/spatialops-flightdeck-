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
        '<span id="fd-s02-host-path" class="font-mono text-mono-sm text-tertiary">C:\\spatialops-flightdeck\\data\\…</span>' +
      '</div>' +
      '<div class="flex flex-wrap items-center gap-xs">' +
        '<button type="button" id="fd-s02-gen-all" class="inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">auto_awesome</span>' +
          '<span>Draft All Starter Files (Spec + BOM + .SCAD/.SVG)</span>' +
        '</button>' +
        '<button type="button" data-gen-kind="spec" class="fd-s02-gen-btn px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">Draft Spec (.md)</button>' +
        '<button type="button" data-gen-kind="bom" class="fd-s02-gen-btn px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">Build BOM (.csv)</button>' +
        '<button type="button" data-gen-kind="cad" class="fd-s02-gen-btn px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">CAD (.scad + .svg)</button>' +
        '<label class="inline-flex items-center gap-1 px-sm py-xs rounded bg-surface-container border border-tertiary font-mono text-mono-sm text-tertiary hover:bg-tertiary-container cursor-pointer">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">upload_file</span>' +
          '<span>Upload CAD / Asset</span>' +
          '<input id="fd-s02-upload-input" type="file" multiple class="hidden">' +
        '</label>' +
        '<button type="button" id="fd-s02-new-file" class="px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface hover:border-primary cursor-pointer">+ New File</button>' +
        '<button type="button" id="fd-s02-copy-brief" class="inline-flex items-center gap-1 px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary font-mono text-mono-sm hover:opacity-90 cursor-pointer">' +
          '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">content_copy</span>' +
          '<span>Copy Antigravity IDE Build Brief</span>' +
        '</button>' +
      '</div>' +
    '</header>' +
    '<div id="fd-s02-alert-slot"></div>' +
    '<div id="fd-s02-revision-bar" class="p-md rounded bg-surface-container border border-secondary/60 flex flex-wrap items-center gap-sm">' +
      '<span class="font-mono text-mono-sm text-on-secondary-container font-semibold shrink-0">CLIENT REVISION LOOP</span>' +
      '<span id="fd-s02-rev-badge" class="font-mono text-[10px] px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary shrink-0">REV 0/1 INCLUDED</span>' +
      '<span id="fd-s02-ref-badge" class="font-mono text-[10px] px-xs py-0.5 rounded bg-surface text-warning border border-warning shrink-0">NO REF PHOTO</span>' +
      '<input id="fd-s02-revise-input" type="text" placeholder="Paste client feedback (require reference photo before round 2+)..." class="flex-1 min-w-[240px] px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-secondary focus:outline-none">' +
      '<button type="button" id="fd-s02-revise-btn" class="inline-flex items-center gap-1 px-md py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer transition-colors shrink-0">' +
        '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">published_with_changes</span>' +
        '<span>Revise CAD + SVG (Next Rev)</span>' +
      '</button>' +
      '<button type="button" id="fd-s02-fail-hard-btn" class="inline-flex items-center gap-1 px-md py-xs rounded bg-error text-on-error border border-error font-mono text-mono-sm font-semibold hover:opacity-90 cursor-pointer transition-colors shrink-0" title="Flag this matter as FAILED_HARD and log a post-mortem lesson">' +
        '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">dangerous</span>' +
        '<span>FAILED HARD</span>' +
      '</button>' +
    '</div>' +
    '<div class="grid grid-cols-1 lg:grid-cols-[360px_1fr] gap-lg items-start">' +
      '<div class="flex flex-col gap-sm">' +
        '<span class="font-label text-label-sm text-on-surface-variant">PRODUCED MATTER FILES ON DISK</span>' +
        '<div id="fd-s02-file-list" class="flex flex-col gap-xs max-h-96 overflow-y-auto pr-xs">' +
          '<div class="p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface-variant">Loading workspace files…</div>' +
        '</div>' +
      '</div>' +
      '<div class="flex flex-col gap-sm">' +
        '<div class="flex flex-wrap items-center justify-between gap-sm">' +
          '<span id="fd-s02-editor-name" class="font-mono text-mono-sm text-primary">Select a file or click "Draft All Starter Files"</span>' +
          '<div class="flex items-center gap-xs">' +
            '<a id="fd-s02-editor-download" href="#" hidden class="px-sm py-xs rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary">Download</a>' +
            '<button type="button" id="fd-s02-save-btn" disabled class="inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container disabled:opacity-40 cursor-pointer transition-colors">' +
              '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">save</span>' +
              '<span>Save Changes to Disk</span>' +
            '</button>' +
          '</div>' +
        '</div>' +
        '<textarea id="fd-stage02-editor" rows="13" placeholder="Inline co-editor for .md, .csv, .scad, .svg, .json, .txt deliverables…" class="w-full p-md rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface leading-relaxed focus:border-primary focus:outline-none"></textarea>' +
        '<div id="fd-stage02-svg-wrap" hidden class="p-md rounded bg-surface border border-outline-variant flex flex-col gap-xs">' +
          '<span class="font-label text-label-sm text-tertiary">LIVE 2D VECTOR / LASER LAYOUT PREVIEW</span>' +
          '<img id="fd-stage02-svg-preview" alt="SVG Laser Layout Preview" class="w-full max-h-72 object-contain rounded border border-outline-variant bg-[#0B0A10]">' +
        '</div>' +
      '</div>' +
    '</div>';

  telemetry.insertAdjacentElement('afterend', section);

  let activeFileName = '';
  const fileListEl = document.getElementById('fd-s02-file-list');
  const editorEl = document.getElementById('fd-stage02-editor');
  const editorNameEl = document.getElementById('fd-s02-editor-name');
  const saveBtn = document.getElementById('fd-s02-save-btn');
  const dlLink = document.getElementById('fd-s02-editor-download');
  const svgWrap = document.getElementById('fd-stage02-svg-wrap');
  const svgImg = document.getElementById('fd-stage02-svg-preview');
  const hostPathEl = document.getElementById('fd-s02-host-path');
  const s02AlertSlot = document.getElementById('fd-s02-alert-slot');
  const failHardBtn = document.getElementById('fd-s02-fail-hard-btn');
  if (failHardBtn) {
    failHardBtn.addEventListener('click', function () {
      const mid = activeMatterId();
      const inputEl = document.getElementById('fd-s02-revise-input');
      const reason = (inputEl && inputEl.value.trim()) || window.prompt('Why did ' + mid + ' fail hard?', '') || '';
      if (!reason.trim()) return;
      function submitFailHard() {
        failHardBtn.disabled = true;
        return fdApiFetch('/api/matter/fail_hard', {
          method: 'POST',
          body: { matter_id: mid, reason: reason.trim() }
        }).then(function (res) {
          failHardBtn.disabled = false;
          const d = res.data;
          if (res.ok && d && d.status === 'failed_hard' && d.project_ended && d.selectedStage === '05') {
            clearInlineAlert(s02AlertSlot, 'stage02-fail-hard');
            saveLocalOnly({
              matter_id: d.state.matter_id,
              nickname: d.state.nickname || '',
              intake_summary: d.state.intake_summary || '',
              entity: d.state.entity || 'SpatialOps',
              isolated: Boolean(d.state.isolated),
              selectedStage: '05',
              frozenRelease: true,
              gates: d.state.gates || {},
              lastRoute: STAGE_ROUTES['05']
            });
            if (inputEl) inputEl.value = '';
            showToast('Project ended · failure reason queued in Stage 05', 'hold');
            navigateTo(STAGE_ROUTES['05'], 'FAILED_HARD · Stage 05 triage');
            return res;
          }
          renderInlineAlert(s02AlertSlot, {
            id: 'stage02-fail-hard',
            variant: 'error',
            title: 'FAILED_HARD Logging Failed',
            status: res.status,
            message: res.error || 'Could not log FAILED_HARD state.',
            actions: [{ label: 'Retry', icon: 'refresh', variant: 'primary', onClick: submitFailHard }]
          });
          showToast('Failed to log FAILED_HARD: ' + (res.error || 'unknown'), 'error');
          return res;
        });
      }
      submitFailHard();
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

  function openFile(fileObj) {
    const mid = activeMatterId();
    const name = fileObj.name;
    activeFileName = name;
    editorNameEl.textContent = name + ' (' + (fileObj.bytes / 1024).toFixed(1) + ' KB)';
    dlLink.href = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&download=1';
    dlLink.hidden = false;

    if (name.toLowerCase().endsWith('.svg')) {
      svgImg.src = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&t=' + Date.now();
      svgWrap.hidden = false;
    }

    if (!fileObj.editable) {
      editorEl.value = 'Binary asset (' + name + ', ' + fileObj.bytes + ' bytes). Use Download to inspect locally.';
      saveBtn.disabled = true;
      return;
    }
    fetch('/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&raw=1')
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (res) {
        if (!res) return;
        editorEl.value = res.content || '';
        saveBtn.disabled = false;
      })
      .catch(function (err) { console.warn("[flightdeck]", err); });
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
    updateRevisionBadges(files);
    syncChecklistFromFiles(files);
    if (!files.length) {
      fileListEl.innerHTML = '<div class="p-md rounded bg-surface border border-dashed border-outline-variant font-mono text-mono-sm text-on-surface-variant">No deliverables written yet for this matter. Click <strong>Draft All Starter Files</strong> above to generate your Spec, BOM CSV, parametric OpenSCAD &amp; SVG layout.</div>';
      return;
    }
    const mid = activeMatterId();
    fileListEl.innerHTML = '';
    files.forEach(function (f) {
      const row = document.createElement('div');
      row.className = 'p-sm rounded bg-surface border ' + (f.name === activeFileName ? 'border-primary' : 'border-outline-variant') + ' flex items-center justify-between gap-xs';
      const kb = (f.bytes / 1024).toFixed(1) + ' KB';
      row.innerHTML =
        '<div class="flex flex-col min-w-0">' +
          '<span class="font-mono text-mono-sm text-on-surface truncate" title="' + escapeHtml(f.name) + '">' + escapeHtml(f.name) + '</span>' +
          '<span class="font-mono text-[10px] text-on-surface-variant">' + kb + ' · ' + escapeHtml(f.scope) + '</span>' +
        '</div>' +
        '<div class="flex items-center gap-1 shrink-0">' +
          '<button type="button" class="fd-open-file px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary font-mono text-[10px] cursor-pointer">' + (f.editable ? 'Edit' : 'View') + '</button>' +
          '<a href="/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(f.name) + '&download=1" class="px-xs py-0.5 rounded bg-surface-container text-tertiary border border-outline-variant font-mono text-[10px] hover:border-primary">DL</a>' +
        '</div>';
      row.querySelector('.fd-open-file').addEventListener('click', function () {
        openFile(f);
        renderFileList(files);
      });
      fileListEl.appendChild(row);
    });

    const firstSvg = files.find(function (f) { return f.name.toLowerCase().endsWith('.svg'); });
    if (firstSvg) {
      svgImg.src = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(firstSvg.name) + '&t=' + Date.now();
      svgWrap.hidden = false;
    }
  }

  function refreshFiles(autoOpenName) {
    fetch('/api/stage02/files?matter_id=' + encodeURIComponent(activeMatterId()))
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (res) {
        if (!res) return;
        if (hostPathEl && res.host_folder) hostPathEl.textContent = res.host_folder;
        const files = res.files || [];
        renderFileList(files);
        if (autoOpenName) {
          const target = files.find(function (f) { return f.name === autoOpenName; });
          if (target) openFile(target);
        } else if (!activeFileName && files.length) {
          const pref = files.find(function (f) { return f.name.endsWith('_Spec_v1.1.md'); }) || files.find(function (f) { return f.editable; }) || files[0];
          if (pref) openFile(pref);
        }
      })
      .catch(function (err) { console.warn("[flightdeck]", err); });
  }

  function runGenerate(kind, triggerBtn) {
    if (triggerBtn) triggerBtn.disabled = true;
    showToast('Drafting ' + kind.toUpperCase() + ' deliverables into matter folder…', 'ok');
    return fdApiFetch('/api/stage02/generate', {
      method: 'POST',
      body: { matter_id: activeMatterId(), kind: kind }
    }).then(function (res) {
      if (triggerBtn) triggerBtn.disabled = false;
      if (!res.ok || !res.data) {
        renderInlineAlert(s02AlertSlot, {
          id: 'stage02-generate',
          variant: 'error',
          title: 'Deliverable Generation Failed',
          status: res.status,
          message: res.error || 'Could not generate ' + kind + ' deliverables.',
          actions: [{ label: 'Retry', icon: 'refresh', variant: 'primary', onClick: function () { return runGenerate(kind, triggerBtn); } }]
        });
        return res;
      }
      clearInlineAlert(s02AlertSlot, 'stage02-generate');
      const gen = res.data.generated || [];
      renderFileList(res.data.files || []);
      if (gen.length) {
        const found = (res.data.files || []).find(function (f) { return f.name === gen[0]; });
        if (found) openFile(found);
      }
      showToast('Generated ' + gen.length + ' file(s): ' + gen.join(', '), 'ok');
      return res;
    });
  }

  document.getElementById('fd-s02-gen-all').addEventListener('click', function () { runGenerate('all', this); });
  section.querySelectorAll('.fd-s02-gen-btn').forEach(function (b) {
    b.addEventListener('click', function () { runGenerate(b.dataset.genKind, b); });
  });

  function submitSaveActiveFile() {
    if (!activeFileName) return Promise.resolve();
    saveBtn.disabled = true;
    return fdApiFetch('/api/stage02/save', {
      method: 'POST',
      body: { matter_id: activeMatterId(), name: activeFileName, content: editorEl.value }
    }).then(function (res) {
      saveBtn.disabled = false;
      if (!res.ok || !res.data) {
        renderInlineAlert(s02AlertSlot, {
          id: 'stage02-save',
          variant: 'error',
          title: 'Failed to Save ' + activeFileName,
          status: res.status,
          message: res.error || 'Could not save file changes to disk.',
          actions: [{ label: 'Retry', icon: 'refresh', variant: 'primary', onClick: submitSaveActiveFile }]
        });
        return res;
      }
      clearInlineAlert(s02AlertSlot, 'stage02-save');
      renderFileList(res.data.files || []);
      showToast('Saved ' + res.data.saved + ' (' + res.data.bytes + ' bytes)', 'ok');
      return res;
    });
  }
  saveBtn.addEventListener('click', submitSaveActiveFile);

  const newFileBtn = document.getElementById('fd-s02-new-file');
  newFileBtn.addEventListener('click', function () {
    const name = window.prompt('Enter new filename (e.g. notes.md, bracket.scad, cutlist.csv):', 'build_notes.md');
    if (!name || !name.trim()) return;
    const trimmed = name.trim();
    function submitNewFile() {
      newFileBtn.disabled = true;
      return fdApiFetch('/api/stage02/save', {
        method: 'POST',
        body: { matter_id: activeMatterId(), name: trimmed, content: '# ' + trimmed + '\n\n' }
      }).then(function (res) {
        newFileBtn.disabled = false;
        if (!res.ok || !res.data) {
          renderInlineAlert(s02AlertSlot, {
            id: 'stage02-new-file',
            variant: 'error',
            title: 'Failed to Create ' + trimmed,
            status: res.status,
            message: res.error || 'Could not create new file on disk.',
            actions: [{ label: 'Retry', icon: 'refresh', variant: 'primary', onClick: submitNewFile }]
          });
          return res;
        }
        clearInlineAlert(s02AlertSlot, 'stage02-new-file');
        renderFileList(res.data.files || []);
        const created = (res.data.files || []).find(function (f) { return f.name === res.data.saved; });
        if (created) openFile(created);
        showToast('Created ' + res.data.saved, 'ok');
        return res;
      });
    }
    submitNewFile();
  });

  document.getElementById('fd-s02-upload-input').addEventListener('change', function () {
    const files = Array.from(this.files || []);
    if (!files.length) return;
    files.forEach(function (file) {
      const reader = new FileReader();
      reader.onload = function () {
        const base64Data = reader.result;
        function submitUpload() {
          return fdApiFetch('/api/stage02/save', {
            method: 'POST',
            body: { matter_id: activeMatterId(), name: file.name, base64_data: base64Data }
          }).then(function (res) {
            if (!res.ok || !res.data) {
              renderInlineAlert(s02AlertSlot, {
                id: 'stage02-upload',
                variant: 'error',
                title: 'Upload Failed: ' + file.name,
                status: res.status,
                message: res.error || 'Could not upload file to matter folder.',
                actions: [{ label: 'Retry', icon: 'refresh', variant: 'primary', onClick: submitUpload }]
              });
              return res;
            }
            clearInlineAlert(s02AlertSlot, 'stage02-upload');
            renderFileList(res.data.files || []);
            showToast('Uploaded ' + res.data.saved + ' (' + (res.data.bytes / 1024).toFixed(1) + ' KB)', 'ok');
            return res;
          });
        }
        submitUpload();
      };
      reader.readAsDataURL(file);
    });
    this.value = '';
  });

  document.getElementById('fd-s02-copy-brief').addEventListener('click', function () {
    const s = loadState();
    const disc = parseLocalDiscovery(s);
    const qLines = (disc.questions || []).map(function (q) { return '- ' + q.id + ' ' + q.question + ': ' + q.answer; }).join('\n');
    const briefText =
      'Co-build deliverables for SpatialOps Flightdeck matter ' + activeMatterId() +
      (s.nickname ? (' ("' + s.nickname + '")') : '') +
      ' [' + (s.entity || 'SpatialOps') + '].\n' +
      'Drop final files directly into: ' + (hostPathEl ? hostPathEl.textContent : 'C:\\spatialops-flightdeck\\data\\') + '\n' +
      'Scope Brief: ' + (s.intake_summary || 'See Stage 00/01') + '\n' +
      (qLines ? ('Locked Specs:\n' + qLines + '\n') : '') +
      'Targets: Spec (.md), BOM (.csv), parametric OpenSCAD (.scad) / laser SVG/DXF / STL.';
    copyTextWithToast(briefText, 'Antigravity IDE Build Brief');
  });

  const reviseBtn = document.getElementById('fd-s02-revise-btn');
  const reviseInput = document.getElementById('fd-s02-revise-input');
  if (reviseBtn && reviseInput) {
    reviseBtn.addEventListener('click', function () {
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
      if (atCap && noRef) {
        const ok = window.confirm('No reference photo is attached and you are past the 1 included revision (+$40/round). Continue generating another blind rendition anyway?');
        if (!ok) return;
      }
      function submitRevise() {
        reviseBtn.disabled = true;
        showToast('Revising parametric OpenSCAD & 2D SVG laser layout…', 'ok');
        return fdApiFetch('/api/stage02/revise', {
          method: 'POST',
          body: { matter_id: activeMatterId(), feedback: fb }
        }).then(function (res) {
          reviseBtn.disabled = false;
          if (!res.ok || !res.data || !res.data.revision) {
            renderInlineAlert(s02AlertSlot, {
              id: 'stage02-revise',
              variant: 'error',
              title: 'CAD Revision Failed',
              status: res.status,
              message: res.error || 'Revision endpoint failed.',
              actions: [{ label: 'Retry', icon: 'refresh', variant: 'primary', onClick: submitRevise }]
            });
            return res;
          }
          clearInlineAlert(s02AlertSlot, 'stage02-revise');
          saveLocalOnly({ revision: res.data.revision });
          renderFileList(res.data.files || []);
          const svgName = (res.data.generated || []).find(function (n) { return n.endsWith('.svg'); });
          const target = (res.data.files || []).find(function (f) { return f.name === svgName; });
          if (target) openFile(target);
          reviseInput.value = '';
          showToast('Generated ' + res.data.revision + ' (' + res.data.params.branch_tiers + ' tiers' + (res.data.params.secondary_forks ? ' + forks' : '') + ') — previous rev preserved', 'ok');
          return res;
        });
      }
      submitRevise();
    });
  }

  refreshFiles();
}

