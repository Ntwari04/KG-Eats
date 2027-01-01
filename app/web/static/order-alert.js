/* The restaurant's Orders page: refresh the list without reloading, and ring while a new order waits.
   A reload would lose the browser's permission to play sound, so only the list is replaced. */
(function () {
  var board = document.querySelector('[data-board]');
  var button = document.querySelector('[data-alert-button]');
  var note = document.querySelector('[data-alert-note]');
  if (!board || !button) return;
  var Sound = window.AudioContext || window.webkitAudioContext;
  var KEY = 'ke-order-sound', title = document.title, audio = null, lock = null;
  var on = false;
  try { on = localStorage.getItem(KEY) === 'on'; } catch (e) { /* private mode: not remembered */ }

  function waiting() { return board.querySelectorAll('[data-new-order]').length; }

  function ring() {
    var count = waiting();
    document.title = count ? '(' + count + ') New order · ' + title : title;
    if (!count || !on || !audio || audio.state !== 'running') return;
    // three sharp two-tone beeps, loud enough for a kitchen
    for (var i = 0; i < 6; i++) {
      var tone = audio.createOscillator(), volume = audio.createGain(), at = audio.currentTime + i * 0.22;
      tone.type = 'square';
      tone.frequency.value = i % 2 ? 1320 : 988;
      volume.gain.setValueAtTime(0.9, at);
      volume.gain.exponentialRampToValueAtTime(0.01, at + 0.18);
      tone.connect(volume);
      volume.connect(audio.destination);
      tone.start(at);
      tone.stop(at + 0.2);
    }
    if (navigator.vibrate) navigator.vibrate([300, 100, 300]);
  }

  function keepScreenOn() {
    if (!on || lock || document.hidden || !('wakeLock' in navigator)) return;
    navigator.wakeLock.request('screen').then(function (l) {
      lock = l;
      l.addEventListener('release', function () { lock = null; });
    }).catch(function () { /* refused, for example on low battery: the screen just sleeps as usual */ });
  }

  function show() {
    var ready = on && audio && audio.state === 'running';
    button.textContent = !on ? 'Turn on order sound' : ready ? 'Order sound is on' : 'Tap to turn the sound back on';
    button.setAttribute('aria-pressed', ready ? 'true' : 'false');
    button.className = 'btn ' + (ready ? 'btn-lime' : on ? '' : 'btn-secondary');
  }

  function wake() {
    if (!Sound) return;
    audio = audio || new Sound();
    var done = audio.resume();
    if (done && done.then) done.then(show);
  }

  button.hidden = !Sound;
  if (on) wake();  // some browsers allow this at once, the others after the first tap
  show();
  document.addEventListener('click', function (e) {
    if (button.contains(e.target)) {
      var ready = on && audio && audio.state === 'running';
      on = !ready;
      try { localStorage.setItem(KEY, on ? 'on' : 'off'); } catch (err) { /* not remembered */ }
      if (on) {
        wake();
        keepScreenOn();
        setTimeout(ring, 100);
      } else if (lock) {
        lock.release();
      }
    } else if (on) {
      wake();
    }
    show();
  });

  function refresh() {
    fetch(location.pathname, { cache: 'no-store', credentials: 'same-origin' }).then(function (r) {
      if (!r.ok || r.redirected) throw new Error('signed out or refused');
      return r.text();
    }).then(function (html) {
      var next = new DOMParser().parseFromString(html, 'text/html');
      var fresh = next.querySelector('[data-board]');
      if (!fresh) return location.reload();
      if (board.querySelector('[aria-busy]')) return;  // a button was just pressed
      var before = waiting();
      board.innerHTML = fresh.innerHTML;  // our own page, escaped by the server
      var BELL = '.topbar a[href="/app/restaurant/notifications"]';
      var bell = document.querySelector(BELL), newBell = next.querySelector(BELL);
      if (bell && newBell) {  // the unread count used to come with the reload
        bell.innerHTML = newBell.innerHTML;
        bell.setAttribute('aria-label', newBell.getAttribute('aria-label'));
      }
      note.textContent = '';
      if (waiting() > before) ring();
    }).catch(function () {
      note.textContent = 'Could not refresh. Check the connection; trying again.';
    });
  }

  setInterval(refresh, 15000);
  setInterval(ring, 5000);
  ring();
  keepScreenOn();
  document.addEventListener('visibilitychange', function () { keepScreenOn(); if (!document.hidden) refresh(); });
})();
