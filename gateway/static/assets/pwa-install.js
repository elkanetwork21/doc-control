(function () {
  'use strict';

  // Register service worker (scope root via base href)
  if ('serviceWorker' in navigator) {
    window.addEventListener('load', function () {
      navigator.serviceWorker.register('./sw.js').catch(function () {});
    });
  }

  let deferred = null;
  window.addEventListener('beforeinstallprompt', function (e) {
    e.preventDefault();
    deferred = e;
    document.querySelectorAll('[data-pwa-install]').forEach(function (b) {
      b.classList.remove('hide');
    });
  });
  window.addEventListener('appinstalled', function () {
    deferred = null;
    document.querySelectorAll('[data-pwa-install]').forEach(function (b) {
      b.classList.add('hide');
    });
  });
  document.addEventListener('click', function (e) {
    const btn = e.target.closest('[data-pwa-install]');
    if (!btn || !deferred) return;
    deferred.prompt();
    deferred.userChoice.finally(function () { deferred = null; });
  });

  if (window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone) {
    document.addEventListener('DOMContentLoaded', function () {
      document.querySelectorAll('[data-pwa-install]').forEach(function (b) {
        b.classList.add('hide');
      });
    });
  }
})();
