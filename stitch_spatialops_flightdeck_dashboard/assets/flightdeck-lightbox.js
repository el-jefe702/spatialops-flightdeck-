/* SpatialOps, LLC FlightDeck — Shared Slide-Over Deliverable Lightbox & Print Pack Gallery */
(function () {
  'use strict';

  const IMAGE_EXTS = { '.png': true, '.jpg': true, '.jpeg': true, '.webp': true, '.svg': true };
  const TEXT_EXTS = {
    '.json': true,
    '.md': true,
    '.csv': true,
    '.txt': true,
    '.scad': true,
    '.typ': true,
    '.yaml': true,
    '.yml': true
  };
  const BLOCKED_DB_RE = /(?:^flightdeck\.db(?:-wal|-shm|-journal)?$|\.sqlite(?:3)?(?:-wal|-shm|-journal)?$|\.db-(?:wal|shm|journal)$)/i;

  const DYNAMIC_TEMPLATES = [
    {
      key: 'whitelabel_brand_kit',
      category: 'dynamic',
      endpoint: '/api/templates/compile',
      title: 'White-Label Brand Kit Dossier',
      description: 'Tenant brand tokens, palette swatches, typography, and white-label identity sheet.'
    },
    {
      key: 'field_runsheet',
      category: 'dynamic',
      endpoint: '/api/templates/compile',
      title: 'Field Dispatch & Cutover Runsheet',
      description: 'Technician field dispatch schedule, cutover checklist, and site escalation matrix.'
    },
    {
      key: 'qa_audit_certificate',
      category: 'dynamic',
      endpoint: '/api/templates/compile',
      title: 'Stage 05 QA & Determinism Certificate',
      description: 'Canonical QA verification, isolation compliance, and SHA-256 determinism record.'
    },
    {
      key: 'letterhead',
      category: 'dynamic',
      endpoint: '/api/templates/letterhead/compile',
      title: 'Business Letterhead PDF',
      description: 'Branded official correspondence letterhead with isolated tenant header, metadata, and signature block.'
    }
  ];

  const LIFECYCLE_TEMPLATES = [
    {
      key: 'discovery_brief',
      category: 'lifecycle',
      endpoint: '/api/stage01/discovery_brief',
      title: 'Stage 01 · Discovery Brief PDF',
      description: 'Branded scope summary, intake requirements, and discovery milestones for the active matter.'
    },
    {
      key: 'quote_sow',
      category: 'lifecycle',
      endpoint: '/api/stage03m1/quote_sow',
      title: 'Stage 03-M1 · Quote & SOW PDF',
      description: 'Commercial proposal, tiered pricing breakdown, and statement of work for client signoff.'
    },
    {
      key: 'handoff_signoff',
      category: 'lifecycle',
      endpoint: '/api/stage04/handoff_signoff',
      title: 'Stage 04 · Handoff Signoff PDF',
      description: 'Final deliverable catalog acceptance certificate and client handoff signoff.'
    }
  ];

  const lbState = {
    mounted: false,
    isOpen: false,
    activeTab: 'files',
    matterId: '',
    files: [],
    activeIndex: 0,
    bundleMode: false,
    triggerEl: null,
    textCache: {},
    printPackCatalog: null,
    printPackLoadError: false,
    printPackLoading: false,
    selectedTemplate: null,
    compiledPreview: null,
    compiling: false,
    previewSeq: 0,
    urlSeq: 0
  };

  function _withTenantUrl(url) {
    if (typeof withTenantUrl === 'function') return withTenantUrl(url);
    return String(url || '');
  }

  function _loadState() {
    if (typeof loadState === 'function') {
      try {
        return loadState() || {};
      } catch (err) {
        console.warn('[flightdeck-lightbox] loadState failed:', err);
      }
    }
    return {};
  }

  function _activeMatterId() {
    if (typeof activeMatterId === 'function') {
      try {
        return String(activeMatterId() || '');
      } catch (err) {
        console.warn('[flightdeck-lightbox] activeMatterId failed:', err);
      }
    }
    const s = _loadState();
    return String(s.matter_id || '');
  }

  function _toast(msg, tone) {
    if (typeof showToast === 'function') {
      showToast(msg, tone);
    }
  }

  function _isTenantWhiteLabelMode() {
    try {
      if (typeof document !== 'undefined' && document.documentElement && document.documentElement.dataset) {
        const ds = document.documentElement.dataset;
        if (ds.whiteLabelTenant) return true;
        if (String(ds.tenantSlug || '').trim()) return true;
      }
      if (typeof window !== 'undefined') {
        const host = (window.location && window.location.hostname ? String(window.location.hostname) : '').trim().toLowerCase();
        if (host.endsWith('.fieldit.app')) return true;
        if (window.__FLIGHTDECK_TENANT_BRAND__) {
          const tb = window.__FLIGHTDECK_TENANT_BRAND__;
          if (tb.white_label_mode || tb.configured) return true;
        }
      }
    } catch (err) {
      console.warn('[flightdeck-lightbox] tenant mode check failed:', err);
    }
    return false;
  }

  function _normalizeBrand(entity) {
    if (typeof normalizeBrandOption === 'function') return normalizeBrandOption(entity);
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

  function _brandBadgeInfo(entity, whiteLabel) {
    if (typeof formatBrandBadge === 'function') return formatBrandBadge(entity, whiteLabel);
    const opt = _normalizeBrand(entity);
    if (whiteLabel || opt === 'FieldIT-WhiteLabel') {
      return { label: 'IT Field Services (White-Label)', isWhiteLabel: true };
    }
    if (opt === 'SLCreations') return { label: 'SLCreations, LLC', isWhiteLabel: false };
    if (opt === 'Defiant Fungi') return { label: 'Defiant Fungi (DBA)', isWhiteLabel: false };
    return { label: 'SpatialOps, LLC', isWhiteLabel: false };
  }

  function _extOf(name) {
    const clean = String(name || '').trim().toLowerCase();
    const idx = clean.lastIndexOf('.');
    return idx >= 0 ? clean.slice(idx) : '';
  }

  function _buildFileUrl(mid, name, extraParams) {
    const base = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name);
    const suffix = extraParams ? '&' + extraParams : '';
    return _withTenantUrl(base + suffix);
  }

  function _cacheBustUrl(url) {
    const base = String(url || '');
    if (!base) return '';
    lbState.urlSeq += 1;
    const sep = base.indexOf('?') === -1 ? '?' : '&';
    return base + sep + '_t=' + Date.now() + '_' + lbState.urlSeq;
  }

  function _filterBundleFiles(files) {
    return (Array.isArray(files) ? files : []).filter(function (f) {
      const n = String((f && f.name) || '').trim();
      return Boolean(n) && !BLOCKED_DB_RE.test(n);
    });
  }

  function _getEls() {
    return {
      backdrop: document.getElementById('fd-lightbox-backdrop'),
      drawer: document.getElementById('fd-lightbox-drawer'),
      tabFiles: document.getElementById('fd-lightbox-tab-files'),
      tabPrintPack: document.getElementById('fd-lightbox-tab-printpack'),
      closeBtn: document.getElementById('fd-lightbox-close-btn'),
      filenameEl: document.getElementById('fd-lightbox-filename'),
      matterBadgeEl: document.getElementById('fd-lightbox-matter-badge'),
      entityBadgeEl: document.getElementById('fd-lightbox-entity-badge'),
      classBadgeEl: document.getElementById('fd-lightbox-class-badge'),
      sizeEl: document.getElementById('fd-lightbox-size'),
      openTabLink: document.getElementById('fd-lightbox-open-tab'),
      downloadLink: document.getElementById('fd-lightbox-download'),
      panelFiles: document.getElementById('fd-lightbox-panel-files'),
      panelPrintPack: document.getElementById('fd-lightbox-panel-printpack'),
      bundleBanner: document.getElementById('fd-lightbox-bundle-banner'),
      fileStrip: document.getElementById('fd-lightbox-file-strip'),
      viewerToolbar: document.getElementById('fd-lightbox-viewer-toolbar'),
      viewerStage: document.getElementById('fd-lightbox-viewer-stage'),
      prevBtn: document.getElementById('fd-lightbox-prev-btn'),
      nextBtn: document.getElementById('fd-lightbox-next-btn'),
      counterEl: document.getElementById('fd-lightbox-counter'),
      footerCtaBtn: document.getElementById('fd-lightbox-footer-cta'),
      ppTemplateList: document.getElementById('fd-lb-pp-templates'),
      ppBrandSelect: document.getElementById('fd-lb-pp-brand'),
      ppWhiteLabel: document.getElementById('fd-lb-pp-whitelabel'),
      ppOutputMode: document.getElementById('fd-lb-pp-mode'),
      ppPageSize: document.getElementById('fd-lb-pp-size'),
      ppCardModeWrap: document.getElementById('fd-lb-pp-cardmode-wrap'),
      ppCardMode: document.getElementById('fd-lb-pp-cardmode'),
      ppPrintOptsWrap: document.getElementById('fd-lb-pp-print-opts'),
      ppContentFieldset: document.getElementById('fd-lb-pp-content-fields'),
      ppTitleInput: document.getElementById('fd-lb-pp-title'),
      ppSubtitleInput: document.getElementById('fd-lb-pp-subtitle'),
      ppCardContactsWrap: document.getElementById('fd-lb-pp-card-contacts'),
      ppPersonNameInput: document.getElementById('fd-lb-pp-person-name'),
      ppPersonTitleInput: document.getElementById('fd-lb-pp-person-title'),
      ppEmailInput: document.getElementById('fd-lb-pp-email'),
      ppPhoneInput: document.getElementById('fd-lb-pp-phone'),
      lhFieldset: document.getElementById('fd-lb-lh-fields'),
      lhRecipientNameInput: document.getElementById('fd-lb-lh-recipient-name'),
      lhRecipientOrgInput: document.getElementById('fd-lb-lh-recipient-org'),
      lhSubjectInput: document.getElementById('fd-lb-lh-subject'),
      lhBodyInput: document.getElementById('fd-lb-lh-body'),
      ppJsonDetails: document.getElementById('fd-lb-pp-json-details'),
      ppJsonOverrideInput: document.getElementById('fd-lb-pp-json-override'),
      ppCompileBtn: document.getElementById('fd-lb-pp-compile-btn'),
      ppRetryBtn: document.getElementById('fd-lb-pp-retry-btn'),
      ppStatusEl: document.getElementById('fd-lb-pp-status'),
      ppPreviewWrap: document.getElementById('fd-lb-pp-preview-wrap')
    };
  }

  function _resetContentInputs() {
    const els = _getEls();
    [
      els.ppTitleInput,
      els.ppSubtitleInput,
      els.ppPersonNameInput,
      els.ppPersonTitleInput,
      els.ppEmailInput,
      els.ppPhoneInput,
      els.lhRecipientNameInput,
      els.lhRecipientOrgInput,
      els.lhSubjectInput,
      els.lhBodyInput,
      els.ppJsonOverrideInput
    ].forEach(function (inputEl) {
      if (inputEl) inputEl.value = '';
    });
    if (els.ppJsonDetails) {
      els.ppJsonDetails.open = false;
    }
  }

  function _parseJsonOverride(rawText) {
    const trimmed = String(rawText || '').trim();
    if (!trimmed) return { ok: true, value: null };
    try {
      const parsed = JSON.parse(trimmed);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        return { ok: false, error: 'JSON payload override must be a JSON object.' };
      }
      return { ok: true, value: parsed };
    } catch (err) {
      console.warn('[flightdeck-lightbox] invalid JSON payload override:', err);
      return {
        ok: false,
        error: 'Invalid JSON in payload override: ' + ((err && err.message) || 'parse error')
      };
    }
  }

  function _isEditableFocused(target) {
    if (!target || !target.tagName) return false;
    const tag = String(target.tagName).toUpperCase();
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || Boolean(target.isContentEditable);
  }

  function _updateHeaderMetadata(overrideMeta) {
    const els = _getEls();
    if (!els.drawer) return;
    const state = _loadState();
    const mid = lbState.matterId || _activeMatterId() || String(state.matter_id || 'MAT-UNKNOWN');
    const isIsolated = state.isolated !== false;

    const meta = overrideMeta || {};
    const activeFile = lbState.files[lbState.activeIndex] || null;
    const hasName = Object.prototype.hasOwnProperty.call(meta, 'name');
    const hasBytes = Object.prototype.hasOwnProperty.call(meta, 'bytes');
    const hasInlineUrl = Object.prototype.hasOwnProperty.call(meta, 'inlineUrl');
    const hasDownloadUrl = Object.prototype.hasOwnProperty.call(meta, 'downloadUrl');
    const displayName = hasName ? String(meta.name || '') : (activeFile ? String(activeFile.name || '') : 'No file selected');
    const byteCount = hasBytes ? meta.bytes : (activeFile ? activeFile.bytes : null);

    if (els.filenameEl) {
      els.filenameEl.textContent = displayName;
      els.filenameEl.title = displayName;
    }
    if (els.matterBadgeEl) {
      els.matterBadgeEl.textContent = mid;
    }

    const brandInfo = _brandBadgeInfo(
      meta.brand || state.entity || 'SpatialOps',
      meta.whiteLabel != null ? meta.whiteLabel : (_isTenantWhiteLabelMode() || _normalizeBrand(state.entity) === 'FieldIT-WhiteLabel')
    );
    if (els.entityBadgeEl) {
      els.entityBadgeEl.textContent = brandInfo.label;
      els.entityBadgeEl.className = brandInfo.isWhiteLabel
        ? 'fd-lightbox-badge fd-lightbox-badge-wl'
        : 'fd-lightbox-badge fd-lightbox-badge-entity';
    }

    if (els.classBadgeEl) {
      els.classBadgeEl.textContent = isIsolated ? '[CLIENT-ISOLATED]' : 'INTERNAL';
      els.classBadgeEl.className = isIsolated
        ? 'fd-lightbox-badge fd-lightbox-badge-isolated'
        : 'fd-lightbox-badge fd-lightbox-badge-internal';
    }

    if (els.sizeEl) {
      els.sizeEl.textContent = byteCount != null ? fmtBytes(byteCount) : '';
      els.sizeEl.hidden = byteCount == null;
    }

    const inlineUrl = hasInlineUrl ? String(meta.inlineUrl || '') : (activeFile ? _buildFileUrl(mid, activeFile.name) : '');
    const dlUrl = hasDownloadUrl ? String(meta.downloadUrl || '') : (activeFile ? _buildFileUrl(mid, activeFile.name, 'download=1') : '');
    const linkFileName = String((meta && meta.name) || (activeFile && activeFile.name) || '');

    if (els.openTabLink) {
      if (inlineUrl) {
        if (typeof bindAuthenticatedFileLink === 'function') {
          bindAuthenticatedFileLink(els.openTabLink, { mode: 'tab', url: inlineUrl, filename: linkFileName });
        } else {
          els.openTabLink.href = inlineUrl;
        }
        els.openTabLink.hidden = false;
      } else {
        if (typeof bindAuthenticatedFileLink === 'function') {
          bindAuthenticatedFileLink(els.openTabLink, { mode: 'tab', url: '', filename: '' });
        } else {
          els.openTabLink.href = '#';
        }
        els.openTabLink.hidden = true;
      }
    }
    if (els.downloadLink) {
      if (dlUrl) {
        if (typeof bindAuthenticatedFileLink === 'function') {
          bindAuthenticatedFileLink(els.downloadLink, { mode: 'download', url: dlUrl, filename: linkFileName });
        } else {
          els.downloadLink.href = dlUrl;
        }
        els.downloadLink.hidden = false;
      } else {
        if (typeof bindAuthenticatedFileLink === 'function') {
          bindAuthenticatedFileLink(els.downloadLink, { mode: 'download', url: '', filename: '' });
        } else {
          els.downloadLink.href = '#';
        }
        els.downloadLink.hidden = true;
      }
    }
  }

  function _renderFileStrip() {
    const els = _getEls();
    if (!els.fileStrip) return;
    els.fileStrip.textContent = '';

    if (els.bundleBanner) {
      if (lbState.bundleMode) {
        els.bundleBanner.hidden = false;
        const zipUrl = _withTenantUrl('/api/stage05/bundle?matter_id=' + encodeURIComponent(lbState.matterId || _activeMatterId()));
        els.bundleBanner.innerHTML =
          '<span class="fd-lightbox-bundle-label">STAGE 05 RELEASE BUNDLE · ' +
          lbState.files.length + ' DELIVERABLE' + (lbState.files.length === 1 ? '' : 'S') +
          '</span>' +
          '<a class="fd-lightbox-action-btn fd-lightbox-action-primary" href="' + escapeHtml(zipUrl) + '">Download Release .zip</a>';
        const lbZipLink = els.bundleBanner.querySelector ? els.bundleBanner.querySelector('a') : null;
        if (lbZipLink) {
          if (typeof bindBundleDownloadButton === 'function') {
            bindBundleDownloadButton(lbZipLink);
          } else if (typeof lbZipLink.addEventListener === 'function') {
            lbZipLink.addEventListener('click', function (e) {
              if (e && e.preventDefault) e.preventDefault();
              if (typeof downloadAuthenticatedBundle === 'function') {
                downloadAuthenticatedBundle(zipUrl);
              }
            });
          }
        }
      } else {
        els.bundleBanner.hidden = true;
        els.bundleBanner.textContent = '';
      }
    }

    if (!lbState.files.length) {
      els.fileStrip.hidden = true;
      return;
    }
    els.fileStrip.hidden = false;
    lbState.files.forEach(function (fileObj, idx) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'fd-lightbox-file-pill' + (idx === lbState.activeIndex ? ' is-active' : '');
      btn.dataset.fileIndex = String(idx);
      btn.textContent = String(fileObj.name || '');
      btn.title = String(fileObj.name || '') + ' (' + fmtBytes(fileObj.bytes) + ')';
      btn.setAttribute('aria-current', idx === lbState.activeIndex ? 'true' : 'false');
      btn.addEventListener('click', function () {
        lbState.activeIndex = idx;
        _renderActiveFile();
      });
      els.fileStrip.appendChild(btn);
    });
  }

  function _renderFooterControls() {
    const els = _getEls();
    const count = lbState.files.length;
    const isFilesTab = lbState.activeTab === 'files';

    if (els.prevBtn) {
      els.prevBtn.hidden = !isFilesTab;
      els.prevBtn.disabled = !isFilesTab || count <= 1 || lbState.activeIndex <= 0;
    }
    if (els.nextBtn) {
      els.nextBtn.hidden = !isFilesTab;
      els.nextBtn.disabled = !isFilesTab || count <= 1 || lbState.activeIndex >= count - 1;
    }
    if (els.counterEl) {
      els.counterEl.hidden = !isFilesTab;
      els.counterEl.textContent = count > 0
        ? ('File ' + (lbState.activeIndex + 1) + ' of ' + count)
        : '0 files';
    }
    if (els.footerCtaBtn) {
      els.footerCtaBtn.textContent = isFilesTab ? 'Open Print Pack Gallery' : 'Back to Matter Files';
    }
  }

  function _renderActiveFile() {
    const els = _getEls();
    if (!els.viewerStage) return;
    _renderFileStrip();
    _renderFooterControls();

    if (typeof revokeAuthenticatedPreviewUrl === 'function') {
      revokeAuthenticatedPreviewUrl(els.viewerStage);
    }

    const fileObj = lbState.files[lbState.activeIndex] || null;
    if (!fileObj) {
      _updateHeaderMetadata({ name: 'No deliverables available', bytes: null, inlineUrl: '', downloadUrl: '' });
      if (els.viewerToolbar) {
        els.viewerToolbar.hidden = true;
        els.viewerToolbar.textContent = '';
      }
      els.viewerStage.textContent = '';
      const empty = document.createElement('div');
      empty.className = 'fd-lightbox-empty';
      empty.textContent = 'No deliverables found for ' + (lbState.matterId || _activeMatterId()) + '. Generate files in Stage 02 or compile a template in Print Pack Gallery.';
      els.viewerStage.appendChild(empty);
      return;
    }

    const mid = lbState.matterId || _activeMatterId();
    const name = String(fileObj.name || '');
    const ext = _extOf(name);
    const inlineUrl = _buildFileUrl(mid, name);
    const downloadUrl = _buildFileUrl(mid, name, 'download=1');

    _updateHeaderMetadata({
      name: name,
      bytes: fileObj.bytes,
      inlineUrl: inlineUrl,
      downloadUrl: downloadUrl
    });

    if (els.viewerToolbar) {
      els.viewerToolbar.hidden = false;
      els.viewerToolbar.innerHTML =
        '<span>' + escapeHtml(String(fileObj.scope || 'deliverable').toUpperCase()) + ' · ' + escapeHtml(ext ? ext.slice(1).toUpperCase() : 'FILE') + '</span>' +
        '<span>' + escapeHtml(fmtBytes(fileObj.bytes)) + ' · Inline Preview</span>';
    }

    els.viewerStage.textContent = '';

    if (ext === '.pdf') {
      const iframe = document.createElement('iframe');
      iframe.className = 'fd-lightbox-pdf-frame';
      iframe.title = 'PDF preview: ' + name;
      els.viewerStage.appendChild(iframe);
      if (typeof loadAuthenticatedPreview === 'function') {
        loadAuthenticatedPreview(iframe, inlineUrl, {
          trackKey: els.viewerStage,
          fallbackContainer: els.viewerStage,
          fallbackMessage: 'Unable to load PDF preview for ' + name
        });
      }
      return;
    }

    if (IMAGE_EXTS[ext]) {
      const wrap = document.createElement('div');
      wrap.className = 'fd-lightbox-image-wrap';
      const img = document.createElement('img');
      img.className = 'fd-lightbox-image';
      img.alt = name;
      wrap.appendChild(img);
      els.viewerStage.appendChild(wrap);
      if (typeof loadAuthenticatedPreview === 'function') {
        loadAuthenticatedPreview(img, inlineUrl, {
          trackKey: els.viewerStage,
          fallbackContainer: els.viewerStage,
          fallbackMessage: 'Unable to load image preview for ' + name
        });
      }
      return;
    }

    if (TEXT_EXTS[ext]) {
      const cacheKey = mid + '::' + name;
      const pre = document.createElement('pre');
      pre.className = 'fd-lightbox-code-view';
      pre.setAttribute('tabindex', '0');

      if (Object.prototype.hasOwnProperty.call(lbState.textCache, cacheKey)) {
        pre.textContent = lbState.textCache[cacheKey];
        els.viewerStage.appendChild(pre);
        return;
      }

      pre.textContent = 'Loading ' + name + '…';
      els.viewerStage.appendChild(pre);

      const reqId = ++lbState.previewSeq;
      const rawUrl = '/api/stage02/file?matter_id=' + encodeURIComponent(mid) + '&name=' + encodeURIComponent(name) + '&raw=1';
      const fetchPromise = typeof apiFetch === 'function'
        ? apiFetch(rawUrl)
        : Promise.resolve({ ok: false, status: 0, data: null, errorMessage: 'Authenticated API helper unavailable' });
      fetchPromise
        .then(function (res) {
          if (reqId !== lbState.previewSeq || lbState.matterId !== mid) return;
          if (!res || !res.ok || !res.data) {
            const msg = (res && res.errorMessage) || ('HTTP ' + ((res && res.status) || 'error'));
            pre.textContent = 'Unable to load text preview for ' + name + ' (' + msg + '). Use Download to inspect locally.';
            _toast('Unable to load text preview for ' + name + ': ' + msg, 'error');
            return;
          }
          let content = String((res.data && res.data.content) || '');
          if (ext === '.json') {
            try {
              content = JSON.stringify(JSON.parse(content), null, 2);
            } catch (err) {
              console.warn('[flightdeck-lightbox] JSON pretty-print fallback:', err);
            }
          }
          lbState.textCache[cacheKey] = content;
          pre.textContent = content;
        })
        .catch(function (err) {
          console.warn('[flightdeck-lightbox] text preview fetch failed:', err);
          if (reqId !== lbState.previewSeq) return;
          pre.textContent = 'Unable to load text preview for ' + name + '. Use Download to inspect locally.';
        });
      return;
    }

    const fallback = document.createElement('div');
    fallback.className = 'fd-lightbox-empty';
    fallback.innerHTML =
      '<div class="fd-lightbox-fallback-title">Binary deliverable (' + escapeHtml(ext || 'asset') + ')</div>' +
      '<p class="fd-lightbox-fallback-copy">' + escapeHtml(name) + ' (' + escapeHtml(fmtBytes(fileObj.bytes)) + ') cannot be rendered inline in the browser.</p>' +
      '<a class="fd-lightbox-action-btn fd-lightbox-action-primary" href="' + escapeHtml(downloadUrl) + '">Download File</a>';
    const fallbackLink = fallback.querySelector ? fallback.querySelector('a') : null;
    if (fallbackLink && typeof bindAuthenticatedFileLink === 'function') {
      bindAuthenticatedFileLink(fallbackLink, { mode: 'download', url: downloadUrl, filename: name });
    }
    els.viewerStage.appendChild(fallback);
  }

  function _syncPrintPackBrandControls() {
    const els = _getEls();
    if (!els.ppBrandSelect) return;
    const state = _loadState();
    const tenantWl = _isTenantWhiteLabelMode();
    const defaultBrand = tenantWl ? 'FieldIT-WhiteLabel' : _normalizeBrand(state.entity || 'SpatialOps');

    const options = tenantWl
      ? [['FieldIT-WhiteLabel', 'IT Field Services (White-Label)']]
      : [
          ['SpatialOps', 'SpatialOps, LLC'],
          ['SLCreations', 'SLCreations, LLC'],
          ['Defiant Fungi', 'Defiant Fungi (DBA)'],
          ['FieldIT', 'FieldIT'],
          ['FieldIT-WhiteLabel', 'IT Field Services (White-Label)']
        ];

    els.ppBrandSelect.textContent = '';
    options.forEach(function (pair) {
      const opt = document.createElement('option');
      opt.value = pair[0];
      opt.textContent = pair[1];
      els.ppBrandSelect.appendChild(opt);
    });
    els.ppBrandSelect.value = defaultBrand;

    if (els.ppWhiteLabel) {
      els.ppWhiteLabel.checked = tenantWl || defaultBrand === 'FieldIT-WhiteLabel';
      els.ppWhiteLabel.disabled = tenantWl;
    }
  }

  function _getSelectedBrandConfig() {
    const els = _getEls();
    const tenantWl = _isTenantWhiteLabelMode();
    const state = _loadState();
    if (tenantWl) {
      return { brand_override: 'FieldIT-WhiteLabel', white_label: true };
    }
    const rawBrand = els.ppBrandSelect ? els.ppBrandSelect.value : _normalizeBrand(state.entity);
    const wlChecked = Boolean(els.ppWhiteLabel && els.ppWhiteLabel.checked);
    const whiteLabel = wlChecked || rawBrand === 'FieldIT-WhiteLabel';
    return {
      brand_override: rawBrand || 'SpatialOps',
      white_label: whiteLabel
    };
  }

  function _allGalleryTemplates() {
    const ppItems = Array.isArray(lbState.printPackCatalog)
      ? lbState.printPackCatalog.map(function (tpl) {
          return {
            key: String(tpl.key || ''),
            category: 'print_pack',
            endpoint: '/api/print-pack/compile',
            title: String(tpl.title || tpl.key || 'Print Pack'),
            description: String(tpl.description || ''),
            supported_card_modes: tpl.supported_card_modes || null
          };
        })
      : [];
    return ppItems.concat(LIFECYCLE_TEMPLATES).concat(DYNAMIC_TEMPLATES);
  }

  function _selectGalleryTemplate(tpl) {
    const prevTpl = lbState.selectedTemplate;
    const templateChanged = Boolean(
      prevTpl && (prevTpl.key !== tpl.key || prevTpl.category !== tpl.category)
    );
    lbState.selectedTemplate = tpl;
    const els = _getEls();
    if (els.ppTemplateList) {
      els.ppTemplateList.querySelectorAll('.fd-lightbox-tpl-card').forEach(function (btn) {
        const active = btn.dataset.tplKey === tpl.key && btn.dataset.tplCategory === tpl.category;
        btn.classList.toggle('is-active', active);
        btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      });
    }
    const isPrintPack = tpl.category === 'print_pack';
    const isCards = isPrintPack && tpl.key === 'cards';
    const isLetterhead = tpl.category === 'dynamic' && tpl.key === 'letterhead';
    if (els.ppPrintOptsWrap) els.ppPrintOptsWrap.hidden = !isPrintPack;
    if (els.ppCardModeWrap) els.ppCardModeWrap.hidden = !isCards;
    if (els.ppContentFieldset) els.ppContentFieldset.hidden = !isPrintPack;
    if (els.ppCardContactsWrap) els.ppCardContactsWrap.hidden = !isCards;
    if (els.lhFieldset) els.lhFieldset.hidden = !isLetterhead;
    if (els.ppJsonDetails) els.ppJsonDetails.hidden = !(isPrintPack || isLetterhead);
    if (els.ppCompileBtn) {
      els.ppCompileBtn.disabled = false;
      els.ppCompileBtn.textContent = 'Compile & Preview ' + tpl.title;
    }
    if (templateChanged && lbState.compiledPreview) {
      _invalidateCompiledPreview();
    } else if (!lbState.compiledPreview) {
      const brandSel = _getSelectedBrandConfig();
      _updateHeaderMetadata({
        name: tpl.title,
        bytes: null,
        brand: brandSel.brand_override,
        whiteLabel: brandSel.white_label,
        inlineUrl: '',
        downloadUrl: ''
      });
      const recompileBtn = document.getElementById('fd-lb-pp-recompile-btn');
      if (recompileBtn) {
        recompileBtn.textContent = 'Compile & Preview ' + tpl.title;
      }
    }
  }

  function _renderPrintPackTemplateCards() {
    const els = _getEls();
    if (!els.ppTemplateList) return;
    const all = _allGalleryTemplates();
    els.ppTemplateList.textContent = '';

    all.forEach(function (tpl) {
      const card = document.createElement('button');
      card.type = 'button';
      card.className = 'fd-lightbox-tpl-card';
      card.dataset.tplKey = tpl.key;
      card.dataset.tplCategory = tpl.category;
      card.setAttribute('aria-pressed', 'false');

      const badgeLabel = tpl.category === 'print_pack'
        ? 'PRINT PACK'
        : (tpl.category === 'lifecycle' ? 'LIFECYCLE' : 'DYNAMIC');

      const head = document.createElement('div');
      head.className = 'fd-lightbox-tpl-head';
      const titleSpan = document.createElement('span');
      titleSpan.className = 'fd-lightbox-tpl-title';
      titleSpan.textContent = tpl.title;
      const tagSpan = document.createElement('span');
      tagSpan.className = 'fd-lightbox-tpl-tag';
      tagSpan.textContent = badgeLabel;
      head.appendChild(titleSpan);
      head.appendChild(tagSpan);

      const desc = document.createElement('p');
      desc.className = 'fd-lightbox-tpl-desc';
      desc.textContent = tpl.description;

      card.appendChild(head);
      card.appendChild(desc);
      card.addEventListener('click', function () {
        _selectGalleryTemplate(tpl);
      });
      els.ppTemplateList.appendChild(card);
    });

    if (all.length) {
      const keep = lbState.selectedTemplate && all.find(function (t) {
        return t.key === lbState.selectedTemplate.key && t.category === lbState.selectedTemplate.category;
      });
      _selectGalleryTemplate(keep || all[0]);
    }
  }

  function _loadPrintPackTemplates() {
    const els = _getEls();
    if (Array.isArray(lbState.printPackCatalog)) {
      lbState.printPackLoadError = false;
      if (els.ppRetryBtn) {
        els.ppRetryBtn.hidden = true;
        els.ppRetryBtn.disabled = false;
      }
      _renderPrintPackTemplateCards();
      return Promise.resolve(lbState.printPackCatalog);
    }
    if (lbState.printPackLoading) {
      return Promise.resolve(lbState.printPackCatalog);
    }
    lbState.printPackLoading = true;
    lbState.printPackLoadError = false;
    if (els.ppRetryBtn) {
      els.ppRetryBtn.hidden = true;
      els.ppRetryBtn.disabled = true;
    }
    if (els.ppStatusEl) {
      els.ppStatusEl.textContent = 'Loading print pack templates…';
    }
    const fetcher = typeof apiFetch === 'function'
      ? apiFetch('/api/print-pack/templates')
      : fetch('/api/print-pack/templates').then(function (r) {
          return r.json().then(function (d) { return { ok: r.ok, status: r.status, data: d }; });
        });

    return fetcher
      .then(function (res) {
        lbState.printPackLoading = false;
        if (res && res.ok && res.data && Array.isArray(res.data.templates)) {
          lbState.printPackCatalog = res.data.templates;
          lbState.printPackLoadError = false;
          if (els.ppRetryBtn) {
            els.ppRetryBtn.hidden = true;
            els.ppRetryBtn.disabled = false;
          }
          if (els.ppStatusEl) {
            const extraCount = LIFECYCLE_TEMPLATES.length + DYNAMIC_TEMPLATES.length;
            els.ppStatusEl.textContent = res.data.templates.length + ' print pack templates + ' + extraCount + ' lifecycle/dynamic templates ready.';
          }
        } else {
          lbState.printPackCatalog = null;
          lbState.printPackLoadError = true;
          if (els.ppRetryBtn) {
            els.ppRetryBtn.hidden = false;
            els.ppRetryBtn.disabled = false;
          }
          if (els.ppStatusEl) {
            els.ppStatusEl.textContent = 'Print pack catalog unavailable; lifecycle & dynamic templates remain ready.';
          }
        }
        _renderPrintPackTemplateCards();
        return Array.isArray(lbState.printPackCatalog) ? lbState.printPackCatalog : [];
      })
      .catch(function (err) {
        console.warn('[flightdeck-lightbox] print-pack templates load failed:', err);
        lbState.printPackLoading = false;
        lbState.printPackCatalog = null;
        lbState.printPackLoadError = true;
        if (els.ppRetryBtn) {
          els.ppRetryBtn.hidden = false;
          els.ppRetryBtn.disabled = false;
        }
        if (els.ppStatusEl) {
          els.ppStatusEl.textContent = 'Unable to load print pack catalog; lifecycle & dynamic templates remain ready.';
        }
        _renderPrintPackTemplateCards();
        return [];
      });
  }

  function _invalidateCompiledPreview() {
    const els = _getEls();
    lbState.compiledPreview = null;
    const tplTitle = lbState.selectedTemplate ? lbState.selectedTemplate.title : 'Print Pack Gallery';
    const brandSel = _getSelectedBrandConfig();
    _updateHeaderMetadata({
      name: tplTitle,
      bytes: null,
      brand: brandSel.brand_override,
      whiteLabel: brandSel.white_label,
      inlineUrl: '',
      downloadUrl: ''
    });
    if (els.ppStatusEl) {
      els.ppStatusEl.textContent = 'Configuration changed. Recompile required.';
    }
    if (els.ppPreviewWrap) {
      if (typeof revokeAuthenticatedPreviewUrl === 'function') {
        revokeAuthenticatedPreviewUrl(els.ppPreviewWrap);
      }
      els.ppPreviewWrap.textContent = '';
      const notice = document.createElement('div');
      notice.className = 'fd-lightbox-empty';

      const title = document.createElement('div');
      title.className = 'fd-lightbox-fallback-title';
      title.textContent = 'Configuration changed';

      const copy = document.createElement('p');
      copy.className = 'fd-lightbox-fallback-copy';
      copy.textContent = 'Configuration changed. Click Compile & Preview to render updated PDF.';

      const btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'fd-lb-pp-recompile-btn';
      btn.className = 'fd-lightbox-action-btn fd-lightbox-action-primary';
      btn.textContent = lbState.selectedTemplate
        ? ('Compile & Preview ' + lbState.selectedTemplate.title)
        : 'Compile & Preview';
      btn.addEventListener('click', function () {
        _compileSelectedTemplate();
      });

      notice.appendChild(title);
      notice.appendChild(copy);
      notice.appendChild(btn);
      els.ppPreviewWrap.appendChild(notice);
    }
  }

  function _renderCompiledPreview(info) {
    const els = _getEls();
    if (!els.ppPreviewWrap) return;
    lbState.compiledPreview = info;

    if (typeof revokeAuthenticatedPreviewUrl === 'function') {
      revokeAuthenticatedPreviewUrl(els.ppPreviewWrap);
    }

    if (!info || !info.inlineUrl) {
      els.ppPreviewWrap.textContent = '';
      const placeholder = document.createElement('div');
      placeholder.className = 'fd-lightbox-empty';
      placeholder.textContent = 'Select a template and brand profile above, then click Compile & Preview to render the PDF inline.';
      els.ppPreviewWrap.appendChild(placeholder);
      return;
    }

    _updateHeaderMetadata({
      name: info.pdfFile || 'Compiled Deliverable.pdf',
      bytes: info.pdfBytes,
      brand: info.brand,
      whiteLabel: info.whiteLabel,
      inlineUrl: info.inlineUrl,
      downloadUrl: info.downloadUrl
    });

    els.ppPreviewWrap.textContent = '';
    const bar = document.createElement('div');
    bar.className = 'fd-lightbox-viewer-toolbar';
    const shaShort = info.sha256 ? String(info.sha256).slice(0, 12) : '';
    bar.innerHTML =
      '<span>' + escapeHtml(info.pdfFile || 'Compiled.pdf') + ' · ' + escapeHtml(fmtBytes(info.pdfBytes)) + '</span>' +
      '<span>' + escapeHtml(info.brandLabel || '') + (shaShort ? ' · SHA ' + escapeHtml(shaShort) : '') + '</span>';

    const iframe = document.createElement('iframe');
    iframe.className = 'fd-lightbox-pdf-frame fd-lightbox-pp-frame';
    iframe.title = 'Compiled PDF preview: ' + (info.pdfFile || 'Deliverable');

    els.ppPreviewWrap.appendChild(bar);
    els.ppPreviewWrap.appendChild(iframe);
    if (typeof loadAuthenticatedPreview === 'function') {
      loadAuthenticatedPreview(iframe, info.inlineUrl, {
        trackKey: els.ppPreviewWrap,
        fallbackContainer: els.ppPreviewWrap,
        fallbackMessage: 'Unable to load compiled PDF preview'
      });
    }
  }

  function _compileSelectedTemplate() {
    if (lbState.compiling || !lbState.selectedTemplate) return Promise.resolve(null);
    const els = _getEls();
    const tpl = lbState.selectedTemplate;
    const mid = lbState.matterId || _activeMatterId();
    if (!mid) {
      _toast('Select an active matter before compiling a PDF template.', 'error');
      if (els.ppStatusEl) els.ppStatusEl.textContent = 'Active matter required to compile.';
      return Promise.resolve(null);
    }

    const brandSel = _getSelectedBrandConfig();
    const state = _loadState();
    const payloadBody = {
      matter_id: mid,
      entity: brandSel.brand_override,
      brand_override: brandSel.brand_override,
      white_label: brandSel.white_label
    };

    const isPrintPack = tpl.category === 'print_pack';
    const isLetterhead = tpl.category === 'dynamic' && tpl.key === 'letterhead';
    let jsonOverride = null;
    if (isPrintPack || isLetterhead) {
      const parsedOverride = _parseJsonOverride(els.ppJsonOverrideInput ? els.ppJsonOverrideInput.value : '');
      if (!parsedOverride.ok) {
        if (els.ppStatusEl) els.ppStatusEl.textContent = 'Error: ' + parsedOverride.error;
        _toast(parsedOverride.error, 'error');
        return Promise.resolve(null);
      }
      jsonOverride = parsedOverride.value;
    }

    if (isPrintPack) {
      payloadBody.template = tpl.key;
      payloadBody.output_mode = els.ppOutputMode ? els.ppOutputMode.value : 'digital';
      payloadBody.page_size = els.ppPageSize ? els.ppPageSize.value : 'us-letter';
      const customTitle = els.ppTitleInput ? String(els.ppTitleInput.value || '').trim() : '';
      const customSubtitle = els.ppSubtitleInput ? String(els.ppSubtitleInput.value || '').trim() : '';
      const ppPayload = {
        title: customTitle || state.nickname || (mid + ' · ' + tpl.title),
        matter_id: mid
      };
      if (customSubtitle) {
        ppPayload.subtitle = customSubtitle;
      }
      if (tpl.key === 'cards') {
        if (els.ppCardMode) {
          ppPayload.card_mode = els.ppCardMode.value;
        }
        [
          ['person_name', els.ppPersonNameInput],
          ['person_title', els.ppPersonTitleInput],
          ['email', els.ppEmailInput],
          ['phone', els.ppPhoneInput]
        ].forEach(function (pair) {
          const val = pair[1] ? String(pair[1].value || '').trim() : '';
          if (val) ppPayload[pair[0]] = val;
        });
      }
      if (jsonOverride) {
        Object.assign(ppPayload, jsonOverride);
      }
      payloadBody.payload = ppPayload;
    } else if (tpl.category === 'dynamic') {
      if (tpl.endpoint === '/api/templates/compile') {
        payloadBody.template = tpl.key;
      }
      payloadBody.revision = state.revision || 'v1.1';
      if (isLetterhead) {
        const lhPayload = {};
        const recipient = {};
        const recName = els.lhRecipientNameInput ? String(els.lhRecipientNameInput.value || '').trim() : '';
        const recOrg = els.lhRecipientOrgInput ? String(els.lhRecipientOrgInput.value || '').trim() : '';
        if (recName) recipient.name = recName;
        if (recOrg) recipient.organization = recOrg;
        if (Object.keys(recipient).length > 0) {
          lhPayload.recipient = recipient;
        }
        const subject = els.lhSubjectInput ? String(els.lhSubjectInput.value || '').trim() : '';
        if (subject) {
          lhPayload.subject = subject;
        }
        const rawBody = els.lhBodyInput ? String(els.lhBodyInput.value || '').trim() : '';
        if (rawBody) {
          const paragraphs = rawBody
            .split(/\r?\n\s*\r?\n+/)
            .map(function (p) { return p.trim(); })
            .filter(Boolean);
          if (paragraphs.length > 0) {
            lhPayload.paragraphs = paragraphs;
          }
        }
        if (jsonOverride) {
          const overrideRec = jsonOverride.recipient;
          Object.assign(lhPayload, jsonOverride);
          if (
            recipient &&
            Object.keys(recipient).length > 0 &&
            overrideRec &&
            typeof overrideRec === 'object' &&
            !Array.isArray(overrideRec)
          ) {
            lhPayload.recipient = Object.assign({}, recipient, overrideRec);
          }
        }
        if (Object.keys(lhPayload).length > 0) {
          payloadBody.payload = lhPayload;
        }
      }
    } else {
      payloadBody.rev = state.revision || 'v1.1';
    }

    lbState.compiling = true;
    if (els.ppCompileBtn) {
      els.ppCompileBtn.disabled = true;
      els.ppCompileBtn.textContent = 'Compiling…';
    }
    if (els.ppStatusEl) {
      els.ppStatusEl.textContent = 'Compiling ' + tpl.title + ' for ' + mid + '…';
    }

    const reqOpts = {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payloadBody),
      skipOfflineQueue: true
    };
    const call = typeof apiFetch === 'function'
      ? apiFetch(tpl.endpoint, reqOpts)
      : fetch(tpl.endpoint, reqOpts).then(function (r) {
          return r.json().then(function (d) { return { ok: r.ok, status: r.status, data: d }; });
        });

    return call
      .then(function (res) {
        lbState.compiling = false;
        if (els.ppCompileBtn) {
          els.ppCompileBtn.disabled = false;
          els.ppCompileBtn.textContent = 'Compile & Preview ' + tpl.title;
        }
        if (!res || !res.ok || !res.data || res.data.status === 'ERROR') {
          const errMsg = (res && (res.errorMessage || (res.data && (res.data.detail || res.data.error)))) || 'Compilation failed';
          if (els.ppStatusEl) els.ppStatusEl.textContent = 'Error: ' + errMsg;
          _toast('Compile failed: ' + errMsg, 'error');
          return null;
        }
        const d = res.data;
        const pdfFile = String(d.pdf_file || d.pdf || '');
        const inlineUrl = d.pdf_url
          ? _withTenantUrl(d.pdf_url)
          : (pdfFile ? _buildFileUrl(mid, pdfFile) : '');
        const downloadUrl = inlineUrl
          ? (inlineUrl + (inlineUrl.indexOf('?') === -1 ? '?' : '&') + 'download=1')
          : '';
        const effBrand = d.brand || brandSel.brand_override;
        const effWl = Boolean(d.white_label != null ? d.white_label : brandSel.white_label);
        const badgeInfo = _brandBadgeInfo(effBrand, effWl);

        if (els.ppStatusEl) {
          els.ppStatusEl.textContent = 'Compiled ' + pdfFile + ' (' + fmtBytes(d.pdf_bytes) + ') · ' + badgeInfo.label;
        }
        _renderCompiledPreview({
          pdfFile: pdfFile,
          pdfBytes: d.pdf_bytes,
          sha256: d.pdf_sha256 || '',
          brand: effBrand,
          whiteLabel: effWl,
          brandLabel: badgeInfo.label,
          inlineUrl: inlineUrl,
          downloadUrl: downloadUrl
        });
        _toast('Compiled ' + pdfFile + ' (' + badgeInfo.label + ')', 'ok');
        return d;
      })
      .catch(function (err) {
        lbState.compiling = false;
        if (els.ppCompileBtn) {
          els.ppCompileBtn.disabled = false;
          els.ppCompileBtn.textContent = 'Compile & Preview ' + tpl.title;
        }
        const msg = (err && err.message) || 'Network error';
        if (els.ppStatusEl) els.ppStatusEl.textContent = 'Error: ' + msg;
        _toast('Compile failed: ' + msg, 'error');
        return null;
      });
  }

  function _setActiveTab(tabKey) {
    lbState.activeTab = tabKey === 'print-pack' ? 'print-pack' : 'files';
    const els = _getEls();
    const isFiles = lbState.activeTab === 'files';

    if (els.tabFiles) {
      els.tabFiles.setAttribute('aria-selected', isFiles ? 'true' : 'false');
      els.tabFiles.classList.toggle('is-active', isFiles);
    }
    if (els.tabPrintPack) {
      els.tabPrintPack.setAttribute('aria-selected', !isFiles ? 'true' : 'false');
      els.tabPrintPack.classList.toggle('is-active', !isFiles);
    }
    if (els.panelFiles) els.panelFiles.hidden = !isFiles;
    if (els.panelPrintPack) els.panelPrintPack.hidden = isFiles;

    _renderFooterControls();

    if (isFiles) {
      _renderActiveFile();
    } else {
      _syncPrintPackBrandControls();
      _loadPrintPackTemplates();
      if (lbState.compiledPreview) {
        _renderCompiledPreview(lbState.compiledPreview);
      } else if (lbState.selectedTemplate) {
        _selectGalleryTemplate(lbState.selectedTemplate);
        _renderCompiledPreview(null);
      } else {
        _renderCompiledPreview(null);
      }
    }
  }

  function _stepFile(delta) {
    if (!lbState.isOpen || lbState.activeTab !== 'files') return;
    const nextIdx = lbState.activeIndex + delta;
    if (nextIdx < 0 || nextIdx >= lbState.files.length) return;
    lbState.activeIndex = nextIdx;
    _renderActiveFile();
  }

  function _handleKeydown(e) {
    if (!lbState.isOpen) return;
    const els = _getEls();
    if (!els.drawer) return;

    if (e.key === 'Escape') {
      e.preventDefault();
      closeDeliverableLightbox();
      return;
    }

    if (e.key === 'ArrowLeft' && lbState.activeTab === 'files' && !_isEditableFocused(e.target)) {
      e.preventDefault();
      _stepFile(-1);
      return;
    }
    if (e.key === 'ArrowRight' && lbState.activeTab === 'files' && !_isEditableFocused(e.target)) {
      e.preventDefault();
      _stepFile(1);
      return;
    }

    if (e.key === 'Tab' && typeof window !== 'undefined' && typeof window.trapTabFocus === 'function') {
      window.trapTabFocus(e, els.drawer);
    }
  }

  function clearDeliverableLightboxCache(nextMatterId) {
    const targetMid = nextMatterId ? String(nextMatterId) : '';
    if (targetMid && lbState.matterId && lbState.matterId === targetMid) {
      return;
    }
    lbState.textCache = {};
    lbState.compiledPreview = null;
    lbState.printPackCatalog = null;
    lbState.printPackLoadError = false;
    lbState.printPackLoading = false;
    _resetContentInputs();
    const els = _getEls();
    if (typeof revokeAuthenticatedPreviewUrl === 'function') {
      if (els.viewerStage) revokeAuthenticatedPreviewUrl(els.viewerStage);
      if (els.ppPreviewWrap) revokeAuthenticatedPreviewUrl(els.ppPreviewWrap);
    }
    if (els.ppRetryBtn) {
      els.ppRetryBtn.hidden = true;
      els.ppRetryBtn.disabled = false;
    }
    if (lbState.isOpen && targetMid && lbState.matterId && targetMid !== lbState.matterId) {
      lbState.matterId = targetMid;
      lbState.files = [];
      lbState.activeIndex = 0;
      _updateHeaderMetadata({ name: 'Matter switched to ' + targetMid, bytes: null, inlineUrl: '', downloadUrl: '' });
      if (lbState.activeTab === 'files') {
        _renderActiveFile();
      } else {
        _syncPrintPackBrandControls();
        _renderCompiledPreview(null);
      }
    }
  }

  function closeDeliverableLightbox() {
    const els = _getEls();
    if (typeof revokeAuthenticatedPreviewUrl === 'function') {
      if (els.viewerStage) revokeAuthenticatedPreviewUrl(els.viewerStage);
      if (els.ppPreviewWrap) revokeAuthenticatedPreviewUrl(els.ppPreviewWrap);
    }
    lbState.isOpen = false;
    if (els.backdrop) els.backdrop.hidden = true;
    if (els.drawer) els.drawer.hidden = true;
    const trigger = lbState.triggerEl;
    lbState.triggerEl = null;
    if (trigger && typeof trigger.focus === 'function') {
      try {
        trigger.focus();
      } catch (err) {
        console.warn('[flightdeck-lightbox] focus restore failed:', err);
      }
    }
  }

  function mountDeliverableLightbox() {
    if (typeof document === 'undefined' || !document.body) return null;
    const existing = document.getElementById('fd-lightbox-drawer');
    if (existing) {
      lbState.mounted = true;
      return existing;
    }

    const backdrop = document.createElement('div');
    backdrop.id = 'fd-lightbox-backdrop';
    backdrop.className = 'fd-lightbox-backdrop';
    backdrop.setAttribute('aria-hidden', 'true');
    backdrop.hidden = true;
    backdrop.addEventListener('click', function () {
      closeDeliverableLightbox();
    });

    const drawer = document.createElement('aside');
    drawer.id = 'fd-lightbox-drawer';
    drawer.className = 'fd-lightbox-drawer';
    drawer.setAttribute('role', 'dialog');
    drawer.setAttribute('aria-modal', 'true');
    drawer.setAttribute('aria-label', 'Deliverable Lightbox');
    drawer.hidden = true;

    drawer.innerHTML =
      '<div class="fd-lightbox-tabs-bar">' +
        '<div class="fd-lightbox-tablist" role="tablist" aria-label="Lightbox Views">' +
          '<button type="button" id="fd-lightbox-tab-files" class="fd-lightbox-tab is-active" role="tab" aria-selected="true" aria-controls="fd-lightbox-panel-files">Matter Files</button>' +
          '<button type="button" id="fd-lightbox-tab-printpack" class="fd-lightbox-tab" role="tab" aria-selected="false" aria-controls="fd-lightbox-panel-printpack">Print Pack Gallery</button>' +
        '</div>' +
        '<button type="button" id="fd-lightbox-close-btn" class="fd-lightbox-close" aria-label="Close deliverable lightbox">' +
          '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M6 18L18 6M6 6l12 12" stroke-linecap="round" stroke-linejoin="round"/></svg>' +
        '</button>' +
      '</div>' +
      '<div class="fd-lightbox-meta-bar">' +
        '<div class="fd-lightbox-meta-left">' +
          '<span id="fd-lightbox-filename" class="fd-lightbox-filename"></span>' +
          '<span id="fd-lightbox-matter-badge" class="fd-lightbox-badge fd-lightbox-badge-matter"></span>' +
          '<span id="fd-lightbox-entity-badge" class="fd-lightbox-badge fd-lightbox-badge-entity"></span>' +
          '<span id="fd-lightbox-class-badge" class="fd-lightbox-badge fd-lightbox-badge-isolated"></span>' +
          '<span id="fd-lightbox-size" class="fd-lightbox-size"></span>' +
        '</div>' +
        '<div class="fd-lightbox-meta-actions">' +
          '<a id="fd-lightbox-open-tab" class="fd-lightbox-action-btn" target="_blank" rel="noopener" href="#">' +
            '<span>Open in New Tab</span>' +
            '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M10 6H6a2 2 0 00-2 2v10a2 2 0 002 2h10a2 2 0 002-2v-4M14 4h6m0 0v6m0-6L10 14" stroke-linecap="round" stroke-linejoin="round"/></svg>' +
          '</a>' +
          '<a id="fd-lightbox-download" class="fd-lightbox-action-btn fd-lightbox-action-primary" href="#">' +
            '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" stroke-linecap="round" stroke-linejoin="round"/></svg>' +
            '<span>Download</span>' +
          '</a>' +
        '</div>' +
      '</div>' +
      '<div id="fd-lightbox-panel-files" class="fd-lightbox-body" role="tabpanel" aria-labelledby="fd-lightbox-tab-files">' +
        '<div id="fd-lightbox-bundle-banner" class="fd-lightbox-bundle-banner" hidden></div>' +
        '<div id="fd-lightbox-file-strip" class="fd-lightbox-file-strip" hidden></div>' +
        '<div id="fd-lightbox-viewer-toolbar" class="fd-lightbox-viewer-toolbar" hidden></div>' +
        '<div id="fd-lightbox-viewer-stage" class="fd-lightbox-viewer-stage"></div>' +
      '</div>' +
      '<div id="fd-lightbox-panel-printpack" class="fd-lightbox-body" role="tabpanel" aria-labelledby="fd-lightbox-tab-printpack" hidden>' +
        '<div class="fd-lightbox-pp-controls">' +
          '<div class="fd-lightbox-pp-row">' +
            '<label class="fd-lightbox-pp-field">' +
              '<span>Brand Profile</span>' +
              '<select id="fd-lb-pp-brand" class="fd-lightbox-select"></select>' +
            '</label>' +
            '<label class="fd-lightbox-pp-check">' +
              '<input type="checkbox" id="fd-lb-pp-whitelabel" />' +
              '<span>White-Label Mode</span>' +
            '</label>' +
          '</div>' +
          '<div id="fd-lb-pp-print-opts" class="fd-lightbox-pp-row">' +
            '<label class="fd-lightbox-pp-field">' +
              '<span>Output Mode</span>' +
              '<select id="fd-lb-pp-mode" class="fd-lightbox-select">' +
                '<option value="digital">Digital (RGB / Screen)</option>' +
                '<option value="print">Print (Bleed &amp; Trim Marks)</option>' +
              '</select>' +
            '</label>' +
            '<label class="fd-lightbox-pp-field">' +
              '<span>Page Size</span>' +
              '<select id="fd-lb-pp-size" class="fd-lightbox-select">' +
                '<option value="us-letter">US Letter</option>' +
                '<option value="a4">A4</option>' +
              '</select>' +
            '</label>' +
            '<label id="fd-lb-pp-cardmode-wrap" class="fd-lightbox-pp-field" hidden>' +
              '<span>Card Imposition</span>' +
              '<select id="fd-lb-pp-cardmode" class="fd-lightbox-select">' +
                '<option value="business_card">Business Card (10-up)</option>' +
                '<option value="rack_card">Rack Card (2-up)</option>' +
                '<option value="reference_card">Reference Card (4-up)</option>' +
              '</select>' +
            '</label>' +
          '</div>' +
          '<div id="fd-lb-pp-templates" class="fd-lightbox-tpl-grid"></div>' +
          '<fieldset id="fd-lb-lh-fields" class="fd-lightbox-fieldset" hidden>' +
            '<legend class="fd-lightbox-fieldset-legend">Letterhead Content (optional — blank fields use defaults)</legend>' +
            '<div class="fd-lightbox-pp-row">' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Recipient Name</span>' +
                '<input type="text" id="fd-lb-lh-recipient-name" class="fd-lightbox-input" placeholder="e.g. Jordan Mercer" />' +
              '</label>' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Recipient Organization</span>' +
                '<input type="text" id="fd-lb-lh-recipient-org" class="fd-lightbox-input" placeholder="e.g. Acme Industrial" />' +
              '</label>' +
            '</div>' +
            '<div class="fd-lightbox-pp-row">' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Subject</span>' +
                '<input type="text" id="fd-lb-lh-subject" class="fd-lightbox-input" placeholder="e.g. Milestone Signoff Confirmation" />' +
              '</label>' +
            '</div>' +
            '<div class="fd-lightbox-pp-row">' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Body Text (separate paragraphs with a blank line)</span>' +
                '<textarea id="fd-lb-lh-body" class="fd-lightbox-textarea" rows="3" placeholder="Enter correspondence paragraphs…"></textarea>' +
              '</label>' +
            '</div>' +
          '</fieldset>' +
          '<fieldset id="fd-lb-pp-content-fields" class="fd-lightbox-fieldset" hidden>' +
            '<legend class="fd-lightbox-fieldset-legend">Print Pack Content (optional — blank fields use defaults)</legend>' +
            '<div class="fd-lightbox-pp-row">' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Document Title</span>' +
                '<input type="text" id="fd-lb-pp-title" class="fd-lightbox-input" placeholder="Override document title" />' +
              '</label>' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Subtitle</span>' +
                '<input type="text" id="fd-lb-pp-subtitle" class="fd-lightbox-input" placeholder="Override document subtitle" />' +
              '</label>' +
            '</div>' +
            '<div id="fd-lb-pp-card-contacts" class="fd-lightbox-pp-row" hidden>' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Person Name</span>' +
                '<input type="text" id="fd-lb-pp-person-name" class="fd-lightbox-input" placeholder="e.g. Alex Rivera" />' +
              '</label>' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Person Title</span>' +
                '<input type="text" id="fd-lb-pp-person-title" class="fd-lightbox-input" placeholder="e.g. Field Systems Lead" />' +
              '</label>' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Email</span>' +
                '<input type="email" id="fd-lb-pp-email" class="fd-lightbox-input" placeholder="name@example.com" />' +
              '</label>' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>Phone</span>' +
                '<input type="tel" id="fd-lb-pp-phone" class="fd-lightbox-input" placeholder="+1 (801) 555-0148" />' +
              '</label>' +
            '</div>' +
          '</fieldset>' +
          '<details id="fd-lb-pp-json-details" class="fd-lightbox-pp-details" hidden>' +
            '<summary class="fd-lightbox-pp-details-summary">Advanced JSON Payload Override (optional)</summary>' +
            '<div class="fd-lightbox-pp-row">' +
              '<label class="fd-lightbox-pp-field">' +
                '<span>JSON Object Override</span>' +
                '<textarea id="fd-lb-pp-json-override" class="fd-lightbox-textarea" rows="3" placeholder=\'{"doc_code": "DS-2026-02"}\'></textarea>' +
              '</label>' +
            '</div>' +
          '</details>' +
          '<div class="fd-lightbox-pp-actions">' +
            '<button type="button" id="fd-lb-pp-compile-btn" class="fd-lightbox-action-btn fd-lightbox-action-primary">Compile &amp; Preview</button>' +
            '<span id="fd-lb-pp-status" class="fd-lightbox-pp-status" role="status" aria-live="polite"></span>' +
            '<button type="button" id="fd-lb-pp-retry-btn" class="fd-lightbox-action-btn fd-lightbox-pp-retry-btn" hidden>Retry Catalog</button>' +
          '</div>' +
        '</div>' +
        '<div id="fd-lb-pp-preview-wrap" class="fd-lightbox-pp-preview"></div>' +
      '</div>' +
      '<footer class="fd-lightbox-footer">' +
        '<div class="fd-lightbox-nav-group">' +
          '<button type="button" id="fd-lightbox-prev-btn" class="fd-lightbox-action-btn">&larr; Previous</button>' +
          '<span id="fd-lightbox-counter" class="fd-lightbox-counter">File 0 of 0</span>' +
          '<button type="button" id="fd-lightbox-next-btn" class="fd-lightbox-action-btn">Next &rarr;</button>' +
        '</div>' +
        '<button type="button" id="fd-lightbox-footer-cta" class="fd-lightbox-action-btn fd-lightbox-action-primary">Open Print Pack Gallery</button>' +
      '</footer>';

    document.body.appendChild(backdrop);
    document.body.appendChild(drawer);

    const els = _getEls();
    if (els.closeBtn) {
      els.closeBtn.addEventListener('click', closeDeliverableLightbox);
    }
    if (els.tabFiles) {
      els.tabFiles.addEventListener('click', function () { _setActiveTab('files'); });
    }
    if (els.tabPrintPack) {
      els.tabPrintPack.addEventListener('click', function () { _setActiveTab('print-pack'); });
    }
    if (els.prevBtn) {
      els.prevBtn.addEventListener('click', function () { _stepFile(-1); });
    }
    if (els.nextBtn) {
      els.nextBtn.addEventListener('click', function () { _stepFile(1); });
    }
    if (els.footerCtaBtn) {
      els.footerCtaBtn.addEventListener('click', function () {
        _setActiveTab(lbState.activeTab === 'files' ? 'print-pack' : 'files');
      });
    }
    if (els.ppCompileBtn) {
      els.ppCompileBtn.addEventListener('click', function () {
        _compileSelectedTemplate();
      });
    }
    if (els.ppRetryBtn) {
      els.ppRetryBtn.addEventListener('click', function () {
        _loadPrintPackTemplates();
      });
    }
    if (els.ppBrandSelect) {
      els.ppBrandSelect.addEventListener('change', function () {
        if (els.ppWhiteLabel && !_isTenantWhiteLabelMode()) {
          els.ppWhiteLabel.checked = els.ppBrandSelect.value === 'FieldIT-WhiteLabel';
        }
        _invalidateCompiledPreview();
      });
    }
    if (els.ppWhiteLabel) {
      els.ppWhiteLabel.addEventListener('change', function () {
        _invalidateCompiledPreview();
      });
    }
    function _invalidateIfCompiled() {
      if (lbState.compiledPreview) {
        _invalidateCompiledPreview();
      }
    }
    [
      els.ppOutputMode,
      els.ppPageSize,
      els.ppCardMode
    ].forEach(function (selectEl) {
      if (selectEl) {
        selectEl.addEventListener('change', _invalidateIfCompiled);
      }
    });
    [
      els.ppTitleInput,
      els.ppSubtitleInput,
      els.ppPersonNameInput,
      els.ppPersonTitleInput,
      els.ppEmailInput,
      els.ppPhoneInput,
      els.lhRecipientNameInput,
      els.lhRecipientOrgInput,
      els.lhSubjectInput,
      els.lhBodyInput,
      els.ppJsonOverrideInput
    ].forEach(function (inputEl) {
      if (inputEl) {
        inputEl.addEventListener('input', _invalidateIfCompiled);
        inputEl.addEventListener('change', _invalidateIfCompiled);
      }
    });

    document.addEventListener('keydown', _handleKeydown);
    lbState.mounted = true;
    return drawer;
  }

  function openDeliverableLightbox(options) {
    mountDeliverableLightbox();
    const opts = options || {};
    const els = _getEls();
    if (!els.drawer || !els.backdrop) return;

    const nextMid = String(opts.matterId || _activeMatterId() || '');
    if (lbState.matterId && nextMid && lbState.matterId !== nextMid) {
      clearDeliverableLightboxCache(nextMid);
    }
    lbState.matterId = nextMid;
    lbState.bundleMode = Boolean(opts.bundleMode);
    lbState.triggerEl = opts.triggerEl || (typeof document !== 'undefined' ? document.activeElement : null);

    const rawFiles = Array.isArray(opts.files) ? opts.files : [];
    lbState.files = lbState.bundleMode ? _filterBundleFiles(rawFiles) : rawFiles.slice();

    let startIndex = 0;
    if (opts.activeFileName) {
      const idx = lbState.files.findIndex(function (f) {
        return f && String(f.name) === String(opts.activeFileName);
      });
      if (idx >= 0) startIndex = idx;
    } else if (typeof opts.activeIndex === 'number' && opts.activeIndex >= 0 && opts.activeIndex < lbState.files.length) {
      startIndex = opts.activeIndex;
    }
    lbState.activeIndex = startIndex;

    lbState.isOpen = true;
    els.backdrop.hidden = false;
    els.drawer.hidden = false;

    _setActiveTab(opts.tab === 'print-pack' ? 'print-pack' : 'files');

    if (els.closeBtn && typeof els.closeBtn.focus === 'function') {
      try {
        els.closeBtn.focus();
      } catch (err) {
        console.warn('[flightdeck-lightbox] initial focus failed:', err);
      }
    }
  }

  if (typeof window !== 'undefined') {
    window.mountDeliverableLightbox = mountDeliverableLightbox;
    window.openDeliverableLightbox = openDeliverableLightbox;
    window.closeDeliverableLightbox = closeDeliverableLightbox;
    window.clearDeliverableLightboxCache = clearDeliverableLightboxCache;
  }
})();
