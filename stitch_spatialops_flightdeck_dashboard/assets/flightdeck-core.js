/* Auto-split from flightdeck-nav.js — SpatialOps, LLC Flightdeck */
'use strict';
const LEGACY_STORAGE_KEY = 'spatialops_flightdeck_state_v1';
const STORAGE_KEY_PREFIX = 'flightdeck_state_v2:';
const DRAFT_STORAGE_PREFIX = 'spatialops_flightdeck_draft_v1:';
const FD_DRAFT_STORAGE_PREFIX = 'spatialops_flightdeck_draft_v1::';
const BRAND_ACTIVE_TENANT_KEY = 'flightdeck_active_tenant_v1';
const BRAND_ACTIVE_TENANT_PREFIX = 'flightdeck_active_tenant_';
const TENANT_STORAGE_KEY = 'spatialops_flightdeck_tenant_v1';
const TENANT_SLUG_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const _SUBDOMAIN_RE = /^([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)\.fieldit\.app$/;
const BRAND_DRAFT_KEY = 'flightdeck_brand_draft_v1';
const BRAND_DRAFT_PREFIX = 'flightdeck_brand_draft_';
const OFFLINE_DB_PREFIX = 'flightdeck_offline_v1:';
const OFFLINE_STORE_NAME = 'mutations';
const OFFLINE_DB_VERSION = 1;
const OUTBOX_STORAGE_KEY = 'spatialops_flightdeck_outbox_v1';
const SYNC_META_STORAGE_KEY = 'spatialops_flightdeck_sync_meta_v1';
const OUTBOX_BASE_BACKOFF_MS = 1000;
const OUTBOX_MAX_BACKOFF_MS = 30000;
const OUTBOX_MAX_AUTO_RETRIES = 5;
const _syncBadgeListeners = [];
let _activeTenantId = '';
let _inMemoryState = null;
let _idemSeq = 0;
let _replayingQueue = false;
let _outboxSeq = 0;
const _inFlightFlush = {};
const _inFlightEntryId = {};
const _activeSyncing = {};
const _retryTimers = {};
const _syncStatusListeners = [];
const _inFlightReadMap = {};
const _bootSyncPromises = {};
const _readCacheInvalidationListeners = [];
const _idbQueueCache = Object.create(null);
const _authPausedByTenant = Object.create(null);
function _emptyIdbCounts() { return { pending: 0, authPaused: 0, failed: 0, conflict: 0, total: 0 }; }
function _getIdbQueueCounts(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 return (tid && _idbQueueCache[tid]) ? _idbQueueCache[tid] : _emptyIdbCounts();
}
function _summarizeIdbItems(items, tid) {
 let pending = 0, authPaused = 0, failed = 0, conflict = 0;
 (Array.isArray(items) ? items : []).forEach((it) => {
  if (!it || typeof it !== 'object') return;
  if (it.status === 'failed') failed += 1;
  else {
   pending += 1;
   if (it.status === 'conflict') conflict += 1;
   else if (it.status === 'auth_paused' || (tid && _authPausedByTenant[tid])) authPaused += 1;
  }
 });
 return { pending, authPaused, failed, conflict, total: pending + failed };
}
function _isQuotaError(e) {
 return Boolean(e && (e.name === 'QuotaExceededError' || e.name === 'NS_ERROR_DOM_QUOTA_REACHED' || e.code === 22 || e.code === 1014 || /quota/i.test(String(e.message || ''))));
}
function _showBodyToast(msg, tone, opts) {
 if (typeof showToast === 'function' && typeof document !== 'undefined' && document && document.body) showToast(msg, tone, opts);
}
function _notifyStorageQuota(ctx, err) {
 const msg = 'Device storage full (' + ctx + ') — free browser storage and retry.';
 console.warn('[fd] quota:', ctx, err);
 _showBodyToast(msg, 'error', { persist: true });
 return msg;
}
function _setIdbQueueCounts(tid, counts) {
 if (!tid) return;
 _idbQueueCache[tid] = counts || _emptyIdbCounts();
 if (typeof emitSyncStatusChange === 'function') emitSyncStatusChange();
}
function _closeIdb(db) {
 if (db && typeof db.close === 'function') {
  try { db.close(); } catch (e) { console.warn('[fd] db.close:', e); }
 }
}
function normalizeTenantId(tenantId) {
 if (tenantId == null) return '';
 return String(tenantId).trim();
}
function _safeLocalStorage() {
 try {
  return (typeof window !== 'undefined' && window && window.localStorage) || (typeof localStorage !== 'undefined' ? localStorage : null);
 } catch (err) { console.warn('[fd]', err); return null; }
}
function _isPrimaryOfflineHost(host) {
 return /^(?:(?:flightdeck|fd)\.spatialops\.llc|localhost|127\.0\.0\.1)$/.test(host);
}
function getActiveTenantId() {
 if (_activeTenantId) return _activeTenantId;
 if (typeof window !== 'undefined' && window) {
  if (typeof window.__FLIGHTDECK_TENANT_ID__ === 'string' && window.__FLIGHTDECK_TENANT_ID__.trim()) return window.__FLIGHTDECK_TENANT_ID__.trim();
  if (typeof window.FLIGHTDECK_TENANT_ID === 'string' && window.FLIGHTDECK_TENANT_ID.trim()) return window.FLIGHTDECK_TENANT_ID.trim();
 }
 if (typeof document !== 'undefined' && document) {
  const ds = document.documentElement && document.documentElement.dataset;
  if (ds) {
   if (ds.tenantId) { const t = normalizeTenantId(ds.tenantId); if (t) return t; }
   if (ds.tenantSlug) { const t = normalizeTenantId(ds.tenantSlug).toLowerCase(); if (t) return t; }
  }
  if (typeof document.querySelector === 'function') {
   try {
    const meta = document.querySelector('meta[name="flightdeck-tenant-id"]');
    if (meta && typeof meta.getAttribute === 'function') {
     const t = normalizeTenantId(meta.getAttribute('content'));
     if (t) return t;
    }
   } catch (err) { console.warn('[fd]', err); }
  }
 }
 let host = '';
 if (typeof window !== 'undefined' && window && window.location && window.location.hostname) {
  try {
   host = String(window.location.hostname).toLowerCase();
   const m = host.match(_SUBDOMAIN_RE);
   if (m && m[1]) return m[1];
  } catch (err) { console.warn('[fd]', err); }
 }
 const ls = _safeLocalStorage();
 if (ls && typeof ls.getItem === 'function') {
  try {
   const stored = normalizeTenantId(ls.getItem(TENANT_STORAGE_KEY)).toLowerCase();
   if (stored && TENANT_SLUG_RE.test(stored)) return stored;
  } catch (err) { console.warn('[fd]', err); }
 }
 if (isBrowserOffline() && _isPrimaryOfflineHost(host)) return 'internal';
 return '';
}
function setActiveTenantId(tenantId) {
 const nextTid = normalizeTenantId(tenantId);
 if (nextTid !== _activeTenantId) {
  _inMemoryState = null;
  invalidateMatterReadCache('');
 }
 _activeTenantId = nextTid;
 const ls = _safeLocalStorage();
 if (ls) {
  try {
   if (nextTid) ls.setItem(TENANT_STORAGE_KEY, nextTid);
   else ls.removeItem(TENANT_STORAGE_KEY);
  } catch (err) { console.warn('[fd]', err); }
 }
 if (nextTid && typeof refreshIdbQueueCache === 'function') refreshIdbQueueCache(nextTid);
 return _activeTenantId;
}
function getTenantStorageKey(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid) return null;
 return STORAGE_KEY_PREFIX + tid;
}
function getTenantOutboxStorageKey(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 return tid ? (OUTBOX_STORAGE_KEY + ':' + tid) : OUTBOX_STORAGE_KEY;
}
function getTenantSyncMetaStorageKey(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 return tid ? (SYNC_META_STORAGE_KEY + ':' + tid) : SYNC_META_STORAGE_KEY;
}
function hydrateTenantOnBoot() {
 const reqTid = getRequestTenantId();
 const syncTid = getActiveTenantId() || (reqTid !== 'internal' ? reqTid : '');
 if (syncTid) { setActiveTenantId(syncTid); return Promise.resolve(syncTid); }
 try {
  const sess = typeof getAuthSession === 'function' ? getAuthSession() : null;
  let sessTid = normalizeTenantId(sess && (sess.tenant_id || sess.tenant_slug || ''));
  if (sessTid === 'spatialops-internal') sessTid = 'internal';
  if (sessTid) { setActiveTenantId(sessTid); return Promise.resolve(sessTid); }
 } catch (err) { console.warn('[fd]', err); }
 if (isBrowserOffline() || typeof fetch !== 'function' || typeof fetchWhoAmI !== 'function') return Promise.resolve('');
 return fetchWhoAmI().then(getActiveTenantId, (err) => { console.warn('[fd]', err); return getActiveTenantId(); });
}
function getIndexedDBRef() {
 try {
  return (typeof window !== 'undefined' && window && window.indexedDB) || (typeof indexedDB !== 'undefined' ? indexedDB : null);
 } catch (err) { console.warn('[fd]', err); return null; }
}
function isBrowserOffline() {
 try {
  if (typeof window !== 'undefined' && window && window.navigator && window.navigator.onLine === false) return true;
  return typeof navigator !== 'undefined' && navigator !== null && navigator.onLine === false;
 } catch (err) { console.warn('[fd]', err); return false; }
}
function _emitFdEvent(type, detail) {
 try {
  if (typeof window !== 'undefined' && window && typeof window.dispatchEvent === 'function') {
   window.dispatchEvent(typeof CustomEvent === 'function' ? new CustomEvent(type, { detail }) : { type, detail });
  }
 } catch (err) { console.warn('[fd]', err); }
}
function emitQueueUpdatedEvent(tenantId, count) {
 _emitFdEvent('flightdeck:queue-updated', { tenantId: tenantId || '', count: Number(count) || 0 });
}
function emitQueueDropEvent(tenantId, status, item) {
 _emitFdEvent('flightdeck:queue-dropped', { tenantId: tenantId || '', status: Number(status) || 0, url: (item && item.url) || '', method: (item && item.method) || 'POST', idempotencyKey: (item && item.idempotencyKey) || '' });
}
function emitAuthRequiredEvent(status, url) {
 _emitFdEvent('flightdeck:auth-required', { status, url: url || '' });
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
function _idbTx(db, fn) {
 return new Promise((resolve, reject) => {
  let done = false, res;
  const ok = (v) => { if (!done) { done = true; _closeIdb(db); resolve(v); } };
  const fail = (e, fb) => { if (!done) { done = true; _closeIdb(db); reject(e || new Error(fb)); } };
  try {
   const tx = db.transaction(OFFLINE_STORE_NAME, 'readwrite');
   const hasTx = Boolean(tx && 'oncomplete' in tx);
   if (hasTx) {
    tx.oncomplete = () => ok(res);
    tx.onabort = () => fail(tx.error, 'IndexedDB transaction aborted');
    tx.onerror = () => fail(tx.error, 'IndexedDB transaction failed');
   }
   fn(tx.objectStore(OFFLINE_STORE_NAME), (v) => { res = v; if (!hasTx) ok(v); }, fail, hasTx ? tx : null, ok);
  } catch (err) { fail(err, 'IndexedDB transaction failed'); }
 });
}
function enqueueOfflineMutation(record, tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid) return Promise.reject(new Error('Tenant ID required for offline queue'));
 const item = Object.assign({ status: 'pending' }, record, { tenant_id: tid, createdAt: Date.now() });
 return openOfflineQueueDb(tid).then((db) => _idbTx(db, (store, setRes, fail) => {
  const req = store.add(item);
  req.onsuccess = () => setRes(Object.assign({}, item, { id: req.result }));
  req.onerror = () => fail(req.error, 'IndexedDB add failed');
 })).then((saved) => refreshIdbQueueCache(tid).then((c) => {
  emitQueueUpdatedEvent(tid, c.pending);
  return saved;
 }));
}
function updateOfflineMutation(record, tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid || !record || record.id == null || !getIndexedDBRef()) return Promise.resolve(record || null);
 const next = Object.assign({}, record, { tenant_id: tid });
 return openOfflineQueueDb(tid).then((db) => _idbTx(db, (store, setRes, fail, tx, ok) => {
  if (typeof store.put === 'function') {
   const req = store.put(next);
   req.onsuccess = () => setRes(next);
   req.onerror = () => fail(req.error, 'IndexedDB put failed');
  } else {
   let savedRec = next, addDone = false;
   if (tx) tx.oncomplete = () => { if (addDone) ok(savedRec); };
   const delReq = store.delete(next.id);
   delReq.onsuccess = () => {
    const addReq = store.add(Object.assign({}, next, { _fifoOrder: next._fifoOrder != null ? next._fifoOrder : next.id }));
    addReq.onsuccess = () => { addDone = true; savedRec = Object.assign({}, next, { id: addReq.result }); setRes(savedRec); };
    addReq.onerror = () => fail(addReq.error, 'IndexedDB add failed');
   };
   delReq.onerror = () => fail(delReq.error, 'IndexedDB delete failed');
  }
 })).then((saved) => refreshIdbQueueCache(tid).then((c) => {
  emitQueueUpdatedEvent(tid, c.pending);
  return saved;
 }));
}
function readOfflineMutations(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid || !getIndexedDBRef()) return Promise.resolve([]);
 return openOfflineQueueDb(tid).then((db) => new Promise((resolve, reject) => {
  try {
   const getReq = db.transaction(OFFLINE_STORE_NAME, 'readonly').objectStore(OFFLINE_STORE_NAME).getAll();
   getReq.onsuccess = () => {
    const items = Array.isArray(getReq.result) ? getReq.result.slice() : [];
    items.sort((a, b) => {
     const ak = a._fifoOrder != null ? Number(a._fifoOrder) : (Number(a.id) || 0);
     const bk = b._fifoOrder != null ? Number(b._fifoOrder) : (Number(b.id) || 0);
     return ak - bk || (Number(a.id) || 0) - (Number(b.id) || 0);
    });
    _closeIdb(db);
    resolve(items);
   };
   getReq.onerror = () => { _closeIdb(db); reject(getReq.error || new Error('IndexedDB getAll failed')); };
  } catch (err) { _closeIdb(db); reject(err); }
 })).catch((err) => { console.warn('[fd] readOfflineMutations:', err); return []; });
}
function refreshIdbQueueCache(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid || !getIndexedDBRef()) {
  if (tid) _setIdbQueueCounts(tid, _emptyIdbCounts());
  return Promise.resolve(_emptyIdbCounts());
 }
 return readOfflineMutations(tid).then((items) => {
  const counts = _summarizeIdbItems(items, tid);
  _setIdbQueueCounts(tid, counts);
  return counts;
 });
}
function deleteOfflineMutation(id, tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid || !getIndexedDBRef()) return Promise.resolve();
 return openOfflineQueueDb(tid).then((db) => _idbTx(db, (store, setRes, fail) => {
  const req = store.delete(id);
  req.onsuccess = () => setRes();
  req.onerror = () => fail(req.error, 'IndexedDB delete failed');
 })).then(() => refreshIdbQueueCache(tid));
}
function clearOfflineQueue(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 const idb = getIndexedDBRef();
 if (tid) { delete _authPausedByTenant[tid]; _setIdbQueueCounts(tid, _emptyIdbCounts()); }
 if (!tid || !idb) { emitQueueUpdatedEvent(tid, 0); return Promise.resolve(); }
 const dbName = OFFLINE_DB_PREFIX + tid;
 return openOfflineQueueDb(tid).then((db) => new Promise((resolve) => {
  try {
   const req = db.transaction(OFFLINE_STORE_NAME, 'readwrite').objectStore(OFFLINE_STORE_NAME).clear();
   req.onsuccess = () => { _closeIdb(db); resolve(); };
   req.onerror = () => { _closeIdb(db); resolve(); };
  } catch (err) { console.warn('[fd] clearOfflineQueue:', err); _closeIdb(db); resolve(); }
 })).catch((err) => { console.warn('[fd] clearOfflineQueue open:', err); })
  .then(() => typeof idb.deleteDatabase === 'function' ? new Promise((resolve) => {
   try {
    const d = idb.deleteDatabase(dbName);
    d.onsuccess = d.onerror = d.onblocked = () => resolve();
   } catch (err) { console.warn('[fd] deleteDatabase:', err); resolve(); }
  }) : undefined)
  .then(() => { _setIdbQueueCounts(tid, _emptyIdbCounts()); emitQueueUpdatedEvent(tid, 0); });
}
function getPendingMutationCount(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid || !getIndexedDBRef()) return Promise.resolve(0);
 return readOfflineMutations(tid).then((items) => {
  const counts = _summarizeIdbItems(items, tid);
  _idbQueueCache[tid] = counts;
  return counts.pending;
 });
}
function generateIdempotencyKey() {
 try {
  if (typeof crypto !== 'undefined' && crypto && typeof crypto.randomUUID === 'function') {
   return 'fd-' + crypto.randomUUID();
  }
 } catch (err) {
  console.warn('[flightdeck]', err);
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
const _AUTH_401_MSG = 'Session expired — sign in or enter an API token. Unsynced local changes are preserved.';
const _TMA_401_MSG = 'Telegram session expired. Reopen FlightDeck from Telegram — unsynced local changes are preserved.';
function _stripStaleAuthHeaders(headers) {
 const clean = normalizeRequestHeaders(headers);
 Object.keys(clean).forEach((k) => {
  const l = String(k).toLowerCase();
  if (l === 'authorization' || l === 'x-flightdeck-token' || l === 'x-telegram-init-data') delete clean[k];
 });
 return clean;
}
function clearTenantState(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 _inMemoryState = null;
 try {
  const ls = _safeLocalStorage();
  if (ls) {
   [LEGACY_STORAGE_KEY, OUTBOX_STORAGE_KEY, SYNC_META_STORAGE_KEY, BRAND_ACTIVE_TENANT_KEY, TENANT_STORAGE_KEY, BRAND_DRAFT_KEY]
    .concat(tid ? [STORAGE_KEY_PREFIX + tid, getTenantOutboxStorageKey(tid), getTenantSyncMetaStorageKey(tid)] : [])
    .forEach((k) => ls.removeItem(k));
   const keys = (typeof ls.length === 'number' && typeof ls.key === 'function')
    ? Array.from({ length: ls.length }, (_, i) => ls.key(i))
    : Object.keys(ls);
   keys.forEach((k) => {
    if (k && (k.startsWith(DRAFT_STORAGE_PREFIX) || k.startsWith(FD_DRAFT_STORAGE_PREFIX) || k.startsWith(BRAND_DRAFT_PREFIX) || k.startsWith(BRAND_ACTIVE_TENANT_PREFIX))) ls.removeItem(k);
   });
  }
 } catch (err) { console.warn('[fd]', err); }
 try {
  const nav = (typeof navigator !== 'undefined' && navigator) || (typeof window !== 'undefined' && window ? window.navigator : null);
  if (nav && nav.serviceWorker && nav.serviceWorker.controller && typeof nav.serviceWorker.controller.postMessage === 'function') {
   nav.serviceWorker.controller.postMessage({ type: 'CLEAR_TENANT_CACHE', tenantId: tid });
  }
 } catch (err) { console.warn('[fd]', err); }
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
function _parseJsonStringSafe(raw) {
 if (typeof raw !== 'string') return null;
 const trimmed = raw.trim();
 if (!trimmed || (trimmed[0] !== '{' && trimmed[0] !== '[')) return null;
 try {
  const parsed = JSON.parse(trimmed);
  return parsed && typeof parsed === 'object' ? parsed : null;
 } catch (err) {
  console.warn('[flightdeck]', err);
  return null;
 }
}
function _extractOfflineMutationMatterId(item, parsedData) {
 if (parsedData && typeof parsedData === 'object') {
  if (parsedData.server_state && typeof parsedData.server_state.matter_id === 'string' && parsedData.server_state.matter_id.trim()) {
   return parsedData.server_state.matter_id.trim();
  }
  if (typeof parsedData.matter_id === 'string' && parsedData.matter_id.trim()) {
   return parsedData.matter_id.trim();
  }
 }
 const bodyObj = item && typeof item.body === 'string' ? _parseJsonStringSafe(item.body) : null;
 if (bodyObj && typeof bodyObj.matter_id === 'string' && bodyObj.matter_id.trim()) {
  return bodyObj.matter_id.trim();
 }
 const urlStr = item && typeof item.url === 'string' ? item.url : '';
 if (urlStr) {
  const qMatch = urlStr.match(/[?&](?:matter_id|matter)=([^&#]+)/);
  if (qMatch && qMatch[1]) {
   try {
    return decodeURIComponent(qMatch[1]).trim();
   } catch (err) {
    console.warn('[flightdeck]', err);
    return qMatch[1].trim();
   }
  }
  const pMatch = urlStr.match(/\/api\/matters\/(MAT-[^/?#]+)/);
  if (pMatch && pMatch[1]) {
   return pMatch[1].trim();
  }
 }
 return '';
}
function _clearOfflineMutationsForMatter(matterId, linkedMutationId, tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid || !getIndexedDBRef()) {
  return Promise.resolve(0);
 }
 return readOfflineMutations(tid)
  .then(function (items) {
   const toDelete = [];
   items.forEach(function (it) {
    if (!it || it.id === undefined || it.id === null) return;
    const matchesId = linkedMutationId !== undefined && linkedMutationId !== null && it.id === linkedMutationId;
    const itemMid = _extractOfflineMutationMatterId(it, null);
    if (matchesId || (matterId && itemMid && itemMid === matterId)) {
     toDelete.push(it.id);
    }
   });
   if (!toDelete.length && linkedMutationId !== undefined && linkedMutationId !== null) {
    toDelete.push(linkedMutationId);
   }
   let chain = Promise.resolve();
   toDelete.forEach(function (id) {
    chain = chain.then(function () {
     return deleteOfflineMutation(id, tid);
    });
   });
   return chain.then(function () {
    return getPendingMutationCount(tid).then(function (remaining) {
     emitQueueUpdatedEvent(tid, remaining);
     return toDelete.length;
    });
   });
  })
  .catch(function (err) {
   console.warn('[flightdeck]', err);
   return 0;
  });
}
function _retryOfflineMutationForce(matterId, conflict) {
 const mid = matterId || activeMatterId(), c = conflict || getMatterConflict(mid), tid = (c && c.offlineTenantId) || getActiveTenantId();
 const linkedId = c && c.offlineMutationId !== undefined ? c.offlineMutationId : null, fallbackMut = c && c.offlineMutation ? c.offlineMutation : null;
 const lookup = (linkedId !== null && tid && getIndexedDBRef()) ? readOfflineMutations(tid).then((items) => items.find((it) => it && it.id === linkedId) || fallbackMut) : Promise.resolve(fallbackMut);
 return lookup.then((mut) => {
  if (!mut || !mut.url) { setMatterConflict(mid, null); emitSyncStatusChange(); return { status: 'synced', remaining: 0, lastResponse: null }; }
  const headers = _stripStaleAuthHeaders(mut.headers || {});
  Object.keys(headers).forEach((k) => { if (k.toLowerCase() === 'idempotency-key') delete headers[k]; });
  headers['Idempotency-Key'] = generateIdempotencyKey();
  let nextBody = mut.body;
  const bodyObj = typeof mut.body === 'string' ? _parseJsonStringSafe(mut.body) : null;
  if (bodyObj && !Array.isArray(bodyObj)) { const cloned = Object.assign({}, bodyObj); delete cloned.base_updated_at; nextBody = JSON.stringify(cloned); }
  const reqOpts = { method: mut.method || 'POST', headers, skipOfflineQueue: true };
  if (nextBody !== undefined) reqOpts.body = nextBody;
  return apiFetch(mut.url, reqOpts).then((res) => {
   const status = Number(res && res.status) || 0, data = res ? res.data : null;
   if (res && res.ok) {
    const delP = (mut.id != null && tid && getIndexedDBRef()) ? deleteOfflineMutation(mut.id, tid) : Promise.resolve();
    return delP.then(() => {
     setMatterConflict(mid, null);
     const srvTs = data && (data.updated_at || (data.state && data.state.updated_at));
     if (srvTs) { setMatterUpdatedAt(mid, srvTs); if (mid === activeMatterId()) saveLocalOnly({ updated_at: srvTs }); }
     emitSyncStatusChange();
     return getPendingMutationCount(tid).then((remaining) => { emitQueueUpdatedEvent(tid, remaining); return { status: 'synced', remaining, lastResponse: { ok: true, status, data } }; });
    });
   }
   if (status === 409) {
    const serverState = (data && data.server_state && typeof data.server_state === 'object') ? data.server_state : null;
    setMatterConflict(mid, {
     message: (data && (data.message || data.error)) || 'Sync conflict (HTTP 409) while retrying offline edit.', serverState,
     baseUpdatedAt: (data && data.base_updated_at) || (c && c.baseUpdatedAt) || getMatterSyncMeta(mid).updated_at || null,
     serverUpdatedAt: (data && data.server_updated_at) || (serverState && serverState.updated_at) || null,
     source: 'indexeddb', offlineMutationId: mut.id !== undefined ? mut.id : linkedId, offlineTenantId: tid,
     offlineMutation: Object.assign({}, mut, { patch: bodyObj || (fallbackMut && fallbackMut.patch) || null })
    });
    emitSyncStatusChange();
    return { status: 'conflict', lastResponse: { ok: false, status: 409, data, errorMessage: (res && res.errorMessage) || 'HTTP 409' } };
   }
   return { status: 'error', lastResponse: { ok: false, status, data, errorMessage: (res && res.errorMessage) || ('HTTP ' + status) } };
  });
 });
}
function replayOfflineQueue(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (!tid || !getIndexedDBRef() || _replayingQueue) {
  return Promise.resolve({ replayed: 0, droppedAuth: 0, pausedAuth: false, droppedClientError: 0, failedClientError: 0, conflicts: 0, conflictMatterId: '', remaining: 0 });
 }
 _replayingQueue = true;
 emitSyncStatusChange();
 let replayed = 0, pausedAuth = false, failedClientError = 0, conflicts = 0, conflictMatterId = '', authPrompted = false;
 const haltedMatters = Object.create(null);
 return readOfflineMutations(tid)
  .then(function (items) {
   let chain = Promise.resolve();
   let stopped = false;
   items.forEach(function (item) {
    chain = chain.then(function () {
     if (stopped || !item) return undefined;
     const itemMatterKey = _extractOfflineMutationMatterId(item, null);
     if (item.status === 'conflict' || item.status === 'failed') {
      if (itemMatterKey) haltedMatters[itemMatterKey] = true;
      return undefined;
     }
     if (itemMatterKey && haltedMatters[itemMatterKey]) return undefined;
     const reqOpts = { method: item.method || 'POST', headers: _stripStaleAuthHeaders(item.headers || {}), skipOfflineQueue: true };
     if (item.body !== undefined) reqOpts.body = item.body;
     return apiFetch(item.url, reqOpts)
      .then(function (res) {
       const status = Number(res && res.status) || 0;
       const data = res ? res.data : null;
       if (res && res.ok) {
        replayed += 1;
        delete _authPausedByTenant[tid];
        return deleteOfflineMutation(item.id, tid);
       }
       if (status === 401 || status === 403) {
        pausedAuth = true;
        stopped = true;
        const wasPaused = Boolean(_authPausedByTenant[tid]);
        _authPausedByTenant[tid] = true;
        if (status === 401) clearAuthCredentials();
        const fallback = status === 401
         ? (isTelegramAuthError(401, data) ? _TMA_401_MSG : _AUTH_401_MSG)
         : 'Permission denied (HTTP 403) — sign in with an authorized account. Queued edits are preserved.';
        const rawMsg = (res && res.errorMessage) || extractApiErrorMessage(data, status, fallback);
        if (typeof showAuthNotification === 'function') showAuthNotification(status, rawMsg, data);
        if (!authPrompted && !wasPaused) { authPrompted = true; emitAuthRequiredEvent(status, item.url); }
        return updateOfflineMutation(Object.assign({}, item, { status: 'auth_paused', errorStatus: status, errorMessage: rawMsg }), tid);
       }
       if (status === 409) {
        const itemBodyObj = typeof item.body === 'string' ? _parseJsonStringSafe(item.body) : null;
        const resolvedMid = _extractOfflineMutationMatterId(item, data) || activeMatterId();
        const serverState = (data && data.server_state && typeof data.server_state === 'object') ? data.server_state : null;
        const conflictMsg = (data && (data.message || data.error)) || 'Sync conflict (HTTP 409) while replaying offline changes.';
        conflicts += 1;
        if (!conflictMatterId && resolvedMid) conflictMatterId = resolvedMid;
        if (resolvedMid) haltedMatters[resolvedMid] = true;
        if (itemMatterKey) haltedMatters[itemMatterKey] = true;
        return updateOfflineMutation(Object.assign({}, item, {
         status: 'conflict',
         errorStatus: 409,
         errorMessage: conflictMsg
        }), tid).then(function (saved) {
         const savedId = (saved && saved.id != null) ? saved.id : item.id;
         setMatterConflict(resolvedMid, {
          message: conflictMsg,
          serverState: serverState,
          baseUpdatedAt: (data && data.base_updated_at) || (itemBodyObj && itemBodyObj.base_updated_at) || getMatterSyncMeta(resolvedMid).updated_at || null,
          serverUpdatedAt: (data && data.server_updated_at) || (serverState && serverState.updated_at) || null,
          source: 'indexeddb',
          offlineMutationId: savedId,
          offlineTenantId: tid,
          offlineMutation: { id: savedId, url: item.url, method: item.method || 'POST', headers: item.headers || {}, body: item.body, patch: itemBodyObj }
         });
         emitSyncStatusChange();
         _showBodyToast('Sync conflict · click Review Conflict to compare changes', 'error');
        });
       }
       if (status >= 400 && status < 500) {
        failedClientError += 1;
        const resolvedMid = _extractOfflineMutationMatterId(item, data);
        if (resolvedMid) haltedMatters[resolvedMid] = true;
        if (itemMatterKey) haltedMatters[itemMatterKey] = true;
        const errMsg = (res && res.errorMessage) || extractApiErrorMessage(data, status, 'HTTP ' + status);
        return updateOfflineMutation(Object.assign({}, item, {
         status: 'failed',
         errorStatus: status,
         errorMessage: errMsg,
         failedAt: Date.now()
        }), tid).then(function () {
         const actionLabel = (item && item.method ? item.method + ' ' : '') + ((item && item.url) || 'offline action');
         _showBodyToast('Offline change rejected (HTTP ' + status + ') for ' + actionLabel + ' — open Sync Queue to retry or discard.', 'error', { persist: true });
         emitQueueDropEvent(tid, status, item);
        });
       }
       stopped = true;
       return undefined;
      })
      .catch(function (err) {
       console.warn('[fd] offline replay network error:', item.url, err);
       stopped = true;
      });
    });
   });
   return chain;
  })
  .then(() => refreshIdbQueueCache(tid))
  .then(function (counts) {
   _replayingQueue = false;
   if (!pausedAuth && counts.pending === 0) delete _authPausedByTenant[tid];
   emitQueueUpdatedEvent(tid, counts.pending);
   emitSyncStatusChange();
   return {
    replayed,
    droppedAuth: 0,
    pausedAuth,
    droppedClientError: failedClientError,
    failedClientError,
    conflicts,
    conflictMatterId,
    remaining: counts.pending,
    failed: counts.failed
   };
  })
  .catch(function (err) {
   _replayingQueue = false;
   emitSyncStatusChange();
   console.warn('[fd] replayOfflineQueue failed:', err);
   return { replayed, droppedAuth: 0, pausedAuth, droppedClientError: failedClientError, failedClientError, conflicts, conflictMatterId, remaining: 0, failed: 0 };
  });
}
function registerFlightdeckServiceWorker() {
 try {
  if (typeof navigator === 'undefined' || !navigator || !navigator.serviceWorker || typeof navigator.serviceWorker.register !== 'function') {
   return Promise.resolve(null);
  }
  return navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function (err) {
   console.warn('[flightdeck]', err);
   return null;
  });
 } catch (err) {
  console.warn('[flightdeck]', err);
  return Promise.resolve(null);
 }
}
const STAGE_ROUTES = {
 'landing': '/',
 'rail': '/pipeline.html',
 '00': '/stage_00_intake_router_canonical_json/code.html',
 '01': '/stage_01_build_solution_planner_01b/code.html',
 '01b': '/stage_01_build_solution_planner_01b/code.html#01b',
 '02': '/stage_02_build_doc_executor_02b/code.html',
 '02b': '/stage_02_build_doc_executor_02b/code.html#dossier-panel-02b',
 '02c': '/stage_02c_pre_compile_qa_colab_status/code.html',
 '03-m1': '/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=1',
 '03-m2': '/stage_03_rev_invoicer_mode_1_mode_2/code.html?mode=2',
 '04': '/stage_04_drive_catalog_architect/code.html',
 '05': '/stage_05_self_improvement_architect/code.html',
 'branding': '/branding.html',
 'tma': '/tma.html'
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
const PREV_STAGE_MAP = {
 '00': 'landing',
 '01': '00',
 '01b': '00',
 '03-m1': '01',
 '02': '03-m1',
 '02b': '03-m1',
 '02c': '02',
 '03-m2': '02c',
 '04': '03-m2',
 '05': '04'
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
function fmtBytes(bytes, options) {
 const opts = options && typeof options === 'object' ? options : {};
 const mbDecimals = typeof opts.mbDecimals === 'number' ? opts.mbDecimals : 1;
 const kbDecimals = typeof opts.kbDecimals === 'number' ? opts.kbDecimals : 1;
 const mbUnit = typeof opts.mbUnit === 'string' ? opts.mbUnit : 'MB';
 const kbUnit = typeof opts.kbUnit === 'string' ? opts.kbUnit : 'KB';
 const n = Number(bytes) || 0;
 if (n >= 1048576) return (n / 1048576).toFixed(mbDecimals) + ' ' + mbUnit;
 if (n >= 1024) return (n / 1024).toFixed(kbDecimals) + ' ' + kbUnit;
 return n + ' B';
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
function detectStage03Mode() {
 try {
  const search = (window.location && window.location.search) || '';
  if (search && typeof URLSearchParams === 'function') {
   const mode = (new URLSearchParams(search).get('mode') || '').trim().toLowerCase();
   if (mode === '2' || mode === 'm2' || mode === 'mode-2') return '2';
   if (mode === '1' || mode === 'm1' || mode === 'mode-1') return '1';
  }
 } catch (err) {
  console.warn('[flightdeck]', err);
 }
 const h = ((window.location && window.location.hash) || '').trim().toLowerCase();
 return h === '#mode-2' ? '2' : '1';
}
function detectCurrentViewKey() {
 const p = window.location.pathname || '';
 if (p === '/' || p === '/index.html') return 'landing';
 if (p.includes('pipeline.html')) return 'rail';
 if (p.includes('stage_00_')) return '00';
 if (p.includes('stage_01_')) return '01';
 if (p.includes('stage_02_build_doc')) return '02';
 if (p.includes('stage_02c_')) return '02c';
 if (p.includes('stage_03_')) return detectStage03Mode() === '2' ? '03-m2' : '03-m1';
 if (p.includes('stage_04_')) return '04';
 if (p.includes('stage_05_')) return '05';
 return 'rail';
}
function evaluateStage03Mode2Prerequisites(state) {
 const gates = (state && state.gates) || {};
 const rawM1 = String(gates['03-m1'] || '').trim().toUpperCase();
 const raw02 = String(gates['02'] || '').trim().toUpperCase();
 const raw02c = String(gates['02c'] || '').trim().toUpperCase();
 const m1Passed = rawM1 === 'APPROVED' || rawM1 === 'PILOT_ZERO';
 const s02Passed = (
  raw02 === 'APPROVED' ||
  raw02 === 'FILES_PRODUCED' ||
  raw02 === 'COMPLETE' ||
  raw02 === 'COMPLETED' ||
  raw02 === 'DONE' ||
  raw02 === 'PASS' ||
  raw02 === 'VERIFIED' ||
  raw02.startsWith('REVISED_')
 );
 const s02cPassed = raw02c === 'APPROVED';
 const items = [
  {
   key: '03-m1',
   label: '03-M1 Pre-Work Quote Gate',
   passed: m1Passed,
   verdict: rawM1 || 'PENDING',
   statusText: m1Passed ? rawM1 : (rawM1 && rawM1 !== 'UNAPPROVED' ? rawM1 : 'PENDING'),
   route: STAGE_ROUTES['03-m1'],
   ctaLabel: 'Go to 03-M1 Quote Gate'
  },
  {
   key: '02',
   label: 'Stage 02 Build & Deliverables',
   passed: s02Passed,
   verdict: raw02 || 'PENDING',
   statusText: s02Passed ? raw02 : (raw02 && raw02 !== 'ACTIVE' ? raw02 : 'PENDING'),
   route: STAGE_ROUTES['02'],
   ctaLabel: 'Go to Stage 02 Build'
  },
  {
   key: '02c',
   label: 'Stage 02c Pre-Compile QA',
   passed: s02cPassed,
   verdict: raw02c || 'PENDING',
   statusText: s02cPassed ? 'APPROVED' : 'PENDING',
   route: STAGE_ROUTES['02c'],
   ctaLabel: 'Go to Stage 02c QA'
  }
 ];
 const nextIncomplete = items.find(function (item) { return !item.passed; }) || null;
 return {
  allPassed: !nextIncomplete,
  mode2TabLocked: !s02cPassed,
  items: items,
  nextIncomplete: nextIncomplete
 };
}
function refreshStage03Mode2GateUI(state) {
 if (!window.location.pathname.includes('stage_03_rev_invoicer_mode_1_mode_2')) return;
 const s = state || loadState();
 const prereq = evaluateStage03Mode2Prerequisites(s);
 const tabM2 = document.getElementById('stage03-tab-m2');
 const lockIcon = document.getElementById('stage03-tab-m2-lock-icon');
 const lockHint = document.getElementById('stage03-tab-m2-lock-hint');
 if (tabM2) {
  tabM2.dataset.locked = String(prereq.mode2TabLocked);
  tabM2.classList.toggle('fd-s03-tab-locked', prereq.mode2TabLocked);
  tabM2.title = prereq.mode2TabLocked
   ? 'Locked until Stage 02c QA is APPROVED (click to inspect prerequisites)'
   : 'Stage 02c QA approved · open Post-Completion Audit & Invoice';
 }
 if (lockIcon) lockIcon.hidden = !prereq.mode2TabLocked;
 if (lockHint) lockHint.hidden = !prereq.mode2TabLocked;
 prereq.items.forEach(function (item) {
  const row = document.getElementById('stage03-prereq-' + item.key);
  const badge = document.getElementById('stage03-prereq-status-' + item.key);
  const icon = document.getElementById('stage03-prereq-icon-' + item.key);
  if (row) {
   row.dataset.passed = String(item.passed);
   row.classList.toggle('border-success/50', item.passed);
   row.classList.toggle('border-outline-variant', !item.passed);
  }
  if (icon) {
   icon.textContent = item.passed ? '✓' : '•';
   icon.className = 'fd-s03-prereq-glyph ' + (item.passed ? 'is-passed' : 'is-pending');
  }
  if (badge) {
   badge.textContent = item.statusText;
   badge.className = 'font-mono text-mono-sm px-xs py-0.5 rounded border shrink-0 ' + (
    item.passed
     ? 'bg-surface-container text-success border-success/50'
     : 'bg-surface-container text-warning border-warning/50'
   );
  }
 });
 const lockBanner = document.getElementById('stage03-m2-lock-banner');
 const lockMsg = document.getElementById('stage03-m2-lock-msg');
 const nextLink = document.getElementById('stage03-m2-next-stage-link');
 const auditBadge = document.getElementById('stage03-m2-audit-badge');
 if (auditBadge) {
  auditBadge.textContent = prereq.allPassed ? 'READY TO STAGE' : 'GATE LOCKED';
  auditBadge.className = prereq.allPassed
   ? 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary'
   : 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary';
 }
 if (lockBanner) {
  lockBanner.hidden = prereq.allPassed;
 }
 if (!prereq.allPassed && prereq.nextIncomplete) {
  if (lockMsg) {
   lockMsg.textContent = 'Invoicing locked until 03-M1, Stage 02, and Stage 02c QA pass. Next incomplete: ' + prereq.nextIncomplete.label + '.';
  }
  if (nextLink) {
   nextLink.href = prereq.nextIncomplete.route;
   nextLink.dataset.targetStage = prereq.nextIncomplete.key;
   nextLink.textContent = prereq.nextIncomplete.ctaLabel;
  }
 }
 const stageBtn = document.getElementById('fd-s03m2-preview-stage-btn')
  || document.getElementById('stage03-m2-stage-btn')
  || Array.from(document.querySelectorAll('button')).find(function (b) {
   const txt = b.textContent || '';
   return txt.includes('Preview & Stage Invoice') || txt.includes('Stage Draft & Advance to 04');
  });
 if (stageBtn) {
  stageBtn.disabled = !prereq.allPassed;
  stageBtn.setAttribute('aria-disabled', String(!prereq.allPassed));
  stageBtn.title = prereq.allPassed
   ? 'Compile Typst invoice PDF and stage PLAIN_TEXT Gmail draft (manual send only)'
   : 'Complete 03-M1, Stage 02, and Stage 02c QA before staging invoice';
 }
 const advanceBtn = document.getElementById('fd-s03m2-advance-btn');
 if (advanceBtn && !prereq.allPassed) {
  advanceBtn.disabled = true;
  advanceBtn.setAttribute('aria-disabled', 'true');
 }
 refreshStage03PaymentUI(s);
}
function refreshStage03PaymentUI(state) {
 const s = state || loadState();
 const rawStatus = String(s.payment_status || 'UNPAID').trim().toUpperCase();
 const status = (rawStatus === 'DEPOSIT_PAID' || rawStatus === 'PAID') ? rawStatus : 'UNPAID';
 const statusLabel = status === 'DEPOSIT_PAID' ? 'DEPOSIT PAID' : status;
 const badgeEl = document.getElementById('fd-m2-payment-status-badge');
 if (badgeEl) {
  badgeEl.textContent = statusLabel;
  if (status === 'PAID') {
   badgeEl.className = 'font-mono text-mono-sm px-xs py-0.5 rounded border bg-surface text-success border-success/50';
  } else if (status === 'DEPOSIT_PAID') {
   badgeEl.className = 'font-mono text-mono-sm px-xs py-0.5 rounded border bg-primary-container text-on-primary-container border-primary';
  } else {
   badgeEl.className = 'font-mono text-mono-sm px-xs py-0.5 rounded border bg-surface text-warning border-warning/50';
  }
 }
 const tsEl = document.getElementById('fd-m2-payment-timestamp');
 if (tsEl) {
  const tsRaw = status === 'PAID' ? (s.paid_at || '') : (status === 'DEPOSIT_PAID' ? (s.deposit_paid_at || '') : '');
  const tsClean = String(tsRaw || '').trim();
  if (tsClean) {
   tsEl.textContent = (status === 'PAID' ? 'Paid ' : 'Deposit ') + tsClean.replace('T', ' ').replace('Z', ' UTC');
   tsEl.hidden = false;
  } else {
   tsEl.textContent = '';
   tsEl.hidden = true;
  }
 }
 const linkRow = document.getElementById('fd-m2-payment-link-row');
 const linkInput = document.getElementById('fd-m2-payment-link-url');
 const linkUrl = String(s.payment_link_url || '').trim();
 if (linkInput) {
  linkInput.value = linkUrl;
 }
 if (linkRow) {
  linkRow.hidden = !linkUrl;
 }
 const depBtn = document.getElementById('fd-s03m2-mark-deposit-btn');
 const paidBtn = document.getElementById('fd-s03m2-mark-paid-btn');
 const unpaidBtn = document.getElementById('fd-s03m2-mark-unpaid-btn');
 if (depBtn) {
  depBtn.setAttribute('aria-pressed', String(status === 'DEPOSIT_PAID'));
  depBtn.className = status === 'DEPOSIT_PAID'
   ? 'px-sm py-xs rounded bg-primary-container border border-primary text-on-primary-container font-label text-label-sm cursor-pointer transition-colors duration-state-change ease-state-change'
   : 'px-sm py-xs rounded bg-surface border border-outline-variant text-on-surface font-label text-label-sm hover:border-primary cursor-pointer transition-colors duration-state-change ease-state-change';
 }
 if (paidBtn) {
  paidBtn.setAttribute('aria-pressed', String(status === 'PAID'));
  paidBtn.className = status === 'PAID'
   ? 'px-sm py-xs rounded bg-surface-container border border-success text-success font-label text-label-sm cursor-pointer transition-colors duration-state-change ease-state-change'
   : 'px-sm py-xs rounded bg-surface border border-outline-variant text-on-surface font-label text-label-sm hover:border-success cursor-pointer transition-colors duration-state-change ease-state-change';
 }
 if (unpaidBtn) {
  unpaidBtn.hidden = status === 'UNPAID';
 }
}
function defaultState() {
 return {
  matter_id: '',
  nickname: '',
  intake_summary: '',
  entity: 'SpatialOps',
  isolated: true,
  selectedStage: '03-m1',
  frozenRelease: false,
  webhookQueueCount: 0,
  payment_status: 'UNPAID',
  payment_link_url: '',
  deposit_paid_at: '',
  paid_at: '',
  gates: {}
 };
}
function getUrlMatterId() {
 try {
  const search = (typeof window !== 'undefined' && window.location && window.location.search) || '';
  if (!search) return '';
  if (typeof URLSearchParams === 'function') {
   const params = new URLSearchParams(search);
   const val = params.get('matter_id') || params.get('matter');
   return val ? String(val).trim() : '';
  }
  const m = search.match(/[?&](?:matter_id|matter)=([^&#]*)/);
  return m ? decodeURIComponent(m[1].replace(/\+/g, ' ')).trim() : '';
 } catch (_) {
  return '';
 }
}
function buildMatterUrl(route, matterId) {
 if (!route) return '';
 const raw = String(route);
 const hashIdx = raw.indexOf('#');
 const beforeHash = hashIdx >= 0 ? raw.slice(0, hashIdx) : raw;
 const hashPart = hashIdx >= 0 ? raw.slice(hashIdx) : '';
 if (!beforeHash) return raw;
 const mid = (matterId != null && String(matterId).trim())
  ? String(matterId).trim()
  : activeMatterId();
 if (!mid) return raw;
 const qIdx = beforeHash.indexOf('?');
 const pathPart = qIdx >= 0 ? beforeHash.slice(0, qIdx) : beforeHash;
 const queryPart = qIdx >= 0 ? beforeHash.slice(qIdx + 1) : '';
 let tid = '';
 try {
  tid = ((typeof URLSearchParams === 'function' && typeof window !== 'undefined' && window.location && new URLSearchParams(window.location.search || '').get('tenant_id')) || (typeof localStorage !== 'undefined' && localStorage.getItem(TENANT_STORAGE_KEY)) || '').trim().toLowerCase();
 } catch (err) { console.warn('[flightdeck]', err); }
 if (typeof URLSearchParams === 'function') {
  const params = new URLSearchParams(queryPart);
  params.set('matter_id', mid);
  if (tid && tid !== 'internal' && !params.has('tenant_id')) params.set('tenant_id', tid);
  return pathPart + '?' + params.toString() + hashPart;
 }
 const pairs = queryPart
  ? queryPart.split('&').filter(function (p) { return p && !p.startsWith('matter_id='); })
  : [];
 pairs.push('matter_id=' + encodeURIComponent(mid));
 if (tid && tid !== 'internal' && !pairs.some((p) => p.startsWith('tenant_id='))) pairs.push('tenant_id=' + encodeURIComponent(tid));
 return pathPart + '?' + pairs.join('&') + hashPart;
}
function loadState(options) {
 const includeDefaults = !options || options.includeDefaults !== false;
 const defaults = includeDefaults ? defaultState() : {};
 const urlMid = getUrlMatterId();
 const key = getTenantStorageKey();
 let stored = null;
 if (!key) {
  stored = _inMemoryState || null;
 } else {
  try {
   const raw = window.localStorage.getItem(key);
   if (raw) {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
     stored = parsed;
    }
   }
  } catch (err) {
   console.warn('[flightdeck]', err);
   stored = _inMemoryState || null;
  }
 }
 if (urlMid && includeDefaults) {
  if (stored && stored.matter_id === urlMid) {
   return Object.assign({}, defaults, stored, { matter_id: urlMid });
  }
  return Object.assign({}, defaults, { matter_id: urlMid });
 }
 if (!stored) return defaults;
 return Object.assign({}, defaults, stored);
}
function readRawState() {
 return loadState({ includeDefaults: false });
}
function buildMatterStatePatch(source, overrides, fallbackState) {
 const src = source && typeof source === 'object' ? source : {};
 const fb = fallbackState && typeof fallbackState === 'object' ? fallbackState : null;
 const patch = {
  matter_id: src.matter_id,
  nickname: src.nickname || '',
  intake_summary: src.intake_summary || '',
  entity: src.entity || (fb && fb.entity) || 'SpatialOps',
  isolated: typeof src.isolated === 'boolean'
   ? src.isolated
   : (fb && typeof fb.isolated === 'boolean' ? fb.isolated : Boolean(src.isolated)),
  selectedStage: src.selectedStage || (fb && fb.selectedStage) || '00',
  frozenRelease: Boolean(src.frozenRelease),
  archived: Boolean(src.archived),
  gates: src.gates && typeof src.gates === 'object' ? src.gates : {}
 };
 if (overrides && typeof overrides === 'object') {
  Object.assign(patch, overrides);
 }
 return patch;
}
function resetMatterState(patch) {
 const prevState = loadState();
 const prevMid = prevState && prevState.matter_id ? prevState.matter_id : '';
 const src = patch && typeof patch === 'object' ? patch : {};
 const next = Object.assign({}, defaultState(), src, {
  gates: src.gates && typeof src.gates === 'object' ? Object.assign({}, src.gates) : {}
 });
 if (prevMid) invalidateMatterReadCache(prevMid);
 if (next.matter_id) invalidateMatterReadCache(next.matter_id);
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
  emitSyncStatusChange();
  return next;
 }
 try {
  window.localStorage.setItem(storageKey, JSON.stringify(next));
  _inMemoryState = null;
 } catch (err) {
  console.warn('[flightdeck]', err);
  _inMemoryState = next;
 }
 emitSyncStatusChange();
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
  console.warn('[flightdeck]', err);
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
  if (_isQuotaError(err)) _notifyStorageQuota('draft save', err);
  else console.warn('[flightdeck]', err);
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
  console.warn('[flightdeck]', err);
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
  console.warn('[flightdeck]', err);
  return false;
 }
}
const _dirtyGuards = [];
function hasUnsavedChanges() {
 for (let i = 0; i < _dirtyGuards.length; i++) {
  try {
   if (_dirtyGuards[i]()) return true;
  } catch (err) {
   console.warn('[flightdeck]', err);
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
   const pendingOutbox = typeof hasPendingOutbox === 'function' && hasPendingOutbox(activeMatterId());
   if (!hasUnsavedChanges() && !pendingOutbox) return;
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
function getRequestTenantId() {
 const active = getActiveTenantId();
 if (active && TENANT_SLUG_RE.test(active.toLowerCase())) return active.toLowerCase();
 try {
  if (typeof window !== 'undefined' && window.location && typeof URLSearchParams === 'function') {
   const fromUrl = (new URLSearchParams(window.location.search || '').get('tenant_id') || '').trim().toLowerCase();
   if (TENANT_SLUG_RE.test(fromUrl)) {
    const ls = _safeLocalStorage();
    if (ls) { try { ls.setItem(TENANT_STORAGE_KEY, fromUrl); } catch (err) { console.warn('[fd]', err); } }
    return fromUrl;
   }
  }
 } catch (err) { console.warn('[fd]', err); }
 return 'internal';
}
function withTenantUrl(url) {
 const str = String(url || '');
 if (!str.startsWith('/api/') || /[?&]tenant_id=/.test(str)) return str;
 const sep = str.indexOf('?') === -1 ? '?' : '&';
 return str + sep + 'tenant_id=' + encodeURIComponent(getRequestTenantId());
}
function getRequestTenantSlug() {
 try {
  const dsSlug = (typeof document !== 'undefined' && document && document.documentElement && document.documentElement.dataset && document.documentElement.dataset.tenantSlug) || '';
  if (dsSlug.trim()) return dsSlug.trim().toLowerCase();
 } catch (err) {
  console.warn('[flightdeck]', err);
 }
 try {
  const host = (typeof window !== 'undefined' && window && window.location && window.location.hostname ? window.location.hostname : '').toLowerCase();
  const m = host.match(_SUBDOMAIN_RE);
  if (m && m[1]) return m[1];
 } catch (err) { console.warn('[fd]', err); }
 const tid = getRequestTenantId();
 return (tid && tid !== 'internal' && tid !== 'spatialops-internal') ? tid : '';
}
function withTenantHeaders(headers) {
 const tid = getRequestTenantId();
 const slug = getRequestTenantSlug();
 if (typeof Headers !== 'undefined' && headers instanceof Headers) {
  const out = new Headers(headers);
  if (!out.has('X-Tenant-Id')) out.set('X-Tenant-Id', tid);
  if (slug && !out.has('X-Tenant-Slug')) out.set('X-Tenant-Slug', slug);
  return out;
 }
 const copy = Object.assign({}, headers || {});
 const keys = Object.keys(copy);
 if (!keys.some((k) => k.toLowerCase() === 'x-tenant-id')) copy['X-Tenant-Id'] = tid;
 if (slug && !keys.some((k) => k.toLowerCase() === 'x-tenant-slug')) copy['X-Tenant-Slug'] = slug;
 return copy;
}
if (typeof window !== 'undefined') {
 window.getActiveTenantId = getActiveTenantId;
 window.getRequestTenantId = getRequestTenantId;
 window.withTenantUrl = withTenantUrl;
 window.withTenantHeaders = withTenantHeaders;
 if (typeof window.fetch === 'function' && !window.__fdTenantFetchWrapped) {
  const _origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
   const isStr = typeof input === 'string';
   const url = isStr ? input : (input && input.url ? input.url : '');
   if (typeof url === 'string' && url.startsWith('/api/')) {
    const nextInit = Object.assign({}, init || {});
    nextInit.headers = withTenantHeaders(nextInit.headers);
    return _origFetch(isStr && !url.startsWith('/api/auth/') && (getRequestTenantId() !== 'internal' || !getOidcSession()) ? withTenantUrl(url) : input, nextInit);
   }
   return _origFetch(input, init);
  };
  window.__fdTenantFetchWrapped = true;
 }
}
const OIDC_SESSION_KEY = 'spatialops_flightdeck_oidc_session_v1';
const OIDC_PKCE_KEY = 'spatialops_flightdeck_oidc_pkce_v1';
const OIDC_MAX_TTL_SECONDS = 900;
const OIDC_EXPIRY_SKEW_SECONDS = 30;
const _memoryAuthStorage = {};
let _oidcConfigCache = null;
let _oidcRefreshPromise = null;
let _oidcOfflineReadOnly = false;
const AUTH_TOKEN_STORAGE_KEY = 'spatialops_flightdeck_auth_token_v1';
const AUTH_SESSION_STORAGE_KEY = 'spatialops_flightdeck_auth_session_v1';
let _memoryAuthToken = '';
let _memoryAuthSession = null;
function _safeSessionStorage() {
 try { return (typeof window !== 'undefined' && window.sessionStorage) || null; } catch (err) { console.warn('[fd]', err); return null; }
}
function _authStorage() {
 return _safeSessionStorage() || {
  getItem: (k) => (Object.prototype.hasOwnProperty.call(_memoryAuthStorage, k) ? _memoryAuthStorage[k] : null),
  setItem: (k, v) => { _memoryAuthStorage[k] = String(v); },
  removeItem: (k) => { delete _memoryAuthStorage[k]; }
 };
}
function _b64UrlEncodeBytes(bytes) {
 let binary = '';
 for (let i = 0; i < bytes.length; i++) {
  binary += String.fromCharCode(bytes[i]);
 }
 const b64 = typeof btoa === 'function'
  ? btoa(binary)
  : (typeof Buffer !== 'undefined' ? Buffer.from(bytes).toString('base64') : '');
 return b64.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function _randomUrlSafeString(byteLen) {
 const arr = new Uint8Array(byteLen || 32);
 if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
  crypto.getRandomValues(arr);
 } else {
  for (let i = 0; i < arr.length; i++) {
   arr[i] = Math.floor(Math.random() * 256);
  }
 }
 return _b64UrlEncodeBytes(arr);
}
function _sha256B64Url(input) {
 if (
  typeof crypto !== 'undefined' &&
  crypto.subtle &&
  typeof crypto.subtle.digest === 'function' &&
  typeof TextEncoder !== 'undefined'
 ) {
  const data = new TextEncoder().encode(String(input));
  return crypto.subtle.digest('SHA-256', data).then(function (buf) {
   return _b64UrlEncodeBytes(new Uint8Array(buf));
  });
 }
 return Promise.resolve(_b64UrlEncodeBytes(Array.from(String(input)).map(function (c) {
  return c.charCodeAt(0) & 0xff;
 })));
}
function _normalizeOidcConfig(raw) {
 if (!raw || typeof raw !== 'object' || !raw.enabled) return null;
 if (!raw.client_id || !raw.authorize_url || !raw.token_url) return null;
 const l = (typeof window !== 'undefined' && window.location) ? window.location : {};
 const o = l.origin || (l.href ? String(l.href).replace(/^(https?:\/\/[^/]+).*$/, '$1') : '');
 const d = o ? o + (l.pathname || '/') : '/';
 const r = String(raw.redirect_uri || '').trim();
 return {
  enabled: true,
  issuer: String(raw.issuer || '').trim(),
  client_id: String(raw.client_id).trim(),
  audience: String(raw.audience || '').trim(),
  authorize_url: String(raw.authorize_url).trim(),
  token_url: String(raw.token_url).trim(),
  redirect_uri: r && (!o || r === o || r.startsWith(o + '/')) ? r : d,
  scopes: String(raw.scopes || 'openid profile email offline_access').trim()
 };
}
function getOidcConfig() {
 if (typeof window !== 'undefined' && window.__FLIGHTDECK_OIDC_CONFIG__) {
  return _normalizeOidcConfig(window.__FLIGHTDECK_OIDC_CONFIG__);
 }
 return _oidcConfigCache;
}
function setOidcConfig(cfg) {
 _oidcConfigCache = _normalizeOidcConfig(cfg);
 if (typeof window !== 'undefined') {
  window.__FLIGHTDECK_OIDC_CONFIG__ = _oidcConfigCache;
 }
 return _oidcConfigCache;
}
function getOidcSession() {
 try {
  const raw = _authStorage().getItem(OIDC_SESSION_KEY);
  if (!raw) return null;
  const parsed = JSON.parse(raw);
  return parsed && typeof parsed === 'object' ? parsed : null;
 } catch (_) {
  return null;
 }
}
function setOidcSession(tokenPayload) {
 if (!tokenPayload || !tokenPayload.access_token) return null;
 const nowSec = Math.floor(Date.now() / 1000);
 const rawTtl = Number(tokenPayload.expires_in);
 const boundedTtl = (isFinite(rawTtl) && rawTtl > 0)
  ? Math.min(rawTtl, OIDC_MAX_TTL_SECONDS)
  : OIDC_MAX_TTL_SECONDS;
 const existing = getOidcSession() || {};
 const session = {
  access_token: String(tokenPayload.access_token),
  refresh_token: tokenPayload.refresh_token ? String(tokenPayload.refresh_token) : (existing.refresh_token || ''),
  id_token: tokenPayload.id_token ? String(tokenPayload.id_token) : (existing.id_token || ''),
  expires_at: tokenPayload.expires_at ? Number(tokenPayload.expires_at) : (nowSec + boundedTtl)
 };
 _oidcOfflineReadOnly = false;
 try {
  _authStorage().setItem(OIDC_SESSION_KEY, JSON.stringify(session));
 } catch (_) {
  console.warn('[flightdeck] unable to persist OIDC session');
 }
 return session;
}
function clearOidcSession() {
 try {
  _authStorage().removeItem(OIDC_SESSION_KEY);
 } catch (err) {
  console.warn('[flightdeck] unable to clear OIDC session from storage:', err);
 }
}
function startOidcLogin(configOverride) {
 const cfg = _normalizeOidcConfig(configOverride) || getOidcConfig();
 if (!cfg) return Promise.resolve(null);
 const v = _randomUrlSafeString(32), st = _randomUrlSafeString(16);
 return _sha256B64Url(v).then((ch) => {
  const loc = (typeof window !== 'undefined' && window.location) ? window.location : {};
  try {
   _authStorage().setItem(OIDC_PKCE_KEY, JSON.stringify({ state: st, code_verifier: v, return_to: (loc.pathname || '/') + (loc.hash || '') }));
  } catch (_) {
   console.warn('[flightdeck] unable to persist PKCE state');
  }
  const q = _formEncode({
   response_type: 'code',
   client_id: cfg.client_id,
   redirect_uri: cfg.redirect_uri,
   scope: cfg.scopes,
   state: st,
   code_challenge: ch,
   code_challenge_method: 'S256',
   audience: cfg.audience
  });
  const url = cfg.authorize_url + (cfg.authorize_url.indexOf('?') >= 0 ? '&' : '?') + q;
  if (typeof window !== 'undefined' && window.location) {
   if (typeof window.location.assign === 'function') window.location.assign(url);
   else window.location.href = url;
  }
  return url;
 });
}
function _parseQueryParams(searchStr) {
 const out = {};
 const raw = String(searchStr || '').replace(/^\?/, '');
 if (!raw) return out;
 raw.split('&').forEach(function (pair) {
  if (!pair) return;
  const eq = pair.indexOf('=');
  const k = eq >= 0 ? pair.slice(0, eq) : pair;
  const v = eq >= 0 ? pair.slice(eq + 1) : '';
  try {
   out[decodeURIComponent(k)] = decodeURIComponent(v.replace(/\+/g, ' '));
  } catch (_) {
   out[k] = v;
  }
 });
 return out;
}
function _formEncode(obj) {
 return Object.keys(obj)
  .filter(function (k) { return obj[k] !== undefined && obj[k] !== null && obj[k] !== ''; })
  .map(function (k) { return encodeURIComponent(k) + '=' + encodeURIComponent(String(obj[k])); })
  .join('&');
}
function _postOidcToken(url, obj) {
 return Promise.resolve().then(() => fetch(url, {
  method: 'POST',
  headers: { 'Content-Type': 'application/x-www-form-urlencoded', 'Accept': 'application/json' },
  body: _formEncode(obj)
 })).then((r) => (typeof r.text === 'function' ? r.text() : Promise.resolve('')).then((raw) => {
  let data = null;
  try { data = raw ? JSON.parse(raw) : null; } catch (_) { data = null; }
  return { ok: r.ok, data };
 }));
}
function handleOidcCallback(configOverride) {
 const cfg = _normalizeOidcConfig(configOverride) || getOidcConfig();
 if (!cfg || typeof window === 'undefined' || !window.location) return Promise.resolve({ handled: false });
 const query = _parseQueryParams(window.location.search || '');
 if (!query.code) return Promise.resolve({ handled: false });
 let pkce = null;
 try {
  const raw = _authStorage().getItem(OIDC_PKCE_KEY);
  if (raw) pkce = JSON.parse(raw);
  _authStorage().removeItem(OIDC_PKCE_KEY);
 } catch (_) {
  pkce = null;
 }
 if (!pkce || !pkce.state || query.state !== pkce.state) {
  return Promise.resolve({ handled: true, ok: false, error: 'OIDC_STATE_MISMATCH' });
 }
 return _postOidcToken(cfg.token_url, {
  grant_type: 'authorization_code',
  client_id: cfg.client_id,
  code: query.code,
  code_verifier: pkce.code_verifier,
  redirect_uri: cfg.redirect_uri
 }).then(({ ok, data }) => {
  if (!ok || !data || !data.access_token) {
   return { handled: true, ok: false, error: (data && data.error) || 'OIDC_TOKEN_EXCHANGE_FAILED' };
  }
  const session = setOidcSession(data);
  if (window.history && typeof window.history.replaceState === 'function') {
   window.history.replaceState({}, '', pkce.return_to || window.location.pathname || '/');
  }
  return { handled: true, ok: true, session };
 }).catch((err) => {
  _oidcOfflineReadOnly = true;
  return { handled: true, ok: false, error: 'OIDC_UNREACHABLE', message: err && err.message ? err.message : '' };
 });
}
function refreshOidcAccessToken(configOverride) {
 const cfg = _normalizeOidcConfig(configOverride) || getOidcConfig();
 if (!cfg) return Promise.resolve(null);
 const session = getOidcSession();
 if (!session || !session.refresh_token) {
  clearOidcSession();
  return Promise.resolve(null);
 }
 if (_oidcRefreshPromise) return _oidcRefreshPromise;
 _oidcRefreshPromise = _postOidcToken(cfg.token_url, {
  grant_type: 'refresh_token',
  client_id: cfg.client_id,
  refresh_token: session.refresh_token,
  scope: cfg.scopes
 }).then(({ ok, data }) => {
  if (!ok || !data || !data.access_token) {
   clearOidcSession();
   return null;
  }
  const updated = setOidcSession(data);
  return updated ? updated.access_token : null;
 }).catch((err) => {
  _oidcOfflineReadOnly = true;
  const netErr = new Error((err && err.message) || 'OIDC provider unreachable');
  netErr.oidcUnreachable = true;
  throw netErr;
 }).finally(() => {
  _oidcRefreshPromise = null;
 });
 return _oidcRefreshPromise;
}
function getValidOidcAccessToken(configOverride, forceRefresh) {
 const cfg = _normalizeOidcConfig(configOverride) || getOidcConfig();
 if (!cfg) return Promise.resolve(null);
 const session = getOidcSession();
 const nowSec = Math.floor(Date.now() / 1000);
 if (
  !forceRefresh &&
  session &&
  session.access_token &&
  Number(session.expires_at || 0) > (nowSec + OIDC_EXPIRY_SKEW_SECONDS)
 ) {
  return Promise.resolve(session.access_token);
 }
 if (session && session.refresh_token) {
  return refreshOidcAccessToken(cfg);
 }
 return Promise.resolve(null);
}
let _oidcInitPromise = null;
function _hasOidcCode() {
 return typeof window !== 'undefined' && Boolean(window.location && /(?:^\?|&)code=/.test(window.location.search || ''));
}
function initOidcAuth() {
 if (_oidcInitPromise) return _oidcInitPromise;
 const existing = getOidcConfig();
 const run = existing
  ? handleOidcCallback(existing).then((cb) => ({ config: existing, callback: cb }))
  : Promise.resolve()
   .then(() => authFetch('/api/auth/config', { method: 'GET', headers: { 'Accept': 'application/json' } }))
   .then((r) => (r && r.ok && typeof r.json === 'function' ? r.json() : null))
   .then((cfg) => {
    const n = setOidcConfig(cfg);
    return n ? handleOidcCallback(n).then((cb) => ({ config: n, callback: cb })) : { config: null, callback: { handled: false } };
   })
   .catch(() => ({ config: null, callback: { handled: false } }));
 _oidcInitPromise = run.finally(() => { _oidcInitPromise = null; });
 return _oidcInitPromise;
}
const FlightDeckAuth = {
 getConfig: getOidcConfig,
 setConfig: setOidcConfig,
 isEnabled: function () { return Boolean(getOidcConfig()); },
 isOfflineReadOnly: function () { return _oidcOfflineReadOnly; },
 setOfflineReadOnly: function (flag) { _oidcOfflineReadOnly = Boolean(flag); },
 getSession: getOidcSession,
 setSession: setOidcSession,
 clearSession: clearOidcSession,
 startLogin: startOidcLogin,
 handleCallback: handleOidcCallback,
 refreshToken: refreshOidcAccessToken,
 getValidAccessToken: getValidOidcAccessToken,
 init: initOidcAuth
};
if (typeof window !== 'undefined') {
 window.FlightDeckAuth = FlightDeckAuth;
}
function _isProtectedApiUrl(url) {
 const u = String(url || '');
 if (!u.startsWith('/api/')) return false;
 const clean = u.split('?')[0];
 return u !== '/api/health' && clean !== '/api/auth/config' && clean !== '/api/auth/oidc/token';
}
function _hasAuthorizationHeader(headers) {
 if (!headers) return false;
 if (typeof headers.has === 'function') {
  return headers.has('Authorization') || headers.has('authorization');
 }
 return Object.keys(headers).some(function (k) {
  return String(k).toLowerCase() === 'authorization';
 });
}
function _withBearerHeader(options, token) {
 const opts = options ? Object.assign({}, options) : {};
 if (!token || _hasAuthorizationHeader(opts.headers)) {
  return opts;
 }
 const merged = {};
 if (opts.headers && typeof opts.headers.forEach === 'function') {
  opts.headers.forEach(function (v, k) { merged[k] = v; });
 } else if (opts.headers && typeof opts.headers === 'object') {
  Object.assign(merged, opts.headers);
 }
 merged['Authorization'] = 'Bearer ' + token;
 opts.headers = merged;
 return opts;
}
function _parseFetchResponse(r, onParsed) {
 const finish = function (data) {
  const ok = Boolean(r.ok);
  const status = Number(r.status) || 0;
  const fallbackMsg = isTelegramAuthError(status, data)
   ? 'Telegram session expired or unauthorized. Reopen the Mini App from Telegram.'
   : 'Request failed';
  const res = {
   ok: ok,
   status: status,
   data: data,
   errorMessage: ok ? '' : extractApiErrorMessage(data, status, fallbackMsg)
  };
  return typeof onParsed === 'function' ? onParsed(res) : res;
 };
 if (typeof r.text === 'function') {
  return r.text().then(function (raw) {
   let data = null;
   if (raw && typeof raw === 'string' && raw.trim()) {
    try { data = JSON.parse(raw); } catch (_) { data = null; }
   }
   return finish(data);
  }, function () { return finish(null); });
 }
 if (typeof r.json === 'function') {
  return r.json().then(finish, function () { return finish(null); });
 }
 return Promise.resolve(finish(null));
}
let _lastBillingRecoveryModalAt = 0;
function isBillingPaywallResponse(status, data) {
 const code = Number(status) || 0;
 if (code === 402) return true;
 if (code === 403 && data && typeof data === 'object') {
  const errCode = String(data.error || data.reason || '').toLowerCase();
  if (errCode === 'seat_limit_exceeded') return true;
 }
 return false;
}
if (typeof window !== 'undefined') {
 window.isBillingPaywallResponse = isBillingPaywallResponse;
}
function _handleBillingEntitlementStatus(res, opts) {
 if (!res || res.ok) return res;
 if (opts && opts.skipBillingModal) return res;
 if (!isBillingPaywallResponse(res.status, res.data)) return res;
 if (typeof window !== 'undefined' && typeof window.openBillingRecoveryModal === 'function') {
  _lastBillingRecoveryModalAt = Date.now();
  res._billingModalHandled = true;
  try {
   window.openBillingRecoveryModal(res);
  } catch (err) {
   console.warn('[flightdeck] failed to open billing recovery modal:', err);
  }
 }
 return res;
}
let _authBannerDismissedKey = '';
const _byId = (id) => (typeof document !== 'undefined' && typeof document.getElementById === 'function' ? document.getElementById(id) : null);
const _qs = (sel) => (typeof document !== 'undefined' && typeof document.querySelector === 'function' ? document.querySelector(sel) : null);
function _formatAuthNotificationText(status, rawMessage, data) {
 const errCode = data && typeof data.error === 'string' ? data.error.trim().toUpperCase() : '';
 const cleanRaw = String(rawMessage || '').trim();
 const isVerbose = errCode === 'CF_ACCESS_REQUIRED' || /Verified OIDC JWT|Cloudflare Access|X-FlightDeck-Token|Authorization:\s*Bearer|FLIGHTDECK_API_TOKEN|Telegram initData|scoped API key|Local auth opt-out/i.test(cleanRaw);
 const appendPreserved = (msg) => (/unsynced local changes|local changes are preserved|changes are preserved/i.test(cleanRaw) ? msg : msg + (/[.!?]$/.test(msg) ? ' ' : '. ') + 'Unsynced local changes are preserved.');
 if (isTelegramAuthError(status, data)) {
  if (status === 401) return cleanRaw && !isVerbose && cleanRaw.length <= 120 ? appendPreserved(cleanRaw) : _TMA_401_MSG;
  return cleanRaw && !isVerbose && cleanRaw.length <= 120 ? cleanRaw : 'Telegram session expired or unauthorized. Reopen FlightDeck from Telegram.';
 }
 const isBranding = Boolean(typeof document !== 'undefined' && document.body && document.body.dataset && document.body.dataset.brandingStudio);
 if (status === 401) return cleanRaw && cleanRaw.length <= 110 && !isVerbose ? appendPreserved(cleanRaw) : _AUTH_401_MSG;
 if (data && (data.error === 'FORBIDDEN_ADMIN_ONLY' || data.error === 'FORBIDDEN_TENANT_SCOPE') && cleanRaw && cleanRaw.length <= 120) return cleanRaw;
 if (cleanRaw && cleanRaw.length <= 110 && !isVerbose) return cleanRaw;
 return isBranding ? 'Sign in required — previewing locally with procedural SVGs.' : 'Sign in required — sign in or enter an API token.';
}
function _mountAuthNotificationSlot() {
 if (typeof document === 'undefined' || !document.createElement) return null;
 let slot = _byId('fd-auth-notification-slot');
 if (slot) return slot;
 const mk = (tag, cls, attrs, txt) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (attrs) Object.keys(attrs).forEach((k) => { if (k === 'id' || k === 'type' || k === 'hidden') n[k] = attrs[k]; else n.setAttribute(k, attrs[k]); });
  if (txt) n.textContent = txt;
  return n;
 };
 slot = mk('section', 'fd-auth-slot', { id: 'fd-auth-notification-slot', role: 'region', 'aria-label': 'Authentication status', hidden: true });
 if (slot.dataset) { slot.dataset.tone = 'error'; slot.dataset.authSlot = 'true'; }
 const bar = mk('div', 'fd-auth-bar fd-auth-banner', { id: 'flightdeck-auth-banner', role: 'status', 'aria-live': 'polite', hidden: true });
 const copy = mk('div', 'fd-auth-bar-copy fd-auth-banner-content');
 if (typeof document.createElementNS === 'function') {
  const ns = (t, a) => { const n = document.createElementNS('http://www.w3.org/2000/svg', t); Object.keys(a).forEach((k) => n.setAttribute(k, a[k])); return n; };
  const svg = ns('svg', { class: 'fd-auth-icon', width: '16', height: '16', viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '2', 'aria-hidden': 'true' });
  svg.appendChild(ns('path', { d: 'M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z' }));
  svg.appendChild(ns('line', { x1: '12', y1: '9', x2: '12', y2: '13' }));
  svg.appendChild(ns('line', { x1: '12', y1: '17', x2: '12.01', y2: '17' }));
  copy.appendChild(svg);
 }
 const msgEl = mk('span', 'fd-auth-message fd-auth-banner-msg', { id: 'flightdeck-auth-banner-msg', role: 'alert', 'aria-live': 'assertive' });
 copy.appendChild(mk('span', 'fd-auth-status-label fd-auth-banner-tag', null, 'STATUS:'));
 copy.appendChild(msgEl);
 const actions = mk('div', 'fd-auth-bar-actions');
 const toggleBtn = mk('button', 'fd-auth-btn fd-auth-btn--accent', { id: 'fd-auth-toggle-drawer', type: 'button', 'aria-expanded': 'false', 'aria-controls': 'fd-auth-signin-drawer' }, 'Sign In / Token');
 actions.appendChild(toggleBtn);
 const dismissBtn = mk('button', 'fd-auth-btn fd-auth-btn--ghost fd-auth-banner-dismiss', { id: 'fd-auth-dismiss-btn', type: 'button', 'aria-label': 'Dismiss authentication notice' }, 'Dismiss');
 bar.appendChild(copy); bar.appendChild(actions); bar.appendChild(dismissBtn);
 const drawer = mk('form', 'fd-auth-drawer', { id: 'fd-auth-signin-drawer', hidden: true });
 const fieldWrap = mk('div', 'fd-auth-drawer-field');
 const tokenInput = mk('input', 'fd-auth-token-input', { id: 'fd-auth-token-input', type: 'password', autocomplete: 'off', spellcheck: 'false', placeholder: 'Enter token or session key...' });
 fieldWrap.appendChild(mk('label', 'fd-auth-drawer-label', { for: 'fd-auth-token-input' }, 'API TOKEN OR SESSION KEY'));
 fieldWrap.appendChild(tokenInput);
 const drawerActions = mk('div', 'fd-auth-drawer-actions');
 const oidcBtn = mk('button', 'fd-auth-btn fd-auth-btn--ghost', { id: 'fd-auth-oidc-btn', type: 'button' }, 'Sign in with OIDC');
 drawerActions.appendChild(mk('button', 'fd-auth-btn fd-auth-btn--solid', { id: 'fd-auth-submit-btn', type: 'submit' }, 'Authenticate & Retry'));
 drawerActions.appendChild(oidcBtn);
 drawer.appendChild(fieldWrap); drawer.appendChild(drawerActions);
 slot.appendChild(bar); slot.appendChild(drawer);
 slot._barEl = bar; slot._msgEl = msgEl; slot._toggleBtn = toggleBtn; slot._drawerEl = drawer; slot._tokenInput = tokenInput;
 toggleBtn.addEventListener('click', () => toggleAuthDrawer());
 dismissBtn.addEventListener('click', () => hideAuthNotification(true));
 drawer.addEventListener('submit', (ev) => {
  if (ev && typeof ev.preventDefault === 'function') ev.preventDefault();
  const rawToken = String(tokenInput.value || '').trim();
  if (!rawToken) {
   msgEl.textContent = 'Enter an API token or session key to authenticate.';
   if (typeof tokenInput.focus === 'function') tokenInput.focus();
   return;
  }
  setAuthToken(rawToken);
  tokenInput.value = '';
  _authBannerDismissedKey = '';
  hideAuthNotification(false);
  if (typeof fetchWhoAmI === 'function') fetchWhoAmI().catch((err) => console.warn('[flightdeck]', err));
  if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
   try {
    const retryEvent = typeof CustomEvent === 'function' ? new CustomEvent('flightdeck:auth-retry', { detail: { hasToken: true } }) : (typeof Event === 'function' ? new Event('flightdeck:auth-retry') : null);
    if (retryEvent) window.dispatchEvent(retryEvent);
   } catch (err) { console.warn('[flightdeck] auth-retry event dispatch failed:', err); }
  }
 });
 oidcBtn.addEventListener('click', () => {
  initOidcAuth()
   .then((res) => { if (res && res.config) startOidcLogin(res.config); else msgEl.textContent = 'OIDC login is not configured — enter an API token instead.'; })
   .catch((err) => { console.warn('[flightdeck] OIDC sign-in trigger failed:', err); msgEl.textContent = 'Unable to reach OIDC configuration — enter an API token instead.'; });
 });
 const bannerHost = _qs('[data-auth-banner-slot]');
 if (bannerHost && typeof bannerHost.appendChild === 'function') {
  bannerHost.hidden = false; bannerHost.appendChild(slot);
 } else {
  const header = _qs('header');
  if (header && header.parentNode && typeof header.parentNode.insertBefore === 'function') {
   header.parentNode.insertBefore(slot, header.nextSibling || null);
  } else {
   const mainEl = _qs('main');
   if (mainEl && typeof mainEl.insertBefore === 'function') mainEl.insertBefore(slot, mainEl.firstChild || null);
   else if (mainEl && typeof mainEl.appendChild === 'function') mainEl.appendChild(slot);
   else if (document.body) {
    if (typeof document.body.insertBefore === 'function' && document.body.firstChild) document.body.insertBefore(slot, document.body.firstChild);
    else if (typeof document.body.appendChild === 'function') document.body.appendChild(slot);
   }
  }
 }
 return slot;
}
function hasActiveAuthBanner() {
 const bar = _byId('flightdeck-auth-banner');
 const slot = _byId('fd-auth-notification-slot');
 return bar && slot ? Boolean(!bar.hidden && !slot.hidden) : Boolean((bar && !bar.hidden) || (slot && !slot.hidden));
}
const _isTmaAuthHost = () => Boolean(_byId('tma-auth-banner'));
function showAuthNotification(status, message, data) {
 const displayText = _formatAuthNotificationText(status, message, data);
 if (_isTmaAuthHost()) return displayText;
 const authKey = String(status || 403) + ':' + displayText;
 if (_authBannerDismissedKey && _authBannerDismissedKey === authKey) return displayText;
 const slot = _mountAuthNotificationSlot();
 if (!slot) return displayText;
 const bannerHost = _qs('[data-auth-banner-slot]');
 if (bannerHost) bannerHost.hidden = false;
 const bar = slot._barEl || _byId('flightdeck-auth-banner');
 if (slot.dataset) { slot.dataset.status = String(status || ''); slot.dataset.tone = 'error'; slot.dataset.authKey = authKey; }
 if (bar && bar.dataset) { bar.dataset.status = String(status || ''); bar.dataset.authKey = authKey; }
 const msgEl = slot._msgEl || _byId('flightdeck-auth-banner-msg');
 if (msgEl) msgEl.textContent = displayText; else slot.textContent = displayText;
 if (bar) bar.hidden = false;
 slot.hidden = false;
 return displayText;
}
function hideAuthNotification(markDismissed) {
 const slot = _byId('fd-auth-notification-slot');
 const bar = (slot && slot._barEl) || _byId('flightdeck-auth-banner');
 if (markDismissed) _authBannerDismissedKey = (bar && bar.dataset && bar.dataset.authKey) || (slot && slot.dataset && slot.dataset.authKey) || 'dismissed';
 if (bar) bar.hidden = true;
 if (slot) {
  slot.hidden = true;
  const drawer = slot._drawerEl || _byId('fd-auth-signin-drawer');
  const toggleBtn = slot._toggleBtn || _byId('fd-auth-toggle-drawer');
  if (drawer) drawer.hidden = true;
  if (toggleBtn) toggleBtn.setAttribute('aria-expanded', 'false');
 }
 const bannerHost = _qs('[data-auth-banner-slot]');
 if (bannerHost) bannerHost.hidden = true;
}
function showAuthBanner(message, status) {
 if (typeof document === 'undefined' || !document.body) return false;
 showAuthNotification(status || 403, message, null);
 return true;
}
function hideAuthBanner(markDismissed) { hideAuthNotification(markDismissed); }
function toggleAuthDrawer(forceOpen) {
 const slot = _mountAuthNotificationSlot();
 if (!slot) return false;
 const bar = slot._barEl || _byId('flightdeck-auth-banner');
 const drawer = slot._drawerEl || _byId('fd-auth-signin-drawer');
 const toggleBtn = slot._toggleBtn || _byId('fd-auth-toggle-drawer');
 const tokenInput = slot._tokenInput || _byId('fd-auth-token-input');
 if (!drawer) return false;
 const nextOpen = typeof forceOpen === 'boolean' ? forceOpen : Boolean(drawer.hidden);
 const tma = _isTmaAuthHost();
 const bannerHost = _qs('[data-auth-banner-slot]');
 if (bannerHost) bannerHost.hidden = tma && !nextOpen;
 slot.hidden = tma && !nextOpen;
 if (bar) bar.hidden = tma;
 drawer.hidden = !nextOpen;
 if (toggleBtn) toggleBtn.setAttribute('aria-expanded', String(nextOpen));
 if (nextOpen && tokenInput && typeof tokenInput.focus === 'function') tokenInput.focus();
 return nextOpen;
}
if (typeof window !== 'undefined') {
 Object.assign(window, { showAuthNotification, hideAuthNotification, toggleAuthDrawer, hasActiveAuthBanner, showAuthBanner, hideAuthBanner });
}
function _handleNonOidcAuthStatus(res) {
 if (!res) return res;
 if (res.ok) { if (getAuthToken() && hasActiveAuthBanner()) hideAuthNotification(false); return res; }
 const status = Number(res.status) || 0;
 const data = res.data;
 const isTg = isTelegramAuthError(status, data);
 const fallbackMsg = isTg ? 'Telegram session expired or unauthorized. Reopen the Mini App from Telegram.' : 'Request failed';
 let errorMessage = res.errorMessage || extractApiErrorMessage(data, status, fallbackMsg);
 const noMsg = !data || (!data.message && !data.error);
 const tma = _isTmaAuthHost();
 const notify = (c) => (tma ? _formatAuthNotificationText(c, errorMessage, data) : showAuthNotification(c, errorMessage, data));
 if (status === 401) {
  clearAuthCredentials();
  if (noMsg) errorMessage = isTg ? _TMA_401_MSG : _AUTH_401_MSG;
  errorMessage = notify(401);
 } else if (status === 402) {
  if (noMsg) errorMessage = 'Active workspace subscription or quota required (HTTP 402).';
 } else if (status === 403) {
  if (noMsg) errorMessage = isTg ? fallbackMsg : 'Permission denied for your tenant or role (HTTP 403).';
  if (!(isBillingPaywallResponse(status, data) && typeof window !== 'undefined' && typeof window.openBillingRecoveryModal === 'function')) {
   errorMessage = notify(403);
  }
 }
 return { ok: false, status, data, errorMessage };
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
  } catch (err) {
   console.warn('[flightdeck]', err);
  }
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
  } catch (err) {
   console.warn('[flightdeck]', err);
  }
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
  } catch (err) {
   console.warn('[flightdeck]', err);
  }
 }
 return null;
}
function clearAuthCredentials() {
 _memoryAuthToken = '';
 _memoryAuthSession = null;
 if (typeof window !== 'undefined' && 'FLIGHTDECK_AUTH_TOKEN' in window) window.FLIGHTDECK_AUTH_TOKEN = '';
 const ss = _safeSessionStorage();
 if (ss) {
  try { ss.removeItem(AUTH_TOKEN_STORAGE_KEY); ss.removeItem(AUTH_SESSION_STORAGE_KEY); } catch (err) { console.warn('[fd]', err); }
 }
}
function clearAuthSession() {
 clearAuthCredentials();
 try { clearTenantState(); } catch (err) { console.warn('[fd]', err); }
 _activeTenantId = '';
 const ls = _safeLocalStorage();
 if (ls) { try { ls.removeItem(TENANT_STORAGE_KEY); } catch (err) { console.warn('[fd]', err); } }
}
function _buildAuthFetchOptions(options) {
 const opts = options && typeof options === 'object' ? Object.assign({}, options) : {};
 const token = getAuthToken();
 if (token) {
  const h = Object.assign({}, opts.headers || {});
  if (!Object.keys(h).some((k) => { const l = String(k).toLowerCase(); return l === 'authorization' || l === 'x-flightdeck-token'; })) {
   h['Authorization'] = 'Bearer ' + token;
  }
  opts.headers = h;
 }
 if (!opts.credentials) opts.credentials = 'same-origin';
 return opts;
}
function getTelegramInitData() {
 try {
  const raw = window && window.Telegram && window.Telegram.WebApp && window.Telegram.WebApp.initData;
  return typeof raw === 'string' && raw.trim() ? raw.trim() : '';
 } catch (_) { return ''; }
}
function withApiAuthHeaders(options) {
 const opts = options ? Object.assign({}, options) : {};
 const initData = getTelegramInitData();
 if (!initData) return opts;
 if (typeof Headers !== 'undefined' && opts.headers instanceof Headers) {
  const h = new Headers(opts.headers);
  if (!h.has('X-Telegram-Init-Data')) h.set('X-Telegram-Init-Data', initData);
  opts.headers = h;
 } else {
  const h = Object.assign({}, opts.headers || {});
  if (!Object.keys(h).some((k) => k.toLowerCase() === 'x-telegram-init-data')) h['X-Telegram-Init-Data'] = initData;
  opts.headers = h;
 }
 return opts;
}
function _normWhoAmI(data) {
 let tid = normalizeTenantId((data && (data.tenant_id || data.tenant_slug)) || '');
 if (tid === 'spatialops-internal') tid = 'internal';
 const uid = data && typeof data === 'object' ? String(data.user_id || data.sub || data.email || '').trim().toLowerCase() : '';
 return { tid, uid };
}
function _parseOwner(o, fallbackTid) {
 if (!o || typeof o !== 'object' || (!o.tenant_id && !o.user_id)) return null;
 return { tenant_id: normalizeTenantId(o.tenant_id || fallbackTid || ''), user_id: String(o.user_id || '').trim().toLowerCase() };
}
function _readGlobalMeta() {
 try {
  const ls = _safeLocalStorage();
  const parsed = ls && ls.getItem(SYNC_META_STORAGE_KEY) ? JSON.parse(ls.getItem(SYNC_META_STORAGE_KEY)) : null;
  return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
 } catch (err) { console.warn('[fd]', err); return {}; }
}
function getStoredAuthOwner(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 return (tid ? _parseOwner((readSyncMetaMap(tid) || {}).__auth_owner__, tid) : null) || _parseOwner(_readGlobalMeta().__auth_owner__, '');
}
function setStoredAuthOwner(owner, tenantId) {
 if (!owner || typeof owner !== 'object') return;
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : normalizeTenantId(owner.tenant_id || getActiveTenantId());
 const norm = { tenant_id: tid, user_id: String(owner.user_id || '').trim().toLowerCase(), updated_at: new Date().toISOString() };
 if (tid) { const m = readSyncMetaMap(tid); m.__auth_owner__ = norm; writeSyncMetaMap(m, tid); }
 try {
  const ls = _safeLocalStorage();
  if (ls) { const g = _readGlobalMeta(); g.__auth_owner__ = norm; ls.setItem(SYNC_META_STORAGE_KEY, JSON.stringify(g)); }
 } catch (err) { console.warn('[fd]', err); }
}
function _clearAuthPausedState(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (tid) delete _authPausedByTenant[tid];
 const map = readOutboxMap(tid);
 let dirty = false;
 Object.keys(map).forEach((m) => {
  if (!Array.isArray(map[m])) return;
  map[m].forEach((e) => {
   if (e && e.status === 'auth_paused') { e.status = 'pending'; delete e.errorStatus; delete e.errorMessage; dirty = true; }
  });
 });
 if (dirty) writeOutboxMap(map, tid);
 if (!tid || !getIndexedDBRef()) { emitSyncStatusChange(); return Promise.resolve(); }
 return readOfflineMutations(tid).then((items) => {
  const paused = items.filter((it) => it && it.status === 'auth_paused');
  if (!paused.length) return refreshIdbQueueCache(tid);
  return paused.reduce((p, it) => p.then(() => {
   const next = Object.assign({}, it, { status: 'pending' });
   delete next.errorStatus; delete next.errorMessage;
   return updateOfflineMutation(next, tid);
  }), Promise.resolve());
 });
}
function _resumePreservedQueuesAfterAuth(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 return _clearAuthPausedState(tid).then(() => {
  if (typeof flushOfflineQueue === 'function') {
   return Promise.resolve().then(() => flushOfflineQueue({ tenantId: tid })).catch((err) => console.warn('[fd]', err));
  }
  return undefined;
 });
}
function fetchWhoAmI() {
 return apiFetch('/api/auth/whoami').then((res) => {
  if (!res || !res.ok || !res.data || typeof res.data !== 'object') return res;
  const { tid: rawTid, uid: resolvedUserId } = _normWhoAmI(res.data);
  const prevTid = getActiveTenantId();
  const reqTid = getRequestTenantId();
  const resolvedTid = (rawTid === 'internal' && (prevTid || (reqTid !== 'internal' ? reqTid : ''))) || rawTid;
  const prevOwner = getStoredAuthOwner(prevTid || resolvedTid);
  const hasPrev = Boolean(prevOwner && (prevOwner.tenant_id || prevOwner.user_id));
  const mismatch = Boolean(hasPrev && ((prevOwner.tenant_id && resolvedTid && prevOwner.tenant_id !== resolvedTid) || ((prevOwner.user_id || resolvedUserId) && prevOwner.user_id !== resolvedUserId)));
  const finalize = () => {
   _memoryAuthSession = res.data;
   if (resolvedTid) setActiveTenantId(resolvedTid);
   const activeTid = resolvedTid || getActiveTenantId();
   const wasPaused = Boolean(_authPausedByTenant[activeTid] || (prevTid && _authPausedByTenant[prevTid]));
   setStoredAuthOwner({ tenant_id: activeTid, user_id: resolvedUserId }, activeTid);
   const ss = _safeSessionStorage();
   if (ss) {
    try { ss.setItem(AUTH_SESSION_STORAGE_KEY, JSON.stringify(res.data)); }
    catch (err) { console.warn('[fd]', err); }
   }
   if (typeof hideAuthNotification === 'function' && hasActiveAuthBanner()) hideAuthNotification(false);
   return (!mismatch && (hasPrev || wasPaused)) ? _resumePreservedQueuesAfterAuth(activeTid).then(() => res) : res;
  };
  if (mismatch) {
   return Promise.resolve(clearTenantState((prevOwner && prevOwner.tenant_id) || prevTid || resolvedTid))
    .catch((err) => console.warn('[fd]', err))
    .then(finalize);
  }
  return finalize();
 });
}
if (typeof window !== 'undefined') {
 window.getAuthToken = getAuthToken;
 window.setAuthToken = setAuthToken;
 window.getAuthSession = getAuthSession;
 window.clearAuthCredentials = clearAuthCredentials;
 window.clearAuthSession = clearAuthSession;
 window.getStoredAuthOwner = getStoredAuthOwner;
 window.fetchWhoAmI = fetchWhoAmI;
}
function authFetch(url, options) {
 return fetch(url, withApiAuthHeaders(options));
}
function _parseDedupReadUrl(url) {
 if (typeof url !== 'string' || !url) return null;
 let clean = url.split('#')[0];
 if (clean.indexOf('://') !== -1) {
  const slashIdx = clean.indexOf('/', clean.indexOf('://') + 3);
  clean = slashIdx >= 0 ? clean.slice(slashIdx) : '/';
 }
 const qIdx = clean.indexOf('?');
 let path = qIdx >= 0 ? clean.slice(0, qIdx) : clean;
 const rawQuery = qIdx >= 0 ? clean.slice(qIdx + 1) : '';
 if (path.length > 1 && path.endsWith('/')) {
  path = path.slice(0, -1);
 }
 if (path !== '/api/state' && path !== '/api/stage02/files' && path !== '/api/events') {
  return null;
 }
 let query = '';
 let matterId = '';
 if (rawQuery) {
  const parts = rawQuery.split('&').filter(Boolean);
  parts.sort();
  query = parts.join('&');
  for (let i = 0; i < parts.length; i++) {
   const eqIdx = parts[i].indexOf('=');
   const k = eqIdx >= 0 ? parts[i].slice(0, eqIdx) : parts[i];
   if (k === 'matter_id' && eqIdx >= 0) {
    try {
     matterId = decodeURIComponent(parts[i].slice(eqIdx + 1));
    } catch (err) {
     console.warn('[flightdeck] decode matter_id failed:', err);
     matterId = parts[i].slice(eqIdx + 1);
    }
   }
  }
 }
 return { path: path, query: query, matterId: matterId };
}
function _extractMatterIdForWrite(url, opts) {
 if (opts && typeof opts.matterId === 'string' && opts.matterId.trim()) {
  return opts.matterId.trim();
 }
 if (typeof url === 'string' && url.indexOf('matter_id=') !== -1) {
  const qIdx = url.indexOf('?');
  if (qIdx >= 0) {
   const parts = url.slice(qIdx + 1).split('#')[0].split('&');
   for (let i = 0; i < parts.length; i++) {
    if (parts[i].indexOf('matter_id=') === 0) {
     try {
      return decodeURIComponent(parts[i].slice(10));
     } catch (err) {
      console.warn('[flightdeck] decode write matter_id failed:', err);
      return parts[i].slice(10);
     }
    }
   }
  }
 }
 if (opts && typeof opts.body === 'string' && opts.body.trim().charAt(0) === '{') {
  try {
   const parsedBody = JSON.parse(opts.body);
   if (parsedBody && typeof parsedBody.matter_id === 'string' && parsedBody.matter_id.trim()) {
    return parsedBody.matter_id.trim();
   }
  } catch (err) {
   console.warn('[flightdeck] parse write body matter_id skipped:', err);
  }
 }
 return typeof activeMatterId === 'function' ? activeMatterId() : '';
}
function onReadCacheInvalidate(listener) {
 if (typeof listener !== 'function') return;
 if (_readCacheInvalidationListeners.indexOf(listener) === -1) {
  _readCacheInvalidationListeners.push(listener);
 }
}
function invalidateMatterReadCache(matterId, options) {
 const opts = options && typeof options === 'object' ? options : {};
 const tid = opts.tenantId !== undefined ? normalizeTenantId(opts.tenantId) : getActiveTenantId();
 const mid = matterId ? String(matterId) : '';
 const preserveRailInspector = Boolean(opts.preserveRailInspectorCache);
 Object.keys(_inFlightReadMap).forEach(function (key) {
  const entry = _inFlightReadMap[key];
  if (!entry) {
   delete _inFlightReadMap[key];
   return;
  }
  if (!mid) {
   delete _inFlightReadMap[key];
   return;
  }
  if (entry.tenantId !== tid) return;
  if (entry.matterId && entry.matterId !== mid) return;
  if (preserveRailInspector && entry.path !== '/api/state') return;
  delete _inFlightReadMap[key];
 });
 if (!mid) {
  Object.keys(_bootSyncPromises).forEach(function (k) {
   delete _bootSyncPromises[k];
  });
 }
 _readCacheInvalidationListeners.forEach(function (fn) {
  try {
   fn(mid, {
    tenantId: tid,
    preserveRailInspectorCache: preserveRailInspector
   });
  } catch (err) {
   console.warn('[flightdeck] read cache invalidation listener failed:', err);
  }
 });
}
function registerMatterBootSync(matterId, promise) {
 const mid = matterId || (typeof activeMatterId === 'function' ? activeMatterId() : '');
 if (!mid || !promise || typeof promise.then !== 'function') return promise;
 const key = getActiveTenantId() + '\n' + mid;
 const tracked = Promise.resolve(promise).then(function (res) {
  if (_bootSyncPromises[key] === tracked) {
   delete _bootSyncPromises[key];
  }
  return res;
 }, function (err) {
  if (_bootSyncPromises[key] === tracked) {
   delete _bootSyncPromises[key];
  }
  throw err;
 });
 _bootSyncPromises[key] = tracked;
 return tracked;
}
function getMatterBootSync(matterId) {
 const mid = matterId || (typeof activeMatterId === 'function' ? activeMatterId() : '');
 if (!mid) return null;
 const key = getActiveTenantId() + '\n' + mid;
 return Object.prototype.hasOwnProperty.call(_bootSyncPromises, key) ? _bootSyncPromises[key] : null;
}
function fetchMatterState(matterId, options) {
 const mid = matterId !== undefined && matterId !== null
  ? String(matterId)
  : (typeof activeMatterId === 'function' ? activeMatterId() : '');
 if (!mid) return Promise.resolve(null);
 const url = '/api/state?matter_id=' + encodeURIComponent(mid);
 return apiFetch(url, options).then(function (res) {
  if (res && res.ok) {
   if (typeof setMatterNotFound === 'function') setMatterNotFound(mid, false);
   return res.data || null;
  }
  if (res && res.status === 404) {
   const missingId = (res.data && res.data.matter_id) || mid;
   if (typeof setMatterNotFound === 'function') setMatterNotFound(missingId, true);
  }
  return null;
 });
}
if (typeof window !== 'undefined') {
 window.invalidateMatterReadCache = invalidateMatterReadCache;
 window.onReadCacheInvalidate = onReadCacheInvalidate;
 window.fetchMatterState = fetchMatterState;
 window.registerMatterBootSync = registerMatterBootSync;
 window.getMatterBootSync = getMatterBootSync;
}
function isTelegramAuthError(status, data) {
 return (status === 401 || status === 403) &&
  Boolean(data && typeof data.error === 'string' && data.error.indexOf('TELEGRAM_') === 0);
}
function apiFetch(url, options) {
 const rawOpts = options && typeof options === 'object' ? options : {};
 const forceRefresh = Boolean(rawOpts.forceRefresh);
 const preserveRailInspectorCache = Boolean(rawOpts.preserveRailInspectorCache);
 const opts = _buildAuthFetchOptions(options);
 delete opts.forceRefresh;
 delete opts.preserveRailInspectorCache;
 delete opts.matterId;
 const method = (opts.method ? String(opts.method) : 'GET').toUpperCase();
 const isWrite = method !== 'GET' && method !== 'HEAD' && method !== 'OPTIONS';
 const wantOidc = !getTelegramInitData() && _isProtectedApiUrl(url);
 const dedupInfo = method === 'GET' ? _parseDedupReadUrl(url) : null;
 const activeTid = getActiveTenantId();
 const dedupKey = dedupInfo
  ? (activeTid + '\n' + dedupInfo.path + (dedupInfo.query ? ('?' + dedupInfo.query) : ''))
  : '';
 if (dedupKey && !forceRefresh && Object.prototype.hasOwnProperty.call(_inFlightReadMap, dedupKey)) {
  return _inFlightReadMap[dedupKey].promise;
 }
 let writeTargetMid = '';
 if (isWrite) {
  writeTargetMid = _extractMatterIdForWrite(url, rawOpts);
  invalidateMatterReadCache(writeTargetMid, preserveRailInspectorCache ? { preserveRailInspectorCache: true } : undefined);
 }
 let fetchOpts = opts;
 let queuedHeaders = null;
 let idemKey = '';
 if (typeof url === 'string' && url.startsWith('/api/')) {
  fetchOpts = Object.assign({}, fetchOpts || {});
  fetchOpts.headers = withTenantHeaders(fetchOpts.headers);
 }
 if (isWrite) {
  queuedHeaders = normalizeRequestHeaders(fetchOpts.headers);
  idemKey = ensureIdempotencyKeyHeader(queuedHeaders);
  fetchOpts = Object.assign({}, fetchOpts, { method: method, headers: queuedHeaders });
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
   if (_isQuotaError(idbErr)) {
    const msg = _notifyStorageQuota('offline queue', idbErr);
    return { ok: false, status: 0, queued: false, quotaExceeded: true, data: null, errorMessage: msg };
   }
   console.warn('[flightdeck] offline queue unavailable, degrading to direct fetch error:', idbErr);
   return null;
  });
 }
 function finalizeRes(res, includeNonOidc) {
  const out = _handleBillingEntitlementStatus(includeNonOidc ? _handleNonOidcAuthStatus(res) : res, opts);
  if (isWrite && out && out.ok) {
   invalidateMatterReadCache(writeTargetMid, preserveRailInspectorCache ? { preserveRailInspectorCache: true } : undefined);
  }
  return out;
 }
 function executeRequest(oidcCfg) {
  if (!oidcCfg) {
   if (isWrite && isBrowserOffline()) {
    return tryQueueOffline('browser offline').then(function (queuedRes) {
     if (queuedRes) return queuedRes;
     return Promise.resolve()
      .then(function () { return authFetch(url, fetchOpts); })
      .then(function (r) { return _parseFetchResponse(r, function (res) { return finalizeRes(res, true); }); })
      .catch(function (err) {
       console.warn('[flightdeck] apiFetch offline direct fetch failed:', url, err);
       const msg = err && err.message ? ('Network error: ' + err.message) : 'Offline · backend unreachable';
       return { ok: false, status: 0, data: null, errorMessage: msg };
      });
    });
   }
   let rawPromise;
   try {
    rawPromise = Promise.resolve(authFetch(url, fetchOpts));
   } catch (syncErr) {
    rawPromise = Promise.reject(syncErr);
   }
   return rawPromise
    .then(function (r) { return _parseFetchResponse(r, function (res) { return finalizeRes(res, true); }); })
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
  return getValidOidcAccessToken(oidcCfg, false)
   .then(function (token) {
    if (!token && !_hasAuthorizationHeader(fetchOpts && fetchOpts.headers)) {
     startOidcLogin(oidcCfg);
     return {
      ok: false,
      status: 401,
      data: { error: 'OIDC_LOGIN_REQUIRED' },
      errorMessage: 'Session expired · redirecting to OIDC login'
     };
    }
    const reqOpts = _withBearerHeader(fetchOpts, token);
    return Promise.resolve()
     .then(function () {
      return fetch(url, reqOpts);
     })
     .then(_parseFetchResponse)
     .then(function (parsed) {
      if (parsed.status !== 401 || _hasAuthorizationHeader(fetchOpts && fetchOpts.headers)) {
       return parsed;
      }
      return getValidOidcAccessToken(oidcCfg, true).then(function (freshToken) {
       if (!freshToken) {
        startOidcLogin(oidcCfg);
        return parsed;
       }
       const retryOpts = _withBearerHeader(fetchOpts, freshToken);
       return Promise.resolve()
        .then(function () {
         return fetch(url, retryOpts);
        })
        .then(_parseFetchResponse);
      });
     })
     .then(function (res) { return finalizeRes(res, false); });
   })
   .catch(function (err) {
    if (err && err.oidcUnreachable) {
     _oidcOfflineReadOnly = true;
     if (isWrite) {
      return {
       ok: false,
       status: 503,
       data: { error: 'OIDC_UNREACHABLE_READ_ONLY' },
       offlineReadOnly: true,
       errorMessage: 'Identity provider unreachable · read-only cached mode active (mutations blocked)'
      };
     }
     return {
      ok: false,
      status: 0,
      data: null,
      offlineReadOnly: true,
      errorMessage: 'Identity provider unreachable · read-only cached mode active'
     };
    }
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
 let requestPromise = wantOidc && (_oidcInitPromise || _hasOidcCode())
  ? (_oidcInitPromise || initOidcAuth()).then(function () { return executeRequest(getOidcConfig()); })
  : executeRequest(wantOidc ? getOidcConfig() : null);
 if (dedupKey) {
  const entry = {
   promise: null,
   tenantId: activeTid,
   matterId: dedupInfo.matterId,
   path: dedupInfo.path
  };
  const cleanup = function () {
   if (_inFlightReadMap[dedupKey] === entry) {
    delete _inFlightReadMap[dedupKey];
   }
  };
  const trackedPromise = requestPromise.then(function (res) {
   cleanup();
   return res;
  }, function (err) {
   cleanup();
   throw err;
  });
  entry.promise = trackedPromise;
  _inFlightReadMap[dedupKey] = entry;
  return trackedPromise;
 }
 return requestPromise;
}
const _previewObjUrls = typeof WeakMap === 'function' ? new WeakMap() : null;
const _previewKeyUrls = Object.create(null);
const _previewObjSeq = typeof WeakMap === 'function' ? new WeakMap() : null;
const _previewKeySeq = Object.create(null);
function _bumpPreviewSeq(key) {
 if (!key) return 0;
 if (typeof key === 'object') {
  const next = ((_previewObjSeq ? _previewObjSeq.get(key) : key._fdPrevSeq) || 0) + 1;
  if (_previewObjSeq) _previewObjSeq.set(key, next); else key._fdPrevSeq = next;
  return next;
 }
 const k = String(key);
 _previewKeySeq[k] = (_previewKeySeq[k] || 0) + 1;
 return _previewKeySeq[k];
}
function _getPreviewSeq(key) {
 if (!key) return 0;
 if (typeof key === 'object') return (_previewObjSeq ? _previewObjSeq.get(key) : key._fdPrevSeq) || 0;
 return _previewKeySeq[String(key)] || 0;
}
function revokeAuthenticatedPreviewUrl(targetOrKey) {
 if (!targetOrKey) return false;
 _bumpPreviewSeq(targetOrKey);
 let prev = '';
 if (typeof targetOrKey === 'object') {
  prev = (_previewObjUrls ? _previewObjUrls.get(targetOrKey) : targetOrKey._fdBlobUrl) || '';
  if (_previewObjUrls) _previewObjUrls.delete(targetOrKey); else delete targetOrKey._fdBlobUrl;
 } else {
  const k = String(targetOrKey);
  prev = _previewKeyUrls[k] || '';
  delete _previewKeyUrls[k];
 }
 if (prev && typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') {
  try { URL.revokeObjectURL(prev); } catch (err) { console.warn('[flightdeck] revokeObjectURL failed:', err); }
  return true;
 }
 return false;
}
function _setTrackedPreviewUrl(key, objUrl) {
 if (!key || !objUrl) return;
 if (typeof key === 'object') {
  if (_previewObjUrls) _previewObjUrls.set(key, objUrl); else key._fdBlobUrl = objUrl;
 } else {
  _previewKeyUrls[String(key)] = objUrl;
 }
}
function _inferFileNameFromUrl(url, fallback) {
 if (typeof url === 'string' && url) {
  const qIdx = url.indexOf('?');
  if (qIdx >= 0) {
   const parts = url.slice(qIdx + 1).split('#')[0].split('&');
   for (let i = 0; i < parts.length; i++) {
    if (parts[i].indexOf('name=') === 0) {
     const raw = parts[i].slice(5);
     if (raw) {
      try { return decodeURIComponent(raw); } catch (err) { console.warn('[flightdeck] decode filename failed:', err); return raw; }
     }
    }
   }
  }
 }
 return fallback || 'deliverable';
}
function _extractHeaderVal(headers, name) {
 if (!headers) return '';
 if (typeof headers.get === 'function') return headers.get(name) || '';
 const low = name.toLowerCase();
 for (const k in headers) {
  if (Object.prototype.hasOwnProperty.call(headers, k) && k.toLowerCase() === low) return headers[k] || '';
 }
 return '';
}
function fetchAuthenticatedFileBlob(url, options) {
 const opts = options && typeof options === 'object' ? options : {};
 const errPrefix = opts.errorPrefix || 'File request';
 if (!url || url === '#') return Promise.resolve({ ok: false, status: 0, data: null, errorMessage: 'No file URL available' });
 const reqUrl = withTenantUrl(url);
 const rawOpts = Object.assign({ method: 'GET' }, opts);
 ['filename', 'fallbackFilename', 'silent', 'onError', 'onSuccess', 'fallbackEl', 'fallbackContainer', 'fallbackMessage', 'trackKey', 'popupWindow', 'revokeDelayMs', 'mode', 'unhideTarget', 'errorPrefix'].forEach((k) => { delete rawOpts[k]; });
 const baseOpts = _buildAuthFetchOptions(rawOpts);
 baseOpts.headers = withTenantHeaders(baseOpts.headers);
 const wantOidc = !getTelegramInitData() && _isProtectedApiUrl(reqUrl);
 const toastErr = (m) => { if (!opts.silent && typeof showToast === 'function' && typeof document !== 'undefined' && document && document.body) showToast(m, 'error'); };
 const runWithCfg = (oidcCfg) => !oidcCfg ? Promise.resolve().then(() => authFetch(reqUrl, baseOpts)) : getValidOidcAccessToken(oidcCfg, false).then((tok) => {
  if (!tok && !_hasAuthorizationHeader(baseOpts.headers)) { startOidcLogin(oidcCfg); return null; }
  return fetch(reqUrl, _withBearerHeader(baseOpts, tok)).then((r) => (r && r.status === 401 && !_hasAuthorizationHeader(baseOpts.headers))
   ? getValidOidcAccessToken(oidcCfg, true).then((t2) => t2 ? fetch(reqUrl, _withBearerHeader(baseOpts, t2)) : (startOidcLogin(oidcCfg), r))
   : r);
 });
 const startPromise = wantOidc && (_oidcInitPromise || _hasOidcCode())
  ? (_oidcInitPromise || initOidcAuth()).then(() => runWithCfg(getOidcConfig()))
  : runWithCfg(wantOidc ? getOidcConfig() : null);
 return startPromise.then((r) => {
  if (!r) {
   const msg = 'Session expired · redirecting to OIDC login';
   toastErr(msg);
   return { ok: false, status: 401, data: { error: 'OIDC_LOGIN_REQUIRED' }, errorMessage: msg };
  }
  if (!r.ok) {
   return _parseFetchResponse(r).then(_handleNonOidcAuthStatus).then((res) => _handleBillingEntitlementStatus(res, baseOpts)).then((res) => {
    const msg = (res && res.errorMessage) || (errPrefix + ' failed (HTTP ' + ((res && res.status) || 0) + ')');
    toastErr(msg);
    return Object.assign({}, res, { ok: false, errorMessage: msg });
   });
  }
  const cd = _extractHeaderVal(r.headers, 'content-disposition');
  const m = typeof cd === 'string' && cd.match(/filename\*=UTF-8''([^;]+)|filename="?([^";]+)"?/i);
  let fname = opts.filename || _inferFileNameFromUrl(reqUrl, opts.fallbackFilename || 'deliverable');
  if (m) {
   try { fname = decodeURIComponent((m[1] || m[2] || '').trim()) || fname; } catch (err) { console.warn('[flightdeck] decode Content-Disposition failed:', err); fname = (m[1] || m[2] || fname).trim(); }
  }
  const ctype = _extractHeaderVal(r.headers, 'content-type');
  const blobPromise = typeof r.blob === 'function'
   ? Promise.resolve(r.blob())
   : (typeof r.arrayBuffer === 'function'
    ? Promise.resolve(r.arrayBuffer()).then((buf) => (typeof Blob === 'function' ? new Blob([buf], ctype ? { type: ctype } : undefined) : { size: buf ? buf.byteLength : 0, type: ctype || '' }))
    : Promise.resolve(typeof Blob === 'function' ? new Blob([], ctype ? { type: ctype } : undefined) : { size: 0, type: ctype || '' }));
  return blobPromise.then((blob) => ({
   ok: true,
   status: Number(r.status) || 200,
   blob: blob,
   contentType: ctype || (blob && blob.type) || '',
   filename: fname,
   response: r
  }));
 }).catch((err) => {
  console.warn('[flightdeck] authenticated file fetch failed:', reqUrl, err);
  const msg = err && err.message ? (errPrefix + ' error: ' + err.message) : (errPrefix + ' failed');
  toastErr(msg);
  return { ok: false, status: 0, data: null, errorMessage: msg };
 });
}
function _triggerBlobDownload(blob, filename) {
 if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function' && typeof document !== 'undefined' && document.createElement) {
  const objUrl = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = objUrl;
  a.download = filename || 'deliverable';
  if (a.style) a.style.display = 'none';
  if (document.body && document.body.appendChild) document.body.appendChild(a);
  try {
   if (typeof a.click === 'function') a.click();
  } finally {
   if (a.parentNode && typeof a.parentNode.removeChild === 'function') a.parentNode.removeChild(a);
   else if (typeof a.remove === 'function') a.remove();
   setTimeout(() => { try { URL.revokeObjectURL(objUrl); } catch (err) { console.warn('[flightdeck] revokeObjectURL failed:', err); } }, 0);
  }
  return objUrl;
 }
 return '';
}
function downloadAuthenticatedFile(url, options) {
 const opts = Object.assign({ errorPrefix: 'File download' }, options || {});
 return fetchAuthenticatedFileBlob(url, opts).then((res) => {
  if (!res || !res.ok) return res;
  const fname = (opts && opts.filename) || res.filename || 'deliverable';
  _triggerBlobDownload(res.blob, fname);
  return { ok: true, status: res.status, filename: fname };
 });
}
function openAuthenticatedFileInTab(url, options) {
 const opts = Object.assign({ errorPrefix: 'Open file' }, options || {});
 let tab = opts.popupWindow || null;
 let openedHere = false;
 if (!tab && opts.preopen !== false && typeof window !== 'undefined' && typeof window.open === 'function') {
  tab = window.open('about:blank', '_blank');
  openedHere = Boolean(tab);
  if (tab) {
   try { tab.opener = null; } catch (err) { console.warn('[flightdeck] clear popup opener failed:', err); }
  }
 }
 return fetchAuthenticatedFileBlob(url, opts).then((res) => {
  if (!res || !res.ok) {
   if (tab && !tab.closed && (openedHere || opts.closePopupOnError !== false) && typeof tab.close === 'function') {
    try { tab.close(); } catch (err) { console.warn('[flightdeck] close popup failed:', err); }
   }
   return res;
  }
  const fname = (opts && opts.filename) || res.filename || 'deliverable';
  if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
   if (tab && !tab.closed && tab.location) {
    const objUrl = URL.createObjectURL(res.blob);
    try {
     tab.location.href = objUrl;
    } catch (err) {
     console.warn('[flightdeck] popup navigation failed, falling back to download:', err);
     try { URL.revokeObjectURL(objUrl); } catch (rErr) { console.warn('[flightdeck] revokeObjectURL failed:', rErr); }
     _triggerBlobDownload(res.blob, fname);
     return { ok: true, status: res.status, filename: fname, fallbackDownload: true };
    }
    const delay = typeof opts.revokeDelayMs === 'number' ? opts.revokeDelayMs : 60000;
    setTimeout(() => { try { URL.revokeObjectURL(objUrl); } catch (err) { console.warn('[flightdeck] revokeObjectURL failed:', err); } }, delay);
    return { ok: true, status: res.status, filename: fname, objectUrl: objUrl, openedInTab: true };
   }
   _triggerBlobDownload(res.blob, fname);
   return { ok: true, status: res.status, filename: fname, fallbackDownload: true };
  }
  return { ok: false, status: res.status, errorMessage: 'Browser Blob URL API unavailable' };
 });
}
function loadAuthenticatedPreview(targetEl, url, options) {
 const opts = options && typeof options === 'object' ? options : {};
 const trackKey = opts.trackKey || targetEl;
 if (!targetEl || !url || url === '#') return Promise.resolve({ ok: false, status: 0, errorMessage: 'Missing preview target or URL' });
 revokeAuthenticatedPreviewUrl(trackKey);
 const seq = _bumpPreviewSeq(trackKey);
 return fetchAuthenticatedFileBlob(url, Object.assign({ errorPrefix: 'Preview load' }, opts)).then((res) => {
  if (seq !== _getPreviewSeq(trackKey)) return { ok: false, stale: true };
  if (!res || !res.ok) {
   const errMsg = (opts.fallbackMessage ? (opts.fallbackMessage + ': ') : '') + ((res && res.errorMessage) || 'Unable to load authenticated preview.');
   if (opts.fallbackEl) {
    opts.fallbackEl.textContent = errMsg;
    opts.fallbackEl.hidden = false;
    targetEl.hidden = true;
   } else if (opts.fallbackContainer && typeof document !== 'undefined' && document.createElement) {
    opts.fallbackContainer.textContent = '';
    const errDiv = document.createElement('div');
    errDiv.className = 'fd-lightbox-empty';
    errDiv.setAttribute('role', 'alert');
    errDiv.textContent = errMsg;
    opts.fallbackContainer.appendChild(errDiv);
   }
   if (typeof opts.onError === 'function') opts.onError(res);
   return res;
  }
  if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
   return { ok: false, status: res.status, errorMessage: 'Browser Blob URL API unavailable' };
  }
  const objUrl = URL.createObjectURL(res.blob);
  _setTrackedPreviewUrl(trackKey, objUrl);
  targetEl.src = objUrl;
  if (opts.unhideTarget !== false) targetEl.hidden = false;
  if (opts.fallbackEl) opts.fallbackEl.hidden = true;
  const out = Object.assign({}, res, { objectUrl: objUrl });
  if (typeof opts.onSuccess === 'function') opts.onSuccess(out);
  return out;
 });
}
function bindAuthenticatedFileLink(el, options) {
 if (!el) return el;
 const opts = options && typeof options === 'object' ? options : {};
 const mode = opts.mode === 'download' ? 'download' : 'tab';
 if (opts.url !== undefined) {
  const raw = String(opts.url || '');
  el.href = raw && raw !== '#' ? withTenantUrl(raw) : '#';
  if (el.dataset) el.dataset.fdFileUrl = raw;
 }
 if (opts.filename !== undefined) {
  if (el.dataset) el.dataset.fdFileName = String(opts.filename || '');
  if (mode === 'download' && opts.filename && typeof el.setAttribute === 'function') {
   el.setAttribute('download', String(opts.filename));
  }
 }
 if (el.dataset) el.dataset.fdFileMode = mode;
 if (el.dataset && el.dataset.fdFileBound === '1') return el;
 if (el.dataset) el.dataset.fdFileBound = '1';
 if (typeof el.addEventListener === 'function') {
  el.addEventListener('click', (e) => {
   if (e && e.preventDefault) e.preventDefault();
   if (el.getAttribute && el.getAttribute('aria-disabled') === 'true') return;
   const targetUrl = (el.dataset && el.dataset.fdFileUrl) || (el.getAttribute ? el.getAttribute('href') : el.href);
   if (!targetUrl || targetUrl === '#') return;
   const activeMode = (el.dataset && el.dataset.fdFileMode) || (typeof el.hasAttribute === 'function' && el.hasAttribute('download') ? 'download' : 'tab');
   const fname = (el.dataset && el.dataset.fdFileName) || (el.getAttribute ? el.getAttribute('download') : '') || '';
   const callOpts = fname ? { filename: fname } : undefined;
   if (activeMode === 'download') downloadAuthenticatedFile(targetUrl, callOpts);
   else openAuthenticatedFileInTab(targetUrl, callOpts);
  });
 }
 return el;
}
function downloadAuthenticatedBundle(url, options) {
 if (!url || url === '#') return Promise.resolve({ ok: false, status: 0, data: null, errorMessage: 'No active matter bundle URL' });
 return downloadAuthenticatedFile(url, Object.assign({
  fallbackFilename: (activeMatterId() || 'flightdeck') + '_release_bundle.zip',
  errorPrefix: 'Bundle download'
 }, options || {}));
}
function bindBundleDownloadButton(el) {
 if (!el || (el.dataset && el.dataset.fdBundleBound === '1')) return el;
 if (el.dataset) el.dataset.fdBundleBound = '1';
 if (typeof el.addEventListener === 'function') {
  el.addEventListener('click', (e) => {
   const href = el.getAttribute ? el.getAttribute('href') : el.href;
   if (e && e.preventDefault) e.preventDefault();
   if (href && href !== '#' && (!el.getAttribute || el.getAttribute('aria-disabled') !== 'true')) downloadAuthenticatedBundle(href);
  });
 }
 return el;
}
function parseIsoTimestamp(ts) {
 if (!ts || typeof ts !== 'string') return NaN;
 const parsed = Date.parse(ts);
 return isNaN(parsed) ? NaN : parsed;
}
function isBrowserOnline() {
 return !isBrowserOffline();
}
function hasIndexedDB() {
 return typeof indexedDB !== 'undefined' && indexedDB !== null && typeof indexedDB.open === 'function';
}
function readOutboxMap(tenantId) {
 try {
  const raw = window.localStorage.getItem(getTenantOutboxStorageKey(tenantId));
  if (!raw) return {};
  const parsed = JSON.parse(raw);
  return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
 } catch (err) {
  console.warn('[flightdeck] failed to read outbox:', err);
  return {};
 }
}
function writeOutboxMap(map, tenantId) {
 try {
  window.localStorage.setItem(getTenantOutboxStorageKey(tenantId), JSON.stringify(map || {}));
 } catch (err) {
  console.warn('[flightdeck] failed to persist outbox:', err);
 }
}
function readSyncMetaMap(tenantId) {
 try {
  const raw = window.localStorage.getItem(getTenantSyncMetaStorageKey(tenantId));
  if (!raw) return {};
  const parsed = JSON.parse(raw);
  return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
 } catch (err) {
  console.warn('[flightdeck] failed to read sync meta:', err);
  return {};
 }
}
function writeSyncMetaMap(map, tenantId) {
 try {
  window.localStorage.setItem(getTenantSyncMetaStorageKey(tenantId), JSON.stringify(map || {}));
 } catch (err) {
  console.warn('[flightdeck] failed to persist sync meta:', err);
 }
}
function getMatterSyncMeta(matterId, tenantId) {
 const mid = matterId || activeMatterId();
 const map = readSyncMetaMap(tenantId);
 const entry = map[mid];
 if (!entry || typeof entry !== 'object') {
  return { updated_at: '', conflict: null, lastSyncedAt: null, lastLocalEditAt: null };
 }
 return {
  updated_at: entry.updated_at || entry.lastSyncedAt || '',
  conflict: entry.conflict || null,
  lastSyncedAt: entry.lastSyncedAt || entry.updated_at || null,
  lastLocalEditAt: entry.lastLocalEditAt || null
 };
}
function setMatterUpdatedAt(matterId, updatedAt) {
 if (!matterId || !updatedAt) return;
 const ts = String(updatedAt);
 const map = readSyncMetaMap();
 const prev = map[matterId] && typeof map[matterId] === 'object' ? map[matterId] : {};
 map[matterId] = Object.assign({}, prev, { updated_at: ts, lastSyncedAt: ts });
 writeSyncMetaMap(map);
}
function recordMatterSyncedAt(matterId, isoTs) {
 if (!matterId) return;
 setMatterUpdatedAt(matterId, isoTs || new Date().toISOString());
}
function recordMatterLocalEditAt(matterId, isoTs) {
 if (!matterId) return;
 const map = readSyncMetaMap();
 const prev = map[matterId] && typeof map[matterId] === 'object' ? map[matterId] : {};
 map[matterId] = Object.assign({}, prev, {
  lastLocalEditAt: isoTs || new Date().toISOString()
 });
 writeSyncMetaMap(map);
}
function getMatterConflict(matterId, tenantId) {
 const meta = getMatterSyncMeta(matterId, tenantId);
 return meta.conflict || null;
}
function setMatterConflict(matterId, conflict, tenantId) {
 const mid = matterId || activeMatterId();
 const map = readSyncMetaMap(tenantId);
 const prev = map[mid] && typeof map[mid] === 'object' ? map[mid] : {};
 map[mid] = Object.assign({}, prev, { conflict: conflict || null });
 writeSyncMetaMap(map, tenantId);
}
function getOutboxForMatter(matterId) {
 const mid = matterId || activeMatterId();
 const map = readOutboxMap();
 const list = map[mid];
 return Array.isArray(list) ? list : [];
}
function _getOutboxCounts(matterId, tenantId) {
 const map = readOutboxMap(tenantId);
 const lists = matterId ? [Array.isArray(map[matterId]) ? map[matterId] : []] : Object.keys(map).map((k) => Array.isArray(map[k]) ? map[k] : []);
 let pending = 0, failed = 0, authPaused = 0;
 lists.forEach((list) => list.forEach((e) => {
  if (!e || typeof e !== 'object') return;
  if (e.status === 'failed') failed += 1;
  else {
   pending += 1;
   if (e.status === 'auth_paused') authPaused += 1;
  }
 }));
 return { pending, failed, authPaused, total: pending + failed };
}
function getPendingOutboxCount(matterId) {
 const mid = matterId || activeMatterId();
 return _getOutboxCounts(mid).pending;
}
function hasPendingOutbox(matterId) {
 return getPendingOutboxCount(matterId) > 0;
}
function getPendingOutboxFields(matterId) {
 const list = getOutboxForMatter(matterId);
 const fields = {};
 const gates = {};
 let hasAny = false;
 let hasGates = false;
 list.forEach(function (entry) {
  if (!entry || !entry.patch || typeof entry.patch !== 'object') return;
  Object.keys(entry.patch).forEach(function (k) {
   if (k === 'matter_id') return;
   hasAny = true;
   if (k === 'gates' && entry.patch.gates && typeof entry.patch.gates === 'object') {
    Object.keys(entry.patch.gates).forEach(function (gk) {
     gates[gk] = true;
     hasGates = true;
    });
   } else {
    fields[k] = true;
   }
  });
 });
 return { fields: fields, gates: gates, hasAny: hasAny, hasGates: hasGates };
}
function hasPendingOutboxField(matterId, fieldName) {
 const pending = getPendingOutboxFields(matterId);
 return Boolean(pending.fields[fieldName]);
}
function stripPendingOutboxFields(matterId, remotePatch) {
 if (!remotePatch || typeof remotePatch !== 'object') return remotePatch;
 const pending = getPendingOutboxFields(matterId);
 if (!pending.hasAny) return remotePatch;
 const clone = Object.assign({}, remotePatch);
 Object.keys(pending.fields).forEach(function (k) {
  delete clone[k];
 });
 if (pending.hasGates && clone.gates && typeof clone.gates === 'object') {
  const filteredGates = Object.assign({}, clone.gates);
  Object.keys(pending.gates).forEach(function (gk) {
   delete filteredGates[gk];
  });
  clone.gates = filteredGates;
 }
 delete clone.updated_at;
 return clone;
}
function applyRemoteHydration(remotePatch) {
 if (!remotePatch || typeof remotePatch !== 'object') return loadState();
 const mid = remotePatch.matter_id || activeMatterId();
 if (!hasPendingOutbox(mid) && remotePatch.updated_at) {
  setMatterUpdatedAt(mid, remotePatch.updated_at);
 }
 const safePatch = stripPendingOutboxFields(mid, remotePatch);
 return saveLocalOnly(safePatch);
}
function clearMatterOutbox(matterId) {
 const mid = matterId || activeMatterId();
 const map = readOutboxMap();
 delete map[mid];
 writeOutboxMap(map);
 if (_retryTimers[mid]) {
  clearTimeout(_retryTimers[mid]);
  delete _retryTimers[mid];
 }
 setMatterConflict(mid, null);
 emitSyncStatusChange();
}
const _matterNotFoundMap = {};
function setMatterNotFound(matterId, isNotFound) {
 const mid = String(matterId || '').trim();
 if (!mid) return;
 if (isNotFound) {
  _matterNotFoundMap[mid] = true;
 } else {
  delete _matterNotFoundMap[mid];
 }
 emitSyncStatusChange();
}
function isMatterNotFound(matterId) {
 const mid = String(matterId || '').trim();
 return Boolean(mid && _matterNotFoundMap[mid]);
}
function getSyncStatus(matterId) {
 const mid = matterId !== undefined ? String(matterId || '').trim() : activeMatterId();
 const offline = isBrowserOffline();
 const tid = getActiveTenantId();
 const idb = _getIdbQueueCounts(tid);
 if (!mid) {
  const authPaused = Boolean((_authPausedByTenant[tid] || idb.authPaused > 0) && idb.pending > 0);
  let state = 'no_matter';
  if (idb.conflict > 0) state = 'conflict';
  else if (_replayingQueue) state = 'syncing';
  else if (authPaused) state = 'auth_paused';
  else if (idb.failed > 0) state = 'failed';
  else if (idb.pending > 0) state = offline ? 'offline' : 'pending';
  return { matter_id: '', state, pendingCount: idb.pending, failedCount: idb.failed, conflictCount: idb.conflict, authPaused, offline, conflict: null };
 }
 if (_matterNotFoundMap[mid]) {
  return { matter_id: mid, state: 'not_found', pendingCount: 0, failedCount: 0, conflictCount: 0, authPaused: false, offline, conflict: null };
 }
 const ob = _getOutboxCounts(mid);
 const pendingCount = ob.pending + idb.pending;
 const failedCount = ob.failed + idb.failed;
 const authPaused = Boolean((_authPausedByTenant[tid] || ob.authPaused > 0 || idb.authPaused > 0) && pendingCount > 0);
 const conflict = getMatterConflict(mid);
 const conflictCount = Math.max(idb.conflict, conflict ? 1 : 0);
 let state = 'synced';
 if (conflict || idb.conflict > 0) state = 'conflict';
 else if (_activeSyncing[mid] || _replayingQueue) state = 'syncing';
 else if (authPaused) state = 'auth_paused';
 else if (failedCount > 0) state = 'failed';
 else if (offline) state = 'offline';
 else if (pendingCount > 0) state = 'pending';
 return { matter_id: mid, state, pendingCount, failedCount, conflictCount, authPaused, offline, conflict };
}
function subscribeSyncStatus(listener) {
 if (typeof listener !== 'function') return function () {};
 _syncStatusListeners.push(listener);
 try {
  listener(getSyncStatus(activeMatterId()));
 } catch (_) {
  console.warn('[flightdeck] sync status listener error:', _);
 }
 return function () {
  const idx = _syncStatusListeners.indexOf(listener);
  if (idx >= 0) _syncStatusListeners.splice(idx, 1);
 };
}
function emitSyncStatusChange() {
 if (_syncStatusListeners.length) {
  const status = getSyncStatus(activeMatterId());
  _syncStatusListeners.slice().forEach(function (fn) {
   try {
    fn(status);
   } catch (_) {
    console.warn('[flightdeck] sync status listener error:', _);
   }
  });
 }
 notifySyncStatusChange();
}
function enqueueOutboxMutation(matterId, patch, eventMessage, previousSelectedStage, options) {
 const mid = matterId || activeMatterId();
 const preserveInspector = Boolean(options && options.preserveRailInspectorCache);
 const cleanPatch = {};
 if (patch && typeof patch === 'object') {
  Object.keys(patch).forEach(function (k) {
   if (k === 'matter_id') return;
   if (k === 'gates' && patch.gates && typeof patch.gates === 'object') {
    cleanPatch.gates = Object.assign({}, patch.gates);
   } else {
    cleanPatch[k] = patch[k];
   }
  });
 }
 const trimmedEvent = (typeof eventMessage === 'string' && eventMessage.trim()) ? eventMessage.trim() : '';
 const map = readOutboxMap();
 const list = Array.isArray(map[mid]) ? map[mid] : [];
 const tail = list.length ? list[list.length - 1] : null;
 const tailInFlight = Boolean(tail && _inFlightEntryId[mid] && tail.id === _inFlightEntryId[mid]);
 const patchHasStage = Object.prototype.hasOwnProperty.call(cleanPatch, 'selectedStage');
 const tailHasStage = Boolean(tail && tail.patch && Object.prototype.hasOwnProperty.call(tail.patch, 'selectedStage'));
 const tailStatus = tail && tail.status;
 const canCoalesce = Boolean(
  tail &&
  (!tailStatus || tailStatus === 'pending') &&
  !tailInFlight &&
  !trimmedEvent &&
  !tail.event &&
  ((!patchHasStage && !tailHasStage) || (patchHasStage && tailHasStage && tail.patch.selectedStage === cleanPatch.selectedStage))
 );
 if (canCoalesce) {
  const mergedPatch = Object.assign({}, tail.patch, cleanPatch);
  if (cleanPatch.gates) {
   mergedPatch.gates = Object.assign({}, tail.patch.gates || {}, cleanPatch.gates);
  }
  tail.patch = mergedPatch;
  tail.queued_at = Date.now();
  tail.preserveRailInspectorCache = Boolean(tail.preserveRailInspectorCache && preserveInspector);
 } else {
  const entry = {
   id: 'ob_' + Date.now() + '_' + (++_outboxSeq),
   matter_id: mid,
   patch: cleanPatch,
   queued_at: Date.now(),
   attempts: 0
  };
  if (trimmedEvent) entry.event = trimmedEvent;
  if (previousSelectedStage !== undefined) entry.previousSelectedStage = previousSelectedStage;
  if (preserveInspector) entry.preserveRailInspectorCache = true;
  list.push(entry);
 }
 map[mid] = list;
 writeOutboxMap(map);
 emitSyncStatusChange();
 return list[list.length - 1];
}
function _updateOutboxEntryById(matterId, entryId, patch, tenantId) {
 const map = readOutboxMap(tenantId);
 const list = Array.isArray(map[matterId]) ? map[matterId] : [];
 for (let i = 0; i < list.length; i++) {
  if (list[i] && list[i].id === entryId) {
   list[i] = Object.assign({}, list[i], patch);
   break;
  }
 }
 map[matterId] = list;
 writeOutboxMap(map, tenantId);
}
function _removeOutboxEntryById(matterId, entryId, tenantId) {
 const map = readOutboxMap(tenantId);
 const list = Array.isArray(map[matterId]) ? map[matterId] : [];
 const filtered = list.filter((item) => item && item.id !== entryId);
 if (filtered.length) map[matterId] = filtered;
 else delete map[matterId];
 writeOutboxMap(map, tenantId);
}
function _incrementOutboxEntryAttempts(matterId, entryId) {
 const map = readOutboxMap();
 const list = Array.isArray(map[matterId]) ? map[matterId] : [];
 let attempts = 1;
 for (let i = 0; i < list.length; i++) {
  if (list[i] && list[i].id === entryId) {
   list[i].attempts = (Number(list[i].attempts) || 0) + 1;
   attempts = list[i].attempts;
   break;
  }
 }
 map[matterId] = list;
 writeOutboxMap(map);
 return attempts;
}
function _scheduleOutboxBackoff(matterId, attempts) {
 if (isBrowserOffline()) return;
 if (attempts > OUTBOX_MAX_AUTO_RETRIES) return;
 if (_retryTimers[matterId]) {
  clearTimeout(_retryTimers[matterId]);
 }
 const delay = Math.min(OUTBOX_MAX_BACKOFF_MS, OUTBOX_BASE_BACKOFF_MS * Math.pow(2, Math.max(0, attempts - 1)));
 _retryTimers[matterId] = setTimeout(function () {
  delete _retryTimers[matterId];
  flushOutbox(matterId);
 }, delay);
}
function _patchMatchesServerState(patch, serverState) {
 if (!patch || typeof patch !== 'object' || !serverState || typeof serverState !== 'object') return false;
 const keys = Object.keys(patch).filter(function (k) { return k !== 'matter_id'; });
 if (!keys.length) return false;
 return keys.every(function (k) {
  if (k === 'gates' && patch.gates && typeof patch.gates === 'object') {
   const srvGates = (serverState.gates && typeof serverState.gates === 'object') ? serverState.gates : {};
   return Object.keys(patch.gates).every(function (gk) {
    return String(srvGates[gk] == null ? '' : srvGates[gk]) === String(patch.gates[gk] == null ? '' : patch.gates[gk]);
   });
  }
  const localVal = patch[k];
  const srvVal = serverState[k];
  if (typeof localVal === 'number' && typeof srvVal === 'number') {
   return Math.abs(localVal - srvVal) < 1e-6;
  }
  if (typeof localVal === 'boolean' && typeof srvVal === 'boolean') {
   return localVal === srvVal;
  }
  return String(srvVal == null ? '' : srvVal) === String(localVal == null ? '' : localVal);
 });
}
function flushOutbox(matterId, options) {
 const mid = matterId || activeMatterId();
 const opts = options || {};
 if (_inFlightFlush[mid]) {
  if (opts.force || opts.bypassBackoff) {
   return _inFlightFlush[mid].then(function () {
    return flushOutbox(mid, opts);
   });
  }
  return _inFlightFlush[mid];
 }
 if (opts.bypassBackoff || opts.force) {
  if (_retryTimers[mid]) {
   clearTimeout(_retryTimers[mid]);
   delete _retryTimers[mid];
  }
 }
 const existingQueue = getOutboxForMatter(mid);
 if (existingQueue[0] && existingQueue[0].status === 'failed') {
  emitSyncStatusChange();
  return Promise.resolve({ status: 'failed', remaining: getPendingOutboxCount(mid), flushed: 0, lastResponse: null });
 }
 if (getPendingOutboxCount(mid) === 0) {
  emitSyncStatusChange();
  return Promise.resolve({ status: 'synced', remaining: 0, flushed: 0, lastResponse: null });
 }
 if (getMatterConflict(mid) && !opts.force) {
  emitSyncStatusChange();
  return Promise.resolve({ status: 'conflict', remaining: getPendingOutboxCount(mid), flushed: 0, lastResponse: null });
 }
 if (isBrowserOffline() && !opts.force) {
  emitSyncStatusChange();
  return Promise.resolve({ status: 'offline', remaining: getPendingOutboxCount(mid), flushed: 0, lastResponse: null });
 }
 _activeSyncing[mid] = true;
 emitSyncStatusChange();
 let lastResponse = null;
 let finalStatus = 'synced';
 let flushed = 0;
 function step() {
  const queue = getOutboxForMatter(mid);
  if (!queue.length) {
   finalStatus = 'synced';
   return Promise.resolve();
  }
  const head = queue[0];
  if (head && head.status === 'failed') {
   finalStatus = 'failed';
   return Promise.resolve();
  }
  if (!head || head.matter_id !== mid) {
   if (head) _removeOutboxEntryById(mid, head.id);
   return step();
  }
  _inFlightEntryId[mid] = head.id;
  const payload = Object.assign({}, head.patch || {}, { matter_id: mid });
  if (head.event) payload.event = head.event;
  if (!opts.force) {
   const meta = getMatterSyncMeta(mid);
   if (meta.updated_at) {
    payload.base_updated_at = meta.updated_at;
   }
  }
  return apiFetch('/api/state', {
   method: 'POST',
   headers: { 'Content-Type': 'application/json' },
   body: JSON.stringify(payload),
   keepalive: true,
   skipOfflineQueue: true,
   matterId: mid,
   preserveRailInspectorCache: Boolean(head.preserveRailInspectorCache)
  }).then(function (res) {
   lastResponse = res;
   delete _inFlightEntryId[mid];
   if (res.ok) {
    flushed += 1;
    _removeOutboxEntryById(mid, head.id);
    setMatterConflict(mid, null);
    invalidateMatterReadCache(mid, head.preserveRailInspectorCache ? { preserveRailInspectorCache: true } : undefined);
    if (res.data && res.data.updated_at) {
     setMatterUpdatedAt(mid, res.data.updated_at);
     if (mid === activeMatterId()) saveLocalOnly({ updated_at: res.data.updated_at });
    }
    emitSyncStatusChange();
    return step();
   }
   if (res.status === 409 && res.data && (res.data.error === 'QUOTE_BRAKE_ENGAGED' || res.data.error === 'STAGE_PRECONDITION_FAILED')) {
    _removeOutboxEntryById(mid, head.id);
    if (mid === activeMatterId()) {
     const reverted = head.previousSelectedStage !== undefined ? saveLocalOnly({ selectedStage: head.previousSelectedStage }) : loadState();
     if (typeof refreshStepperVisuals === 'function') refreshStepperVisuals(reverted);
    }
    if (res.data.error === 'QUOTE_BRAKE_ENGAGED' && typeof document !== 'undefined') showToast((res.data && res.data.message) || res.errorMessage, 'error');
    emitSyncStatusChange();
    return step();
   }
   if (res.status === 409 && res.data && res.data.error === 'STATE_CONFLICT') {
    const serverState = res.data.server_state || null;
    if (serverState && !head.event && _patchMatchesServerState(head.patch, serverState)) {
     _removeOutboxEntryById(mid, head.id);
     setMatterConflict(mid, null);
     const srvTs = res.data.server_updated_at || serverState.updated_at;
     if (srvTs) {
      setMatterUpdatedAt(mid, srvTs);
      if (mid === activeMatterId()) saveLocalOnly({ updated_at: srvTs });
     }
     emitSyncStatusChange();
     return step();
    }
    setMatterConflict(mid, {
     message: (res.data && res.data.message) || res.errorMessage,
     serverState,
     baseUpdatedAt: (res.data && res.data.base_updated_at) || payload.base_updated_at || getMatterSyncMeta(mid).updated_at || null,
     serverUpdatedAt: (res.data && res.data.server_updated_at) || (serverState && serverState.updated_at) || null
    });
    if (typeof document !== 'undefined') showToast('Sync conflict · click Review Conflict to compare changes', 'error');
    finalStatus = 'conflict';
    return Promise.resolve();
   }
   if (res.status === 0 || res.status >= 500) {
    const attempts = _incrementOutboxEntryAttempts(mid, head.id);
    console.warn('[fd] /api/state retry:', res.status, res.errorMessage);
    _scheduleOutboxBackoff(mid, attempts);
    finalStatus = (isBrowserOffline() || res.status === 0) ? 'offline' : 'pending';
    return Promise.resolve();
   }
   if (res.status === 401 || res.status === 403) {
    const tid = getActiveTenantId();
    const wasPaused = Boolean(tid && _authPausedByTenant[tid]);
    if (tid) _authPausedByTenant[tid] = true;
    const errMsg = res.errorMessage || (res.status === 401 ? _AUTH_401_MSG : 'Permission denied (HTTP 403) — queued edits preserved.');
    _updateOutboxEntryById(mid, head.id, { status: 'auth_paused', errorStatus: res.status, errorMessage: errMsg });
    if (typeof isTelegramAuthError === 'function' && isTelegramAuthError(res.status, res.data) && typeof document !== 'undefined') showToast(errMsg, 'error');
    if (!wasPaused) emitAuthRequiredEvent(res.status, '/api/state');
    finalStatus = 'auth_required';
    emitSyncStatusChange();
    return Promise.resolve();
   }
   const errMsg = res.errorMessage || ('HTTP ' + res.status);
   _updateOutboxEntryById(mid, head.id, { status: 'failed', errorStatus: res.status, errorMessage: errMsg, failedAt: Date.now() });
   console.warn('[fd] /api/state rejected (halted):', res.status, errMsg);
   _showBodyToast('Sync rejected (HTTP ' + res.status + '): ' + errMsg + ' — open Sync Queue to retry or discard.', 'error', { persist: true });
   finalStatus = 'failed';
   emitSyncStatusChange();
   return Promise.resolve();
  });
 }
 const _endFlush = () => { delete _activeSyncing[mid]; delete _inFlightEntryId[mid]; delete _inFlightFlush[mid]; emitSyncStatusChange(); };
 const promise = Promise.resolve().then(step).then(() => { _endFlush(); return { status: finalStatus, remaining: getPendingOutboxCount(mid), flushed, lastResponse }; }, (err) => { _endFlush(); throw err; });
 _inFlightFlush[mid] = promise;
 return promise;
}
function _getAllOutboxEntries() {
 const map = readOutboxMap();
 const all = [];
 Object.keys(map).forEach(function (mid) {
  const list = map[mid];
  if (!Array.isArray(list)) return;
  list.forEach(function (entry) {
   if (!entry || typeof entry !== 'object') return;
   const payload = Object.assign({}, entry.patch || {}, { matter_id: entry.matter_id || mid });
   if (entry.event) payload.event = entry.event;
   all.push(Object.assign({}, entry, { matter_id: entry.matter_id || mid, payload: payload }));
  });
 });
 all.sort(function (a, b) {
  return (Number(a.queued_at) || 0) - (Number(b.queued_at) || 0);
 });
 return all;
}
function hasSynchronousPendingQueue(matterId) {
 if (matterId) return hasPendingOutbox(matterId);
 return _getAllOutboxEntries().length > 0;
}
function getSyncBadgeState() {
 const online = isBrowserOnline();
 const mid = activeMatterId();
 const tid = getActiveTenantId();
 const ob = _getOutboxCounts(mid);
 const idb = _getIdbQueueCounts(tid);
 const pendingCount = ob.pending + idb.pending;
 const failedCount = ob.failed + idb.failed;
 const conflictCount = Math.max(idb.conflict, getMatterConflict(mid) ? 1 : 0);
 const authPaused = Boolean((_authPausedByTenant[tid] || ob.authPaused > 0 || idb.authPaused > 0) && pendingCount > 0);
 const anySyncing = _replayingQueue || Object.keys(_activeSyncing).some((k) => Boolean(_activeSyncing[k]));
 let status = 'online';
 if (anySyncing) status = 'syncing';
 else if (conflictCount > 0) status = 'conflict';
 else if (authPaused) status = 'auth_paused';
 else if (!online) status = 'offline';
 else if (failedCount > 0) status = 'failed';
 return { status, pendingCount, failedCount, conflictCount, authPaused, online };
}
function notifySyncStatusChange() {
 if (!_syncBadgeListeners.length) return;
 const snapshot = getSyncBadgeState();
 _syncBadgeListeners.slice().forEach(function (fn) {
  try {
   fn(snapshot);
  } catch (_) {
   console.warn('[flightdeck]', _);
  }
 });
}
function onSyncStatusChange(fn) {
 if (typeof fn !== 'function') return;
 _syncBadgeListeners.push(fn);
 try {
  fn(getSyncBadgeState());
 } catch (_) {
  console.warn('[flightdeck]', _);
 }
}
function getOfflineQueue() {
 return Promise.resolve(_getAllOutboxEntries());
}
function getOfflineQueueCount(matterId) {
 if (matterId) {
  return Promise.resolve(getPendingOutboxCount(matterId));
 }
 return Promise.resolve(_getAllOutboxEntries().length);
}
function refreshOfflineQueueCount() {
 const tid = getActiveTenantId();
 const obPending = getPendingOutboxCount(activeMatterId());
 if (!tid || !getIndexedDBRef()) {
  notifySyncStatusChange();
  return Promise.resolve(obPending);
 }
 return refreshIdbQueueCache(tid).then((c) => obPending + c.pending);
}
function flushOfflineQueue(options) {
 const opts = options && typeof options === 'object' ? options : {};
 const tid = opts.tenantId !== undefined ? normalizeTenantId(opts.tenantId) : getActiveTenantId();
 if (!isBrowserOnline()) {
  return refreshOfflineQueueCount().then((count) => ({
   flushed: 0, remaining: count, failed: _getOutboxCounts('').failed + _getIdbQueueCounts(tid).failed, hadError: false, pausedAuth: false, offline: true
  }));
 }
 const map = readOutboxMap(tid);
 const mids = Object.keys(map).filter((k) => Array.isArray(map[k]) && map[k].some((e) => e && e.status !== 'failed'));
 const activeMid = activeMatterId();
 if (mids.indexOf(activeMid) > 0) {
  mids.splice(mids.indexOf(activeMid), 1);
  mids.unshift(activeMid);
 }
 let obFlushed = 0;
 let hadError = false;
 let pausedAuth = false;
 let chain = Promise.resolve();
 mids.forEach((mid) => {
  chain = chain.then(() => flushOutbox(mid, { bypassBackoff: true }).then((res) => {
   obFlushed += Number(res && res.flushed) || 0;
   if (res && res.status === 'auth_required') { pausedAuth = true; hadError = true; }
   else if (res && res.status !== 'synced') hadError = true;
  }));
 });
 return chain.then(() => {
  if (pausedAuth || !tid || !getIndexedDBRef()) return { replayed: 0, pausedAuth, remaining: _getIdbQueueCounts(tid).pending, failed: _getIdbQueueCounts(tid).failed, failedClientError: 0, conflicts: _getIdbQueueCounts(tid).conflict };
  return replayOfflineQueue(tid);
 }).then((idbRes) => {
  const afterOb = _getOutboxCounts('', tid);
  const idbCounts = _getIdbQueueCounts(tid);
  const remaining = afterOb.pending + idbCounts.pending;
  const failed = afterOb.failed + idbCounts.failed;
  const conflicts = Math.max(Number(idbRes && idbRes.conflicts) || 0, idbCounts.conflict);
  if (idbRes && idbRes.pausedAuth) { pausedAuth = true; hadError = true; }
  if (afterOb.failed > 0 || idbCounts.failed > 0 || conflicts > 0 || (idbRes && (idbRes.failedClientError > 0 || idbRes.conflicts > 0 || idbRes.remaining > 0))) hadError = true;
  const flushed = obFlushed + (Number(idbRes && idbRes.replayed) || 0);
  emitSyncStatusChange();
  return { flushed, remaining, failed, conflicts, pausedAuth, hadError, replay: idbRes };
 });
}
function syncRemoteState(patch, eventMessage, previousSelectedStage, options) {
 const current = loadState(), mid = String((patch && patch.matter_id) || current.matter_id || '').trim();
 if (!mid) return Promise.resolve({ ok: false, status: 0, queued: false, data: null, errorMessage: 'No active matter selected' });
 recordMatterLocalEditAt(mid, new Date().toISOString());
 enqueueOutboxMutation(mid, patch, eventMessage, previousSelectedStage !== undefined ? previousSelectedStage : current.selectedStage, options);
 return flushOutbox(mid).then((r) => r.lastResponse || { ok: r.status === 'synced', status: r.status === 'synced' ? 200 : 0, queued: r.remaining > 0, data: null, errorMessage: '' });
}
function saveState(patch, eventMessage, options) {
 const opts = options && typeof options === 'object' ? options : {}, previous = loadState(), next = saveLocalOnly(patch);
 if (typeof invalidateMatterReadCache === 'function') invalidateMatterReadCache(next.matter_id, options);
 const syncP = syncRemoteState(patch, eventMessage, previous.selectedStage, options);
 if (typeof opts.onSuccess === 'function' || typeof opts.onError === 'function') {
  syncP.then((res) => {
   if (res && (res.ok || res.queued)) { if (typeof opts.onSuccess === 'function') opts.onSuccess(res, next); }
   else if (typeof opts.onError === 'function') opts.onError(res || { ok: false, status: 0, errorMessage: 'State save failed' }, previous);
  }).catch((err) => {
   console.warn('[fd] saveState sync error:', err);
   if (typeof opts.onError === 'function') opts.onError({ ok: false, status: 0, errorMessage: (err && err.message) || 'State save failed' }, previous);
  });
 }
 if (typeof refreshStepperVisuals === 'function') refreshStepperVisuals(next);
 if (typeof refreshStage02ParityGuardUI === 'function') refreshStage02ParityGuardUI(next);
 if (typeof window !== 'undefined' && typeof window.__fdRefreshLifecycleBar === 'function') window.__fdRefreshLifecycleBar(next);
 return next;
}
function applyServerStateLocal(serverState) {
 if (!serverState || typeof serverState !== 'object') return loadState();
 const next = saveLocalOnly(serverState), mid = String(serverState.matter_id || next.matter_id || activeMatterId() || '').trim();
 if (mid && serverState.updated_at) setMatterUpdatedAt(mid, serverState.updated_at);
 return next;
}
function advanceSelectedStage(nextStage, eventMessage, options) {
 const opts = options && typeof options === 'object' ? options : {}, cur = loadState();
 const payload = Object.assign({}, opts.patch && typeof opts.patch === 'object' ? opts.patch : null, { selectedStage: nextStage });
 const finish = (res) => {
  const next = (res && res.data && typeof res.data === 'object' && res.data.matter_id)
   ? applyServerStateLocal(res.data)
   : saveLocalOnly(payload);
  if (typeof refreshStepperVisuals === 'function') refreshStepperVisuals(next);
  if (typeof opts.onSuccess === 'function') opts.onSuccess(next, res);
  if (opts.route) navigateTo(opts.route, opts.toastMessage);
  return res;
 };
 if (!String(cur.matter_id || '').trim()) return Promise.resolve(finish({ ok: true, status: 200, data: null }));
 return syncRemoteState(payload, eventMessage, cur.selectedStage, opts).then((res) => {
  if (!res || !res.ok) {
   const handled409 = res && res.status === 409 && res.data && (res.data.error === 'QUOTE_BRAKE_ENGAGED' || res.data.error === 'STATE_CONFLICT');
   if (!handled409) showToast((res && ((res.data && res.data.message) || res.errorMessage)) || opts.errorMessage || 'Failed to advance stage', 'error');
   if (typeof opts.onError === 'function') opts.onError(res);
   return res;
  }
  return finish(res);
 });
}
function wireOutboxWindowListeners() {
 if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
 if (window.__fdOutboxListenersWired) return;
 window.__fdOutboxListenersWired = true;
 window.addEventListener('online', function () {
  emitSyncStatusChange();
  flushOfflineQueue().catch((err) => console.warn('[fd] online flush:', err));
 });
 window.addEventListener('offline', function () {
  Object.keys(_retryTimers).forEach(function (mid) {
   clearTimeout(_retryTimers[mid]);
   delete _retryTimers[mid];
  });
  emitSyncStatusChange();
 });
 window.addEventListener('flightdeck:queue-updated', function (evt) {
  const dTid = evt && evt.detail && evt.detail.tenantId ? evt.detail.tenantId : getActiveTenantId();
  if (dTid) refreshIdbQueueCache(dTid);
 });
}
function _fdEl(tag, cls, txt) {
 const n = document.createElement(tag);
 if (cls) n.className = cls;
 if (txt !== undefined) n.textContent = txt;
 return n;
}
function _formatQueueItemLabel(store, item) {
 if (store === 'outbox') {
  const keys = item && item.patch ? Object.keys(item.patch) : [];
  const detail = (item && item.event) || (keys.length ? 'Update ' + keys.slice(0, 3).join(', ') : 'State patch');
  return (item && item.matter_id ? item.matter_id + ' · ' : '') + detail;
 }
 return ((item && item.method) || 'POST') + ' ' + ((item && item.url) || '/api/unknown');
}
function listUnifiedOfflineQueue(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 const obMap = readOutboxMap(tid), out = [], paused = Boolean(_authPausedByTenant[tid]);
 Object.keys(obMap).forEach((mid) => (Array.isArray(obMap[mid]) ? obMap[mid] : []).forEach((e) => {
  if (!e || typeof e !== 'object') return;
  out.push({
   id: e.id, store: 'outbox', matter_id: e.matter_id || mid, status: e.status || (paused ? 'auth_paused' : 'pending'),
   label: _formatQueueItemLabel('outbox', e), url: '/api/state', method: 'POST',
   timestamp: Number(e.failedAt || e.queued_at) || Date.now(), errorStatus: e.errorStatus || null, errorMessage: e.errorMessage || '', failedAt: e.failedAt || null
  });
 }));
 return readOfflineMutations(tid).then((items) => {
  items.forEach((it) => {
   if (!it || typeof it !== 'object') return;
   out.push({
    id: it.id, store: 'indexeddb', matter_id: _extractOfflineMutationMatterId(it, null) || '', status: it.status || (paused ? 'auth_paused' : 'pending'),
    label: _formatQueueItemLabel('indexeddb', it), url: it.url || '', method: it.method || 'POST',
    timestamp: Number(it.failedAt || it.createdAt) || Date.now(), errorStatus: it.errorStatus || null, errorMessage: it.errorMessage || '', failedAt: it.failedAt || null
   });
  });
  return out.sort((a, b) => {
   const r = (s) => (s === 'conflict' ? -2 : (s === 'failed' ? -1 : 0));
   return (r(a.status) - r(b.status)) || (a.timestamp - b.timestamp);
  });
 });
}
function _resetEntryPending(e) {
 const n = Object.assign({}, e, { status: 'pending' });
 delete n.errorStatus; delete n.errorMessage; delete n.failedAt;
 return n;
}
function retryOfflineQueueItem(store, id, matterId, tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (tid) delete _authPausedByTenant[tid];
 if (store === 'outbox') {
  const mid = matterId || activeMatterId();
  _updateOutboxEntryById(mid, id, { status: 'pending', errorStatus: null, errorMessage: '', failedAt: null }, tid);
  emitSyncStatusChange();
  return flushOutbox(mid, { bypassBackoff: true });
 }
 return readOfflineMutations(tid).then((items) => {
  const t = items.find((it) => it && String(it.id) === String(id));
  return t ? updateOfflineMutation(_resetEntryPending(t), tid).then(() => replayOfflineQueue(tid)) : { replayed: 0, remaining: _getIdbQueueCounts(tid).pending };
 });
}
function retryAllOfflineQueueItems(tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (tid) delete _authPausedByTenant[tid];
 const map = readOutboxMap(tid);
 let dirty = false;
 Object.keys(map).forEach((m) => Array.isArray(map[m]) && map[m].forEach((e, idx) => {
  if (e && (e.status === 'failed' || e.status === 'auth_paused')) { map[m][idx] = _resetEntryPending(e); dirty = true; }
 }));
 if (dirty) writeOutboxMap(map, tid);
 return readOfflineMutations(tid)
  .then((items) => items.filter((it) => it && (it.status === 'failed' || it.status === 'auth_paused'))
   .reduce((p, it) => p.then(() => updateOfflineMutation(_resetEntryPending(it), tid)), Promise.resolve()))
  .then(() => flushOfflineQueue({ tenantId: tid }));
}
function _hasIdbConflictForMatter(items, mid) {
 return Boolean(mid && Array.isArray(items) && items.some((it) => it && it.status === 'conflict' && _extractOfflineMutationMatterId(it, null) === mid));
}
function discardOfflineQueueItem(store, id, matterId, tenantId) {
 const tid = tenantId !== undefined ? normalizeTenantId(tenantId) : getActiveTenantId();
 if (store === 'outbox') {
  const mid = String(matterId || activeMatterId() || '').trim();
  const obMap = readOutboxMap(tid);
  const list = mid && Array.isArray(obMap[mid]) ? obMap[mid] : [];
  const idx = list.findIndex((e) => e && String(e.id) === String(id));
  const target = idx >= 0 ? list[idx] : null;
  const conflict = mid ? getMatterConflict(mid, tid) : null;
  const wasConflicted = Boolean(conflict && conflict.source !== 'indexeddb' && (idx === 0 || (target && target.status === 'conflict')));
  _removeOutboxEntryById(mid, id, tid);
  if (!mid || !wasConflicted) {
   emitSyncStatusChange();
   return Promise.resolve(true);
  }
  const remOb = readOutboxMap(tid)[mid];
  const hasObConflict = Array.isArray(remOb) && remOb.some((e) => e && e.status === 'conflict');
  return readOfflineMutations(tid).then((items) => {
   if (!hasObConflict && !_hasIdbConflictForMatter(items, mid)) setMatterConflict(mid, null, tid);
   emitSyncStatusChange();
   return true;
  });
 }
 return readOfflineMutations(tid).then((items) => {
  const target = items.find((it) => it && String(it.id) === String(id)) || null;
  let mid = String(matterId || '').trim() || (target ? _extractOfflineMutationMatterId(target, null) : '');
  if (!mid) {
   const metaMap = readSyncMetaMap(tid);
   mid = Object.keys(metaMap).find((k) => {
    const c = metaMap[k] && metaMap[k].conflict;
    return Boolean(c && c.source === 'indexeddb' && c.offlineMutationId != null && String(c.offlineMutationId) === String(id));
   }) || '';
  }
  const conflict = mid ? getMatterConflict(mid, tid) : null;
  const targetWasConflict = Boolean(
   (target && target.status === 'conflict') ||
   (conflict && conflict.source === 'indexeddb' && conflict.offlineMutationId != null && String(conflict.offlineMutationId) === String(id))
  );
  return deleteOfflineMutation(id, tid).then(() => {
   if (!mid || !targetWasConflict || !conflict) {
    emitQueueUpdatedEvent(tid, _getIdbQueueCounts(tid).pending);
    emitSyncStatusChange();
    return true;
   }
   return readOfflineMutations(tid).then((remItems) => {
    const hasIdbConflict = _hasIdbConflictForMatter(remItems, mid);
    const obList = readOutboxMap(tid)[mid];
    const hasObConflict = Array.isArray(obList) && (
     obList.some((e) => e && e.status === 'conflict') ||
     (conflict.source !== 'indexeddb' && obList.length > 0)
    );
    if (!hasIdbConflict && !hasObConflict) setMatterConflict(mid, null, tid);
    emitQueueUpdatedEvent(tid, _getIdbQueueCounts(tid).pending);
    emitSyncStatusChange();
    return true;
   });
  });
 });
}
function openOfflineQueueDrawer(options) {
 const opts = options && typeof options === 'object' ? options : {};
 const tid = opts.tenantId !== undefined ? normalizeTenantId(opts.tenantId) : getActiveTenantId();
 if (typeof document === 'undefined' || !document.body || typeof openFlightdeckModal !== 'function') return Promise.resolve(false);
 const body = _fdEl('div', 'flex flex-col gap-sm max-h-80 overflow-y-auto');
 body.id = 'fd-queue-drawer-body';
 function renderItems() {
  body.textContent = 'Loading sync queue…';
  return listUnifiedOfflineQueue(tid).then((items) => {
   body.textContent = '';
   if (!items.length) { body.appendChild(_fdEl('p', 'font-mono text-mono-sm text-on-surface-variant', 'All queued offline edits are synced.')); return; }
   items.forEach((it) => {
    const isConflict = it.status === 'conflict', isFail = it.status === 'failed', isAuth = it.status === 'auth_paused';
    const row = _fdEl('div', 'fd-queue-item p-sm rounded border bg-surface flex flex-col gap-xs ' + ((isFail || isConflict) ? 'border-error' : (isAuth ? 'border-warning' : 'border-outline-variant')));
    row.dataset.queueStore = it.store; row.dataset.queueStatus = it.status;
    const top = _fdEl('div', 'flex items-center justify-between gap-xs');
    top.appendChild(_fdEl('span', 'font-mono text-mono-sm text-on-surface truncate', it.label));
    top.appendChild(_fdEl('span', 'fd-queue-status-badge font-mono text-mono-xs px-xs py-0.5 rounded uppercase ' + ((isFail || isConflict) ? 'bg-error text-on-error' : (isAuth ? 'bg-warning text-on-surface' : 'bg-secondary-container text-on-secondary-container')), isAuth ? 'AUTH PAUSED' : it.status.toUpperCase()));
    row.appendChild(top);
    row.appendChild(_fdEl('div', 'font-mono text-mono-xs text-on-surface-variant', (it.store === 'indexeddb' ? 'Offline Queue' : 'State Outbox') + ' · ' + new Date(it.timestamp).toLocaleTimeString()));
    if (it.errorMessage || it.errorStatus) {
     row.appendChild(_fdEl('div', 'fd-queue-item-error font-mono text-mono-xs text-error', (it.errorStatus ? 'HTTP ' + it.errorStatus + ': ' : '') + (it.errorMessage || 'Rejected by server')));
    }
    const acts = _fdEl('div', 'flex items-center justify-end gap-xs pt-xs');
    if (isConflict) {
     const cBtn = _fdEl('button', 'fd-queue-review-conflict-btn px-xs py-0.5 rounded bg-error text-on-error border border-error font-mono text-mono-xs cursor-pointer', 'Review Conflict');
     cBtn.type = 'button';
     cBtn.addEventListener('click', () => {
      if (typeof openConflictResolutionModal === 'function') {
       openConflictResolutionModal({ matterId: it.matter_id || activeMatterId(), triggerEl: cBtn, onResolved: () => { if (opts.onUpdated) opts.onUpdated(); return renderItems(); } });
      }
     });
     acts.appendChild(cBtn);
    } else {
     const rBtn = _fdEl('button', 'fd-queue-retry-btn px-xs py-0.5 rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-xs cursor-pointer', 'Retry');
     rBtn.type = 'button';
     rBtn.addEventListener('click', () => retryOfflineQueueItem(it.store, it.id, it.matter_id, tid).then(() => { if (opts.onUpdated) opts.onUpdated(); return renderItems(); }));
     acts.appendChild(rBtn);
    }
    const dBtn = _fdEl('button', 'fd-queue-discard-btn px-xs py-0.5 rounded bg-surface text-error border border-error font-mono text-mono-xs cursor-pointer', 'Discard');
    dBtn.type = 'button';
    dBtn.addEventListener('click', () => discardOfflineQueueItem(it.store, it.id, it.matter_id, tid).then(() => { if (opts.onUpdated) opts.onUpdated(); return renderItems(); }));
    acts.appendChild(dBtn); row.appendChild(acts);
    body.appendChild(row);
   });
  });
 }
 renderItems();
 return openFlightdeckModal({
  id: 'fd-offline-queue-drawer', title: 'Offline Sync Queue', tone: 'secondary', bodyNode: body,
  triggerEl: opts.triggerEl || null, cancelLabel: 'Close', confirmLabel: 'Retry All',
  onConfirm: () => retryAllOfflineQueueItems(tid).then((r) => {
   if (opts.onUpdated) opts.onUpdated();
   return renderItems().then(() => (r && (r.remaining > 0 || r.failed > 0)) ? false : r);
  })
 });
}
wireOutboxWindowListeners();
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
 const opts = options && typeof options === 'object'
  ? options
  : (options === true ? { persist: true } : {});
 const isError = tone === 'error';
 if (isError && !opts.force) {
  const recoveryBackdrop = (typeof document !== 'undefined' && document && typeof document.getElementById === 'function')
   ? document.getElementById('fd-billing-recovery-backdrop')
   : null;
  if ((recoveryBackdrop && !recoveryBackdrop.hidden) || (Date.now() - _lastBillingRecoveryModalAt) < 500) {
   return;
  }
 }
 let host = document.getElementById('flightdeck-toast');
 if (!host) {
  host = _fdEl('div');
  host.id = 'flightdeck-toast';
  host.setAttribute('role', 'status'); host.setAttribute('aria-live', 'polite');
  document.body.appendChild(host);
 }
 const persist = Boolean(opts.persist), duration = typeof opts.duration === 'number' && opts.duration > 0 ? opts.duration : 4500;
 host.setAttribute('role', isError ? 'alert' : 'status');
 host.setAttribute('aria-live', isError ? 'assertive' : 'polite');
 host.dataset.tone = tone || 'ok'; host.dataset.persist = String(persist);
 const toneClass = isError ? 'fd-toast--error border-error bg-surface-container text-error' : (tone === 'hold' ? 'fd-toast--hold border-secondary bg-surface-container text-on-secondary-container' : 'fd-toast--ok border-primary bg-surface-container text-on-surface');
 host.className = 'fd-toast ' + toneClass;
 if (host.style) host.style.zIndex = '60';
 const toastToken = (host._toastToken || 0) + 1; host._toastToken = toastToken;
 host.textContent = String(message == null ? '' : message);
 const actionLabel = typeof opts.actionLabel === 'string' ? opts.actionLabel.trim() : '';
 if (actionLabel && typeof opts.onAction === 'function') {
  const actionBtn = _fdEl('button', 'fd-toast-action', actionLabel); actionBtn.type = 'button';
  let actionFired = false;
  actionBtn.addEventListener('click', () => {
   if (actionFired) return;
   actionFired = true;
   try { opts.onAction(); } finally { if (host._toastToken === toastToken) hideToast(); }
  });
  host.appendChild(actionBtn);
 }
 const dismissBtn = _fdEl('button', 'fd-toast-dismiss', '×'); dismissBtn.type = 'button';
 dismissBtn.setAttribute('aria-label', 'Dismiss notification');
 dismissBtn.addEventListener('click', hideToast);
 host.appendChild(dismissBtn);
 host.hidden = false;
 clearTimeout(host._timer); clearTimeout(host._leaveTimer); host._timer = null; host._leaveTimer = null;
 if (!persist) {
  host._timer = setTimeout(() => {
   host.classList.add('fd-toast--leaving');
   host._leaveTimer = setTimeout(() => { host.hidden = true; host.classList.remove('fd-toast--leaving'); }, 180);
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
  if (parsed && typeof parsed.message === 'string' && parsed.message.trim()) showToast(parsed.message, parsed.tone || 'ok');
 } catch (_) { console.warn('[fd] replayPendingToast:', _); }
}
function navigateTo(route, toastMessage, toneOrOptions, matterIdArg) {
 if (!route) return;
 let tone = 'ok', matterId = matterIdArg;
 if (toneOrOptions && typeof toneOrOptions === 'object') {
  if (toneOrOptions.tone) tone = toneOrOptions.tone;
  if (toneOrOptions.matterId != null) matterId = toneOrOptions.matterId;
 } else if (typeof toneOrOptions === 'string' && toneOrOptions.trim()) {
  const val = toneOrOptions.trim();
  if (val === 'ok' || val === 'hold' || val === 'err' || val === 'warn' || val === 'info') tone = val;
  else if (matterId == null) matterId = val;
 }
 const target = buildMatterUrl(route, matterId);
 if (toastMessage) {
  try {
   if (window.sessionStorage) window.sessionStorage.setItem(PENDING_TOAST_KEY, JSON.stringify({ message: String(toastMessage), tone: tone || 'ok', ts: Date.now() }));
  } catch (_) { console.warn('[fd] pending toast:', _); }
 }
 window.location.href = target;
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
const _modalLifecycleListeners = [];
function onFlightdeckModalLifecycle(listener) {
 if (typeof listener !== 'function') return function () {};
 if (_modalLifecycleListeners.indexOf(listener) === -1) _modalLifecycleListeners.push(listener);
 return function () {
  const idx = _modalLifecycleListeners.indexOf(listener);
  if (idx !== -1) _modalLifecycleListeners.splice(idx, 1);
 };
}
function _emitModalLifecycle(phase, detail) {
 _modalLifecycleListeners.slice().forEach((fn) => {
  try { fn(phase, detail); } catch (err) { console.warn('[fd] modal lifecycle:', err); }
 });
}
function openFlightdeckModal(options) {
 const opts = options && typeof options === 'object' ? options : {}, previousFocus = opts.triggerEl || (document && document.activeElement) || null;
 const tone = opts.tone || 'primary', btnBase = 'px-lg py-sm rounded border font-label text-label-lg cursor-pointer inline-flex items-center gap-xs ';
 const panelBorderClass = tone === 'error' ? 'border-error' : (tone === 'secondary' ? 'border-secondary' : 'border-primary');
 const confirmBtnClass = btnBase + (tone === 'error' ? 'bg-error text-on-error border-error hover:opacity-90' : (tone === 'secondary' ? 'bg-secondary-container text-on-secondary-container border-secondary hover:opacity-90' : 'bg-primary text-on-primary border-primary hover:bg-on-primary-container'));
 const modalId = opts.id || 'fd-shared-modal', existing = document.getElementById(modalId);
 if (existing && existing.parentElement && typeof existing.parentElement.removeChild === 'function') existing.parentElement.removeChild(existing);
 return new Promise((resolve) => {
  let settled = false;
  const titleId = modalId + '-title', overlay = _fdEl('div', 'fixed inset-0 z-50 bg-surface/85 flex items-center justify-center p-lg fd-modal-backdrop');
  overlay.id = modalId; overlay.setAttribute('role', 'dialog'); overlay.setAttribute('aria-modal', 'true'); overlay.setAttribute('aria-labelledby', titleId);
  const panel = _fdEl('div', 'w-full max-w-md rounded-md bg-surface-container border-2 ' + panelBorderClass + ' p-xl flex flex-col gap-lg fd-modal-panel');
  const header = _fdEl('div', 'flex items-center justify-between pb-sm border-b border-outline-variant gap-sm');
  const titleEl = _fdEl('h2', 'font-headline text-headline-md text-on-surface', opts.title || 'Confirm Action'); titleEl.id = titleId;
  const closeBtn = _fdEl('button', 'text-on-surface-variant hover:text-primary cursor-pointer fd-modal-close');
  closeBtn.type = 'button'; closeBtn.setAttribute('aria-label', 'Close dialog');
  const closeIcon = _fdEl('span', 'material-symbols-outlined', 'close');
  closeIcon.setAttribute('aria-hidden', 'true');
  closeBtn.appendChild(closeIcon);
  header.appendChild(titleEl); header.appendChild(closeBtn); panel.appendChild(header);
  const body = _fdEl('div', 'flex flex-col gap-md fd-modal-body');
  if (opts.message) body.appendChild(_fdEl('p', 'font-body text-body-md text-on-surface-variant leading-relaxed', String(opts.message)));
  if (opts.bodyNode) body.appendChild(opts.bodyNode);
  panel.appendChild(body);
  const footer = _fdEl('div', 'flex items-center justify-end gap-sm pt-sm border-t border-outline-variant');
  let cancelBtn = null;
  if (opts.cancelLabel !== null) {
   cancelBtn = _fdEl('button', 'px-md py-sm rounded bg-surface text-on-surface-variant border border-outline-variant font-label text-label-lg hover:border-outline cursor-pointer fd-modal-cancel', opts.cancelLabel || 'Cancel');
   cancelBtn.type = 'button'; footer.appendChild(cancelBtn);
  }
  let confirmBtn = null;
  if (!opts.hideConfirm) {
   confirmBtn = _fdEl('button', confirmBtnClass + ' fd-modal-confirm', opts.confirmLabel || 'Confirm');
   confirmBtn.type = 'button'; footer.appendChild(confirmBtn);
  }
  panel.appendChild(footer); overlay.appendChild(panel); document.body.appendChild(overlay);
  function finish(value) {
   if (settled) return;
   settled = true;
   if (typeof document.removeEventListener === 'function') document.removeEventListener('keydown', onKeyDown, true);
   if (overlay.parentElement && typeof overlay.parentElement.removeChild === 'function') overlay.parentElement.removeChild(overlay);
   else overlay.hidden = true;
   _emitModalLifecycle('close', { id: modalId, overlay });
   if (previousFocus && typeof previousFocus.focus === 'function') {
    try { previousFocus.focus(); } catch (err) { console.warn('[fd] modal focus:', err); }
   }
   resolve(value);
  }
  const ctx = { overlay, panel, body, confirmBtn, cancelBtn, closeBtn, close: finish };
  const handleCancel = () => finish(opts.cancelValue !== undefined ? opts.cancelValue : null);
  function handleConfirm() {
   if (typeof opts.onConfirm === 'function') {
    const res = opts.onConfirm(ctx);
    if (res === false) return;
    if (res && typeof res.then === 'function') { res.then((v) => { if (v !== false) finish(v); }); return; }
    finish(res);
   } else finish(true);
  }
  function onKeyDown(e) {
   if (settled) return;
   if (e.key === 'Escape') { e.preventDefault(); if (typeof e.stopPropagation === 'function') e.stopPropagation(); handleCancel(); return; }
   if (e.key === 'Tab') trapTabFocus(e, panel);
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
  _emitModalLifecycle('open', { id: modalId, overlay, close: handleCancel });
  const initialTarget = opts.initialFocus || confirmBtn || cancelBtn || closeBtn;
  if (initialTarget && typeof initialTarget.focus === 'function') {
   try {
    initialTarget.focus();
   } catch (err) {
    if (typeof console !== 'undefined' && console.warn) {
     console.warn('[flightdeck-core] Unable to focus initial modal control:', err);
    }
   }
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
 const baseId = opts.id || 'fd-prompt-modal';
 const inputId = baseId + '-input';
 const errorId = baseId + '-error';
 if (opts.label) {
  const lbl = document.createElement('label');
  lbl.htmlFor = inputId;
  lbl.className = 'font-label text-label-sm text-on-surface-variant';
  lbl.textContent = String(opts.label);
  wrap.appendChild(lbl);
 }
 const inputEl = document.createElement(opts.multiline ? 'textarea' : 'input');
 if (!opts.multiline) inputEl.type = 'text';
 else inputEl.rows = opts.rows || 3;
 inputEl.id = inputId;
 inputEl.className = 'w-full px-md py-sm rounded bg-surface border border-outline-variant font-mono text-mono-sm text-on-surface focus:border-primary focus:outline-none fd-modal-input';
 if (opts.placeholder) inputEl.placeholder = String(opts.placeholder);
 inputEl.value = opts.defaultValue != null ? String(opts.defaultValue) : '';
 wrap.appendChild(inputEl);
 const errorEl = document.createElement('span');
 errorEl.id = errorId;
 errorEl.setAttribute('role', 'alert');
 errorEl.className = 'font-mono text-mono-sm text-error fd-modal-error';
 errorEl.hidden = true;
 wrap.appendChild(errorEl);
 function setErr(msg) {
  errorEl.textContent = msg || '';
  errorEl.hidden = !msg;
  if (msg) {
   inputEl.setAttribute('aria-invalid', 'true');
   inputEl.setAttribute('aria-describedby', errorId);
  } else if (inputEl.removeAttribute) {
   inputEl.removeAttribute('aria-invalid');
   inputEl.removeAttribute('aria-describedby');
  }
 }
 inputEl.addEventListener('input', function () {
  if (!errorEl.hidden && String(inputEl.value || '').trim()) setErr('');
 });
 return openFlightdeckModal({
  id: baseId,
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
    try {
     inputEl.select();
    } catch (err) {
     if (typeof console !== 'undefined' && console.warn) {
      console.warn('[flightdeck-core] Unable to select modal input text:', err);
     }
    }
   }
  },
  onConfirm: function () {
   const val = String(inputEl.value || '').trim();
   if (opts.required && !val) {
    setErr(opts.requiredMessage || 'This field is required.');
    if (typeof inputEl.focus === 'function') inputEl.focus();
    return false;
   }
   setErr('');
   return val;
  }
 });
}
const _CONFLICT_FIELD_LABELS = { nickname: 'Callsign / Nickname', intake_summary: 'Intake Summary', entity: 'Entity / Brand', isolated: 'Client Isolation', selectedStage: 'Selected Stage', frozenRelease: 'Frozen Release', archived: 'Archived', pricing_tier: 'Pricing Tier', full_value_usd: 'Full Value (USD)', overhead_floor_usd: 'Overhead Floor (USD)', quote_usd: 'Quote (USD)', quote_breakdown: 'Quote Breakdown', discovery_json: 'Discovery JSON', webhookQueueCount: 'Webhook Queue Count' };
const _CONFLICT_FIELD_ORDER = ['nickname', 'entity', 'isolated', 'selectedStage', 'intake_summary', 'pricing_tier', 'full_value_usd', 'overhead_floor_usd', 'quote_usd', 'quote_breakdown', 'discovery_json', 'frozenRelease', 'archived', 'webhookQueueCount'];
const _CONFLICT_IGNORED_KEYS = { matter_id: true, base_updated_at: true, updated_at: true, force: true, event: true };
const _CONFLICT_TRUNCATE_LIMIT = 90;
function _humanizeConflictFieldLabel(key) {
 if (Object.prototype.hasOwnProperty.call(_CONFLICT_FIELD_LABELS, key)) return _CONFLICT_FIELD_LABELS[key];
 if (String(key).indexOf('gates.') === 0) return 'Gate ' + String(key).slice(6).toUpperCase();
 return String(key || '').replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_-]+/g, ' ').replace(/\b\w/g, (ch) => ch.toUpperCase());
}
function _formatConflictTimestamp(iso) {
 const raw = String(iso || '').trim();
 if (!raw) return 'Unknown';
 const parsed = new Date(raw);
 if (isNaN(parsed.getTime())) return raw;
 try { return parsed.toISOString().replace('T', ' ').replace(/\.\d+Z$/, ' UTC').replace(/Z$/, ' UTC'); }
 catch (err) { console.warn('[fd] conflict ts:', err); return raw; }
}
function _formatConflictValue(fieldKey, value) {
 if (value === null || value === undefined || value === '') return { full: '—', display: '—', truncated: false };
 let full;
 if (fieldKey === 'isolated' && typeof value === 'boolean') full = value ? 'CLIENT-ISOLATED' : 'INTERNAL';
 else if (typeof value === 'boolean') full = value ? 'Yes' : 'No';
 else if (typeof value === 'number' && /_usd$/.test(fieldKey)) full = '$' + value.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
 else if (typeof value === 'object') {
  try { full = JSON.stringify(value, null, 2); }
  catch (err) { console.warn('[fd] conflict val:', err); full = String(value); }
 } else full = String(value);
 const singleLine = full.replace(/\s+/g, ' ').trim();
 return singleLine.length > _CONFLICT_TRUNCATE_LIMIT
  ? { full, display: singleLine.slice(0, _CONFLICT_TRUNCATE_LIMIT - 3) + '...', truncated: true }
  : { full, display: full, truncated: false };
}
function _conflictValuesDiffer(a, b) {
 if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) >= 1e-6;
 if (typeof a === 'boolean' && typeof b === 'boolean') return a !== b;
 if ((a && typeof a === 'object') || (b && typeof b === 'object')) {
  try { return JSON.stringify(a == null ? null : a) !== JSON.stringify(b == null ? null : b); }
  catch (err) { console.warn('[fd] conflict diff:', err); return String(a) !== String(b); }
 }
 return String(a == null ? '' : a) !== String(b == null ? '' : b);
}
function computeConflictFieldDiff(matterId, conflictOverride) {
 const mid = matterId || activeMatterId(), meta = getMatterSyncMeta(mid);
 const conflict = conflictOverride !== undefined ? conflictOverride : (meta && meta.conflict ? meta.conflict : null);
 const queue = getOutboxForMatter(mid);
 const serverState = (conflict && conflict.serverState && typeof conflict.serverState === 'object') ? conflict.serverState : {};
 const mergedPatch = {}, mergedGates = {};
 let hasMergedGates = false;
 const mergeObj = (p) => {
  if (!p || typeof p !== 'object') return;
  Object.keys(p).forEach((k) => {
   if (_CONFLICT_IGNORED_KEYS[k]) return;
   if (k === 'gates' && p.gates && typeof p.gates === 'object') {
    Object.keys(p.gates).forEach((gk) => { mergedGates[gk] = p.gates[gk]; hasMergedGates = true; });
   } else mergedPatch[k] = p[k];
  });
 };
 if (conflict && conflict.offlineMutation && conflict.offlineMutation.patch) mergeObj(conflict.offlineMutation.patch);
 queue.forEach((e) => { if (e && e.patch && (!e.matter_id || e.matter_id === mid)) mergeObj(e.patch); });
 const topKeys = Object.keys(mergedPatch).sort((a, b) => {
  const ia = _CONFLICT_FIELD_ORDER.indexOf(a), ib = _CONFLICT_FIELD_ORDER.indexOf(b);
  return (ia >= 0 && ib >= 0) ? ia - ib : ia >= 0 ? -1 : ib >= 0 ? 1 : a.localeCompare(b);
 });
 const diffs = [];
 const pushDiff = (key, localRaw, serverRaw) => {
  if (!_conflictValuesDiffer(localRaw, serverRaw)) return;
  const lf = _formatConflictValue(key, localRaw), sf = _formatConflictValue(key, serverRaw);
  diffs.push({ key, label: _humanizeConflictFieldLabel(key), localRaw, serverRaw, localDisplay: lf.display, serverDisplay: sf.display, localFull: lf.full, serverFull: sf.full, localTruncated: lf.truncated, serverTruncated: sf.truncated });
 };
 topKeys.forEach((k) => pushDiff(k, mergedPatch[k], serverState[k]));
 if (hasMergedGates) {
  const srvGates = (serverState.gates && typeof serverState.gates === 'object') ? serverState.gates : {};
  Object.keys(mergedGates).sort().forEach((gk) => pushDiff('gates.' + gk, mergedGates[gk], srvGates[gk]));
 }
 const hasLinkedOffline = Boolean(conflict && conflict.offlineMutationId != null);
 return {
  matterId: mid,
  baseUpdatedAt: (conflict && conflict.baseUpdatedAt) || (meta && meta.updated_at) || '',
  serverUpdatedAt: (conflict && (conflict.serverUpdatedAt || (conflict.serverState && conflict.serverState.updated_at))) || '',
  message: (conflict && conflict.message) || 'Matter state was updated by another session since your last sync.',
  pendingCount: queue.length + (hasLinkedOffline && queue.length === 0 ? 1 : 0),
  serverState,
  diffs
 };
}
function _normalizeServerSnapshotForHydration(remote) {
 return {
  matter_id: remote.matter_id,
  nickname: remote.nickname || '',
  intake_summary: remote.intake_summary || '',
  entity: remote.entity || 'SpatialOps',
  isolated: typeof remote.isolated === 'boolean' ? remote.isolated : true,
  selectedStage: remote.selectedStage || '00',
  frozenRelease: Boolean(remote.frozenRelease),
  archived: Boolean(remote.archived),
  pricing_tier: remote.pricing_tier || undefined,
  full_value_usd: remote.full_value_usd != null ? remote.full_value_usd : undefined,
  overhead_floor_usd: remote.overhead_floor_usd != null ? remote.overhead_floor_usd : undefined,
  quote_usd: remote.quote_usd != null ? remote.quote_usd : undefined,
  quote_breakdown: remote.quote_breakdown || '',
  discovery_json: remote.discovery_json || '',
  viability_score: remote.viability_score ?? null,
  viability_factors: remote.viability_factors || null,
  webhookQueueCount: remote.webhookQueueCount != null ? remote.webhookQueueCount : undefined,
  updated_at: remote.updated_at || undefined,
  gates: remote.gates || {}
 };
}
function _buildConflictValueCell(displayText, fullText, isTruncated, toneClass) {
 const td = _fdEl('td', 'fd-conflict-cell ' + toneClass);
 td.appendChild(_fdEl('span', 'fd-conflict-val-text', displayText));
 if (isTruncated) {
  const d = _fdEl('details', 'fd-conflict-expand');
  d.appendChild(_fdEl('summary', '', 'Show full'));
  d.appendChild(_fdEl('pre', 'fd-conflict-full-pre', fullText));
  td.appendChild(d);
 }
 return td;
}
function openConflictResolutionModal(options) {
 const opts = options && typeof options === 'object' ? options : {}, mid = opts.matterId || activeMatterId();
 const bodyWrap = _fdEl('div', 'fd-conflict-body'), errorBanner = _fdEl('div', 'fd-conflict-error');
 errorBanner.id = 'fd-conflict-modal-error'; errorBanner.setAttribute('role', 'alert'); errorBanner.hidden = true;
 const metaWrap = _fdEl('div', 'fd-conflict-meta'); metaWrap.id = 'fd-conflict-meta';
 const diffContainer = _fdEl('div', 'fd-conflict-table-wrap'); diffContainer.id = 'fd-conflict-diff-container';
 bodyWrap.appendChild(errorBanner); bodyWrap.appendChild(metaWrap); bodyWrap.appendChild(diffContainer);
 function renderDiffContent() {
  const report = computeConflictFieldDiff(mid);
  metaWrap.textContent = '';
  const addMeta = (k, id, v, title) => {
   const box = _fdEl('div', 'fd-conflict-meta-item');
   box.appendChild(_fdEl('span', 'fd-conflict-meta-key', k));
   const val = _fdEl('span', 'fd-conflict-meta-val', v);
   val.id = id;
   if (title !== undefined) val.title = title;
   box.appendChild(val);
   metaWrap.appendChild(box);
  };
  addMeta('Matter', 'fd-conflict-matter-id', report.matterId);
  addMeta('Local Base Sync', 'fd-conflict-base-ts', _formatConflictTimestamp(report.baseUpdatedAt), report.baseUpdatedAt || '');
  addMeta('Server Updated', 'fd-conflict-server-ts', _formatConflictTimestamp(report.serverUpdatedAt), report.serverUpdatedAt || '');
  diffContainer.textContent = '';
  if (!report.diffs.length) {
   const emptyNote = document.createElement('p');
   emptyNote.className = 'fd-conflict-empty';
   emptyNote.textContent = report.pendingCount > 0
    ? ('No field-level value differences detected across ' + report.pendingCount + ' queued edit(s). Choose Keep Mine to force-sync or Accept Server to reload.')
    : 'No pending local field differences detected. Choose Accept Server to reload the authoritative snapshot.';
   diffContainer.appendChild(emptyNote);
   return report;
  }
  const table = _fdEl('table', 'fd-conflict-diff-table'), thead = _fdEl('thead'), headRow = _fdEl('tr');
  table.id = 'fd-conflict-diff-table';
  ['Field', 'Your Local Edit', 'Server Value'].forEach((col) => { const th = _fdEl('th', '', col); th.setAttribute('scope', 'col'); headRow.appendChild(th); });
  thead.appendChild(headRow); table.appendChild(thead);
  const tbody = _fdEl('tbody');
  report.diffs.forEach((row) => {
   const tr = _fdEl('tr', 'fd-conflict-diff-row'); tr.dataset.fieldKey = row.key;
   tr.appendChild(_fdEl('td', 'fd-conflict-cell fd-conflict-field-label', row.label));
   const localCell = _buildConflictValueCell(row.localDisplay, row.localFull, row.localTruncated, 'fd-conflict-val-local'); localCell.dataset.colLabel = 'Your Local Edit'; tr.appendChild(localCell);
   const serverCell = _buildConflictValueCell(row.serverDisplay, row.serverFull, row.serverTruncated, 'fd-conflict-val-server'); serverCell.dataset.colLabel = 'Server Value'; tr.appendChild(serverCell);
   tbody.appendChild(tr);
  });
  table.appendChild(tbody); diffContainer.appendChild(table);
  return report;
 }
 renderDiffContent();
 return openFlightdeckModal({
  id: opts.id || 'fd-conflict-modal', title: opts.title || 'Sync Conflict — Review Changes',
  message: 'Another session updated this matter while your edits were queued. Compare diverged fields before overwriting or discarding.',
  bodyNode: bodyWrap, hideConfirm: true, cancelLabel: 'Cancel', cancelValue: { action: 'cancel', matterId: mid },
  tone: 'error', triggerEl: opts.triggerEl || null,
  onOpen: (ctx) => {
   ctx.panel.classList.add('fd-conflict-panel');
   const footer = ctx.cancelBtn && ctx.cancelBtn.parentElement ? ctx.cancelBtn.parentElement : null;
   if (!footer) return;
   footer.classList.add('fd-conflict-footer');
   const acceptServerBtn = _fdEl('button', 'px-md py-sm rounded bg-surface-container text-on-surface border border-outline-variant font-label text-label-lg hover:border-primary hover:text-primary cursor-pointer fd-conflict-btn-server', 'Accept Server');
   acceptServerBtn.type = 'button'; acceptServerBtn.id = 'fd-conflict-accept-server-btn';
   const keepMineBtn = _fdEl('button', 'px-lg py-sm rounded bg-error text-on-error border border-error font-label text-label-lg hover:opacity-90 cursor-pointer fd-conflict-btn-mine', 'Keep Mine');
   keepMineBtn.type = 'button'; keepMineBtn.id = 'fd-conflict-keep-mine-btn';
   footer.appendChild(acceptServerBtn); footer.appendChild(keepMineBtn);
   let busy = false;
   const setBusy = (v) => { busy = Boolean(v); acceptServerBtn.disabled = busy; keepMineBtn.disabled = busy; if (ctx.cancelBtn) ctx.cancelBtn.disabled = busy; if (ctx.closeBtn) ctx.closeBtn.disabled = busy; };
   const showModalError = (msg) => { errorBanner.textContent = String(msg || 'Unable to complete conflict resolution.'); errorBanner.hidden = false; };
   const clearModalError = () => { errorBanner.textContent = ''; errorBanner.hidden = true; };
   keepMineBtn.addEventListener('click', () => {
    if (busy) return;
    clearModalError(); setBusy(true);
    const cur = getMatterConflict(mid);
    const hasIdb = Boolean(cur && (cur.source === 'indexeddb' || cur.offlineMutationId != null));
    const retryChain = getPendingOutboxCount(mid) > 0
     ? flushOutbox(mid, { force: true, bypassBackoff: true }).then((r) => (r && r.status === 'synced' && hasIdb) ? _retryOfflineMutationForce(mid, cur) : r)
     : (hasIdb ? _retryOfflineMutationForce(mid, cur) : flushOutbox(mid, { force: true, bypassBackoff: true }));
    retryChain.then((res) => {
     if (res && res.status === 'synced') {
      if (typeof opts.onResolved === 'function') opts.onResolved({ action: 'keep_mine', matterId: mid, result: res });
      if (typeof showToast === 'function' && typeof document !== 'undefined') showToast('Local edits force-synced to server', 'ok');
      ctx.close({ action: 'keep_mine', matterId: mid, result: res });
      return;
     }
     setBusy(false);
     if (res && res.status === 'conflict') { renderDiffContent(); showModalError('Server state changed again while reviewing. The diff has been refreshed — review the updated server values before retrying.'); return; }
     showModalError((res && res.lastResponse && res.lastResponse.errorMessage) ? ('Sync failed: ' + res.lastResponse.errorMessage) : 'Network or server error while syncing local edits. Your queued changes are preserved.');
    }).catch((err) => { console.warn('[fd] Keep Mine failed:', err); setBusy(false); showModalError('Sync failed: ' + (err && err.message ? err.message : 'network error')); });
   });
   acceptServerBtn.addEventListener('click', () => {
    if (busy) return;
    clearModalError(); setBusy(true);
    const cur = getMatterConflict(mid), linkedIdbId = cur && cur.offlineMutationId !== undefined ? cur.offlineMutationId : null, linkedIdbTid = (cur && cur.offlineTenantId) || getActiveTenantId();
    const snapP = (cur && cur.serverState && cur.serverState.matter_id === mid)
     ? Promise.resolve(cur.serverState)
     : apiFetch('/api/state?matter_id=' + encodeURIComponent(mid)).then((res) => { if (!res || !res.ok) throw new Error((res && res.errorMessage) || ('HTTP ' + (res ? res.status : 'network'))); return res.data; });
    snapP.then((remote) => {
     if (!remote || remote.matter_id !== mid) throw new Error('Server snapshot unavailable for ' + mid);
     clearMatterOutbox(mid);
     return _clearOfflineMutationsForMatter(mid, linkedIdbId, linkedIdbTid).then(() => {
      setMatterConflict(mid, null); emitSyncStatusChange();
      const merged = applyRemoteHydration(_normalizeServerSnapshotForHydration(remote));
      if (typeof opts.onResolved === 'function') opts.onResolved({ action: 'accept_server', matterId: mid, state: merged, remote });
      if (typeof showToast === 'function' && typeof document !== 'undefined') showToast('Reloaded authoritative server state', 'ok');
      ctx.close({ action: 'accept_server', matterId: mid, state: merged, remote });
     });
     })
     .catch(function (err) {
      console.warn('[flightdeck-core] Accept Server failed:', err);
      setBusy(false);
      showModalError('Unable to load server snapshot (' + (err && err.message ? err.message : 'network error') + '). Local edits were not discarded.');
     });
   });
  }
 });
}
function activeMatterId() {
 const urlMid = getUrlMatterId();
 if (urlMid) return urlMid;
 return loadState().matter_id || '';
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
 if (label && !label.id) label.id = 'classification-label';
 const pTxt = isIsolated ? '[CLIENT-ISOLATED]' : 'INTERNAL';
 const dTxt = isIsolated ? ' · RAG BLOCKED' : ' · 768-D RAG';
 const full = pTxt + dTxt;
 if (typeof btn.setAttribute === 'function') {
  btn.setAttribute('aria-pressed', String(Boolean(isIsolated)));
  btn.setAttribute('aria-label', full);
 }
 btn.title = full + (isIsolated ? ' — vectors blocked from 768-D RAG' : ' — eligible for 768-D RAG');
 if (isIsolated) {
  btn.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-secondary-container text-on-secondary-container border-2 border-secondary font-mono text-mono-sm transition-colors duration-state-change ease-state-change cursor-pointer';
  if (icon) { icon.textContent = 'shield_lock'; icon.className = 'material-symbols-outlined text-body-md text-secondary'; }
 } else {
  btn.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm transition-colors duration-state-change ease-state-change cursor-pointer';
  if (icon) { icon.textContent = 'hub'; icon.className = 'material-symbols-outlined text-body-md text-primary'; }
 }
 if (label) {
  if (typeof document.createElement === 'function' && typeof label.appendChild === 'function') {
   label.textContent = '';
   const p = document.createElement('span'); p.textContent = pTxt;
   const d = document.createElement('span'); d.className = 'fd-classification-detail'; d.textContent = dTxt;
   label.appendChild(p); label.appendChild(d);
  } else { label.textContent = full; }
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
  driveRoute.textContent = (isIsolated ? '/[CLIENT-ISOLATED]/' : '/INTERNAL/') + (mid ? (mid + '/') : '—');
  driveRoute.className = isIsolated
   ? 'font-mono text-mono-sm text-secondary'
   : 'font-mono text-mono-sm text-tertiary';
 }
 const qdrant04 = document.getElementById('qdrant-status-04');
 if (qdrant04) {
  qdrant04.textContent = isIsolated ? 'BLOCKED' : 'INDEXED · 768-D';
  qdrant04.className = isIsolated ? 'text-secondary' : 'text-success';
 }
 const routeMetric = document.getElementById('metric-route-tree');
 if (routeMetric) routeMetric.textContent = isIsolated ? '[CLIENT-ISOLATED]' : 'INTERNAL';
 const treeRoot = document.getElementById('tree-root-badge');
 if (treeRoot) treeRoot.textContent = isIsolated ? '/[CLIENT-ISOLATED]/' : '/INTERNAL/';
 const dossierRow = document.getElementById('dossier-row');
 if (dossierRow) dossierRow.hidden = !isIsolated;
 const qdrantState = document.getElementById('metric-qdrant-state');
 if (qdrantState) {
  qdrantState.textContent = !mid ? 'Pending' : (isIsolated ? 'Blocked · Isolated' : 'Ready · Internal');
 }
 const qdrantCol = document.getElementById('metric-qdrant-collection');
 if (qdrantCol) qdrantCol.textContent = 'drive_knowledge_768d: 0';
 const fwBox = document.getElementById('qdrant-firewall-box');
 if (fwBox) {
  fwBox.className = isIsolated
   ? 'p-md rounded bg-secondary-container border border-secondary flex items-start gap-sm'
   : 'p-md rounded bg-primary-container border border-primary flex items-start gap-sm';
 }
 const fwText = document.getElementById('qdrant-firewall-text');
 if (fwText) {
  fwText.innerHTML = isIsolated
   ? '<strong>[CLIENT-ISOLATED]</strong> active: vectors are blocked from <span class="font-mono">drive_knowledge_768d</span> to prevent cross-entity RAG retrieval.'
   : '<strong>INTERNAL</strong> classification: verified chunks eligible for <span class="font-mono">drive_knowledge_768d</span> on catalog commit.';
 }
}
function hydrateDynamicMatterDOM(state) {
 if (!state) return;
 const mid = state.matter_id ? String(state.matter_id).trim() : '';
 const displayMid = mid || 'NO ACTIVE MATTER';
 const nick = state.nickname || '';
 const matterEl = document.getElementById('active-matter-id');
 if (matterEl) matterEl.textContent = displayMid;
 const nickPill = document.getElementById('active-matter-nickname');
 if (nickPill) {
  nickPill.hidden = !mid;
  nickPill.textContent = nick ? ('“' + nick + '”') : '+ Nickname';
  nickPill.title = nick
   ? ('Callsign: ' + nick + ' (click to edit or re-roll via Ollama)')
   : 'Click to set or auto-generate callsign via local Ollama';
  if (typeof nickPill.setAttribute === 'function') nickPill.setAttribute('aria-label', nick ? ('Callsign: ' + nick) : 'Set matter callsign');
 }
 const header = document.querySelector('header');
 if (header) {
  const queueCount = state.webhookQueueCount != null ? Number(state.webhookQueueCount) : 0;
  header.querySelectorAll('span').forEach(function (sp) {
   const txt = (sp.textContent || '').trim();
   if (/^\d+\s+QUEUED$/.test(txt)) {
    sp.textContent = (isNaN(queueCount) ? 0 : queueCount) + ' QUEUED';
   }
   if (/^v\d+\.\d+$/i.test(txt) && state.revision) {
    sp.textContent = state.revision;
   }
   const isHealthLabel = (typeof sp.hasAttribute === 'function' && sp.hasAttribute('data-fd-health-label'))
    || txt === 'server726 / n8n';
   if (isHealthLabel) {
    const pill = (typeof sp.closest === 'function' ? sp.closest('button#fd-health-pill-btn') : null)
     || (sp.parentElement && sp.parentElement.parentElement ? sp.parentElement.parentElement : sp.parentElement);
    if (pill && !pill.dataset.fdHealthWired) {
     pill.dataset.fdHealthWired = 'true';
     pill.id = pill.id || 'fd-health-pill-btn';
     pill.classList.add('fd-health-pill');
     if (!pill.getAttribute('aria-haspopup')) {
      pill.setAttribute('aria-haspopup', 'dialog');
     }
     if (typeof pill.removeAttribute === 'function') {
      pill.removeAttribute('aria-label');
      pill.removeAttribute('aria-labelledby');
     }
     const descEl = ensureHealthPillDesc(pill);
     if (descEl) {
      if (!descEl.textContent) {
       descEl.textContent = 'System Diagnostics and Dependency Health';
      }
      pill.setAttribute('aria-describedby', descEl.id);
     }
     pill.title = 'Click to open System Diagnostics (breakers, pending queues, JSONL export)';
     const openDiag = function () {
      if (typeof window.openSystemDiagnosticsDrawer === 'function') {
       window.openSystemDiagnosticsDrawer(pill);
      }
     };
     pill.addEventListener('click', openDiag);
    }
    if (!sp.parentElement.querySelector('.fd-live-dot')) {
     const dot = document.createElement('span');
     dot.id = 'fd-health-beacon-dot';
     dot.className = 'fd-live-dot fd-dot-unknown mr-1';
     dot.setAttribute('aria-hidden', 'true');
     sp.parentElement.insertBefore(dot, sp);
    }
   }
  });
 }
 if (window.__fdLastHealth) {
  applyHealthTelemetryToUI(window.__fdLastHealth);
 }
 const p = resolveMatterPricing(state);
 document.querySelectorAll('main span, aside span, main p, aside p').forEach(function (el) {
  if (el.id === 'active-matter-id' || el.id === 'active-quote-total' || el.id === 'drive-route-preview' || el.closest('.tier-btn') || el.children.length > 0) return;
  if (!el.dataset.fdTpl) {
   const rawTxt = el.textContent || '';
   if (rawTxt.includes('MAT-20261216-001') || rawTxt.includes('$3,600') || rawTxt.includes('3600.00')) {
    el.dataset.fdTpl = rawTxt;
   }
  }
  if (el.dataset.fdTpl) {
   el.textContent = el.dataset.fdTpl
    .replace(/MAT-20261216-001/g, displayMid)
    .replace(/QUOTE:\s*\$3,600\.00\s*\(-25%\)/g, 'QUOTE: ' + fmtUsd(p.due, 2) + ' (' + p.tierLabel + ')')
    .replace(/Partner \(-25%\)/g, p.tierLabel)
    .replace(/Partner -25%/g, p.tierLabel)
    .replace(/\$3,600\.00/g, fmtUsd(p.due, 2))
    .replace(/\$3,600/g, fmtUsd(p.due, 0));
  }
 });
 const driveRouteEl = document.getElementById('drive-route-preview');
 if (driveRouteEl) {
  driveRouteEl.textContent = (state.isolated ? '/[CLIENT-ISOLATED]/' : '/INTERNAL/') + (mid ? (mid + '/') : '—');
 }
 refreshRailDrawerJson(state);
 const railJson00 = document.getElementById('json-preview-00');
 if (railJson00) {
  railJson00.textContent = JSON.stringify({
   matter_id: mid || null,
   nickname: nick || undefined,
   entity: state.entity || 'SpatialOps',
   isolated: Boolean(state.isolated)
  }, null, 2);
 }
 const stage05Manifest = document.getElementById('stage05-release-manifest');
 if (stage05Manifest) {
  let parsedManifest = {
   matter_id: mid || null,
   release_tag: state.revision || 'v1.1',
   classification: state.isolated ? 'CLIENT-ISOLATED' : 'INTERNAL',
   qdrant_768d_leakage: 0,
   triage_counts: { P1: 0, P2: 0, P3: 0 },
   gmail_auto_send: false
  };
  try {
   const existing = JSON.parse(stage05Manifest.textContent || '{}');
   if (existing && typeof existing === 'object') {
    parsedManifest = Object.assign(parsedManifest, existing);
   }
  } catch (err) {
   console.warn('[flightdeck] stage05 manifest JSON parse failed, keeping default shape:', err);
  }
  parsedManifest.matter_id = mid || null;
  parsedManifest.release_tag = state.revision || parsedManifest.release_tag || 'v1.1';
  parsedManifest.classification = state.isolated ? 'CLIENT-ISOLATED' : 'INTERNAL';
  stage05Manifest.textContent = JSON.stringify(parsedManifest, null, 2);
 }
 const stage05BundleBtn = document.getElementById('fd-download-bundle-btn');
 if (stage05BundleBtn) {
  if (mid) {
   stage05BundleBtn.href = withTenantUrl('/api/stage05/bundle?matter_id=' + encodeURIComponent(mid));
   stage05BundleBtn.removeAttribute('aria-disabled');
   bindBundleDownloadButton(stage05BundleBtn);
  } else {
   stage05BundleBtn.href = '#';
   stage05BundleBtn.setAttribute('aria-disabled', 'true');
  }
 }
 refreshRailQuotePills(state);
 refreshStage03PricingUI(state);
 if (typeof refreshStage02ParityGuardUI === 'function') {
  refreshStage02ParityGuardUI(state);
 }
 refreshStage02cVerdictBadge(state);
 if (typeof hydrateStage01Telemetry === 'function') hydrateStage01Telemetry(state);
 if (typeof hydrateStage02Telemetry === 'function') hydrateStage02Telemetry(state);
 if (typeof hydrateStage02cTelemetry === 'function') hydrateStage02cTelemetry(state);
 if (typeof hydrateStage04Telemetry === 'function') hydrateStage04Telemetry(state);
 if (typeof hydrateStage05Telemetry === 'function') hydrateStage05Telemetry(state);
 renderStage00Payloads(state);
 refreshStepperVisuals(state);
 refreshRailGateBadges(state);
 if (typeof window.__fdSyncBrandSelectors === 'function') {
  window.__fdSyncBrandSelectors(state);
 }
}
function refreshStage02cVerdictBadge(state) {
 const badge = document.getElementById('qa-verdict-badge');
 if (!badge) return;
 const s = state || loadState();
 const gates = (s && s.gates) || {};
 const verdict = String(gates['02c'] || 'PENDING').toUpperCase();
 const icon = document.getElementById('qa-verdict-icon') || badge.querySelector('.material-symbols-outlined');
 const text = document.getElementById('qa-verdict-text');
 const exitBadge = document.getElementById('qa-exit-code-badge');
 const isPass = verdict === 'PASS' || verdict === 'APPROVED';
 const isHold = verdict.includes('HOLD') || verdict.includes('FAIL') || verdict.includes('ERR');
 badge.dataset.status = isPass ? 'PASS' : (isHold ? 'HOLD' : verdict);
 if (isPass) {
  badge.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-primary-container text-on-primary-container border border-primary font-mono text-mono-sm';
  if (icon) {
   icon.textContent = 'verified';
   icon.className = 'material-symbols-outlined text-body-md text-success';
  }
  if (text) text.textContent = 'COLAB QA: ' + verdict;
  if (exitBadge) {
   exitBadge.textContent = 'EXIT CODE: 0 (' + verdict + ')';
   exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-primary-container text-on-primary-container border border-primary';
  }
 } else if (isHold) {
  badge.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-secondary-container text-on-secondary-container border-2 border-secondary font-mono text-mono-sm';
  if (icon) {
   icon.textContent = 'gpp_maybe';
   icon.className = 'material-symbols-outlined text-body-md text-on-secondary-container';
  }
  if (text) text.textContent = 'COLAB QA: ' + verdict;
  if (exitBadge) {
   exitBadge.textContent = 'EXIT CODE: 1 (' + verdict + ')';
   exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-secondary-container text-on-secondary-container border border-secondary';
  }
 } else {
  badge.className = 'inline-flex items-center gap-xs px-md py-xs rounded bg-surface-container text-on-surface-variant border border-outline-variant font-mono text-mono-sm';
  if (icon) {
   icon.textContent = 'fact_check';
   icon.className = 'material-symbols-outlined text-body-md text-tertiary';
  }
  if (text) text.textContent = 'COLAB QA: ' + verdict;
  if (exitBadge) {
   exitBadge.textContent = 'AWAITING COMPILE';
   exitBadge.className = 'font-mono text-mono-sm px-sm py-xs rounded bg-surface-container text-on-surface-variant border border-outline-variant';
  }
 }
}
function computeTierQuoteDetails(fullVal, floorVal, tier) {
 const full = Number(fullVal) || 0;
 const floor = Number(floorVal) || 0;
 const partner = Math.round(full * 0.75 * 100) / 100;
 const ff = Math.round(full * 0.50 * 100) / 100;
 const normalizedTier = String(tier || 'PARTNER_25').toUpperCase();
 if (normalizedTier === 'FULL' || normalizedTier === 'FULL_VALUE') {
  return { due: full, tierLabel: 'Full Value', partner: partner, ff: ff, tier: normalizedTier };
 }
 if (normalizedTier === 'FF' || normalizedTier === 'FF_50') {
  return { due: ff, tierLabel: 'F&F Floor (-50%)', partner: partner, ff: ff, tier: normalizedTier };
 }
 if (normalizedTier === 'OVERHEAD' || normalizedTier === 'OVERHEAD_FLOOR') {
  const overheadDue = full > 0 ? Math.min(full, floor) : 0;
  return { due: overheadDue, tierLabel: '100% Overhead Recovery', partner: partner, ff: ff, tier: normalizedTier };
 }
 if (normalizedTier === 'PILOT_ZERO') {
  return { due: 0, tierLabel: 'PILOT-ZERO', partner: partner, ff: ff, tier: normalizedTier };
 }
 return { due: partner, tierLabel: 'Partner (-25%)', partner: partner, ff: ff, tier: normalizedTier };
}
function computeTierQuote(fullVal, floorVal, tier) {
 return computeTierQuoteDetails(fullVal, floorVal, tier).due;
}
function calculateDueDateClient(issueDate, paymentTerms, customDueDate) {
 const todayIso = new Date().toISOString().slice(0, 10);
 const rawIssue = String(issueDate || '').trim().slice(0, 10);
 const baseDate = /^\d{4}-\d{2}-\d{2}$/.test(rawIssue) ? new Date(rawIssue + 'T00:00:00Z') : new Date(todayIso + 'T00:00:00Z');
 const terms = String(paymentTerms || 'Net 15').trim();
 if (terms === 'Custom') {
  const rawCustom = String(customDueDate || '').trim().slice(0, 10);
  return /^\d{4}-\d{2}-\d{2}$/.test(rawCustom) ? rawCustom : baseDate.toISOString().slice(0, 10);
 }
 const daysMap = { 'Due on Receipt': 0, 'Net 15': 15, 'Net 30': 30, 'Net 45': 45 };
 const days = daysMap[terms] != null ? daysMap[terms] : 15;
 const due = new Date(baseDate.getTime() + days * 86400000);
 return due.toISOString().slice(0, 10);
}
function buildEntityDefaultLineItems(entity, breakdown) {
 const ent = entity === 'FieldIT-WhiteLabel' ? 'FieldIT' : (entity || 'SpatialOps');
 if (breakdown && typeof breakdown === 'object' && ('design_hrs' in breakdown || 'machine_hrs' in breakdown || 'finish_hrs' in breakdown || 'bom_usd' in breakdown)) {
  const d = Math.max(0, Number(breakdown.design_hrs) || 0);
  const m = Math.max(0, Number(breakdown.machine_hrs) || 0);
  const f = Math.max(0, Number(breakdown.finish_hrs) || 0);
  const b = Math.max(0, Number(breakdown.bom_usd) || 0);
  const rows = [];
  if (ent === 'SLCreations') {
   if (d > 0) rows.push({ title: 'CAD / Design', category: 'Engineering', quantity: d, unit_label: 'hrs', unit_rate: 75, taxable: true });
   if (m > 0) rows.push({ title: 'Laser / CNC Fabrication', category: 'Fabrication', quantity: m, unit_label: 'hrs', unit_rate: 40, taxable: true });
   if (f > 0) rows.push({ title: 'Finish & Assembly', category: 'Services', quantity: f, unit_label: 'hrs', unit_rate: 50, taxable: true });
   if (b > 0) rows.push({ title: 'Raw Materials (x1.40)', category: 'Materials', quantity: 1, unit_label: 'lot', unit_rate: Math.round(b * 1.40 * 100) / 100, taxable: true });
  } else if (ent === 'FieldIT') {
   rows.push({ title: 'Field Dispatch / Roll Fee', category: 'Dispatch', quantity: 1, unit_label: 'ea', unit_rate: 95, taxable: false });
   if (d > 0) rows.push({ title: 'On-Site Technician Labor', category: 'Services', quantity: d, unit_label: 'hrs', unit_rate: 140, taxable: false });
   if (b > 0) rows.push({ title: 'Hardware & Cabling Parts (x1.20)', category: 'Materials', quantity: 1, unit_label: 'lot', unit_rate: Math.round(b * 1.20 * 100) / 100, taxable: true });
  } else if (ent === 'Defiant Fungi') {
   if (d > 0) rows.push({ title: 'Lab & Cultivation Prep', category: 'Cultivation', quantity: d, unit_label: 'hrs', unit_rate: 40, taxable: false });
   if (b > 0) rows.push({ title: 'Substrate & Spawn COGS (x2.50)', category: 'Materials', quantity: 1, unit_label: 'kit', unit_rate: Math.round(b * 2.50 * 100) / 100, taxable: true });
  } else {
   if (d > 0) rows.push({ title: 'Principal Systems Engineering', category: 'Engineering', quantity: d, unit_label: 'hrs', unit_rate: 150, taxable: true });
   if (b > 0) rows.push({ title: 'Cloud & Hardware BOM (x1.15)', category: 'Materials', quantity: 1, unit_label: 'lot', unit_rate: Math.round(b * 1.15 * 100) / 100, taxable: true });
  }
  if (rows.length) {
   return rows.map(function (r, idx) {
    return Object.assign({ sort_order: idx, line_total: Math.round(r.quantity * r.unit_rate * 100) / 100 }, r);
   });
  }
 }
 let seed;
 if (ent === 'SLCreations') {
  seed = [
   { title: 'CAD / Design', category: 'Engineering', quantity: 1.6, unit_label: 'hrs', unit_rate: 75, taxable: true },
   { title: 'Laser / CNC Fabrication', category: 'Fabrication', quantity: 0.75, unit_label: 'hrs', unit_rate: 40, taxable: true },
   { title: 'Finish & Assembly', category: 'Services', quantity: 0.70, unit_label: 'hrs', unit_rate: 50, taxable: true },
   { title: 'Raw Materials (x1.40)', category: 'Materials', quantity: 1, unit_label: 'lot', unit_rate: 35, taxable: true }
  ];
 } else if (ent === 'FieldIT') {
  seed = [
   { title: 'Field Dispatch / Roll Fee', category: 'Dispatch', quantity: 1, unit_label: 'ea', unit_rate: 95, taxable: false },
   { title: 'On-Site Technician Labor', category: 'Services', quantity: 2.5, unit_label: 'hrs', unit_rate: 140, taxable: false },
   { title: 'Hardware & Cabling Parts (x1.20)', category: 'Materials', quantity: 1, unit_label: 'lot', unit_rate: 75, taxable: true }
  ];
 } else if (ent === 'Defiant Fungi') {
  seed = [
   { title: 'Lab & Cultivation Prep', category: 'Cultivation', quantity: 1.5, unit_label: 'hrs', unit_rate: 40, taxable: false },
   { title: 'Substrate & Spawn Batch (x2.50)', category: 'Materials', quantity: 1, unit_label: 'kit', unit_rate: 120, taxable: true }
  ];
 } else {
  seed = [
   { title: 'Telemetry Rig Pipeline Architecture', category: 'Engineering', quantity: 24, unit_label: 'hrs', unit_rate: 150, taxable: true },
   { title: 'Edge Sensor Harness & Enclosure BOM', category: 'Materials', quantity: 1, unit_label: 'lot', unit_rate: 840, taxable: true },
   { title: 'On-Site Commissioning & QA Sign-Off', category: 'Services', quantity: 4, unit_label: 'hrs', unit_rate: 90, taxable: false }
  ];
 }
 return seed.map(function (r, idx) {
  return Object.assign({ sort_order: idx, line_total: Math.round(r.quantity * r.unit_rate * 100) / 100 }, r);
 });
}
function computeQuoteTotalsClient(state) {
 const s = state || loadState();
 const prof = profileForEntity(s.entity || 'SpatialOps');
 const items = Array.isArray(s.quote_line_items) ? s.quote_line_items : [];
 let subtotal = 0;
 let rawTaxable = 0;
 if (items.length > 0) {
  items.forEach(function (it) {
   const q = Math.max(0, Number(it.quantity) || 0);
   const r = Math.max(0, Number(it.unit_rate) || 0);
   const lt = Math.round(q * r * 100) / 100;
   subtotal += lt;
   if (it.taxable !== false) rawTaxable += lt;
  });
  subtotal = Math.round(subtotal * 100) / 100;
  rawTaxable = Math.round(rawTaxable * 100) / 100;
 } else {
  subtotal = Number(s.full_value_usd);
  if (!subtotal || (s.entity && s.entity !== 'SpatialOps' && subtotal === 4800 && !s.quote_breakdown)) {
   subtotal = prof.fullDefault;
  }
  subtotal = Math.round(Math.max(0, subtotal || 0) * 100) / 100;
  rawTaxable = subtotal;
 }
 let floor = Number(s.overhead_floor_usd);
 if (!floor || floor > subtotal) {
  floor = Math.min(prof.floorDefault, subtotal || prof.floorDefault);
 }
 floor = Math.round(Math.max(0, floor) * 100) / 100;
 const tier = String(s.pricing_tier || 'PARTNER_25').toUpperCase();
 const isLegacyUntouched = Boolean(s.entity && s.entity !== 'SpatialOps' && Number(s.full_value_usd) === 4800 && !s.quote_breakdown);
 let discounted = computeTierQuote(subtotal, floor, tier);
 if (!items.length && tier !== 'PILOT_ZERO' && s.quote_usd != null && Number.isFinite(Number(s.quote_usd)) && !isLegacyUntouched) {
  discounted = Math.round(Math.max(0, Number(s.quote_usd)) * 100) / 100;
 }
 const tierCredit = Math.max(0, Math.round((subtotal - discounted) * 100) / 100);
 const taxExempt = Boolean(s.tax_exempt);
 const effTaxRate = taxExempt ? 0 : Math.round(Math.max(0, Math.min(100, Number(s.tax_rate_pct) || 0)) * 10000) / 10000;
 let taxableAmount = 0;
 let taxAmount = 0;
 let netTotal = 0;
 let depositDue = 0;
 let balanceDue = 0;
 if (tier !== 'PILOT_ZERO' && subtotal > 0 && discounted > 0) {
  const ratio = discounted / subtotal;
  taxableAmount = Math.round(rawTaxable * ratio * 100) / 100;
  taxAmount = Math.round(taxableAmount * (effTaxRate / 100) * 100) / 100;
  netTotal = Math.round((discounted + taxAmount) * 100) / 100;
  const depType = String(s.deposit_type || 'percent').toLowerCase();
  const depVal = Math.max(0, Number(s.deposit_value) || 0);
  if (depType === 'flat') {
   depositDue = Math.round(Math.min(netTotal, depVal) * 100) / 100;
  } else {
   depositDue = Math.round(netTotal * (Math.min(100, depVal) / 100) * 100) / 100;
  }
  balanceDue = Math.round(Math.max(0, netTotal - depositDue) * 100) / 100;
 }
 const issueDate = String(s.issue_date || '').trim().slice(0, 10) || new Date().toISOString().slice(0, 10);
 const paymentTerms = String(s.payment_terms || 'Net 15').trim();
 const dueDate = calculateDueDateClient(issueDate, paymentTerms, s.due_date);
 return {
  subtotal: subtotal,
  tier_credit: tierCredit,
  discounted_subtotal: discounted,
  taxable_amount: taxableAmount,
  effective_tax_rate_pct: effTaxRate,
  tax_amount: taxAmount,
  net_total: netTotal,
  deposit_due: depositDue,
  balance_due: balanceDue,
  line_item_count: items.length,
  issue_date: issueDate,
  payment_terms: paymentTerms,
  due_date: dueDate,
  floor: floor
 };
}
function resolveMatterPricing(state) {
 const s = state || loadState();
 const prof = profileForEntity(s.entity || 'SpatialOps');
 const totals = computeQuoteTotalsClient(s);
 const full = totals.subtotal;
 const floor = totals.floor;
 const q = computeTierQuoteDetails(full, floor, s.pricing_tier);
 return {
  full: full,
  partner: q.partner,
  ff: q.ff,
  floor: floor,
  due: totals.net_total,
  tier: q.tier,
  tierLabel: q.tierLabel,
  prof: prof,
  totals: totals
 };
}
function refreshRailDrawerJson(state) {
 const pre = document.getElementById('drawer-json-content');
 if (!pre) return;
 const s = state || loadState();
 const p = resolveMatterPricing(s);
 try {
  const obj = JSON.parse(pre.textContent || '{}');
  obj.matter_id = s.matter_id || null;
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
 const cardM1 = document.querySelector('.stage-card[data-stage="03-m1"]');
 if (!cardM1) return;
 const spans = cardM1.querySelectorAll('div.grid.grid-cols-2 span');
 if (spans.length < 4) return;
 const hasMatter = Boolean(state && state.matter_id && String(state.matter_id).trim());
 if (!hasMatter) {
  spans[0].textContent = 'Full: —';
  spans[1].textContent = 'Partner -25%: —';
  spans[2].textContent = 'F&F -50%: —';
  spans[3].textContent = 'Floor: —';
  spans[1].className = 'px-xs py-1 rounded bg-surface border border-outline-variant text-on-surface-variant text-center';
  return;
 }
 const p = resolveMatterPricing(state);
 spans[0].textContent = 'Full: ' + fmtUsd(p.full, 0);
 spans[1].textContent = 'Partner -25%: ' + fmtUsd(p.partner, 0);
 spans[1].className = 'px-xs py-1 rounded bg-primary-container border border-primary text-on-primary-container text-center';
 spans[2].textContent = 'F&F -50%: ' + fmtUsd(p.ff, 0);
 spans[3].textContent = 'Floor: ' + fmtUsd(p.floor, 0);
}
function refreshStage03PricingUI(state) {
 if (!window.location.pathname.includes('stage_03_rev_invoicer_mode_1_mode_2')) return;
 const s = state || loadState();
 const hasMatter = Boolean(s && s.matter_id && String(s.matter_id).trim());
 const setTxt = function (id, val) {
  const el = document.getElementById(id);
  if (el) el.textContent = val;
 };
 ['fd-s03-hold-btn', 'fd-s03-approve-btn', 'fd-s03-sticky-hold-btn', 'fd-s03-sticky-approve-btn'].forEach(function (id) {
  const btn = document.getElementById(id);
  if (btn) { btn.disabled = !hasMatter; btn.setAttribute('aria-disabled', String(!hasMatter)); }
 });
 const p = resolveMatterPricing(s);
 const t = hasMatter ? p.totals : {
  subtotal: 0, tier_credit: 0, effective_tax_rate_pct: 0, tax_amount: 0,
  net_total: 0, deposit_due: 0, balance_due: 0, payment_terms: '—', due_date: '—'
 };
 const mid = s.matter_id || 'NO-ACTIVE-MATTER';
 const rev = s.revision || 'v1.1';
 const nick = s.nickname || '';
 const ent = s.entity || 'SpatialOps';
 const entDisplay = ENTITY_DISPLAY[ent] || ent;
 setTxt('fd-calc-entity-badge', hasMatter ? p.prof.badge : 'NO ACTIVE MATTER');
 const tierMap = {
  'FULL': { val: p.full, code: 'FULL', label: 'Full Value' },
  'PARTNER': { val: p.partner, code: 'PARTNER_25', label: 'Partner (-25%)' },
  'FF': { val: p.ff, code: 'FF_50', label: 'F&F Floor (-50%)' },
  'OVERHEAD': { val: p.floor, code: 'OVERHEAD_FLOOR', label: 'Overhead' }
 };
 document.querySelectorAll('.tier-btn').forEach(function (btn) {
  const tk = btn.dataset.tier;
  const cfg = tierMap[tk];
  if (!cfg) return;
  const formatted = hasMatter ? fmtUsd(cfg.val, 2) : '—';
  btn.dataset.amount = formatted;
  const valSpan = btn.querySelector('span:last-child');
  if (valSpan) valSpan.textContent = formatted;
  const lblSpan = btn.querySelector('span:first-child');
  const isActive = hasMatter && (p.tier !== 'PILOT_ZERO') && (
   (tk === 'FULL' && (p.tier === 'FULL' || p.tier === 'FULL_VALUE')) ||
   (tk === 'PARTNER' && (p.tier === 'PARTNER_25' || p.tier === 'PARTNER')) ||
   (tk === 'FF' && (p.tier === 'FF_50' || p.tier === 'FF')) ||
   (tk === 'OVERHEAD' && (p.tier === 'OVERHEAD_FLOOR' || p.tier === 'OVERHEAD'))
  );
  btn.setAttribute('aria-pressed', String(isActive));
  btn.className = isActive
   ? 'tier-btn p-sm rounded bg-primary-container border-2 border-primary text-left flex flex-col gap-0.5 transition-colors duration-state-change ease-state-change cursor-pointer'
   : 'tier-btn p-sm rounded bg-surface border border-outline-variant text-left flex flex-col gap-0.5 hover:border-primary transition-colors duration-state-change ease-state-change cursor-pointer';
  if (lblSpan) {
   lblSpan.className = isActive
    ? 'font-label text-label-sm text-primary'
    : ('font-label text-label-sm ' + (tk === 'OVERHEAD' ? 'text-tertiary' : 'text-on-surface-variant'));
  }
 });
 const pilotSwitch = document.getElementById('m1-pilot-zero');
 if (pilotSwitch) {
  const isPilot = hasMatter && p.tier === 'PILOT_ZERO';
  pilotSwitch.setAttribute('aria-checked', String(isPilot));
  const thumb = pilotSwitch.querySelector('.switch-thumb');
  if (isPilot) {
   pilotSwitch.classList.remove('bg-surface-container', 'border-outline-variant');
   pilotSwitch.classList.add('bg-primary-container', 'border-primary');
   if (thumb) {
    thumb.classList.remove('bg-outline', 'translate-x-0.5');
    thumb.classList.add('bg-primary', 'translate-x-5');
   }
  } else {
   pilotSwitch.classList.add('bg-surface-container', 'border-outline-variant');
   pilotSwitch.classList.remove('bg-primary-container', 'border-primary');
   if (thumb) {
    thumb.classList.add('bg-outline', 'translate-x-0.5');
    thumb.classList.remove('bg-primary', 'translate-x-5');
   }
  }
 }
 setTxt('fd-sum-subtotal', fmtUsd(t.subtotal, 2));
 setTxt('fd-sum-credit-label', p.tier === 'PILOT_ZERO' ? 'Pilot Credit' : (p.tierLabel.split(' ')[0] + ' Credit'));
 setTxt('fd-sum-credit', t.tier_credit > 0 ? ('-' + fmtUsd(t.tier_credit, 2)) : '$0.00');
 setTxt('fd-sum-tax-label', s.tax_exempt ? 'Tax (Exempt)' : ('Tax (' + t.effective_tax_rate_pct + '%)'));
 setTxt('fd-sum-tax', fmtUsd(t.tax_amount, 2));
 setTxt('active-quote-total', fmtUsd(t.net_total, 2));
 setTxt('fd-s03-sticky-total', fmtUsd(t.net_total, 2));
 setTxt('fd-sum-deposit', fmtUsd(t.deposit_due, 2));
 setTxt('fd-sum-balance', fmtUsd(t.balance_due, 2));
 setTxt('fd-deposit-preview', fmtUsd(t.deposit_due, 2));
 const creditReadout = document.getElementById('fd-courtesy-credit-readout');
 if (creditReadout) {
  creditReadout.textContent = t.tier_credit > 0
   ? ('Full Custom Value: ' + fmtUsd(t.subtotal, 2) + '  |  Courtesy / Tier Credit: -' + fmtUsd(t.tier_credit, 2))
   : ('Full Custom Value: ' + fmtUsd(t.subtotal, 2) + ' (No discount applied)');
 }
 const rowCount = Array.isArray(s.quote_line_items) ? s.quote_line_items.length : 0;
 const visibleRowCount = rowCount > 0 ? rowCount : document.querySelectorAll('#fd-line-items-tbody tr.fd-line-item-row').length;
 setTxt('fd-s03-step1-summary', visibleRowCount + (visibleRowCount === 1 ? ' item' : ' items') + ' · ' + fmtUsd(t.subtotal, 2));
 setTxt('fd-s03-step2-summary', (p.tier === 'PILOT_ZERO' ? 'PILOT-ZERO' : p.tierLabel) + ' · ' + fmtUsd(t.net_total, 2));
 setTxt('fd-m2-sync-label', 'Line Items Synced (' + rowCount + (rowCount === 1 ? ' row' : ' rows') + ' · SQLite)');
 const invPdfName = 'INV-' + mid + '_' + rev + '.pdf';
 setTxt('fd-m2-pdf-name', invPdfName);
 setTxt('fd-s03m2-invoice-artifact-name', invPdfName);
 setTxt('fd-m2-issued-by', entDisplay);
 const billToDisplay = s.client_company || s.client_name || '—';
 setTxt('fd-m2-bill-to', billToDisplay);
 setTxt('fd-s03-step3-summary', (billToDisplay !== '—' ? (billToDisplay + ' · ') : '') + t.payment_terms);
 setTxt('fd-s03-step4-summary', fmtUsd(t.net_total, 2) + ' · Bal ' + fmtUsd(t.balance_due, 2));
 const rawPayStatus = String(s.payment_status || 'UNPAID').trim().toUpperCase();
 const payStatusLabel = rawPayStatus === 'DEPOSIT_PAID' ? 'DEPOSIT PAID' : (rawPayStatus === 'PAID' ? 'PAID' : 'UNPAID');
 setTxt('fd-s03m2-step2-summary', fmtUsd(t.net_total, 2) + ' · ' + t.payment_terms + ' · ' + payStatusLabel);
 setTxt('fd-m2-terms-due', t.payment_terms + ' · Due ' + t.due_date);
 setTxt('fd-m2-net-total', fmtUsd(t.net_total, 2));
 setTxt('fd-m2-deposit-due', fmtUsd(t.deposit_due, 2));
 setTxt('fd-m2-balance-due', fmtUsd(t.balance_due, 2));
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
  const toLine = s.client_email ? ('To: ' + s.client_email + '\n') : '';
  const greeting = s.client_name ? (s.client_name + ',') : 'Hello,';
  const creditLine = t.tier_credit > 0
   ? ('  Tier Credit : -' + fmtUsd(t.tier_credit, 2) + ' (' + p.tierLabel + ')\n')
   : '';
  const taxLine = s.tax_exempt
   ? '  Sales Tax   : $0.00 (Tax Exempt)\n'
   : ('  Sales Tax   : ' + fmtUsd(t.tax_amount, 2) + ' (' + t.effective_tax_rate_pct + '%)\n');
  const depLine = t.deposit_due > 0
   ? ('  Deposit Due : ' + fmtUsd(t.deposit_due, 2) + (String(s.deposit_type || 'percent') === 'percent' ? (' (' + (Number(s.deposit_value) || 0) + '%)') : ' (Flat)') + '\n' +
    '  Balance Due : ' + fmtUsd(t.balance_due, 2) + '\n')
   : '';
  draftEl.textContent =
   toLine +
   'Subject: [' + entDisplay + '] Invoice INV-' + mid + '_' + rev + ' · Net Total ' + fmtUsd(t.net_total, 2) + '\n\n' +
   greeting + '\n\n' +
   'Attached is the Stage 03 verified invoice (' + rev + ') for ' + proj + '.\n\n' +
   '  Subtotal    : ' + fmtUsd(t.subtotal, 2) + '\n' +
   creditLine +
   taxLine +
   '  Net Total   : ' + fmtUsd(t.net_total, 2) + '\n' +
   depLine +
   '  Due Date    : ' + t.due_date + ' (' + t.payment_terms + ')\n\n' +
   'Format: PLAIN_TEXT | Auto-Send: DISABLED\n' +
   '— ' + entDisplay;
 }
 if (typeof window.__fdSyncStage03Builder === 'function') {
  window.__fdSyncStage03Builder(s);
 }
 refreshStage03Mode2GateUI(s);
}
function normalizeHealthStatus(raw) {
 const s = String(raw || 'unknown').toLowerCase();
 if (s === 'ok' || s === 'degraded' || s === 'offline' || s === 'unconfigured') return s;
 return 'unknown';
}
function ensureHealthPillDesc(pill) {
 let descEl = typeof document.getElementById === 'function'
  ? document.getElementById('fd-health-pill-desc')
  : null;
 if (!descEl) {
  descEl = document.createElement('span');
  descEl.id = 'fd-health-pill-desc';
  descEl.className = 'sr-only';
  if (pill && pill.parentElement && typeof pill.parentElement.insertBefore === 'function') {
   pill.parentElement.insertBefore(descEl, pill.nextSibling || null);
  } else if (document.body && typeof document.body.appendChild === 'function') {
   document.body.appendChild(descEl);
  }
 }
 return descEl;
}
function applyHealthTelemetryToUI(health) {
 if (!health || typeof health !== 'object') return;
 window.__fdLastHealth = health;
 const deps = health.dependencies || {};
 const n8n = deps.n8n || {};
 const colab = deps.colab || {};
 const pending = deps.pending_queues || {};
 const overall = normalizeHealthStatus(health.dependencies_status || health.status || 'unknown');
 const reasons = Array.isArray(health.degraded_reasons) ? health.degraded_reasons : [];
 const pill = document.getElementById('fd-health-pill-btn');
 const dot = document.getElementById('fd-health-beacon-dot') || (pill ? pill.querySelector('.fd-live-dot') : null);
 let headerTone = overall;
 if (n8n.status === 'offline' || overall === 'offline') {
  headerTone = 'offline';
 } else if (overall === 'degraded' || n8n.status === 'degraded' || (pending.total_pending || 0) > 0) {
  headerTone = 'degraded';
 } else if (n8n.status === 'unconfigured' && overall === 'ok') {
  headerTone = 'unconfigured';
 }
 if (dot) {
  dot.className = 'fd-live-dot fd-dot-' + headerTone + ' mr-1';
  dot.dataset.healthStatus = headerTone;
 }
 if (pill) {
  pill.dataset.healthStatus = headerTone;
  pill.classList.remove('fd-card-ok', 'fd-card-degraded', 'fd-card-offline', 'fd-card-unconfigured');
  if (headerTone === 'degraded') pill.classList.add('fd-card-degraded');
  else if (headerTone === 'offline') pill.classList.add('fd-card-offline');
  const dnsIcon = pill.querySelector('.material-symbols-outlined');
  if (dnsIcon) {
   dnsIcon.classList.remove('text-success', 'text-on-surface-variant', 'fd-tone-ok', 'fd-tone-degraded', 'fd-tone-offline', 'fd-tone-unconfigured', 'fd-tone-unknown');
   dnsIcon.classList.add('fd-tone-' + headerTone);
  }
  const summaryText = reasons.length
   ? ('System Diagnostics (' + headerTone.toUpperCase() + ': ' + reasons.join('; ') + ')')
   : ('System Diagnostics (' + headerTone.toUpperCase() + ')');
  pill.title = summaryText;
  const pendingTotal = pending && typeof pending.total_pending === 'number' ? pending.total_pending : null;
  if (pendingTotal != null) {
   pill.querySelectorAll('span').forEach(function (sp) {
    if (/^\d+\s+QUEUED$/.test((sp.textContent || '').trim())) {
     sp.textContent = pendingTotal + ' QUEUED';
    }
   });
  }
  if (typeof pill.removeAttribute === 'function') {
   pill.removeAttribute('aria-label');
  }
  const descEl = ensureHealthPillDesc(pill);
  if (descEl) {
   descEl.textContent = summaryText;
   pill.setAttribute('aria-describedby', descEl.id);
  }
 }
 const colabCard = document.getElementById('colab-runtime-card');
 const colabStatusEl = document.getElementById('colab-runtime-status');
 const colabHbEl = document.getElementById('colab-runtime-heartbeat');
 const colabIconEl = document.getElementById('colab-runtime-icon');
 if (colabCard && colabStatusEl && colabHbEl) {
  const cStatus = normalizeHealthStatus(colab.status);
  colabCard.dataset.healthStatus = cStatus;
  colabCard.classList.remove('border-primary', 'border-outline-variant', 'fd-card-ok', 'fd-card-degraded', 'fd-card-offline', 'fd-card-unconfigured');
  colabCard.classList.add('fd-card-' + (cStatus === 'unknown' ? 'unconfigured' : cStatus));
  if (colabIconEl) {
   colabIconEl.classList.remove('text-primary', 'text-success', 'text-on-surface-variant', 'fd-tone-ok', 'fd-tone-degraded', 'fd-tone-offline', 'fd-tone-unconfigured', 'fd-tone-unknown');
   colabIconEl.classList.add('fd-tone-' + cStatus);
  }
  colabHbEl.classList.remove('text-success', 'text-on-surface-variant', 'fd-tone-ok', 'fd-tone-degraded', 'fd-tone-offline', 'fd-tone-unconfigured', 'fd-tone-unknown');
  colabHbEl.classList.add('fd-tone-' + cStatus);
  if (cStatus === 'ok') {
   colabStatusEl.textContent = (colab.gpu || 'GPU Runtime') + ' · Connected';
   colabHbEl.textContent = colab.latency_ms != null ? ('HEARTBEAT: ' + colab.latency_ms + 'ms') : 'HEARTBEAT: OK';
  } else if (cStatus === 'degraded') {
   colabStatusEl.textContent = 'Colab · Degraded';
   colabHbEl.textContent = colab.error ? ('DEGRADED: ' + String(colab.error).slice(0, 48)) : 'HEARTBEAT: DEGRADED';
  } else if (cStatus === 'offline') {
   colabStatusEl.textContent = 'Colab · Offline';
   colabHbEl.textContent = 'HEARTBEAT: UNREACHABLE';
  } else if (cStatus === 'unconfigured') {
   colabStatusEl.textContent = 'Colab · Unconfigured';
   colabHbEl.textContent = 'LOCAL TYPST FALLBACK';
  } else {
   colabStatusEl.textContent = 'Colab · Probing…';
   colabHbEl.textContent = 'HEARTBEAT: --';
  }
 }
}
const _ACTIVE_STAGE_JOBS = {};
function _fmtElapsed(ms) {
 const secs = Math.max(0, Number(ms || 0)) / 1000;
 return secs < 10 ? (secs.toFixed(1) + 's') : (Math.round(secs) + 's');
}
function _stepStatusLabel(status) {
 const s = String(status || 'pending').toLowerCase();
 if (s === 'running') return 'RUNNING';
 if (s === 'succeeded') return 'DONE';
 if (s === 'failed') return 'FAILED';
 if (s === 'canceled') return 'CANCELED';
 return 'PENDING';
}
function _stepToneClass(status) {
 const s = String(status || 'pending').toLowerCase();
 if (s === 'succeeded') return 'fd-tone-ok';
 if (s === 'failed') return 'fd-tone-offline';
 if (s === 'canceled') return 'fd-tone-degraded';
 if (s === 'running') return 'text-primary';
 return 'text-on-surface-variant';
}
function _renderJobTimelineDOM(host, job, opts) {
 if (!host || !job) return;
 host.hidden = false;
 host.dataset.jobId = job.job_id || '';
 host.dataset.jobStatus = job.status || 'pending';
 host.textContent = '';
 const header = document.createElement('div');
 header.className = 'flex flex-wrap items-center justify-between gap-xs pb-xs border-b border-outline-variant';
 const left = document.createElement('div');
 left.className = 'flex items-center gap-xs flex-wrap';
 const title = document.createElement('span');
 title.className = 'font-label text-label-sm text-on-surface';
 title.textContent = (opts.title || ('STAGE ' + String(job.stage || '').toUpperCase() + ' RUN'));
 const badge = document.createElement('span');
 badge.className = 'font-mono text-[10px] px-xs py-0.5 rounded border border-outline-variant bg-surface tabular-nums ' + _stepToneClass(job.status);
 badge.textContent = String(job.status || 'pending').toUpperCase() + ' · ' + _fmtElapsed(job.elapsed_ms);
 const idSpan = document.createElement('span');
 idSpan.className = 'font-mono text-[10px] text-on-surface-variant tabular-nums';
 idSpan.textContent = job.job_id || '';
 left.appendChild(title);
 left.appendChild(badge);
 left.appendChild(idSpan);
 const actions = document.createElement('div');
 actions.className = 'flex items-center gap-xs';
 const isRunning = job.status === 'pending' || job.status === 'running';
 const isRetryable = job.status === 'failed' || job.status === 'canceled';
 if (isRunning) {
  const cancelBtn = document.createElement('button');
  cancelBtn.type = 'button';
  cancelBtn.className = 'fd-job-cancel-btn px-sm py-0.5 rounded bg-surface-container text-on-secondary-container border border-secondary font-mono text-[10px] font-semibold hover:bg-secondary-container cursor-pointer';
  cancelBtn.textContent = 'Cancel Run';
  cancelBtn.addEventListener('click', function () {
   cancelBtn.disabled = true;
   cancelBtn.textContent = 'Canceling…';
   if (typeof opts.onCancelClick === 'function') opts.onCancelClick(job.job_id);
  });
  actions.appendChild(cancelBtn);
 }
 if (isRetryable) {
  const retryBtn = document.createElement('button');
  retryBtn.type = 'button';
  retryBtn.className = 'fd-job-retry-btn px-sm py-0.5 rounded bg-primary text-on-primary border border-primary font-mono text-[10px] font-semibold hover:bg-on-primary-container cursor-pointer';
  retryBtn.textContent = 'Retry from Failed Step';
  retryBtn.addEventListener('click', function () {
   retryBtn.disabled = true;
   retryBtn.textContent = 'Retrying…';
   if (typeof opts.onRetryClick === 'function') opts.onRetryClick(job.job_id);
  });
  actions.appendChild(retryBtn);
 }
 header.appendChild(left);
 header.appendChild(actions);
 host.appendChild(header);
 const list = document.createElement('div');
 list.className = 'flex flex-col gap-1';
 const steps = Array.isArray(job.steps) ? job.steps : [];
 steps.forEach(function (st, idx) {
  const row = document.createElement('div');
  row.className = 'fd-job-step-row';
  row.dataset.stepId = st.id || String(idx);
  row.dataset.stepStatus = st.status || 'pending';
  const info = document.createElement('div');
  info.className = 'flex flex-col gap-0.5 min-w-0';
  const lbl = document.createElement('span');
  lbl.className = 'font-mono text-mono-sm text-on-surface';
  lbl.textContent = (idx + 1) + '. ' + (st.label || st.id || 'Step');
  info.appendChild(lbl);
  if (st.detail) {
   const det = document.createElement('span');
   det.className = 'font-mono text-[10px] text-on-surface-variant break-words';
   det.textContent = st.detail;
   info.appendChild(det);
  }
  if (st.error) {
   const errEl = document.createElement('span');
   errEl.className = 'font-mono text-[10px] fd-tone-offline break-words';
   errEl.textContent = 'Error: ' + st.error;
   info.appendChild(errEl);
  }
  const meta = document.createElement('span');
  meta.className = 'font-mono text-[10px] tabular-nums shrink-0 ' + _stepToneClass(st.status);
  meta.textContent = _stepStatusLabel(st.status) + (st.elapsed_ms ? (' · ' + _fmtElapsed(st.elapsed_ms)) : '');
  row.appendChild(info);
  row.appendChild(meta);
  list.appendChild(row);
 });
 host.appendChild(list);
 if (job.error && job.status === 'failed') {
  const errBanner = document.createElement('div');
  errBanner.className = 'font-mono text-[11px] fd-tone-offline pt-xs border-t border-outline-variant break-words';
  errBanner.textContent = job.error;
  host.appendChild(errBanner);
 }
}
function runAsyncStageJob(options) {
 const opts = options || {};
 const stageKey = opts.stageKey || opts.url || 'stage';
 if (_ACTIVE_STAGE_JOBS[stageKey]) {
  showToast('A run is already active for this stage.', 'hold');
  return Promise.resolve(null);
 }
 const buttons = (Array.isArray(opts.lockButtons) ? opts.lockButtons : [opts.triggerBtn]).filter(Boolean);
 function setLocked(locked) {
  _ACTIVE_STAGE_JOBS[stageKey] = Boolean(locked);
  buttons.forEach(function (b) { b.disabled = Boolean(locked); });
 }
 function ensureTimelineHost() {
  if (opts.timelineId) {
   const existing = document.getElementById(opts.timelineId);
   if (existing) return existing;
  }
  if (!opts.mountAnchor) return null;
  const host = document.createElement('div');
  if (opts.timelineId) host.id = opts.timelineId;
  host.className = 'fd-job-timeline mt-sm';
  host.setAttribute('role', 'region');
  host.setAttribute('aria-live', 'polite');
  host.setAttribute('aria-label', (opts.title || 'Stage Run Progress'));
  if (opts.mountPosition === 'append' && typeof opts.mountAnchor.appendChild === 'function') {
   opts.mountAnchor.appendChild(host);
  } else if (typeof opts.mountAnchor.insertAdjacentElement === 'function') {
   opts.mountAnchor.insertAdjacentElement('afterend', host);
  } else if (opts.mountAnchor.parentElement && typeof opts.mountAnchor.parentElement.appendChild === 'function') {
   opts.mountAnchor.parentElement.appendChild(host);
  }
  return host;
 }
 setLocked(true);
 if (opts.startToast) {
  showToast(opts.startToast, 'ok');
 }
 const payload = Object.assign({}, opts.body || {}, { async: true });
 return apiFetch(opts.url, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(payload)
 }).then(function (res) {
  if (!res.ok) {
   setLocked(false);
   if (typeof opts.onFailure === 'function') {
    opts.onFailure(res.errorMessage || 'Request failed', res);
   } else {
    showToast(res.errorMessage || 'Stage request failed', 'error');
   }
   return null;
  }
  const data = res.data;
  if (!data || !data.job_id) {
   setLocked(false);
   if (typeof opts.onSuccess === 'function') opts.onSuccess(data, null);
   return data;
  }
  const host = ensureTimelineHost();
  let pollTimer = null;
  function stopPolling() {
   if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
   }
  }
  function handleCancel(jobId) {
   apiFetch('/api/jobs/' + encodeURIComponent(jobId) + '/cancel', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}'
   }).then(function (cRes) {
    if (cRes.ok && cRes.data) {
     stopPolling();
     setLocked(false);
     _renderJobTimelineDOM(host, cRes.data, renderCallbacks);
     showToast('Run canceled (' + jobId + ')', 'hold');
     if (typeof opts.onCanceled === 'function') opts.onCanceled(cRes.data);
    }
   });
  }
  function handleRetry(jobId) {
   setLocked(true);
   apiFetch('/api/jobs/' + encodeURIComponent(jobId) + '/retry', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: '{}'
   }).then(function (rRes) {
    if (!rRes.ok || !rRes.data) {
     setLocked(false);
     showToast(rRes.errorMessage || 'Retry failed', 'error');
     return;
    }
    showToast('Retrying from failed step (' + jobId + ')…', 'ok');
    _renderJobTimelineDOM(host, rRes.data, renderCallbacks);
    pollJob(rRes.data.job_id);
   });
  }
  const renderCallbacks = {
   title: opts.title,
   onCancelClick: handleCancel,
   onRetryClick: handleRetry
  };
  function pollJob(jobId) {
   stopPolling();
   apiFetch('/api/jobs/' + encodeURIComponent(jobId)).then(function (pRes) {
    if (!pRes.ok || !pRes.data) {
     setLocked(false);
     showToast(pRes.errorMessage || 'Lost connection while polling job status', 'error');
     return;
    }
    const job = pRes.data;
    _renderJobTimelineDOM(host, job, renderCallbacks);
    if (job.status === 'pending' || job.status === 'running') {
     pollTimer = setTimeout(function () { pollJob(jobId); }, Number(opts.pollMs || 350));
     return;
    }
    setLocked(false);
    if (job.status === 'succeeded') {
     if (typeof opts.onSuccess === 'function') opts.onSuccess(job.result, job);
    } else if (job.status === 'canceled') {
     showToast('Run canceled', 'hold');
     if (typeof opts.onCanceled === 'function') opts.onCanceled(job);
    } else {
     const msg = job.error || 'Stage job failed';
     if (typeof opts.onFailure === 'function') {
      opts.onFailure(msg, job);
     } else {
      showToast(msg, 'error');
     }
    }
   });
  }
  _renderJobTimelineDOM(host, data, renderCallbacks);
  if (data.status === 'pending' || data.status === 'running') {
   pollTimer = setTimeout(function () { pollJob(data.job_id); }, Number(opts.pollMs || 250));
  } else {
   setLocked(false);
   if (data.status === 'succeeded' && typeof opts.onSuccess === 'function') {
    opts.onSuccess(data.result, data);
   } else if (data.status === 'failed' && typeof opts.onFailure === 'function') {
    opts.onFailure(data.error || 'Stage job failed', data);
   }
  }
  return data;
 });
}
window.FlightDeckJobRunner = {
 run: runAsyncStageJob,
 applyHealthTelemetryToUI: applyHealthTelemetryToUI
};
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
 } catch (err) {
  if (_isQuotaError(err)) {
   return Object.assign(record, { quotaExceeded: true, errorMessage: _notifyStorageQuota('local draft', err) });
  }
  console.warn('[flightdeck] failed to write local draft', err);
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
 const dialog = document.getElementById('fd-unsaved-modal') || backdrop;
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
   trapTabFocus(e, dialog);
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
 'button',
 'input',
 'select',
 'textarea',
 '[tabindex]'
].join(', ');
function getFocusableElements(container) {
 if (!container || typeof container.querySelectorAll !== 'function') return [];
 return Array.from(container.querySelectorAll(FD_FOCUSABLE_SELECTOR)).filter(function (el) {
  if (
   !el ||
   el.disabled ||
   (el.tagName === 'INPUT' && String(el.type || '').toLowerCase() === 'hidden') ||
   el.hidden ||
   (typeof el.closest === 'function' && el.closest('[hidden]')) ||
   (typeof el.getAttribute === 'function' && (el.getAttribute('aria-hidden') === 'true' || el.getAttribute('tabindex') === '-1'))
  ) {
   return false;
  }
  if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
   const style = window.getComputedStyle(el);
   if (style && (style.display === 'none' || style.visibility === 'hidden')) return false;
  }
  return true;
 });
}
function trapTabFocus(e, container, fallbackEl) {
 if (!e || e.key !== 'Tab' || !container) return false;
 const focusables = getFocusableElements(container);
 if (!focusables.length) {
  if (typeof e.preventDefault === 'function') e.preventDefault();
  const target = fallbackEl || container;
  if (target && typeof target.focus === 'function') target.focus();
  return true;
 }
 const first = focusables[0];
 const last = focusables[focusables.length - 1];
 const active = typeof document !== 'undefined' && document ? document.activeElement : null;
 const insideContainer = typeof container.contains === 'function'
  ? container.contains(active)
  : focusables.indexOf(active) !== -1;
 if (e.shiftKey) {
  if (active === first || !insideContainer) {
   if (typeof e.preventDefault === 'function') e.preventDefault();
   if (typeof last.focus === 'function') last.focus();
   return true;
  }
 } else if (active === last || !insideContainer) {
  if (typeof e.preventDefault === 'function') e.preventDefault();
  if (typeof first.focus === 'function') first.focus();
  return true;
 }
 return false;
}
function createAccessibleDialog(modal, options) {
 const opts = options || {};
 if (typeof modal.setAttribute === 'function') {
  modal.setAttribute('role', 'dialog');
  modal.setAttribute('aria-modal', 'true');
  if (opts.labelledBy) {
   modal.setAttribute('aria-labelledby', opts.labelledBy);
  }
  const hasTabindex = typeof modal.hasAttribute === 'function'
   ? modal.hasAttribute('tabindex')
   : (typeof modal.getAttribute === 'function' && modal.getAttribute('tabindex') != null);
  if (!hasTabindex) {
   modal.setAttribute('tabindex', '-1');
  }
 }
 let openerEl = null;
 function resolveInitialFocus() {
  if (typeof opts.initialFocus === 'function') return opts.initialFocus();
  if (typeof opts.initialFocus === 'string') {
   return typeof modal.querySelector === 'function' ? modal.querySelector(opts.initialFocus) : null;
  }
  if (opts.initialFocus && typeof opts.initialFocus.focus === 'function') return opts.initialFocus;
  const focusables = getFocusableElements(modal);
  return focusables[0] || modal;
 }
 function close(closeOpts) {
  if (modal.hidden) return;
  if (typeof opts.canClose === 'function' && !opts.canClose()) return;
  modal.hidden = true;
  const restore = !closeOpts || closeOpts.restoreFocus !== false;
  if (typeof opts.onClose === 'function') {
   opts.onClose();
  }
  const targetOpener = openerEl;
  openerEl = null;
  if (restore && targetOpener && typeof targetOpener.focus === 'function') {
   const stillInDoc = typeof targetOpener.isConnected === 'boolean'
    ? targetOpener.isConnected
    : (typeof document.contains === 'function' ? document.contains(targetOpener) : true);
   if (stillInDoc) {
    try {
     targetOpener.focus();
    } catch (err) {
     if (typeof console !== 'undefined' && console.warn) {
      console.warn('[flightdeck-core] dialog focus restore failed:', err);
     }
    }
   }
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
 let destroyed = false;
 function onKeyDown(e) {
  if (destroyed || modal.hidden || (e && e.defaultPrevented)) return;
  if (typeof opts.isActive === 'function' && !opts.isActive()) return;
  if (e.key === 'Escape') {
   e.preventDefault();
   close({ restoreFocus: true });
   return;
  }
  if (e.key === 'Tab') {
   trapTabFocus(e, modal, modal);
  }
 }
 function destroy() {
  if (destroyed) return;
  destroyed = true;
  if (typeof document.removeEventListener === 'function') {
   document.removeEventListener('keydown', onKeyDown);
  }
 }
 if (typeof document.addEventListener === 'function') {
  document.addEventListener('keydown', onKeyDown);
 }
 return { open: open, close: close, destroy: destroy };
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
function initAccessibleMenu(trigger, menu) {
 if (!trigger || !menu) return null;
 if (menu.__fdMenuCtrl) return menu.__fdMenuCtrl;
 function items() {
  return menu.querySelectorAll ? Array.from(menu.querySelectorAll('[role="menuitem"]')).filter(function (el) {
   return !el.disabled && !el.hidden && el.getAttribute('aria-disabled') !== 'true' && (!el.style || el.style.display !== 'none');
  }) : [];
 }
 function focusAt(list, idx) {
  if (!list.length) return;
  const n = ((idx % list.length) + list.length) % list.length;
  list.forEach(function (it, i) { it.setAttribute('tabindex', i === n ? '0' : '-1'); });
  if (list[n].focus) list[n].focus();
 }
 function open(last) {
  menu.hidden = false;
  trigger.setAttribute('aria-expanded', 'true');
  const list = items();
  if (list.length) focusAt(list, last ? list.length - 1 : 0);
 }
 function close(restore) {
  const was = !menu.hidden;
  menu.hidden = true;
  trigger.setAttribute('aria-expanded', 'false');
  if (was && restore && trigger.focus) trigger.focus();
 }
 trigger.addEventListener('click', function (e) {
  if (e && e.stopPropagation) e.stopPropagation();
  if (menu.hidden) open(false);
  else close(false);
 });
 trigger.addEventListener('keydown', function (e) {
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
   e.preventDefault();
   open(e.key === 'ArrowUp');
  }
 });
 menu.addEventListener('keydown', function (e) {
  const list = items();
  const idx = list.indexOf(document.activeElement);
  const k = e.key;
  if (k === 'ArrowDown') { e.preventDefault(); focusAt(list, idx < 0 ? 0 : idx + 1); }
  else if (k === 'ArrowUp') { e.preventDefault(); focusAt(list, idx <= 0 ? list.length - 1 : idx - 1); }
  else if (k === 'Home') { e.preventDefault(); focusAt(list, 0); }
  else if (k === 'End') { e.preventDefault(); focusAt(list, list.length - 1); }
  else if (k === 'Tab') close(false);
 });
 menu.addEventListener('click', function (e) {
  const t = e && e.target;
  if (t && ((t.closest && t.closest('[role="menuitem"]')) || t.getAttribute('role') === 'menuitem')) close(false);
 });
 document.addEventListener('click', function (e) {
  const t = e && e.target;
  if (!menu.hidden && !(menu.contains && menu.contains(t)) && !(trigger.contains && trigger.contains(t))) close(false);
 });
 document.addEventListener('keydown', function (e) {
  if (e.key === 'Escape' && !menu.hidden) { e.preventDefault(); close(true); }
 });
 return (menu.__fdMenuCtrl = { open: open, close: close, setOpen: function (v, r) { if (v) open(false); else close(r); } });
}
function initAccessibleTablists(root) {
 const scope = root || document;
 scope.querySelectorAll('[role="tablist"]').forEach(function (tablist) {
  if (tablist.dataset.fdTablistInit === 'true') return;
  tablist.dataset.fdTablistInit = 'true';
  const managed = tablist.dataset.fdTablistManaged === 'true';
  const tabs = Array.from(tablist.querySelectorAll('[role="tab"]'));
  if (!tabs.length) return;
  tabs.forEach(function (tab) {
   if (tab.getAttribute('aria-controls') || !tab.dataset.tab) return;
   const c = ['panel-' + tab.dataset.tab, 'intake-panel-' + tab.dataset.tab];
   for (let i = 0; i < c.length; i++) {
    if (document.getElementById(c[i])) { tab.setAttribute('aria-controls', c[i]); break; }
   }
  });
  function sync(activeTab, syncPanels) {
   tabs.forEach(function (t) {
    const on = t === activeTab;
    t.setAttribute('aria-selected', String(on));
    t.setAttribute('tabindex', on ? '0' : '-1');
    if (syncPanels) {
     const pid = t.getAttribute('aria-controls');
     const p = pid ? document.getElementById(pid) : null;
     if (p) p.hidden = !on;
    }
   });
  }
  function syncRoving() {
   const cur = tabs.find(function (t) { return t.getAttribute('aria-selected') === 'true'; }) || tabs[0];
   tabs.forEach(function (t) { t.setAttribute('tabindex', t === cur ? '0' : '-1'); });
   return cur;
  }
  sync(tabs.find(function (t) { return t.getAttribute('aria-selected') === 'true'; }) || tabs[0], false);
  tabs.forEach(function (tab, idx) {
   tab.addEventListener('click', function () { managed ? syncRoving() : sync(tab, true); });
   tab.addEventListener('keydown', function (e) {
    const k = e.key;
    const nextIdx = k === 'ArrowRight' ? (idx + 1) % tabs.length : k === 'ArrowLeft' ? (idx - 1 + tabs.length) % tabs.length : k === 'Home' ? 0 : k === 'End' ? tabs.length - 1 : -1;
    if (nextIdx < 0) return;
    e.preventDefault();
    const target = tabs[nextIdx];
    if (managed) {
     target.click();
     if (syncRoving() === target && target.focus) target.focus();
    } else {
     sync(target, false);
     target.focus();
     target.click();
    }
   });
  });
 });
}
if (typeof window !== 'undefined' && window) {
 Object.assign(window, {
  getActiveTenantId, setActiveTenantId, getTenantStorageKey, getTenantOutboxStorageKey, getTenantSyncMetaStorageKey,
  hydrateTenantOnBoot, clearTenantState, switchTenant, authFetch, apiFetch,
  fetchAuthenticatedFileBlob, revokeAuthenticatedPreviewUrl, loadAuthenticatedPreview,
  downloadAuthenticatedFile, openAuthenticatedFileInTab, bindAuthenticatedFileLink,
  downloadAuthenticatedBundle, bindBundleDownloadButton, generateIdempotencyKey, getPendingMutationCount, replayOfflineQueue, refreshIdbQueueCache,
  listUnifiedOfflineQueue, retryOfflineQueueItem, retryAllOfflineQueueItems, discardOfflineQueueItem, openOfflineQueueDrawer,
  flushOfflineQueue, getSyncBadgeState, activeMatterId, getPendingOutboxCount, getSyncStatus, subscribeSyncStatus,
  getMatterConflict, setMatterConflict, setMatterUpdatedAt, getMatterSyncMeta, flushOutbox, clearMatterOutbox,
  applyRemoteHydration, openFlightdeckModal, onFlightdeckModalLifecycle, getFocusableElements,
  trapTabFocus, computeConflictFieldDiff, openConflictResolutionModal, registerFlightdeckServiceWorker
 });
 window.createAccessibleDialog = createAccessibleDialog;
 window.initAccessibleMenu = initAccessibleMenu;
 window.initAccessibleTablists = initAccessibleTablists;
 const _bootTid = getActiveTenantId();
 if (_bootTid) setActiveTenantId(_bootTid);
 const _doc = typeof document !== 'undefined' && document;
 if (!getTelegramInitData() && (_hasOidcCode() || getOidcConfig() || getOidcSession())) initOidcAuth();
 if (_doc && (_doc.readyState === 'loading' || _doc.readyState === 'interactive') && typeof _doc.addEventListener === 'function') {
  _doc.addEventListener('DOMContentLoaded', () => {
   if (!_bootTid) hydrateTenantOnBoot();
   if (!getTelegramInitData()) initOidcAuth();
  });
 }
 registerFlightdeckServiceWorker();
}
