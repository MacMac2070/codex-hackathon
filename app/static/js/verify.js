/* TangTua AI: /verify/{passport_id}. A public signature check with one big answer,
   the hashes behind it, and a simulated tamper demo. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var root = document.getElementById('verify-root');
  var id = TT.cfg.passport_id || '';
  var idPath = encodeURIComponent(id);
  var lastJson = null;
  var lastTamper = null; // { field, old, new } from the most recent demo edit

  // Readable names for the summary numbers the tamper demo can edit.
  var FIELD_NAMES = {
    avg_monthly_income_thb: { th: 'รายได้เฉลี่ยต่อเดือน', en: 'the average monthly income' },
    min_month_thb: { th: 'เดือนที่รายได้ต่ำสุด', en: 'the lowest month' },
    max_month_thb: { th: 'เดือนที่รายได้สูงสุด', en: 'the highest month' },
    counted_total_thb: { th: 'รายได้รวมที่นับ', en: 'the counted total' },
    verified_share: { th: 'สัดส่วนที่ยืนยันแล้ว', en: 'the verified share' },
    stable_months: { th: 'จำนวนเดือนที่สม่ำเสมอ', en: 'the number of steady months' },
    months_covered: { th: 'จำนวนเดือนที่มีข้อมูล', en: 'the months of history' },
    flagged_count: { th: 'จำนวนรายการที่อาจมีปัญหา', en: 'the number of possible issues' },
    income_streams: { th: 'จำนวนแหล่งรายได้', en: 'the number of income streams' },
  };
  function fieldName(field) {
    return FIELD_NAMES[field] ? TT.pick(FIELD_NAMES[field]) : field;
  }
  function plainNumber(value) {
    return typeof value === 'number' ? value.toLocaleString('en-GB') : value;
  }

  function check(ok, label) {
    return el('li', { class: ok ? 'pass' : 'fail' }, [TT.icon(ok ? 'check' : 'x'), el('span', { text: label + ': ' + (ok ? t('verify_pass') : t('verify_fail')) })]);
  }

  function tamper(button) {
    TT.busy(button, TT.post('/api/dev/tamper/' + idPath))
      .then(function (res) {
        lastTamper = res;
        lastJson = null;
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function restore(button) {
    TT.busy(button, TT.post('/api/dev/tamper/' + idPath + '/restore'))
      .then(function () {
        lastTamper = null;
        lastJson = null;
        TT.toast(t('verify_restored'), 'ok');
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function render(res) {
    var valid = !!res.valid;
    var checks = res.checks || {};
    var same = res.sha256_signed && res.sha256_signed === res.sha256_recomputed;
    // The public check carries no Passport contents (`payload` is null without a
    // share token), so everything below works from the hashes and checks alone.
    var payload = res.payload || {};
    var summary = payload.summary || {};

    TT.fill(root, [
      el('section', { class: 'verdict' + (valid ? '' : ' is-bad'), role: 'status' }, [
        TT.icon(valid ? 'shield' : 'shield-x'),
        el('h1', { text: valid ? t('verify_valid_title') : t('verify_invalid_title') }),
        el('p', { text: valid ? t('verify_valid_body') : t('verify_invalid_body') }),
      ]),
      res.tampered_demo
        ? el('div', { class: 'note note-warn' }, [
            TT.icon('alert'),
            el('span', {
              text: lastTamper && lastTamper.field ? t('verify_tampered_detail', { field: fieldName(lastTamper.field), old: plainNumber(lastTamper.old), new: plainNumber(lastTamper.new) }) : t('verify_tampered'),
            }),
          ])
        : null,
      el('section', { class: 'section' }, [
        el('h2', { text: t('verify_checks') }),
        el('ul', { class: 'card checks' }, [check(!!checks.hash_matches, t('verify_check_hash')), check(!!checks.signature_valid, t('verify_check_sig'))]),
      ]),
      el('section', { class: 'section' }, [
        el('h2', { text: t('verify_hashes') }),
        el('div', { class: 'card stack' }, [
          el('div', { class: 'field' }, [el('span', { class: 'label', text: t('verify_hash_signed') }), el('code', { class: 'hash', text: res.sha256_signed || '-' })]),
          el('div', { class: 'field' }, [
            el('span', { class: 'label', text: t('verify_hash_now') }),
            el('code', { class: 'hash ' + (same ? 'is-same' : 'is-diff'), text: res.sha256_recomputed || '-' }),
            el('span', { class: 'hint', text: same ? t('verify_hash_same') : t('verify_hash_diff') }),
          ]),
        ]),
      ]),
      el('section', { class: 'section' }, [
        el('h2', { text: t('verify_details') }),
        el('dl', { class: 'card kv' }, [
          el('div', {}, [el('dt', { text: t('verify_passport_id') }), el('dd', { text: res.passport_id || id })]),
          payload.worker ? el('div', {}, [el('dt', { text: t('verify_owner') }), el('dd', { text: payload.worker.display_name || '-' })]) : null,
          summary.avg_monthly_income_thb !== undefined ? el('div', {}, [el('dt', { text: t('m_avg') }), el('dd', { class: 'num', text: TT.baht(summary.avg_monthly_income_thb) })]) : null,
          summary.counted_total_thb !== undefined ? el('div', {}, [el('dt', { text: t('totals_counted') }), el('dd', { class: 'num', text: TT.baht(summary.counted_total_thb) })]) : null,
          el('div', {}, [el('dt', { text: t('verify_signed_at') }), el('dd', { text: TT.fmtDateTime(res.signed_at) })]),
          el('div', {}, [el('dt', { text: t('verify_key_id') }), el('dd', { text: res.key_id || '-' })]),
          el('div', {}, [el('dt', { text: t('verify_public_key') }), el('dd', {}, el('code', { class: 'hash', text: res.public_key || '-' }))]),
        ]),
        el('p', { class: 'muted xs', text: t('verify_scope') }),
      ]),
      el('section', { class: 'card stack simulated' }, [
        el('h2', { text: t('verify_demo_title') }),
        el('p', { class: 'small', text: t('verify_demo_body') }),
        el('div', { class: 'row wrap' }, [
          el('button', {
            class: 'btn btn-danger',
            type: 'button',
            disabled: !!res.tampered_demo,
            onclick: function (event) {
              tamper(event.currentTarget);
            },
          }, [TT.icon('edit', 'icon-sm'), t('verify_demo_tamper')]),
          el('button', {
            class: 'btn btn-2',
            type: 'button',
            disabled: !res.tampered_demo,
            onclick: function (event) {
              restore(event.currentTarget);
            },
          }, t('verify_demo_restore')),
        ]),
      ]),
    ]);
  }

  function load() {
    return TT.get('/api/verify/' + idPath)
      .then(function (res) {
        var json = JSON.stringify(res);
        if (json === lastJson) return;
        lastJson = json;
        render(res);
      })
      .catch(function (err) {
        if (lastJson !== null) return;
        if (err.status === 404) {
          TT.fill(
            root,
            TT.stateBox({
              icon: 'shield-x',
              title: t('verify_missing_title'),
              body: t('verify_missing_body'),
              actions: [{ label: t('retry'), onClick: retry, kind: '2' }],
            })
          );
          return;
        }
        TT.showError(root, err, retry);
      });
  }

  function retry() {
    TT.showLoading(root, 3);
    poller.now();
  }

  TT.showLoading(root, 3);
  var poller = TT.poll(load, 3000);
})();
