/* Ruam: /stall. The customer's screen after scanning the stall's standing
   QR (simulated): key in the amount and pay. The owner does nothing; the
   gateway tells the app, which records the income. No money moves. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var root = document.getElementById('stall-root');
  // The QR the customer scanned names the owner's account it pays into (?account=).
  var accountId = new URLSearchParams(window.location.search).get('account');
  var stall = null; // what GET /api/gateway/stall last said
  var shown = ''; // which screen is drawn, so a poll never redraws a form in use
  var receipt = null; // the last payment, while its slip is on screen
  var paying = false;

  var input = null;
  var button = null;
  var problem = null;
  var chips = [];

  // Who is being paid; on the slip, also how much and the gateway's reference.
  function head(paid) {
    return el('div', { class: 'payscreen-head' }, [
      el('span', { class: 'eyebrow', text: t('pay_bank_app') }),
      el('p', { class: 'payscreen-to', text: t('pay_to', { name: (stall && stall.merchant_name) || '-' }) }),
      intoAccount() ? el('p', { class: 'muted small', text: t('payreq_into', { account: intoAccount().label }) }) : null,
      paid ? el('p', { class: 'payscreen-amount', text: TT.baht(paid.amount_thb) }) : null,
      paid ? el('p', { class: 'payscreen-ref', text: t('pay_reference', { id: paid.charge_id }) }) : null,
    ]);
  }

  // The account this QR pays into: the one named in the link, or the default.
  function intoAccount() {
    var list = (stall && stall.accounts) || [];
    var named = list.filter(function (a) { return a.id === accountId; })[0];
    return named || list.filter(function (a) { return a.is_default; })[0] || list[0] || null;
  }

  // A whole number of baht within the gateway's limits, or null.
  function amountNow() {
    var text = input ? input.value.trim() : '';
    if (!/^\d+$/.test(text)) return null;
    var value = Number(text);
    return value >= 1 && value <= stall.max_amount_thb ? value : null;
  }

  function sync() {
    var value = amountNow();
    button.textContent = value === null ? t('stall_pay') : t('pay_button', { amount: TT.baht(value) });
    chips.forEach(function (chip) {
      chip.setAttribute('aria-pressed', Number(chip.value) === value ? 'true' : 'false');
    });
  }

  function complain(show) {
    problem.hidden = !show;
    input.classList.toggle('is-bad', show);
    if (show) input.setAttribute('aria-invalid', 'true');
    else input.removeAttribute('aria-invalid');
  }

  function paintForm() {
    chips = stall.presets_thb.map(function (preset) {
      return el('button', {
        class: 'chip chip-sm',
        type: 'button',
        value: String(preset),
        'aria-pressed': 'false',
        text: TT.baht(preset),
        onclick: function () {
          input.value = String(preset);
          complain(false);
          sync();
        },
      });
    });
    input = el('input', {
      class: 'input num stall-amount',
      id: 'stall-amount',
      type: 'number',
      inputmode: 'numeric',
      min: '1',
      max: String(stall.max_amount_thb),
      step: '1',
      placeholder: '0',
      autocomplete: 'off',
      'aria-describedby': 'stall-amount-error',
      oninput: function () {
        complain(false);
        sync();
      },
    });
    problem = el('span', {
      class: 'field-error',
      id: 'stall-amount-error',
      role: 'alert',
      hidden: true,
      text: t('stall_amount_error', { max: Number(stall.max_amount_thb).toLocaleString('en-US') }),
    });
    button = el('button', { class: 'btn btn-block', type: 'submit' });
    var form = el('form', { class: 'stack', novalidate: true, onsubmit: pay }, [
      el('div', { class: 'field' }, [el('label', { for: 'stall-amount', text: t('stall_amount_label') }), input, problem]),
      el('div', { class: 'chips stall-presets', role: 'group', 'aria-label': t('stall_presets_label') }, chips),
      button,
    ]);
    TT.fill(root, el('section', { class: 'card payscreen' }, [head(null), form, el('p', { class: 'muted small', text: t('pay_simulated_note') })]));
    sync();
  }

  function paintReceipt() {
    TT.fill(
      root,
      el('section', { class: 'card payscreen' }, [
        head(receipt),
        el('div', { class: 'note note-ok' }, [TT.icon('check'), el('span', { text: t('pay_done') })]),
        el('p', { class: 'muted small', text: t('pay_done_hint') }),
        el('button', {
          class: 'btn btn-2 btn-block',
          type: 'button',
          text: t('stall_again'),
          onclick: function () {
            receipt = null;
            paint(true);
          },
        }),
      ])
    );
  }

  function paintClosed() {
    TT.fill(root, TT.stateBox({ icon: 'clock', title: t('stall_closed_title'), body: t('stall_closed_body') }));
  }

  // Draws the screen that fits the current state, but only when that state changed.
  function paint(force) {
    var want = !stall.accepting ? 'closed' : receipt ? 'receipt' : 'form';
    var key = want + '|' + stall.merchant_name;
    if (!force && key === shown) return;
    shown = key;
    if (want === 'closed') paintClosed();
    else if (want === 'receipt') paintReceipt();
    else paintForm();
  }

  function pay(event) {
    event.preventDefault();
    if (paying) return;
    var value = amountNow();
    if (value === null) {
      complain(true);
      input.focus();
      return;
    }
    paying = true;
    var into = intoAccount();
    TT.busy(button, TT.post('/api/gateway/stall/pay', into ? { amount_thb: value, account_id: into.id } : { amount_thb: value }))
      .then(function (paid) {
        paying = false;
        receipt = paid;
        paint(true);
      })
      .catch(function (err) {
        paying = false;
        if (err && err.status === 422) {
          complain(true);
          input.focus();
          return;
        }
        TT.toast((err && err.message) || t('pay_failed'), 'danger');
        // 409 means the stall stopped taking payments: show that instead of the form.
        return load();
      });
  }

  function load() {
    return TT.get('/api/gateway/stall')
      .then(function (data) {
        stall = data;
        if (!stall.accepting) receipt = null;
        paint(false);
      })
      .catch(function (err) {
        shown = '';
        TT.showError(root, err, load);
      });
  }

  TT.showLoading(root, 2);
  // Polled so the screen opens by itself once the owner has agreed in the chat.
  TT.poll(load, 3000);
})();
