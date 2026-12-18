/* "Use my current location": fill the form with the phone's position, then send it. Without a position the form
   is sent as it is, so the person can still pick a place by hand. The customer's form is #here with the #locate
   button; each of a restaurant's forms is form.locate. */
(function () {
  function locate(form, event) {
    if (!navigator.geolocation) { return; }
    event.preventDefault();
    navigator.geolocation.getCurrentPosition(function (pos) {
      form.lat.value = pos.coords.latitude;
      form.lng.value = pos.coords.longitude;
      form.submit();
    }, function () { form.submit(); });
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
