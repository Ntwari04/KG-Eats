/* The "phone notifications" switch on the inbox pages. Without JavaScript, push support or HTTPS it stays hidden. */
(function () {
  var box = document.querySelector('[data-push-key]');
  if (!box || !('serviceWorker' in navigator) || !('PushManager' in window) || !('Notification' in window)) { return; }
  var on = box.querySelector('[data-push-on]'), off = box.querySelector('[data-push-off]');
  var status = box.querySelector('[data-push-status]');

  function key(base64url) {
    var padded = (base64url + '===='.slice(base64url.length % 4)).replace(/-/g, '+').replace(/_/g, '/');
    var raw = atob(padded), out = new Uint8Array(raw.length);
    for (var i = 0; i < raw.length; i++) { out[i] = raw.charCodeAt(i); }
    return out;
  }
  function say(text) { status.textContent = text; }
  function show(enabled) {
    on.hidden = enabled; off.hidden = !enabled;
    say(enabled ? 'On for this phone. You will get a notification even when the screen is locked.'
                : Notification.permission === 'denied'
                  ? 'Blocked in this browser. Allow notifications for this site in the browser settings, then try again.'
                  : 'Off. Turn it on to hear about your orders when the app is closed.');
  }
  function post(path, body) {
    return fetch(path, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
                         body: JSON.stringify(body) }).then(function (r) { if (!r.ok) { throw new Error(r.status); } });
  }

  navigator.serviceWorker.register('/app/sw.js', { scope: '/app/' }).then(function (reg) {
    box.hidden = false;
    return reg.pushManager.getSubscription().then(function (sub) {
      show(!!sub);
      on.addEventListener('click', function () {
        on.disabled = true; say('Asking your phone…');
        Notification.requestPermission().then(function (answer) {
          if (answer !== 'granted') { show(false); return; }
          return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key(box.dataset.pushKey) })
            .then(function (s) { return post('/app/push/subscribe', s.toJSON()).then(function () { show(true); }); });
        }).catch(function () { say('That did not work. Check your connection and try again.'); })
          .then(function () { on.disabled = false; });
      });
      off.addEventListener('click', function () {
        off.disabled = true;
        reg.pushManager.getSubscription().then(function (s) {
          if (!s) { return; }
          var endpoint = s.endpoint;
          return s.unsubscribe().then(function () { return post('/app/push/unsubscribe', { endpoint: endpoint }); });
        }).then(function () { show(false); }, function () { say('That did not work. Try again.'); })
          .then(function () { off.disabled = false; });
      });
    });
  }).catch(function () { box.hidden = true; });
})();
