/* Auto-split from flightdeck-nav.js — SpatialOps, LLC Flightdeck */
'use strict';

let __fdPdfPreviewSeq = 0;

function _fdActionsIsTenantHost() {
  return Boolean(
    window.FlightDeckBranding &&
    typeof window.FlightDeckBranding.isTenantSubdomainHost === 'function' &&
    window.FlightDeckBranding.isTenantSubdomainHost()
  );
}
function _fdActionsTenantLabel() {
  const tb = window.__fdTenantBrand;
  const ds = (document.documentElement && document.documentElement.dataset) || {};
  return String((tb && tb.display_name) || ds.tenantName || 'White-Label').trim();
}
function _fdActionsEscHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

function isStage02ParityHeld(state) {
  const s = state || loadState();
  const gates = (s && s.gates) || {};
  return String(gates['02'] || '').trim().toUpperCase() === 'PARITY_HOLD';
}

function refreshStage02ParityGuardUI(state) {
  const card = document.getElementById('stage02-parity-guard-card');
  const toggleBtn = document.getElementById('stage02-parity-hold-toggle');
  const sendBtn = document.getElementById('stage02-send-02c-btn');
  if (!card && !toggleBtn && !sendBtn) return;

  const held = isStage02ParityHeld(state);
  const icon = document.getElementById('stage02-parity-guard-icon');
  const badge = document.getElementById('stage02-parity-guard-badge');
  const copy = document.getElementById('stage02-parity-guard-copy');
  const toggleLabel = document.getElementById('stage02-parity-hold-label');
  const lockIcon = document.getElementById('stage02-send-02c-lock-icon');
  const hint = document.getElementById('stage02-send-02c-hint');

  if (card) {
    card.dataset.parityStatus = held ? 'PARITY_HOLD' : 'MATCH';
    if (card.classList) {
      card.classList.toggle('fd-s02-parity-card--held', held);
      card.classList.toggle('border-warning', held);
      card.classList.toggle('border-outline-variant', !held);
    }
  }
  if (icon) {
    icon.hidden = !held;
  }
  if (badge) {
    badge.textContent = held ? 'PARITY HOLD' : '100.0% MATCH';
    if (badge.classList) {
      badge.classList.toggle('fd-s02-parity-badge--held', held);
      badge.classList.toggle('text-warning', held);
      badge.classList.toggle('text-success', !held);
    }
  }
  if (copy) {
    if (!copy.dataset.defaultCopy) {
      copy.dataset.defaultCopy = (copy.textContent || '').trim()
        || 'Every line item in Sheets, Typst 0.15.1 PDF, and Docs matches the locked 03-M1 Partner (-25%) quote ($3,600.00).';
    }
    copy.textContent = held
      ? 'Parity hold active. Clear the hold after resolving deliverable discrepancies to unlock 02c QA and 03-M2 invoicing.'
      : copy.dataset.defaultCopy;
  }
  if (toggleBtn) {
    toggleBtn.dataset.parityHold = String(held);
    toggleBtn.setAttribute('aria-pressed', String(held));
    if (toggleBtn.classList) {
      toggleBtn.classList.toggle('fd-s02-parity-toggle--held', held);
      toggleBtn.classList.toggle('border-warning', held);
      toggleBtn.classList.toggle('text-warning', held);
      toggleBtn.classList.toggle('border-secondary', !held);
      toggleBtn.classList.toggle('text-on-secondary-container', !held);
      toggleBtn.classList.toggle('bg-surface-container', !held);
      toggleBtn.classList.toggle('hover:bg-secondary-container', !held);
    }
    if (toggleLabel) {
      toggleLabel.textContent = held ? 'Clear Parity Hold' : 'Flag Parity Drift / Hold';
    } else {
      toggleBtn.textContent = held ? 'Clear Parity Hold' : 'Flag Parity Drift / Hold';
    }
  }
  if (sendBtn) {
    sendBtn.disabled = held;
    sendBtn.dataset.parityHold = String(held);
    sendBtn.setAttribute('aria-disabled', String(held));
    if (sendBtn.classList) {
      sendBtn.classList.toggle('fd-s02-send-02c-btn--held', held);
      sendBtn.classList.toggle('bg-primary', !held);
      sendBtn.classList.toggle('text-on-primary', !held);
      sendBtn.classList.toggle('border-primary', !held);
      sendBtn.classList.toggle('hover:bg-on-primary-container', !held);
      sendBtn.classList.toggle('bg-surface-container', held);
      sendBtn.classList.toggle('text-on-surface-variant', held);
      sendBtn.classList.toggle('border-outline-variant', held);
    }
    sendBtn.title = held
      ? 'Clear the Stage 02 parity hold before sending to 02c Pre-Compile QA'
      : 'Send deliverables to Stage 02c Pre-Compile QA';
  }
  if (lockIcon) {
    lockIcon.hidden = !held;
  }
  if (hint) {
    hint.hidden = !held;
  }
}

function normalizeBrandOption(entity) {
  const raw = String(entity || 'SpatialOps').trim().toLowerCase();
  if (raw === 'slcreations' || raw === 'slcreations, llc') return 'SLCreations';
  if (raw === 'defiant fungi' || raw === 'defiant_fungi' || raw === 'defiant-fungi' || raw === 'defiant fungi (dba)') return 'Defiant Fungi';
  if (
    raw === 'fieldit' ||
    raw === 'fieldit-whitelabel' ||
    raw === 'fieldit_whitelabel' ||
    raw === 'fieldit (white-label)' ||
    raw === 'it_whitelabel' ||
    raw === 'whitelabel' ||
    raw === 'white_label'
  ) {
    return 'FieldIT-WhiteLabel';
  }
  return 'SpatialOps';
}

function formatBrandBadge(brandOrEntity, whiteLabel) {
  if (whiteLabel) {
    return { label: 'IT Field Services (White-Label)', isWhiteLabel: true };
  }
  const opt = normalizeBrandOption(brandOrEntity);
  if (opt === 'FieldIT-WhiteLabel') {
    return { label: 'IT Field Services (White-Label)', isWhiteLabel: true };
  }
  if (opt === 'SLCreations') {
    return { label: 'SLCreations, LLC', isWhiteLabel: false };
  }
  if (opt === 'Defiant Fungi') {
    return { label: 'Defiant Fungi (DBA)', isWhiteLabel: false };
  }
  return { label: 'SpatialOps, LLC', isWhiteLabel: false };
}

function buildPdfCacheBustedUrl(pdfUrl) {
  const base = String(pdfUrl || '');
  if (!base) return '';
  __fdPdfPreviewSeq += 1;
  const sep = base.indexOf('?') === -1 ? '?' : '&';
  return base + sep + '_t=' + Date.now() + '_' + __fdPdfPreviewSeq;
}

function buildPdfDownloadUrl(pdfUrl) {
  const base = String(pdfUrl || '');
  if (!base) return '#';
  const sep = base.indexOf('?') === -1 ? '?' : '&';
  return base + sep + 'download=1';
}

function applyBrandBadgeEl(badgeEl, brandOrEntity, whiteLabel) {
  if (!badgeEl) return;
  const info = formatBrandBadge(brandOrEntity, whiteLabel);
  badgeEl.textContent = info.label;
  if (badgeEl.classList) {
    if (info.isWhiteLabel) badgeEl.classList.add('is-whitelabel');
    else badgeEl.classList.remove('is-whitelabel');
  }
}

function wireBrandSelectorPair(selectId, toggleId, badgeId) {
  const selectEl = document.getElementById(selectId);
  const toggleEl = document.getElementById(toggleId);
  const badgeEl = document.getElementById(badgeId);

  function syncFromState(state, force) {
    const s = state || loadState();
    const opt = normalizeBrandOption(s.entity || 'SpatialOps');
    const isWl = opt === 'FieldIT-WhiteLabel';
    if (selectEl && (force || selectEl.dataset.userEdited !== 'true')) {
      selectEl.value = opt;
    }
    if (toggleEl && (force || toggleEl.dataset.userEdited !== 'true')) {
      toggleEl.checked = isWl;
    }
    const sel = getSelection();
    applyBrandBadgeEl(badgeEl, sel.brand_override, sel.white_label);
  }

  function getSelection() {
    const brandVal = selectEl ? (selectEl.value || 'SpatialOps') : normalizeBrandOption(loadState().entity);
    const wlChecked = Boolean(toggleEl && toggleEl.checked);
    const whiteLabel = wlChecked || brandVal === 'FieldIT-WhiteLabel';
    return {
      brand_override: brandVal,
      white_label: whiteLabel
    };
  }

  if (selectEl && selectEl.dataset.fdWired !== 'true') {
    selectEl.dataset.fdWired = 'true';
    selectEl.addEventListener('change', function () {
      selectEl.dataset.userEdited = 'true';
      if (toggleEl) {
        toggleEl.checked = selectEl.value === 'FieldIT-WhiteLabel';
        toggleEl.dataset.userEdited = 'true';
      }
      const sel = getSelection();
      applyBrandBadgeEl(badgeEl, sel.brand_override, sel.white_label);
    });
  }

  if (toggleEl && toggleEl.dataset.fdWired !== 'true') {
    toggleEl.dataset.fdWired = 'true';
    toggleEl.addEventListener('change', function () {
      toggleEl.dataset.userEdited = 'true';
      const sel = getSelection();
      applyBrandBadgeEl(badgeEl, sel.brand_override, sel.white_label);
    });
  }

  syncFromState(loadState(), true);
  return { getSelection: getSelection, syncFromState: syncFromState };
}

function renderInlinePdfPreview(ids, opts) {
  const o = opts || {};
  const pdfUrl = String(o.pdfUrl || '');
  const pdfName = String(o.pdfFile || '');
  const badgeEl = ids.badgeId ? document.getElementById(ids.badgeId) : null;
  const filenameEl = ids.filenameId ? document.getElementById(ids.filenameId) : null;
  const openLink = ids.openId ? document.getElementById(ids.openId) : null;
  const downloadLink = ids.downloadId ? document.getElementById(ids.downloadId) : null;
  const emptyEl = ids.emptyId ? document.getElementById(ids.emptyId) : null;
  const iframeEl = ids.iframeId ? document.getElementById(ids.iframeId) : null;

  applyBrandBadgeEl(badgeEl, o.brand || loadState().entity, Boolean(o.whiteLabel));
  if (filenameEl && pdfName) {
    filenameEl.textContent = pdfName;
  }
  if (openLink && pdfUrl) {
    if (typeof bindAuthenticatedFileLink === 'function') {
      bindAuthenticatedFileLink(openLink, { mode: 'tab', url: pdfUrl, filename: pdfName });
    } else {
      openLink.href = pdfUrl;
    }
    openLink.hidden = false;
  }
  if (downloadLink && pdfUrl) {
    const dlUrl = buildPdfDownloadUrl(pdfUrl);
    if (typeof bindAuthenticatedFileLink === 'function') {
      bindAuthenticatedFileLink(downloadLink, { mode: 'download', url: dlUrl, filename: pdfName });
    } else {
      downloadLink.href = dlUrl;
      if (pdfName) downloadLink.setAttribute('download', pdfName);
    }
    downloadLink.hidden = false;
  }
  if (emptyEl && pdfUrl) {
    emptyEl.hidden = true;
  }
  if (iframeEl && pdfUrl) {
    iframeEl.hidden = false;
    if (typeof loadAuthenticatedPreview === 'function') {
      loadAuthenticatedPreview(iframeEl, pdfUrl, {
        trackKey: iframeEl,
        fallbackEl: emptyEl,
        fallbackMessage: 'Unable to load PDF preview'
      });
    }
  }
}

function formatStagedGmailDraft(draft, fallbackPdf) {
  const d = draft || {};
  const lines = [];
  if (d.subject) lines.push('Subject: ' + d.subject);
  lines.push('Format: ' + (d.mode || 'PLAIN_TEXT') + ' | Auto-Send: ' + (d.auto_send ? 'ENABLED' : 'DISABLED'));
  if (d.attachment || fallbackPdf) {
    lines.push('Attached: ' + (d.attachment || fallbackPdf) + (d.attachment_bytes ? (' (' + d.attachment_bytes + ' bytes)') : ''));
  }
  if (d.body) {
    lines.push('');
    lines.push(String(d.body));
  }
  return lines.join('\n');
}

function formatCompactBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return '';
  if (n < 1024) return n + ' B';
  if (n < 1024 * 1024) return Math.round(n / 1024) + ' KB';
  return (n / (1024 * 1024)).toFixed(2) + ' MB';
}

function renderStaticSiteOutput(siteBuild, matterId) {
  const card = document.getElementById('fd-s02c-site-card');
  if (!card || !siteBuild) return;
  const statusEl = document.getElementById('fd-s02c-site-status');
  const filenameEl = document.getElementById('fd-s02c-site-filename');
  const detailsEl = document.getElementById('fd-s02c-site-details');
  const logLink = document.getElementById('fd-s02c-site-log-link');
  const dlLink = document.getElementById('fd-s02c-site-download-link');
  const mid = matterId || activeMatterId();
  const isPass = siteBuild.status === 'PASS';

  card.hidden = false;
  if (isPass) {
    card.classList.remove('is-error');
  } else {
    card.classList.add('is-error');
  }

  if (statusEl) {
    statusEl.textContent = isPass ? 'PASS' : 'ERROR';
    if (isPass) {
      statusEl.classList.remove('is-error');
      statusEl.classList.add('is-pass');
    } else {
      statusEl.classList.remove('is-pass');
      statusEl.classList.add('is-error');
    }
  }

  if (isPass) {
    const siteFile = String(siteBuild.site_file || '');
    if (filenameEl) {
      filenameEl.textContent = siteFile;
      filenameEl.hidden = !siteFile;
    }
    const parts = [];
    if (typeof siteBuild.file_count === 'number' && Number.isFinite(siteBuild.file_count)) {
      parts.push(siteBuild.file_count + (siteBuild.file_count === 1 ? ' file' : ' files'));
    }
    const sizeText = formatCompactBytes(siteBuild.site_bytes);
    if (sizeText) parts.push(sizeText);
    const rawSha = String(siteBuild.site_sha256 || siteBuild.index_sha256 || '');
    if (rawSha) parts.push('SHA-256 ' + rawSha.slice(0, 8));
    if (siteBuild.site_tree_persisted) parts.push('Stage 05 Tree Synced');
    if (detailsEl) detailsEl.textContent = parts.join(' \u00b7 ');

    if (dlLink) {
      if (siteBuild.site_url) {
        const sep = siteBuild.site_url.includes('?') ? '&' : '?';
        const siteDlUrl = siteBuild.site_url + sep + 'download=1';
        if (typeof bindAuthenticatedFileLink === 'function') {
          bindAuthenticatedFileLink(dlLink, { mode: 'download', url: siteDlUrl, filename: siteFile });
        } else {
          dlLink.href = withTenantUrl(siteDlUrl);
          if (siteFile) dlLink.setAttribute('download', siteFile);
        }
        dlLink.hidden = false;
      } else {
        dlLink.hidden = true;
      }
    }
  } else {
    if (filenameEl) {
      filenameEl.textContent = 'Static site build failed';
      filenameEl.hidden = false;
    }
    if (detailsEl) {
      detailsEl.textContent = String(siteBuild.error || siteBuild.stderr || 'Zola static site build failed.');
    }
    if (dlLink) {
      dlLink.hidden = true;
    }
  }

  if (logLink) {
    if (siteBuild.build_log && mid) {
      const logFileUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(siteBuild.build_log);
      if (typeof bindAuthenticatedFileLink === 'function') {
        bindAuthenticatedFileLink(logLink, { mode: 'tab', url: logFileUrl, filename: siteBuild.build_log });
      } else {
        logLink.href = withTenantUrl(logFileUrl);
      }
      logLink.hidden = false;
    } else {
      logLink.hidden = true;
    }
  }
}

function hydrateExistingStaticSite(files, mid, rev) {
  if (!Array.isArray(files) || !mid || !document.getElementById('fd-s02c-site-card')) return;
  const exactZip = mid + '_Site_' + rev + '.zip';
  let zipMatch = files.find(function (f) { return f && f.name === exactZip; });
  if (!zipMatch) {
    const zipPrefix = mid + '_Site_';
    zipMatch = files.find(function (f) {
      return f && typeof f.name === 'string' && f.name.startsWith(zipPrefix) && f.name.toLowerCase().endsWith('.zip');
    });
  }
  if (!zipMatch || !zipMatch.name) return;

  const matchedRev = (function () {
    const prefix = mid + '_Site_';
    if (zipMatch.name.startsWith(prefix) && zipMatch.name.toLowerCase().endsWith('.zip')) {
      return zipMatch.name.slice(prefix.length, -4) || rev;
    }
    return rev;
  })();

  const exactLog = mid + '_Site_' + matchedRev + '_build_log.json';
  const logMatch = files.find(function (f) { return f && f.name === exactLog; }) ||
    files.find(function (f) {
      return f && typeof f.name === 'string' && f.name.startsWith(mid + '_Site_') && f.name.endsWith('_build_log.json');
    });
  const exactManifest = mid + '_StaticSite_' + matchedRev + '.site_manifest.json';
  const manifestMatch = files.find(function (f) { return f && f.name === exactManifest; });

  const siteUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(zipMatch.name);
  const basePayload = {
    status: 'PASS',
    site_file: zipMatch.name,
    site_bytes: zipMatch.bytes,
    site_url: siteUrl,
    build_log: logMatch && logMatch.name ? logMatch.name : '',
    site_tree_persisted: Boolean(manifestMatch)
  };
  renderStaticSiteOutput(basePayload, mid);

  if (logMatch && logMatch.name && typeof apiFetch === 'function') {
    const logUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(logMatch.name);
    apiFetch(logUrl)
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (logData) {
        if (!logData || activeMatterId() !== mid) return;
        const enriched = Object.assign({}, basePayload);
        if (typeof logData.file_count === 'number') enriched.file_count = logData.file_count;
        if (typeof logData.index_sha256 === 'string' && logData.index_sha256) enriched.index_sha256 = logData.index_sha256;
        if (typeof logData.site_sha256 === 'string' && logData.site_sha256) enriched.site_sha256 = logData.site_sha256;
        renderStaticSiteOutput(enriched, mid);
      })
      .catch(function (err) { console.warn('[flightdeck]', err); });
  }
}

