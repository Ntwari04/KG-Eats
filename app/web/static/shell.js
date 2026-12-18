/* The dashboard sidebar: open or collapsed to an icon rail, remembered on this device.
   Runs as soon as the sidebar is parsed, so a collapsed menu never flashes open. Only a layout preference is stored. */
(function () {
  var shell = document.getElementById('shell');
  var button = shell && shell.querySelector('[data-side-toggle]');
  if (!button) return;
  var KEY = 'ke-sidebar';
  function read() { try { return localStorage.getItem(KEY) === 'collapsed'; } catch (e) { return false; } }
  function apply(collapsed) {
    shell.classList.toggle('is-collapsed', collapsed);
    button.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    button.setAttribute('aria-label', collapsed ? 'Expand the menu' : 'Collapse the menu');
  }
  apply(read());
  button.hidden = false;
  button.addEventListener('click', function () {
    var collapsed = !shell.classList.contains('is-collapsed');
    apply(collapsed);
    try { localStorage.setItem(KEY, collapsed ? 'collapsed' : 'open'); } catch (e) { /* private mode: not remembered */ }
  });
})();
