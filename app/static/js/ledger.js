/* Ruam: /ledger. Money in and out, refreshed by itself every few seconds,
   with the full history by month and exports that AI tools can read. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var root = document.getElementById('ledger-root');
  var range = '7';
  var saving = false;
  var form = null; // built once, so typing is never interrupted by a refresh
  var live = el('div', { class: 'stack', style: 'gap:var(--s4)' });
  var loaded = false;

  function isoDaysAgo(asOf, days) {
    var d = new Date(asOf + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() - days);
    return d.toISOString().slice(0, 10);
  }

  function signed(amount, direction) {
    return (direction === 'out' ? '−' : '+') + TT.baht(amount);
  }

  function statCard(title, figures) {
    return el('section', { class: 'card ledger-stat' }, [
      el('h2', { text: title }),
      el('dl', {}, [
        el('div', {}, [el('dt', { text: t('ledger_in') }), el('dd', { class: 'is-in', text: TT.baht(figures.in_thb) })]),
        el('div', {}, [el('dt', { text: t('ledger_out') }), el('dd', { class: 'is-out', text: TT.baht(figures.out_thb) })]),
        el('div', { class: 'net' }, [el('dt', { text: t('ledger_net') }), el('dd', { text: TT.baht(figures.net_thb) })]),
      ]),
      figures.statements_thb
        ? el('p', { class: 'muted ledger-extra', text: t('ledger_statements_note', { amount: TT.baht(figures.statements_thb) }) })
        : null,
    ]);
  }

  function buildForm() {
    var amount = el('input', { class: 'input', id: 'exp-amount', type: 'number', inputmode: 'numeric', min: '1', step: '1', placeholder: '300' });
    var note = el('input', { class: 'input', id: 'exp-note', type: 'text', maxlength: '80', placeholder: t('ledger_expense_note_hint') });
    var button = el('button', { class: 'btn', type: 'submit', text: t('ledger_expense_add') });
    return el(
      'form',
      {
        class: 'card stack ledger-form',
        onsubmit: function (event) {
          event.preventDefault();
          var value = parseInt(amount.value, 10);
          if (saving || !value || value < 1) {
            amount.focus();
            return;
          }
          saving = true;
          button.classList.add('is-busy');
          TT.post('/api/expenses', { amount_thb: value, note: note.value.trim() || undefined })
            .then(function () {
              amount.value = '';
              note.value = '';
              TT.toast(t('ledger_expense_saved'));
              return load();
            })
            .catch(function (err) {
              TT.toast((err && err.message) || t('ledger_expense_failed'), 'danger');
            })
            .then(function () {
              saving = false;
              button.classList.remove('is-busy');
            });
        },
      },
      [
        el('h2', { text: t('ledger_expense_title') }),
        el('p', { class: 'muted', text: t('ledger_expense_hint') }),
        el('div', { class: 'field' }, [el('label', { for: 'exp-amount', text: t('ledger_expense_amount') }), amount]),
        el('div', { class: 'field' }, [el('label', { for: 'exp-note', text: t('ledger_expense_note') }), note]),
        button,
      ]
    );
  }

  function removeExpense(id) {
    return TT.api('DELETE', '/api/expenses/' + encodeURIComponent(id)).then(load, function (err) {
      TT.toast((err && err.message) || t('ledger_expense_failed'), 'danger');
    });
  }

  function entryRow(item) {
    var out = item.direction === 'out';
    return el('li', { class: 'ledger-row' + (item.counted ? '' : ' is-uncounted') }, [
      el('div', { class: 'what' }, [
        el('strong', { text: TT.name(item.label) }),
        el('span', { class: 'muted', text: TT.name(item.source) + (item.covers_a_period ? ' · ' + t('ledger_statement') : '') }),
        out ? null : TT.tierBadge(item.tier),
      ]),
      el('div', { class: 'amt ' + (out ? 'is-out' : 'is-in'), text: signed(item.amount_thb, item.direction) }),
      out
        ? el('button', {
            class: 'btn btn-quiet btn-sm',
            type: 'button',
            'aria-label': t('ledger_expense_remove'),
            onclick: function () {
              removeExpense(item.id);
            },
          }, TT.icon('x', 'icon-sm'))
        : el('span', {}),
    ]);
  }

  function entryList(items) {
    if (!items.length) {
      return el('p', { class: 'muted', text: t('ledger_empty') });
    }
    var byDay = {};
    var days = [];
    items.forEach(function (item) {
      if (!byDay[item.date]) {
        byDay[item.date] = [];
        days.push(item.date);
      }
      byDay[item.date].push(item);
    });
    days.sort().reverse();
    return el(
      'div',
      { class: 'stack', style: 'gap:var(--s3)' },
      days.map(function (day) {
        return el('section', { class: 'ledger-day' }, [el('h3', { text: day }), el('ul', {}, byDay[day].slice().reverse().map(entryRow))]);
      })
    );
  }

  function rangeChips() {
    var options = [
      ['7', t('ledger_range_7')],
      ['month', t('ledger_range_month')],
      ['all', t('ledger_range_all')],
    ];
    return el(
      'div',
      { class: 'ledger-ranges', role: 'group', 'aria-label': t('ledger_range_label') },
      options.map(function (option) {
        return el('button', {
          class: 'chip' + (range === option[0] ? ' is-on' : ''),
          type: 'button',
          'aria-pressed': range === option[0] ? 'true' : 'false',
          text: option[1],
          onclick: function () {
            range = option[0];
            load();
          },
        });
      })
    );
  }

  function monthTable(months) {
    return el('section', { class: 'card stack' }, [
      el('h2', { text: t('ledger_history_title') }),
      el('div', { class: 'ledger-table', role: 'table' }, [
        el('div', { class: 'tr th', role: 'row' }, [
          el('span', { role: 'columnheader', text: t('ledger_month') }),
          el('span', { role: 'columnheader', text: t('ledger_in') }),
          el('span', { role: 'columnheader', text: t('ledger_out') }),
          el('span', { role: 'columnheader', text: t('ledger_net') }),
        ]),
      ].concat(
        months.slice().reverse().map(function (m) {
          return el('div', { class: 'tr', role: 'row' }, [
            el('span', { role: 'cell', text: m.period }),
            el('span', { role: 'cell', text: TT.baht(m.in_thb) }),
            el('span', { role: 'cell', text: TT.baht(m.out_thb) }),
            el('strong', { role: 'cell', text: TT.baht(m.net_thb) }),
          ]);
        })
      )),
    ]);
  }

  function aiCard() {
    function link(href, label) {
      return el('a', { class: 'btn btn-2 btn-sm', href: href, target: '_blank', rel: 'noopener', text: label });
    }
    return el('section', { class: 'card stack' }, [
      el('h2', { text: t('ledger_ai_title') }),
      el('p', { class: 'muted', text: t('ledger_ai_body') }),
      el('div', { class: 'ledger-links' }, [
        link('/api/ai/context', t('ledger_ai_context')),
        link('/api/ledger.jsonl', t('ledger_ai_jsonl')),
        link('/api/ledger.csv', t('ledger_ai_csv')),
      ]),
    ]);
  }

  function paint(data, months) {
    var snap = data.snapshot;
    TT.fill(live, [
      el('div', { class: 'ledger-stats' }, [
        statCard(t('ledger_today'), snap.today),
        statCard(t('ledger_week'), snap.last_7_days),
        statCard(t('ledger_month_to_date'), snap.month_to_date),
      ]),
      el('div', { class: 'note' }, [TT.icon('info'), el('span', { text: t('ledger_net_note') })]),
    ]);
    var list = el('section', { class: 'card stack' }, [
      el('h2', { text: t('ledger_entries_title') }),
      rangeChips(),
      entryList(data.items || []),
      data.truncated ? el('p', { class: 'muted', text: t('ledger_truncated') }) : null,
    ]);
    if (!form) form = buildForm();
    TT.fill(root, [live, form, list, monthTable(months.items || []), aiCard()]);
  }

  function load() {
    return TT.get('/api/ledger?limit=1')
      .then(function (head) {
        var asOf = head.snapshot.as_of;
        var query = '/api/ledger?limit=400';
        if (range === '7') query += '&start=' + isoDaysAgo(asOf, 6);
        else if (range === 'month') query += '&start=' + asOf.slice(0, 8) + '01';
        return Promise.all([TT.get(query), TT.get('/api/ledger/summary?by=month')]);
      })
      .then(function (results) {
        loaded = true;
        paint(results[0], results[1]);
      })
      .catch(function (err) {
        if (!loaded) TT.showError(root, err, load);
      });
  }

  TT.showLoading(root, 3);
  TT.poll(load, 5000);
})();
