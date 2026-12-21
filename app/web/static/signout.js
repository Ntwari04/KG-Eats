/* Signing out switches this browser's phone notifications off first, so the next person to use this phone does not
   see the last person's orders. It never holds up signing out: after three seconds the form is sent anyway. */
(function () {
  var forms = document.querySelectorAll('form[action="/app/sign-out"]');
  if (!forms.length) return;
  var canPush = 'serviceWorker' in navigator && 'PushManager' in window;
  Array.prototype.forEach.call(forms, function (form) {
    var sending = false;
    form.addEventListener('submit', function (event) {
      if (sending || !canPush) return;
      event.preventDefault();
      sending = true;
      var go = function () { form.submit(); };
      var timer = window.setTimeout(go, 3000);
      navigator.serviceWorker.getRegistration('/app/').then(function (reg) {
        return reg && reg.pushManager.getSubscription();
      }).then(function (sub) {
        if (!sub) return;
        var endpoint = sub.endpoint;
        return fetch('/app/push/unsubscribe', { method: 'POST', credentials: 'same-origin', keepalive: true,
                                                headers: { 'Content-Type': 'application/json' },
                                                body: JSON.stringify({ endpoint: endpoint }) })
          .catch(function () {}).then(function () { return sub.unsubscribe(); });
      }).catch(function () {}).then(function () { window.clearTimeout(timer); go(); });
    });
  });
})();
