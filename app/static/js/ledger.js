/* Ruam: /ledger, the Summary tab. Laid out like the owner's life dashboard, made
   simpler and kept in Ruam's own light colours: one big headline figure with period
   pills, a money-in line chart with the best and lowest day marked, a month-by-month
   bar chart, then the expense form, the entries and the exports for AI tools.
   Everything refreshes by itself every few seconds. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;
  var SVG = 'http://www.w3.org/2000/svg';

  var root = document.getElementById('ledger-root');
  var range = '7'; // today | 7 | month | all: drives the headline and the entries
  var valueRange = 'all'; // 30 | 90 | all: the money-kept chart's window
  var showAll = false; // entries: the latest 25 until "Show more"
  var ENTRY_CAP = 25;
  var saving = false;
  var form = null; // built once, so typing is never interrupted by a refresh
  var loaded = false;
  // Which bank account the page shows: 'all', or a linked account's id (also ?account=).
  var account = new URLSearchParams(window.location.search).get('account') || 'all';
  var linked = []; // the owner's linked accounts, from the last load

  var RANGES = [
    ['today', 'ledger_today', 'today'],
    ['7', 'ledger_range_7', 'last_7_days'],
    ['month', 'ledger_range_month', 'month_to_date'],
    ['all', 'ledger_range_all', 'all_time'],
  ];

  function currentRange() {
    return RANGES.filter(function (r) {
      return r[0] === range;
    })[0];
  }

  function isoDaysAgo(asOf, days) {
    var d = new Date(asOf + 'T00:00:00Z');
    d.setUTCDate(d.getUTCDate() - days);
    return d.toISOString().slice(0, 10);
  }

  function signed(amount, direction) {
    return (direction === 'out' ? '−' : '+') + TT.baht(amount);
  }

  function day(ymd) {
    return TT.fmtDate ? TT.fmtDate(ymd) : ymd;
  }

  // "2026-09" as "Sep" or "ก.ย."
  function monthName(period) {
    try {
      return new Date(period + '-01T00:00:00Z').toLocaleDateString(TT.lang === 'th' ? 'th-TH' : 'en-GB', { month: 'short', timeZone: 'UTC' });
    } catch (e) {
      return period.slice(5);
    }
  }

  function svg(name, attrs, kids) {
    var node = document.createElementNS(SVG, name);
    Object.keys(attrs || {}).forEach(function (key) {
      node.setAttribute(key, attrs[key]);
    });
    (kids || []).forEach(function (kid) {
      if (kid) node.appendChild(kid);
    });
    return node;
  }

  function svgText(attrs, text) {
    var node = svg('text', attrs);
    node.textContent = text;
    return node;
  }

  // A dashboard label: small spaced capitals in English, plain in Thai, with a live dot.
  function label(text, liveDot) {
    return el('div', { class: 'dash-label' }, [
      el('span', { text: text }),
      liveDot ? el('span', { class: 'dash-dot', title: t('dash_live'), 'aria-label': t('dash_live') }) : null,
    ]);
  }

  // ---------- Headline: money kept, the one big number ----------

  function chosenAccount() {
    return linked.filter(function (a) { return a.id === account; })[0] || null;
  }

  // All accounts, or one: every figure on the page follows this choice.
  function accountChips() {
    if (!linked.length) return null;
    var choices = [{ id: 'all', text: t('dash_accounts_all') }].concat(
      linked.map(function (a) { return { id: a.id, text: a.label }; })
    );
    return el('div', { class: 'dash-accounts' }, [
      el('div', { class: 'dash-pills', role: 'group', 'aria-label': t('dash_accounts_label') }, choices.map(function (c) {
        var on = account === c.id;
        return el('button', {
          type: 'button',
          class: on ? 'is-on' : '',
          'aria-pressed': on ? 'true' : 'false',
          text: c.text,
          onclick: function () {
            account = c.id;
            showAll = false;
            try {
              var url = new URL(window.location.href);
              if (account === 'all') url.searchParams.delete('account');
              else url.searchParams.set('account', account);
              window.history.replaceState(null, '', url.toString());
            } catch (e) {
              /* the address bar is a convenience; the page works without it */
            }
            load();
          },
        });
      })),
      chosenAccount() ? el('p', { class: 'muted dash-small', text: t('dash_account_note') }) : null,
    ]);
  }

  function keptCard(snapshot) {
    var f = snapshot.all_time || { in_thb: 0, out_thb: 0, net_thb: 0, verified_in_thb: 0, entries: 0 };
    var share = f.in_thb ? Math.round((f.verified_in_thb / f.in_thb) * 100) : 0;
    var one = chosenAccount();
    return el('section', { class: 'card dash-card dash-kept' }, [
      label(one ? t('dash_account_in_label', { account: one.label }) : t('dash_kept_label'), true),
      el('p', { class: 'dash-figure' + (f.net_thb < 0 ? ' is-neg' : ''), text: TT.baht(f.net_thb) }),
      el('div', { class: 'dash-chips' }, [
        el('span', { class: 'dash-chip is-in' }, [el('span', { 'aria-hidden': 'true', text: '▲ ' }), el('span', { text: t('dash_chip_in', { amount: TT.baht(f.in_thb) }) })]),
        one ? null : el('span', { class: 'dash-chip is-out' }, [el('span', { 'aria-hidden': 'true', text: '▼ ' }), el('span', { text: t('dash_chip_out', { amount: TT.baht(f.out_thb) }) })]),
      ]),
      el('dl', { class: 'dash-rows' }, [
        el('div', {}, [el('dt', { text: t('dash_verified_row') }), el('dd', { text: TT.baht(f.verified_in_thb) + ' · ' + share + '%' })]),
        el('div', {}, [el('dt', { text: t('dash_entries_row') }), el('dd', { text: String(f.entries || 0) })]),
      ]),
    ]);
  }

  // Today / 7 days / This month / All, as small pills in the entries card's header.
  function periodPills() {
    return el(
      'div',
      { class: 'dash-pills', role: 'group', 'aria-label': t('ledger_range_label') },
      RANGES.map(function (r) {
        var on = range === r[0];
        return el('button', {
          type: 'button',
          class: on ? 'is-on' : '',
          'aria-pressed': on ? 'true' : 'false',
          text: t(r[1]),
          onclick: function () {
            range = r[0];
            showAll = false;
            load();
          },
        });
      })
    );
  }

  // ---------- Money in per day: line chart, money out dotted ----------

  function last30(days, asOf) {
    var byDate = {};
    days.forEach(function (d) {
      byDate[d.period] = d;
    });
    var out = [];
    for (var i = 29; i >= 0; i -= 1) {
      var date = isoDaysAgo(asOf, i);
      var d = byDate[date] || { in_thb: 0, out_thb: 0 };
      out.push({ date: date, in: d.in_thb || 0, out: d.out_thb || 0 });
    }
    return out;
  }

  // Draw at the size it will show, so the labels stay a readable size on every screen.
  // The page is one column at every size, so a chart is as wide as its card's inside.
  function plotWidth() {
    var rootW = root.clientWidth || 360;
    return Math.round(Math.max(260, Math.min(960, rootW - 48)));
  }

  // The value chart sits in the right half of the top row once there is room (44rem).
  function halfRow() {
    return !!(window.matchMedia && window.matchMedia('(min-width: 44rem)').matches);
  }

  // ---------- Money kept: the business's own "portfolio value" ----------

  // Running total of money in minus money out, one point per day since records began.
  function keptSeries(days, asOf) {
    if (!days.length) return [];
    var byDate = {};
    // Monthly app statements count on the day they are dated (a month's end), so the
    // running total ends exactly at the all-time net figure shown in the headline.
    days.forEach(function (d) {
      byDate[d.period] = (d.net_thb || 0) + (d.statements_thb || 0);
    });
    var start = days[0].period;
    var points = [];
    var total = 0;
    for (var i = 0; ; i += 1) {
      var date = isoDaysAgo(start, -i);
      if (date > asOf) break;
      total += byDate[date] || 0;
      points.push({ date: date, value: total });
    }
    return points;
  }

  function valueChart(points) {
    var W = halfRow() ? Math.round(Math.max(220, ((root.clientWidth || 360) - 16) / 2 - 48)) : plotWidth();
    var H = Math.round(Math.max(170, Math.min(260, W * (halfRow() ? 0.62 : 0.5))));
    var pad = { l: 8, r: 8, t: 28, b: 24 };
    var values = points.map(function (p) { return p.value; });
    var lo = Math.min.apply(null, values);
    var hi = Math.max.apply(null, values);
    var span = hi - lo || Math.abs(hi) || 1;
    lo -= span * 0.08;
    hi += span * 0.12;
    function x(i) {
      return pad.l + (i * (W - pad.l - pad.r)) / Math.max(1, points.length - 1);
    }
    function y(v) {
      return pad.t + (H - pad.t - pad.b) * (1 - (v - lo) / (hi - lo));
    }
    var line = points.map(function (p, i) { return (i ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(p.value).toFixed(1); }).join(' ');
    var area = line + ' L' + x(points.length - 1).toFixed(1) + ' ' + (H - pad.b) + ' L' + x(0) + ' ' + (H - pad.b) + ' Z';
    var top = values.indexOf(Math.max.apply(null, values));
    var last = points.length - 1;
    var anchor = top < 4 ? 'start' : top > last - 4 ? 'end' : 'middle';
    var axis = [0, Math.floor(last / 2), last].map(function (i, n) {
      return svgText({ x: x(i), y: H - 5, 'text-anchor': n === 0 ? 'start' : n === 2 ? 'end' : 'middle', class: 'dash-axis' }, day(points[i].date));
    });
    var cross = svg('line', { y1: pad.t - 8, y2: H - pad.b, class: 'dash-cross', visibility: 'hidden' });
    var dot = svg('circle', { r: 4, class: 'dash-hover-in', visibility: 'hidden' });
    var hit = svg('rect', { x: 0, y: 0, width: W, height: H, class: 'dash-hit' });
    var chart = svg(
      'svg',
      { viewBox: '0 0 ' + W + ' ' + H, class: 'dash-svg', role: 'img', 'aria-label': t('dash_value_aria', { high: TT.baht(values[top]), now: TT.baht(values[last]) }) },
      [
        svg('defs', {}, [
          svg('linearGradient', { id: 'dash-fill-kept', x1: 0, y1: 0, x2: 0, y2: 1 }, [
            svg('stop', { offset: '0', class: 'dash-fill-top' }),
            svg('stop', { offset: '1', class: 'dash-fill-bottom' }),
          ]),
        ]),
        svg('line', { x1: pad.l, x2: W - pad.r, y1: y(values[top]), y2: y(values[top]), class: 'dash-gridline' }),
        svg('path', { d: area, fill: 'url(#dash-fill-kept)' }),
        svg('path', { d: line, class: 'dash-line-in' }),
        svg('circle', { cx: x(top), cy: y(values[top]), r: 4.5, class: 'dash-marker' }),
        svgText({ x: x(top), y: y(values[top]) - 11, 'text-anchor': anchor, class: 'dash-annot' }, t('dash_high', { amount: TT.baht(values[top]) })),
        svg('circle', { cx: x(last), cy: y(values[last]), r: 4.5, class: 'dash-marker is-now' }),
      ].concat(axis, [cross, dot, hit])
    );
    var tip = el('div', { class: 'dash-tip', hidden: true, 'aria-hidden': 'true' });
    function show(event) {
      var box = chart.getBoundingClientRect();
      var px = ((event.clientX - box.left) / box.width) * W;
      var i = Math.max(0, Math.min(last, Math.round(((px - pad.l) / (W - pad.l - pad.r)) * last)));
      [cross, dot].forEach(function (n) { n.setAttribute('visibility', 'visible'); });
      cross.setAttribute('x1', x(i));
      cross.setAttribute('x2', x(i));
      dot.setAttribute('cx', x(i));
      dot.setAttribute('cy', y(points[i].value));
      tip.textContent = t('dash_value_tip', { date: day(points[i].date), amount: TT.baht(points[i].value) });
      tip.hidden = false;
      tip.style.left = Math.max(0, Math.min(box.width - tip.offsetWidth, (x(i) / W) * box.width - tip.offsetWidth / 2)) + 'px';
    }
    hit.addEventListener('pointermove', show);
    hit.addEventListener('pointerdown', show);
    hit.addEventListener('pointerleave', function () {
      [cross, dot].forEach(function (n) { n.setAttribute('visibility', 'hidden'); });
      tip.hidden = true;
    });
    return el('div', { class: 'dash-plot' }, [chart, tip]);
  }

  function valueCard(days, snapshot) {
    var all = keptSeries(days, snapshot.as_of);
    if (all.length < 2) return null;
    var windowDays = valueRange === 'all' ? all.length : Number(valueRange);
    var points = all.slice(-windowDays);
    var change = all[all.length - 1].value - points[0].value;
    var options = [['30', 'dash_range_1m'], ['90', 'dash_range_3m'], ['all', 'ledger_range_all']];
    var rangePills = el(
      'div',
      { class: 'dash-pills', role: 'group', 'aria-label': t('ledger_range_label') },
      options.map(function (o) {
        return el('button', {
          type: 'button',
          class: valueRange === o[0] ? 'is-on' : '',
          'aria-pressed': valueRange === o[0] ? 'true' : 'false',
          text: t(o[1]),
          onclick: function () {
            valueRange = o[0];
            load();
          },
        });
      })
    );
    return el('section', { class: 'card dash-card dash-value' }, [
      el('div', { class: 'dash-head' }, [
        label(t('dash_value_chart', { since: day(points[0].date) }), false),
        el('div', { class: 'dash-head-right' }, [
          el('span', { class: 'dash-chip ' + (change < 0 ? 'is-out' : 'is-in') }, [
            el('span', { 'aria-hidden': 'true', text: change < 0 ? '▼ ' : '▲ ' }),
            el('span', { text: t('dash_value_change', { amount: TT.baht(Math.abs(change)), days: points.length }) }),
          ]),
          rangePills,
        ]),
      ]),
      valueChart(points),
    ]);
  }

  function lineChart(series) {
    var W = plotWidth();
    var H = Math.round(Math.max(170, Math.min(260, W * 0.46)));
    var pad = { l: 8, r: 8, t: 28, b: 24 };
    var max = Math.max.apply(null, series.map(function (d) { return Math.max(d.in, d.out); })) || 1;
    max = Math.ceil((max * 1.15) / 100) * 100;
    function x(i) {
      return pad.l + (i * (W - pad.l - pad.r)) / (series.length - 1);
    }
    function y(v) {
      return pad.t + (H - pad.t - pad.b) * (1 - v / max);
    }
    function path(key) {
      return series.map(function (d, i) { return (i ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(d[key]).toFixed(1); }).join(' ');
    }
    var recorded = series.filter(function (d) { return d.in > 0; });
    var best = series.reduce(function (a, d, i) { return d.in > series[a].in ? i : a; }, 0);
    var low = -1;
    series.forEach(function (d, i) {
      if (d.in > 0 && (low === -1 || d.in < series[low].in)) low = i;
    });
    var avg = recorded.length ? Math.round(recorded.reduce(function (s, d) { return s + d.in; }, 0) / recorded.length) : 0;

    var area = path('in') + ' L' + x(series.length - 1).toFixed(1) + ' ' + y(0) + ' L' + x(0) + ' ' + y(0) + ' Z';
    var gridlines = [0.5, 1].map(function (f) {
      return svg('line', { x1: pad.l, x2: W - pad.r, y1: y(max * f), y2: y(max * f), class: 'dash-gridline' });
    });
    function marker(i, text, above) {
      var anchor = i < 4 ? 'start' : i > series.length - 5 ? 'end' : 'middle';
      return svg('g', {}, [
        svg('circle', { cx: x(i), cy: y(series[i].in), r: 4.5, class: 'dash-marker' }),
        svgText({ x: x(i), y: above ? y(series[i].in) - 11 : y(series[i].in) + 20, 'text-anchor': anchor, class: 'dash-annot' }, text),
      ]);
    }
    var axis = [0, 14, 29].map(function (i) {
      return svgText({ x: x(i), y: H - 5, 'text-anchor': i === 0 ? 'start' : i === 29 ? 'end' : 'middle', class: 'dash-axis' }, day(series[i].date));
    });

    var cross = svg('line', { y1: pad.t - 8, y2: H - pad.b, class: 'dash-cross', visibility: 'hidden' });
    var dotIn = svg('circle', { r: 4, class: 'dash-hover-in', visibility: 'hidden' });
    var dotOut = svg('circle', { r: 4, class: 'dash-hover-out', visibility: 'hidden' });
    var hit = svg('rect', { x: 0, y: 0, width: W, height: H, class: 'dash-hit' });

    var chart = svg(
      'svg',
      { viewBox: '0 0 ' + W + ' ' + H, class: 'dash-svg', role: 'img', 'aria-label': t('dash_chart_aria', { best: TT.baht(series[best].in), avg: TT.baht(avg) }) },
      [
        svg('defs', {}, [
          svg('linearGradient', { id: 'dash-fill', x1: 0, y1: 0, x2: 0, y2: 1 }, [
            svg('stop', { offset: '0', class: 'dash-fill-top' }),
            svg('stop', { offset: '1', class: 'dash-fill-bottom' }),
          ]),
        ]),
      ].concat(gridlines, [
        svg('path', { d: area, fill: 'url(#dash-fill)' }),
        svg('path', { d: path('out'), class: 'dash-line-out' }),
        svg('path', { d: path('in'), class: 'dash-line-in' }),
        marker(best, t('dash_best', { amount: TT.baht(series[best].in) }), true),
        // Both labels sit above their point, clear of the dates along the bottom.
        low !== -1 && low !== best ? marker(low, t('dash_low', { amount: TT.baht(series[low].in) }), true) : null,
      ], axis, [cross, dotIn, dotOut, hit])
    );

    var tip = el('div', { class: 'dash-tip', hidden: true, 'aria-hidden': 'true' });
    var plot = el('div', { class: 'dash-plot' }, [chart, tip]);

    // Crosshair and tooltip: hover with a mouse, or touch and slide a finger.
    function show(event) {
      var box = chart.getBoundingClientRect();
      var px = ((event.clientX - box.left) / box.width) * W;
      var i = Math.max(0, Math.min(series.length - 1, Math.round(((px - pad.l) / (W - pad.l - pad.r)) * (series.length - 1))));
      var d = series[i];
      [cross, dotIn, dotOut].forEach(function (n) { n.setAttribute('visibility', 'visible'); });
      cross.setAttribute('x1', x(i));
      cross.setAttribute('x2', x(i));
      dotIn.setAttribute('cx', x(i));
      dotIn.setAttribute('cy', y(d.in));
      dotOut.setAttribute('cx', x(i));
      dotOut.setAttribute('cy', y(d.out));
      tip.textContent = t('dash_tip', { date: day(d.date), in: TT.baht(d.in), out: TT.baht(d.out) });
      tip.hidden = false;
      var left = (x(i) / W) * box.width;
      tip.style.left = Math.max(0, Math.min(box.width - tip.offsetWidth, left - tip.offsetWidth / 2)) + 'px';
    }
    function hide() {
      [cross, dotIn, dotOut].forEach(function (n) { n.setAttribute('visibility', 'hidden'); });
      tip.hidden = true;
    }
    hit.addEventListener('pointermove', show);
    hit.addEventListener('pointerdown', show);
    hit.addEventListener('pointerleave', hide);

    return { node: plot, best: series[best].in, avg: avg, days: recorded.length };
  }

  function chartCard(days, asOf) {
    var chart = lineChart(last30(days, asOf));
    return el('section', { class: 'card dash-card dash-chart' }, [
      el('div', { class: 'dash-head' }, [
        label(t('dash_chart_title'), false),
        el('div', { class: 'dash-legend' }, [
          el('span', { class: 'key key-in', text: t('ledger_in') }),
          el('span', { class: 'key key-out', text: t('ledger_out') }),
        ]),
      ]),
      chart.node,
      el('dl', { class: 'dash-strip' }, [
        el('div', {}, [el('dt', { text: t('dash_best_day') }), el('dd', { text: TT.baht(chart.best) })]),
        el('div', {}, [el('dt', { text: t('dash_avg_day') }), el('dd', { text: TT.baht(chart.avg) })]),
        el('div', {}, [el('dt', { text: t('dash_days') }), el('dd', { text: chart.days + ' / 30' })]),
      ]),
    ]);
  }

  // ---------- Month by month: net bars, with the values written on them ----------

  function monthsCard(months, asOf) {
    var list = months.slice(-6);
    var thisMonth = asOf.slice(0, 7);
    var maxAbs = Math.max.apply(null, list.map(function (m) { return Math.abs(m.net_thb); })) || 1;
    var kept = list.filter(function (m) { return m.net_thb > 0; }).length;
    var bars = el(
      'div',
      { class: 'dash-bars', role: 'list' },
      list.map(function (m) {
        var h = Math.max(4, Math.round((Math.abs(m.net_thb) / maxAbs) * 100));
        var partial = m.period === thisMonth;
        return el(
          'div',
          {
            class: 'dash-bar' + (m.net_thb < 0 ? ' is-neg' : '') + (partial ? ' is-partial' : ''),
            role: 'listitem',
            title: m.period + ' · ' + t('ledger_in') + ' ' + TT.baht(m.in_thb) + ' · ' + t('ledger_out') + ' ' + TT.baht(m.out_thb),
          },
          [
            el('span', { class: 'v', text: (m.net_thb < 0 ? '−' : '') + TT.baht(Math.abs(m.net_thb)) }),
            el('span', { class: 'b', style: 'height:' + h + '%' }),
            el('span', { class: 'm', text: monthName(m.period) + (partial ? ' · ' + t('dash_so_far') : '') }),
          ]
        );
      })
    );
    var table = el('details', { class: 'dash-table' }, [
      el('summary', { text: t('dash_table') }),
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
    return el('section', { class: 'card dash-card dash-months' }, [
      el('div', { class: 'dash-head' }, [label(t('dash_months_title'), false)]),
      bars,
      el('p', { class: 'muted dash-small', text: t('dash_months_caption', { n: kept, m: list.length }) }),
      table,
    ]);
  }

  // ---------- Expense form, entries and exports (behaviour unchanged) ----------

  function buildForm() {
    var amount = el('input', { class: 'input', id: 'exp-amount', type: 'number', inputmode: 'numeric', min: '1', step: '1', placeholder: '300' });
    var note = el('input', { class: 'input', id: 'exp-note', type: 'text', maxlength: '80', placeholder: t('ledger_expense_note_hint') });
    var button = el('button', { class: 'btn', type: 'submit', text: t('ledger_expense_add') });
    return el(
      'form',
      {
        class: 'card dash-card stack ledger-form',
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
        label(t('ledger_expense_title'), false),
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
    var newest = items.slice().reverse();
    var shown = showAll ? newest : newest.slice(0, ENTRY_CAP);
    var byDay = {};
    var days = [];
    shown.forEach(function (item) {
      if (!byDay[item.date]) {
        byDay[item.date] = [];
        days.push(item.date);
      }
      byDay[item.date].push(item);
    });
    return el('div', { class: 'stack', style: 'gap:var(--s3)' }, days.map(function (d) {
      return el('section', { class: 'ledger-day' }, [el('h3', { text: day(d) }), el('ul', {}, byDay[d].map(entryRow))]);
    }).concat(
      newest.length > shown.length
        ? el('button', {
            class: 'btn btn-2 btn-sm dash-more',
            type: 'button',
            text: t('dash_show_more', { n: newest.length - shown.length }),
            onclick: function () {
              showAll = true;
              load();
            },
          })
        : null
    ));
  }

  function aiCard() {
    function link(href, text) {
      return el('a', { class: 'btn btn-2 btn-sm', href: href, target: '_blank', rel: 'noopener', text: text });
    }
    return el('section', { class: 'card dash-card stack' }, [
      label(t('ledger_ai_title'), false),
      el('div', { class: 'ledger-links' }, [
        link('/api/ai/context', t('ledger_ai_context')),
        link('/api/ledger.jsonl', t('ledger_ai_jsonl')),
        link('/api/ledger.csv', t('ledger_ai_csv')),
      ]),
    ]);
  }

  // ---------- Page ----------

  function paint(data, days, months) {
    var snap = data.snapshot;
    linked = data.accounts || [];
    var entries = el('section', { class: 'card dash-card' }, [
      el('div', { class: 'dash-head' }, [label(t('ledger_entries_title'), false), periodPills()]),
      entryList(data.items || []),
    ]);
    if (!form) form = buildForm();
    TT.fill(root, [
      accountChips(),
      // Row 1, as on the dashboard: the headline figure beside its value chart
      el('div', { class: 'dash-row dash-row-1' }, [keptCard(snap), valueCard(days.items || [], snap)]),
      // Row 3: day by day, and month by month
      el('div', { class: 'dash-row dash-row-3' }, [chartCard(days.items || [], snap.as_of), monthsCard(months.items || [], snap.as_of)]),
      // Row 4: the entries, with recording and exports beside them
      el('div', { class: 'dash-row dash-row-4' }, [
        entries,
        el('div', { class: 'dash-side' }, [form, aiCard()]),
      ]),
    ]);
  }

  function load() {
    var only = account === 'all' ? '' : '&account=' + encodeURIComponent(account);
    return TT.get('/api/ledger?limit=1' + only)
      .then(function (head) {
        var asOf = head.snapshot.as_of;
        var query = '/api/ledger?limit=400' + only;
        if (range === 'today') query += '&start=' + asOf;
        else if (range === '7') query += '&start=' + isoDaysAgo(asOf, 6);
        else if (range === 'month') query += '&start=' + asOf.slice(0, 8) + '01';
        return Promise.all([TT.get(query), TT.get('/api/ledger/summary?by=day' + only), TT.get('/api/ledger/summary?by=month' + only)]);
      })
      .then(function (results) {
        loaded = true;
        // The form is reused, never rebuilt, so keep focus where the owner was typing.
        var active = document.activeElement;
        paint(results[0], results[1], results[2]);
        if (active && form && form.contains(active)) active.focus();
      })
      .catch(function (err) {
        if (err && err.status === 404 && account !== 'all') {
          account = 'all'; // that account was unlinked: show all of them again
          return load();
        }
        if (!loaded) TT.showError(root, err, load);
      });
  }

  TT.showLoading(root, 3);
  TT.poll(load, 5000);
})();
