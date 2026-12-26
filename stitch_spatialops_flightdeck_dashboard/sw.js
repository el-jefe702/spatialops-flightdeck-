/* SpatialOps, LLC FlightDeck — App-Shell Service Worker */
'use strict';

const CACHE_PREFIX = 'flightdeck-app-shell-';
const CACHE_VERSION = 'v1';
const CACHE_NAME = CACHE_PREFIX + CACHE_VERSION;

const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/spatialops_flight_deck/code.html',
  '/stage_00_intake_router_canonical_json/code.html',
  '/stage_01_build_solution_planner_01b/code.html',
  '/stage_02_build_doc_executor_02b/code.html',
  '/stage_02c_pre_compile_qa_colab_status/code.html',
  '/stage_03_rev_invoicer_mode_1_mode_2/code.html',
  '/stage_04_drive_catalog_architect/code.html',
  '/stage_05_self_improvement_architect/code.html',
  '/assets/vendor/tailwind.min.css',
  '/assets/flightdeck-polish.css',
  '/assets/fonts/fonts.css',
  '/assets/flightdeck-core.js',
  '/assets/flightdeck-shell.js',
  '/assets/flightdeck-stage02.js',
  '/assets/flightdeck-stages.js',
  '/assets/flightdeck-actions.js',
  '/assets/brand/spatialops-compass-icon.png',
  '/site.webmanifest',
  '/favicon.svg',
  '/favicon.ico',
  '/apple-touch-icon.png',
  '/icon-192.png',
  '/icon-512.png'
];

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(CACHE_NAME).then(function (cache) {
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
    }).then(function () {
      return self.skipWaiting();
    })
  );
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(
        keys
          .filter(function (key) {
            return key !== CACHE_NAME && key.indexOf(CACHE_PREFIX) === 0;
          })
          .map(function (key) {
            return caches.delete(key);
          })
      );
    }).then(function () {
      return self.clients.claim();
    })
  );
});

function isNavigationOrHtml(request, url) {
  return (
    request.mode === 'navigate' ||
    url.pathname === '/' ||
    url.pathname.endsWith('.html')
  );
}

function isStaticAsset(url) {
  if (url.pathname.indexOf('/assets/') === 0) return true;
  return (
    url.pathname === '/site.webmanifest' ||
    url.pathname === '/favicon.svg' ||
    url.pathname === '/favicon.ico' ||
    url.pathname === '/apple-touch-icon.png' ||
    url.pathname === '/icon-192.png' ||
    url.pathname === '/icon-512.png'
  );
}

function networkFirstNavigation(request, url) {
  return fetch(request)
    .then(function (response) {
      if (response && response.ok) {
        const clone = response.clone();
        caches.open(CACHE_NAME).then(function (cache) {
          cache.put(url.pathname, clone);
        });
      }
      return response;
    })
    .catch(function () {
      return caches.open(CACHE_NAME).then(function (cache) {
        return cache.match(request, { ignoreSearch: true }).then(function (cached) {
          if (cached) return cached;
          if (url.pathname === '/') {
            return cache.match('/index.html');
          }
          return cache.match(url.pathname, { ignoreSearch: true }).then(function (byPath) {
            if (byPath) return byPath;
            return cache.match('/spatialops_flight_deck/code.html');
          });
        });
      });
    });
}

function cacheFirstAsset(request) {
  return caches.open(CACHE_NAME).then(function (cache) {
    return cache.match(request).then(function (exact) {
      if (exact) return exact;
      return cache.match(request, { ignoreSearch: true }).then(function (loose) {
        if (loose) return loose;
        return fetch(request).then(function (response) {
          if (response && response.ok) {
            cache.put(request, response.clone());
          }
          return response;
        });
      });
    });
  });
}

self.addEventListener('fetch', function (event) {
  const request = event.request;
  if (!request || request.method !== 'GET') return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // Never cache /api/ responses or the Service Worker script itself
  if (url.pathname.indexOf('/api/') === 0 || url.pathname === '/sw.js') {
    return;
  }

  if (isNavigationOrHtml(request, url)) {
    event.respondWith(networkFirstNavigation(request, url));
    return;
  }

  if (isStaticAsset(url)) {
    event.respondWith(cacheFirstAsset(request));
  }
});
