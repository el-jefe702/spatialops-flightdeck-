/* Auto-split from flightdeck-nav.js — SpatialOps, LLC Flightdeck */
'use strict';


const LEGACY_STORAGE_KEY = 'spatialops_flightdeck_state_v1';
const STORAGE_KEY_PREFIX = 'flightdeck_state_v2:';
const DRAFT_STORAGE_PREFIX = 'spatialops_flightdeck_draft_v1:';
const OFFLINE_DB_PREFIX = 'flightdeck_offline_v1:';
const OFFLINE_STORE_NAME = 'mutations';
const OFFLINE_DB_VERSION = 1;
const STATE_OFFLINE_QUEUE_STORAGE_KEY = 'spatialops_flightdeck_offline_queue_v1';
const SYNC_META_STORAGE_KEY = 'spatialops_flightdeck_sync_meta_v1';
const STATE_OFFLINE_DB_NAME = 'spatialops_flightdeck_offline_v1';
const STATE_OFFLINE_STORE_NAME = 'mutation_queue';

let _activeTenantId = '';
let _inMemoryState = null;
let _idemSeq = 0;
let _replayingQueue = false;

function normalizeTenantId(tenantId) {
  if (tenantId == null) return '';
  return String(tenantId).trim();
}

function getActiveTenantId() {
  if (_activeTenantId) return _activeTenantId;
  if (typeof window !== 'undefined' && window) {
    if (typeof window.__FLIGHTDECK_TENANT_ID__ === 'string' && window.__FLIGHTDECK_TENANT_ID__.trim()) {
      return window.__FLIGHTDECK_TENANT_ID__.trim();
    }
    if (typeof window.FLIGHTDECK_TENANT_ID === 'string' && window.FLIGHTDECK_TENANT_ID.trim()) {
      return window.FLIGHTDECK_TENANT_ID.trim();
    }
  }
  if (typeof document !== 'undefined' && document) {
    if (document.documentElement && document.documentElement.dataset && document.documentElement.dataset.tenantId) {
      const fromDataset = normalizeTenantId(document.documentElement.dataset.tenantId);
      if (fromDataset) return fromDataset;
    }
    if (typeof document.querySelector === 'function') {
      try {
        const meta = document.querySelector('meta[name="flightdeck-tenant-id"]');
        if (meta && typeof meta.getAttribute === 'function') {
          const fromMeta = normalizeTenantId(meta.getAttribute('content'));
          if (fromMeta) return fromMeta;
        }
      } catch (err) {
        console.warn('[flightdeck] meta tenant lookup failed:', err);
      }
    }
  }
  return '';
}

function setActiveTenantId(tenantId) {
  const nextTid = normalizeTenantId(tenantId);
  if (nextTid !== _activeTenantId) {
    _inMemoryState = null;
  }
  _activeTenantId = nextTid;
  return _activeTenantId;
}

function getTenantStorageKey(tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  if (!tid) return null;
  return STORAGE_KEY_PREFIX + tid;
}

function getIndexedDBRef() {
  try {
    if (typeof window !== 'undefined' && window && window.indexedDB) {
      return window.indexedDB;
    }
    if (typeof indexedDB !== 'undefined' && indexedDB) {
      return indexedDB;
    }
  } catch (err) {
    console.warn('[flightdeck] indexedDB unavailable:', err);
  }
  return null;
}

function isBrowserOffline() {
  try {
    return typeof navigator !== 'undefined' && navigator !== null && navigator.onLine === false;
  } catch (err) {
    console.warn('[flightdeck] navigator.onLine check failed:', err);
    return false;
  }
}

function emitQueueUpdatedEvent(tenantId, count) {
  try {
    if (typeof window !== 'undefined' && window && typeof window.dispatchEvent === 'function') {
      const detail = { tenantId: tenantId || '', count: Number(count) || 0 };
      const evt = typeof CustomEvent === 'function'
        ? new CustomEvent('flightdeck:queue-updated', { detail: detail })
        : { type: 'flightdeck:queue-updated', detail: detail };
      window.dispatchEvent(evt);
    }
  } catch (err) {
    console.warn('[flightdeck] queue-updated event dispatch failed:', err);
  }
}

function emitAuthRequiredEvent(status, url) {
  try {
    if (typeof window !== 'undefined' && window && typeof window.dispatchEvent === 'function') {
      const detail = { status: status, url: url || '' };
      const evt = typeof CustomEvent === 'function'
        ? new CustomEvent('flightdeck:auth-required', { detail: detail })
        : { type: 'flightdeck:auth-required', detail: detail };
      window.dispatchEvent(evt);
    }
  } catch (err) {
    console.warn('[flightdeck] auth-required event dispatch failed:', err);
  }
}

function openOfflineQueueDb(tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  if (!tid) {
    return Promise.reject(new Error('Tenant ID required for offline queue'));
  }
  const idb = getIndexedDBRef();
  if (!idb || typeof idb.open !== 'function') {
    return Promise.reject(new Error('IndexedDB unavailable'));
  }
  return new Promise(function (resolve, reject) {
    let req;
    try {
      req = idb.open(OFFLINE_DB_PREFIX + tid, OFFLINE_DB_VERSION);
    } catch (err) {
      reject(err);
      return;
    }
    req.onupgradeneeded = function (event) {
      const db = (event && event.target && event.target.result) || req.result;
      if (db && (!db.objectStoreNames || !db.objectStoreNames.contains(OFFLINE_STORE_NAME))) {
        db.createObjectStore(OFFLINE_STORE_NAME, { keyPath: 'id', autoIncrement: true });
      }
    };
    req.onsuccess = function () {
      resolve(req.result);
    };
    req.onerror = function () {
      reject(req.error || new Error('IndexedDB open failed'));
    };
  });
}

function enqueueOfflineMutation(record, tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  if (!tid) return Promise.reject(new Error('Tenant ID required for offline queue'));
  return openOfflineQueueDb(tid).then(function (db) {
    return new Promise(function (resolve, reject) {
      try {
        const tx = db.transaction(OFFLINE_STORE_NAME, 'readwrite');
        const store = tx.objectStore(OFFLINE_STORE_NAME);
        const item = Object.assign({}, record, {
          tenant_id: tid,
          createdAt: Date.now()
        });
        const addReq = store.add(item);
        addReq.onsuccess = function () {
          const assignedId = addReq.result;
          if (typeof db.close === 'function') {
            try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
          }
          resolve(Object.assign({}, item, { id: assignedId }));
        };
        addReq.onerror = function () {
          if (typeof db.close === 'function') {
            try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
          }
          reject(addReq.error || new Error('IndexedDB add failed'));
        };
      } catch (err) {
        if (typeof db.close === 'function') {
          try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
        }
        reject(err);
      }
    });
  }).then(function (saved) {
    return getPendingMutationCount(tid).then(function (count) {
      emitQueueUpdatedEvent(tid, count);
      return saved;
    });
  });
}

function readOfflineMutations(tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  if (!tid || !getIndexedDBRef()) return Promise.resolve([]);
  return openOfflineQueueDb(tid).then(function (db) {
    return new Promise(function (resolve, reject) {
      try {
        const tx = db.transaction(OFFLINE_STORE_NAME, 'readonly');
        const store = tx.objectStore(OFFLINE_STORE_NAME);
        const getReq = store.getAll();
        getReq.onsuccess = function () {
          const items = Array.isArray(getReq.result) ? getReq.result.slice() : [];
          items.sort(function (a, b) { return (Number(a.id) || 0) - (Number(b.id) || 0); });
          if (typeof db.close === 'function') {
            try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
          }
          resolve(items);
        };
        getReq.onerror = function () {
          if (typeof db.close === 'function') {
            try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
          }
          reject(getReq.error || new Error('IndexedDB getAll failed'));
        };
      } catch (err) {
        if (typeof db.close === 'function') {
          try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
        }
        reject(err);
      }
    });
  }).catch(function (err) {
    console.warn('[flightdeck] readOfflineMutations failed:', err);
    return [];
  });
}

function deleteOfflineMutation(id, tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  if (!tid || !getIndexedDBRef()) return Promise.resolve();
  return openOfflineQueueDb(tid).then(function (db) {
    return new Promise(function (resolve, reject) {
      try {
        const tx = db.transaction(OFFLINE_STORE_NAME, 'readwrite');
        const store = tx.objectStore(OFFLINE_STORE_NAME);
        const delReq = store.delete(id);
        delReq.onsuccess = function () {
          if (typeof db.close === 'function') {
            try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
          }
          resolve();
        };
        delReq.onerror = function () {
          if (typeof db.close === 'function') {
            try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
          }
          reject(delReq.error || new Error('IndexedDB delete failed'));
        };
      } catch (err) {
        if (typeof db.close === 'function') {
          try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
        }
        reject(err);
      }
    });
  });
}

function clearOfflineQueue(tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  const idb = getIndexedDBRef();
  if (!tid || !idb) {
    emitQueueUpdatedEvent(tid, 0);
    return Promise.resolve();
  }
  const dbName = OFFLINE_DB_PREFIX + tid;
  return openOfflineQueueDb(tid)
    .then(function (db) {
      return new Promise(function (resolve) {
        try {
          const tx = db.transaction(OFFLINE_STORE_NAME, 'readwrite');
          const store = tx.objectStore(OFFLINE_STORE_NAME);
          const clearReq = store.clear();
          clearReq.onsuccess = function () {
            if (typeof db.close === 'function') {
              try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
            }
            resolve();
          };
          clearReq.onerror = function () {
            if (typeof db.close === 'function') {
              try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
            }
            resolve();
          };
        } catch (err) {
          console.warn('[flightdeck] clearOfflineQueue store clear failed:', err);
          if (typeof db.close === 'function') {
            try { db.close(); } catch (e) { console.warn('[flightdeck] db.close failed:', e); }
          }
          resolve();
        }
      });
    })
    .catch(function (err) {
      console.warn('[flightdeck] clearOfflineQueue open failed:', err);
    })
    .then(function () {
      if (typeof idb.deleteDatabase === 'function') {
        return new Promise(function (resolve) {
          try {
            const delDbReq = idb.deleteDatabase(dbName);
            delDbReq.onsuccess = function () { resolve(); };
            delDbReq.onerror = function () { resolve(); };
            delDbReq.onblocked = function () { resolve(); };
          } catch (err) {
            console.warn('[flightdeck] deleteDatabase failed:', err);
            resolve();
          }
        });
      }
      return undefined;
    })
    .then(function () {
      emitQueueUpdatedEvent(tid, 0);
    });
}

function getPendingMutationCount(tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  if (!tid || !getIndexedDBRef()) return Promise.resolve(0);
  return readOfflineMutations(tid).then(function (items) {
    return items.length;
  });
}

function generateIdempotencyKey() {
  try {
    if (typeof crypto !== 'undefined' && crypto && typeof crypto.randomUUID === 'function') {
      return 'fd-' + crypto.randomUUID();
    }
  } catch (err) {
    console.warn('[flightdeck] crypto.randomUUID failed:', err);
  }
  _idemSeq += 1;
  return 'fd-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10) + '-' + _idemSeq;
}

function normalizeRequestHeaders(headers) {
  const out = {};
  if (!headers) return out;
  if (typeof Headers !== 'undefined' && headers instanceof Headers && typeof headers.forEach === 'function') {
    headers.forEach(function (val, key) {
      out[key] = val;
    });
    return out;
  }
  if (typeof headers.forEach === 'function' && typeof headers.get === 'function') {
    headers.forEach(function (val, key) {
      out[key] = val;
    });
    return out;
  }
  if (typeof headers === 'object') {
    Object.keys(headers).forEach(function (key) {
      out[key] = headers[key];
    });
  }
  return out;
}

function ensureIdempotencyKeyHeader(headersObj) {
  const keys = Object.keys(headersObj);
  for (let i = 0; i < keys.length; i++) {
    if (keys[i].toLowerCase() === 'idempotency-key' && headersObj[keys[i]]) {
      return String(headersObj[keys[i]]);
    }
  }
  const key = generateIdempotencyKey();
  headersObj['Idempotency-Key'] = key;
  return key;
}

function clearTenantState(tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  _inMemoryState = null;
  try {
    if (typeof window !== 'undefined' && window && window.localStorage) {
      if (tid) {
        window.localStorage.removeItem(STORAGE_KEY_PREFIX + tid);
      }
      window.localStorage.removeItem(LEGACY_STORAGE_KEY);
    }
  } catch (err) {
    console.warn('[flightdeck] clearTenantState localStorage failed:', err);
  }
  return clearOfflineQueue(tid);
}

function switchTenant(nextTenantId) {
  const prevTid = getActiveTenantId();
  const nextTid = normalizeTenantId(nextTenantId);
  return clearTenantState(prevTid).then(function () {
    setActiveTenantId(nextTid);
    if (typeof window !== 'undefined' && window && '__FLIGHTDECK_TENANT_ID__' in window) {
      window.__FLIGHTDECK_TENANT_ID__ = nextTid;
    }
    return nextTid;
  });
}

function replayOfflineQueue(tenantId) {
  const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
  if (!tid || !getIndexedDBRef() || _replayingQueue) {
    return Promise.resolve({ replayed: 0, droppedAuth: 0, droppedClientError: 0, remaining: 0 });
  }
  _replayingQueue = true;
  let replayed = 0;
  let droppedAuth = 0;
  let droppedClientError = 0;
  let authPrompted = false;

  return readOfflineMutations(tid)
    .then(function (items) {
      let chain = Promise.resolve();
      let stopped = false;

      items.forEach(function (item) {
        chain = chain.then(function () {
          if (stopped) return undefined;
          const reqOpts = {
            method: item.method || 'POST',
            headers: item.headers || {}
          };
          if (item.body !== undefined) {
            reqOpts.body = item.body;
          }
          return authFetch(item.url, reqOpts)
            .then(function (r) {
              const status = Number(r && r.status) || 0;
              if (r && r.ok) {
                replayed += 1;
                return deleteOfflineMutation(item.id, tid);
              }
              if (status === 401 || status === 403) {
                droppedAuth += 1;
                return deleteOfflineMutation(item.id, tid).then(function () {
                  if (!authPrompted) {
                    authPrompted = true;
                    if (typeof showToast === 'function' && typeof document !== 'undefined' && document && document.body) {
                      showToast('Session expired — please sign in again to continue.', 'error', { persist: true });
                    }
                    emitAuthRequiredEvent(status, item.url);
                  }
                });
              }
              if (status >= 400 && status < 500) {
                droppedClientError += 1;
                return deleteOfflineMutation(item.id, tid);
              }
              stopped = true;
              return undefined;
            })
            .catch(function (err) {
              console.warn('[flightdeck] offline replay stopped due to network error:', item.url, err);
              stopped = true;
            });
        });
      });

      return chain;
    })
    .then(function () {
      return getPendingMutationCount(tid);
    })
    .then(function (remaining) {
      _replayingQueue = false;
      emitQueueUpdatedEvent(tid, remaining);
      return {
        replayed: replayed,
        droppedAuth: droppedAuth,
        droppedClientError: droppedClientError,
        remaining: remaining
      };
    })
    .catch(function (err) {
      _replayingQueue = false;
      console.warn('[flightdeck] replayOfflineQueue failed:', err);
      return { replayed: replayed, droppedAuth: droppedAuth, droppedClientError: droppedClientError, remaining: 0 };
    });
}

