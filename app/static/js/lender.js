/* TangTua AI: /share/{token} (alias /lender/{token}), the read-only lender view.
   Shows the Passport with source trails but never a link to an original file. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;
  var PV = TT.pv;

  var root = document.getElementById('lender-root');
  var token = TT.cfg.token || '';
  var tokenPath = encodeURIComponent(token);

  function rate(x) {
    if (x === null || x === undefined || isNaN(Number(x))) return '-';
    return Number(x).toLocaleString('en-US', { maximumFractionDigits: 1 }) + '%';
  }

  function section(titleKey, hintKey, body) {
    return el('section', { class: 'section' }, [
      el('h2', { text: t(titleKey) }),
      hintKey ? el('p', { class: 'muted small', text: t(hintKey) }) : null,
      body,
    ]);
  }

  // ---------- Signature check ----------

  function loadVerification(node, integrity) {
    if (!integrity || !integrity.passport_id) {
      TT.fill(node, el('div', { class: 'note' }, [TT.icon('info'), el('span', { text: t('sig_none') + ' ' + t('sig_none_body') })]));
      return;
    }
    var id = encodeURIComponent(integrity.passport_id);
    var href = TT.url('/verify/' + id);
    TT.fill(node, el('div', { class: 'skeleton', 'aria-hidden': 'true' }));
    // The share token lets the server include the Passport contents in the check.
    TT.get('/api/verify/' + id + '?token=' + tokenPath)
      .then(function (res) {
        TT.fill(node, el('div', { class: 'verdict verdict-compact' + (res.valid ? '' : ' is-bad'), role: 'status' }, [
          TT.icon(res.valid ? 'shield' : 'shield-x'),
          el('div', { class: 'grow' }, [
            el('h2', { text: res.valid ? t('verify_valid_title') : t('verify_invalid_title') }),
            el('div', { class: 'small', text: res.valid ? t('lender_sig_valid', { when: TT.fmtDateTime(res.signed_at) }) : t('lender_sig_invalid') }),
            el('a', { class: 'tap-link', href: href, text: t('sig_open_verify') }),
          ]),
        ]));
      })
      .catch(function (err) {
        TT.fill(node, [
          el('div', { class: 'note note-warn' }, [
            TT.icon('alert'),
            el('div', { class: 'grow' }, [
              el('div', { text: t('sig_unavailable') + ' ' + err.message }),
              el('button', {
                class: 'btn btn-sm btn-2',
                type: 'button',
                style: 'margin-top:8px',
                text: t('retry'),
                onclick: function () {
                  loadVerification(node, integrity);
                },
              }),
            ]),
          ]),
        ]);
      });
  }

  // ---------- Loan products (indicative only) ----------

  var IND_TONE = { likely: 'ok', possible: 'warn', not_yet: 'neutral' };

  function kindLabel(kind) {
    var key = 'kind_' + kind;
    var text = t(key);
    return text === key ? String(kind || '').replace(/_/g, ' ') : text;
  }

  function productCard(p) {
    var ind = p.indicative || {};
    var status = IND_TONE[ind.status] ? ind.status : 'not_yet';
    return el('li', { class: 'card product' }, [
      el('div', { class: 'top' }, [
        el('div', { class: 'grow' }, [el('h3', { style: 'font-size:var(--fs-lg)', text: TT.pick(p.name) }), el('div', { class: 'muted small', text: kindLabel(p.kind) })]),
        el('span', { class: 'badge badge-lg badge-' + IND_TONE[status], text: t('ind_' + status) }),
      ]),
      ind.indicative_amount_thb
        ? el('div', {}, [el('div', { class: 'muted small', text: t('ind_amount') }), el('div', { class: 'ind', text: t('up_to', { amount: TT.baht(ind.indicative_amount_thb) }) })])
        : null,
      el('dl', { class: 'facts' }, [
        el('div', {}, [el('dt', { text: t('product_max') }), el('dd', { text: TT.baht(p.max_amount_thb) })]),
        el('div', {}, [el('dt', { text: t('product_rate') }), el('dd', { text: rate(p.rate_ceiling_pct) })]),
        el('div', {}, [el('dt', { text: t('product_term') }), el('dd', { text: t('months_n', { n: p.term_months }) })]),
      ]),
      TT.pick(p.requirements) ? el('p', { class: 'small', text: t('product_requirements') + ' ' + TT.pick(p.requirements) }) : null,
      ind.reasons && ind.reasons.length
        ? el('ul', { class: 'reasons' }, ind.reasons.map(function (reason) {
            return el('li', { text: TT.pick(reason) });
          }))
        : null,
    ]);
  }

  function loadProducts(node) {
    TT.showLoading(node, 2);
    TT.get('/api/lender/' + tokenPath + '/products')
      .then(function (data) {
        var items = data.items || [];
        TT.fill(node, [
          el('div', { class: 'note note-warn' }, [TT.icon('info'), el('span', { text: TT.pick(data.disclaimer) || t('lender_indicative') })]),
          items.length ? el('ul', { class: 'stack' }, items.map(productCard)) : el('p', { class: 'muted', text: t('products_empty') }),
        ]);
      })
      .catch(function (err) {
        TT.showError(node, err, function () {
          loadProducts(node);
        });
      });
  }

  // ---------- True-APR calculator ----------

  function aprResults(res) {
    var inf = res.informal || {};
    var reg = res.regulated || {};
    var saving = Number(res.saving_thb || 0);
    function pair(label, value) {
      return el('div', {}, [el('dt', { text: label }), el('dd', { text: value })]);
    }
    return [
      el('div', { class: 'apr-compare' }, [
        el('div', { class: 'apr-col informal' }, [
          el('h3', { text: t('apr_informal') }),
          el('div', { class: 'apr', text: rate(inf.apr_pct) }),
          el('div', { class: 'xs muted', text: t('apr_true_rate') }),
          el('dl', {}, [pair(t('apr_total'), TT.baht(inf.total_repaid_thb)), pair(t('apr_interest'), TT.baht(inf.interest_thb))]),
        ]),
        el('div', { class: 'apr-col regulated' }, [
          el('h3', { text: t('apr_regulated') }),
          el('div', { class: 'apr', text: rate(reg.apr_pct) }),
          el('div', { class: 'xs muted', text: t('apr_true_rate') }),
          el('dl', {}, [
            pair(t('apr_total'), TT.baht(reg.total_repaid_thb)),
            pair(t('apr_interest'), TT.baht(reg.interest_thb)),
            pair(t('apr_monthly'), TT.baht(reg.monthly_payment_thb)),
          ]),
        ]),
      ]),
      el('div', { class: 'saving', role: 'status' }, saving > 0
        ? [el('span', { text: t('apr_saving') }), el('span', { class: 'big', text: TT.baht(saving) })]
        : [el('span', { text: t('apr_no_saving') })]),
      TT.pick(res.method) ? el('p', { class: 'muted xs', text: t('apr_method') + ' ' + TT.pick(res.method) }) : null,
    ];
  }

  function loadApr(node) {
    TT.showLoading(node, 2);
    TT.get('/api/apr/default')
      .then(function (res) {
        var inputs = res.inputs || {};
        var informal = inputs.informal || {};
        var regulated = inputs.regulated || {};
        var out = el('div', { class: 'stack', 'aria-live': 'polite' }, aprResults(res));
        var error = el('p', { class: 'field-error', role: 'alert', hidden: true });
        var timer = null;

        function numberField(id, labelKey, value, step) {
          var input = el('input', { class: 'input num', id: id, type: 'number', inputmode: 'decimal', min: '0', step: step || '1', value: value === undefined || value === null ? '' : String(value) });
          input.addEventListener('input', function () {
            clearTimeout(timer);
            timer = setTimeout(recalc, 450);
          });
          return { input: input, node: el('div', { class: 'field' }, [el('label', { for: id, text: t(labelKey) }), input]) };
        }

        var f = {
          principal: numberField('apr-principal', 'apr_principal', inputs.principal_thb, '500'),
          daily: numberField('apr-daily', 'apr_daily', informal.daily_payment_thb, '10'),
          days: numberField('apr-days', 'apr_days', informal.days, '1'),
          apr: numberField('apr-rate', 'apr_rate', regulated.apr_pct, '0.5'),
          months: numberField('apr-months', 'apr_months', regulated.months, '1'),
        };

        // Recalculates by itself a moment after any number changes (no button).
        function recalc() {
          var body = {
            principal_thb: Math.round(Number(f.principal.input.value)),
            informal: { daily_payment_thb: Math.round(Number(f.daily.input.value)), days: Math.round(Number(f.days.input.value)) },
            regulated: { apr_pct: Number(f.apr.input.value), months: Math.round(Number(f.months.input.value)) },
          };
          var ok = body.principal_thb > 0 && body.informal.daily_payment_thb > 0 && body.informal.days > 0 && body.regulated.apr_pct >= 0 && body.regulated.months > 0;
          if (!ok) {
            error.textContent = t('apr_invalid');
            error.hidden = false;
            return;
          }
          error.hidden = true;
          TT.post('/api/apr', body)
            .then(function (next) {
              TT.fill(out, aprResults(next));
            })
            .catch(function (err) {
              error.textContent = err.message;
              error.hidden = false;
            });
        }

        TT.fill(node, [
          el('div', { class: 'card stack' }, [
            f.principal.node,
            el('div', { class: 'grid-2' }, [f.daily.node, f.days.node]),
            el('div', { class: 'grid-2' }, [f.apr.node, f.months.node]),
            error,
          ]),
          out,
        ]);
      })
      .catch(function (err) {
        TT.showError(node, err, function () {
          loadApr(node);
        });
      });
  }

  // ---------- Page ----------

  function render(passport) {
    var verifyNode = el('div', {});
    var productsNode = el('div', { class: 'stack' });
    var aprNode = el('div', { class: 'stack' });
    TT.fill(root, [
      PV.header(passport, { share: passport.share || {} }),
      verifyNode,
      el('div', { class: 'note' }, [TT.icon('lock'), el('span', { text: t('lender_readonly') })]),
      PV.metrics(passport),
      PV.totals(passport),
      section('passport_months', 'passport_months_hint', PV.months(passport)),
      section('passport_lines', 'passport_lines_hint', PV.lines(passport, { owner: false })),
      section('lender_products', 'lender_products_hint', productsNode),
      section('lender_apr', 'lender_apr_hint', aprNode),
      el('div', { class: 'note note-warn' }, [TT.icon('info'), el('strong', { text: t('lender_indicative') })]),
    ]);
    loadVerification(verifyNode, passport.integrity);
    loadProducts(productsNode);
    loadApr(aprNode);
  }

  // The link is read once: every read is recorded in the owner's access log.
  function load() {
    TT.showLoading(root, 4);
    TT.get('/api/share/' + tokenPath)
      .then(render)
      .catch(function (err) {
        if (err.status === 404) {
          TT.fill(root, TT.stateBox({ icon: 'link', title: t('lender_missing_title'), body: t('lender_missing_body') }));
        } else if (err.status === 410) {
          TT.fill(root, TT.stateBox({ icon: 'clock', title: t('lender_gone_title'), body: t('lender_gone_body') }));
        } else {
          TT.showError(root, err, load);
        }
      });
  }

  load();
})();