function hydrateExistingPdfPreview(kind, ids, onFound) {
  const mid = activeMatterId();
  if (!mid || typeof apiFetch !== 'function') return;
  apiFetch('/api/stage02/files?matter_id=' + encodeURIComponent(mid))
    .then(function (res) { return res && res.ok ? res.data : null; })
    .then(function (data) {
      if (!data || !Array.isArray(data.files) || (data.matter_id && data.matter_id !== activeMatterId())) return;
      const rev = String(loadState().revision || 'v1.1');
      if (kind === 'deliverable') {
        hydrateExistingStaticSite(data.files, mid, rev);
      }
      const exactName = kind === 'invoice'
        ? ('INV-' + mid + '_' + rev + '.pdf')
        : (mid + '_Deliverable_' + rev + '.pdf');
      let match = data.files.find(function (f) { return f && f.name === exactName; });
      if (!match) {
        const prefix = kind === 'invoice' ? ('INV-' + mid + '_') : (mid + '_Deliverable_');
        match = data.files.find(function (f) {
          return f && typeof f.name === 'string' && f.name.startsWith(prefix) && f.name.toLowerCase().endsWith('.pdf');
        });
      }
      if (!match || !match.name) return;
      const pdfUrl = withTenantUrl('/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(match.name));
      const curState = loadState();
      const opt = normalizeBrandOption(curState.entity);
      renderInlinePdfPreview(ids, {
        pdfUrl: pdfUrl,
        pdfFile: match.name,
        brand: opt,
        whiteLabel: opt === 'FieldIT-WhiteLabel'
      });
      if (typeof onFound === 'function') onFound(match.name, pdfUrl);
    })
    .catch(function (err) { console.warn('[flightdeck]', err); });
}

function wireStage02cCompiler() {
  if (!window.location.pathname.includes('stage_02c_pre_compile_qa_colab_status')) return;
  const outSec = document.querySelector('section[aria-label="Colab Compiler Output"]');
  const hdr = outSec ? outSec.querySelector('header') : null;
  if (!hdr || document.getElementById('fd-s02c-compile-btn')) return;

  const actionsContainer = document.getElementById('fd-s02c-compile-actions');
  const compileBtn = document.createElement('button');
  compileBtn.type = 'button';
  compileBtn.id = 'fd-s02c-compile-btn';
  compileBtn.className = 'inline-flex items-center gap-1 px-md py-xs rounded bg-primary text-on-primary border border-primary font-mono text-mono-sm font-semibold hover:bg-on-primary-container cursor-pointer transition-colors';
  compileBtn.innerHTML =
    '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">play_arrow</span>' +
    '<span>Compile Deliverable PDF Now (Typst 0.15.1)</span>';

  let mountAnchor = actionsContainer;
  if (actionsContainer) {
    actionsContainer.appendChild(compileBtn);
    if (
      actionsContainer.parentElement &&
      actionsContainer.parentElement.classList &&
      actionsContainer.parentElement.classList.contains('fd-brand-selector-bar')
    ) {
      mountAnchor = actionsContainer.parentElement;
    }
  } else {
    const actions = document.createElement('div');
    actions.className = 'flex flex-wrap items-center gap-xs';
    actions.appendChild(compileBtn);
    if (!document.getElementById('fd-s02c-open-pdf')) {
      const fallbackLink = document.createElement('a');
      fallbackLink.id = 'fd-s02c-open-pdf';
      fallbackLink.href = '#';
      fallbackLink.target = '_blank';
      fallbackLink.rel = 'noopener';
      fallbackLink.hidden = true;
      fallbackLink.className = 'inline-flex items-center gap-1 px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary';
      fallbackLink.innerHTML =
        '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">picture_as_pdf</span>' +
        '<span>Open PDF in New Tab</span>';
      actions.appendChild(fallbackLink);
    }
    hdr.insertAdjacentElement('afterend', actions);
    mountAnchor = actions;
  }

  const brandCtrl = wireBrandSelectorPair(
    'fd-s02c-brand-select',
    'fd-s02c-whitelabel-toggle',
    'fd-s02c-pdf-brand-badge'
  );
  window.__fdSyncBrandSelectors = function (state) {
    brandCtrl.syncFromState(state, false);
  };

  const previewIds = {
    badgeId: 'fd-s02c-pdf-brand-badge',
    filenameId: 'fd-s02c-pdf-filename',
    openId: 'fd-s02c-open-pdf',
    downloadId: 'fd-s02c-download-pdf',
    emptyId: 'fd-s02c-pdf-empty',
    iframeId: 'fd-s02c-pdf-iframe'
  };

  const stdoutLog = document.getElementById('qa-stdout-log');
  const exitBadge = document.getElementById('qa-exit-code-badge');
  const staticSiteToggle = document.getElementById('fd-s02c-static-site-toggle');

  window.__fdCompile02c = function (onDone) {
    const mid = activeMatterId();
    if (!mid) {
      showToast('Create or select a matter before compiling deliverables', 'hold');
      return Promise.resolve(null);
    }
    const brandSel = brandCtrl.getSelection();
    const compileStartedAt = Date.now();
    const includeStaticSite = Boolean(staticSiteToggle && staticSiteToggle.checked);
    return runAsyncStageJob({
      stageKey: 'stage02c-compile',
      title: 'STAGE 02C · PRE-COMPILE QA & TYPST BUILD',
      url: '/api/stage02c/compile',
      body: {
        matter_id: mid,
        brand_override: brandSel.brand_override,
        white_label: brandSel.white_label,
        include_static_site: includeStaticSite
      },
      lockButtons: [compileBtn],
      triggerBtn: compileBtn,
      timelineId: 'fd-s02c-job-timeline',
      mountAnchor: mountAnchor,
      startToast: includeStaticSite
        ? 'Compiling Deliverable PDF (Typst) and Static Site (Zola)…'
        : 'Compiling multi-section Deliverable PDF with Typst…',
      onSuccess: function (data) {
        const durationSec = (Date.now() - compileStartedAt) / 1000;
        if (!data || data.status !== 'PASS') {
          const holdPatch02c = (data && data.state && typeof data.state === 'object')
            ? data.state
            : { gates: { '02c': 'HOLD' } };
          const nextHold = applyServerStateLocal(holdPatch02c);
          if (typeof refreshStage02cVerdictBadge === 'function') refreshStage02cVerdictBadge(nextHold);
          if (typeof hydrateStage02cTelemetry === 'function') {
            hydrateStage02cTelemetry(nextHold, Object.assign({ status: 'HOLD', duration_sec: durationSec }, data || {}));
          }
          if (exitBadge) {
            exitBadge.textContent = 'EXIT CODE: 1 (HOLD)';
            exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary';
          }
          if (data && data.site_build) {
            renderStaticSiteOutput(data.site_build, activeMatterId());
          }
          if (stdoutLog) stdoutLog.textContent = JSON.stringify(data || {}, null, 2);
          showToast('Typst compile returned HOLD/ERROR', 'hold');
          return;
        }
        if (stdoutLog) stdoutLog.textContent = data.stdout || 'Compiled successfully.';
        const serverPatch02c = (data.state && typeof data.state === 'object')
          ? data.state
          : { gates: { '02c': 'PASS' } };
        const nextPass = applyServerStateLocal(serverPatch02c);
        if (typeof refreshStage02cVerdictBadge === 'function') refreshStage02cVerdictBadge(nextPass);
        if (typeof hydrateStage02cTelemetry === 'function') {
          hydrateStage02cTelemetry(nextPass, Object.assign({ duration_sec: durationSec }, data));
        }
        if (exitBadge) {
          exitBadge.textContent = 'EXIT CODE: 0 (PASS)';
          exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
        }
        if (data.pdf_url) {
          renderInlinePdfPreview(previewIds, {
            pdfUrl: data.pdf_url,
            pdfFile: data.pdf_file || '',
            brand: data.brand || brandSel.brand_override,
            whiteLabel: brandSel.white_label || data.brand === 'it_whitelabel'
          });
        }
        if (data.site_build) {
          renderStaticSiteOutput(data.site_build, activeMatterId());
          if (data.site_build.status === 'ERROR') {
            showToast('Compiled ' + data.pdf_file + ' · Static site build warning', 'hold');
          } else {
            showToast('Compiled ' + data.pdf_file + ' + ' + (data.site_build.site_file || 'static site'), 'ok');
          }
        } else {
          showToast('Compiled ' + data.pdf_file + ' (' + data.pdf_bytes + ' bytes)', 'ok');
        }
        if (typeof onDone === 'function') onDone(data);
      },
      onFailure: function (errMsg, jobOrRes) {
        const durationSec = (Date.now() - compileStartedAt) / 1000;
        const detail = jobOrRes && jobOrRes.result ? jobOrRes.result : (jobOrRes && jobOrRes.data ? jobOrRes.data : { error: errMsg });
        const holdFailPatch02c = (detail && detail.state && typeof detail.state === 'object')
          ? detail.state
          : { gates: { '02c': 'HOLD' } };
        const nextHold = applyServerStateLocal(holdFailPatch02c);
        if (typeof refreshStage02cVerdictBadge === 'function') refreshStage02cVerdictBadge(nextHold);
        if (typeof hydrateStage02cTelemetry === 'function') {
          hydrateStage02cTelemetry(nextHold, Object.assign({ status: 'HOLD', error: errMsg, duration_sec: durationSec }, detail || {}));
        }
        if (exitBadge) {
          exitBadge.textContent = 'EXIT CODE: 1 (HOLD)';
          exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary';
        }
        if (detail && detail.site_build) {
          renderStaticSiteOutput(detail.site_build, activeMatterId());
        }
        if (stdoutLog) stdoutLog.textContent = JSON.stringify(detail, null, 2);
        showToast(errMsg || 'Typst compile returned HOLD/ERROR', 'error');
      }
    });
  };

  compileBtn.addEventListener('click', function () {
    window.__fdCompile02c();
  });
  hydrateExistingPdfPreview('deliverable', previewIds);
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
    if (typeof mountStage00LiveIntake === 'function') {
      mountStage00LiveIntake();
    }
    bindButtonByText('Lock Constants & Route to 01', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      const scopeTa = document.getElementById('fd-stage00-scope');
      const patch = { gates: { '00': 'LOCKED' } };
      if (scopeTa) {
        patch.intake_summary = scopeTa.value.trim();
      }
      withPendingButton(triggerBtn, { pendingLabel: 'Locking Constants…' }, function () {
        return advanceSelectedStage('01', 'Stage 00 locked 4 constants', {
          patch: patch,
          route: STAGE_ROUTES['01'],
          toastMessage: '4 standing constants locked · routing to Stage 01',
          errorMessage: 'Failed to lock Stage 00 constants',
          onSuccess: function () {
            if (window.__fdStage00ScopeTracker) {
              window.__fdStage00ScopeTracker.markClean();
            }
          }
        });
      });
    });
    bindButtonByText('Quarantine / Hold Intake', function () {
      saveState({ gates: { '00': 'QUARANTINED' } }, 'Stage 00 quarantined intake');
      showToast('Intake ' + activeMatterId() + ' quarantined for manual review', 'hold');
    });
  }

  if (path.includes('stage_01_build_solution_planner_01b')) {
    if (typeof mountStage01DiscoveryWorkbench === 'function') {
      mountStage01DiscoveryWorkbench();
    }
    const voiceBtn = document.getElementById('voice-interview-btn');
    const transcriptBox = document.getElementById('voice-transcript-box');

    if (transcriptBox && !document.getElementById('fd-voice-form')) {
      const formWrap = document.createElement('div');
      formWrap.id = 'fd-voice-form';
      formWrap.className = 'mt-sm flex flex-col gap-xs';
      formWrap.innerHTML =
        '<div class="flex flex-wrap items-center justify-between gap-xs">' +
          '<div class="flex flex-wrap items-center gap-xs">' +
            '<span class="font-mono text-mono-sm text-on-surface-variant">PROMPTS:</span>' +
            '<button type="button" class="fd-prompt-chip px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary cursor-pointer">+ CAD Tolerance (±0.15mm)</button>' +
            '<button type="button" class="fd-prompt-chip px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary cursor-pointer">+ Partner -25% Tier</button>' +
            '<button type="button" class="fd-prompt-chip px-xs py-0.5 rounded bg-surface border border-outline-variant font-mono text-mono-sm text-tertiary hover:border-primary cursor-pointer">+ ESP32-P4 MIPI-DSI</button>' +
          '</div>' +
          '<span id="fd-s01-voice-status" class="fd-save-badge fd-save-badge--saved" role="status" aria-live="polite">Saved</span>' +
        '</div>' +
        '<label for="fd-voice-textarea" class="font-label text-label-sm text-on-surface-variant">Discovery notes or pasted transcript</label>' +
        '<textarea id="fd-voice-textarea" rows="3" placeholder="Paste a call transcript or type discovery notes here..." class="w-full p-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none"></textarea>';
      transcriptBox.parentElement.appendChild(formWrap);

      const ta = document.getElementById('fd-voice-textarea');
      const initState = loadState();
      const initDisc = typeof parseLocalDiscovery === 'function' ? parseLocalDiscovery(initState) : { questions: [], voice_prompt: '', notes: '' };
      let serverVoiceNotes = initDisc.notes || initState.intake_summary || '';
      if (serverVoiceNotes && !ta.value) ta.value = serverVoiceNotes;

      const voiceTracker = window.fdDirtyRegistry
        ? window.fdDirtyRegistry.register({
            id: 'stage01:voice',
            label: 'Stage 01 Voice Notes',
            stage: '01',
            target: 'voice',
            getBadgeEl: function () { return document.getElementById('fd-s01-voice-status'); },
            saveNow: function () {
              const savingMid = activeMatterId();
              const notesToSave = ta.value;
              const baseDisc = typeof parseLocalDiscovery === 'function' ? parseLocalDiscovery(loadState()) : { questions: [], voice_prompt: '', notes: '' };
              const collected = typeof window.__fdCollectStage01Specs === 'function' ? window.__fdCollectStage01Specs() : null;
              const payload = {
                questions: (collected && collected.questions && collected.questions.length) ? collected.questions : (baseDisc.questions || []),
                voice_prompt: (collected && collected.voice_prompt) ? collected.voice_prompt : (baseDisc.voice_prompt || ''),
                notes: notesToSave
              };
              // Persist voice draft notes via /api/state without flipping gate 01 or locking facts
              return syncRemoteState({ discovery_json: payload }).then(function (res) {
                if (!res || !res.ok) return false;
                serverVoiceNotes = notesToSave;
                if (activeMatterId() === savingMid && ta.value === notesToSave) {
                  saveLocalOnly({ discovery_json: JSON.stringify(payload) });
                  voiceTracker.markClean({ matterId: savingMid, target: 'voice' });
                  fdClearDraftRecoveryBanner(formWrap);
                }
                return true;
              });
            },
            onDiscard: function () {
              ta.value = serverVoiceNotes;
              fdClearDraftRecoveryBanner(formWrap);
            }
          })
        : null;

      window.__fdStage01VoiceTracker = voiceTracker;

      const initialVoiceDraft = typeof readLocalDraft === 'function' ? readLocalDraft(activeMatterId(), '01', 'voice') : null;
      if (initialVoiceDraft && typeof initialVoiceDraft.value === 'string' && initialVoiceDraft.value !== serverVoiceNotes) {
        ta.value = initialVoiceDraft.value;
        if (voiceTracker) voiceTracker.markDirty(initialVoiceDraft.value, { skipRemote: true });
      }

      window.__fdHydrateStage01Voice = function (remote) {
        if (!remote || (remote.matter_id && remote.matter_id !== activeMatterId())) return;
        const mid = activeMatterId();
        const remoteDisc = typeof parseLocalDiscovery === 'function' ? parseLocalDiscovery(remote) : { notes: '' };
        const remoteNotes = typeof remoteDisc.notes === 'string' && remoteDisc.notes ? remoteDisc.notes : (remote.intake_summary || '');
        serverVoiceNotes = remoteNotes;
        const draft = typeof readLocalDraft === 'function' ? readLocalDraft(mid, '01', 'voice') : null;
        if (draft && typeof draft.value === 'string' && isDraftNewerThanServer(draft, remote.updated_at) && draft.value !== remoteNotes) {
          if (document.activeElement !== ta) {
            ta.value = draft.value;
          }
          if (voiceTracker) voiceTracker.markDirty(ta.value, { skipRemote: true });
          if (typeof fdShowDraftRecoveryBanner === 'function') {
            fdShowDraftRecoveryBanner(formWrap, {
              updatedAt: draft.updated_at,
              insertBefore: ta,
              onDiscard: function () {
                if (voiceTracker) {
                  voiceTracker.discard();
                } else {
                  clearLocalDraft(mid, '01', 'voice');
                  ta.value = remoteNotes;
                }
              }
            });
          }
          return;
        }
        if (draft && !isDraftNewerThanServer(draft, remote.updated_at)) {
          clearLocalDraft(mid, '01', 'voice');
        }
        if (document.activeElement !== ta && (!voiceTracker || !voiceTracker.isDirty())) {
          ta.value = remoteNotes;
          fdClearDraftRecoveryBanner(formWrap);
        }
      };

      ta.addEventListener('input', function () {
        if (voiceTracker) {
          voiceTracker.markDirty(ta.value);
        }
      });

      formWrap.querySelectorAll('.fd-prompt-chip').forEach(function (chip) {
        chip.addEventListener('click', function () {
          const snippet = chip.textContent.replace(/^\+\s*/, '').trim();
          ta.value = (ta.value ? ta.value.trim() + ' | ' : '') + snippet;
          ta.focus();
          if (voiceTracker) {
            voiceTracker.markDirty(ta.value);
          }
        });
      });
    }

    if (voiceBtn) {
      voiceBtn.addEventListener('click', function () {
        const ta = document.getElementById('fd-voice-textarea');
        const finalTranscript = ta ? ta.value.trim() : '';
        if (!finalTranscript) {
          if (typeof showToast === 'function') {
            showToast('Paste a call transcript or type discovery notes below, or use Re-inject JSON Spec.', 'hold');
          }
          if (ta && typeof ta.focus === 'function') ta.focus();
          return;
        }
        const metricEl = document.getElementById('voice-metric-state');
        if (metricEl) metricEl.textContent = 'Extracting...';
        if (window.__fdStage01VoiceTracker) {
          window.__fdStage01VoiceTracker.cancelTimers();
          window.__fdStage01VoiceTracker.setStatus('saving');
        }
        apiFetch('/api/stage01/voice', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: activeMatterId(), transcript: finalTranscript })
        })
          .then(function (resp) {
            const res = resp && resp.ok ? resp.data : null;
            if (!res) {
              if (window.__fdStage01VoiceTracker) window.__fdStage01VoiceTracker.setStatus('offline');
              if (typeof hydrateStage01Telemetry === 'function') hydrateStage01Telemetry(loadState());
              if (resp && resp.errorMessage && !resp.queued && typeof showToast === 'function') {
                showToast(resp.errorMessage, 'hold');
              }
              return;
            }
            if (window.__fdStage01VoiceTracker) window.__fdStage01VoiceTracker.markClean();
            const formWrapEl = document.getElementById('fd-voice-form');
            if (formWrapEl) fdClearDraftRecoveryBanner(formWrapEl);
            document.querySelectorAll('.fact-row[data-status="OPEN"]').forEach(function (row) {
              row.dataset.status = 'LOCKED';
              const badge = row.querySelector('span:last-child');
              if (badge) {
                badge.textContent = 'LOCKED';
                badge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
              }
            });
            const updatedState = (res && res.state && typeof res.state === 'object')
              ? applyServerStateLocal(res.state)
              : saveLocalOnly({ gates: { '01': 'FACTS_EXTRACTED' } });
            if (typeof hydrateStage01Telemetry === 'function') hydrateStage01Telemetry(updatedState);
            const extractedFacts = Array.isArray(res && res.facts_locked) && res.facts_locked.length
              ? res.facts_locked.join(', ')
              : '';
            showToast(
              extractedFacts
                ? ('Discovery notes extracted & locked ' + extractedFacts)
                : 'Discovery notes extracted and saved to matter state',
              'ok'
            );
          })
          .catch(function (err) {
            if (window.__fdStage01VoiceTracker) window.__fdStage01VoiceTracker.setStatus('offline');
            if (typeof hydrateStage01Telemetry === 'function') hydrateStage01Telemetry(loadState());
            console.warn("[flightdeck]", err);
          });
      });
    }
    const plannerLockSwitch = document.getElementById('planner-lock-switch');
    if (plannerLockSwitch && !plannerLockSwitch.dataset.fdPersistedWired) {
      plannerLockSwitch.dataset.fdPersistedWired = 'true';
      const applyLockVisual = function (checked) {
        plannerLockSwitch.setAttribute('aria-checked', String(checked));
        const thumb = plannerLockSwitch.querySelector('.switch-thumb');
        if (checked) {
          plannerLockSwitch.classList.remove('bg-surface-container', 'border-outline-variant');
          plannerLockSwitch.classList.add('bg-primary-container', 'border-primary');
          if (thumb) {
            thumb.classList.remove('bg-outline', 'translate-x-0.5');
            thumb.classList.add('bg-primary', 'translate-x-5');
          }
        } else {
          plannerLockSwitch.classList.add('bg-surface-container', 'border-outline-variant');
          plannerLockSwitch.classList.remove('bg-primary-container', 'border-primary');
          if (thumb) {
            thumb.classList.add('bg-outline', 'translate-x-0.5');
            thumb.classList.remove('bg-primary', 'translate-x-5');
          }
        }
      };
      plannerLockSwitch.addEventListener('click', function () {
        const mid = activeMatterId();
        if (!mid) {
          showToast('Create or select a matter before changing Pre-Work Lock Gate', 'hold');
          return;
        }
        const prevChecked = plannerLockSwitch.getAttribute('aria-checked') === 'true';
        const nextChecked = !prevChecked;
        const prevState = loadState();
        const prevGate01 = (prevState.gates && prevState.gates['01']) || 'PENDING';
        const nextGate01 = nextChecked ? 'PREWORK_LOCKED' : 'PENDING';
        applyLockVisual(nextChecked);
        plannerLockSwitch.disabled = true;
        saveState(
          { gates: { '01': nextGate01 } },
          nextChecked ? 'Stage 01 Pre-Work Lock enabled' : 'Stage 01 Pre-Work Lock released',
          {
            onSuccess: function () {
              plannerLockSwitch.disabled = false;
              if (typeof hydrateStage01Telemetry === 'function') hydrateStage01Telemetry(loadState());
            },
            onError: function (res) {
              plannerLockSwitch.disabled = false;
              saveLocalOnly({ gates: { '01': prevGate01 } });
              applyLockVisual(prevChecked);
              if (typeof hydrateStage01Telemetry === 'function') hydrateStage01Telemetry(loadState());
              showToast((res && res.errorMessage) || 'Failed to persist Pre-Work Lock Gate — reverted', 'error');
            }
          }
        );
      });
    }
    const momBtn = document.getElementById('s01-mom-run-btn');
    if (momBtn && !momBtn.dataset.fdWired) {
      momBtn.dataset.fdWired = '1';
      momBtn.addEventListener('click', function () {
        const mid = activeMatterId();
        if (!mid) { showToast('Create or select a matter first', 'hold'); return; }
        const st = loadState();
        if (st && st.frozenRelease) { showToast('Matter is frozen', 'hold'); return; }
        const readNum = function (id) {
          const el = document.getElementById(id);
          const raw = el ? String(el.value).trim() : '';
          const n = raw === '' ? NaN : Number(raw);
          return Number.isFinite(n) && n >= 0 && n <= 100 ? n : null;
        };
        const margin = readNum('s01-mom-margin');
        const repeatability = readNum('s01-mom-repeatability');
        const speed = readNum('s01-mom-speed');
        if (margin === null || repeatability === null || speed === null) {
          showToast('Enter 0–100 for all three viability factors', 'hold');
          return;
        }
        withPendingButton(momBtn, { pendingLabel: 'Scoring…' }, function () {
          return apiFetch('/api/stage01b/score', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: mid, margin: margin, repeatability: repeatability, speed: speed })
          }).then(function (res) {
            if (!res || !res.ok) {
              showToast((res && res.errorMessage) || 'Failed to score viability', 'error');
              return;
            }
            const d = res.data || {};
            const next = d.state ? applyServerStateLocal(d.state) : saveLocalOnly({
              viability_score: d.score,
              viability_factors: d.factors || { margin: margin, repeatability: repeatability, speed: speed },
              gates: { '01b': d.verdict }
            });
            if (typeof hydrateStage01Telemetry === 'function') hydrateStage01Telemetry(next);
            showToast('Million-O-Meter: ' + d.score + '/100 (' + d.verdict + ')', d.verdict === 'PILOT_PASS' ? 'ok' : 'hold');
          });
        });
      });
    }
    bindButtonByText('Lock Pre-Work & Advance to 03-M1', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      const lockSwitch = document.getElementById('planner-lock-switch');
      if (lockSwitch && lockSwitch.getAttribute('aria-checked') !== 'true') {
        lockSwitch.click();
      }
      const collected = typeof window.__fdCollectStage01Specs === 'function' ? window.__fdCollectStage01Specs() : null;
      const voiceTa = document.getElementById('fd-voice-textarea');
      const voiceNotes = voiceTa ? voiceTa.value : '';
      const payload = { matter_id: activeMatterId(), notes: voiceNotes };
      if (collected && Array.isArray(collected.questions)) {
        payload.questions = collected.questions;
        payload.voice_prompt = collected.voice_prompt;
      }
      withPendingButton(triggerBtn, { pendingLabel: 'Locking Specs…' }, function () {
        return apiFetch('/api/stage01/lock_specs', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        }).then(function (res) {
          if (!res || !res.ok) {
            showToast((res && res.errorMessage) || 'Failed to lock Stage 01 specs', 'error');
            return;
          }
          if (window.__fdStage01DiscTracker) window.__fdStage01DiscTracker.markClean();
          if (window.__fdStage01VoiceTracker) window.__fdStage01VoiceTracker.markClean();
          const serverState = (res.data && res.data.state && typeof res.data.state === 'object') ? res.data.state : null;
          const gate01 = (serverState && serverState.gates && serverState.gates['01']) || 'SPECS_LOCKED';
          const localPatch = serverState
            ? Object.assign({}, serverState, { gates: Object.assign({}, serverState.gates || {}, { '01': gate01 }) })
            : { gates: { '01': gate01 } };
          if (collected && collected.questions && collected.questions.length && !(serverState && serverState.discovery_json)) {
            localPatch.discovery_json = JSON.stringify({ questions: collected.questions, voice_prompt: collected.voice_prompt, notes: voiceNotes });
          }
          applyServerStateLocal(localPatch);
          return advanceSelectedStage('03-m1', 'Stage 01 locked Pre-Work', {
            route: STAGE_ROUTES['03-m1'],
            toastMessage: 'Pre-Work locked · advancing to 03-M1 Commercial Gate',
            errorMessage: 'Failed to advance to Stage 03-M1'
          });
        });
      });
    });
    bindButtonByText('Hold / Clarify Open Items', function () {
      const openFilter = document.querySelector('.fact-filter[data-filter="OPEN"]');
      if (openFilter) openFilter.click();
      showToast('Filtered to OPEN items requiring clarification', 'hold');
    });
  }

  if (path.includes('stage_02_build_doc_executor_02b')) {
    if (typeof mountStage02DeliverableWorkbench === 'function') {
      mountStage02DeliverableWorkbench();
    }
    refreshStage02ParityGuardUI(loadState());
    const handleParityHoldToggle = function () {
      const toggleBtn = document.getElementById('stage02-parity-hold-toggle');
      if (toggleBtn && toggleBtn.disabled) return;
      const prevState = loadState();
      const held = isStage02ParityHeld(prevState);
      const prevGate02 = (prevState.gates && prevState.gates['02']) || (held ? 'PARITY_HOLD' : 'FILES_PRODUCED');
      const nextGate02 = held ? 'FILES_PRODUCED' : 'PARITY_HOLD';
      const eventMsg = held ? 'Stage 02 cleared parity hold' : 'Stage 02 flagged parity drift';
      if (toggleBtn) toggleBtn.disabled = true;
      saveState(
        { gates: { '02': nextGate02 } },
        eventMsg,
        {
          onSuccess: function () {
            if (toggleBtn) toggleBtn.disabled = false;
            refreshStage02ParityGuardUI(loadState());
            if (held) {
              showToast('Parity hold cleared · Stage 02 ready for 02c Pre-Compile QA', 'ok');
            } else {
              showToast('Parity drift flagged · build held prior to 02c QA', 'hold');
            }
          },
          onError: function (res) {
            if (toggleBtn) toggleBtn.disabled = false;
            saveLocalOnly({ gates: { '02': prevGate02 } });
            refreshStage02ParityGuardUI(loadState());
            showToast((res && res.errorMessage) || 'Failed to update Stage 02 parity hold — reverted', 'error');
          }
        }
      );
      refreshStage02ParityGuardUI(loadState());
    };
    const parityToggleBtn = document.getElementById('stage02-parity-hold-toggle');
    if (parityToggleBtn && !parityToggleBtn.dataset.fdWired) {
      parityToggleBtn.dataset.fdWired = 'true';
      parityToggleBtn.addEventListener('click', handleParityHoldToggle);
    } else if (!parityToggleBtn) {
      bindButtonByText('Flag Parity Drift / Hold', handleParityHoldToggle);
    }

    const handleSendTo02c = function (e) {
      const triggerBtn = (e && e.currentTarget) || document.getElementById('stage02-send-02c-btn');
      const held = isStage02ParityHeld(loadState());
      if (e && typeof e.preventDefault === 'function') {
        e.preventDefault();
      }
      if (held) {
        showToast('Parity hold active · clear parity hold before sending to 02c QA', 'hold');
        return;
      }
      withPendingButton(triggerBtn, { pendingLabel: 'Sending to 02c QA…' }, function () {
        return advanceSelectedStage('02c', 'Stage 02 sent deliverables to 02c Pre-Compile QA', {
          route: STAGE_ROUTES['02c'],
          toastMessage: 'Advancing to Stage 02c Pre-Compile QA',
          errorMessage: 'Failed to send deliverables to Stage 02c QA'
        });
      });
    };
    const send02cBtn = document.getElementById('stage02-send-02c-btn');
    if (send02cBtn && !send02cBtn.dataset.fdWired) {
      send02cBtn.dataset.fdWired = 'true';
      send02cBtn.addEventListener('click', handleSendTo02c);
    } else if (!send02cBtn) {
      bindButtonByText('Send to 02c Pre-Compile QA', handleSendTo02c);
    }
  }

  if (path.includes('stage_02c_pre_compile_qa_colab_status')) {
    wireStage02cCompiler();
    bindButtonByText('Hold Build / Return to 02', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      withPendingButton(triggerBtn, { pendingLabel: 'Holding Build…' }, function () {
        return advanceSelectedStage('02', 'Stage 02c held build and returned to Stage 02', {
          patch: { gates: { '02c': 'HOLD' } },
          route: STAGE_ROUTES['02'],
          toastMessage: 'Stage 02c QA held · returning to Stage 02 Build & Doc Executor',
          errorMessage: 'Failed to hold Stage 02c build'
        });
      });
    });
    bindButtonByText('Approve 02c QA & Release to 03-M2', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      const verdictBadge = document.getElementById('qa-verdict-badge');
      if (verdictBadge && verdictBadge.dataset.status === 'HOLD') {
        showToast('Cannot release while COLAB QA is on HOLD', 'hold');
        return;
      }
      const proceed = function (data) {
        if (data && data.state && typeof data.state === 'object') {
          applyServerStateLocal(data.state);
        }
        return advanceSelectedStage('03-m2', 'Stage 02c QA approved', {
          route: STAGE_ROUTES['03-m2'],
          toastMessage: '02c Deliverable PDF compiled & QA approved · releasing to 03-M2',
          errorMessage: 'Failed to release to Stage 03-M2'
        });
      };
      withPendingButton(triggerBtn, { pendingLabel: 'Compiling & Releasing…' }, function () {
        if (typeof window.__fdCompile02c === 'function') {
          return window.__fdCompile02c(proceed);
        }
        return proceed();
      });
    });
  }

  if (path.includes('stage_03_rev_invoicer_mode_1_mode_2')) {
    if (typeof mountStage03QuoteCalculator === 'function') {
      mountStage03QuoteCalculator();
    }
    if (typeof mountStage03ModeSwitcher === 'function') {
      mountStage03ModeSwitcher();
    }
    if (typeof refreshStage03Mode2GateUI === 'function') {
      refreshStage03Mode2GateUI(loadState());
    }

    const s03BrandCtrl = wireBrandSelectorPair(
      'fd-s03m2-brand-select',
      'fd-s03m2-whitelabel-toggle',
      'fd-s03m2-pdf-brand-badge'
    );
    const s03PreviewIds = {
      badgeId: 'fd-s03m2-pdf-brand-badge',
      filenameId: 'fd-s03m2-pdf-filename',
      openId: 'fd-s03m2-open-pdf',
      downloadId: 'fd-s03m2-download-pdf',
      emptyId: 'fd-s03m2-pdf-empty',
      iframeId: 'fd-s03m2-pdf-iframe'
    };
    const advanceBtn = document.getElementById('fd-s03m2-advance-btn');
    const draftStatusEl = document.getElementById('fd-s03m2-draft-status');
    const invoiceArtifactEl = document.getElementById('fd-s03m2-invoice-artifact-name');

    function enableStage04Advance(label) {
      const prereq = typeof evaluateStage03Mode2Prerequisites === 'function'
        ? evaluateStage03Mode2Prerequisites(loadState())
        : { allPassed: true };
      if (advanceBtn && prereq.allPassed) {
        advanceBtn.disabled = false;
        advanceBtn.setAttribute('aria-disabled', 'false');
      }
      if (draftStatusEl && label) {
        draftStatusEl.textContent = label;
      }
    }

    const initialS03 = loadState();
    if (initialS03.gates && initialS03.gates['03-m2'] === 'DRAFT_STAGED') {
      enableStage04Advance('DRAFT STAGED · READY FOR STAGE 04');
    }

    window.__fdSyncBrandSelectors = function (state) {
      s03BrandCtrl.syncFromState(state, false);
      if (state && state.gates && state.gates['03-m2'] === 'DRAFT_STAGED') {
        enableStage04Advance('DRAFT STAGED · READY FOR STAGE 04');
      }
      if (typeof refreshStage03PaymentUI === 'function') {
        refreshStage03PaymentUI(state);
      }
    };

    const paymentLinkToggle = document.getElementById('fd-s03m2-include-payment-link');
    const paymentLinkNoteEl = document.getElementById('fd-m2-payment-link-note');
    const copyPaymentLinkBtn = document.getElementById('fd-m2-copy-payment-link-btn');
    if (copyPaymentLinkBtn) {
      copyPaymentLinkBtn.addEventListener('click', function () {
        const urlInput = document.getElementById('fd-m2-payment-link-url');
        const url = urlInput ? String(urlInput.value || '').trim() : '';
        if (!url) {
          showToast('No payment link generated yet', 'warn');
          return;
        }
        if (navigator && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
          navigator.clipboard.writeText(url).then(function () {
            showToast('Stripe payment link copied to clipboard', 'ok');
          }).catch(function (err) {
            console.warn('[flightdeck] clipboard copy fallback', err);
            if (urlInput && typeof urlInput.select === 'function') {
              urlInput.select();
            }
            showToast('Select and copy the payment link field', 'info');
          });
        } else {
          if (urlInput && typeof urlInput.select === 'function') {
            urlInput.select();
          }
          showToast('Payment link selected for copying', 'info');
        }
      });
    }

    function wirePaymentStatusButton(btnId, targetStatus, pendingLabel, successLabel) {
      const btn = document.getElementById(btnId);
      if (!btn) return;
      btn.addEventListener('click', function () {
        withPendingButton(btn, { pendingLabel: pendingLabel }, function () {
          return apiFetch('/api/stage03m2/payment-status', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              matter_id: activeMatterId(),
              payment_status: targetStatus
            })
          }).then(function (res) {
            if (!res.ok) {
              showToast(res.errorMessage || 'Failed to update payment status', 'error');
              return;
            }
            const data = res.data || {};
            const patch = (data.state && typeof data.state === 'object')
              ? data.state
              : {
                  payment_status: data.payment_status || targetStatus,
                  deposit_paid_at: data.deposit_paid_at || '',
                  paid_at: data.paid_at || ''
                };
            const merged = (data.state && typeof data.state === 'object')
              ? applyServerStateLocal(data.state)
              : saveLocalOnly(patch);
            if (typeof refreshStage03PricingUI === 'function') {
              refreshStage03PricingUI(merged);
            } else if (typeof refreshStage03PaymentUI === 'function') {
              refreshStage03PaymentUI(merged);
            }
            showToast(successLabel, 'ok');
          });
        });
      });
    }
    wirePaymentStatusButton('fd-s03m2-mark-deposit-btn', 'DEPOSIT_PAID', 'Saving…', 'Matter marked DEPOSIT PAID');
    wirePaymentStatusButton('fd-s03m2-mark-paid-btn', 'PAID', 'Saving…', 'Matter marked PAID');
    wirePaymentStatusButton('fd-s03m2-mark-unpaid-btn', 'UNPAID', 'Resetting…', 'Matter payment status reset to UNPAID');

    hydrateExistingPdfPreview('invoice', s03PreviewIds, function (pdfName) {
      if (invoiceArtifactEl && pdfName) invoiceArtifactEl.textContent = pdfName;
      enableStage04Advance('STAGED INVOICE FOUND · ' + pdfName);
    });

    bindButtonByText('Hold / Flag Risk', function () {
      saveState({ gates: { '03-m1': 'HELD' } }, '03-M1 Commercial Gate held');
      showToast('03-M1 Commercial Quote Gate held · Stage 02 remains locked', 'hold');
    });
    bindButtonByText('Approve Quote & Unlock 02', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      if (triggerBtn) triggerBtn.disabled = true;
      if (typeof window.__fdFlushStage03Quote === 'function') {
        window.__fdFlushStage03Quote();
      }
      const p = resolveMatterPricing(loadState());
      apiFetch('/api/stage03m1/approve', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          matter_id: activeMatterId(),
          pricing_tier: p.tier,
          full_value_usd: p.full,
          overhead_floor_usd: p.floor,
          quote_usd: p.due
        })
      }).then(function (res) {
        if (!res.ok) {
          if (triggerBtn) triggerBtn.disabled = false;
          showToast(res.errorMessage || 'Failed to approve 03-M1 quote', 'error');
          return;
        }
        const approvedState = (res.data && res.data.state && typeof res.data.state === 'object') ? res.data.state : {};
        applyServerStateLocal(Object.assign({}, approvedState, {
          pricing_tier: approvedState.pricing_tier || p.tier,
          full_value_usd: approvedState.full_value_usd != null ? approvedState.full_value_usd : p.full,
          overhead_floor_usd: approvedState.overhead_floor_usd != null ? approvedState.overhead_floor_usd : p.floor,
          quote_usd: approvedState.quote_usd != null ? approvedState.quote_usd : p.due,
          gates: Object.assign({}, approvedState.gates || {}, { '03-m1': 'APPROVED' })
        }));
        const prevStage = loadState().selectedStage;
        return syncRemoteState(
          { selectedStage: '02' },
          '03-M1 Quote approved at ' + fmtUsd(p.due, 2),
          prevStage
        ).then(function (stateRes) {
          if (triggerBtn) triggerBtn.disabled = false;
          if (!stateRes || !stateRes.ok) {
            if (!stateRes || stateRes.status !== 409) {
              showToast((stateRes && stateRes.errorMessage) || 'Failed to advance to Stage 02', 'error');
            }
            return;
          }
          const next = (stateRes && stateRes.data && typeof stateRes.data === 'object' && stateRes.data.matter_id)
            ? applyServerStateLocal(stateRes.data)
            : saveLocalOnly({ selectedStage: '02' });
          if (typeof refreshStepperVisuals === 'function') {
            refreshStepperVisuals(next);
          }
          navigateTo(STAGE_ROUTES['02'], '03-M1 Quote approved (' + fmtUsd(p.due, 2) + ') · unlocking Stage 02');
        });
      });
    });
    bindButtonByText('Preview & Stage Invoice', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      const currentState = loadState();
      const prereq = typeof evaluateStage03Mode2Prerequisites === 'function'
        ? evaluateStage03Mode2Prerequisites(currentState)
        : { allPassed: true, items: [] };
      if (!prereq.allPassed) {
        if (triggerBtn) {
          triggerBtn.disabled = true;
          triggerBtn.setAttribute('aria-disabled', 'true');
        }
        const pendingLabels = prereq.items
          .filter(function (item) { return !item.passed; })
          .map(function (item) { return item.key.toUpperCase(); })
          .join(', ');
        showToast('Mode 2 locked: complete ' + pendingLabels + ' before staging invoice', 'error');
        return;
      }
      if (typeof window.__fdFlushStage03Quote === 'function') {
        window.__fdFlushStage03Quote();
      }
      const p = resolveMatterPricing(loadState());
      const brandSel = s03BrandCtrl.getSelection();
      const includePaymentLink = Boolean(paymentLinkToggle && paymentLinkToggle.checked);
      const orig = includePaymentLink && /^https?:\/\//i.test(location.origin) && !/^(localhost|127\.0\.0\.1|\[::1\]|.*\.local)$/i.test(location.hostname) ? location.origin : '';
      withPendingButton(triggerBtn, {
        pendingLabel: 'Staging Invoice…',
        toastMessage: includePaymentLink
          ? 'Compiling invoice PDF, generating Stripe link & staging PLAIN_TEXT draft…'
          : 'Compiling invoice PDF & staging PLAIN_TEXT Gmail draft…'
      }, function () {
        const invBody = {
          matter_id: activeMatterId(),
          pricing_tier: p.tier,
          full_value_usd: p.full,
          overhead_floor_usd: p.floor,
          quote_usd: p.due,
          brand_override: brandSel.brand_override,
          white_label: brandSel.white_label,
          include_payment_link: includePaymentLink
        };
        if (orig) {
          invBody.payment_success_url = orig + '/?payment=success';
          invBody.payment_cancel_url = orig + '/?payment=canceled';
        }
        return apiFetch('/api/stage03m2/invoice', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(invBody)
        }).then(function (res) {
          if (!res.ok) {
            showToast(res.errorMessage || 'Failed to stage invoice draft', 'error');
            return;
          }
          const data = res.data || {};
          const serverState03 = (data.state && typeof data.state === 'object') ? data.state : {};
          const nextLocal = applyServerStateLocal(Object.assign({}, serverState03, {
            pricing_tier: serverState03.pricing_tier || p.tier,
            full_value_usd: serverState03.full_value_usd != null ? serverState03.full_value_usd : p.full,
            quote_usd: serverState03.quote_usd != null ? serverState03.quote_usd : p.due,
            payment_status: data.payment_status || serverState03.payment_status || 'UNPAID',
            payment_link_url: data.payment_link_url || serverState03.payment_link_url || '',
            deposit_paid_at: serverState03.deposit_paid_at || '',
            paid_at: serverState03.paid_at || '',
            gates: Object.assign({}, serverState03.gates || {}, { '03-m2': (serverState03.gates && serverState03.gates['03-m2']) || 'DRAFT_STAGED' })
          }));
          if (typeof refreshStepperVisuals === 'function') {
            refreshStepperVisuals(nextLocal);
          }
          if (typeof refreshStage03PaymentUI === 'function') {
            refreshStage03PaymentUI(nextLocal);
          }
          if (paymentLinkNoteEl && includePaymentLink && data.payment_link) {
            const pl = data.payment_link;
            if (pl.ok && pl.payment_link_url) {
              paymentLinkNoteEl.textContent = 'Stripe payment link generated and embedded in PLAIN_TEXT draft.';
            } else if (pl.status === 'SKIPPED_ISOLATED') {
              paymentLinkNoteEl.textContent = 'Stripe link skipped ([CLIENT-ISOLATED] active) · local PDF and draft staged.';
            } else if (pl.status === 'BLOCKED_WHITE_LABEL') {
              paymentLinkNoteEl.textContent = 'Stripe link skipped (tenant-scoped Stripe key required for white-label) · PDF and draft staged.';
            } else if (pl.status === 'UNCONFIGURED') {
              paymentLinkNoteEl.textContent = 'Stripe link skipped (STRIPE_SECRET_KEY not configured) · PDF and draft staged.';
            } else {
              paymentLinkNoteEl.textContent = 'Stripe link unavailable (' + String(pl.reason || pl.status || 'skipped') + ') · PDF and draft staged.';
            }
          }
          const draftEl = document.getElementById('gmail-draft-preview');
          if (draftEl && data.draft) {
            draftEl.textContent = formatStagedGmailDraft(data.draft, data.invoice_pdf);
            draftEl.dataset.fdStagedDraft = 'true';
          }
          if (invoiceArtifactEl && data.invoice_pdf) {
            invoiceArtifactEl.textContent = data.invoice_pdf;
          }
          if (data.pdf_url) {
            renderInlinePdfPreview(s03PreviewIds, {
              pdfUrl: data.pdf_url,
              pdfFile: data.invoice_pdf || '',
              brand: data.brand || brandSel.brand_override,
              whiteLabel: brandSel.white_label || data.brand === 'it_whitelabel'
            });
          }
          enableStage04Advance(
            data.invoice_pdf
              ? ('DRAFT STAGED · ' + data.invoice_pdf)
              : 'DRAFT STAGED · READY FOR STAGE 04'
          );
          showToast(
            data.invoice_pdf
              ? (data.invoice_pdf + ' (' + fmtUsd(p.due, 2) + ') compiled & draft staged · verify preview before advancing')
              : 'PLAIN_TEXT Gmail draft staged (no auto-send) · verify preview before advancing',
            'ok'
          );
        });
      });
    });
    bindButtonByText('Advance to Stage 04', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      const prereq = typeof evaluateStage03Mode2Prerequisites === 'function'
        ? evaluateStage03Mode2Prerequisites(loadState())
        : { allPassed: true, items: [] };
      if (!prereq.allPassed) {
        if (triggerBtn) {
          triggerBtn.disabled = true;
          triggerBtn.setAttribute('aria-disabled', 'true');
        }
        showToast('Mode 2 locked: complete prerequisite gates before advancing to Stage 04', 'error');
        return;
      }
      if (triggerBtn && triggerBtn.disabled) return;
      withPendingButton(triggerBtn, { pendingLabel: 'Advancing…' }, function () {
        return advanceSelectedStage('04', '03-M2 invoice verified · advancing to Stage 04', {
          route: STAGE_ROUTES['04'],
          toastMessage: 'Invoice verified & draft staged · advancing to Stage 04',
          errorMessage: 'Failed to advance to Stage 04'
        });
      });
    });
  }

  if (path.includes('stage_04_drive_catalog_architect')) {
    const catalogToggle = document.getElementById('catalog-version-toggle');
    if (catalogToggle && !catalogToggle.dataset.fdPersistedWired) {
      catalogToggle.dataset.fdPersistedWired = 'true';
      const applyCatalogModeVisual = function (mode) {
        const rev = (loadState().revision) || 'v1.1';
        catalogToggle.dataset.mode = mode;
        const lbl = document.getElementById('catalog-version-label');
        if (lbl) lbl.textContent = 'CATALOG: ' + mode + ' ' + rev;
      };
      catalogToggle.addEventListener('click', function () {
        const mid = activeMatterId();
        if (!mid) {
          showToast('Create or select a matter before changing catalog mode', 'hold');
          return;
        }
        const prevMode = catalogToggle.dataset.mode === 'MASTER' ? 'MASTER' : 'DRAFT';
        const nextMode = prevMode === 'DRAFT' ? 'MASTER' : 'DRAFT';
        const prevState = loadState();
        const prevGate04 = (prevState.gates && prevState.gates['04']) || 'DRAFT_V1_1';
        const nextGate04 = nextMode === 'MASTER' ? 'MASTER_V1_1' : 'DRAFT_V1_1';
        applyCatalogModeVisual(nextMode);
        catalogToggle.disabled = true;
        saveState(
          { gates: { '04': nextGate04 } },
          'Stage 04 catalog version set to ' + nextMode,
          {
            onSuccess: function () {
              catalogToggle.disabled = false;
            },
            onError: function (res) {
              catalogToggle.disabled = false;
              saveLocalOnly({ gates: { '04': prevGate04 } });
              applyCatalogModeVisual(prevMode);
              showToast((res && res.errorMessage) || 'Failed to persist catalog mode — reverted', 'error');
            }
          }
        );
      });
    }

    function refreshStage04FileTree(showFeedback, triggerBtn) {
      const listEl = document.getElementById('stage04-folder-preview-list');
      const countEl = document.getElementById('metric-canonical-index-count');
      const countSubEl = document.getElementById('metric-canonical-index-sub');
      const mid = activeMatterId();
      if (!mid) {
        if (countEl) countEl.textContent = '0 Artifacts';
        if (countSubEl) countSubEl.textContent = 'PENDING';
        if (listEl) {
          listEl.textContent = '';
          const empty = document.createElement('div');
          empty.className = 'p-md rounded bg-surface border border-outline-variant text-on-surface-variant';
          empty.textContent = 'No active matter selected. Create or open a matter to inspect workspace artifacts.';
          listEl.appendChild(empty);
        }
        return Promise.resolve();
      }
      if (triggerBtn) triggerBtn.disabled = true;
      return apiFetch('/api/stage02/files?matter_id=' + encodeURIComponent(mid)).then(function (res) {
        if (triggerBtn) triggerBtn.disabled = false;
        if (!res.ok || !res.data) {
          if (showFeedback) {
            showToast(res.errorMessage || 'Failed to refresh file tree from /api/stage02/files', 'error');
          }
          return;
        }
        const files = Array.isArray(res.data.files) ? res.data.files : [];
        if (countEl) {
          countEl.textContent = files.length + ' Artifact' + (files.length === 1 ? '' : 's');
        }
        if (countSubEl) {
          countSubEl.textContent = files.length > 0 ? 'LIVE WORKSPACE' : 'PENDING';
        }
        if (listEl) {
          listEl.textContent = '';
          if (!files.length) {
            const empty = document.createElement('div');
            empty.className = 'p-md rounded bg-surface border border-outline-variant text-on-surface-variant';
            empty.textContent = 'No files found yet for ' + mid + '. Generate deliverables in Stage 02 Build first.';
            listEl.appendChild(empty);
          } else {
            files.forEach(function (f) {
              const row = document.createElement('div');
              const isDossier = String(f.name || '').toLowerCase().includes('dossier');
              row.className = isDossier
                ? 'p-md rounded bg-secondary-container border border-secondary flex flex-wrap items-center justify-between gap-sm'
                : 'p-md rounded bg-surface border border-outline-variant flex flex-wrap items-center justify-between gap-sm';
              const link = document.createElement('a');
              const s04FileUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(f.name || '');
              if (typeof bindAuthenticatedFileLink === 'function') {
                bindAuthenticatedFileLink(link, { mode: 'tab', url: s04FileUrl, filename: String(f.name || '') });
              } else {
                link.href = withTenantUrl(s04FileUrl);
              }
              link.target = '_blank';
              link.rel = 'noopener';
              link.className = (isDossier ? 'text-on-secondary-container' : 'text-tertiary') + ' hover:underline min-w-0 break-words';
              link.textContent = String(f.name || '');
              const rightWrap = document.createElement('div');
              rightWrap.className = 'flex items-center gap-sm shrink-0';
              const meta = document.createElement('span');
              meta.className = (isDossier ? 'text-on-secondary-container' : 'text-success') + ' shrink-0 tabular-nums';
              meta.textContent = String(f.scope || 'workspace').toUpperCase() + ' · ' + fmtBytes(f.bytes);
              const previewBtn = document.createElement('button');
              previewBtn.type = 'button';
              previewBtn.className = 'fd-preview-trigger-btn';
              previewBtn.textContent = 'Preview';
              previewBtn.setAttribute('aria-label', 'Preview ' + String(f.name || 'file'));
              previewBtn.addEventListener('click', function () {
                if (typeof window.openDeliverableLightbox === 'function') {
                  window.openDeliverableLightbox({
                    matterId: mid,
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
              listEl.appendChild(row);
            });
          }
        }
        if (showFeedback) {
          showToast('File tree refreshed · ' + files.length + ' file' + (files.length === 1 ? '' : 's') + ' loaded', 'ok');
        }
      });
    }

    bindButtonByText('Refresh File Tree', function (e) {
      const btn = e && e.currentTarget ? e.currentTarget : null;
      refreshStage04FileTree(true, btn);
    });
    refreshStage04FileTree(false, null);
    bindButtonByText('Commit Catalog & Advance to 05', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      const mountAnchor = (triggerBtn && triggerBtn.parentElement) || document.querySelector('main');
      runAsyncStageJob({
        stageKey: 'stage04-commit',
        title: 'STAGE 04 · CATALOG COMMIT & VECTOR ROUTING',
        url: '/api/stage04/commit',
        body: { matter_id: activeMatterId() },
        lockButtons: [triggerBtn],
        triggerBtn: triggerBtn,
        timelineId: 'fd-s04-job-timeline',
        mountAnchor: mountAnchor,
        mountPosition: 'append',
        startToast: 'Committing Stage 04 Catalog & Qdrant routing…',
        onSuccess: function (data) {
          const toggle = document.getElementById('catalog-version-toggle');
          const toggleLabel = document.getElementById('catalog-version-label');
          if (toggle) {
            toggle.dataset.mode = 'MASTER';
            if (toggleLabel) toggleLabel.textContent = 'CATALOG: MASTER ' + ((loadState().revision) || 'v1.1');
          }
          const purgedCount = data && data.manifest && typeof data.manifest.purged_count === 'number'
            ? data.manifest.purged_count
            : 0;
          const purgeCountEl = document.getElementById('metric-purge-count');
          const purgeBytesEl = document.getElementById('metric-purge-bytes');
          const purgeBadgeEl = document.getElementById('stage04-purge-badge');
          if (purgeCountEl) purgeCountEl.textContent = purgedCount + ' File' + (purgedCount === 1 ? '' : 's') + ' Purged';
          if (purgeBytesEl) purgeBytesEl.textContent = purgedCount > 0 ? 'DEDUPED' : '0 BYTES · CLEAN';
          if (purgeBadgeEl) purgeBadgeEl.textContent = purgedCount + ' PURGED';
          const countSubEl = document.getElementById('metric-canonical-index-sub');
          if (countSubEl) countSubEl.textContent = 'SHA-256 DEDUPED';
          const fw = data && data.manifest ? data.manifest.qdrant_firewall : 'BLOCKED';
          if (data && data.state && typeof data.state === 'object') {
            applyServerStateLocal(data.state);
          }
          return advanceSelectedStage('05', 'Stage 04 Catalog v1.1 committed · Qdrant ' + fw, {
            route: STAGE_ROUTES['05'],
            toastMessage: 'Catalog v1.1 committed (Qdrant 768-D: ' + fw + ') · advancing to Stage 05',
            errorMessage: 'Failed to advance to Stage 05'
          });
        },
        onFailure: function (errMsg) {
          showToast(errMsg || 'Failed to commit catalog', 'error');
        }
      });
    });
  }

  if (path.includes('stage_05_self_improvement_architect')) {
    if (typeof mountStage05RSIPanel === 'function') {
      mountStage05RSIPanel();
    }

    const freezeSwitch = document.getElementById('freeze-toggle');
    let suppressFreezeSync = false;
    function setFreezeVisual(checked) {
      if (!freezeSwitch) return;
      const want = checked ? 'true' : 'false';
      if (freezeSwitch.getAttribute('aria-checked') === want) return;
      suppressFreezeSync = true;
      try {
        freezeSwitch.click();
      } finally {
        suppressFreezeSync = false;
      }
    }
    function applyFreezeState(frozen, eventMsg, prevFrozen, onOk, patchOverride) {
      if (freezeSwitch) freezeSwitch.disabled = true;
      const revert = function (errMsg) {
        setFreezeVisual(prevFrozen);
        showToast(errMsg || 'Failed to update release freeze state', 'error');
      };
      const payload = patchOverride && typeof patchOverride === 'object'
        ? patchOverride
        : { frozenRelease: frozen };
      return syncRemoteState(payload, eventMsg)
        .then(function (res) {
          if (freezeSwitch) freezeSwitch.disabled = false;
          if (!res || !res.ok) {
            const msg = (res && ((res.data && res.data.message) || res.errorMessage)) || 'Failed to update release freeze state';
            revert(msg);
            return res;
          }
          const next = (res.data && res.data.matter_id)
            ? applyServerStateLocal(res.data)
            : saveLocalOnly(payload);
          setFreezeVisual(Boolean(next.frozenRelease));
          if (typeof refreshStepperVisuals === 'function') refreshStepperVisuals(next);
          if (typeof window.__fdRefreshLifecycleBar === 'function') window.__fdRefreshLifecycleBar(next);
          if (typeof onOk === 'function') onOk(next, res);
          return res;
        })
        .catch(function (err) {
          if (freezeSwitch) freezeSwitch.disabled = false;
          console.warn('[flightdeck] freeze state update failed:', err);
          revert(err && err.message ? err.message : 'Failed to update release freeze state');
        });
    }
    const saved = loadState();
    if (freezeSwitch && saved.frozenRelease && freezeSwitch.getAttribute('aria-checked') !== 'true') {
      setFreezeVisual(true);
    }
    if (freezeSwitch) {
      freezeSwitch.addEventListener('click', function () {
        if (suppressFreezeSync) return;
        setTimeout(function () {
          const frozen = freezeSwitch.getAttribute('aria-checked') === 'true';
          applyFreezeState(
            frozen,
            frozen ? 'Release v1.1 frozen' : 'Release v1.1 unfrozen',
            !frozen,
            function () {
              setShipConfirmation(frozen);
              showToast(frozen ? 'Release v1.1 frozen' : 'Release v1.1 unfrozen', frozen ? 'ok' : 'hold');
            }
          );
        }, 0);
      });
    }

    const shipSection = document.querySelector('section[aria-label="Freeze and Ship Gate"]');
    const shipFooter = shipSection ? shipSection.querySelector('footer') : null;
    const defaultBundleBtnClass = 'inline-flex items-center justify-center gap-xs px-md py-sm rounded bg-surface-container text-tertiary border border-tertiary font-label text-label-lg hover:bg-tertiary-container cursor-pointer transition-colors duration-state-change ease-state-change';
    const highlightedBundleBtnClass = 'inline-flex items-center justify-center gap-xs px-md py-sm rounded bg-primary-container text-on-primary-container border-2 border-primary font-label text-label-lg hover:bg-primary hover:text-on-primary cursor-pointer transition-colors duration-state-change ease-state-change shadow-xl';

    function ensureBundleDownloadButton() {
      let previewBundleBtn = document.getElementById('fd-preview-bundle-btn');
      if (!previewBundleBtn && shipFooter) {
        previewBundleBtn = document.createElement('button');
        previewBundleBtn.id = 'fd-preview-bundle-btn';
        previewBundleBtn.type = 'button';
        previewBundleBtn.className = defaultBundleBtnClass;
        previewBundleBtn.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z" stroke-linecap="round" stroke-linejoin="round"/><circle cx="12" cy="12" r="3"/></svg><span>Preview Bundle</span>';
        previewBundleBtn.addEventListener('click', function () {
          const mid = activeMatterId();
          if (!mid) {
            showToast('Create or select a matter before previewing bundle contents', 'hold');
            return;
          }
          previewBundleBtn.disabled = true;
          apiFetch('/api/stage02/files?matter_id=' + encodeURIComponent(mid))
            .then(function (res) {
              previewBundleBtn.disabled = false;
              if (!res || !res.ok || !res.data) {
                showToast((res && res.errorMessage) || 'Failed to load bundle contents from /api/stage02/files', 'error');
                return;
              }
              const files = Array.isArray(res.data.files) ? res.data.files : [];
              if (typeof window.openDeliverableLightbox === 'function') {
                window.openDeliverableLightbox({
                  matterId: mid,
                  files: files,
                  bundleMode: true,
                  triggerEl: previewBundleBtn
                });
              }
            })
            .catch(function (err) {
              previewBundleBtn.disabled = false;
              console.warn('[flightdeck] preview bundle failed:', err);
              showToast('Unable to preview bundle contents', 'error');
            });
        });
        shipFooter.appendChild(previewBundleBtn);
      }
      let dlBtn = document.getElementById('fd-download-bundle-btn');
      if (!dlBtn && shipFooter) {
        dlBtn = document.createElement('a');
        dlBtn.id = 'fd-download-bundle-btn';
        dlBtn.className = defaultBundleBtnClass;
        dlBtn.innerHTML = '<span class="material-symbols-outlined text-body-md" aria-hidden="true">download</span><span>Release .zip</span>';
        shipFooter.appendChild(dlBtn);
      }
      if (dlBtn) {
        dlBtn.href = withTenantUrl('/api/stage05/bundle?matter_id=' + encodeURIComponent(activeMatterId()));
        if (typeof bindBundleDownloadButton === 'function') bindBundleDownloadButton(dlBtn);
      }
      return dlBtn;
    }

    function setShipConfirmation(visible) {
      const dlBtn = ensureBundleDownloadButton();
      if (dlBtn) {
        dlBtn.className = visible ? highlightedBundleBtnClass : defaultBundleBtnClass;
      }
      if (!shipSection) return;
      let banner = document.getElementById('stage05-ship-confirmation');
      if (!visible) {
        if (banner) banner.hidden = true;
        return;
      }
      const mid = activeMatterId();
      if (!banner) {
        banner = document.createElement('div');
        banner.id = 'stage05-ship-confirmation';
        banner.setAttribute('role', 'status');
        banner.setAttribute('aria-live', 'polite');
        banner.className = 'p-md rounded bg-primary-container border-2 border-primary flex flex-wrap items-center justify-between gap-md';

        const copyWrap = document.createElement('div');
        copyWrap.className = 'flex flex-col gap-xs';

        const heading = document.createElement('span');
        heading.className = 'font-mono text-mono-sm text-on-primary-container font-semibold';
        heading.textContent = 'RELEASE v1.1 FROZEN & SHIPPED';

        const detail = document.createElement('span');
        detail.id = 'stage05-ship-confirmation-detail';
        detail.className = 'font-body text-body-sm text-on-surface';

        copyWrap.appendChild(heading);
        copyWrap.appendChild(detail);

        const railLink = document.createElement('a');
        railLink.id = 'stage05-return-rail-link';
        railLink.href = STAGE_ROUTES.rail;
        railLink.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-primary text-on-primary border border-primary font-label text-label-lg hover:bg-on-primary-container transition-colors duration-state-change ease-state-change shrink-0';
        const railIcon = document.createElement('span');
        railIcon.className = 'material-symbols-outlined text-body-md';
        railIcon.setAttribute('aria-hidden', 'true');
        railIcon.textContent = 'arrow_back';
        const railLabel = document.createElement('span');
        railLabel.textContent = 'Return to Pipeline Rail';
        railLink.appendChild(railIcon);
        railLink.appendChild(railLabel);

        banner.appendChild(copyWrap);
        banner.appendChild(railLink);

        if (shipFooter) {
          shipSection.insertBefore(banner, shipFooter);
        } else {
          shipSection.appendChild(banner);
        }
      }
      const detailEl = document.getElementById('stage05-ship-confirmation-detail');
      if (detailEl) {
        detailEl.textContent = 'Immutable bundle ready for ' + mid + '. Download Release .zip below or return to the Pipeline Rail.';
      }
      banner.hidden = false;
    }

    ensureBundleDownloadButton();

    bindButtonByText('Hold Release / Resolve P1', function () {
      const prevFrozen = freezeSwitch
        ? freezeSwitch.getAttribute('aria-checked') === 'true'
        : Boolean(loadState().frozenRelease);
      applyFreezeState(false, 'Stage 05 release held to resolve P1', prevFrozen, function () {
        const p1Filter = document.querySelector('.triage-filter[data-filter="P1"]');
        if (p1Filter) p1Filter.click();
        setShipConfirmation(false);
        showToast('Release UNFROZEN · filtered to P1 blockers', 'hold');
      });
    });

    bindButtonByText('Freeze v1.1 & Ship', function (e) {
      const triggerBtn = e && e.currentTarget ? e.currentTarget : null;
      const currentState = loadState();
      const prevFrozen = freezeSwitch
        ? freezeSwitch.getAttribute('aria-checked') === 'true'
        : Boolean(currentState.frozenRelease);
      const payload = { frozenRelease: true, gates: { '05': 'SHIPPED_V1_1' } };
      if (!currentState.frozenRelease) {
        payload.selectedStage = '05';
      }
      withPendingButton(triggerBtn, { pendingLabel: 'Freezing & Shipping…' }, function () {
        return applyFreezeState(true, 'Release v1.1 frozen & shipped', prevFrozen, function () {
          setShipConfirmation(true);
          showToast('Release v1.1 FROZEN & SHIPPED · Release .zip ready for download', 'ok');
        }, payload);
      });
    });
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
  nickBtn.title = saved.nickname ? ('Callsign: ' + saved.nickname + ' (click to edit)') : 'Set matter callsign';
  nickBtn.setAttribute('aria-label', saved.nickname ? ('Callsign: ' + saved.nickname) : 'Set matter callsign');
  nickBtn.addEventListener('click', function () {
    const current = loadState();
    let activeMode = 'manual';

    const bodyWrap = document.createElement('div');
    bodyWrap.className = 'flex flex-col gap-md';

    const modeGroup = document.createElement('div');
    modeGroup.className = 'grid grid-cols-2 gap-xs';
    modeGroup.setAttribute('role', 'tablist');
    modeGroup.setAttribute('aria-label', 'Callsign mode');

    const manualTab = document.createElement('button');
    manualTab.type = 'button';
    manualTab.id = 'fd-callsign-mode-manual';
    manualTab.dataset.callsignMode = 'manual';
    manualTab.setAttribute('role', 'tab');
    manualTab.textContent = 'Manual Callsign';

    const ollamaTab = document.createElement('button');
    ollamaTab.type = 'button';
    ollamaTab.id = 'fd-callsign-mode-ollama';
    ollamaTab.dataset.callsignMode = 'ollama';
    ollamaTab.setAttribute('role', 'tab');
    ollamaTab.textContent = 'Generate via Ollama';

    modeGroup.appendChild(manualTab);
    modeGroup.appendChild(ollamaTab);
    bodyWrap.appendChild(modeGroup);

    const manualWrap = document.createElement('div');
    manualWrap.id = 'fd-callsign-manual-panel';
    manualWrap.className = 'flex flex-col gap-xs';
    const manualLabel = document.createElement('label');
    manualLabel.className = 'font-label text-label-sm text-on-surface-variant';
    manualLabel.textContent = 'CUSTOM CALLSIGN';
    const manualInput = document.createElement('input');
    manualInput.type = 'text';
    manualInput.id = 'fd-callsign-manual-input';
    manualInput.className = 'w-full px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none';
    manualInput.placeholder = 'e.g. Walnut Tree Stand';
    manualInput.value = current.nickname || '';
    manualWrap.appendChild(manualLabel);
    manualWrap.appendChild(manualInput);
    bodyWrap.appendChild(manualWrap);

    const ollamaWrap = document.createElement('div');
    ollamaWrap.id = 'fd-callsign-ollama-panel';
    ollamaWrap.className = 'flex flex-col gap-xs';
    ollamaWrap.hidden = true;
    const ollamaLabel = document.createElement('label');
    ollamaLabel.className = 'font-label text-label-sm text-on-surface-variant';
    ollamaLabel.textContent = 'MATTER BRIEF FOR LOCAL OLLAMA';
    const ollamaInput = document.createElement('textarea');
    ollamaInput.id = 'fd-callsign-ollama-input';
    ollamaInput.rows = 3;
    ollamaInput.className = 'w-full px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none';
    ollamaInput.placeholder = 'Paste a project brief or scope summary to auto-generate a short callsign…';
    ollamaInput.value = current.intake_summary || current.nickname || '';
    ollamaWrap.appendChild(ollamaLabel);
    ollamaWrap.appendChild(ollamaInput);
    bodyWrap.appendChild(ollamaWrap);

    const errEl = document.createElement('span');
    errEl.className = 'font-mono text-mono-sm text-error';
    errEl.hidden = true;
    bodyWrap.appendChild(errEl);

    let modalCtx = null;
    function setMode(mode) {
      activeMode = mode === 'ollama' ? 'ollama' : 'manual';
      const isOllama = activeMode === 'ollama';
      manualWrap.hidden = isOllama;
      ollamaWrap.hidden = !isOllama;
      errEl.hidden = true;

      manualTab.setAttribute('aria-selected', String(!isOllama));
      ollamaTab.setAttribute('aria-selected', String(isOllama));
      manualTab.className = !isOllama
        ? 'px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm font-semibold cursor-pointer'
        : 'px-sm py-xs rounded bg-surface text-on-surface-variant border border-outline-variant font-mono text-mono-sm hover:border-primary cursor-pointer';
      ollamaTab.className = isOllama
        ? 'px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm font-semibold cursor-pointer'
        : 'px-sm py-xs rounded bg-surface text-on-surface-variant border border-outline-variant font-mono text-mono-sm hover:border-primary cursor-pointer';

      if (modalCtx && modalCtx.confirmBtn) {
        modalCtx.confirmBtn.textContent = isOllama ? 'Generate Callsign' : 'Save Callsign';
      }
      const focusTarget = isOllama ? ollamaInput : manualInput;
      if (typeof focusTarget.focus === 'function') focusTarget.focus();
    }

    manualTab.addEventListener('click', function () { setMode('manual'); });
    ollamaTab.addEventListener('click', function () { setMode('ollama'); });

    openFlightdeckModal({
      id: 'fd-callsign-modal',
      title: 'Matter Callsign',
      bodyNode: bodyWrap,
      confirmLabel: 'Save Callsign',
      cancelLabel: 'Cancel',
      triggerEl: nickBtn,
      initialFocus: manualInput,
      onOpen: function (ctx) {
        modalCtx = ctx;
        setMode('manual');
        manualInput.addEventListener('keydown', function (e) {
          if (e.key === 'Enter' && ctx.confirmBtn) {
            e.preventDefault();
            ctx.confirmBtn.click();
          }
        });
      },
      onConfirm: function (ctx) {
        errEl.hidden = true;
        if (activeMode === 'manual') {
          const trimmed = String(manualInput.value || '').trim();
          if (!trimmed) {
            errEl.textContent = 'Enter a callsign before saving.';
            errEl.hidden = false;
            manualInput.focus();
            return false;
          }
          const next = saveState({ nickname: trimmed }, 'Callsign set to ' + trimmed);
          hydrateDynamicMatterDOM(next);
          showToast('Callsign updated: “' + trimmed + '”', 'ok');
          return trimmed;
        }
        const brief = String(ollamaInput.value || '').trim();
        if (!brief) {
          errEl.textContent = 'Enter a matter brief for Ollama to generate a callsign.';
          errEl.hidden = false;
          ollamaInput.focus();
          return false;
        }
        return withPendingButton(ctx.confirmBtn, {
          pendingLabel: 'Generating…',
          toastMessage: 'Generating callsign via local Ollama…'
        }, function () {
          return apiFetch('/api/matter/nickname', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ matter_id: activeMatterId(), content: brief })
          })
            .then(function (resp) {
              const res = resp && resp.ok ? resp.data : null;
              if (!res || !res.nickname) {
                showToast((resp && resp.errorMessage) || 'Ollama callsign generation failed', 'hold');
                return false;
              }
              const next = (res.state && typeof res.state === 'object')
                ? applyServerStateLocal(Object.assign({}, res.state, { nickname: res.nickname, intake_summary: brief }))
                : saveLocalOnly({ nickname: res.nickname, intake_summary: brief });
              hydrateDynamicMatterDOM(next);
              showToast('Ollama callsign: “' + res.nickname + '” (' + res.source + ')', 'ok');
              return res.nickname;
            })
            .catch(function () {
              showToast('Ollama nickname endpoint unreachable', 'hold');
              return false;
            });
        });
      }
    });
  });
  pillBox.insertAdjacentElement('afterend', nickBtn);

  const wrap = document.createElement('div');
  wrap.id = 'fd-matter-controls';
  wrap.className = 'relative inline-flex items-center gap-xs';

  const listBtn = document.createElement('button');
  listBtn.type = 'button';
  listBtn.id = 'fd-matter-list-btn';
  listBtn.setAttribute('aria-haspopup', 'dialog');
  listBtn.setAttribute('aria-controls', 'fd-matter-portfolio-drawer');
  listBtn.setAttribute('aria-expanded', 'false');
  listBtn.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-surface text-on-surface-variant border border-outline-variant font-mono text-mono-sm hover:border-primary hover:text-primary cursor-pointer transition-colors duration-state-change ease-state-change';
  listBtn.innerHTML = '<span>Open Portfolio</span><span class="material-symbols-outlined text-body-sm" aria-hidden="true">folder_open</span>';

  const newBtn = document.createElement('button');
  newBtn.type = 'button';
  newBtn.id = 'fd-new-matter-btn';
  newBtn.className = 'inline-flex items-center gap-xs px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm hover:bg-primary hover:text-on-primary cursor-pointer transition-colors duration-state-change ease-state-change';
  newBtn.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">add</span><span>New</span>';

  const moreWrap = document.createElement('div');
  moreWrap.id = 'fd-more-menu-wrap';
  moreWrap.className = 'fd-overflow-wrap';

  const moreBtn = document.createElement('button');
  moreBtn.type = 'button';
  moreBtn.id = 'fd-more-menu-btn';
  moreBtn.className = 'fd-overflow-trigger';
  moreBtn.setAttribute('aria-haspopup', 'menu');
  moreBtn.setAttribute('aria-expanded', 'false');
  moreBtn.setAttribute('aria-controls', 'fd-more-menu');
  moreBtn.innerHTML = '<span>More</span><span aria-hidden="true">▾</span>';

  const moreMenu = document.createElement('div');
  moreMenu.id = 'fd-more-menu';
  moreMenu.className = 'fd-overflow-menu';
  moreMenu.setAttribute('role', 'menu');
  moreMenu.hidden = true;

  const hudLink = document.createElement('a');
  hudLink.href = '/api/esp32/hud';
  hudLink.target = '_blank';
  hudLink.rel = 'noopener';
  hudLink.className = 'fd-overflow-item';
  hudLink.setAttribute('role', 'menuitem');
  hudLink.title = 'Compact JSON telemetry endpoint for ESP32-P4 HUD';
  hudLink.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">developer_board</span><span>ESP32-P4 HUD</span>';

  const removeBtn = document.createElement('button');
  removeBtn.type = 'button';
  removeBtn.id = 'fd-remove-matter-btn';
  removeBtn.className = 'fd-overflow-item fd-overflow-item-danger';
  removeBtn.setAttribute('role', 'menuitem');
  removeBtn.innerHTML = '<span class="material-symbols-outlined text-body-sm" aria-hidden="true">delete</span><span>Remove Matter</span>';

  moreMenu.appendChild(hudLink);
  moreMenu.appendChild(removeBtn);
  moreWrap.appendChild(moreBtn);
  moreWrap.appendChild(moreMenu);

  const moreMenuCtrl = typeof initAccessibleMenu === 'function'
    ? initAccessibleMenu(moreBtn, moreMenu)
    : null;

  function setMoreMenuOpen(open) {
    if (moreMenuCtrl) {
      moreMenuCtrl.setOpen(open, false);
    } else {
      moreMenu.hidden = !open;
      moreBtn.setAttribute('aria-expanded', String(open));
    }
  }

  if (!moreMenuCtrl) {
    moreBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      setMoreMenuOpen(moreMenu.hidden);
    });
    hudLink.addEventListener('click', function () {
      setMoreMenuOpen(false);
    });
    document.addEventListener('click', function (e) {
      if (!moreMenu.hidden && !moreWrap.contains(e.target)) {
        setMoreMenuOpen(false);
      }
    });
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !moreMenu.hidden) {
        setMoreMenuOpen(false);
        moreBtn.focus();
      }
    });
  }

  wrap.appendChild(listBtn);
  wrap.appendChild(newBtn);
  wrap.appendChild(moreWrap);
  pillBox.parentElement.appendChild(wrap);

  function switchMatter(matter, forceStage00) {
    function commitSwitch() {
      const prevMid = activeMatterId();
      if (typeof invalidateMatterReadCache === 'function') {
        if (prevMid) invalidateMatterReadCache(prevMid);
        if (matter && matter.matter_id) invalidateMatterReadCache(matter.matter_id);
      }
      if (window.fdDirtyRegistry) {
        window.fdDirtyRegistry.cancelAllTimers();
      }
      const targetStage = forceStage00 ? '00' : (matter.selectedStage || '00');
      const baseRoute = STAGE_ROUTES[targetStage] || STAGE_ROUTES.rail;
      const targetRoute = buildMatterUrl(baseRoute, matter.matter_id);
      resetMatterState(buildMatterStatePatch(matter, {
        selectedStage: targetStage,
        lastRoute: targetRoute
      }));
      const label = matter.nickname ? (matter.nickname + ' (' + matter.matter_id + ')') : matter.matter_id;
      navigateTo(targetRoute, 'Opened ' + label + ' → Stage ' + targetStage.toUpperCase(), matter.matter_id);
    }

    const curMid = activeMatterId();
    if (
      window.fdDirtyRegistry &&
      window.fdDirtyRegistry.hasDirtyEditors(curMid) &&
      matter &&
      matter.matter_id &&
      matter.matter_id !== curMid
    ) {
      const targetLabel = matter.nickname ? (matter.nickname + ' (' + matter.matter_id + ')') : matter.matter_id;
      fdOpenUnsavedModal({
        title: 'Unsaved changes in ' + curMid,
        message: 'You have unsynced edits in ' + curMid + '. Save or discard them before switching to ' + targetLabel + '?',
        onSaveAndSwitch: function () {
          return window.fdDirtyRegistry.flushAllDirty(curMid).then(function (ok) {
            if (!ok) {
              showToast('Could not sync all pending edits · switch cancelled', 'error');
              return false;
            }
            commitSwitch();
            return true;
          });
        },
        onDiscardAndSwitch: function () {
          window.fdDirtyRegistry.discardAllDirty(curMid);
          commitSwitch();
        },
        onCancel: function () {}
      });
      return;
    }

    commitSwitch();
  }
  window.__fdSwitchMatter = switchMatter;

  function formatRelativeTime(isoStr) {
    if (!isoStr) return '—';
    const ts = Date.parse(isoStr);
    if (isNaN(ts)) return String(isoStr).slice(0, 10);
    const diffSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
    if (diffSec < 60) return 'just now';
    if (diffSec < 3600) return Math.floor(diffSec / 60) + 'm ago';
    if (diffSec < 86400) return Math.floor(diffSec / 3600) + 'h ago';
    return Math.floor(diffSec / 86400) + 'd ago';
  }

  // Right-anchored Matter Portfolio Drawer (searchable, faceted, keyboard-navigable)
  const backdrop = document.createElement('div');
  backdrop.id = 'fd-matter-portfolio-backdrop';
  backdrop.className = 'fd-portfolio-backdrop';
  backdrop.hidden = true;

  const drawer = document.createElement('aside');
  drawer.id = 'fd-matter-portfolio-drawer';
  drawer.setAttribute('role', 'dialog');
  drawer.setAttribute('aria-modal', 'true');
  drawer.setAttribute('aria-label', 'Matter Portfolio Drawer');
  drawer.className = 'fd-portfolio-drawer w-[min(760px,100vw)]';
  drawer.hidden = true;

  drawer.innerHTML =
    '<div class="fd-portfolio-header">' +
      '<div class="fd-portfolio-title-wrap">' +
        '<h2 class="fd-portfolio-title">Matter Portfolio</h2>' +
        '<span id="fd-portfolio-count" class="fd-portfolio-count">0 of 0 matters</span>' +
      '</div>' +
      '<button type="button" id="fd-portfolio-close" aria-label="Close drawer" class="fd-portfolio-close">' +
        '<span class="material-symbols-outlined" aria-hidden="true">close</span>' +
      '</button>' +
    '</div>' +
    '<div class="fd-portfolio-filters">' +
      '<div class="fd-portfolio-search-wrap">' +
        '<svg class="fd-portfolio-search-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>' +
        '<input id="fd-portfolio-search" type="text" class="fd-portfolio-search" placeholder="Search by matter ID, nickname, or intake summary..." aria-label="Search matters" />' +
        '<kbd class="fd-portfolio-kbd">/</kbd>' +
      '</div>' +
      '<div class="fd-portfolio-facets">' +
        '<div id="fd-portfolio-entity-chips" class="fd-portfolio-chip-group" role="group" aria-label="Filter by operating entity">' +
          '<button type="button" class="fd-portfolio-chip is-active" data-filter-entity="">All</button>' +
          (_fdActionsIsTenantHost()
            ? ('<button type="button" class="fd-portfolio-chip" data-filter-entity="FieldIT-WhiteLabel">' + _fdActionsEscHtml(_fdActionsTenantLabel()) + '</button>')
            : ('<button type="button" class="fd-portfolio-chip" data-filter-entity="SpatialOps">SpatialOps</button>' +
               '<button type="button" class="fd-portfolio-chip" data-filter-entity="SLCreations">SLCreations</button>' +
               '<button type="button" class="fd-portfolio-chip" data-filter-entity="Defiant Fungi">Defiant Fungi</button>' +
               '<button type="button" class="fd-portfolio-chip" data-filter-entity="FieldIT">FieldIT</button>')) +
        '</div>' +
        '<div class="fd-portfolio-controls">' +
          '<select id="fd-portfolio-stage" class="fd-portfolio-select" aria-label="Filter by stage">' +
            '<option value="">Stage: All</option>' +
            '<option value="00">Stage: 00</option>' +
            '<option value="01">Stage: 01</option>' +
            '<option value="01b">Stage: 01b</option>' +
            '<option value="03-m1">Stage: 03-M1</option>' +
            '<option value="02">Stage: 02</option>' +
            '<option value="02b">Stage: 02b</option>' +
            '<option value="02c">Stage: 02c</option>' +
            '<option value="03-m2">Stage: 03-M2</option>' +
            '<option value="04">Stage: 04</option>' +
            '<option value="05">Stage: 05</option>' +
          '</select>' +
          '<button type="button" id="fd-portfolio-iso" class="fd-portfolio-chip" data-iso-mode="all" aria-label="Filter by isolation state">Isolation: All</button>' +
          '<label class="fd-portfolio-switch-label">' +
            '<input id="fd-portfolio-archived" type="checkbox" />' +
            '<span>Show Archived</span>' +
          '</label>' +
          '<select id="fd-portfolio-sort" class="fd-portfolio-select" aria-label="Sort matters">' +
            '<option value="updated_desc">Sort: Recently Updated</option>' +
            '<option value="updated_asc">Sort: Oldest Updated</option>' +
            '<option value="quote_desc">Sort: Quote Value</option>' +
            '<option value="nickname_asc">Sort: Nickname (A-Z)</option>' +
            '<option value="stage_asc">Sort: Stage (00-05)</option>' +
          '</select>' +
        '</div>' +
      '</div>' +
    '</div>' +
    '<div id="fd-portfolio-list" class="fd-portfolio-list" role="listbox" aria-label="Matching matters"></div>' +
    '<div class="fd-portfolio-footer">' +
      '<div>Up/Down navigate · Enter open · Esc close</div>' +
      '<div class="fd-portfolio-pager">' +
        '<span id="fd-portfolio-page-info" class="tabular-nums">Page 1 of 1</span>' +
        '<button type="button" id="fd-portfolio-prev" class="fd-portfolio-page-btn" disabled>Prev</button>' +
        '<button type="button" id="fd-portfolio-next" class="fd-portfolio-page-btn" disabled>Next</button>' +
      '</div>' +
    '</div>';

  document.body.appendChild(backdrop);
  document.body.appendChild(drawer);

  const searchInput = document.getElementById('fd-portfolio-search');
  const countBadge = document.getElementById('fd-portfolio-count');
  const stageSelect = document.getElementById('fd-portfolio-stage');
  const isoFilterBtn = document.getElementById('fd-portfolio-iso');
  const archivedCheckbox = document.getElementById('fd-portfolio-archived');
  const sortSelect = document.getElementById('fd-portfolio-sort');
  const listContainer = document.getElementById('fd-portfolio-list');
  const pageInfo = document.getElementById('fd-portfolio-page-info');
  const prevBtn = document.getElementById('fd-portfolio-prev');
  const nextBtn = document.getElementById('fd-portfolio-next');
  const closeBtn = document.getElementById('fd-portfolio-close');

  const PAGE_SIZE = 10;
  const portfolioState = {
    q: '',
    entity: '',
    stage: '',
    isolated: 'all',
    archived: false,
    sort: 'updated_desc',
    offset: 0,
    filteredCount: 0,
    totalCount: 0,
    items: [],
    focusedIndex: -1,
    triggerEl: null
  };
  let searchDebounce = null;
  let fetchSeq = 0;

  function syncEntityChipVisuals() {
    drawer.querySelectorAll('#fd-portfolio-entity-chips button[data-filter-entity]').forEach(function (btn) {
      const active = btn.dataset.filterEntity === portfolioState.entity;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', String(active));
    });
  }

  function syncIsoBtnVisuals() {
    isoFilterBtn.classList.remove('is-isolated', 'is-internal');
    if (portfolioState.isolated === 'true') {
      isoFilterBtn.textContent = '[CLIENT-ISOLATED]';
      isoFilterBtn.classList.add('is-isolated');
    } else if (portfolioState.isolated === 'false') {
      isoFilterBtn.textContent = 'INTERNAL';
      isoFilterBtn.classList.add('is-internal');
    } else {
      isoFilterBtn.textContent = 'Isolation: All';
    }
    isoFilterBtn.dataset.isoMode = portfolioState.isolated;
  }

  function updateFocusedRow(nextIndex) {
    const rows = listContainer.querySelectorAll('.fd-portfolio-row');
    if (!rows.length) {
      portfolioState.focusedIndex = -1;
      return;
    }
    const clamped = Math.max(0, Math.min(nextIndex, rows.length - 1));
    portfolioState.focusedIndex = clamped;
    rows.forEach(function (r, idx) {
      r.classList.toggle('is-focused', idx === clamped);
      r.setAttribute('aria-selected', String(idx === clamped));
    });
    rows[clamped].scrollIntoView({ block: 'nearest' });
  }

  function renderPortfolioRows() {
    listContainer.textContent = '';
    const activeId = activeMatterId();
    const items = portfolioState.items || [];

    countBadge.textContent = portfolioState.filteredCount + ' of ' + portfolioState.totalCount + ' matters';

    const totalPages = Math.max(1, Math.ceil(portfolioState.filteredCount / PAGE_SIZE));
    const currentPage = Math.min(totalPages, Math.floor(portfolioState.offset / PAGE_SIZE) + 1);
    pageInfo.textContent = 'Page ' + currentPage + ' of ' + totalPages;
    prevBtn.disabled = portfolioState.offset <= 0;
    nextBtn.disabled = (portfolioState.offset + PAGE_SIZE) >= portfolioState.filteredCount;

    if (!items.length) {
      const empty = document.createElement('div');
      empty.className = 'fd-portfolio-empty';
      empty.textContent = 'No matters match the current search and filter criteria.';
      listContainer.appendChild(empty);
      portfolioState.focusedIndex = -1;
      return;
    }

    items.forEach(function (m, idx) {
      const row = document.createElement('button');
      row.type = 'button';
      row.setAttribute('role', 'option');
      const isActive = m.matter_id === activeId;
      row.className = 'fd-portfolio-row' + (isActive ? ' is-active' : '');
      row.dataset.mid = m.matter_id;

      const leftWrap = document.createElement('div');
      leftWrap.className = 'fd-portfolio-row-left';

      const idEl = document.createElement('span');
      idEl.className = 'fd-portfolio-row-id';
      idEl.textContent = String(m.matter_id || '');

      const titleEl = document.createElement('span');
      titleEl.className = 'fd-portfolio-row-title';
      titleEl.textContent = String(m.nickname || 'Untitled Matter');

      leftWrap.appendChild(idEl);
      leftWrap.appendChild(titleEl);

      if (isActive) {
        const activePill = document.createElement('span');
        activePill.className = 'fd-portfolio-pill-active';
        activePill.textContent = 'Active';
        leftWrap.appendChild(activePill);
      }
      if (m.archived) {
        const archPill = document.createElement('span');
        archPill.className = 'fd-portfolio-pill-archived';
        archPill.textContent = 'ARCHIVED';
        leftWrap.appendChild(archPill);
      }
      if (m.is_demo) {
        const demoPill = document.createElement('span');
        demoPill.className = 'fd-portfolio-pill-demo';
        demoPill.textContent = 'DEMO';
        leftWrap.appendChild(demoPill);
      }

      const rightWrap = document.createElement('div');
      rightWrap.className = 'fd-portfolio-row-right';

      const subEl = document.createElement('span');
      subEl.className = 'fd-portfolio-entity';
      subEl.textContent = String(m.entity || (_fdActionsIsTenantHost() ? _fdActionsTenantLabel() : 'SpatialOps'));

      const stageEl = document.createElement('span');
      stageEl.className = 'fd-portfolio-stage';
      stageEl.textContent = String(m.selectedStage || '00').toUpperCase();

      const badgeEl = document.createElement('span');
      badgeEl.className = m.isolated ? 'fd-portfolio-badge-iso' : 'fd-portfolio-badge-int';
      badgeEl.textContent = m.isolated ? '[CLIENT-ISOLATED]' : 'INTERNAL';

      const quoteEl = document.createElement('span');
      quoteEl.className = 'fd-portfolio-quote';
      quoteEl.textContent = fmtUsd(m.quote_usd != null ? m.quote_usd : 0, 0);

      const timeEl = document.createElement('span');
      timeEl.className = 'fd-portfolio-time';
      timeEl.textContent = formatRelativeTime(m.updated_at);
      if (m.updated_at) timeEl.title = String(m.updated_at);

      rightWrap.appendChild(subEl);
      rightWrap.appendChild(stageEl);
      rightWrap.appendChild(badgeEl);
      rightWrap.appendChild(quoteEl);
      rightWrap.appendChild(timeEl);

      row.appendChild(leftWrap);
      row.appendChild(rightWrap);

      row.addEventListener('click', function () {
        closePortfolioDrawer();
        switchMatter(m, false);
      });
      row.addEventListener('mouseenter', function () {
        updateFocusedRow(idx);
      });
      listContainer.appendChild(row);
    });
    portfolioState.focusedIndex = 0;
    updateFocusedRow(0);
  }

  function fetchPortfolio() {
    const seq = ++fetchSeq;
    const params = new URLSearchParams();
    if (portfolioState.q) params.set('q', portfolioState.q);
    if (portfolioState.entity) params.set('entity', portfolioState.entity);
    if (portfolioState.stage) params.set('stage', portfolioState.stage);
    if (portfolioState.isolated === 'true' || portfolioState.isolated === 'false') {
      params.set('isolated', portfolioState.isolated);
    }
    if (portfolioState.archived) {
      params.set('archived', 'all');
    }
    params.set('sort', portfolioState.sort || 'updated_desc');
    params.set('limit', String(PAGE_SIZE));
    params.set('offset', String(portfolioState.offset));

    listContainer.textContent = '';
    const loading = document.createElement('div');
    loading.className = 'fd-portfolio-empty';
    loading.textContent = 'Querying /api/matters…';
    listContainer.appendChild(loading);

    apiFetch('/api/matters?' + params.toString())
      .then(function (res) {
        if (seq !== fetchSeq) return;
        const data = res && res.ok ? res.data : null;
        if (!data) {
          listContainer.textContent = '';
          const err = document.createElement('div');
          err.className = 'fd-portfolio-empty';
          err.textContent = (res && res.errorMessage) || 'Failed to load /api/matters';
          listContainer.appendChild(err);
          return;
        }
        portfolioState.items = Array.isArray(data.matters) ? data.matters : [];
        portfolioState.totalCount = typeof data.total_count === 'number' ? data.total_count : portfolioState.items.length;
        portfolioState.filteredCount = typeof data.filtered_count === 'number' ? data.filtered_count : portfolioState.items.length;
        renderPortfolioRows();
      })
      .catch(function () {
        if (seq !== fetchSeq) return;
        listContainer.textContent = '';
        const err = document.createElement('div');
        err.className = 'fd-portfolio-empty';
        err.textContent = 'Failed to load /api/matters';
        listContainer.appendChild(err);
      });
  }

  const portfolioDialog = createAccessibleDialog(drawer, {
    initialFocus: searchInput,
    onClose: function () {
      backdrop.hidden = true;
      listBtn.setAttribute('aria-expanded', 'false');
    }
  });

  function openPortfolioDrawer(opts) {
    const o = opts || {};
    if (typeof o.entity === 'string') {
      portfolioState.entity = o.entity;
      portfolioState.offset = 0;
    }
    if (typeof o.stage === 'string') {
      portfolioState.stage = o.stage;
      stageSelect.value = o.stage;
      portfolioState.offset = 0;
    }
    syncEntityChipVisuals();
    syncIsoBtnVisuals();
    backdrop.hidden = false;
    listBtn.setAttribute('aria-expanded', 'true');
    portfolioDialog.open(o.triggerEl || document.activeElement);
    fetchPortfolio();
  }

  function closePortfolioDrawer(restoreFocus) {
    portfolioDialog.close({ restoreFocus: restoreFocus !== false });
  }

  window.openMatterPortfolioDrawer = openPortfolioDrawer;
  window.closeMatterPortfolioDrawer = closePortfolioDrawer;

  removeBtn.addEventListener('click', function () {
    setMoreMenuOpen(false);
    const currentId = activeMatterId();
    const currentName = (loadState().nickname || currentId);
    openConfirmModal({
      id: 'fd-remove-matter-modal',
      title: 'Remove Matter',
      message: 'Remove matter "' + currentName + '" (' + currentId + ')? Its database record and linked records will be deleted; generated files will remain.',
      confirmLabel: 'Remove Matter',
      cancelLabel: 'Cancel',
      tone: 'error',
      triggerEl: moreBtn
    }).then(function (confirmed) {
      if (!confirmed) return;
      withPendingButton(removeBtn, {
        pendingLabel: 'Removing…',
        toastMessage: 'Removing matter ' + currentId + '…',
        toastTone: 'hold'
      }, function () {
        return apiFetch('/api/matter/remove', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ matter_id: currentId })
        })
          .then(function (res) {
            if (!res || !res.ok) {
              const errData = (res && res.data) || {};
              showToast(errData.error === 'cannot_delete_last_matter' ? 'Cannot remove the last remaining matter' : ((res && res.errorMessage) || errData.error || 'Failed to remove matter'), 'hold');
              return;
            }
            if (!res.data.active_matter || !res.data.active_matter.matter_id) {
              try {
                if (typeof clearTenantState === 'function') {
                  clearTenantState();
                } else if (typeof getTenantStorageKey === 'function') {
                  const storageKey = getTenantStorageKey();
                  if (storageKey && window.localStorage) {
                    window.localStorage.removeItem(storageKey);
                  }
                }
              } catch (err) {
                console.warn('[flightdeck-actions] Failed to clear localStorage on empty workspace:', err);
              }
              navigateTo(STAGE_ROUTES.landing, 'Removed ' + currentId + ' · workspace is now empty');
              return;
            }
            resetMatterState(buildMatterStatePatch(res.data.active_matter, {
              lastRoute: STAGE_ROUTES.landing
            }));
            navigateTo(STAGE_ROUTES.landing, 'Removed ' + currentId + ' · opened ' + res.data.active_matter.matter_id);
          })
          .catch(function () {
            showToast('Failed to remove matter · API unreachable', 'hold');
          });
      });
    });
  });

  listBtn.addEventListener('click', function (e) {
    e.stopPropagation();
    if (drawer.hidden) {
      openPortfolioDrawer({ entity: '', triggerEl: listBtn });
    } else {
      closePortfolioDrawer();
    }
  });

  closeBtn.addEventListener('click', closePortfolioDrawer);
  backdrop.addEventListener('click', closePortfolioDrawer);

  searchInput.addEventListener('input', function () {
    clearTimeout(searchDebounce);
    searchDebounce = setTimeout(function () {
      portfolioState.q = searchInput.value.trim();
      portfolioState.offset = 0;
      fetchPortfolio();
    }, 180);
  });

  drawer.querySelectorAll('#fd-portfolio-entity-chips button[data-filter-entity]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      portfolioState.entity = btn.dataset.filterEntity || '';
      portfolioState.offset = 0;
      syncEntityChipVisuals();
      fetchPortfolio();
    });
  });

  stageSelect.addEventListener('change', function () {
    portfolioState.stage = stageSelect.value;
    portfolioState.offset = 0;
    fetchPortfolio();
  });

  isoFilterBtn.addEventListener('click', function () {
    if (portfolioState.isolated === 'all') portfolioState.isolated = 'true';
    else if (portfolioState.isolated === 'true') portfolioState.isolated = 'false';
    else portfolioState.isolated = 'all';
    portfolioState.offset = 0;
    syncIsoBtnVisuals();
    fetchPortfolio();
  });

  archivedCheckbox.addEventListener('change', function () {
    portfolioState.archived = archivedCheckbox.checked;
    portfolioState.offset = 0;
    fetchPortfolio();
  });

  sortSelect.addEventListener('change', function () {
    portfolioState.sort = sortSelect.value;
    portfolioState.offset = 0;
    fetchPortfolio();
  });

  prevBtn.addEventListener('click', function () {
    portfolioState.offset = Math.max(0, portfolioState.offset - PAGE_SIZE);
    fetchPortfolio();
  });

  nextBtn.addEventListener('click', function () {
    if (portfolioState.offset + PAGE_SIZE < portfolioState.filteredCount) {
      portfolioState.offset += PAGE_SIZE;
      fetchPortfolio();
    }
  });

  document.addEventListener('keydown', function (e) {
    if (drawer.hidden) return;
    if (e.key === '/' && document.activeElement !== searchInput) {
      e.preventDefault();
      searchInput.focus();
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      updateFocusedRow(portfolioState.focusedIndex + 1);
      return;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      updateFocusedRow(portfolioState.focusedIndex - 1);
      return;
    }
    if (e.key === 'Enter') {
      const active = document.activeElement;
      const isSearch = active === searchInput;
      const isRow = Boolean(active && active.classList && active.classList.contains('fd-portfolio-row'));
      if (isSearch || isRow) {
        const target = isRow
          ? (portfolioState.items.find(function (m) { return m.matter_id === (active.dataset && active.dataset.mid); }) || portfolioState.items[portfolioState.focusedIndex])
          : portfolioState.items[portfolioState.focusedIndex];
        if (target) {
          e.preventDefault();
          closePortfolioDrawer(false);
          switchMatter(target, false);
        }
      }
    }
  });

  // + New Matter Modal (with Ollama Auto-Nickname, Starter Templates & Stage 00 routing)
  newBtn.addEventListener('click', function () {
    let modal = document.getElementById('fd-new-matter-modal');
    function syncModalTemplates() {
      const entitySel = document.getElementById('fd-new-matter-entity');
      const chipsWrap = document.getElementById('fd-modal-template-chips');
      const entityLbl = document.getElementById('fd-modal-template-entity');
      const briefTa = document.getElementById('fd-new-matter-brief');
      const isoCheck = document.getElementById('fd-new-matter-isolated');
      if (!entitySel || !chipsWrap) return;
      const isTenant = _fdActionsIsTenantHost();
      const entityVal = entitySel.value || (isTenant ? 'FieldIT-WhiteLabel' : 'SpatialOps');
      if (entityLbl) entityLbl.textContent = isTenant ? _fdActionsTenantLabel() : entityVal;
      if (typeof window.renderStarterTemplateChips === 'function') {
        window.renderStarterTemplateChips(chipsWrap, entityVal, {
          onSelect: function (tpl) {
            if (briefTa) {
              briefTa.value = tpl.brief;
              briefTa.focus();
            }
            if (isoCheck) {
              isoCheck.checked = entityVal === 'FieldIT-WhiteLabel' ? true : Boolean(tpl.isolated);
            }
          }
        });
      }
      if (isoCheck && entityVal === 'FieldIT-WhiteLabel') {
        isoCheck.checked = true;
      }
    }

    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'fd-new-matter-modal';
      modal.hidden = true;
      modal.className = 'fixed inset-0 z-50 bg-surface/85 flex items-center justify-center p-lg fd-modal-backdrop';
      let modalHtml =
        '<div class="w-full max-w-md rounded-md bg-surface-container border-2 border-primary p-xl flex flex-col gap-lg fd-modal-panel">' +
          '<div class="flex items-center justify-between pb-sm border-b border-outline-variant">' +
            '<h2 id="fd-new-matter-title" class="font-headline text-headline-md text-on-surface">Initialize New Matter → Stage 00</h2>' +
            '<button type="button" id="fd-modal-close" aria-label="Close new matter dialog" class="text-on-surface-variant hover:text-primary cursor-pointer"><span class="material-symbols-outlined" aria-hidden="true">close</span></button>' +
          '</div>' +
          '<div class="flex flex-col gap-md">' +
            '<label class="flex flex-col gap-xs">' +
              '<span class="font-label text-label-sm text-on-surface-variant">ENTITY</span>' +
              '<select id="fd-new-matter-entity" class="px-md py-sm rounded bg-surface border border-outline-variant font-body text-body-md text-on-surface focus:border-primary focus:outline-none">' +
                '<option value="SpatialOps">SpatialOps, LLC</option>' +
                '<option value="SLCreations">SLCreations</option>' +
                '<option value="Defiant Fungi">Defiant Fungi (DBA)</option>' +
                '<option value="FieldIT">FieldIT</option>' +
                '<option value="FieldIT-WhiteLabel">FieldIT (White-Label · No Marks)</option>' +
              '</select>' +
            '</label>' +
            '<div id="fd-new-matter-templates" class="flex flex-col gap-xs">' +
              '<div class="flex items-center justify-between gap-xs">' +
                '<span class="font-label text-label-sm text-on-surface-variant">STARTER TEMPLATES</span>' +
                '<span id="fd-modal-template-entity" class="font-mono text-mono-sm text-primary">' + (_fdActionsIsTenantHost() ? _fdActionsEscHtml(_fdActionsTenantLabel()) : 'SpatialOps') + '</span>' +
              '</div>' +
              '<div id="fd-modal-template-chips" class="fd-template-chips" role="group" aria-label="Starter brief templates"></div>' +
            '</div>' +
            '<label class="flex flex-col gap-xs">' +
              '<span class="font-label text-label-sm text-on-surface-variant">SCOPE BRIEF (LOCAL OLLAMA AUTO-NICKNAMES)</span>' +
              '<textarea id="fd-new-matter-brief" rows="3" placeholder="e.g., ESP32-P4 PoE enclosure + LVGL telemetry dashboard" class="px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none"></textarea>' +
            '</label>' +
            '<label class="flex items-center gap-sm cursor-pointer">' +
              '<input id="fd-new-matter-isolated" type="checkbox" checked class="rounded border-outline-variant bg-surface text-secondary focus:ring-secondary">' +
              '<span class="font-mono text-mono-sm text-on-secondary-container">[CLIENT-ISOLATED] · Block 768-D Qdrant RAG</span>' +
            '</label>' +
            '<div id="fd-new-matter-error" role="alert" aria-live="assertive" hidden class="px-md py-sm rounded bg-secondary-container text-on-secondary-container border border-secondary font-mono text-mono-sm"></div>' +
          '</div>' +
          '<div class="flex items-center justify-end gap-sm pt-sm border-t border-outline-variant">' +
            '<button type="button" id="fd-modal-cancel" class="px-md py-sm rounded bg-surface text-on-surface-variant border border-outline-variant font-label text-label-lg hover:border-outline cursor-pointer">Cancel</button>' +
            '<button type="button" id="fd-modal-create" class="px-lg py-sm rounded bg-primary text-on-primary border border-primary font-label text-label-lg hover:bg-on-primary-container cursor-pointer">Create &amp; Enter Stage 00</button>' +
          '</div>' +
        '</div>';
      if (_fdActionsIsTenantHost()) {
        const tenantEntityOpt = '<option value="FieldIT-WhiteLabel">' + _fdActionsEscHtml(_fdActionsTenantLabel()) + ' (White-Label)</option>';
        modalHtml = modalHtml.replace(
          /(<select id="fd-new-matter-entity"[^>]*>)[\s\S]*?(<\/select>)/,
          function (_, openTag, closeTag) { return openTag + tenantEntityOpt + closeTag; }
        );
      }
      modal.innerHTML = modalHtml;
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
      document.getElementById('fd-new-matter-entity').addEventListener('change', syncModalTemplates);
      document.getElementById('fd-modal-create').addEventListener('click', function () {
        const createBtn = document.getElementById('fd-modal-create');
        const errEl = document.getElementById('fd-new-matter-error');
        const brief = (document.getElementById('fd-new-matter-brief').value || '').trim();
        const entity = document.getElementById('fd-new-matter-entity').value;
        const isolated = entity === 'FieldIT-WhiteLabel' ? true : document.getElementById('fd-new-matter-isolated').checked;
        if (errEl) {
          errEl.textContent = '';
          errEl.hidden = true;
        }
        createBtn.disabled = true;
        createBtn.textContent = brief ? 'Nicknaming via Ollama…' : 'Creating…';
        apiFetch('/api/matters', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ entity: entity, isolated: isolated, selectedStage: '00', intake_summary: brief })
        })
          .then(function (res) {
            createBtn.disabled = false;
            createBtn.textContent = 'Create & Enter Stage 00';
            if (!res || !res.ok || !res.data) {
              const status = Number(res && res.status) || 0;
              const errMsg = (res && (res.errorMessage || (res.data && (res.data.message || res.data.error))))
                || (status ? ('Failed to create matter (HTTP ' + status + ')') : 'Failed to create matter');
              if (errEl) {
                errEl.textContent = errMsg;
                errEl.hidden = false;
              }
              if (status === 402 && !res._billingModalHandled && typeof window !== 'undefined' && typeof window.openBillingRecoveryModal === 'function') {
                window.openBillingRecoveryModal(res);
              }
              if (typeof showToast === 'function' && status !== 402) {
                showToast(errMsg, 'error');
              }
              return;
            }
            const created = res.data;
            dialog.close({ restoreFocus: false });
            try {
              const obKey = 'spatialops_flightdeck_onboarding_v1';
              const obRaw = window.localStorage.getItem(obKey);
              const ob = obRaw ? JSON.parse(obRaw) : {};
              ob.firstRealMatterCreated = true;
              window.localStorage.setItem(obKey, JSON.stringify(ob));
            } catch (err) {
              if (typeof console !== 'undefined' && console.warn) {
                console.warn('[flightdeck-actions] Unable to persist onboarding state:', err);
              }
            }
            switchMatter(created, true);
          })
          .catch(function (err) {
            createBtn.disabled = false;
            createBtn.textContent = 'Create & Enter Stage 00';
            const errMsg = (err && err.message) ? ('Failed to create matter: ' + err.message) : 'Failed to create matter';
            if (errEl) {
              errEl.textContent = errMsg;
              errEl.hidden = false;
            }
            if (typeof showToast === 'function') showToast(errMsg, 'error');
          });
      });
    }
    syncModalTemplates();
    const errEl = document.getElementById('fd-new-matter-error');
    if (errEl) {
      errEl.textContent = '';
      errEl.hidden = true;
    }
    const briefEl = document.getElementById('fd-new-matter-brief');
    if (briefEl) {
      briefEl.value = '';
    }
    modal._fdDialog.open(newBtn);
  });
}