function registerFlightdeckServiceWorker() {
  try {
    if (typeof navigator === 'undefined' || !navigator || !navigator.serviceWorker || typeof navigator.serviceWorker.register !== 'function') {
      return Promise.resolve(null);
    }
    return navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function (err) {
      console.warn('[flightdeck] ServiceWorker registration failed:', err);
      return null;
    });
  } catch (err) {
    console.warn('[flightdeck] ServiceWorker unavailable:', err);
    return Promise.resolve(null);
  }
}

const STAGE_ROUTES = {
  'landing': '/',
  'rail': '/#pipeline-rail',
  '00': '/stage_00_intake_router_canonical_json/code.html',
  '01': '/stage_01_build_solution_planner_01b/code.html',
  '01b': '/stage_01_build_solution_planner_01b/code.html#01b',
  '02': '/stage_02_build_doc_executor_02b/code.html',
  '02b': '/stage_02_build_doc_executor_02b/code.html#dossier-panel-02b',
  '02c': '/stage_02c_pre_compile_qa_colab_status/code.html',
  '03-m1': '/stage_03_rev_invoicer_mode_1_mode_2/code.html#mode-1',
  '03-m2': '/stage_03_rev_invoicer_mode_1_mode_2/code.html#mode-2',
  '04': '/stage_04_drive_catalog_architect/code.html',
  '05': '/stage_05_self_improvement_architect/code.html'
};

const PIPELINE_STEPS = [
  { key: '00', label: '00 Intake' },
  { key: '01', label: '01 Planner' },
  { key: '03-m1', label: '03-M1 Quote' },
  { key: '02', label: '02 Build' },
  { key: '02c', label: '02c QA' },
  { key: '03-m2', label: '03-M2 Invoice' },
  { key: '04', label: '04 Catalog' },
  { key: '05', label: '05 Ship' }
];

const NEXT_STAGE_MAP = {
  '00': '01',
  '01': '03-m1',
  '01b': '03-m1',
  '03-m1': '02',
  '02': '02c',
  '02b': '02c',
  '02c': '03-m2',
  '03-m2': '04',
  '04': '05',
  '05': 'rail'
};

const ENTITY_DISPLAY = {
  'SpatialOps': 'SpatialOps, LLC',
  'SLCreations': 'SLCreations',
  'Defiant Fungi': 'Defiant Fungi (DBA)',
  'FieldIT': 'FieldIT',
  'FieldIT-WhiteLabel': 'FieldIT (White-Label)'
};

const ENTITY_STARTER_TEMPLATES = {
  'SpatialOps': [
    {
      id: 'spatialops-esp32-hud',
      label: 'ESP32-P4 Telemetry Rig',
      brief: 'Design CNC 6061 aluminum enclosure, PoE carrier board, and LVGL telemetry dashboard for ESP32-P4 MIPI-DSI desk HUD (+/-0.15mm tolerance).',
      isolated: true
    },
    {
      id: 'spatialops-n8n-qdrant',
      label: 'n8n + Qdrant Pipeline',
      brief: 'Internal automation pipeline integrating n8n webhook router, SQLite WAL state store, and 768-D Qdrant RAG ingestion with deterministic QA gates.',
      isolated: false
    },
    {
      id: 'spatialops-typst-dossier',
      label: 'Typst Dossier Automation',
      brief: 'Automated client engineering dossier and quote/invoice PDF pipeline using Typst 0.15.1 templates with pre-compile QA verification.',
      isolated: true
    }
  ],
  'SLCreations': [
    {
      id: 'slcreations-cnc-bracket',
      label: 'Custom CNC Bracket',
      brief: 'Custom 6061-T6 aluminum mounting bracket — CAD modeling, 3-axis CNC machining, deburr/anodize finish, and +/-0.15mm dimensional inspection.',
      isolated: true
    },
    {
      id: 'slcreations-laser-enclosure',
      label: 'Laser-Cut Enclosure',
      brief: 'Precision laser-cut acrylic and birch ply instrument enclosure with engraved faceplate, brass standoffs, and bench assembly.',
      isolated: true
    },
    {
      id: 'slcreations-prototype-kit',
      label: 'Short-Run Fixture Kit',
      brief: 'Internal studio fixture and test jig fabrication run: 3D CAD, laser/CNC tooling, surface finishing, and BOM cost breakdown.',
      isolated: false
    }
  ],
  'Defiant Fungi': [
    {
      id: 'defiant-fruiting-sensors',
      label: 'Fruiting Chamber Sensors',
      brief: 'Environmental telemetry retrofit for fruiting chamber — RH/CO2 sensor array, intake fan automation, and batch yield logging.',
      isolated: false
    },
    {
      id: 'defiant-substrate-batch',
      label: 'Substrate Batch Run',
      brief: 'Client cultivation batch specification: sterilized hardwood/soy-hull substrate prep, autoclave cycle log, inoculation QA, and pack-out.',
      isolated: true
    },
    {
      id: 'defiant-spawn-sop',
      label: 'Spawn Culture SOP',
      brief: 'Standard operating procedure and lab prep checklist for liquid culture expansion, grain spawn colonization, and contamination triage.',
      isolated: false
    }
  ],
  'FieldIT': [
    {
      id: 'fieldit-poe-switch',
      label: 'On-Site PoE Switch Roll',
      brief: 'On-site network dispatch: rack-mount 24-port PoE+ switch installation, Cat6A patch verification, VLAN segmentation, and handoff report.',
      isolated: true
    },
    {
      id: 'fieldit-edge-gateway',
      label: 'Edge Telemetry Gateway',
      brief: 'Field deployment of ruggedized LTE/PoE edge gateway, UPS backup wiring, remote VPN tunnel validation, and site labeling.',
      isolated: true
    },
    {
      id: 'fieldit-rack-audit',
      label: 'Rack & Cabling Audit',
      brief: 'Internal field bench diagnostic and structured cabling audit: port mapping, thermal check, firmware baseline, and parts BOM.',
      isolated: false
    }
  ],
  'FieldIT-WhiteLabel': [
    {
      id: 'fieldit-wl-msp-dispatch',
      label: 'White-Label MSP Dispatch',
      brief: 'Partner-branded on-site network and workstation dispatch (zero SpatialOps/FieldIT marks) — rack cleanup, AP swap, and neutral client sign-off.',
      isolated: true
    },
    {
      id: 'fieldit-wl-site-survey',
      label: 'Neutral Site Survey',
      brief: 'Unbranded wireless and MDF site survey for MSP partner: heat-map assessment, PoE budget audit, and white-label remediation brief.',
      isolated: true
    },
    {
      id: 'fieldit-wl-hardware-swap',
      label: 'Partner Hardware Swap',
      brief: 'White-label firewall and switch cutover during maintenance window with neutral deliverables, photo verification, and partner escalation notes.',
      isolated: true
    }
  ]
};

function getStarterTemplatesForEntity(entity) {
  return ENTITY_STARTER_TEMPLATES[entity] || ENTITY_STARTER_TEMPLATES['SpatialOps'];
}

function renderStarterTemplateChips(container, entity, options) {
  if (!container) return;
  const opts = options || {};
  const templates = getStarterTemplatesForEntity(entity);
  container.textContent = '';

  templates.forEach(function (tpl) {
    const chip = document.createElement('button');
    chip.type = 'button';
    chip.className = 'fd-template-chip';
    chip.dataset.templateId = tpl.id;
    chip.dataset.templateEntity = entity;
    chip.setAttribute('aria-pressed', 'false');
    chip.title = tpl.brief;
    chip.textContent = '+ ' + tpl.label;

    chip.addEventListener('click', function () {
      container.querySelectorAll('.fd-template-chip').forEach(function (b) {
        const active = b === chip;
        b.classList.toggle('is-active', active);
        b.setAttribute('aria-pressed', String(active));
      });
      if (typeof opts.onSelect === 'function') {
        opts.onSelect(tpl);
      }
    });

    container.appendChild(chip);
  });
}

if (typeof window !== 'undefined') {
  window.ENTITY_STARTER_TEMPLATES = ENTITY_STARTER_TEMPLATES;
  window.getStarterTemplatesForEntity = getStarterTemplatesForEntity;
  window.renderStarterTemplateChips = renderStarterTemplateChips;
}

const ENTITY_PRICING_PROFILES = {
  'SLCreations': {
    badge: 'STUDIO FABRICATION · $75/hr CAD · $40/hr Laser/CNC · $50/hr Finish · BOM ×1.4',
    baseFee: 0,
    designLabel: 'CAD / Design Hrs ($75/h)',
    designRate: 75,
    machineLabel: 'Laser / CNC Hrs ($40/h)',
    machineRate: 40,
    finishLabel: 'Finish / Assy Hrs ($50/h)',
    finishRate: 50,
    bomLabel: 'Raw Materials $ (×1.40)',
    bomMult: 1.40,
    defaults: { design_hrs: 1.6, machine_hrs: 0.75, finish_hrs: 0.70, bom_usd: 25.0 },
    fullDefault: 220.0,
    floorDefault: 65.0
  },
  'FieldIT': {
    badge: 'FIELD DISPATCH · $95 Roll + $140/hr Tech · Parts ×1.2',
    baseFee: 95,
    designLabel: 'On-Site Tech Hrs ($140/h)',
    designRate: 140,
    machineLabel: ' Lab / Bench Hrs ($0)',
    machineRate: 0,
    finishLabel: 'Extra Hrs ($0)',
    finishRate: 0,
    bomLabel: 'Hardware / Parts $ (×1.20)',
    bomMult: 1.20,
    defaults: { design_hrs: 2.5, machine_hrs: 0, finish_hrs: 0, bom_usd: 62.5 },
    fullDefault: 520.0,
    floorDefault: 170.0
  },
  'Defiant Fungi': {
    badge: 'BATCH & CULTIVATION · COGS ×2.5 Retail · $40/hr Prep',
    baseFee: 0,
    designLabel: 'Lab / Prep Hrs ($40/h)',
    designRate: 40,
    machineLabel: 'Autoclave Hrs ($0)',
    machineRate: 0,
    finishLabel: 'Pack Hrs ($0)',
    finishRate: 0,
    bomLabel: 'Substrate / Spawn COGS $ (×2.5)',
    bomMult: 2.50,
    defaults: { design_hrs: 1.5, machine_hrs: 0, finish_hrs: 0, bom_usd: 48.0 },
    fullDefault: 180.0,
    floorDefault: 60.0
  },
  'SpatialOps': {
    badge: 'SYSTEMS & PIPELINES · $150/hr Principal Eng · Infra ×1.15',
    baseFee: 0,
    designLabel: 'Engineering Hrs ($150/h)',
    designRate: 150,
    machineLabel: 'GPU / Sim Hrs ($0)',
    machineRate: 0,
    finishLabel: 'QA Hrs ($0)',
    finishRate: 0,
    bomLabel: 'Cloud / Hardware $ (×1.15)',
    bomMult: 1.15,
    defaults: { design_hrs: 30.0, machine_hrs: 0, finish_hrs: 0, bom_usd: 260.87 },
    fullDefault: 4800.0,
    floorDefault: 1420.0
  }
};
ENTITY_PRICING_PROFILES['FieldIT-WhiteLabel'] = ENTITY_PRICING_PROFILES['FieldIT'];

function fmtUsd(val, decimals) {
  const n = Number(val) || 0;
  const d = decimals != null ? decimals : 2;
  return '$' + n.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
}

function escapeHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function profileForEntity(ent) {
  return ENTITY_PRICING_PROFILES[ent] || ENTITY_PRICING_PROFILES['SpatialOps'];
}

function detectCurrentViewKey() {
  const p = window.location.pathname || '';
  const h = window.location.hash || '';
  if (p === '/' || p === '/index.html') return 'rail';
  if (p.includes('stage_00_')) return '00';
  if (p.includes('stage_01_')) return '01';
  if (p.includes('stage_02_build_doc')) return '02';
  if (p.includes('stage_02c_')) return '02c';
  if (p.includes('stage_03_')) return h === '#mode-2' ? '03-m2' : '03-m1';
  if (p.includes('stage_04_')) return '04';
  if (p.includes('stage_05_')) return '05';
  return 'rail';
}

function defaultState() {
  return {
    matter_id: 'MAT-20261216-001',
    nickname: '',
    intake_summary: '',
    entity: 'SpatialOps',
    isolated: true,
    selectedStage: '03-m1',
    frozenRelease: false,
    webhookQueueCount: 4,
    gates: {}
  };
}

function loadState() {
  const defaults = defaultState();
  const key = getTenantStorageKey();
  if (!key) {
    return _inMemoryState ? Object.assign({}, defaults, _inMemoryState) : defaults;
  }
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return defaults;
    return Object.assign({}, defaults, JSON.parse(raw));
  } catch (err) {
    console.warn('[flightdeck] loadState fallback:', err);
    return _inMemoryState ? Object.assign({}, defaults, _inMemoryState) : defaults;
  }
}

function resetMatterState(patch) {
  const src = patch && typeof patch === 'object' ? patch : {};
  const next = Object.assign({}, defaultState(), src, {
    gates: src.gates && typeof src.gates === 'object' ? Object.assign({}, src.gates) : {}
  });
  [
    'pricing_tier',
    'full_value_usd',
    'overhead_floor_usd',
    'quote_usd',
    'quote_breakdown',
    'discovery_json',
    'revision'
  ].forEach(function (key) {
    delete next[key];
  });
  const storageKey = getTenantStorageKey();
  if (!storageKey) {
    _inMemoryState = next;
    return next;
  }
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(next));
    _inMemoryState = null;
  } catch (err) {
    console.warn('[flightdeck] resetMatterState localStorage unavailable:', err);
    _inMemoryState = next;
  }
  return next;
}

