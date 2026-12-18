/* Loaded on every page. Scripts live in files, never inline: the Content-Security-Policy allows only these. */
/* A pressed button shows it is working and ignores a second tap until the next page arrives. */
(function () {
  document.addEventListener('submit', function (e) {
    var b = e.submitter || e.target.querySelector('button');
    if (e.defaultPrevented || !b || b.disabled) return;
    setTimeout(function () { b.setAttribute('aria-busy', 'true'); b.disabled = true; }, 0);
  });
  addEventListener('pageshow', function (e) {
    if (!e.persisted) return;
    document.querySelectorAll('button[aria-busy]').forEach(function (b) { b.removeAttribute('aria-busy'); b.disabled = false; });
  });
})();
