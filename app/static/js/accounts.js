/* Ruam: /accounts. The owner's linked bank accounts (simulated): choose the
   default account for QR payments, and which accounts the stall's standee shows. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var listNode = document.getElementById('accounts-list');
  var qrNode = document.getElementById('accounts-qr');
  var form = document.getElementById('accounts-link');
  var bankSelect = document.getElementById('acct-bank');
  var last4 = document.getElementById('acct-last4');
  var ppKind = document.getElementById('acct-pp-kind');
  var ppField = document.getElementById('acct-pp-field');
  var ppLast4 = document.getElementById('acct-pp-last4');
  var nickname = document.getElementById('acct-nickname');
  var banksFilled = false;

  function change(account, body, button) {
    return TT.busy(button, TT.api('PATCH', '/api/accounts/' + encodeURIComponent(account.id), body))
      .then(paint)
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function promptpayText(a) {
    if (a.promptpay_kind === 'none' || !a.promptpay_last4) return t('accounts_pp_not_set');
    return t(a.promptpay_kind === 'phone' ? 'accounts_pp_phone_ending' : 'accounts_pp_id_ending', { last4: a.promptpay_last4 });
  }

  function row(a) {
    var tags = [
      a.is_default ? el('span', { class: 'pill pill-ok', text: t('accounts_default') }) : null,
      a.on_qr ? el('span', { class: 'pill pill-info', text: t('accounts_on_qr') }) : null,
    ];
    var actions = [
      a.is_default
        ? null
        : el('button', { class: 'btn btn-2 btn-sm', type: 'button', text: t('accounts_make_default'), onclick: function (e) { change(a, { is_default: true }, e.currentTarget); } }),
      a.is_default
        ? null
        : el('button', {
            class: 'btn btn-2 btn-sm',
            type: 'button',
            text: a.on_qr ? t('accounts_hide_qr') : t('accounts_show_qr'),
            onclick: function (e) { change(a, { on_qr: !a.on_qr }, e.currentTarget); },
          }),
      el('button', {
        class: 'btn btn-quiet btn-sm',
        type: 'button',
        text: t('accounts_unlink'),
        onclick: function (e) {
          TT.busy(e.currentTarget, TT.api('DELETE', '/api/accounts/' + encodeURIComponent(a.id)))
            .then(function (data) {
              TT.toast(t('accounts_unlinked', { account: a.label }), 'ok');
              paint(data);
            })
            .catch(function (err) {
              TT.toast(err.message, 'error');
            });
        },
      }),
    ];
    return el('li', { class: 'stack', style: 'gap:var(--s2);padding:var(--s3) 0;border-top:1px solid var(--line)' }, [
      el('div', { class: 'row between wrap' }, [
        el('div', {}, [
          el('strong', { text: TT.pick(a.bank_name) + ' ****' + a.last4 }),
          el('div', { class: 'muted small', text: [a.nickname, promptpayText(a)].filter(Boolean).join(' · ') }),
        ]),
        el('div', { class: 'row wrap', style: 'gap:var(--s1)' }, tags),
      ]),
      el('div', { class: 'row wrap', style: 'gap:var(--s2)' }, actions),
    ]);
  }

  function paintQr(items) {
    var shown = items.filter(function (a) { return a.on_qr; });
    if (!shown.length) {
      TT.fill(qrNode, el('p', { class: 'muted small', text: t('accounts_qr_none') }));
      return;
    }
    TT.fill(
      qrNode,
      shown.map(function (a) {
        return el('figure', { class: 'stack', style: 'gap:var(--s1);margin:0;align-items:center' }, [
          el('img', { src: '/api/gateway/stall/qr.svg?account=' + encodeURIComponent(a.id), width: '132', height: '132', alt: t('accounts_qr_alt', { account: a.label }) }),
          el('figcaption', { class: 'small', text: a.label + (a.is_default ? ' · ' + t('accounts_default') : '') }),
          el('a', { class: 'small', href: '/stall?account=' + encodeURIComponent(a.id), target: '_blank', rel: 'noopener', text: t('accounts_qr_try') }),
        ]);
      }).concat(shown.length > 1 ? [el('p', { class: 'note', text: t('accounts_qr_many') })] : [])
    );
  }

  function paint(data) {
    if (!banksFilled) {
      TT.fill(bankSelect, data.banks.map(function (b) { return el('option', { value: b.code, text: TT.pick(b.name) }); }));
      banksFilled = true;
    }
    var items = data.items || [];
    TT.fill(listNode, items.length ? items.map(row) : [el('li', { class: 'muted small', text: t('accounts_empty') })]);
    paintQr(items);
  }

  function load() {
    return TT.get('/api/accounts').then(paint).catch(function (err) {
      TT.showError(listNode, err, load);
    });
  }

  function syncPromptPay() {
    ppField.hidden = ppKind.value === 'none';
  }
  ppKind.addEventListener('change', syncPromptPay);
  syncPromptPay();

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var body = {
      bank: bankSelect.value,
      last4: last4.value.trim(),
      promptpay_kind: ppKind.value,
      promptpay_last4: ppKind.value === 'none' ? null : ppLast4.value.trim(),
      nickname: nickname.value.trim() || null,
    };
    var button = form.querySelector('button[type="submit"]');
    TT.busy(button, TT.post('/api/accounts', body))
      .then(function (account) {
        last4.value = ppLast4.value = nickname.value = '';
        TT.toast(t('accounts_linked', { account: account.label }), 'ok');
        return load();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  });

  TT.showLoading(listNode, 2);
  load();
})();
