/* Where the browser can open the phone's contact list, offer it; elsewhere the button stays hidden. */
(function () {
  var button = document.getElementById('pick-contact');
  if (!button || !('contacts' in navigator) || !('ContactsManager' in window)) return;
  button.hidden = false;
  button.addEventListener('click', function () {
    navigator.contacts.select(['tel'], {multiple: false}).then(function (found) {
      if (found.length && found[0].tel && found[0].tel.length) document.getElementById('payer_phone').value = found[0].tel[0];
    }).catch(function () {});
  });
})();
