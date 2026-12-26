/* SpatialOps, LLC FlightDeck — Static & App-Shell Service Worker
 * Precaches static shell HTML pages, local CSS/JS, icons, and .woff2 fonts in
 * a versioned Cache Storage bucket while strictly excluding /api/ responses
 * and /sw.js so tenant API data never leaks across browser sessions.
 */
'use strict';

const CACHE_VERSION = 'v1';
const STATIC_CACHE = 'flightdeck-static-' + CACHE_VERSION;
const LEGACY_CACHE_PREFIXES = ['flightdeck-static-', 'flightdeck-app-shell-'];

const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/stage_00_intake_router_canonical_json/code.html',
  '/stage_01_build_solution_planner_01b/code.html',
  '/stage_02_build_doc_executor_02b/code.html',
  '/stage_02c_pre_compile_qa_colab_status/code.html',
  '/stage_03_rev_invoicer_mode_1_mode_2/code.html',
  '/stage_04_drive_catalog_architect/code.html',
  '/stage_05_self_improvement_architect/code.html',
  '/brand.css',
  '/site.webmanifest',
  '/favicon.svg',
  '/favicon.ico',
  '/apple-touch-icon.png',
  '/icon-192.png',
  '/icon-512.png',
  '/assets/flightdeck-core.js',
  '/assets/flightdeck-shell.js',
  '/assets/flightdeck-stages.js',
  '/assets/flightdeck-stage02.js',
  '/assets/flightdeck-actions.js',
  '/assets/flightdeck-polish.css',
  '/assets/vendor/tailwind.min.css',
  '/assets/brand/spatialops-compass-icon.png',
  '/assets/fonts/fonts.css',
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

function isApiPath(pathname) {
  return pathname === '/api' || pathname.startsWith('/api/');
}

function isNavigationOrHtml(request, url) {
  return (
    request.mode === 'navigate' ||
    url.pathname === '/' ||
    url.pathname.endsWith('.html')
  );
}

function isStaticAssetPath(pathname) {
  return (
    pathname.startsWith('/assets/') ||
    pathname.endsWith('.woff2') ||
    pathname.endsWith('.css') ||
    pathname.endsWith('.js') ||
    pathname.endsWith('.svg') ||
    pathname.endsWith('.png') ||
    pathname.endsWith('.ico') ||
    pathname.endsWith('.webmanifest')
  );
}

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
            .map(function (key) { return caches.delete(key); })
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

function networkFirstNavigation(request, url) {
  return fetch(request)
    .then(function (response) {
      if (response && response.ok && (!response.type || response.type === 'basic')) {
        const clone = response.clone();
        caches.open(STATIC_CACHE)
          .then(function (cache) { return cache.put(url.pathname, clone); })
          .catch(function (err) {
            if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
              console.warn('[flightdeck-sw] navigation cache.put failed:', err);
            }
          });
      }
      return response;
    })
    .catch(function () {
      return caches.open(STATIC_CACHE).then(function (cache) {
        return cache.match(request, { ignoreSearch: true }).then(function (cached) {
          if (cached) return cached;
          if (url.pathname === '/') {
            return cache.match('/index.html');
          }
          return cache.match(url.pathname, { ignoreSearch: true }).then(function (byPath) {
            if (byPath) return byPath;
            return cache.match('/index.html');
          });
        });
      });
    });
}

function cacheFirstAsset(request) {
  return caches.open(STATIC_CACHE).then(function (cache) {
    return cache.match(request).then(function (exact) {
      if (exact) return exact;
      return cache.match(request, { ignoreSearch: true }).then(function (loose) {
        if (loose) return loose;
        return fetch(request).then(function (response) {
          if (response && response.ok && (!response.type || response.type === 'basic')) {
            const putRes = cache.put(request, response.clone());
            if (putRes && typeof putRes.catch === 'function') {
              putRes.catch(function (err) {
                if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
                  console.warn('[flightdeck-sw] cache.put failed:', err);
                }
              });
            }
          }
          return response;
        });
      });
    });
  });
}

self.addEventListener('fetch', function (event) {
  const req = event.request;
  if (!req || req.method !== 'GET') {
    return;
  }

  let url;
  try {
    url = new URL(req.url);
  } catch (err) {
    if (typeof console !== 'undefined' && console && typeof console.warn === 'function') {
      console.warn('[flightdeck-sw] invalid request URL:', err);
    }
    return;
  }

  // Only handle same-origin requests; never cache /api/ or /sw.js.
  if (self.location && url.origin !== self.location.origin) {
    return;
  }
  if (isApiPath(url.pathname) || url.pathname === '/sw.js') {
    return;
  }

  if (isNavigationOrHtml(req, url)) {
    event.respondWith(networkFirstNavigation(req, url));
    return;
  }

  if (isStaticAssetPath(url.pathname)) {
    event.respondWith(cacheFirstAsset(req));
  }
});
