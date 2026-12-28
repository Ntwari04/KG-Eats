/* "Use my current location": fill the form with the phone's position, then send it. Without a position nothing is
   sent and the person is told why, so they can pick a place by hand. The customer's form is #here with the #locate
   button; each of a restaurant's forms is form.locate. */
(function () {
  function explain(form, text) {
    var note = form.querySelector('[data-locate-status]');
    if (!note) {
      note = document.createElement('p');
      note.className = 'caption';
      note.setAttribute('role', 'status');
      note.setAttribute('data-locate-status', '');
      form.appendChild(note);
    }
    note.textContent = text;
  }
  function locate(form, event) {
    if (window.isSecureContext === false) {
      event.preventDefault();
      explain(form, 'Your location cannot be used: this page was opened over http, and phones only share it on an https address. Choose an area instead.');
      return;
    }
    if (!navigator.geolocation) { return; }
    event.preventDefault();
    navigator.geolocation.getCurrentPosition(function (pos) {
      form.lat.value = pos.coords.latitude;
      form.lng.value = pos.coords.longitude;
      form.submit();
    }, function (e) {
      explain(form, e && e.code === 1 ? 'Location is turned off for this page. Allow it in your browser settings, or choose an area.' : 'We could not find your position. Try again, or choose an area.');
    }, {enableHighAccuracy: true, timeout: 15000});
  }
  var mine = document.getElementById('locate'), here = document.getElementById('here');
  if (mine && here) { mine.addEventListener('click', function (e) { locate(here, e); }); }
  document.querySelectorAll('form.locate').forEach(function (form) {
    var button = form.querySelector('button');
    if (button) { button.addEventListener('click', function (e) { locate(form, e); }); }
  });
  /* The restaurant application: "Use my current location" in its area list fills the pin as the form is sent. */
  document.querySelectorAll('form.apply-restaurant').forEach(function (form) {
    form.addEventListener('submit', function (e) {
      if (form.area.value === 'here' && !form.lat.value) { locate(form, e); }
    });
  });
})();