function saveLocalOnly(patch) {
  const current = loadState();
  const mergedGates = patch.gates
    ? Object.assign({}, current.gates || {}, patch.gates)
    : (current.gates || {});
  const next = Object.assign({}, current, patch, { gates: mergedGates });
  const storageKey = getTenantStorageKey();
  if (!storageKey) {
    _inMemoryState = next;
    return next;
  }
  try {
    window.localStorage.setItem(storageKey, JSON.stringify(next));
    _inMemoryState = null;
  } catch (err) {
    console.warn('[flightdeck] saveLocalOnly localStorage unavailable:', err);
    _inMemoryState = next;
  }
  return next;
}

function draftStorageKey(matterId, scope) {
  const mid = String(matterId || '').trim();
  const sc = String(scope || '').trim();
  if (!mid || !sc) return '';
  return DRAFT_STORAGE_PREFIX + encodeURIComponent(mid) + ':' + sc;
}

function saveDraft(matterId, scope, payload) {
  const key = draftStorageKey(matterId, scope);
  if (!key || typeof window === 'undefined' || !window.localStorage) return false;
  try {
    window.localStorage.setItem(key, JSON.stringify({
      data: payload,
      updatedAt: Date.now()
    }));
    return true;
  } catch (err) {
    console.warn('[flightdeck] saveDraft failed:', err);
    return false;
  }
}

function loadDraft(matterId, scope) {
  const key = draftStorageKey(matterId, scope);
  if (!key || typeof window === 'undefined' || !window.localStorage) return null;
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && Object.prototype.hasOwnProperty.call(parsed, 'data')) {
      return parsed.data;
    }
    return parsed;
  } catch (err) {
    console.warn('[flightdeck] loadDraft failed:', err);
    return null;
  }
}

function clearDraft(matterId, scope) {
  const key = draftStorageKey(matterId, scope);
  if (!key || typeof window === 'undefined' || !window.localStorage) return false;
  try {
    window.localStorage.removeItem(key);
    return true;
  } catch (err) {
    console.warn('[flightdeck] clearDraft failed:', err);
    return false;
  }
}

const _dirtyGuards = [];

function hasUnsavedChanges() {
  for (let i = 0; i < _dirtyGuards.length; i++) {
    try {
      if (_dirtyGuards[i]()) return true;
    } catch (err) {
      console.warn('[flightdeck] dirty guard error:', err);
    }
  }
  if (
    typeof window !== 'undefined' &&
    window.fdDirtyRegistry &&
    typeof window.fdDirtyRegistry.hasDirtyEditors === 'function' &&
    window.fdDirtyRegistry.hasDirtyEditors(activeMatterId())
  ) {
    return true;
  }
  return false;
}

function registerDirtyGuard(checkFn) {
  if (typeof checkFn !== 'function') return function () {};
  if (_dirtyGuards.indexOf(checkFn) === -1) {
    _dirtyGuards.push(checkFn);
  }
  return function unregisterDirtyGuard() {
    const idx = _dirtyGuards.indexOf(checkFn);
    if (idx !== -1) _dirtyGuards.splice(idx, 1);
  };
}

if (typeof window !== 'undefined') {
  window.saveDraft = saveDraft;
  window.loadDraft = loadDraft;
  window.clearDraft = clearDraft;
  window.registerDirtyGuard = registerDirtyGuard;
  window.hasUnsavedChanges = hasUnsavedChanges;
  if (typeof window.addEventListener === 'function' && !window.__fdBeforeUnloadBound) {
    window.__fdBeforeUnloadBound = true;
    window.addEventListener('beforeunload', function (e) {
      if (!hasUnsavedChanges()) return;
      if (e && typeof e.preventDefault === 'function') {
        e.preventDefault();
      }
      if (e) {
        e.returnValue = '';
      }
      return '';
    });
  }
}

function extractApiErrorMessage(data, status, fallback) {
  if (data && typeof data === 'object') {
    if (typeof data.message === 'string' && data.message.trim()) {
      return data.message.trim();
    }
    if (typeof data.error === 'string' && data.error.trim()) {
      return data.error.trim();
    }
    if (typeof data.detail === 'string' && data.detail.trim()) {
      return data.detail.trim();
    }
  }
  if (status) {
    return (fallback || 'Request failed') + ' (HTTP ' + status + ')';
  }
  return fallback || 'Network error · backend unreachable';
}

const AUTH_TOKEN_STORAGE_KEY = 'spatialops_flightdeck_auth_token_v1';
const AUTH_SESSION_STORAGE_KEY = 'spatialops_flightdeck_auth_session_v1';
let _memoryAuthToken = '';
let _memoryAuthSession = null;

function _safeSessionStorage() {
  try {
    if (typeof window !== 'undefined' && window.sessionStorage) {
      return window.sessionStorage;
    }
  } catch (_) {
    return null;
  }
  return null;
}

function getAuthToken() {
  if (_memoryAuthToken) return _memoryAuthToken;
  if (typeof window !== 'undefined' && typeof window.FLIGHTDECK_AUTH_TOKEN === 'string' && window.FLIGHTDECK_AUTH_TOKEN.trim()) {
    return window.FLIGHTDECK_AUTH_TOKEN.trim();
  }
  const ss = _safeSessionStorage();
  if (ss) {
    try {
      const tok = ss.getItem(AUTH_TOKEN_STORAGE_KEY);
      if (tok && tok.trim()) return tok.trim();
    } catch (_) { /* ignore storage errors */ }
  }
  return '';
}

function setAuthToken(token) {
  const cleaned = String(token || '').trim();
  _memoryAuthToken = cleaned;
  const ss = _safeSessionStorage();
  if (ss) {
    try {
      if (cleaned) {
        ss.setItem(AUTH_TOKEN_STORAGE_KEY, cleaned);
      } else {
        ss.removeItem(AUTH_TOKEN_STORAGE_KEY);
      }
    } catch (_) { /* ignore storage errors */ }
  }
  return cleaned;
}

function getAuthSession() {
  if (_memoryAuthSession) return _memoryAuthSession;
  const ss = _safeSessionStorage();
  if (ss) {
    try {
      const raw = ss.getItem(AUTH_SESSION_STORAGE_KEY);
      if (raw) {
        _memoryAuthSession = JSON.parse(raw);
        return _memoryAuthSession;
      }
    } catch (_) { /* ignore storage errors */ }
  }
  return null;
}

function clearAuthSession() {
  _memoryAuthToken = '';
  _memoryAuthSession = null;
  if (typeof window !== 'undefined' && 'FLIGHTDECK_AUTH_TOKEN' in window) {
    window.FLIGHTDECK_AUTH_TOKEN = '';
  }
  const ss = _safeSessionStorage();
  if (ss) {
    try {
      ss.removeItem(AUTH_TOKEN_STORAGE_KEY);
      ss.removeItem(AUTH_SESSION_STORAGE_KEY);
    } catch (_) { /* ignore storage errors */ }
  }
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.removeItem(STORAGE_KEY);
    }
  } catch (_) { /* ignore storage errors */ }
}

function _buildAuthFetchOptions(options) {
  const opts = options && typeof options === 'object' ? Object.assign({}, options) : {};
  const token = getAuthToken();
  if (token) {
    const mergedHeaders = Object.assign({}, opts.headers || {});
    const hasAuthHeader = Object.keys(mergedHeaders).some(function (k) {
      const lower = String(k).toLowerCase();
      return lower === 'authorization' || lower === 'x-flightdeck-token';
    });
    if (!hasAuthHeader) {
      mergedHeaders['Authorization'] = 'Bearer ' + token;
    }
    opts.headers = mergedHeaders;
  }
  if (!opts.credentials) {
    opts.credentials = 'same-origin';
  }
  return opts;
}

function getTelegramInitData() {
  try {
    const raw = window && window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData;
    return typeof raw === 'string' && raw.trim() ? raw.trim() : '';
  } catch (_) {
    return '';
  }
}

function withApiAuthHeaders(options) {
  const opts = options ? Object.assign({}, options) : {};
  const initData = getTelegramInitData();
  if (!initData) {
    return opts;
  }
  if (typeof Headers !== 'undefined' && opts.headers instanceof Headers) {
    const hdrs = new Headers(opts.headers);
    if (!hdrs.has('X-Telegram-Init-Data')) {
      hdrs.set('X-Telegram-Init-Data', initData);
    }
    opts.headers = hdrs;
  } else {
    const hdrs = Object.assign({}, opts.headers || {});
    const hasExisting = Object.keys(hdrs).some(function (k) {
      return k.toLowerCase() === 'x-telegram-init-data';
    });
    if (!hasExisting) {
      hdrs['X-Telegram-Init-Data'] = initData;
    }
    opts.headers = hdrs;
  }
  return opts;
}

function fetchWhoAmI() {
  return apiFetch('/api/auth/whoami').then(function (res) {
    if (res.ok && res.data && typeof res.data === 'object') {
      _memoryAuthSession = res.data;
      const ss = _safeSessionStorage();
      if (ss) {
        try {
          ss.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify(res.data));
        } catch (_) { /* ignore storage errors */ }
      }
    }
    return res;
  });
}

if (typeof window !== 'undefined') {
  window.getAuthToken = getAuthToken;
  window.setAuthToken = setAuthToken;
  window.getAuthSession = getAuthSession;
  window.clearAuthSession = clearAuthSession;
  window.fetchWhoAmI = fetchWhoAmI;
}

function authFetch(url, options) {
  return fetch(url, withApiAuthHeaders(options));
}

function isTelegramAuthError(status, data) {
  return (status === 401 || status === 403) &&
    Boolean(data && typeof data.error === 'string' && data.error.indexOf('TELEGRAM_') === 0);
}

function apiFetch(url, options) {
  const opts = _buildAuthFetchOptions(options);
  const method = (opts.method ? String(opts.method) : 'GET').toUpperCase();
  const isWrite = method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS';
  let fetchOpts = opts;
  let queuedHeaders = null;
  let idemKey = '';

  if (isWrite) {
    queuedHeaders = normalizeRequestHeaders(opts.headers);
    idemKey = ensureIdempotencyKeyHeader(queuedHeaders);
    fetchOpts = Object.assign({}, opts, { method: method, headers: queuedHeaders });
  }

  function tryQueueOffline(reason) {
    const tid = getActiveTenantId();
    if (opts.skipOfflineQueue || !isWrite || !tid || !getIndexedDBRef()) {
      return Promise.resolve(null);
    }
    return enqueueOfflineMutation({
      url: url,
      method: method,
      headers: queuedHeaders || {},
      body: opts.body,
      idempotencyKey: idemKey
    }, tid).then(function () {
      return {
        ok: false,
        status: 0,
        queued: true,
        idempotencyKey: idemKey,
        data: null,
        errorMessage: reason ? ('Offline · queued for sync (' + reason + ')') : 'Offline · queued for sync'
      };
    }).catch(function (idbErr) {
      console.warn('[flightdeck] offline queue unavailable, degrading to direct fetch error:', idbErr);
      return null;
    });
  }

  if (isWrite && isBrowserOffline()) {
    return tryQueueOffline('browser offline').then(function (queuedRes) {
      if (queuedRes) return queuedRes;
      return Promise.resolve()
        .then(function () { return authFetch(url, fetchOpts); })
        .catch(function (err) {
          console.warn('[flightdeck] apiFetch offline direct fetch failed:', url, err);
          const msg = err && err.message ? ('Network error: ' + err.message) : 'Offline · backend unreachable';
          return { ok: false, status: 0, data: null, errorMessage: msg };
        });
    });
  }

  return Promise.resolve()
    .then(function () {
      return authFetch(url, fetchOpts);
    })
    .then(function (r) {
      const readBody = typeof r.text === 'function'
        ? r.text().catch(function () { return ''; })
        : (typeof r.json === 'function'
          ? r.json().then(function (j) { return JSON.stringify(j); }).catch(function () { return ''; })
          : Promise.resolve(''));
      return readBody.then(function (raw) {
        let data = null;
        if (raw && typeof raw === 'string' && raw.trim()) {
          try {
            data = JSON.parse(raw);
          } catch (_) {
            data = null;
          }
        }
        const ok = Boolean(r.ok);
        const status = Number(r.status) || 0;
        const fallbackMsg = isTelegramAuthError(status, data)
          ? 'Telegram session expired or unauthorized. Reopen the Mini App from Telegram.'
          : 'Request failed';
        let errorMessage = ok ? '' : extractApiErrorMessage(data, status, fallbackMsg);
        if (!ok && status === 401) {
          clearAuthSession();
          if (!data || (!data.message && !data.error)) {
            errorMessage = isTelegramAuthError(status, data)
              ? fallbackMsg
              : 'Session expired or API key revoked (HTTP 401). Please re-authenticate.';
          }
          if (typeof showToast === 'function') {
            showToast(errorMessage, 'error');
          }
        } else if (!ok && status === 403) {
          if (!data || (!data.message && !data.error)) {
            errorMessage = isTelegramAuthError(status, data)
              ? fallbackMsg
              : 'Permission denied for your tenant or role (HTTP 403).';
          }
          if (typeof showToast === 'function') {
            showToast(errorMessage, 'error');
          }
        }
        return {
          ok: ok,
          status: status,
          data: data,
          errorMessage: errorMessage
        };
      });
    })
    .catch(function (err) {
      console.warn('[flightdeck] apiFetch failed:', url, err);
      const msg = err && err.message ? ('Network error: ' + err.message) : 'Network error · backend unreachable';
      if (isWrite) {
        return tryQueueOffline(err && err.message ? err.message : 'network unreachable').then(function (queuedRes) {
          if (queuedRes) return queuedRes;
          return {
            ok: false,
            status: 0,
            data: null,
            errorMessage: msg
          };
        });
      }
      return {
        ok: false,
        status: 0,
        data: null,
        errorMessage: msg
      };
    });
}

let _offlineDbPromise = null;
let _offlineFlushPromise = null;
let _isFlushingOfflineQueue = false;
let _pendingOfflineCount = 0;
let _offlineQueueVersion = 0;
let _offlineNextFallbackId = 1;
const _syncStatusListeners = [];

function parseIsoTimestamp(ts) {
  if (!ts || typeof ts !== 'string') return NaN;
  const parsed = Date.parse(ts);
  return isNaN(parsed) ? NaN : parsed;
}

function isBrowserOnline() {
  return typeof navigator === 'undefined' || navigator.onLine !== false;
}

function hasIndexedDB() {
  return typeof indexedDB !== 'undefined' && indexedDB !== null && typeof indexedDB.open === 'function';
}

