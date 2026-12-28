/* Loaded on the two installable sites, courier and restaurant. Registers the service worker, which shows phone notifications. */
(function () {
  if (!('serviceWorker' in navigator)) return;
  navigator.serviceWorker.register('/app/sw.js', { scope: '/app/' }).catch(function () {});
})();
