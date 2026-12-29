/* SpatialOps, LLC FlightDeck — Static & App-Shell Service Worker
 * Precaches the core app-shell root HTML, shared core JS/CSS, manifest/icons,
 * and preloaded icon font in a versioned Cache Storage bucket, while caching
 * secondary routes, modules, icons, and fonts on demand at runtime and strictly
 * excluding /api/, /healthz, and /sw.js so tenant API data never leaks across sessions.
 */
'use strict';

const CACHE_VERSION = 'v4';
const CACHE_PREFIX = 'flightdeck-static-';
const CACHE_NAME = CACHE_PREFIX + CACHE_VERSION;
const STATIC_CACHE = CACHE_NAME;
const LEGACY_CACHE_PREFIXES = ['flightdeck-static-', 'flightdeck-app-shell-', 'flightdeck-shell-'];

const PRECACHE_URLS = [
  /* Core app-shell root HTML */
  '/',

  /* Core FlightDeck JS modules */
  '/assets/flightdeck-core.js',
  '/assets/flightdeck-shell.js',

  /* Core stylesheets */
  '/brand.css',
  '/assets/vendor/tailwind.min.css',
  '/assets/fonts/fonts.css',
  '/assets/flightdeck-polish.css',

  /* PWA manifest and core icons */
  '/site.webmanifest',
  '/favicon.ico',
  '/favicon.svg',
  '/icon-192.png',

  /* Preloaded Material Symbols icon font */
  '/assets/fonts/font_fd19e771c0.woff2'
];

const TMA_PRECACHE_URLS = [
  /* Telegram Mini App shell, assets, and vendored SDK */
  '/tma.html',
  '/assets/flightdeck-tma.js',
  '/assets/flightdeck-tma.css',
  '/assets/flightdeck-tma-app.js',
  '/assets/flightdeck-branding.js',
  '/assets/vendor/telegram-web-app.js'
];

const ALL_PRECACHE_URLS = PRECACHE_URLS.concat(TMA_PRECACHE_URLS);

const TENANT_BRAND_PATHS = new Set([
  '/brand.css',
  '/site.webmanifest',
  '/favicon.svg'
]);

const ROOT_STATIC_PATHS = new Set([
  '/favicon.ico',
  '/apple-touch-icon.png',
  '/icon-192.png',
  '/icon-512.png'
]);

function precacheIndividually(cache, urls) {
  return Promise.all(
    (urls || ALL_PRECACHE_URLS).map(function (url) {
      return fetch(new Request(url, { cache: 'reload' }))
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
        if (typeof cache.addAll === 'function') {
          return cache.addAll(ALL_PRECACHE_URLS).catch(function (err) {
            if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
              console.warn('[flightdeck-sw] cache.addAll fallback to per-URL precache:', err);
            }
            return precacheIndividually(cache, ALL_PRECACHE_URLS);
          });
        }
        return precacheIndividually(cache, ALL_PRECACHE_URLS);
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
  if (pathname === '/brand' || pathname.startsWith('/brand/')) {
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
      if (url.pathname === '/tma' || url.pathname === '/tma/') {
        return cache.match('/tma.html').then(function (tmaHit) {
          return tmaHit || cache.match('/');
        });
      }
      if (url.pathname.endsWith('/')) {
        return cache.match(url.pathname + 'code.html').then(function (stageHit) {
          return stageHit || cache.match('/');
        });
      }
      return cache.match(url.pathname, { ignoreSearch: true }).then(function (byPath) {
        if (byPath) {
          return byPath;
        }
        return cache.match('/');
      });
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

  /* Do not serve sw.js itself from the app-shell cache */
  if (url.pathname === '/sw.js') {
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
        .catch(function (err) {
          return matchNavigationFallback(request, url).then(function (cached) {
            if (cached) {
              return cached;
            }
            throw err;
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

  /* Cache-first for /assets/ and static icon/manifest/font files */
  if (isStaticAsset(url)) {
    event.respondWith(
      caches.open(STATIC_CACHE).then(function (cache) {
        return cache.match(request).then(function (exact) {
          if (exact) {
            return exact;
          }
          return cache.match(request, { ignoreSearch: true }).then(function (cached) {
            if (cached) {
              return cached;
            }
            return fetch(request).then(function (networkResponse) {
              if (networkResponse && (networkResponse.ok || networkResponse.status === 200) && (!networkResponse.type || networkResponse.type === 'basic')) {
                const putPromise = cachePutSafe(url.pathname, networkResponse);
                if (typeof event.waitUntil === 'function') {
                  event.waitUntil(putPromise);
                }
              }
              return networkResponse;
            });
          });
        });
      })
    );
  }
});