function loadSyncMeta() {
  try {
    const raw = window.localStorage.getItem(SYNC_META_STORAGE_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch (_) {
    return {};
  }
}

function saveSyncMeta(meta) {
  try {
    window.localStorage.setItem(SYNC_META_STORAGE_KEY, JSON.stringify(meta || {}));
  } catch (_) { console.warn('[flightdeck]', _); }
}

function getMatterSyncMeta(matterId) {
  const mid = matterId || activeMatterId();
  const all = loadSyncMeta();
  const entry = all[mid];
  if (!entry || typeof entry !== 'object') {
    return { lastSyncedAt: null, lastLocalEditAt: null };
  }
  return {
    lastSyncedAt: entry.lastSyncedAt || null,
    lastLocalEditAt: entry.lastLocalEditAt || null
  };
}

function recordMatterSyncedAt(matterId, isoTs) {
  if (!matterId) return;
  const all = loadSyncMeta();
  const prev = all[matterId] && typeof all[matterId] === 'object' ? all[matterId] : {};
  all[matterId] = Object.assign({}, prev, {
    lastSyncedAt: isoTs || new Date().toISOString()
  });
  saveSyncMeta(all);
}

function recordMatterLocalEditAt(matterId, isoTs) {
  if (!matterId) return;
  const all = loadSyncMeta();
  const prev = all[matterId] && typeof all[matterId] === 'object' ? all[matterId] : {};
  all[matterId] = Object.assign({}, prev, {
    lastLocalEditAt: isoTs || new Date().toISOString()
  });
  saveSyncMeta(all);
}

function readLocalOfflineQueue() {
  try {
    const raw = window.localStorage.getItem(STATE_OFFLINE_QUEUE_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch (_) {
    return [];
  }
}

function writeLocalOfflineQueue(items) {
  try {
    window.localStorage.setItem(STATE_OFFLINE_QUEUE_STORAGE_KEY, JSON.stringify(Array.isArray(items) ? items : []));
  } catch (_) { console.warn('[flightdeck]', _); }
}

function hasSynchronousPendingQueue(matterId) {
  const items = readLocalOfflineQueue();
  if (!matterId) return items.length > 0;
  return items.some(function (item) { return item && item.matter_id === matterId; });
}

function openOfflineDb() {
  if (!hasIndexedDB()) return Promise.resolve(null);
  if (_offlineDbPromise) return _offlineDbPromise;
  _offlineDbPromise = new Promise(function (resolve) {
    try {
      const req = indexedDB.open(STATE_OFFLINE_DB_NAME, 1);
      req.onupgradeneeded = function (event) {
        const db = event.target.result;
        if (!db.objectStoreNames.contains(STATE_OFFLINE_STORE_NAME)) {
          db.createObjectStore(STATE_OFFLINE_STORE_NAME, { keyPath: 'id', autoIncrement: true });
        }
      };
      req.onsuccess = function (event) {
        resolve(event.target.result);
      };
      req.onerror = function () {
        _offlineDbPromise = null;
        resolve(null);
      };
    } catch (_) {
      _offlineDbPromise = null;
      resolve(null);
    }
  });
  return _offlineDbPromise;
}

function getSyncBadgeState() {
  const online = isBrowserOnline();
  let status = 'online';
  if (_isFlushingOfflineQueue) {
    status = 'syncing';
  } else if (!online) {
    status = 'offline';
  }
  return {
    status: status,
    pendingCount: _pendingOfflineCount,
    online: online
  };
}

function notifySyncStatusChange() {
  const snapshot = getSyncBadgeState();
  _syncStatusListeners.forEach(function (fn) {
    try {
      fn(snapshot);
    } catch (_) { console.warn('[flightdeck]', _); }
  });
}

function onSyncStatusChange(fn) {
  if (typeof fn !== 'function') return;
  _syncStatusListeners.push(fn);
  try {
    fn(getSyncBadgeState());
  } catch (_) { console.warn('[flightdeck]', _); }
}

function getOfflineQueue() {
  return openOfflineDb().then(function (db) {
    if (!db) {
      const localItems = readLocalOfflineQueue();
      localItems.sort(function (a, b) { return (a.id || 0) - (b.id || 0); });
      return localItems;
    }
    return new Promise(function (resolve) {
      try {
        const tx = db.transaction(STATE_OFFLINE_STORE_NAME, 'readonly');
        const store = tx.objectStore(STATE_OFFLINE_STORE_NAME);
        const req = store.getAll();
        req.onsuccess = function () {
          const items = Array.isArray(req.result) ? req.result : [];
          items.sort(function (a, b) { return (a.id || 0) - (b.id || 0); });
          resolve(items);
        };
        req.onerror = function () {
          resolve(readLocalOfflineQueue());
        };
      } catch (_) {
        resolve(readLocalOfflineQueue());
      }
    });
  });
}

function getOfflineQueueCount(matterId) {
  const versionAtStart = _offlineQueueVersion;
  return getOfflineQueue().then(function (items) {
    if (versionAtStart === _offlineQueueVersion) {
      _pendingOfflineCount = items.length;
    }
    if (!matterId) return items.length;
    return items.filter(function (item) { return item && item.matter_id === matterId; }).length;
  });
}

function refreshOfflineQueueCount() {
  const versionAtStart = _offlineQueueVersion;
  return getOfflineQueueCount().then(function (count) {
    if (versionAtStart === _offlineQueueVersion) {
      _pendingOfflineCount = count;
      notifySyncStatusChange();
    }
    return _pendingOfflineCount;
  });
}

function enqueueStateOfflineMutation(payload, previousSelectedStage) {
  _offlineQueueVersion += 1;
  const record = {
    matter_id: payload && payload.matter_id ? payload.matter_id : activeMatterId(),
    payload: payload,
    previousSelectedStage: previousSelectedStage,
    enqueuedAt: new Date().toISOString()
  };
  return openOfflineDb().then(function (db) {
    if (!db) {
      const items = readLocalOfflineQueue();
      const maxId = items.reduce(function (m, it) { return Math.max(m, Number(it.id) || 0); }, 0);
      record.id = Math.max(maxId + 1, _offlineNextFallbackId++);
      items.push(record);
      writeLocalOfflineQueue(items);
      _pendingOfflineCount = items.length;
      notifySyncStatusChange();
      return record;
    }
    return new Promise(function (resolve) {
      try {
        const tx = db.transaction(STATE_OFFLINE_STORE_NAME, 'readwrite');
        const store = tx.objectStore(STATE_OFFLINE_STORE_NAME);
        const req = store.add(record);
        req.onsuccess = function (event) {
          record.id = event.target.result;
          refreshOfflineQueueCount().then(function () { resolve(record); });
        };
        req.onerror = function () {
          const items = readLocalOfflineQueue();
          const maxId = items.reduce(function (m, it) { return Math.max(m, Number(it.id) || 0); }, 0);
          record.id = Math.max(maxId + 1, _offlineNextFallbackId++);
          items.push(record);
          writeLocalOfflineQueue(items);
          _pendingOfflineCount = items.length;
          notifySyncStatusChange();
          resolve(record);
        };
      } catch (_) {
        const items = readLocalOfflineQueue();
        const maxId = items.reduce(function (m, it) { return Math.max(m, Number(it.id) || 0); }, 0);
        record.id = Math.max(maxId + 1, _offlineNextFallbackId++);
        items.push(record);
        writeLocalOfflineQueue(items);
        _pendingOfflineCount = items.length;
        notifySyncStatusChange();
        resolve(record);
      }
    });
  });
}

function removeOfflineMutation(id) {
  _offlineQueueVersion += 1;
  return openOfflineDb().then(function (db) {
    if (!db) {
      const items = readLocalOfflineQueue().filter(function (it) { return it && it.id !== id; });
      writeLocalOfflineQueue(items);
      _pendingOfflineCount = items.length;
      return;
    }
    return new Promise(function (resolve) {
      try {
        const tx = db.transaction(STATE_OFFLINE_STORE_NAME, 'readwrite');
        const store = tx.objectStore(STATE_OFFLINE_STORE_NAME);
        const req = store.delete(id);
        req.onsuccess = function () { resolve(); };
        req.onerror = function () { resolve(); };
      } catch (_) {
        resolve();
      }
    });
  });
}

function flushOfflineQueue() {
  if (_offlineFlushPromise) return _offlineFlushPromise;
  if (!isBrowserOnline()) {
    return refreshOfflineQueueCount().then(function (count) {
      return { flushed: 0, remaining: count, hadError: false, offline: true };
    });
  }

  _offlineFlushPromise = getOfflineQueue()
    .then(function (items) {
      _pendingOfflineCount = items.length;
      if (!items.length) {
        notifySyncStatusChange();
        return { flushed: 0, remaining: 0, hadError: false };
      }

      _isFlushingOfflineQueue = true;
      notifySyncStatusChange();

      let flushed = 0;
      let hadError = false;
      let chain = Promise.resolve();

      items.forEach(function (item) {
        chain = chain.then(function () {
          if (hadError || !isBrowserOnline()) {
            hadError = true;
            return;
          }
          return apiFetch('/api/state', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(item.payload),
            keepalive: true,
            skipOfflineQueue: true
          }).then(function (res) {
            if (res.ok) {
              flushed += 1;
              recordMatterSyncedAt(
                item.matter_id,
                (res.data && res.data.updated_at) || new Date().toISOString()
              );
              return removeOfflineMutation(item.id).then(function () {
                _pendingOfflineCount = Math.max(0, _pendingOfflineCount - 1);
                notifySyncStatusChange();
              });
            }
            if (res.status === 409 && res.data && res.data.error === 'QUOTE_BRAKE_ENGAGED') {
              return removeOfflineMutation(item.id).then(function () {
                if (item.matter_id === activeMatterId() && item.previousSelectedStage !== undefined) {
                  const reverted = saveLocalOnly({ selectedStage: item.previousSelectedStage });
                  if (typeof refreshStepperVisuals === 'function') {
                    refreshStepperVisuals(reverted);
                  }
                }
                if (typeof showToast === 'function' && typeof document !== 'undefined' && document.body) {
                  showToast((res.data && res.data.message) || res.errorMessage, 'error');
                }
                _pendingOfflineCount = Math.max(0, _pendingOfflineCount - 1);
                notifySyncStatusChange();
              });
            }
            hadError = true;
          });
        });
      });

      return chain.then(function () {
        _isFlushingOfflineQueue = false;
        return refreshOfflineQueueCount().then(function (remaining) {
          if (flushed > 0 && !hadError && typeof showToast === 'function' && typeof document !== 'undefined' && document.body) {
            showToast('Synced ' + flushed + ' offline update' + (flushed === 1 ? '' : 's'), 'ok');
          }
          return { flushed: flushed, remaining: remaining, hadError: hadError };
        });
      });
    })
    .catch(function (err) {
      _isFlushingOfflineQueue = false;
      console.warn('[flightdeck] flushOfflineQueue failed:', err);
      return refreshOfflineQueueCount().then(function (remaining) {
        return { flushed: 0, remaining: remaining, hadError: true };
      });
    })
    .then(function (result) {
      _offlineFlushPromise = null;
      return result;
    });

  return _offlineFlushPromise;
}

function registerServiceWorker() {
  if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
  if (typeof navigator.serviceWorker.register !== 'function') return;
  const doRegister = function () {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function (err) {
      console.warn('[flightdeck] Service Worker registration failed:', err);
    });
  };
  if (typeof document !== 'undefined' && document.readyState === 'complete') {
    doRegister();
  } else if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
    window.addEventListener('load', doRegister);
  }
}

function syncRemoteState(patch, eventMessage, previousSelectedStage) {
  const current = loadState();
  const prevStage = previousSelectedStage !== undefined ? previousSelectedStage : current.selectedStage;
  const payload = Object.assign({ matter_id: current.matter_id }, patch);
  if (eventMessage) payload.event = eventMessage;
  recordMatterLocalEditAt(payload.matter_id, new Date().toISOString());

  if (!isBrowserOnline()) {
    return enqueueStateOfflineMutation(payload, prevStage).then(function () {
      return {
        ok: false,
        status: 0,
        queued: true,
        data: null,
        errorMessage: 'Offline · queued for sync'
      };
    });
  }

  return apiFetch('/api/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    keepalive: true,
    skipOfflineQueue: true
  }).then(function (res) {
    if (res.ok) {
      recordMatterSyncedAt(
        payload.matter_id,
        (res.data && res.data.updated_at) || new Date().toISOString()
      );
      notifySyncStatusChange();
      return res;
    }
    if (res.status === 409 && res.data && res.data.error === 'QUOTE_BRAKE_ENGAGED') {
      const reverted = prevStage !== undefined ? saveLocalOnly({ selectedStage: prevStage }) : loadState();
      if (typeof refreshStepperVisuals === 'function') {
        refreshStepperVisuals(reverted);
      }
      showToast((res.data && res.data.message) || res.errorMessage, 'error');
      return res;
    }
    if (typeof isTelegramAuthError === 'function' && isTelegramAuthError(res.status, res.data)) {
      showToast(res.errorMessage || 'Telegram session expired or unauthorized. Reopen the Mini App from Telegram.', 'error');
      return res;
    }
    console.warn('[flightdeck] /api/state sync failed, queueing offline:', res.status, res.errorMessage);
    return enqueueStateOfflineMutation(payload, prevStage).then(function () {
      return Object.assign({}, res, { queued: true });
    });
  });
}

function saveState(patch, eventMessage) {
  const previous = loadState();
  const next = saveLocalOnly(patch);
  syncRemoteState(patch, eventMessage, previous.selectedStage);
  refreshStepperVisuals(next);
  return next;
}

const PENDING_TOAST_KEY = 'spatialops_flightdeck_pending_toast_v1';

function hideToast() {
  const host = document.getElementById('flightdeck-toast');
  if (!host) return;
  clearTimeout(host._timer);
  clearTimeout(host._leaveTimer);
  host._timer = null;
  host._leaveTimer = null;
  host.classList.remove('fd-toast--leaving');
  host.dataset.persist = 'false';
  host.hidden = true;
}

