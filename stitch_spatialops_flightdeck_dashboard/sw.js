/* SpatialOps, LLC FlightDeck — Static Shell Service Worker
 * Precaches static shell assets, local CSS, and .woff2 fonts in a versioned
 * Cache Storage bucket while strictly excluding /api/ responses so tenant
 * API data never leaks across browser sessions.
 */
'use strict';

const CACHE_VERSION = 'v1';
const STATIC_CACHE = 'flightdeck-static-' + CACHE_VERSION;

const PRECACHE_URLS = [
  '/',
  '/index.html',
  '/site.webmanifest',
  '/favicon.svg',
  '/spatialops_flight_deck/code.html',
  '/assets/flightdeck-core.js',
  '/assets/flightdeck-shell.js',
  '/assets/flightdeck-stages.js',
  '/assets/flightdeck-stage02.js',
  '/assets/flightdeck-actions.js',
  '/assets/flightdeck-polish.css',
  '/assets/vendor/tailwind.min.css',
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

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(STATIC_CACHE)
      .then(function (cache) {
        return cache.addAll(PRECACHE_URLS);
      })
      .then(function () {
        if (typeof self.skipWaiting === 'function') {
          return self.skipWaiting();
        }
        return undefined;
      })
      .catch(function (err) {
        console.warn('[flightdeck-sw] precache failed:', err);
      })
  );
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys()
      .then(function (keys) {
        return Promise.all(
          keys
            .filter(function (key) { return key !== STATIC_CACHE; })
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
        console.warn('[flightdeck-sw] activate cleanup failed:', err);
      })
  );
});

self.addEventListener('fetch', function (event) {
  const req = event.request;
  if (!req || req.method !== 'GET') {
    return;
  }

  let url;
  try {
    url = new URL(req.url);
  } catch (err) {
    console.warn('[flightdeck-sw] invalid request URL:', err);
    return;
  }

  // Only handle same-origin requests; never cache /api/ responses so tenant data cannot leak.
  if (self.location && url.origin !== self.location.origin) {
    return;
  }
  if (isApiPath(url.pathname)) {
    return;
  }

  if (isStaticAssetPath(url.pathname)) {
    event.respondWith(
      caches.open(STATIC_CACHE).then(function (cache) {
        return cache.match(req, { ignoreSearch: true }).then(function (cached) {
          if (cached) {
            return cached;
          }
          return fetch(req).then(function (networkRes) {
            if (networkRes && networkRes.ok && networkRes.type === 'basic') {
              cache.put(req, networkRes.clone()).catch(function (err) {
                console.warn('[flightdeck-sw] cache.put failed:', err);
              });
            }
            return networkRes;
          });
        });
      })
    );
    return;
  }

  // HTML / shell navigations: network-first with static cache fallback.
  event.respondWith(
    fetch(req)
      .then(function (networkRes) {
        if (networkRes && networkRes.ok && networkRes.type === 'basic') {
          const clone = networkRes.clone();
          caches.open(STATIC_CACHE)
            .then(function (cache) { return cache.put(req, clone); })
            .catch(function (err) {
              console.warn('[flightdeck-sw] navigation cache.put failed:', err);
            });
        }
        return networkRes;
      })
      .catch(function () {
        return caches.open(STATIC_CACHE).then(function (cache) {
          return cache.match(req, { ignoreSearch: true }).then(function (cached) {
            return cached || cache.match('/index.html');
          });
        });
      })
  );
});
