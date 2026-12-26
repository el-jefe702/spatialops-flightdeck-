/* SpatialOps, LLC FlightDeck — App-Shell Service Worker */
'use strict';

const CACHE_VERSION = 'v1';
const CACHE_PREFIX = 'flightdeck-shell-';
const CACHE_NAME = CACHE_PREFIX + CACHE_VERSION;

const PRECACHE_URLS = [
  /* 9 HTML app-shell routes */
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

  /* 5 shared FlightDeck JS modules */
  '/assets/flightdeck-core.js',
  '/assets/flightdeck-shell.js',
  '/assets/flightdeck-stages.js',
  '/assets/flightdeck-stage02.js',
  '/assets/flightdeck-actions.js',

  /* Local stylesheets */
  '/assets/vendor/tailwind.min.css',
  '/assets/fonts/fonts.css',
  '/assets/flightdeck-polish.css',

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

const ROOT_STATIC_PATHS = new Set([
  '/site.webmanifest',
  '/favicon.ico',
  '/favicon.svg',
  '/apple-touch-icon.png',
  '/icon-192.png',
  '/icon-512.png'
]);

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(function (cache) {
        return cache.addAll(PRECACHE_URLS);
      })
      .then(function () {
        return self.skipWaiting();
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
              return key !== CACHE_NAME;
            })
            .map(function (key) {
              return caches.delete(key);
            })
        );
      })
      .then(function () {
        return self.clients.claim();
      })
  );
});

function isHtmlNavigation(request, url) {
  if (request.mode === 'navigate') {
    return true;
  }
  const accept = request.headers.get('accept') || '';
  if (accept.indexOf('text/html') !== -1) {
    return true;
  }
  return url.pathname === '/' || url.pathname.endsWith('.html');
}

function isStaticAsset(url) {
  return url.pathname.startsWith('/assets/') || ROOT_STATIC_PATHS.has(url.pathname);
}

function cachePutSafe(cacheKey, response) {
  if (!response || response.status !== 200 || response.type !== 'basic') {
    return Promise.resolve();
  }
  const clone = response.clone();
  return caches.open(CACHE_NAME).then(function (cache) {
    return cache.put(cacheKey, clone);
  });
}

function matchNavigationFallback(request, url) {
  return caches.open(CACHE_NAME).then(function (cache) {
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
      if (url.pathname.endsWith('/')) {
        return cache.match(url.pathname + 'code.html');
      }
      return cache.match(url.pathname);
    });
  });
}

self.addEventListener('fetch', function (event) {
  const request = event.request;
  if (request.method !== 'GET') {
    return;
  }

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) {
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
          if (networkResponse && networkResponse.status === 200 && networkResponse.type === 'basic') {
            event.waitUntil(cachePutSafe(url.pathname, networkResponse));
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

  /* Cache-first for /assets/ and root icon/manifest files */
  if (isStaticAsset(url)) {
    event.respondWith(
      caches.open(CACHE_NAME).then(function (cache) {
        return cache.match(request, { ignoreSearch: true }).then(function (cached) {
          if (cached) {
            return cached;
          }
          return fetch(request).then(function (networkResponse) {
            if (networkResponse && networkResponse.status === 200 && networkResponse.type === 'basic') {
              event.waitUntil(cachePutSafe(url.pathname, networkResponse));
            }
            return networkResponse;
          });
        });
      })
    );
  }
});