function showToast(message, tone, options) {
  let host = document.getElementById('flightdeck-toast');
  if (!host) {
    host = document.createElement('div');
    host.id = 'flightdeck-toast';
    host.setAttribute('role', 'status');
    host.setAttribute('aria-live', 'polite');
    document.body.appendChild(host);
  }
  const opts = options && typeof options === 'object'
    ? options
    : (options === true ? { persist: true } : {});
  const isError = tone === 'error';
  const persist = Boolean(opts.persist);
  const duration = typeof opts.duration === 'number' && opts.duration > 0 ? opts.duration : 4500;
  host.setAttribute('role', isError ? 'alert' : 'status');
  host.setAttribute('aria-live', isError ? 'assertive' : 'polite');
  host.dataset.tone = tone || 'ok';
  host.dataset.persist = String(persist);
  let toneClass = 'fd-toast--ok border-primary bg-surface-container text-on-surface';
  if (isError) {
    toneClass = 'fd-toast--error border-error bg-surface-container text-error';
  } else if (tone === 'hold') {
    toneClass = 'fd-toast--hold border-secondary bg-surface-container text-on-secondary-container';
  }
  host.className = 'fd-toast ' + toneClass;
  if (host.style) host.style.zIndex = '60';
  host.textContent = String(message == null ? '' : message);
  const dismissBtn = document.createElement('button');
  dismissBtn.type = 'button';
  dismissBtn.className = 'fd-toast-dismiss';
  dismissBtn.setAttribute('aria-label', 'Dismiss notification');
  dismissBtn.textContent = '×';
  dismissBtn.addEventListener('click', function () {
    hideToast();
  });
  host.appendChild(dismissBtn);
  host.hidden = false;
  clearTimeout(host._timer);
  clearTimeout(host._leaveTimer);
  host._timer = null;
  host._leaveTimer = null;
  if (!persist) {
    host._timer = setTimeout(function () {
      host.classList.add('fd-toast--leaving');
      host._leaveTimer = setTimeout(function () {
        host.hidden = true;
        host.classList.remove('fd-toast--leaving');
      }, 180);
    }, duration);
  }
}

function replayPendingToast() {
  try {
    if (!window.sessionStorage) return;
    const raw = window.sessionStorage.getItem(PENDING_TOAST_KEY);
    if (!raw) return;
    window.sessionStorage.removeItem(PENDING_TOAST_KEY);
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed.message === 'string' && parsed.message.trim()) {
      showToast(parsed.message, parsed.tone || 'ok');
    }
  } catch (_) {
    console.warn('[flightdeck] replayPendingToast failed:', _);
  }
}

function navigateTo(route, toastMessage, tone) {
  if (!route) return;
  if (toastMessage) {
    try {
      if (window.sessionStorage) {
        window.sessionStorage.setItem(
          PENDING_TOAST_KEY,
          JSON.stringify({ message: String(toastMessage), tone: tone || 'ok', ts: Date.now() })
        );
      }
    } catch (_) {
      console.warn('[flightdeck] sessionStorage unavailable for pending toast:', _);
    }
  }
  window.location.href = route;
}

function withPendingButton(button, options, asyncFn) {
  let opts = options;
  let task = asyncFn;
  if (typeof options === 'function') {
    task = options;
    opts = {};
  } else if (typeof options === 'string') {
    opts = { pendingLabel: options };
  } else {
    opts = options && typeof options === 'object' ? options : {};
  }
  if (typeof task !== 'function') {
    return Promise.resolve();
  }
  if (!button) {
    if (opts.toastMessage) {
      showToast(opts.toastMessage, opts.toastTone || 'ok', { persist: true });
    }
    return Promise.resolve().then(task);
  }
  if ((button.dataset && button.dataset.fdPending === 'true') || button.disabled) {
    return Promise.resolve();
  }

  const origAriaBusy = typeof button.getAttribute === 'function' ? button.getAttribute('aria-busy') : null;
  const savedChildNodes = button.childNodes && button.childNodes.length ? Array.prototype.slice.call(button.childNodes) : null;
  const savedChildren = !savedChildNodes && button.children && button.children.length ? button.children.slice() : null;
  const origText = button.textContent || '';

  if (button.dataset) button.dataset.fdPending = 'true';
  button.disabled = true;
  if (typeof button.setAttribute === 'function') button.setAttribute('aria-busy', 'true');
  if (button.classList && typeof button.classList.add === 'function') button.classList.add('fd-btn-pending');

  button.textContent = '';
  const spinner = document.createElement('span');
  spinner.className = 'fd-spinner';
  spinner.setAttribute('aria-hidden', 'true');
  const labelSpan = document.createElement('span');
  labelSpan.textContent = opts.pendingLabel || 'Working…';
  button.appendChild(spinner);
  button.appendChild(labelSpan);

  if (opts.toastMessage) {
    showToast(opts.toastMessage, opts.toastTone || 'ok', { persist: true });
  }

  function restoreButton() {
    if (button.dataset) delete button.dataset.fdPending;
    button.disabled = false;
    if (origAriaBusy !== null && typeof button.setAttribute === 'function') {
      button.setAttribute('aria-busy', origAriaBusy);
    } else if (typeof button.removeAttribute === 'function') {
      button.removeAttribute('aria-busy');
    } else if (typeof button.setAttribute === 'function') {
      button.setAttribute('aria-busy', 'false');
    }
    if (button.classList && typeof button.classList.remove === 'function') {
      button.classList.remove('fd-btn-pending');
    }
    button.textContent = '';
    if (savedChildNodes) {
      savedChildNodes.forEach(function (node) { button.appendChild(node); });
    } else if (savedChildren && savedChildren.length) {
      savedChildren.forEach(function (child) { button.appendChild(child); });
    } else {
      button.textContent = origText;
    }
  }

  return Promise.resolve()
    .then(task)
    .then(function (result) {
      restoreButton();
      return result;
    }, function (err) {
      restoreButton();
      throw err;
    });
}

function getModalFocusableElements(container) {
  if (!container || typeof container.querySelectorAll !== 'function') return [];
  const selector = 'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  let nodes = [];
  try {
    nodes = Array.prototype.slice.call(container.querySelectorAll(selector));
  } catch (_) {
    nodes = [];
  }
  return nodes.filter(function (el) {
    return el && !el.hidden && !el.disabled;
  });
}

function openFlightdeckModal(options) {
  const opts = options && typeof options === 'object' ? options : {};
  const previousFocus = opts.triggerEl || (document && document.activeElement) || null;
  const tone = opts.tone || 'primary';
  let panelBorderClass = 'border-primary';
  let confirmBtnClass = 'px-lg py-sm rounded bg-primary text-on-primary border border-primary font-label text-label-lg hover:bg-on-primary-container cursor-pointer inline-flex items-center gap-xs';
  if (tone === 'error') {
    panelBorderClass = 'border-error';
    confirmBtnClass = 'px-lg py-sm rounded bg-error text-on-error border border-error font-label text-label-lg hover:opacity-90 cursor-pointer inline-flex items-center gap-xs';
  } else if (tone === 'secondary') {
    panelBorderClass = 'border-secondary';
    confirmBtnClass = 'px-lg py-sm rounded bg-secondary-container text-on-secondary-container border border-secondary font-label text-label-lg hover:opacity-90 cursor-pointer inline-flex items-center gap-xs';
  }

  const existing = document.getElementById(opts.id || 'fd-shared-modal');
  if (existing && existing.parentElement && typeof existing.parentElement.removeChild === 'function') {
    existing.parentElement.removeChild(existing);
  }

  return new Promise(function (resolve) {
    let settled = false;
    const modalId = opts.id || 'fd-shared-modal';
    const titleId = modalId + '-title';

    const overlay = document.createElement('div');
    overlay.id = modalId;
    overlay.className = 'fixed inset-0 z-50 bg-surface/85 flex items-center justify-center p-lg fd-modal-backdrop';
    overlay.setAttribute('role', 'dialog');
    overlay.setAttribute('aria-modal', 'true');
    overlay.setAttribute('aria-labelledby', titleId);

    const panel = document.createElement('div');
    panel.className = 'w-full max-w-md rounded-md bg-surface-container border-2 ' + panelBorderClass + ' p-xl flex flex-col gap-lg fd-modal-panel';

    const header = document.createElement('div');
    header.className = 'flex items-center justify-between pb-sm border-b border-outline-variant gap-sm';

    const titleEl = document.createElement('h2');
    titleEl.id = titleId;
    titleEl.className = 'font-headline text-headline-md text-on-surface';
    titleEl.textContent = opts.title || 'Confirm Action';

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'text-on-surface-variant hover:text-primary cursor-pointer fd-modal-close';
    closeBtn.setAttribute('aria-label', 'Close dialog');
    const closeIcon = document.createElement('span');
    closeIcon.className = 'material-symbols-outlined';
    closeIcon.setAttribute('aria-hidden', 'true');
    closeIcon.textContent = 'close';
    closeBtn.appendChild(closeIcon);

    header.appendChild(titleEl);
    header.appendChild(closeBtn);
    panel.appendChild(header);

    const body = document.createElement('div');
    body.className = 'flex flex-col gap-md fd-modal-body';
    if (opts.message) {
      const msgEl = document.createElement('p');
      msgEl.className = 'font-body text-body-md text-on-surface-variant leading-relaxed';
      msgEl.textContent = String(opts.message);
      body.appendChild(msgEl);
    }
    if (opts.bodyNode) {
      body.appendChild(opts.bodyNode);
    }
    panel.appendChild(body);

    const footer = document.createElement('div');
    footer.className = 'flex items-center justify-end gap-sm pt-sm border-t border-outline-variant';

    let cancelBtn = null;
    if (opts.cancelLabel !== null) {
      cancelBtn = document.createElement('button');
      cancelBtn.type = 'button';
      cancelBtn.className = 'px-md py-sm rounded bg-surface text-on-surface-variant border border-outline-variant font-label text-label-lg hover:border-outline cursor-pointer fd-modal-cancel';
      cancelBtn.textContent = opts.cancelLabel || 'Cancel';
      footer.appendChild(cancelBtn);
    }

    let confirmBtn = null;
    if (!opts.hideConfirm) {
      confirmBtn = document.createElement('button');
      confirmBtn.type = 'button';
      confirmBtn.className = confirmBtnClass + ' fd-modal-confirm';
      confirmBtn.textContent = opts.confirmLabel || 'Confirm';
      footer.appendChild(confirmBtn);
    }

    panel.appendChild(footer);
    overlay.appendChild(panel);
    document.body.appendChild(overlay);

    function finish(value) {
      if (settled) return;
      settled = true;
      if (typeof document.removeEventListener === 'function') {
        document.removeEventListener('keydown', onKeyDown, true);
      }
      if (overlay.parentElement && typeof overlay.parentElement.removeChild === 'function') {
        overlay.parentElement.removeChild(overlay);
      } else {
        overlay.hidden = true;
      }
      if (previousFocus && typeof previousFocus.focus === 'function') {
        try { previousFocus.focus(); } catch (err) { console.warn('[flightdeck]', err); }
      }
      resolve(value);
    }

    const ctx = {
      overlay: overlay,
      panel: panel,
      body: body,
      confirmBtn: confirmBtn,
      cancelBtn: cancelBtn,
      closeBtn: closeBtn,
      close: finish
    };

    function handleCancel() {
      finish(opts.cancelValue !== undefined ? opts.cancelValue : null);
    }

    function handleConfirm() {
      if (typeof opts.onConfirm === 'function') {
        const res = opts.onConfirm(ctx);
        if (res === false) return;
        if (res && typeof res.then === 'function') {
          res.then(function (resolvedVal) {
            if (resolvedVal !== false) finish(resolvedVal);
          });
          return;
        }
        finish(res);
      } else {
        finish(true);
      }
    }

    function onKeyDown(e) {
      if (settled) return;
      if (e.key === 'Escape') {
        e.preventDefault();
        if (typeof e.stopPropagation === 'function') e.stopPropagation();
        handleCancel();
        return;
      }
      if (e.key === 'Tab') {
        const focusables = getModalFocusableElements(panel);
        if (!focusables.length) return;
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement;
        if (e.shiftKey) {
          if (active === first || !panel.contains || (typeof panel.contains === 'function' && !panel.contains(active))) {
            e.preventDefault();
            last.focus();
          }
        } else if (active === last) {
          e.preventDefault();
          first.focus();
        }
      }
    }

    closeBtn.addEventListener('click', handleCancel);
    if (cancelBtn) cancelBtn.addEventListener('click', handleCancel);
    if (confirmBtn) confirmBtn.addEventListener('click', handleConfirm);
    if (opts.closeOnBackdrop !== false) {
      overlay.addEventListener('click', function (e) {
        if (e && e.target === overlay) handleCancel();
      });
    }
    if (typeof document.addEventListener === 'function') {
      document.addEventListener('keydown', onKeyDown, true);
    }

    if (typeof opts.onOpen === 'function') {
      opts.onOpen(ctx);
    }
    const initialTarget = opts.initialFocus || confirmBtn || cancelBtn || closeBtn;
    if (initialTarget && typeof initialTarget.focus === 'function') {
      try { initialTarget.focus(); } catch (err) { console.warn('[flightdeck]', err); }
    }
  });
}

function openConfirmModal(options) {
  const opts = options && typeof options === 'object' ? options : {};
  return openFlightdeckModal({
    id: opts.id || 'fd-confirm-modal',
    title: opts.title || 'Confirm Action',
    message: opts.message || '',
    confirmLabel: opts.confirmLabel || 'Confirm',
    cancelLabel: opts.cancelLabel || 'Cancel',
    cancelValue: false,
    tone: opts.tone || 'primary',
    triggerEl: opts.triggerEl || null,
    onConfirm: function () { return true; }
  }).then(function (res) {
    return Boolean(res);
  });
}

function openPromptModal(options) {
  const opts = options && typeof options === 'object' ? options : {};
  const wrap = document.createElement('div');
  wrap.className = 'flex flex-col gap-xs';

  if (opts.label) {
    const lbl = document.createElement('label');
    lbl.className = 'font-label text-label-sm text-on-surface-variant';
    lbl.textContent = String(opts.label);
    wrap.appendChild(lbl);
  }

  const inputEl = document.createElement(opts.multiline ? 'textarea' : 'input');
  if (!opts.multiline) inputEl.type = 'text';
  if (opts.multiline) inputEl.rows = opts.rows || 3;
  inputEl.id = (opts.id || 'fd-prompt-modal') + '-input';
  inputEl.className = 'w-full px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none fd-modal-input';
  if (opts.placeholder) inputEl.placeholder = String(opts.placeholder);
  inputEl.value = opts.defaultValue != null ? String(opts.defaultValue) : '';
  wrap.appendChild(inputEl);

  const errorEl = document.createElement('span');
  errorEl.className = 'font-mono text-mono-sm text-error fd-modal-error';
  errorEl.hidden = true;
  wrap.appendChild(errorEl);

  return openFlightdeckModal({
    id: opts.id || 'fd-prompt-modal',
    title: opts.title || 'Enter Value',
    message: opts.message || '',
    bodyNode: wrap,
    confirmLabel: opts.confirmLabel || 'Submit',
    cancelLabel: opts.cancelLabel || 'Cancel',
    cancelValue: null,
    tone: opts.tone || 'primary',
    triggerEl: opts.triggerEl || null,
    initialFocus: inputEl,
    onOpen: function (ctx) {
      if (!opts.multiline) {
        inputEl.addEventListener('keydown', function (e) {
          if (e.key === 'Enter' && ctx.confirmBtn) {
            e.preventDefault();
            ctx.confirmBtn.click();
          }
        });
      }
      if (typeof inputEl.select === 'function' && inputEl.value) {
        try { inputEl.select(); } catch (err) { console.warn('[flightdeck]', err); }
      }
    },
    onConfirm: function () {
      const val = String(inputEl.value || '').trim();
      if (opts.required && !val) {
        errorEl.textContent = opts.requiredMessage || 'This field is required.';
        errorEl.hidden = false;
        if (typeof inputEl.focus === 'function') inputEl.focus();
        return false;
      }
      return val;
    }
  });
}

