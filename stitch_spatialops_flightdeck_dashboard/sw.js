/* SpatialOps, LLC FlightDeck — Static & App-Shell Service Worker
 * Precaches the core app-shell root HTML, shared core JS/CSS, manifest/icons,
 * and preloaded icon font in a versioned Cache Storage bucket, while caching
 * secondary routes, modules, icons, and fonts on demand at runtime and strictly
 * excluding /api/, /healthz, and /sw.js so tenant API data never leaks across sessions.
 */
'use strict';

const CACHE_VERSION = 'v7';
const CACHE_PREFIX = 'flightdeck-static-';
const CACHE_NAME = CACHE_PREFIX + CACHE_VERSION;
const STATIC_CACHE = CACHE_NAME;
const LEGACY_CACHE_PREFIXES = ['flightdeck-static-', 'flightdeck-app-shell-', 'flightdeck-shell-'];

const PRECACHE_URLS = [
  /* Core app-shell root HTML */
  '/',

  /* Core FlightDeck JS modules */
  '/assets/flightdeck-core.js?v=3',
  '/assets/flightdeck-shell.js?v=3',
  '/assets/flightdeck-actions.js?v=3',
  '/assets/flightdeck-upload.js?v=3',

  /* Core stylesheets */
  '/brand.css',
  '/assets/vendor/tailwind.min.css',
  '/assets/fonts/fonts.css?v=2',
  '/assets/flightdeck-polish.css',

  /* PWA manifest and core icons */
  '/site.webmanifest',
  '/favicon.svg',

  /* Preloaded Material Symbols icon font */
  '/assets/fonts/font_fd19e771c0.woff2'
];

const TMA_PRECACHE_URLS = [
  /* Telegram Mini App shell, assets, and vendored SDK */
  '/tma.html',
  '/assets/flightdeck-tma.js?v=3',
  '/assets/flightdeck-tma.css',
  '/assets/flightdeck-tma-app.js?v=3',
  '/assets/flightdeck-branding.js?v=3',
  '/assets/vendor/telegram-web-app.js'
];

const ALL_PRECACHE_URLS = PRECACHE_URLS.concat(TMA_PRECACHE_URLS);

const OPTIONAL_PRECACHE_URLS = [
  '/brand.json'
];

const TENANT_BRAND_PATHS = new Set([
  '/brand.json',
  '/brand.css',
  '/site.webmanifest',
  '/favicon.svg',
  '/favicon.ico',
  '/apple-touch-icon.png',
  '/icon-192.png',
  '/icon-512.png'
]);

const ROOT_STATIC_PATHS = new Set([]);

function precacheIndividually(cache, urls) {
  return Promise.all(
    (urls || ALL_PRECACHE_URLS).map(function (url) {
      const req = typeof Request === 'function' ? new Request(url, { cache: 'reload' }) : url;
      return fetch(req)
        .then(function (response) {
          if (response && response.ok) {
            return cache.put(url, response);
          }
          return null;
        })
        .catch(function () {
          return null;
        });
    })
  );
}

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(STATIC_CACHE)
      .then(function (cache) {
        let corePromise;
        if (typeof cache.addAll === 'function') {
          corePromise = cache.addAll(ALL_PRECACHE_URLS).catch(function (err) {
            if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
              console.warn('[flightdeck-sw] cache.addAll fallback to per-URL precache:', err);
            }
            return precacheIndividually(cache, ALL_PRECACHE_URLS);
          });
        } else {
          corePromise = precacheIndividually(cache, ALL_PRECACHE_URLS);
        }
        return corePromise.then(function () {
          return precacheIndividually(cache, OPTIONAL_PRECACHE_URLS);
        });
      })
      .then(function () {
        if (typeof self.skipWaiting === 'function') {
          return self.skipWaiting();
        }
        return undefined;
      })
      .catch(function (err) {
        if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
          console.warn('[flightdeck-sw] precache failed:', err);
        }
      })
  );
});

function purgeTenantBrandCache() {
  return caches.open(STATIC_CACHE)
    .then(function (cache) {
      if (typeof cache.keys !== 'function') {
        return Promise.all(
          Array.from(TENANT_BRAND_PATHS).map(function (path) {
            return cache.delete(path);
          })
        );
      }
      return cache.keys().then(function (requests) {
        return Promise.all(
          requests
            .filter(function (req) {
              const rawUrl = typeof req === 'string' ? req : (req && req.url ? req.url : '');
              if (!rawUrl) return false;
              let pathname = rawUrl;
              try {
                const base = (self.location && self.location.origin) ? self.location.origin : 'http://localhost';
                pathname = new URL(rawUrl, base).pathname;
              } catch (_) {
                pathname = rawUrl;
              }
              return isTenantBrandPath(pathname);
            })
            .map(function (req) {
              return cache.delete(req);
            })
        );
      });
    })
    .catch(function (err) {
      if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
        console.warn('[flightdeck-sw] tenant brand cache purge failed:', err);
      }
    });
}

