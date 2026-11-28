/* TangTua AI: /pay/{charge_id}. The customer's screen for the simulated payment
   gateway: who is asking, how much, and one button to pay. No money moves. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var root = document.getElementById('pay-root');
  var id = TT.cfg.charge_id || '';
  var path = '/api/gateway/charges/' + encodeURIComponent(id);
  var paying = false;
  var poller = null;

  function notice(tone, icon, text) {
    return el('div', { class: 'note note-' + tone }, [TT.icon(icon), el('span', { text: text })]);
  }

  function paint(charge) {
    var paid = charge.status === 'successful';
    var expired = charge.status === 'expired';
    var kids = [
      el('div', { class: 'payscreen-head' }, [
        el('span', { class: 'eyebrow', text: t('pay_bank_app') }),
        el('p', { class: 'payscreen-to', text: t('pay_to', { name: charge.merchant_name || '-' }) }),
        el('p', { class: 'payscreen-amount', text: TT.baht(charge.amount_thb) }),
        el('p', { class: 'payscreen-ref', text: t('pay_reference', { id: charge.id }) }),
      ]),
    ];
    if (paid) {
      kids.push(notice('ok', 'check', t('pay_done')));
      kids.push(el('p', { class: 'muted', text: t('pay_done_hint') }));
    } else if (expired) {
      kids.push(notice('warn', 'clock', t('pay_expired')));
    } else {
      kids.push(
        el('button', {
          class: 'btn btn-block' + (paying ? ' is-busy' : ''),
          type: 'button',
          disabled: paying ? 'disabled' : null,
          text: t('pay_button', { amount: TT.baht(charge.amount_thb) }),
          onclick: pay,
        })
      );
      kids.push(el('p', { class: 'muted', text: t('pay_simulated_note') }));
    }
    TT.fill(root, el('section', { class: 'card payscreen' }, kids));
    if ((paid || expired) && poller && poller.stop) poller.stop();
  }

  function pay() {
    if (paying) return;
    paying = true;
    load();
    TT.post(path + '/pay', {})
      .then(function () {
        paying = false;
        return load();
      })
      .catch(function (err) {
        paying = false;
        TT.toast((err && err.message) || t('pay_failed'), 'danger');
        return load();
      });
  }

  function load() {
    return TT.get(path)
      .then(paint)
      .catch(function (err) {
        if (err && err.status === 404) {
          TT.fill(root, TT.stateBox({ icon: 'alert', title: t('pay_missing_title'), body: t('pay_missing_body') }));
          if (poller && poller.stop) poller.stop();
          return;
        }
        TT.showError(root, err, load);
      });
  }

  TT.showLoading(root, 2);
  poller = TT.poll(load, 3000);
})();