function activeMatterId() {
  return loadState().matter_id || 'MAT-20261216-001';
}

function applyEntityVisuals(entity) {
  const chips = document.querySelectorAll('nav[aria-label="Entity switcher"] button[data-entity]');
  chips.forEach(function (c) {
    const active = c.dataset.entity === entity;
    c.setAttribute('aria-pressed', String(active));
    c.classList.add('cursor-pointer', 'transition-colors', 'duration-state-change', 'ease-state-change');
    if (active) {
      c.classList.add('bg-primary-container', 'text-on-primary-container', 'border-primary');
      c.classList.remove('bg-surface', 'text-on-surface-variant', 'border-outline-variant');
    } else {
      c.classList.remove('bg-primary-container', 'text-on-primary-container', 'border-primary');
      c.classList.add('bg-surface', 'text-on-surface-variant', 'border-outline-variant');
    }
  });
  const readout = document.getElementById('active-entity-readout');
  if (readout) {
    readout.textContent = ENTITY_DISPLAY[entity] || entity;
  }
}

function findClassificationButton() {
  const byId = document.getElementById('classification-toggle');
  if (byId) return byId;
  const headerButtons = document.querySelectorAll('header button');
  for (let i = 0; i < headerButtons.length; i++) {
    const txt = headerButtons[i].textContent || '';
    if (txt.includes('CLIENT-ISOLATED') || txt.includes('768-D RAG')) {
      headerButtons[i].id = 'classification-toggle';
      return headerButtons[i];
    }
  }
  return null;
}

function applyClassificationVisuals(btn, isIsolated) {
  if (!btn) return;
  const mid = activeMatterId();
  btn.dataset.isolated = String(isIsolated);
  const spans = btn.querySelectorAll('span');
  const icon = document.getElementById('classification-icon') || spans[0];
  const label = document.getElementById('classification-label') || spans[spans.length - 1];

  if (isIsolated) {
    btn.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-secondary-container text-on-secondary-container border-2 border-secondary font-mono text-mono-sm transition-colors duration-state-change ease-state-change cursor-pointer';
    if (icon) icon.textContent = 'shield_lock';
    if (label) label.textContent = '[CLIENT-ISOLATED] · RAG BLOCKED';
  } else {
    btn.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm transition-colors duration-state-change ease-state-change cursor-pointer';
    if (icon) icon.textContent = 'hub';
    if (label) label.textContent = 'INTERNAL · 768-D RAG';
  }

  const badge02b = document.getElementById('badge-02b');
  if (badge02b) badge02b.hidden = !isIsolated;
  const card02b = document.getElementById('card-02b-metric');
  if (card02b) card02b.hidden = !isIsolated;
  const panel02b = document.getElementById('dossier-panel-02b');
  if (panel02b) panel02b.hidden = !isIsolated;
  const banner = document.getElementById('drawer-warning-banner');
  if (banner) banner.hidden = !isIsolated;
  const driveRoute = document.getElementById('drive-route-preview');
  if (driveRoute) {
    driveRoute.textContent = (isIsolated ? '/[CLIENT-ISOLATED]/' : '/INTERNAL/') + mid + '/';
  }
  const qdrant04 = document.getElementById('qdrant-status-04');
  if (qdrant04) {
    qdrant04.textContent = isIsolated ? 'BLOCKED' : 'INDEXED · 768-D';
  }
  const routeMetric = document.getElementById('metric-route-tree');
  if (routeMetric) routeMetric.textContent = isIsolated ? '[CLIENT-ISOLATED]' : 'INTERNAL';
  const treeRoot = document.getElementById('tree-root-badge');
  if (treeRoot) treeRoot.textContent = isIsolated ? '/[CLIENT-ISOLATED]/' : '/INTERNAL/';
  const dossierRow = document.getElementById('dossier-row');
  if (dossierRow) dossierRow.hidden = !isIsolated;
  const qdrantState = document.getElementById('metric-qdrant-state');
  if (qdrantState) qdrantState.textContent = isIsolated ? 'Blocked · Isolated' : 'Indexed · 42 Chunks';
  const qdrantCol = document.getElementById('metric-qdrant-collection');
  if (qdrantCol) qdrantCol.textContent = isIsolated ? 'drive_knowledge_768d: 0' : 'drive_knowledge_768d: 42';
}

function hydrateDynamicMatterDOM(state) {
  if (!state) return;
  const mid = state.matter_id || 'MAT-20261216-001';
  const nick = state.nickname || '';

  const matterEl = document.getElementById('active-matter-id');
  if (matterEl) matterEl.textContent = mid;

  const nickPill = document.getElementById('active-matter-nickname');
  if (nickPill) {
    nickPill.textContent = nick ? ('“' + nick + '”') : '+ Nickname';
    nickPill.title = nick
      ? ('Callsign: ' + nick + ' (click to edit or re-roll via Ollama)')
      : 'Click to set or auto-generate callsign via local Ollama';
  }

  // Update live server726 / n8n queue pill + live beacon dot
  const header = document.querySelector('header');
  if (header) {
    header.querySelectorAll('span').forEach(function (sp) {
      const txt = (sp.textContent || '').trim();
      if (/^\d+\s+QUEUED$/.test(txt) && state.webhookQueueCount != null) {
        sp.textContent = state.webhookQueueCount + ' QUEUED';
      }
      if (/^v\d+\.\d+$/i.test(txt) && state.revision) {
        sp.textContent = state.revision;
      }
      if (txt === 'server726 / n8n' && !sp.parentElement.querySelector('.fd-live-dot')) {
        const dot = document.createElement('span');
        dot.className = 'fd-live-dot bg-success mr-1';
        dot.setAttribute('aria-hidden', 'true');
        sp.parentElement.insertBefore(dot, sp);
      }
    });
  }

  const p = resolveMatterPricing(state);

  // Replace hardcoded MAT-20261216-001 & $3,600.00 quote placeholders across all stage subheaders, parity cards & drawers
  document.querySelectorAll('main span, aside span, main p, aside p, #drive-route-preview').forEach(function (el) {
    if (el.id === 'active-matter-id' || el.id === 'active-quote-total' || el.closest('.tier-btn') || el.children.length > 0) return;
    if (!el.dataset.fdTpl) {
      const rawTxt = el.textContent || '';
      if (rawTxt.includes('MAT-20261216-001') || rawTxt.includes('$3,600') || rawTxt.includes('3600.00')) {
        el.dataset.fdTpl = rawTxt;
      }
    }
    if (el.dataset.fdTpl) {
      el.textContent = el.dataset.fdTpl
        .replace(/MAT-20261216-001/g, mid)
        .replace(/QUOTE:\s*\$3,600\.00\s*\(-25%\)/g, 'QUOTE: ' + fmtUsd(p.due, 2) + ' (' + p.tierLabel + ')')
        .replace(/Partner \(-25%\)/g, p.tierLabel)
        .replace(/Partner -25%/g, p.tierLabel)
        .replace(/\$3,600\.00/g, fmtUsd(p.due, 2))
        .replace(/\$3,600/g, fmtUsd(p.due, 0));
    }
  });

  refreshRailDrawerJson(state);

  // Update Pipeline Rail Stage 00 JSON preview
  const railJson00 = document.getElementById('json-preview-00');
  if (railJson00) {
    railJson00.textContent = JSON.stringify({
      matter_id: mid,
      nickname: nick || undefined,
      entity: state.entity || 'SpatialOps',
      isolated: Boolean(state.isolated)
    }, null, 2);
  }

  // Update Stage 00 Canonical JSON, Pipeline Rail 03-M1 summary, & Stage 03 Calculator
  refreshRailQuotePills(state);
  refreshStage03PricingUI(state);
  renderStage00Payloads(state);
  refreshStepperVisuals(state);
  refreshRailGateBadges(state);
  if (typeof window.__fdSyncBrandSelectors === 'function') {
    window.__fdSyncBrandSelectors(state);
  }
}

function resolveMatterPricing(state) {
  const s = state || loadState();
  const prof = profileForEntity(s.entity || 'SpatialOps');
  let full = Number(s.full_value_usd);
  let floor = Number(s.overhead_floor_usd);
  // If non-SpatialOps matter still holds untouched $4800/$3600 local cache, use entity profile defaults
  if (!full || (s.entity && s.entity !== 'SpatialOps' && full === 4800 && !s.quote_breakdown)) {
    full = prof.fullDefault;
    floor = prof.floorDefault;
  }
  if (!floor || floor > full) {
    floor = Math.min(prof.floorDefault, full);
  }
  const partner = Math.round(full * 0.75 * 100) / 100;
  const ff = Math.round(full * 0.50 * 100) / 100;
  const tier = s.pricing_tier || 'PARTNER_25';
  let due = partner;
  let tierLabel = 'Partner (-25%)';
  if (tier === 'FULL' || tier === 'FULL_VALUE') { due = full; tierLabel = 'Full Value'; }
  else if (tier === 'FF' || tier === 'FF_50') { due = ff; tierLabel = 'F&F Floor (-50%)'; }
  else if (tier === 'OVERHEAD' || tier === 'OVERHEAD_FLOOR') { due = floor; tierLabel = '100% Overhead Recovery'; }
  else if (tier === 'PILOT_ZERO') { due = 0; tierLabel = 'PILOT-ZERO'; }
  return { full: full, partner: partner, ff: ff, floor: floor, due: due, tier: tier, tierLabel: tierLabel, prof: prof };
}

function refreshRailDrawerJson(state) {
  const pre = document.getElementById('drawer-json-content');
  if (!pre) return;
  const s = state || loadState();
  const p = resolveMatterPricing(s);
  try {
    const obj = JSON.parse(pre.textContent || '{}');
    obj.matter_id = s.matter_id || 'MAT-20261216-001';
    if (s.nickname) obj.nickname = s.nickname;
    obj.entity = s.entity || 'SpatialOps';
    if ('quote_usd' in obj || obj.stage === '03-M1') {
      obj.pricing_tier = p.tier;
      obj.full_value_usd = p.full;
      obj.quote_usd = p.due;
      obj.pilot_zero = (p.tier === 'PILOT_ZERO');
    }
    if ('isolated' in obj) {
      obj.isolated = Boolean(s.isolated);
      obj.shared_rag = s.isolated ? 'BLOCKED' : 'INDEXED_768D';
    }
    pre.textContent = JSON.stringify(obj, null, 2);
  } catch (_) { console.warn("[flightdeck]", _); }
}

function refreshRailQuotePills(state) {
  const p = resolveMatterPricing(state);
  const cardM1 = document.querySelector('.stage-card[data-stage="03-m1"]');
  if (cardM1) {
    const spans = cardM1.querySelectorAll('div.grid.grid-cols-2 span');
    if (spans.length >= 4) {
      spans[0].textContent = 'Full: ' + fmtUsd(p.full, 0);
      spans[1].textContent = 'Partner -25%: ' + fmtUsd(p.partner, 0);
      spans[2].textContent = 'F&F -50%: ' + fmtUsd(p.ff, 0);
      spans[3].textContent = 'Floor: ' + fmtUsd(p.floor, 0);
    }
  }
}

