/* The map: OpenStreetMap pictures for Normal; Esri pictures for Satellite and Hybrid (Satellite plus place names).
   Place search asks OpenStreetMap's Nominatim, only when the person presses Search, and only inside Rwanda.
   Without scripts, or if the map library cannot load, the area list above still works. */
(function () {
  var el = document.getElementById('map');
  var form = el && el.closest('form');
  if (!el || !form || !window.L) return;
  var status = document.getElementById('map-status');
  var latField = form.elements.lat, lngField = form.elements.lng;
  var map = L.map(el).setView([parseFloat(el.dataset.lat), parseFloat(el.dataset.lng)], 16);
  var normal = L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, attribution: '&copy; OpenStreetMap contributors'});
  var imagery = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}', {maxZoom: 19, attribution: 'Imagery &copy; Esri'});
  var names = L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/Reference/World_Boundaries_and_Places/MapServer/tile/{z}/{y}/{x}', {maxZoom: 19, attribution: 'Labels &copy; Esri'});
  var kinds = {normal: [normal], satellite: [imagery], hybrid: [imagery, names]};
  var current = [];
  function show(kind) {
    current.forEach(function (layer) { map.removeLayer(layer); });
    current = kinds[kind];
    current.forEach(function (layer) { layer.addTo(map); });
    document.querySelectorAll('[data-layer]').forEach(function (b) { b.setAttribute('aria-pressed', b.dataset.layer === kind ? 'true' : 'false'); });
  }
  show('normal');
  document.querySelectorAll('[data-layer]').forEach(function (b) { b.addEventListener('click', function () { show(b.dataset.layer); }); });

  var pin = L.divIcon({className: 'map-marker', iconSize: [32, 40], iconAnchor: [16, 40],
    html: '<svg viewBox="0 0 24 30" aria-hidden="true" focusable="false"><path d="M12 29S2 19.5 2 11a10 10 0 0 1 20 0c0 8.500-10 18-10 18z"/><circle cx="12" cy="11" r="4"/></svg>'});
  var marker = null;
  function place(lat, lng, pan) {
    latField.value = lat.toFixed(6);
    lngField.value = lng.toFixed(6);
    if (!marker) {
      marker = L.marker([lat, lng], {draggable: true, icon: pin, keyboard: false, alt: document.getElementById('map').dataset.marker}).addTo(map);
      marker.on('dragend', function () { var p = marker.getLatLng(); place(p.lat, p.lng, false); });
    } else { marker.setLatLng([lat, lng]); }
    if (pan) map.setView([lat, lng], Math.max(map.getZoom(), 17));
    status.textContent = status.dataset.placed;
  }
  if (el.dataset.known === '1') place(parseFloat(el.dataset.lat), parseFloat(el.dataset.lng), false);
  else status.textContent = status.dataset.start;
  map.on('click', function (e) { place(e.latlng.lat, e.latlng.lng, false); });
  // choosing an area moves the pin there, so what is saved is what the list shows
  var area = document.querySelector('select[name="area"]');
  area.addEventListener('change', function () {
    var choice = area.options[area.selectedIndex];
    if (choice.dataset.lat) place(parseFloat(choice.dataset.lat), parseFloat(choice.dataset.lng), true);
  });

  document.getElementById('use-my-location').addEventListener('click', function () {
    if (window.isSecureContext === false) { status.textContent = status.dataset.insecure; return; }
    if (!navigator.geolocation) { status.textContent = status.dataset.nogeo; return; }
    status.textContent = status.dataset.finding;
    navigator.geolocation.getCurrentPosition(function (p) { place(p.coords.latitude, p.coords.longitude, true); },
      function () { status.textContent = status.dataset.denied; },
      {enableHighAccuracy: true, timeout: 10000});
  });

  var box = document.getElementById('place-search'), list = document.getElementById('place-results');
  function search() {
    var q = box.value.trim();
    list.textContent = '';
    if (q.length < 3) { status.textContent = status.dataset.short; return; }
    status.textContent = status.dataset.searching;
    fetch('https://nominatim.openstreetmap.org/search?format=jsonv2&limit=5&countrycodes=rw&q=' + encodeURIComponent(q),
          {headers: {'Accept': 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : Promise.reject(); })
      .then(function (found) {
        if (!found.length) { status.textContent = status.dataset.nothing; return; }
        status.textContent = status.dataset.choose;
        found.forEach(function (item) {
          var li = document.createElement('li'), b = document.createElement('button');
          b.type = 'button'; b.className = 'btn btn-secondary'; b.textContent = item.display_name;
          b.addEventListener('click', function () { list.textContent = ''; place(parseFloat(item.lat), parseFloat(item.lon), true); });
          li.appendChild(b); list.appendChild(li);
        });
      })
      .catch(function () { status.textContent = status.dataset.down; });
  }
  document.getElementById('place-go').addEventListener('click', search);
  box.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); search(); } });
})();