function isEditableTarget(target) {
  if (!target) return false;
  const tag = (target.tagName || '').toUpperCase();
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (target.isContentEditable) return true;
  if (typeof target.getAttribute === 'function') {
    const ce = target.getAttribute('contenteditable');
    if (ce === '' || ce === 'true' || ce === 'plaintext-only') return true;
  }
  return false;
}

const CMDK_STAGE_META = {
  'landing': { title: 'Launchpad', sub: 'Matter launchpad & intake home' },
  'rail': { title: 'Pipeline Rail', sub: '6-stage pipeline command overview' },
  '00': { title: 'Stage 00 · Intake Router', sub: 'Canonical JSON & standing constants' },
  '01': { title: 'Stage 01 · Build & Solution Planner', sub: 'Discovery specs & voice interview' },
  '01b': { title: 'Stage 01b · Million-O-Meter', sub: 'Sub-stage ROI & readiness meter (#01b)' },
  '02': { title: 'Stage 02 · Build & Doc Executor', sub: 'CAD, deliverables & parity workbench' },
  '02b': { title: 'Stage 02b · Client Dossier', sub: 'Isolated client dossier panel (#dossier-panel-02b)' },
  '02c': { title: 'Stage 02c · Pre-Compile Typst QA', sub: 'Colab QA & Typst 0.15.1 compiler' },
  '03-m1': { title: 'Stage 03-M1 · Commercial Quote Gate', sub: 'Mode 1 quote calculator (#mode-1)' },
  '03-m2': { title: 'Stage 03-M2 · Post-Audit Invoicer', sub: 'Mode 2 invoice PDF & Gmail draft (#mode-2)' },
  '04': { title: 'Stage 04 · Drive Catalog Architect', sub: 'Drive tree & Qdrant 768-D firewall' },
  '05': { title: 'Stage 05 · Self-Improvement & Ship', sub: 'RSI triage, freeze & release bundle' }
};

