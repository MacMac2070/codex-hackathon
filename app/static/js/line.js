/* Ruam: /line. The rich menu under the LINE stand-in chat. Everything else on
   the page is drawn by chat.js, exactly as on /chat. */
(function () {
  'use strict';

  var TT = window.TT;
  var t = TT.t;
  var grid = document.getElementById('richmenu-grid');
  var toggle = document.getElementById('richmenu-toggle');

  // The "Read" mark under the owner's own messages, in the page's language.
  document.documentElement.style.setProperty('--line-read', JSON.stringify(t('line_read')));

  function setOpen(open) {
    grid.hidden = !open;
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    toggle.setAttribute('aria-label', open ? t('line_menu_close') : t('line_menu_open'));
  }
  toggle.addEventListener('click', function () {
    setOpen(grid.hidden);
  });
  setOpen(true);

  Array.prototype.forEach.call(document.querySelectorAll('[data-chat-action]'), function (button) {
    button.addEventListener('click', function () {
      // The same call as a quick reply on /chat; chat.js picks up the reply when it next polls.
      TT.busy(button, TT.post('/api/chat/action', { action: button.getAttribute('data-chat-action') })).catch(function (err) {
        TT.toast(err.message, 'error');
      });
    });
  });
})();