function refreshStage03PricingUI(state) {
  if (!window.location.pathname.includes('stage_03_rev_invoicer_mode_1_mode_2')) return;
  const s = state || loadState();
  const p = resolveMatterPricing(s);
  const mid = s.matter_id || 'MAT-20261216-001';
  const rev = s.revision || 'v1.1';
  const nick = s.nickname || '';
  const ent = s.entity || 'SpatialOps';

  const badge = document.getElementById('fd-calc-entity-badge');
  if (badge) badge.textContent = p.prof.badge;

  const lblDesign = document.getElementById('fd-lbl-design');
  const lblMachine = document.getElementById('fd-lbl-machine');
  const lblFinish = document.getElementById('fd-lbl-finish');
  const lblBom = document.getElementById('fd-lbl-bom');
  if (lblDesign) lblDesign.textContent = p.prof.designLabel;
  if (lblMachine) lblMachine.textContent = p.prof.machineLabel;
  if (lblFinish) lblFinish.textContent = p.prof.finishLabel;
  if (lblBom) lblBom.textContent = p.prof.bomLabel;

  const wrapMachine = document.getElementById('fd-wrap-machine');
  const wrapFinish = document.getElementById('fd-wrap-finish');
  if (wrapMachine) wrapMachine.hidden = p.prof.machineRate === 0;
  if (wrapFinish) wrapFinish.hidden = p.prof.finishRate === 0;

  let bd = p.prof.defaults;
  if (s.quote_breakdown) {
    try {
      bd = typeof s.quote_breakdown === 'string' ? JSON.parse(s.quote_breakdown) : s.quote_breakdown;
    } catch (_) { console.warn("[flightdeck]", _); }
  }
  const inDesign = document.getElementById('fd-in-design');
  const inMachine = document.getElementById('fd-in-machine');
  const inFinish = document.getElementById('fd-in-finish');
  const inBom = document.getElementById('fd-in-bom');
  const inFullOverride = document.getElementById('fd-in-full-override');
  if (inDesign && document.activeElement !== inDesign && bd.design_hrs != null) inDesign.value = bd.design_hrs;
  if (inMachine && document.activeElement !== inMachine && bd.machine_hrs != null) inMachine.value = bd.machine_hrs;
  if (inFinish && document.activeElement !== inFinish && bd.finish_hrs != null) inFinish.value = bd.finish_hrs;
  if (inBom && document.activeElement !== inBom && bd.bom_usd != null) inBom.value = bd.bom_usd;
  if (inFullOverride && document.activeElement !== inFullOverride) inFullOverride.value = p.full.toFixed(2);

  const tierMap = {
    'FULL': { val: p.full, code: 'FULL', label: 'Full Value' },
    'PARTNER': { val: p.partner, code: 'PARTNER_25', label: 'Partner (-25%)' },
    'FF': { val: p.ff, code: 'FF_50', label: 'F&F Floor (-50%)' },
    'OVERHEAD': { val: p.floor, code: 'OVERHEAD_FLOOR', label: '100% Overhead Recovery' }
  };

  document.querySelectorAll('.tier-btn').forEach(function (btn) {
    const t = btn.dataset.tier;
    const cfg = tierMap[t];
    if (!cfg) return;
    const formatted = fmtUsd(cfg.val, 2);
    btn.dataset.amount = formatted;
    const valSpan = btn.querySelector('span:last-child');
    if (valSpan) valSpan.textContent = formatted;

    const isActive = (p.tier !== 'PILOT_ZERO') && (
      (t === 'FULL' && (p.tier === 'FULL' || p.tier === 'FULL_VALUE')) ||
      (t === 'PARTNER' && (p.tier === 'PARTNER_25' || p.tier === 'PARTNER')) ||
      (t === 'FF' && (p.tier === 'FF_50' || p.tier === 'FF')) ||
      (t === 'OVERHEAD' && (p.tier === 'OVERHEAD_FLOOR' || p.tier === 'OVERHEAD'))
    );
    btn.setAttribute('aria-pressed', String(isActive));
    btn.className = isActive
      ? 'tier-btn p-md rounded bg-primary-container border-2 border-primary text-left flex flex-col gap-xs transition-colors duration-state-change ease-state-change cursor-pointer'
      : 'tier-btn p-md rounded bg-surface border border-outline-variant text-left flex flex-col gap-xs hover:border-outline transition-colors duration-state-change ease-state-change cursor-pointer';
  });

  const isLegacyUntouched = Boolean(s.entity && s.entity !== 'SpatialOps' && Number(s.full_value_usd) === 4800 && !s.quote_breakdown);
  const dueVal = (s.quote_usd != null && Number.isFinite(Number(s.quote_usd)) && !isLegacyUntouched)
    ? Number(s.quote_usd)
    : p.due;

  const totalEl = document.getElementById('active-quote-total');
  if (totalEl) totalEl.textContent = fmtUsd(dueVal, 2);

  const credit = Math.max(0, Math.round((p.full - dueVal) * 100) / 100);
  const creditReadout = document.getElementById('fd-courtesy-credit-readout');
  if (creditReadout) {
    creditReadout.textContent = credit > 0
      ? ('Full Custom Value: ' + fmtUsd(p.full, 2) + '  |  Courtesy / Tier Credit: -' + fmtUsd(credit, 2))
      : ('Full Custom Value: ' + fmtUsd(p.full, 2) + ' (No discount applied)');
  }

  const draftStatusEl = document.getElementById('fd-s03m2-draft-status') || document.getElementById('stage03-draft-rev-label');
  if (draftStatusEl) {
    const isStaged = Boolean(s.gates && s.gates['03-m2'] === 'DRAFT_STAGED');
    if (draftStatusEl.id === 'fd-s03m2-draft-status') {
      if (!isStaged) {
        draftStatusEl.textContent = 'AWAITING PREVIEW & STAGE · ' + rev;
      }
    } else {
      draftStatusEl.textContent = 'DRAFT SAVED · ' + rev;
    }
  }

  const draftEl = document.getElementById('gmail-draft-preview');
  if (draftEl && !(draftEl.dataset && draftEl.dataset.fdStagedDraft === 'true')) {
    const proj = nick ? (nick + ' (' + mid + ')') : mid;
    const creditLine = credit > 0
      ? ('Courtesy / Tier Credit (' + p.tierLabel + '): -' + fmtUsd(credit, 2) + '\n')
      : ('Tier: ' + p.tierLabel + '\n');
    draftEl.textContent =
      'Subject: [' + ent + '] Invoice INV-' + mid + '_' + rev + ' — ' + proj + '\n' +
      'Format: PLAIN_TEXT | Auto-Send: DISABLED\n\n' +
      'Attached: INV-' + mid + '_' + rev + '.pdf\n' +
      'Full Custom Value: ' + fmtUsd(p.full, 2) + '\n' +
      creditLine +
      'Net Amount Due: ' + fmtUsd(dueVal, 2);
  }
}

/* --- Shared Dirty-State Registry, Debounced Draft Autosave & Switch Guard --- */

const FD_DRAFT_STORAGE_PREFIX = 'spatialops_flightdeck_draft_v1::';
const CANONICAL_MATTER_ID_RE = /^MAT-\d{8}-\d{3}$/;
const FD_LOCAL_DEBOUNCE_MS = 300;
const FD_REMOTE_DEBOUNCE_MS = 1500;

function isValidMatterId(mid) {
  return typeof mid === 'string' && CANONICAL_MATTER_ID_RE.test(mid.trim());
}

function fdDraftKey(matterId, stage, target) {
  const mid = String(matterId || activeMatterId() || '').trim();
  const stg = String(stage || '00').trim();
  const tgt = String(target || 'default').trim();
  return FD_DRAFT_STORAGE_PREFIX + mid + '::' + stg + '::' + tgt;
}

function readLocalDraft(matterId, stage, target) {
  const mid = String(matterId || '').trim();
  if (!mid || !target) return null;
  try {
    const raw = window.localStorage.getItem(fdDraftKey(mid, stage, target));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== 'object' || parsed.matter_id !== mid) return null;
    return parsed;
  } catch (_) {
    return null;
  }
}

function writeLocalDraft(matterId, stage, target, value) {
  const mid = String(matterId || '').trim();
  if (!mid || !target) return null;
  const record = {
    matter_id: mid,
    stage: String(stage || '00'),
    target: String(target),
    value: value,
    updated_at: Date.now()
  };
  try {
    window.localStorage.setItem(fdDraftKey(mid, stage, target), JSON.stringify(record));
  } catch (_) {
    console.warn('[flightdeck] failed to write local draft', _);
  }
  return record;
}

function clearLocalDraft(matterId, stage, target) {
  const mid = String(matterId || '').trim();
  if (!mid || !target) return;
  try {
    window.localStorage.removeItem(fdDraftKey(mid, stage, target));
  } catch (_) {
    console.warn('[flightdeck] failed to clear local draft', _);
  }
}

function isDraftNewerThanServer(draft, serverUpdatedAt) {
  if (!draft || typeof draft.updated_at !== 'number') return false;
  if (!serverUpdatedAt) return true;
  const serverMs = typeof serverUpdatedAt === 'number' ? serverUpdatedAt : Date.parse(String(serverUpdatedAt));
  if (isNaN(serverMs)) return true;
  return draft.updated_at > serverMs;
}

function fdUpdateSaveBadge(el, status) {
  if (!el) return;
  const norm = status || 'saved';
  const labels = {
    saved: 'Saved',
    unsaved: 'Unsaved',
    saving: 'Saving...',
    offline: 'Offline draft'
  };
  const label = labels[norm] || 'Saved';
  el.textContent = label;
  el.dataset.saveStatus = norm;
  if (typeof el.setAttribute === 'function') {
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
  }
  el.className = 'fd-save-badge fd-save-badge--' + norm;
}

function fdClearDraftRecoveryBanner(hostEl) {
  if (!hostEl || typeof hostEl.querySelector !== 'function') return;
  const existing = hostEl.querySelector('.fd-draft-banner');
  if (existing && existing.parentElement && typeof existing.parentElement.removeChild === 'function') {
    existing.parentElement.removeChild(existing);
  } else if (existing) {
    existing.hidden = true;
  }
}

function fdShowDraftRecoveryBanner(hostEl, options) {
  if (!hostEl || typeof document === 'undefined' || typeof document.createElement !== 'function') return null;
  const opts = options || {};
  fdClearDraftRecoveryBanner(hostEl);
  const banner = document.createElement('div');
  banner.className = 'fd-draft-banner';
  banner.setAttribute('role', 'status');
  banner.setAttribute('aria-live', 'polite');

  const msg = document.createElement('span');
  msg.className = 'fd-draft-banner-msg';
  const tsText = opts.updatedAt ? new Date(opts.updatedAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
  msg.textContent = opts.message || ('Restored unsynced local draft' + (tsText ? ' (' + tsText + ')' : '') + '.');

  const actions = document.createElement('div');
  actions.className = 'fd-draft-banner-actions';

  const discardBtn = document.createElement('button');
  discardBtn.type = 'button';
  discardBtn.className = 'fd-draft-discard-btn';
  discardBtn.textContent = 'Discard local copy';
  discardBtn.addEventListener('click', function () {
    fdClearDraftRecoveryBanner(hostEl);
    if (typeof opts.onDiscard === 'function') opts.onDiscard();
  });

  const keepBtn = document.createElement('button');
  keepBtn.type = 'button';
  keepBtn.className = 'fd-draft-keep-btn';
  keepBtn.textContent = 'Dismiss';
  keepBtn.addEventListener('click', function () {
    fdClearDraftRecoveryBanner(hostEl);
    if (typeof opts.onKeep === 'function') opts.onKeep();
  });

  actions.appendChild(discardBtn);
  actions.appendChild(keepBtn);
  banner.appendChild(msg);
  banner.appendChild(actions);

  if (opts.insertBefore && opts.insertBefore.parentElement === hostEl && typeof hostEl.insertBefore === 'function') {
    hostEl.insertBefore(banner, opts.insertBefore);
  } else {
    hostEl.appendChild(banner);
  }
  return banner;
}

function fdOpenUnsavedModal(options) {
  const opts = options || {};
  if (typeof document === 'undefined' || !document.body || typeof document.createElement !== 'function') {
    if (typeof opts.onCancel === 'function') opts.onCancel();
    return;
  }

  let backdrop = document.getElementById('fd-unsaved-modal-backdrop');
  if (!backdrop) {
    backdrop = document.createElement('div');
    backdrop.id = 'fd-unsaved-modal-backdrop';
    backdrop.className = 'fd-unsaved-modal-backdrop';
    backdrop.hidden = true;

    const dialog = document.createElement('div');
    dialog.id = 'fd-unsaved-modal';
    dialog.className = 'fd-unsaved-modal';
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    dialog.setAttribute('aria-labelledby', 'fd-unsaved-modal-title');
    dialog.setAttribute('aria-describedby', 'fd-unsaved-modal-desc');

    const titleEl = document.createElement('h2');
    titleEl.id = 'fd-unsaved-modal-title';
    titleEl.className = 'fd-unsaved-modal-title';

    const descEl = document.createElement('p');
    descEl.id = 'fd-unsaved-modal-desc';
    descEl.className = 'fd-unsaved-modal-desc';

    const actionsEl = document.createElement('div');
    actionsEl.className = 'fd-unsaved-modal-actions';

    const cancelBtn = document.createElement('button');
    cancelBtn.type = 'button';
    cancelBtn.id = 'fd-unsaved-cancel-btn';
    cancelBtn.className = 'fd-unsaved-btn fd-unsaved-btn--cancel';
    cancelBtn.textContent = 'Cancel';

    const discardBtn = document.createElement('button');
    discardBtn.type = 'button';
    discardBtn.id = 'fd-unsaved-discard-btn';
    discardBtn.className = 'fd-unsaved-btn fd-unsaved-btn--discard';
    discardBtn.textContent = 'Discard and Switch';

    const saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.id = 'fd-unsaved-save-btn';
    saveBtn.className = 'fd-unsaved-btn fd-unsaved-btn--save';
    saveBtn.textContent = 'Save and Switch';

    actionsEl.appendChild(cancelBtn);
    actionsEl.appendChild(discardBtn);
    actionsEl.appendChild(saveBtn);

    dialog.appendChild(titleEl);
    dialog.appendChild(descEl);
    dialog.appendChild(actionsEl);
    backdrop.appendChild(dialog);
    document.body.appendChild(backdrop);
  }

  const titleEl = document.getElementById('fd-unsaved-modal-title');
  const descEl = document.getElementById('fd-unsaved-modal-desc');
  const cancelBtn = document.getElementById('fd-unsaved-cancel-btn');
  const discardBtn = document.getElementById('fd-unsaved-discard-btn');
  const saveBtn = document.getElementById('fd-unsaved-save-btn');
  const prevFocus = document.activeElement;

  if (titleEl) titleEl.textContent = opts.title || 'Unsaved changes';
  if (descEl) descEl.textContent = opts.message || 'You have unsynced edits. Choose whether to save or discard them before switching.';
  if (saveBtn) {
    saveBtn.disabled = false;
    saveBtn.textContent = opts.saveLabel || 'Save and Switch';
  }
  if (discardBtn) {
    discardBtn.disabled = false;
    discardBtn.textContent = opts.discardLabel || 'Discard and Switch';
  }
  if (cancelBtn) {
    cancelBtn.disabled = false;
    cancelBtn.textContent = opts.cancelLabel || 'Cancel';
  }

  function closeModal(restoreFocus) {
    backdrop.hidden = true;
    if (typeof document.removeEventListener === 'function') {
      document.removeEventListener('keydown', onKeyDown);
    }
    if (restoreFocus && prevFocus && typeof prevFocus.focus === 'function') {
      prevFocus.focus();
    }
  }

  function onKeyDown(e) {
    if (backdrop.hidden) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      closeModal(true);
      if (typeof opts.onCancel === 'function') opts.onCancel();
      return;
    }
    if (e.key === 'Tab') {
      const focusables = [cancelBtn, discardBtn, saveBtn].filter(Boolean);
      if (!focusables.length) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    }
  }

  backdrop.onclick = function (e) {
    if (e.target === backdrop) {
      closeModal(true);
      if (typeof opts.onCancel === 'function') opts.onCancel();
    }
  };
  if (cancelBtn) {
    cancelBtn.onclick = function () {
      closeModal(true);
      if (typeof opts.onCancel === 'function') opts.onCancel();
    };
  }
  if (discardBtn) {
    discardBtn.onclick = function () {
      closeModal(false);
      if (typeof opts.onDiscardAndSwitch === 'function') opts.onDiscardAndSwitch();
    };
  }
  if (saveBtn) {
    saveBtn.onclick = function () {
      saveBtn.disabled = true;
      if (discardBtn) discardBtn.disabled = true;
      if (cancelBtn) cancelBtn.disabled = true;
      saveBtn.textContent = 'Saving...';
      Promise.resolve()
        .then(function () {
          return typeof opts.onSaveAndSwitch === 'function' ? opts.onSaveAndSwitch() : true;
        })
        .then(function (ok) {
          if (ok === false) {
            saveBtn.disabled = false;
            if (discardBtn) discardBtn.disabled = false;
            if (cancelBtn) cancelBtn.disabled = false;
            saveBtn.textContent = opts.saveLabel || 'Save and Switch';
            return;
          }
          closeModal(false);
        })
        .catch(function () {
          saveBtn.disabled = false;
          if (discardBtn) discardBtn.disabled = false;
          if (cancelBtn) cancelBtn.disabled = false;
          saveBtn.textContent = opts.saveLabel || 'Save and Switch';
        });
    };
  }

  backdrop.hidden = false;
  if (typeof document.addEventListener === 'function') {
    document.addEventListener('keydown', onKeyDown);
  }
  if (saveBtn && typeof saveBtn.focus === 'function') {
    saveBtn.focus();
  }
}

