/* TangTua AI: /messages. Nudges from the assistant, each with its own buttons. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var root = document.getElementById('nudges-root');
  var lastJson = null;

  function typeLabel(type) {
    var key = 'nudge_' + type;
    var text = t(key);
    return text === key ? t('nudge_other') : text;
  }

  // Buttons whose action means "take me there". The server records the tap and
  // the page then opens the matching screen.
  var GO = {
    send_statement: '/upload',
    send_original: '/upload',
    upload: '/upload',
    view_log: '/consent',
    open_links: '/consent',
    open_passport: '/passport',
    review: '/review',
  };

  function act(nudge, action, button) {
    TT.busy(button, TT.post('/api/nudges/' + encodeURIComponent(nudge.id) + '/act', { action: action }))
      .then(function () {
        if (GO[action]) {
          window.location.href = TT.url(GO[action]);
          return;
        }
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function dismiss(nudge, button) {
    TT.busy(button, TT.post('/api/nudges/' + encodeURIComponent(nudge.id) + '/dismiss'))
      .then(function () {
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function card(nudge) {
    var open = nudge.status === 'pending' || nudge.status === 'sent';
    var buttons = nudge.buttons || [];
    var hasOwnDismiss = buttons.some(function (b) {
      return b.action === 'dismiss';
    });
    return el('li', { class: 'card nudge' + (open ? '' : ' is-done') }, [
      el('div', { class: 'head' }, [
        el('span', { class: 'pill pill-info' }, [TT.icon('bell', 'icon-sm'), typeLabel(nudge.type)]),
        el('span', { class: 'xs muted num', text: TT.fmtDateTime(nudge.created_at) }),
      ]),
      el('p', { class: 'text', text: TT.pick(nudge.text) }),
      open
        ? el('div', { class: 'row wrap' }, [
            buttons.map(function (b, index) {
              return el('button', {
                class: 'btn btn-sm' + (index === 0 ? '' : ' btn-2'),
                type: 'button',
                text: TT.pickField(b, 'label'),
                onclick: function (event) {
                  act(nudge, b.action, event.currentTarget);
                },
              });
            }),
            hasOwnDismiss
              ? null
              : el('button', {
                  class: 'btn btn-sm btn-quiet',
                  type: 'button',
                  text: t('nudge_dismiss'),
                  onclick: function (event) {
                    dismiss(nudge, event.currentTarget);
                  },
                }),
          ])
        : el('span', { class: 'pill', text: nudge.status === 'acted' ? t('nudge_acted') : t('nudge_dismissed') }),
    ]);
  }

  function load() {
    return TT.get('/api/nudges')
      .then(function (data) {
        var items = data.items || [];
        var json = JSON.stringify(items);
        if (json === lastJson) return;
        lastJson = json;
        if (!items.length) {
          TT.fill(
            root,
            TT.stateBox({
              icon: 'bell',
              title: t('nudges_empty_title'),
              body: t('nudges_empty_body'),
              actions: [{ label: t('passport_empty_chat'), href: TT.url('/chat'), kind: '2' }],
            })
          );
          return;
        }
        TT.fill(root, el('ul', { class: 'stack' }, items.map(card)));
      })
      .catch(function (err) {
        if (lastJson !== null) return;
        TT.showError(root, err, function () {
          TT.showLoading(root, 3);
          poller.now();
        });
      });
  }

  TT.showLoading(root, 3);
  var poller = TT.poll(load, 5000);
})();