self.addEventListener('message', function (event) {
  const data = event && event.data;
  if (!data || data.type !== 'CLEAR_TENANT_CACHE') {
    return;
  }
  const purgePromise = purgeTenantBrandCache();
  if (event && typeof event.waitUntil === 'function') {
    event.waitUntil(purgePromise);
  }
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys()
      .then(function (keys) {
        return Promise.all(
          keys
            .filter(function (key) {
              if (key === STATIC_CACHE) return false;
              return LEGACY_CACHE_PREFIXES.some(function (prefix) {
                return key.indexOf(prefix) === 0;
              });
            })
            .map(function (key) {
              return caches.delete(key);
            })
        );
      })
      .then(function () {
        if (self.clients && typeof self.clients.claim === 'function') {
          return self.clients.claim();
        }
        return undefined;
      })
      .catch(function (err) {
        if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
          console.warn('[flightdeck-sw] activate cleanup failed:', err);
        }
      })
  );
});

function isHtmlNavigation(request, url) {
  if (request.mode === 'navigate') {
    return true;
  }
  const accept = request.headers && typeof request.headers.get === 'function'
    ? (request.headers.get('accept') || '')
    : '';
  if (accept.indexOf('text/html') !== -1) {
    return true;
  }
  return url.pathname === '/' || url.pathname.endsWith('.html');
}

function isTenantBrandPath(pathname) {
  return Boolean(pathname) && (
    TENANT_BRAND_PATHS.has(pathname) ||
    pathname === '/brand' ||
    pathname.startsWith('/brand/')
  );
}

function isStaticAsset(url) {
  const pathname = url.pathname;
  if (isTenantBrandPath(pathname)) {
    return false;
  }
  if (pathname.startsWith('/assets/brand/spatialops-')) {
    return false;
  }
  return (
    pathname.startsWith('/assets/') ||
    ROOT_STATIC_PATHS.has(pathname) ||
    pathname.endsWith('.woff2') ||
    pathname.endsWith('.css') ||
    pathname.endsWith('.js') ||
    pathname.endsWith('.svg') ||
    pathname.endsWith('.png') ||
    pathname.endsWith('.ico') ||
    pathname.endsWith('.webmanifest')
  );
}

function cachePutSafe(cacheKey, response) {
  if (!response || !(response.ok || response.status === 200) || (response.type && response.type !== 'basic')) {
    return Promise.resolve();
  }
  const clone = response.clone();
  return caches.open(STATIC_CACHE)
    .then(function (cache) {
      return cache.put(cacheKey, clone);
    })
    .catch(function (err) {
      if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
        console.warn('[flightdeck-sw] cache.put failed:', err);
      }
    });
}

function buildOfflineNavigationResponse() {
  const html = [
    '<!DOCTYPE html>',
    '<html lang="en">',
    '<head>',
    '<meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    '<title>Offline — Page Unavailable</title>',
    '<style>',
    '*{box-sizing:border-box;margin:0;padding:0}',
    'body{min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;background:#0B0F1A;color:#F8FAFC;font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif}',
    '.card{max-width:460px;width:100%;background:#111827;border:1px solid #1F2937;border-radius:12px;padding:28px;text-align:left}',
    '.eyebrow{font-size:12px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:#38BDF8;margin-bottom:10px}',
    'h1{font-size:22px;line-height:1.3;margin-bottom:10px;color:#F8FAFC}',
    'p{font-size:14px;line-height:1.55;color:#CBD5E1;margin-bottom:22px}',
    '.actions{display:flex;flex-wrap:wrap;gap:12px}',
    '.btn{display:inline-flex;align-items:center;justify-content:center;padding:10px 16px;border-radius:8px;font-size:14px;font-weight:600;text-decoration:none;cursor:pointer;border:1px solid transparent}',
    '.btn-primary{background:#38BDF8;color:#0B0F1A}',
    '.btn-primary:hover{background:#7DD3FC}',
    '.btn-secondary{background:transparent;color:#E2E8F0;border-color:#334155}',
    '.btn-secondary:hover{background:#1E293B}',
    '.btn:focus-visible{outline:2px solid #38BDF8;outline-offset:2px}',
    '</style>',
    '</head>',
    '<body>',
    '<main class="card" role="main">',
    '<div class="eyebrow">Offline Mode</div>',
    '<h1>Page Unavailable Offline</h1>',
    '<p>This route has not been cached on this device yet. Reconnect to the network and retry, or return to the Launchpad.</p>',
    '<div class="actions">',
    '<button type="button" class="btn btn-primary" onclick="window.location.reload()">Retry</button>',
    '<a class="btn btn-secondary" href="/">Return to Launchpad</a>',
    '</div>',
    '</main>',
    '</body>',
    '</html>'
  ].join('');

  const headers = {
    'Content-Type': 'text/html; charset=utf-8',
    'Cache-Control': 'no-store'
  };

  if (typeof Response === 'function') {
    return new Response(html, {
      status: 503,
      statusText: 'Service Unavailable',
      headers: headers
    });
  }

  return {
    ok: false,
    status: 503,
    statusText: 'Service Unavailable',
    headers: headers,
    body: html,
    text: function () {
      return Promise.resolve(html);
    }
  };
}

