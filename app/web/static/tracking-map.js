/* The live map: the shop, the delivery spot and the courier, redrawn every few seconds from a JSON feed.
   The map pictures come from OpenStreetMap, loaded by the visitor's browser. Everything the feed says is put on
   the page as text or as marker titles, never as HTML.
   Without scripts, or if the map library cannot load, the page still shows the order's status in words. */
(function () {
  var el = document.querySelector('.live-map[data-feed]');
  if (!el || !window.L) return;
  var note = document.getElementById('track-note');
  var every = Math.max(5, parseInt(el.dataset.poll || '10', 10)) * 1000;
  var admin = el.dataset.admin === '1';
  var map = L.map(el).setView([-1.9441, 30.0619], 13);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, attribution: '&copy; OpenStreetMap contributors'}).addTo(map);
  var layer = L.layerGroup().addTo(map);
  var moved = false, fitting = false, timer = null;
  map.on('dragstart zoomstart', function () { if (!fitting) moved = true; });  // once they pan or zoom, stop re-centring

  function svg(inner) { return '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">' + inner + '</svg>'; }
  var ICON = {
    shop: svg('<path d="M6 8h12l-1 12H7L6 8z"/><path d="M9 8a3 3 0 0 1 6 0"/>'),
    courier: svg('<circle cx="6" cy="17" r="2.5"/><circle cx="18" cy="17" r="2.5"/><path d="M8.5 17H14l2-7h-3"/><path d="M14 10l-1-3h-2"/>')
  };
  function iconFor(kind, stale, idle) {
    if (kind === 'home') {
      return L.divIcon({className: 'map-marker', iconSize: [32, 40], iconAnchor: [16, 40],
        html: '<svg viewBox="0 0 24 30" aria-hidden="true" focusable="false"><path d="M12 29S2 19.5 2 11a10 10 0 0 1 20 0c0 8.500-10 18-10 18z"/><circle cx="12" cy="11" r="4"/></svg>'});
    }
    return L.divIcon({className: 'pin pin-' + kind + (stale ? ' is-stale' : idle ? ' is-idle' : ''), iconSize: [36, 36], iconAnchor: [18, 18], html: ICON[kind]});
  }
  function ago(seconds) {
    if (seconds < 5) return 'just now';
    if (seconds < 60) return seconds + ' seconds ago';
    var m = Math.round(seconds / 60);
    return m + (m === 1 ? ' minute ago' : ' minutes ago');
  }
  function popup(lines) {  // one short line each, as text
    var d = document.createElement('div');
    lines.forEach(function (t) { var p = document.createElement('div'); p.textContent = t; d.appendChild(p); });
    return d;
  }
  function say(text) { if (note) note.textContent = text; }

  function describe(data) {
    var couriers = data.couriers || [];
    if (admin) {
      if (!couriers.length) return el.dataset.empty;
      var busy = couriers.filter(function (c) { return c.status !== 'available'; }).length;
      var free = couriers.length - busy;
      return couriers.length + (couriers.length === 1 ? ' courier' : ' couriers') + ' on the map: ' + busy + ' on a delivery, ' + free +
             ' waiting for an order. Updated ' + ago(Math.min.apply(null, couriers.map(function (c) { return c.age_s; }))) + '.' +
             (function (n) { return n ? ' ' + n + (n === 1 ? ' has' : ' have') + ' their location paused.' : ''; })(
               couriers.filter(function (c) { return c.stale; }).length);
    }
    if (!couriers.length) return (data.status === 'picked_up' && el.dataset.emptyOnWay) || el.dataset.empty || '';
    var c = couriers[0];
    if (el.dataset.self === '1' && c.stale) return c.label + ': location paused. Keep this page open and your screen on.';
    return c.stale ? c.label + ': location paused. Last heard ' + ago(c.age_s) + '. Their app may be closed or without signal.'
                   : c.label + ' updated ' + ago(c.age_s) + '.';
  }

  function draw(data) {
    layer.clearLayers();
    var points = [];
    (data.pins || []).forEach(function (p) {
      L.marker([p.lat, p.lng], {icon: iconFor(p.kind === 'shop' ? 'shop' : 'home'), title: p.label, alt: p.label, keyboard: false}).addTo(layer);
      points.push([p.lat, p.lng]);
    });
    (data.couriers || []).forEach(function (c) {
      var m = L.marker([c.lat, c.lng], {icon: iconFor('courier', c.stale, c.status === 'available'), title: c.label, alt: c.label, keyboard: false, zIndexOffset: 1000}).addTo(layer);
      if (admin) {
        var doing = {available: 'Online, waiting for an order', ready: 'Going to the restaurant', picked_up: 'On the way to the customer'};
        m.bindPopup(popup([c.label, c.restaurant ? 'From ' + c.restaurant : '', doing[c.status] || '',
                           'Updated ' + ago(c.age_s)].filter(Boolean)));
      }
      points.push([c.lat, c.lng]);
    });
    if (points.length && !moved) {
      fitting = true;
      map.fitBounds(points, {padding: [48, 48], maxZoom: 17, animate: false});
      fitting = false;
    }
  }

  function refresh() {
    if (document.hidden) { schedule(); return; }
    fetch(el.dataset.feed, {credentials: 'same-origin', cache: 'no-store', headers: {'Accept': 'application/json'}})
      .then(function (r) {
        var json = (r.headers.get('content-type') || '').indexOf('json') >= 0;
        return r.ok && json ? r.json() : Promise.reject();
      })
      .then(function (data) {
        if (el.dataset.status && data.status && data.status !== el.dataset.status) { window.location.reload(); return; }
        draw(data);
        say(describe(data));
      })
      .catch(function () { say('We could not refresh the map. Trying again.'); })
      .then(schedule);
  }
  function schedule() { window.clearTimeout(timer); timer = window.setTimeout(refresh, every); }
  document.addEventListener('visibilitychange', function () { if (!document.hidden) { window.clearTimeout(timer); refresh(); } });
  refresh();
})();
