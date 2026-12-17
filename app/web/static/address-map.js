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
      marker = L.marker([lat, lng], {draggable: true, icon: pin, keyboard: false, alt: 'Delivery spot'}).addTo(map);
      marker.on('dragend', function () { var p = marker.getLatLng(); place(p.lat, p.lng, false); });
    } else { marker.setLatLng([lat, lng]); }
    if (pan) map.setView([lat, lng], Math.max(map.getZoom(), 17));
    status.textContent = 'Pin placed. Drag it or tap the map to fine-tune.';
  }
  if (el.dataset.known === '1') place(parseFloat(el.dataset.lat), parseFloat(el.dataset.lng), false);
  else status.textContent = 'Tap the map, search, or use your location to place the pin.';
  map.on('click', function (e) { place(e.latlng.lat, e.latlng.lng, false); });

  document.getElementById('use-my-location').addEventListener('click', function () {
    if (!navigator.geolocation) { status.textContent = 'Your browser cannot share its location. Search or tap the map instead.'; return; }
    status.textContent = 'Finding you...';
    navigator.geolocation.getCurrentPosition(function (p) { place(p.coords.latitude, p.coords.longitude, true); },
      function () { status.textContent = 'We could not get your location. Search or tap the map instead.'; },
      {enableHighAccuracy: true, timeout: 10000});
  });

  var box = document.getElementById('place-search'), list = document.getElementById('place-results');
  function search() {
    var q = box.value.trim();
    list.textContent = '';
    if (q.length < 3) { status.textContent = 'Type at least 3 letters to search.'; return; }
    status.textContent = 'Searching...';
    fetch('https://nominatim.openstreetmap.org/search?format=jsonv2&limit=5&countrycodes=rw&q=' + encodeURIComponent(q),
          {headers: {'Accept': 'application/json'}})
      .then(function (r) { return r.ok ? r.json() : Promise.reject(); })
      .then(function (found) {
        if (!found.length) { status.textContent = 'Nothing found. Try another spelling, or tap the map.'; return; }
        status.textContent = 'Choose a result:';
        found.forEach(function (item) {
          var li = document.createElement('li'), b = document.createElement('button');
          b.type = 'button'; b.className = 'btn btn-secondary'; b.textContent = item.display_name;
          b.addEventListener('click', function () { list.textContent = ''; place(parseFloat(item.lat), parseFloat(item.lon), true); });
          li.appendChild(b); list.appendChild(li);
        });
      })
      .catch(function () { status.textContent = 'Search is not available right now. Tap the map to place the pin instead.'; });
  }
  document.getElementById('place-go').addEventListener('click', search);
  box.addEventListener('keydown', function (e) { if (e.key === 'Enter') { e.preventDefault(); search(); } });
})();
