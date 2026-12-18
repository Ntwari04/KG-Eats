/* A link to a closed <details> (such as "Add a dish") opens it, and so does arriving with its #id in the address. */
(function () {
  function openTarget(hash) {
    var t = hash && document.getElementById(decodeURIComponent(hash.slice(1)));
    if (t && t.tagName === 'DETAILS') { t.open = true; var f = t.querySelector('input:not([type=hidden]), select, textarea'); if (f) f.focus({ preventScroll: true }); }
  }
  document.addEventListener('click', function (e) {
    var a = e.target.closest && e.target.closest('a[href^="#"]');
    if (a) openTarget(a.getAttribute('href'));
  });
  openTarget(location.hash);
  var refused = document.querySelector('details[open] [role=alert]');  /* a refused form: show its message */
  if (refused) refused.scrollIntoView({ block: 'center' });
})();
