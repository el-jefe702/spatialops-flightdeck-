/* SpatialOps, LLC FlightDeck — Static & App-Shell Service Worker
 * Precaches all app-shell HTML routes, shared JS modules, local CSS, icons,
 * and .woff2 fonts in a versioned Cache Storage bucket while strictly excluding
 * /api/, /healthz, and /sw.js so tenant API data never leaks across sessions.
 */
'use strict';

const CACHE_VERSION = 'v2';
const CACHE_PREFIX = 'flightdeck-static-';
const CACHE_NAME = CACHE_PREFIX + CACHE_VERSION;
const STATIC_CACHE = CACHE_NAME;
const LEGACY_CACHE_PREFIXES = ['flightdeck-static-', 'flightdeck-app-shell-', 'flightdeck-shell-'];

const PRECACHE_URLS = [
  /* App-shell HTML routes */
  '/',
  '/index.html',
  '/pipeline.html',
  '/tma.html',
  '/branding.html',
  '/stage_00_intake_router_canonical_json/code.html',
  '/stage_01_build_solution_planner_01b/code.html',
  '/stage_02_build_doc_executor_02b/code.html',
  '/stage_02c_pre_compile_qa_colab_status/code.html',
  '/stage_03_rev_invoicer_mode_1_mode_2/code.html',
  '/stage_04_drive_catalog_architect/code.html',
  '/stage_05_self_improvement_architect/code.html',

  /* Shared FlightDeck JS modules & Telegram Mini App SDK */
  '/assets/flightdeck-core.js',
  '/assets/flightdeck-lightbox.js',
  '/assets/flightdeck-shell.js',
  '/assets/flightdeck-stages.js',
  '/assets/flightdeck-upload.js',
  '/assets/flightdeck-stage02.js',
  '/assets/flightdeck-actions.js',
  '/assets/flightdeck-branding.js',
  '/assets/flightdeck-branding-ui.js',
  '/assets/flightdeck-templates.js',
  '/assets/flightdeck-tma.js',
  '/assets/flightdeck-tma-app.js',
  '/assets/vendor/telegram-web-app.js',

  /* Local stylesheets */
  '/brand.css',
  '/assets/vendor/tailwind.min.css',
  '/assets/fonts/fonts.css',
  '/assets/flightdeck-polish.css',
  '/assets/flightdeck-branding.css',
  '/assets/flightdeck-tma.css',

  /* PWA manifest, root icons, and shell brand marks */
  '/site.webmanifest',
  '/favicon.ico',
  '/favicon.svg',
  '/apple-touch-icon.png',
  '/icon-192.png',
  '/icon-512.png',
  '/assets/brand/spatialops-compass-icon.png',
  '/assets/brand/spatialops-flightdeck-wordmark.png',

  /* All 17 local WOFF2 font files */
  '/assets/fonts/font_27e1b5c320.woff2',
  '/assets/fonts/font_380b68c18e.woff2',
  '/assets/fonts/font_480c062501.woff2',
  '/assets/fonts/font_50e14607bd.woff2',
  '/assets/fonts/font_71cf68074b.woff2',
  '/assets/fonts/font_8143a9d7a4.woff2',
  '/assets/fonts/font_9812cb67c8.woff2',
  '/assets/fonts/font_a2127b8ca1.woff2',
  '/assets/fonts/font_a48c28024c.woff2',
  '/assets/fonts/font_ab7c1a7e97.woff2',
  '/assets/fonts/font_b1b0412a2f.woff2',
  '/assets/fonts/font_ba16536d41.woff2',
  '/assets/fonts/font_e3f2b0fb10.woff2',
  '/assets/fonts/font_f03262eb4b.woff2',
  '/assets/fonts/font_fd19e771c0.woff2',
  '/assets/fonts/font_fe142708d5.woff2',
  '/assets/fonts/font_feeb948855.woff2'
];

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

function precacheIndividually(cache) {
  return Promise.all(
    PRECACHE_URLS.map(function (url) {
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
          return cache.addAll(PRECACHE_URLS).catch(function (err) {
            if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
              console.warn('[flightdeck-sw] cache.addAll fallback to per-URL precache:', err);
            }
            return precacheIndividually(cache);
          });
        }
        return precacheIndividually(cache);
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

function isStaticAsset(url) {
  const pathname = url.pathname;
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
        return cache.match('/tma.html');
      }
      if (url.pathname.endsWith('/')) {
        return cache.match(url.pathname + 'code.html');
      }
      return cache.match(url.pathname, { ignoreSearch: true }).then(function (byPath) {
        if (byPath) {
          return byPath;
        }
        return cache.match('/index.html');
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
  if (TENANT_BRAND_PATHS.has(url.pathname)) {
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
