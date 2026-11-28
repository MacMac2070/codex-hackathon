/* Ruam: /review. Lines the reader was unsure about (confidence below 0.92)
   and lines with a possible issue. The owner can correct the label or amount. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;
  var PV = TT.pv;

  var root = document.getElementById('review-root');

  function reasons(line) {
    var out = [];
    var c = line.extraction_confidence;
    if (typeof c === 'number' && c < PV.LOW_CONFIDENCE) out.push(el('span', { class: 'pill pill-warn', text: t('review_low_conf', { pct: TT.pct(c) }) }));
    (line.flags || []).forEach(function (flag) {
      out.push(el('span', { class: 'pill pill-danger', text: TT.flagLabel(flag) }));
    });
    return out;
  }

  function card(line) {
    var flagged = line.tier === 'flagged';
    var source = line.source || {};
    var labelId = 'label-' + line.id;
    var amountId = 'amount-' + line.id;
    var labelInput = el('input', { class: 'input', id: labelId, type: 'text', value: line.label, autocomplete: 'off' });
    var amountInput = el('input', { class: 'input num', id: amountId, type: 'number', inputmode: 'numeric', min: '1', step: '1', value: String(line.amount_thb) });
    var error = el('p', { class: 'field-error', role: 'alert', hidden: true });

    var form = el(
      'form',
      {
        class: 'card review-item',
        novalidate: true,
        onsubmit: function (event) {
          event.preventDefault();
          var label = labelInput.value.trim();
          var amount = Math.round(Number(amountInput.value));
          labelInput.classList.toggle('is-bad', !label);
          amountInput.classList.toggle('is-bad', !(amount > 0));
          if (!label || !(amount > 0)) {
            error.textContent = t('declare_invalid');
            error.hidden = false;
            return;
          }
          var patch = {};
          if (label !== line.label) patch.label = label;
          if (amount !== line.amount_thb) patch.amount_thb = amount;
          if (!Object.keys(patch).length) {
            TT.toast(t('review_no_change'));
            return;
          }
          error.hidden = true;
          TT.busy(form.querySelector('button[type="submit"]'), TT.api('PATCH', '/api/lines/' + encodeURIComponent(line.id), patch))
            .then(function () {
              TT.toast(t('review_saved'), 'ok');
              load();
            })
            .catch(function (err) {
              error.textContent = err.message;
              error.hidden = false;
            });
        },
      },
      [
        el('div', { class: 'row between wrap' }, [
          el('div', { class: 'grow' }, [
            el('h2', { text: TT.name(line.label) }),
            el('p', { class: 'muted small', text: [source.name ? TT.name(source.name) : null, source.document, TT.fmtDate(line.earned_on)].filter(Boolean).join(' · ') }),
          ]),
          el('strong', { class: 'num', style: 'font-size:var(--fs-xl)' }, flagged ? el('s', { text: TT.baht(line.amount_thb) }) : TT.baht(line.amount_thb)),
        ]),
        el('div', { class: 'chips' }, [TT.tierBadge(line.tier), reasons(line)]),
        flagged ? el('div', { class: 'note note-danger' }, [TT.icon('alert'), el('div', {}, [el('strong', { text: t('flagged_notice') }), el('div', { text: t('flagged_explain') })])]) : null,
        el('div', { class: 'field' }, [el('label', { for: labelId, text: t('review_label') }), labelInput]),
        el('div', { class: 'field' }, [el('label', { for: amountId, text: t('review_amount') }), amountInput]),
        error,
        el('div', { class: 'row wrap' }, [
          el('button', { class: 'btn', type: 'submit', text: t('review_save') }),
          el('button', {
            class: 'btn btn-quiet',
            type: 'button',
            text: t('line_open_trail'),
            onclick: function () {
              PV.openTrail(line, { owner: true, hideReview: true });
            },
          }),
        ]),
      ]
    );
    return form;
  }

  function load() {
    return TT.get('/api/passport')
      .then(function (passport) {
        var lines = (passport.lines || []).filter(PV.needsReview);
        if (!lines.length) {
          TT.fill(
            root,
            TT.stateBox({
              icon: 'check',
              title: t('review_empty_title'),
              body: t('review_empty_body'),
              actions: [{ label: t('open_passport'), href: TT.url('/passport') }],
            })
          );
          return;
        }
        TT.fill(root, [el('p', { class: 'muted small', text: t('review_count', { n: lines.length }) }), lines.map(card)]);
      })
      .catch(function (err) {
        TT.showError(root, err, function () {
          TT.showLoading(root, 2);
          load();
        });
      });
  }

  TT.showLoading(root, 2);
  load();
})();