function matchNavigationFallback(request, url) {
  return caches.open(STATIC_CACHE).then(function (cache) {
    return cache.match(request, { ignoreSearch: true }).then(function (hit) {
      if (hit) {
        return hit;
      }
      if (url.pathname === '/') {
        return cache.match('/index.html');
      }
      if (url.pathname === '/index.html') {
        return cache.match('/');
      }
      if (url.pathname === '/tma' || url.pathname === '/tma/' || url.pathname === '/tma.html') {
        return cache.match('/tma').then(function (tmaHit) {
          if (tmaHit) {
            return tmaHit;
          }
          return cache.match('/tma.html');
        });
      }
      if (url.pathname.endsWith('/')) {
        return cache.match(url.pathname + 'code.html');
      }
      return cache.match(url.pathname, { ignoreSearch: true });
    });
  });
}

self.addEventListener('fetch', function (event) {
  const request = event.request;
  if (!request || request.method !== 'GET') {
    return;
  }

  let url;
  try {
    url = new URL(request.url);
  } catch (err) {
    if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
      console.warn('[flightdeck-sw] invalid request URL:', err);
    }
    return;
  }

  if (self.location && url.origin !== self.location.origin) {
    return;
  }

  /* Never intercept or cache live API or health endpoints */
  if (
    url.pathname === '/api' ||
    url.pathname.startsWith('/api/') ||
    url.pathname === '/healthz'
  ) {
    return;
  }

  /* Do not serve sw.js or parent-brand PNGs from the app-shell cache */
  if (url.pathname === '/sw.js' || url.pathname.startsWith('/assets/brand/spatialops-')) {
    return;
  }

  /* Network-first for HTML navigations with offline precache fallback */
  if (isHtmlNavigation(request, url)) {
    event.respondWith(
      fetch(request)
        .then(function (networkResponse) {
          if (networkResponse && (networkResponse.ok || networkResponse.status === 200) && (!networkResponse.type || networkResponse.type === 'basic')) {
            const putPromise = cachePutSafe(url.pathname, networkResponse);
            if (typeof event.waitUntil === 'function') {
              event.waitUntil(putPromise);
            }
          }
          return networkResponse;
        })
        .catch(function () {
          return matchNavigationFallback(request, url).then(function (cached) {
            if (cached) {
              return cached;
            }
            return buildOfflineNavigationResponse();
          });
        })
    );
    return;
  }

  /* Network-first for tenant-scoped brand assets with offline cache fallback */
  if (isTenantBrandPath(url.pathname)) {
    event.respondWith(
      fetch(request)
        .then(function (networkResponse) {
          if (networkResponse && (networkResponse.ok || networkResponse.status === 200) && (!networkResponse.type || networkResponse.type === 'basic')) {
            const putPromise = cachePutSafe(url.pathname, networkResponse);
            if (typeof event.waitUntil === 'function') {
              event.waitUntil(putPromise);
            }
          }
          return networkResponse;
        })
        .catch(function (err) {
          return caches.open(STATIC_CACHE).then(function (cache) {
            return cache.match(request).then(function (exact) {
              if (exact) {
                return exact;
              }
              return cache.match(request, { ignoreSearch: true }).then(function (cached) {
                if (cached) {
                  return cached;
                }
                return cache.match(url.pathname).then(function (byPath) {
                  if (byPath) {
                    return byPath;
                  }
                  throw err;
                });
              });
            });
          });
        })
    );
    return;
  }

  /* Cache-first for /assets/ and static icon/manifest/font files, keyed by pathname + search */
  if (isStaticAsset(url)) {
    const assetCacheKey = url.pathname + url.search;
    event.respondWith(
      caches.open(STATIC_CACHE).then(function (cache) {
        return cache.match(assetCacheKey).then(function (exact) {
          if (exact) {
            return exact;
          }
          return fetch(request)
            .then(function (networkResponse) {
              if (networkResponse && (networkResponse.ok || networkResponse.status === 200) && (!networkResponse.type || networkResponse.type === 'basic')) {
                const putPromise = cachePutSafe(assetCacheKey, networkResponse);
                if (typeof event.waitUntil === 'function') {
                  event.waitUntil(putPromise);
                }
              }
              return networkResponse;
            })
            .catch(function (err) {
              return cache.match(request, { ignoreSearch: true }).then(function (fallback) {
                if (fallback) {
                  return fallback;
                }
                return cache.match(url.pathname, { ignoreSearch: true }).then(function (byPath) {
                  if (byPath) {
                    return byPath;
                  }
                  throw err;
                });
              });
            });
        });
      })
    );
  }
});