function wireCommandPalette() {
  if (document.getElementById('fd-cmdk-backdrop')) return;

  const backdrop = document.createElement('div');
  backdrop.id = 'fd-cmdk-backdrop';
  backdrop.className = 'fd-cmdk-backdrop';
  backdrop.hidden = true;

  const modal = document.createElement('div');
  modal.id = 'fd-cmdk-modal';
  modal.className = 'fd-cmdk-modal';
  modal.hidden = true;
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  modal.setAttribute('aria-label', 'Command Palette');

  const header = document.createElement('div');
  header.className = 'fd-cmdk-header';

  const searchIcon = document.createElement('span');
  searchIcon.className = 'inline-flex items-center text-primary shrink-0';
  searchIcon.setAttribute('aria-hidden', 'true');
  searchIcon.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>';

  const input = document.createElement('input');
  input.id = 'fd-cmdk-input';
  input.type = 'text';
  input.className = 'fd-cmdk-input';
  input.placeholder = 'Search matters, stages (01b, 02b, 02c, 03-m2…), or quick actions…';
  input.setAttribute('role', 'combobox');
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-expanded', 'false');
  input.setAttribute('aria-controls', 'fd-cmdk-list');
  input.setAttribute('aria-label', 'Command palette search');

  const escHint = document.createElement('kbd');
  escHint.className = 'fd-cmdk-kbd';
  escHint.textContent = 'ESC';

  header.appendChild(searchIcon);
  header.appendChild(input);
  header.appendChild(escHint);

  const list = document.createElement('div');
  list.id = 'fd-cmdk-list';
  list.className = 'fd-cmdk-list';
  list.setAttribute('role', 'listbox');
  list.setAttribute('aria-label', 'Command palette results');

  const notice = document.createElement('div');
  notice.id = 'fd-cmdk-notice';
  notice.className = 'fd-cmdk-notice';
  notice.hidden = true;

  const footer = document.createElement('div');
  footer.className = 'fd-cmdk-footer';
  footer.textContent = '↑/↓ Navigate · Enter Select · Esc Close · Cmd/Ctrl+K Toggle';

  modal.appendChild(header);
  modal.appendChild(list);
  modal.appendChild(notice);
  modal.appendChild(footer);
  backdrop.appendChild(modal);
  document.body.appendChild(backdrop);

  const cmdkState = {
    open: false,
    query: '',
    matters: [],
    mattersLoaded: false,
    mattersOffline: false,
    visibleItems: [],
    selectedIndex: 0,
    triggerEl: null,
    fetchSeq: 0
  };

  function quickActions() {
    return [
      {
        kind: 'action',
        id: 'action:new-matter',
        title: 'New Matter',
        sub: 'Initialize a new matter and enter Stage 00',
        badge: 'ACTION',
        keywords: 'new matter create initialize stage 00',
        run: function () {
          const newBtn = document.getElementById('fd-new-matter-btn');
          if (newBtn && typeof newBtn.click === 'function') {
            newBtn.click();
          } else {
            navigateTo(STAGE_ROUTES.landing);
          }
        }
      },
      {
        kind: 'action',
        id: 'action:launchpad',
        title: 'Launchpad',
        sub: _fdActionsIsTenantHost() ? ('Return to ' + _fdActionsTenantLabel() + ' Launchpad (/)') : 'Return to FlightDeck Launchpad (/)',
        badge: 'ALT+H',
        keywords: 'launchpad home landing start',
        run: function () {
          navigateTo(STAGE_ROUTES.landing);
        }
      },
      {
        kind: 'action',
        id: 'action:rail',
        title: 'Pipeline Rail',
        sub: 'Open 6-Stage Pipeline Command Rail',
        badge: 'ALT+R',
        keywords: 'pipeline rail overview kanban',
        run: function () {
          navigateTo(STAGE_ROUTES.rail);
        }
      }
    ];
  }

  function stageItems() {
    return Object.keys(STAGE_ROUTES).map(function (key) {
      const meta = CMDK_STAGE_META[key] || { title: 'Stage ' + key.toUpperCase(), sub: STAGE_ROUTES[key] };
      return {
        kind: 'stage',
        id: 'stage:' + key,
        routeKey: key,
        route: STAGE_ROUTES[key],
        title: meta.title,
        sub: meta.sub,
        badge: key.toUpperCase(),
        keywords: (key + ' ' + meta.title + ' ' + meta.sub).toLowerCase(),
        run: function () {
          navigateTo(STAGE_ROUTES[key]);
        }
      };
    });
  }

  function matterItems() {
    return (cmdkState.matters || []).map(function (m) {
      const mid = String(m.matter_id || '');
      const nick = String(m.nickname || '');
      const ent = String(m.entity || (_fdActionsIsTenantHost() ? _fdActionsTenantLabel() : 'SpatialOps'));
      const stg = String(m.selectedStage || '00');
      return {
        kind: 'matter',
        id: 'matter:' + mid,
        matter: m,
        title: nick ? (nick + ' · ' + mid) : mid,
        sub: ent + ' · Stage ' + stg.toUpperCase() + (m.isolated ? ' · [CLIENT-ISOLATED]' : ' · INTERNAL'),
        badge: stg.toUpperCase(),
        keywords: (mid + ' ' + nick + ' ' + ent + ' ' + String(m.intake_summary || '')).toLowerCase(),
        run: function () {
          if (typeof window.__fdSwitchMatter === 'function') {
            window.__fdSwitchMatter(m, false);
          } else {
            const targetRoute = buildMatterUrl(STAGE_ROUTES[stg] || STAGE_ROUTES.rail, mid);
            resetMatterState({
              matter_id: mid,
              nickname: nick,
              intake_summary: m.intake_summary || '',
              entity: ent,
              isolated: Boolean(m.isolated),
              selectedStage: stg,
              frozenRelease: Boolean(m.frozenRelease),
              archived: Boolean(m.archived),
              gates: m.gates || {},
              lastRoute: targetRoute
            });
            navigateTo(targetRoute, 'Opened ' + (nick || mid), mid);
          }
        }
      };
    });
  }

  function matchesQuery(item, q) {
    if (!q) return true;
    const hay = (item.title + ' ' + item.sub + ' ' + (item.keywords || '')).toLowerCase();
    return q.split(/\s+/).every(function (tok) {
      return !tok || hay.indexOf(tok) !== -1;
    });
  }

  function updateSelectionVisuals() {
    const rows = list.querySelectorAll('.fd-cmdk-item');
    rows.forEach(function (row, idx) {
      const selected = idx === cmdkState.selectedIndex;
      row.classList.toggle('is-selected', selected);
      row.setAttribute('aria-selected', String(selected));
    });
    const activeRow = rows[cmdkState.selectedIndex];
    if (activeRow && activeRow.id) {
      input.setAttribute('aria-activedescendant', activeRow.id);
    } else if (input.removeAttribute) {
      input.removeAttribute('aria-activedescendant');
    }
    if (activeRow && typeof activeRow.scrollIntoView === 'function') {
      activeRow.scrollIntoView({ block: 'nearest' });
    }
  }

  function renderPalette() {
    const q = (cmdkState.query || '').trim().toLowerCase();
    const groups = [
      { label: 'Quick Actions', items: quickActions().filter(function (it) { return matchesQuery(it, q); }) },
      { label: 'Stages & Routes', items: stageItems().filter(function (it) { return matchesQuery(it, q); }) },
      { label: 'Matters', items: matterItems().filter(function (it) { return matchesQuery(it, q); }) }
    ];

    list.textContent = '';
    cmdkState.visibleItems = [];

    let flatIdx = 0;
    groups.forEach(function (group, groupIdx) {
      if (!group.items.length) return;
      const groupEl = document.createElement('div');
      groupEl.setAttribute('role', 'group');
      const headingId = 'fd-cmdk-group-' + groupIdx;
      groupEl.setAttribute('aria-labelledby', headingId);

      const heading = document.createElement('div');
      heading.id = headingId;
      heading.className = 'fd-cmdk-group-label';
      heading.setAttribute('role', 'presentation');
      heading.textContent = group.label;
      groupEl.appendChild(heading);

      group.items.forEach(function (item) {
        const myIdx = flatIdx++;
        cmdkState.visibleItems.push(item);

        const btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'fd-cmdk-option-' + myIdx;
        btn.className = 'fd-cmdk-item';
        btn.setAttribute('role', 'option');
        btn.dataset.cmdkId = item.id;
        btn.dataset.cmdkKind = item.kind;
        if (item.routeKey) btn.dataset.routeKey = item.routeKey;
        if (item.matter && item.matter.matter_id) btn.dataset.matterId = item.matter.matter_id;

        const mainWrap = document.createElement('div');
        mainWrap.className = 'fd-cmdk-item-main';

        const textWrap = document.createElement('div');
        textWrap.className = 'min-w-0 flex flex-col';

        const titleEl = document.createElement('span');
        titleEl.className = 'fd-cmdk-item-title';
        titleEl.textContent = item.title;

        const subEl = document.createElement('span');
        subEl.className = 'fd-cmdk-item-sub';
        subEl.textContent = item.sub;

        textWrap.appendChild(titleEl);
        textWrap.appendChild(subEl);
        mainWrap.appendChild(textWrap);

        const badgeEl = document.createElement('span');
        badgeEl.className = 'fd-cmdk-item-badge';
        badgeEl.textContent = item.badge;

        btn.appendChild(mainWrap);
        btn.appendChild(badgeEl);

        btn.addEventListener('mouseenter', function () {
          cmdkState.selectedIndex = myIdx;
          updateSelectionVisuals();
        });
        btn.addEventListener('click', function () {
          executeItem(myIdx);
        });
        groupEl.appendChild(btn);
      });
      list.appendChild(groupEl);
    });

    if (!cmdkState.visibleItems.length) {
      const empty = document.createElement('div');
      empty.className = 'fd-cmdk-empty';
      empty.setAttribute('role', 'option');
      empty.setAttribute('aria-disabled', 'true');
      empty.textContent = 'No matching matters, stages, or actions.';
      list.appendChild(empty);
      cmdkState.selectedIndex = -1;
      if (input.removeAttribute) input.removeAttribute('aria-activedescendant');
    } else {
      if (cmdkState.selectedIndex < 0 || cmdkState.selectedIndex >= cmdkState.visibleItems.length) {
        cmdkState.selectedIndex = 0;
      }
      updateSelectionVisuals();
    }

    if (cmdkState.mattersOffline) {
      notice.textContent = 'Offline: /api/matters unreachable · stage navigation and quick actions remain available.';
      notice.hidden = false;
    } else {
      notice.hidden = true;
    }
  }

  function executeItem(index) {
    const item = cmdkState.visibleItems[index];
    if (!item) return;
    closeCommandPalette(false);
    item.run();
  }

  function fetchPaletteMatters() {
    const seq = ++cmdkState.fetchSeq;
    cmdkState.mattersOffline = false;
    apiFetch('/api/matters?limit=50')
      .then(function (res) { return res && res.ok ? res.data : null; })
      .then(function (data) {
        if (seq !== cmdkState.fetchSeq) return;
        if (!data || !Array.isArray(data.matters)) {
          cmdkState.mattersOffline = true;
          cmdkState.matters = [];
        } else {
          cmdkState.matters = data.matters;
          cmdkState.mattersLoaded = true;
          cmdkState.mattersOffline = false;
        }
        if (cmdkState.open) renderPalette();
      })
      .catch(function () {
        if (seq !== cmdkState.fetchSeq) return;
        cmdkState.mattersOffline = true;
        cmdkState.matters = [];
        if (cmdkState.open) renderPalette();
      });
  }

  const cmdkDialog = createAccessibleDialog(modal, {
    initialFocus: input,
    onClose: function () {
      cmdkState.open = false;
      backdrop.hidden = true;
      input.setAttribute('aria-expanded', 'false');
      if (input.removeAttribute) input.removeAttribute('aria-activedescendant');
    }
  });

  function openCommandPalette(triggerEl) {
    cmdkState.open = true;
    cmdkState.query = '';
    cmdkState.selectedIndex = 0;
    input.value = '';
    input.setAttribute('aria-expanded', 'true');
    backdrop.hidden = false;
    renderPalette();
    fetchPaletteMatters();
    cmdkDialog.open(triggerEl || document.activeElement);
  }

  function closeCommandPalette(restoreFocus) {
    if (!cmdkState.open && backdrop.hidden && modal.hidden) return;
    cmdkDialog.close({ restoreFocus: restoreFocus !== false });
  }

  function toggleCommandPalette(triggerEl) {
    if (cmdkState.open && !backdrop.hidden) {
      closeCommandPalette(true);
    } else {
      openCommandPalette(triggerEl);
    }
  }

  input.addEventListener('input', function () {
    cmdkState.query = input.value;
    cmdkState.selectedIndex = 0;
    renderPalette();
  });

  backdrop.addEventListener('click', function (e) {
    if (e.target === backdrop) {
      closeCommandPalette(true);
    }
  });

  document.addEventListener('keydown', function (e) {
    if (!cmdkState.open || backdrop.hidden) return;
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (cmdkState.visibleItems.length) {
        cmdkState.selectedIndex = Math.min(cmdkState.selectedIndex + 1, cmdkState.visibleItems.length - 1);
        updateSelectionVisuals();
      }
      return;
    }
    if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (cmdkState.visibleItems.length) {
        cmdkState.selectedIndex = Math.max(cmdkState.selectedIndex - 1, 0);
        updateSelectionVisuals();
      }
      return;
    }
    if (e.key === 'Enter') {
      if (cmdkState.selectedIndex >= 0 && cmdkState.visibleItems[cmdkState.selectedIndex]) {
        e.preventDefault();
        executeItem(cmdkState.selectedIndex);
      }
    }
  });

  window.openCommandPalette = openCommandPalette;
  window.closeCommandPalette = closeCommandPalette;
  window.toggleCommandPalette = toggleCommandPalette;
}

function wireKeyboardShortcuts() {
  document.addEventListener('keydown', function (e) {
    const k = (e.key || '').toLowerCase();
    if ((e.metaKey || e.ctrlKey) && !e.altKey && k === 'k') {
      e.preventDefault();
      if (typeof window.toggleCommandPalette === 'function') {
        window.toggleCommandPalette();
      }
      return;
    }
    if (typeof isMainFlightDeckPath === 'function' && isMainFlightDeckPath()) return;
    if (isEditableTarget(e.target)) return;
    if (!e.altKey || e.ctrlKey || e.metaKey) return;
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
  const onLaunchpad = typeof isMainFlightDeckPath === 'function' && isMainFlightDeckPath();
  if (!onLaunchpad) {
    mountPipelineStepper();
    wireMatterSwitcher();
    wireHeaderShell();
    wireMainFlightDeck();
    wireStageFooters();
  }
  wireCommandPalette();
  initAccessibleTablists();
  wireKeyboardShortcuts();
  if (typeof replayPendingToast === 'function') {
    replayPendingToast();
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}