(function initDirtyStateRegistry() {
  if (typeof window === 'undefined') return;
  if (window.fdDirtyRegistry) return;

  const editors = new Map();
  let unloadListenerBound = false;

  function onBeforeUnload(e) {
    if (!hasDirtyEditors(activeMatterId())) return undefined;
    if (e && typeof e.preventDefault === 'function') {
      e.preventDefault();
    }
    if (e) {
      e.returnValue = '';
    }
    return '';
  }

  function ensureUnloadListener() {
    if (unloadListenerBound || window.__fdBeforeUnloadBound) return;
    if (typeof window.addEventListener === 'function') {
      window.__fdBeforeUnloadBound = true;
      window.addEventListener('beforeunload', onBeforeUnload);
      unloadListenerBound = true;
    }
  }

  function getDirtyEditors(matterId) {
    const filterMid = matterId != null ? String(matterId) : null;
    const out = [];
    editors.forEach(function (entry) {
      if (!entry.dirty) return;
      const entryMid = entry.matterId || entry.getMatterId();
      if (filterMid && entryMid && entryMid !== filterMid) return;
      out.push(entry);
    });
    return out;
  }

  function hasDirtyEditors(matterId) {
    return getDirtyEditors(matterId).length > 0;
  }

  function isEditorDirty(id) {
    const entry = editors.get(id);
    return Boolean(entry && entry.dirty);
  }

  function cancelAllTimers() {
    editors.forEach(function (entry) {
      clearTimeout(entry.localTimer);
      clearTimeout(entry.remoteTimer);
      entry.localTimer = null;
      entry.remoteTimer = null;
    });
  }

  function flushAllDirty(matterId) {
    const dirtyList = getDirtyEditors(matterId);
    if (!dirtyList.length) return Promise.resolve(true);
    return Promise.all(
      dirtyList.map(function (entry) {
        return entry.handle.flushSave();
      })
    ).then(function (results) {
      return results.every(Boolean);
    });
  }

  function discardAllDirty(matterId) {
    const dirtyList = getDirtyEditors(matterId);
    dirtyList.forEach(function (entry) {
      entry.handle.discard();
    });
  }

  function register(config) {
    const cfg = config || {};
    const id = String(cfg.id || ('editor-' + editors.size));
    const localMs = typeof cfg.localDebounceMs === 'number' ? cfg.localDebounceMs : FD_LOCAL_DEBOUNCE_MS;
    const remoteMs = typeof cfg.remoteDebounceMs === 'number' ? cfg.remoteDebounceMs : FD_REMOTE_DEBOUNCE_MS;

    const entry = {
      id: id,
      label: cfg.label || id,
      stage: String(cfg.stage || '00'),
      getMatterId: typeof cfg.getMatterId === 'function' ? cfg.getMatterId : activeMatterId,
      getTarget: typeof cfg.getTarget === 'function' ? cfg.getTarget : function () { return cfg.target || 'default'; },
      getBadgeEl: typeof cfg.getBadgeEl === 'function' ? cfg.getBadgeEl : function () { return cfg.badgeEl || null; },
      saveNow: typeof cfg.saveNow === 'function' ? cfg.saveNow : function () { return Promise.resolve(true); },
      onDiscard: typeof cfg.onDiscard === 'function' ? cfg.onDiscard : null,
      dirty: false,
      status: 'saved',
      matterId: null,
      target: null,
      localTimer: null,
      remoteTimer: null,
      handle: null
    };

    function setStatus(status) {
      entry.status = status;
      fdUpdateSaveBadge(entry.getBadgeEl(), status);
    }

    function cancelTimers() {
      clearTimeout(entry.localTimer);
      clearTimeout(entry.remoteTimer);
      entry.localTimer = null;
      entry.remoteTimer = null;
    }

    function markDirty(value, opts) {
      const o = opts || {};
      const mid = entry.getMatterId();
      const target = entry.getTarget();
      if (!mid || !target) return;
      ensureUnloadListener();
      entry.dirty = true;
      entry.matterId = mid;
      entry.target = target;
      setStatus(o.status || 'unsaved');

      clearTimeout(entry.localTimer);
      entry.localTimer = setTimeout(function () {
        entry.localTimer = null;
        if (!entry.dirty) return;
        writeLocalDraft(mid, entry.stage, target, value);
      }, localMs);

      clearTimeout(entry.remoteTimer);
      if (!o.skipRemote) {
        entry.remoteTimer = setTimeout(function () {
          entry.remoteTimer = null;
          if (!entry.dirty) return;
          if (entry.getMatterId() !== mid || entry.getTarget() !== target) return;
          handle.flushSave();
        }, remoteMs);
      }
    }

    function markClean(opts) {
      const o = opts || {};
      const mid = o.matterId || entry.matterId || entry.getMatterId();
      const target = o.target || entry.target || entry.getTarget();
      cancelTimers();
      entry.dirty = false;
      if (!o.keepDraft && mid && target) {
        clearLocalDraft(mid, entry.stage, target);
      }
      setStatus(o.status || 'saved');
    }

    function flushSave() {
      cancelTimers();
      setStatus('saving');
      return Promise.resolve()
        .then(function () {
          return entry.saveNow();
        })
        .then(function (ok) {
          if (ok) {
            return true;
          }
          setStatus('offline');
          return false;
        })
        .catch(function () {
          setStatus('offline');
          return false;
        });
    }

    function discard() {
      const mid = entry.matterId || entry.getMatterId();
      const target = entry.target || entry.getTarget();
      cancelTimers();
      entry.dirty = false;
      if (mid && target) {
        clearLocalDraft(mid, entry.stage, target);
      }
      setStatus('saved');
      if (entry.onDiscard) {
        entry.onDiscard();
      }
    }

    const handle = {
      id: id,
      markDirty: markDirty,
      markClean: markClean,
      setStatus: setStatus,
      cancelTimers: cancelTimers,
      flushSave: flushSave,
      discard: discard,
      isDirty: function () { return entry.dirty; }
    };
    entry.handle = handle;
    editors.set(id, entry);
    setStatus('saved');
    return handle;
  }

  window.fdDirtyRegistry = {
    register: register,
    getDirtyEditors: getDirtyEditors,
    hasDirtyEditors: hasDirtyEditors,
    isEditorDirty: isEditorDirty,
    cancelAllTimers: cancelAllTimers,
    flushAllDirty: flushAllDirty,
    discardAllDirty: discardAllDirty,
    _onBeforeUnload: onBeforeUnload
  };
})();

const FD_FOCUSABLE_SELECTOR = [
  'a[href]',
  'area[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])'
].join(', ');

function getFocusableElements(container) {
  if (!container) return [];
  return Array.from(container.querySelectorAll(FD_FOCUSABLE_SELECTOR)).filter(function (el) {
    if (el.hidden || el.closest('[hidden]') || el.getAttribute('aria-hidden') === 'true') return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    return true;
  });
}

function createAccessibleDialog(modal, options) {
  const opts = options || {};
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  if (opts.labelledBy) {
    modal.setAttribute('aria-labelledby', opts.labelledBy);
  }
  if (!modal.hasAttribute('tabindex')) {
    modal.setAttribute('tabindex', '-1');
  }

  let openerEl = null;

  function resolveInitialFocus() {
    if (typeof opts.initialFocus === 'function') return opts.initialFocus();
    if (typeof opts.initialFocus === 'string') return modal.querySelector(opts.initialFocus);
    if (opts.initialFocus && typeof opts.initialFocus.focus === 'function') return opts.initialFocus;
    const focusables = getFocusableElements(modal);
    return focusables[0] || modal;
  }

  function close(closeOpts) {
    if (modal.hidden) return;
    modal.hidden = true;
    const restore = !closeOpts || closeOpts.restoreFocus !== false;
    if (typeof opts.onClose === 'function') {
      opts.onClose();
    }
    const targetOpener = openerEl;
    openerEl = null;
    if (restore && targetOpener && typeof targetOpener.focus === 'function' && document.contains(targetOpener)) {
      targetOpener.focus();
    }
  }

  function open(triggerEl) {
    openerEl = triggerEl || document.activeElement;
    modal.hidden = false;
    const target = resolveInitialFocus();
    if (target && typeof target.focus === 'function') {
      target.focus();
    }
  }

  document.addEventListener('keydown', function (e) {
    if (modal.hidden) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      close({ restoreFocus: true });
      return;
    }
    if (e.key === 'Tab') {
      const focusables = getFocusableElements(modal);
      if (!focusables.length) {
        e.preventDefault();
        modal.focus();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      const active = document.activeElement;
      if (e.shiftKey) {
        if (active === first || !modal.contains(active)) {
          e.preventDefault();
          last.focus();
        }
      } else {
        if (active === last || !modal.contains(active)) {
          e.preventDefault();
          first.focus();
        }
      }
    }
  });

  return { open: open, close: close };
}

function wireDisclosureDropdown(trigger, panel, options) {
  const opts = options || {};
  trigger.setAttribute('aria-haspopup', 'true');
  if (panel.id) {
    trigger.setAttribute('aria-controls', panel.id);
  }
  trigger.setAttribute('aria-expanded', String(!panel.hidden));

  function isOpen() {
    return !panel.hidden;
  }

  function close(closeOpts) {
    if (panel.hidden) {
      trigger.setAttribute('aria-expanded', 'false');
      return;
    }
    panel.hidden = true;
    trigger.setAttribute('aria-expanded', 'false');
    if (typeof opts.onClose === 'function') {
      opts.onClose();
    }
    if (closeOpts && closeOpts.restoreFocus && typeof trigger.focus === 'function') {
      trigger.focus();
    }
  }

  function open() {
    panel.hidden = false;
    trigger.setAttribute('aria-expanded', 'true');
    if (typeof opts.onOpen === 'function') {
      opts.onOpen();
    }
  }

  function toggle() {
    if (isOpen()) {
      close({ restoreFocus: false });
    } else {
      open();
    }
  }

  trigger.addEventListener('click', function (e) {
    e.stopPropagation();
    toggle();
  });

  document.addEventListener('click', function (e) {
    if (panel.hidden) return;
    if (!trigger.contains(e.target) && !panel.contains(e.target)) {
      close({ restoreFocus: false });
    }
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !panel.hidden) {
      e.preventDefault();
      close({ restoreFocus: true });
    }
  });

  return { open: open, close: close, toggle: toggle, isOpen: isOpen };
}

function initAccessibleTablists(root) {
  const scope = root || document;
  scope.querySelectorAll('[role="tablist"]').forEach(function (tablist) {
    if (tablist.dataset.fdTablistInit === 'true') return;
    tablist.dataset.fdTablistInit = 'true';

    const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
    if (!tabs.length) return;

    function resolvePanelId(tab) {
      const existing = tab.getAttribute('aria-controls');
      if (existing) return existing;
      const key = tab.dataset.tab;
      if (!key) return '';
      const candidates = ['panel-' + key, 'intake-panel-' + key];
      for (let i = 0; i < candidates.length; i++) {
        if (document.getElementById(candidates[i])) {
          tab.setAttribute('aria-controls', candidates[i]);
          return candidates[i];
        }
      }
      return '';
    }

    tabs.forEach(resolvePanelId);

    function syncTablistState(activeTab, syncPanels) {
      tabs.forEach(function (t) {
        const isActive = t === activeTab;
        t.setAttribute('aria-selected', String(isActive));
        t.setAttribute('tabindex', isActive ? '0' : '-1');
        if (syncPanels) {
          const panelId = t.getAttribute('aria-controls');
          const panelEl = panelId ? document.getElementById(panelId) : null;
          if (panelEl) {
            panelEl.hidden = !isActive;
          }
        }
      });
    }

    const initialTab = tabs.find(function (t) { return t.getAttribute('aria-selected') === 'true'; }) || tabs[0];
    syncTablistState(initialTab, false);

    tabs.forEach(function (tab, idx) {
      tab.addEventListener('click', function () {
        syncTablistState(tab, true);
      });

      tab.addEventListener('keydown', function (e) {
        let nextIdx = -1;
        if (e.key === 'ArrowRight') {
          nextIdx = (idx + 1) % tabs.length;
        } else if (e.key === 'ArrowLeft') {
          nextIdx = (idx - 1 + tabs.length) % tabs.length;
        } else if (e.key === 'Home') {
          nextIdx = 0;
        } else if (e.key === 'End') {
          nextIdx = tabs.length - 1;
        } else {
          return;
        }

        e.preventDefault();
        const targetTab = tabs[nextIdx];
        syncTablistState(targetTab, false);
        targetTab.focus();
        targetTab.click();
      });
    });
  });
}

if (typeof window !== 'undefined' && window) {
  window.getActiveTenantId = getActiveTenantId;
  window.setActiveTenantId = setActiveTenantId;
  window.getTenantStorageKey = getTenantStorageKey;
  window.clearTenantState = clearTenantState;
  window.switchTenant = switchTenant;
  window.generateIdempotencyKey = generateIdempotencyKey;
  window.getPendingMutationCount = getPendingMutationCount;
  window.replayOfflineQueue = replayOfflineQueue;
  window.registerFlightdeckServiceWorker = registerFlightdeckServiceWorker;

  if (typeof window.addEventListener === 'function' && !window.__fdOfflineListenersBound) {
    window.__fdOfflineListenersBound = true;
    window.addEventListener('online', function () {
      notifySyncStatusChange();
      flushOfflineQueue();
      replayOfflineQueue();
    });
    window.addEventListener('offline', function () {
      notifySyncStatusChange();
    });
  }
  registerFlightdeckServiceWorker();
}

