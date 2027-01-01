/* Shared Drag-and-Drop Uploader & Stage 01/02 Reinject Modal — SpatialOps, LLC FlightDeck */
'use strict';

(function (global) {
  const MAX_STAGE02_UPLOAD_BYTES = 10 * 1024 * 1024; // 10 MiB (matches backend/routes_stage02.py)

  const ALLOWED_STAGE02_SAVE_EXTS = [
    '.md', '.csv', '.scad', '.svg', '.txt', '.json', '.typ', '.yaml', '.yml',
    '.pdf', '.stl', '.dxf', '.step', '.stp', '.3mf', '.obj',
    '.png', '.jpg', '.jpeg', '.webp', '.zip'
  ];

  const BLOCKED_DB_EXTS = ['.db', '.sqlite', '.sqlite3', '.db-wal', '.db-shm'];

  const STAGE_OPTIONS = [
    { value: '02', label: '02 Build' },
    { value: '02c', label: '02c Pre-Compile QA' },
    { value: '03-m1', label: '03-M1 Quote Gate' },
    { value: '03-m2', label: '03-M2 Invoice' },
    { value: '04', label: '04 Drive Catalog' },
    { value: '05', label: '05 Ship / Audit' }
  ];

  function formatUploadBytes(bytes) {
    return global.fmtBytes(bytes, { mbDecimals: 2, mbUnit: 'MiB' });
  }

  function extractFileExtension(filename) {
    const name = String(filename || '').trim();
    const dot = name.lastIndexOf('.');
    if (dot <= 0 || dot === name.length - 1) return '';
    return name.slice(dot).toLowerCase();
  }

  function validateUploadFile(file, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const maxBytes = typeof opts.maxBytes === 'number' && opts.maxBytes > 0
      ? opts.maxBytes
      : MAX_STAGE02_UPLOAD_BYTES;
    const allowedExts = Array.isArray(opts.allowedExtensions) && opts.allowedExtensions.length
      ? opts.allowedExtensions.map(function (e) { return String(e).toLowerCase(); })
      : ALLOWED_STAGE02_SAVE_EXTS;

    if (!file || typeof file.name !== 'string' || !file.name.trim()) {
      return { ok: false, code: 'invalid_file', reason: 'Invalid or unnamed file.' };
    }

    const name = file.name.trim();
    const lowerName = name.toLowerCase();
    const ext = extractFileExtension(name);

    const isBlockedDb = BLOCKED_DB_EXTS.some(function (blocked) {
      return lowerName.endsWith(blocked);
    });
    if (isBlockedDb) {
      return {
        ok: false,
        code: 'blocked_db_file',
        reason: name + ': database files (' + (ext || lowerName) + ') are blocked.'
      };
    }

    if (!ext || allowedExts.indexOf(ext) === -1) {
      return {
        ok: false,
        code: 'disallowed_file_extension',
        reason: 'disallowed_file_extension: ' + name + ' (' + (ext || '(none)') + '). Allowed: ' + allowedExts.join(', ')
      };
    }

    const size = typeof file.size === 'number' ? file.size : 0;
    if (size > maxBytes) {
      return {
        ok: false,
        code: 'file_too_large',
        reason: 'file_too_large: ' + name + ' (' + formatUploadBytes(size) + ' exceeds max ' + formatUploadBytes(maxBytes) + ').'
      };
    }

    return { ok: true, code: 'ok', reason: '' };
  }

  function validateStage02UploadFile(file) {
    return validateUploadFile(file, {
      maxBytes: MAX_STAGE02_UPLOAD_BYTES,
      allowedExtensions: ALLOWED_STAGE02_SAVE_EXTS
    });
  }

  function getErrorRemediationHint(data, status) {
    if (!data || typeof data !== 'object') {
      if (status === 403) return 'Check your authentication token, Cloudflare Access session, or avenue permissions.';
      if (status === 404) return 'Verify the active matter ID exists in this workspace before retrying.';
      if (status === 413) return 'Reduce file size below 10 MiB before uploading.';
      return '';
    }
    const code = String(data.error || '').trim();
    if (code === 'QUOTE_BRAKE_ENGAGED') {
      return 'Remediation: Approve the 03-M1 Commercial Quote Gate (or set pricing_tier to PILOT_ZERO) before advancing.';
    }
    if (code === 'MATTER_FROZEN') {
      return 'Remediation: Unfreeze the matter or clear gate 02 FAILED_HARD before modifying or reinjecting.';
    }
    if (code === 'STAGE_PRECONDITION_FAILED') {
      const bg = data.blocking_gate && typeof data.blocking_gate === 'object' ? data.blocking_gate : null;
      if (bg && bg.stage) {
        return 'Remediation: Complete predecessor Stage ' + bg.stage + ' (' + (bg.required || 'required gate') + ') first.';
      }
      return 'Remediation: Complete required predecessor stage gates before advancing.';
    }
    if (code === 'matter_id_mismatch') {
      return 'Remediation: Set payload "matter_id" to match the active matter (' + (data.path || 'active matter') + ').';
    }
    if (code === 'invalid_revision') {
      return 'Remediation: Use a valid revision string such as v1.1 or v1.2.';
    }
    if (code === 'invalid_brand') {
      return 'Remediation: Select a valid operating entity for this workspace.';
    }
    if (code === 'FORBIDDEN_AVENUE') {
      return 'Remediation: Switch to an operating avenue permitted for your role.';
    }
    if (code === 'disallowed_file_extension') {
      const allowed = Array.isArray(data.allowed_extensions) ? data.allowed_extensions.join(', ') : '';
      return allowed ? ('Remediation: Use one of the allowed extensions: ' + allowed + '.') : 'Remediation: Upload a supported file extension.';
    }
    if (code === 'file_too_large') {
      return 'Remediation: Keep uploads under ' + formatUploadBytes(data.max_bytes || MAX_STAGE02_UPLOAD_BYTES) + '.';
    }
    if (code === 'feedback is required') {
      return 'Remediation: Enter non-empty revision instructions before submitting.';
    }
    if (code === 'matter_not_found') {
      return 'Remediation: Select or create an existing matter before submitting.';
    }
    return '';
  }

  function formatStructuredApiError(res, fallbackLabel) {
    const status = res && typeof res.status === 'number' ? res.status : 0;
    const data = res && res.data && typeof res.data === 'object' ? res.data : null;
    const parts = [];

    if (data) {
      const errCode = typeof data.error === 'string' && data.error.trim() ? data.error.trim() : '';
      const msg = typeof data.message === 'string' && data.message.trim() ? data.message.trim() : '';
      const detail = typeof data.detail === 'string' && data.detail.trim() ? data.detail.trim() : '';

      if (msg) {
        parts.push(errCode && msg.indexOf(errCode) === -1 ? (errCode + ': ' + msg) : msg);
      } else if (detail) {
        parts.push(errCode ? (errCode + ': ' + detail) : detail);
      } else if (errCode) {
        parts.push(errCode);
      }
    }

    if (!parts.length) {
      const baseMsg = (res && typeof res.errorMessage === 'string' && res.errorMessage.trim())
        ? res.errorMessage.trim()
        : (fallbackLabel || 'Request failed');
      parts.push(baseMsg);
    }

    const prefix = status ? ('HTTP ' + status + ' — ') : '';
    const message = prefix + parts.join(' ');
    const hint = getErrorRemediationHint(data, status);
    return {
      status: status,
      code: data && data.error ? String(data.error) : '',
      message: message,
      hint: hint,
      fullText: hint ? (message + ' ' + hint) : message
    };
  }

  function hasDraggedFiles(evt) {
    const dt = evt && evt.dataTransfer;
    if (!dt) return false;
    if (dt.files && dt.files.length > 0) return true;
    if (dt.types) {
      const types = Array.from(dt.types);
      return types.indexOf('Files') !== -1 || types.indexOf('application/x-moz-file') !== -1;
    }
    return false;
  }

  function createUploadCloudSvg() {
    return (
      '<svg aria-hidden="true" class="fd-dropzone-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor">' +
        '<path d="M7 16a4 4 0 01-.88-7.903A5 5 0 1115.9 6L16 6a5 5 0 011 9.9M15 13l-3-3m0 0l-3 3m3-3v12" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"></path>' +
      '</svg>'
    );
  }

  function createFlightDeckDropzone(options) {
    const opts = options && typeof options === 'object' ? options : {};
    const maxBytes = typeof opts.maxBytes === 'number' && opts.maxBytes > 0
      ? opts.maxBytes
      : MAX_STAGE02_UPLOAD_BYTES;
    const allowedExts = Array.isArray(opts.allowedExtensions) && opts.allowedExtensions.length
      ? opts.allowedExtensions.map(function (e) { return String(e).toLowerCase(); })
      : ALLOWED_STAGE02_SAVE_EXTS;
    const multiple = opts.multiple !== false;
    const compact = Boolean(opts.compact);
    const dzId = opts.id || ('fd-dropzone-' + Math.random().toString(36).slice(2, 8));

    const wrapper = document.createElement('div');
    wrapper.className = 'fd-dropzone-wrap';

    const zone = document.createElement('button');
    zone.type = 'button';
    zone.id = dzId;
    zone.className = 'fd-dropzone' + (compact ? ' fd-dropzone--compact' : '');
    const defaultTitle = opts.title || ('Drop CAD, SVG, PDF, or JSON files here (max ' + formatUploadBytes(maxBytes).replace('.00 ', ' ') + ')');
    const defaultAriaLabel = opts.ariaLabel || (compact ? 'Drop a .json payload file here or browse' : (defaultTitle + ' Browse files'));
    zone.dataset.purpose = 'file-dropzone';

    const fileInput = opts.fileInput || document.createElement('input');
    if (!opts.fileInput) {
      fileInput.type = 'file';
      fileInput.id = dzId + '-input';
      fileInput.className = 'sr-only';
      fileInput.multiple = multiple;
      fileInput.accept = allowedExts.join(',');
      fileInput.setAttribute('aria-label', opts.fileInputLabel || defaultAriaLabel);
      fileInput.setAttribute('aria-hidden', 'true');
      fileInput.tabIndex = -1;
    }

    let hintEl = null;
    if (compact) {
      zone.innerHTML =
        '<span class="fd-dropzone-title">' +
          (opts.titleHtml || ('Drop a <span class="fd-dropzone-accent">.json</span> payload file here or <span class="fd-dropzone-browse-link">browse</span>')) +
        '</span>';
    } else {
      const defaultHint = opts.hint || ('Allowed: ' + allowedExts.slice(0, 6).join(', ') + (allowedExts.length > 6 ? (' (+' + (allowedExts.length - 6) + ' more)') : ''));
      zone.innerHTML =
        '<span class="fd-dropzone-icon-badge">' + createUploadCloudSvg() + '</span>' +
        '<span class="fd-dropzone-title"></span>' +
        '<span class="fd-dropzone-action"><span class="fd-dropzone-browse-link">Browse files</span></span>';
      const titleEl = zone.querySelector('.fd-dropzone-title');
      if (titleEl) titleEl.textContent = defaultTitle;
      hintEl = document.createElement('p');
      hintEl.id = dzId + '-hint';
      hintEl.className = 'fd-dropzone-hint';
      hintEl.textContent = defaultHint;
      zone.setAttribute('aria-describedby', hintEl.id);
    }

    const statusList = document.createElement('div');
    statusList.id = dzId + '-status';
    statusList.className = 'fd-dropzone-status';
    statusList.setAttribute('role', 'status');
    statusList.setAttribute('aria-live', 'polite');
    statusList.hidden = true;

    wrapper.appendChild(zone);
    if (hintEl) {
      wrapper.appendChild(hintEl);
    }
    if (!opts.fileInput) {
      wrapper.appendChild(fileInput);
    }
    wrapper.appendChild(statusList);

    function clearStatus() {
      statusList.textContent = '';
      statusList.hidden = true;
      delete zone.dataset.validationState;
    }

    function addStatusItem(text, tone) {
      statusList.hidden = false;
      const item = document.createElement('div');
      item.className = 'fd-dropzone-status-item fd-dropzone-status-item--' + (tone || 'info');
      item.textContent = text;
      statusList.appendChild(item);
      if (tone === 'error') {
        zone.dataset.validationState = 'error';
      } else if (!zone.dataset.validationState) {
        zone.dataset.validationState = 'ok';
      }
      return item;
    }

    function updateStatusItem(itemEl, text, tone) {
      if (!itemEl) return;
      itemEl.className = 'fd-dropzone-status-item fd-dropzone-status-item--' + (tone || 'info');
      itemEl.textContent = text;
    }

    function handleFileList(rawFiles) {
      const files = Array.from(rawFiles || []);
      if (!files.length) return { accepted: [], rejected: [] };
      const listToProcess = multiple ? files : [files[0]];
      const accepted = [];
      const rejected = [];

      clearStatus();

      listToProcess.forEach(function (file) {
        const check = validateUploadFile(file, {
          maxBytes: maxBytes,
          allowedExtensions: allowedExts
        });
        if (check.ok) {
          accepted.push(file);
        } else {
          rejected.push({ file: file, code: check.code, reason: check.reason });
          addStatusItem(check.reason, 'error');
        }
      });

      if (rejected.length && typeof opts.onFilesRejected === 'function') {
        opts.onFilesRejected(rejected, {
          clearStatus: clearStatus,
          addStatusItem: addStatusItem,
          updateStatusItem: updateStatusItem
        });
      }

      if (accepted.length && typeof opts.onFilesAccepted === 'function') {
        opts.onFilesAccepted(accepted, {
          clearStatus: clearStatus,
          addStatusItem: addStatusItem,
          updateStatusItem: updateStatusItem
        });
      }

      return { accepted: accepted, rejected: rejected };
    }

    let dragDepth = 0;

    zone.addEventListener('dragenter', function (e) {
      if (!hasDraggedFiles(e)) return;
      e.preventDefault();
      dragDepth += 1;
      zone.classList.add('fd-dropzone--active');
    });

    zone.addEventListener('dragover', function (e) {
      if (!hasDraggedFiles(e)) return;
      e.preventDefault();
      if (e.dataTransfer) {
        try {
          e.dataTransfer.dropEffect = 'copy';
        } catch (err) {
          console.warn('[flightdeck-upload] unable to set dropEffect:', err);
        }
      }
      zone.classList.add('fd-dropzone--active');
    });

    zone.addEventListener('dragleave', function (e) {
      if (!hasDraggedFiles(e)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (dragDepth === 0) {
        zone.classList.remove('fd-dropzone--active');
      }
    });

    zone.addEventListener('drop', function (e) {
      if (!hasDraggedFiles(e)) return;
      e.preventDefault();
      dragDepth = 0;
      zone.classList.remove('fd-dropzone--active');
      const dropped = e.dataTransfer && e.dataTransfer.files ? e.dataTransfer.files : [];
      handleFileList(dropped);
    });

    function triggerPicker() {
      if (fileInput && typeof fileInput.click === 'function') {
        fileInput.click();
      }
    }

    zone.addEventListener('click', function (e) {
      if (e && e.target && typeof e.target.closest === 'function' && e.target.closest('a[href]')) {
        return;
      }
      triggerPicker();
    });

    if (!opts.fileInput) {
      fileInput.addEventListener('change', function () {
        const picked = fileInput.files ? Array.from(fileInput.files) : [];
        if (picked.length) {
          handleFileList(picked);
        }
        fileInput.value = '';
      });
    }

    if (opts.container && typeof opts.container.appendChild === 'function') {
      opts.container.appendChild(wrapper);
    }

    return {
      wrapper: wrapper,
      zone: zone,
      fileInput: fileInput,
      statusList: statusList,
      handleFileList: handleFileList,
      clearStatus: clearStatus,
      addStatusItem: addStatusItem,
      updateStatusItem: updateStatusItem
    };
  }

  function resolveActiveMatterContext(options) {
    const opts = options && typeof options === 'object' ? options : {};
    const state = typeof global.loadState === 'function' ? global.loadState() : {};
    const mid = opts.matterId || (typeof global.activeMatterId === 'function' ? global.activeMatterId() : (state.matter_id || ''));
    const revision = String(opts.revision || state.revision || '').trim();
    const entity = String(opts.entity || state.entity || '').trim();
    const nickname = opts.nickname != null
      ? String(opts.nickname).trim()
      : String(state.nickname || '').trim();
    const isolated = typeof opts.isolated === 'boolean' ? opts.isolated : (state.isolated !== false);
    const defaultStage = String(opts.defaultStage || state.selectedStage || '02').trim();
    const summary = opts.initialSummary != null
      ? String(opts.initialSummary)
      : String(state.intake_summary || '');
    return {
      state: state,
      matter_id: mid,
      revision: revision,
      entity: entity,
      nickname: nickname,
      isolated: isolated,
      defaultStage: defaultStage,
      summary: summary
    };
  }

  function normalizeLockedSpecsInput(rawSpecs) {
    if (Array.isArray(rawSpecs)) {
      return rawSpecs.map(function (item) { return String(item); });
    }
    if (rawSpecs && typeof rawSpecs === 'object') {
      return Object.keys(rawSpecs).map(function (k) {
        return k + ': ' + String(rawSpecs[k]);
      });
    }
    if (typeof rawSpecs === 'string' && rawSpecs.trim()) {
      return [rawSpecs.trim()];
    }
    return [];
  }

  function openReinjectModal(options) {
    const opts = options && typeof options === 'object' ? options : {};
    const ctx = resolveActiveMatterContext(opts);
    const existing = document.getElementById('fd-reinject-modal');
    if (existing) {
      if (existing._fdDialog && typeof existing._fdDialog.destroy === 'function') {
        existing._fdDialog.destroy();
      }
      if (existing.parentNode) {
        existing.parentNode.removeChild(existing);
      }
    }

    const triggerEl = opts.triggerEl || (typeof document !== 'undefined' ? document.activeElement : null);

    const backdrop = document.createElement('div');
    backdrop.id = 'fd-reinject-modal';
    backdrop.className = 'fd-reinject-backdrop';
    backdrop.hidden = true;
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.setAttribute('aria-labelledby', 'fd-reinject-modal-title');
    backdrop.setAttribute('tabindex', '-1');

    const dialog = document.createElement('div');
    dialog.className = 'fd-reinject-dialog';

    const classificationText = ctx.isolated ? 'CLIENT-ISOLATED' : 'INTERNAL';
    const classificationClass = ctx.isolated
      ? 'fd-classification-badge fd-classification-badge--isolated'
      : 'fd-classification-badge fd-classification-badge--internal';

    const stageOptionsHtml = STAGE_OPTIONS.map(function (opt) {
      const selected = opt.value === ctx.defaultStage ? ' selected' : '';
      return '<option value="' + opt.value + '"' + selected + '>' + opt.label + '</option>';
    }).join('');

    const initialPayload = {
      matter_id: ctx.matter_id,
      next_stage: ctx.defaultStage,
      locked_specs: []
    };
    if (ctx.revision) initialPayload.revision = ctx.revision;
    if (ctx.entity) initialPayload.entity = ctx.entity;
    if (ctx.nickname) initialPayload.nickname = ctx.nickname;
    if (ctx.summary) initialPayload.inference_summary = ctx.summary;

    dialog.innerHTML =
      '<div class="fd-reinject-header">' +
        '<div class="fd-reinject-title-group">' +
          '<h2 id="fd-reinject-modal-title" class="fd-reinject-title">' +
            'Re-inject Code / Spec ' +
            '<span class="fd-reinject-matter-id">for ' + global.escapeHtml(ctx.matter_id) + '</span>' +
          '</h2>' +
          '<span class="' + classificationClass + '" data-classification="' + classificationText + '">' + classificationText + '</span>' +
          '<span class="fd-reinject-entity-badge">' + global.escapeHtml(ctx.entity) + '</span>' +
        '</div>' +
        '<button type="button" id="fd-reinject-close" aria-label="Close modal" class="fd-reinject-close-btn">✕</button>' +
      '</div>' +
      '<div class="fd-reinject-body">' +
        '<div class="fd-reinject-grid">' +
          '<div class="fd-reinject-field">' +
            '<label for="fd-reinject-stage" class="font-mono text-mono-sm fd-reinject-label">TARGET STAGE</label>' +
            '<select id="fd-reinject-stage" class="fd-reinject-input">' + stageOptionsHtml + '</select>' +
          '</div>' +
          '<div class="fd-reinject-field">' +
            '<label for="fd-reinject-revision" class="font-mono text-mono-sm fd-reinject-label">REVISION</label>' +
            '<input id="fd-reinject-revision" type="text" value="' + global.escapeHtml(ctx.revision) + '" placeholder="v1.2" class="fd-reinject-input">' +
          '</div>' +
        '</div>' +
        '<div id="fd-reinject-drop-host"></div>' +
        '<div class="fd-reinject-field">' +
          '<label for="fd-reinject-payload-input" class="font-mono text-mono-sm fd-reinject-label">PAYLOAD JSON (INFERENCE SUMMARY &amp; LOCKED SPECS)</label>' +
          '<textarea id="fd-reinject-payload-input" rows="7" class="fd-reinject-textarea"></textarea>' +
        '</div>' +
        '<div id="fd-reinject-error" hidden role="alert" class="fd-reinject-error"></div>' +
      '</div>' +
      '<div class="fd-reinject-footer">' +
        '<button type="button" id="fd-reinject-cancel" class="fd-reinject-cancel-btn">Cancel</button>' +
        '<button type="button" id="fd-reinject-submit" class="fd-reinject-submit-btn">Re-inject Payload</button>' +
      '</div>';

    backdrop.appendChild(dialog);
    document.body.appendChild(backdrop);

    const stageSelect = dialog.querySelector('#fd-reinject-stage');
    const revInput = dialog.querySelector('#fd-reinject-revision');
    const payloadInput = dialog.querySelector('#fd-reinject-payload-input');
    const errorBox = dialog.querySelector('#fd-reinject-error');
    const cancelBtn = dialog.querySelector('#fd-reinject-cancel');
    const closeBtn = dialog.querySelector('#fd-reinject-close');
    const submitBtn = dialog.querySelector('#fd-reinject-submit');
    const dropHost = dialog.querySelector('#fd-reinject-drop-host');

    if (payloadInput) {
      payloadInput.value = JSON.stringify(initialPayload, null, 2);
    }

    function showModalError(msg, hint) {
      if (!errorBox) return;
      errorBox.textContent = hint ? (msg + ' ' + hint) : msg;
      errorBox.hidden = false;
    }

    function clearModalError() {
      if (!errorBox) return;
      errorBox.textContent = '';
      errorBox.hidden = true;
    }

    if (dropHost) {
      createFlightDeckDropzone({
        container: dropHost,
        id: 'fd-reinject-json-dropzone',
        compact: true,
        multiple: false,
        allowedExtensions: ['.json'],
        maxBytes: MAX_STAGE02_UPLOAD_BYTES,
        ariaLabel: 'Drop a .json payload file here or browse',
        onFilesAccepted: function (files, helpers) {
          clearModalError();
          const f = files[0];
          const reader = new FileReader();
          reader.onload = function () {
            const rawText = String(reader.result || '');
            try {
              const parsed = JSON.parse(rawText);
              if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
                showModalError('Dropped JSON file must contain a top-level JSON object.');
                return;
              }
              if (payloadInput) {
                payloadInput.value = JSON.stringify(parsed, null, 2);
              }
              if (parsed.revision && revInput) {
                revInput.value = String(parsed.revision).trim();
              }
              if (parsed.next_stage && stageSelect) {
                const targetVal = String(parsed.next_stage).trim();
                const matchOpt = STAGE_OPTIONS.find(function (o) { return o.value === targetVal || targetVal.indexOf(o.value) === 0; });
                if (matchOpt) stageSelect.value = matchOpt.value;
              }
              helpers.addStatusItem('Loaded ' + f.name + ' (' + formatUploadBytes(f.size) + ')', 'ok');
            } catch (err) {
              console.warn('[flightdeck-upload] dropped JSON parse failed:', err);
              showModalError('Invalid JSON in ' + f.name + ': ' + (err && err.message ? err.message : 'parse error'));
            }
          };
          reader.onerror = function () {
            showModalError('Unable to read ' + f.name + '.');
          };
          reader.readAsText(f);
        }
      });
    }

    let dialogCtrl = null;
    function cleanupModal() {
      if (dialogCtrl && typeof dialogCtrl.destroy === 'function') {
        dialogCtrl.destroy();
      }
      if (backdrop.parentNode) {
        backdrop.parentNode.removeChild(backdrop);
      }
    }
    if (typeof global.createAccessibleDialog === 'function') {
      dialogCtrl = global.createAccessibleDialog(backdrop, {
        labelledBy: 'fd-reinject-modal-title',
        initialFocus: '#fd-reinject-payload-input',
        onClose: cleanupModal
      });
      backdrop._fdDialog = dialogCtrl;
    }

    function closeModal() {
      if (dialogCtrl) {
        dialogCtrl.close({ restoreFocus: true });
        return;
      }
      backdrop.hidden = true;
      cleanupModal();
      if (triggerEl && typeof triggerEl.focus === 'function' && triggerEl.isConnected !== false) {
        try {
          triggerEl.focus();
        } catch (err) {
          console.warn('[flightdeck-upload] focus restore failed:', err);
        }
      }
    }

    if (closeBtn) closeBtn.addEventListener('click', closeModal);
    if (cancelBtn) cancelBtn.addEventListener('click', closeModal);
    backdrop.addEventListener('click', function (e) {
      if (e && e.target === backdrop) closeModal();
    });

    if (payloadInput) {
      payloadInput.addEventListener('input', clearModalError);
    }

    if (submitBtn) {
      submitBtn.addEventListener('click', function () {
        clearModalError();
        let parsed;
        try {
          parsed = JSON.parse(String((payloadInput && payloadInput.value) || '').trim());
        } catch (err) {
          console.warn('[flightdeck-upload] reinject payload JSON parse error:', err);
          showModalError('Invalid JSON payload: ' + (err && err.message ? err.message : 'check syntax'));
          if (payloadInput && typeof payloadInput.focus === 'function') payloadInput.focus();
          return;
        }

        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          showModalError('Payload must be a JSON object with matter_id, inference_summary, and locked_specs.');
          return;
        }

        const targetMid = String(parsed.matter_id || ctx.matter_id).trim();
        const rev = String((revInput && revInput.value) || parsed.revision || ctx.revision || '').trim();
        const nextStage = String((stageSelect && stageSelect.value) || parsed.next_stage || ctx.defaultStage || '').trim();
        const entity = String(parsed.entity || ctx.entity || '').trim();
        const nickname = String(parsed.nickname || ctx.nickname || '').trim();
        const rawSummary = parsed.inference_summary != null
          ? String(parsed.inference_summary)
          : (parsed.intake_summary != null ? String(parsed.intake_summary) : '');
        const inferenceSummary = rawSummary.trim();
        const lockedSpecs = normalizeLockedSpecsInput(parsed.locked_specs);

        const requestBody = Object.assign({}, parsed, {
          matter_id: targetMid,
          locked_specs: lockedSpecs
        });
        if (rev) {
          requestBody.revision = rev;
        } else {
          delete requestBody.revision;
        }
        if (entity) {
          requestBody.entity = entity;
        } else {
          delete requestBody.entity;
        }
        if (nickname) {
          requestBody.nickname = nickname;
        } else {
          delete requestBody.nickname;
        }
        if (nextStage) {
          requestBody.next_stage = nextStage;
        } else {
          delete requestBody.next_stage;
        }
        if (inferenceSummary) {
          requestBody.inference_summary = inferenceSummary;
        } else {
          delete requestBody.inference_summary;
        }

        submitBtn.disabled = true;
        const origLabel = submitBtn.textContent;
        submitBtn.textContent = 'Re-injecting…';

        const endpoint = '/api/matters/' + encodeURIComponent(ctx.matter_id) + '/reinject';
        const fetcher = typeof global.apiFetch === 'function' ? global.apiFetch : null;
        if (!fetcher) {
          submitBtn.disabled = false;
          submitBtn.textContent = origLabel;
          showModalError('Workspace API client (apiFetch) is unavailable.');
          return;
        }

        fetcher(endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(requestBody)
        }).then(function (res) {
          submitBtn.disabled = false;
          submitBtn.textContent = origLabel;

          if (!res || !res.ok) {
            const errInfo = formatStructuredApiError(res, 'Re-inject failed');
            showModalError(errInfo.message, errInfo.hint);
            if (typeof global.showToast === 'function') {
              global.showToast(errInfo.fullText, 'error');
            }
            return;
          }

          const data = res.data || {};
          const serverState = data.state && typeof data.state === 'object' ? data.state : null;
          if (serverState && typeof global.applyServerStateLocal === 'function') {
            global.applyServerStateLocal(serverState);
          } else if (typeof global.saveLocalOnly === 'function') {
            if (serverState) {
              global.saveLocalOnly(serverState);
            } else {
              const localPatch = {};
              if (data.selectedStage || nextStage) localPatch.selectedStage = data.selectedStage || nextStage;
              if (rev) localPatch.revision = rev;
              if (entity) localPatch.entity = entity;
              if (nickname) localPatch.nickname = nickname;
              if (inferenceSummary) localPatch.intake_summary = inferenceSummary;
              global.saveLocalOnly(localPatch);
            }
          }
          if (typeof global.showToast === 'function') {
            global.showToast(
              'Re-injected ' + (data.matter_id || ctx.matter_id) + ' -> Stage ' + (data.selectedStage || nextStage),
              'ok'
            );
          }
          if (typeof opts.onSuccess === 'function') {
            opts.onSuccess(data);
          }
          closeModal();
        }).catch(function (err) {
          console.warn('[flightdeck-upload] reinject request error:', err);
          submitBtn.disabled = false;
          submitBtn.textContent = origLabel;
          const msg = err && err.message ? ('Network error: ' + err.message) : 'Network error calling reinject endpoint.';
          showModalError(msg);
          if (typeof global.showToast === 'function') {
            global.showToast(msg, 'error');
          }
        });
      });
    }

    if (dialogCtrl) {
      dialogCtrl.open(triggerEl);
    } else {
      backdrop.hidden = false;
      if (payloadInput && typeof payloadInput.focus === 'function') {
        payloadInput.focus();
      }
    }

    return {
      backdrop: backdrop,
      dialog: dialog,
      close: closeModal
    };
  }

  global.MAX_STAGE02_UPLOAD_BYTES = MAX_STAGE02_UPLOAD_BYTES;
  global.ALLOWED_STAGE02_SAVE_EXTS = ALLOWED_STAGE02_SAVE_EXTS;
  global.validateUploadFile = validateUploadFile;
  global.validateStage02UploadFile = validateStage02UploadFile;
  global.formatStructuredApiError = formatStructuredApiError;
  global.createFlightDeckDropzone = createFlightDeckDropzone;
  global.openReinjectModal = openReinjectModal;
  global.FlightDeckUpload = {
    MAX_STAGE02_UPLOAD_BYTES: MAX_STAGE02_UPLOAD_BYTES,
    ALLOWED_STAGE02_SAVE_EXTS: ALLOWED_STAGE02_SAVE_EXTS,
    formatUploadBytes: formatUploadBytes,
    extractFileExtension: extractFileExtension,
    validateUploadFile: validateUploadFile,
    validateStage02UploadFile: validateStage02UploadFile,
    formatStructuredApiError: formatStructuredApiError,
    createFlightDeckDropzone: createFlightDeckDropzone,
    openReinjectModal: openReinjectModal
  };
})(typeof window !== 'undefined' ? window : globalThis);
