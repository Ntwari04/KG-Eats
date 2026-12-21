/* Sends the courier's position to the server while the offers page (online) or a delivery page is open, so the
   admins can see who is free and the restaurant and customer can follow a delivery. It starts by itself only if
   the browser has already been allowed to share the location; otherwise the courier taps "Share my location"
   and the browser asks.
   A phone sends its location only while this page is open and the screen is on: a browser cannot do more. So while
   it shares, it asks the phone to keep the screen on, and when the courier comes back to the app it sends a fresh
   position at once; in between, the maps call the courier "location paused". */
(function () {
  var box = document.getElementById('share-location');
  if (!box) return;
  var button = box.querySelector('button');
  var status = box.querySelector('[data-share-status]');
  function say(text) { if (status) status.textContent = text; }
  if (!navigator.geolocation) { say('This browser cannot share a location. Use Chrome or another current browser.'); return; }

  var MIN_GAP = 8000, KEEP_ALIVE = 15000;
  var sentAt = 0, last = null, watching = false, stopped = false;

  function send(c) {
    sentAt = Date.now();
    var body = new URLSearchParams({lat: c.latitude.toFixed(6), lng: c.longitude.toFixed(6)});
    if (isFinite(c.accuracy)) body.set('accuracy', String(Math.max(0, Math.round(c.accuracy))));
    fetch(box.dataset.post, {method: 'POST', body: body, credentials: 'same-origin', headers: {'Accept': 'application/json'}})
      .then(function (r) {
        if (r.ok) { say('Sharing your location. Last sent just now.'); return; }
        if (r.status === 409) { stopped = true; say('You are offline, so your location is no longer shared.'); return; }
        say('Your location could not be sent. Trying again.');
      })
      .catch(function () { say('No connection. Trying again.'); });
  }
  function onPosition(p) {
    last = p.coords;
    if (!stopped && Date.now() - sentAt >= MIN_GAP) send(last);
  }
  function onError(e) {
    if (e && e.code === 1) { say('Location is turned off for this page. Allow it in your browser settings, then tap Share my location.'); button.hidden = false; watching = false; }
    else say('We cannot find your position yet. Check that location is on.');
  }
  var lock = null;
  function stayAwake() {  // keep the screen on while sharing; the phone drops the lock when the page is hidden
    if (!('wakeLock' in navigator) || lock || document.hidden) return;
    navigator.wakeLock.request('screen').then(function (l) {
      lock = l;
      l.addEventListener('release', function () { lock = null; });
    }, function () {});
  }
  document.addEventListener('visibilitychange', function () {
    if (document.hidden || !watching || stopped) return;
    stayAwake();
    navigator.geolocation.getCurrentPosition(function (p) { last = p.coords; send(last); }, function () {},
                                             {enableHighAccuracy: true, maximumAge: 10000, timeout: 20000});
  });
  function start() {
    if (watching) return;
    watching = true;
    button.hidden = true;
    say('Finding your position...');
    stayAwake();
    navigator.geolocation.watchPosition(onPosition, onError, {enableHighAccuracy: true, maximumAge: 5000, timeout: 30000});
    // a courier who stands still gets no new fixes, so repeat the last one: the map should not call them lost
    window.setInterval(function () { if (!stopped && last && Date.now() - sentAt >= KEEP_ALIVE) send(last); }, 5000);
  }

  button.addEventListener('click', start);
  if (navigator.permissions && navigator.permissions.query) {
    navigator.permissions.query({name: 'geolocation'}).then(function (s) {
      if (s.state === 'granted') start(); else button.hidden = false;
    }, function () { button.hidden = false; });
  } else { button.hidden = false; }
})();
