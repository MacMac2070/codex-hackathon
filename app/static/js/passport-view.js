/* Ruam: Passport drawing shared by the owner page (/passport) and the
   read-only lender page (/share/{token}). The lender never gets a file link. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;
  var PV = (TT.pv = {});

  var LOW_CONFIDENCE = 0.92;
  PV.LOW_CONFIDENCE = LOW_CONFIDENCE;

  PV.needsReview = function (line) {
    var c = line.extraction_confidence;
    return line.tier === 'flagged' || (typeof c === 'number' && c < LOW_CONFIDENCE);
  };

  // "Verified", "Partly verified" or "Not yet verified", from verified_share.
  PV.statusBadge = function (summary) {
    var share = Number((summary && summary.verified_share) || 0);
    var key = 'status_none';
    var tone = 'neutral';
    var icon = 'info';
    if (share >= 0.995) {
      key = 'status_verified';
      tone = 'ok';
      icon = 'shield';
    } else if (share > 0) {
      key = 'status_partly';
      tone = 'warn';
      icon = 'shield';
    }
    return el('span', { class: 'badge badge-lg badge-' + tone }, [TT.icon(icon), t(key)]);
  };

  // The same status as a rubber stamp, with the verified share pressed under it.
  PV.stamp = function (summary) {
    var share = Number((summary && summary.verified_share) || 0);
    var key = 'status_none';
    var tone = 'neutral';
    if (share >= 0.995) {
      key = 'status_verified';
      tone = 'ok';
    } else if (share > 0) {
      key = 'status_partly';
      tone = 'warn';
    }
    return el('span', { class: 'stamp stamp-' + tone, role: 'img', 'aria-label': t(key) + (share > 0 ? ' ' + TT.pct(share) : '') }, [
      el('span', { class: 'stamp-k', text: t(key) }),
      share > 0 ? el('span', { class: 'stamp-v', text: TT.pct(share) }) : null,
    ]);
  };

  // A short form of the Passport ID, the way a passbook prints its account number.
  function shortId(id) {
    var s = String(id || '');
    return s.length > 14 ? s.slice(0, 7) + '…' + s.slice(-4) : s;
  }

  // opts.share: { recipient_name, expires_at } on the lender page.
  PV.header = function (passport, opts) {
    var summary = passport.summary || {};
    var name = (passport.worker && passport.worker.display_name) || '';
    var share = opts && opts.share;
    var id = passport.integrity && passport.integrity.passport_id;
    return el('section', { class: 'booklet' }, [
      el('div', { class: 'booklet-top' }, [
        el('span', { class: 'eyebrow', text: t('passport_eyebrow') }),
        id ? el('span', { class: 'booklet-no num', title: id, text: t('passport_no') + ' ' + shortId(id) }) : null,
      ]),
      el('div', { class: 'booklet-holder' }, [el('h1', { text: name }), PV.stamp(summary)]),
      TT.pick(summary.summary_text) ? el('p', { text: TT.pick(summary.summary_text) }) : null,
      share
        ? el('p', { class: 'meta', text: t('lender_shared_with', { name: share.recipient_name || '-', date: TT.fmtDateTime(share.expires_at) }) })
        : null,
      passport.generated_at ? el('p', { class: 'meta', text: t('passport_updated', { when: TT.fmtDateTime(passport.generated_at) }) }) : null,
    ]);
  };

  // One row of the form: label ........ value, with the plain-language reason under it.
  function leader(label, valueKids, why, extra) {
    return el('div', { class: 'leader' }, [
      el('dt', { text: label }),
      el('dd', {}, valueKids),
      extra || null,
      el('p', { class: 'why', text: why }),
    ]);
  }

  PV.metrics = function (passport) {
    var s = passport.summary || {};
    var share = Math.max(0, Math.min(1, Number(s.verified_share || 0)));
    return el('div', { class: 'metrics' }, [
      el('div', { class: 'figure' }, [
        el('span', { class: 'k', text: t('m_avg') }),
        el('span', { class: 'v', text: TT.baht(s.avg_monthly_income_thb) }),
        el('span', { class: 'why', text: t('m_avg_why', { min: TT.baht(s.min_month_thb), max: TT.baht(s.max_month_thb) }) }),
      ]),
      el('dl', { class: 'leaders' }, [
        leader(
          t('m_stability'),
          [String(s.stable_months || 0), el('small', { text: ' ' + t('m_stability_of', { n: s.months_covered || 0 }) })],
          t('m_stability_why')
        ),
        leader(t('m_streams'), [String(s.income_streams || 0)], t('m_streams_why')),
        leader(
          t('m_history'),
          [String(s.months_covered || 0), el('small', { text: ' ' + t('m_history_unit') })],
          t('m_history_why')
        ),
        leader(
          t('m_verified'),
          [TT.pct(share)],
          t('m_verified_why'),
          el('div', { class: 'meter', role: 'img', 'aria-label': t('m_verified') + ' ' + TT.pct(share) }, [
            el('span', { style: 'width:' + Math.round(share * 100) + '%' }),
          ])
        ),
      ]),
    ]);
  };

  // Counted total, with flagged lines shown as visibly left out.
  PV.totals = function (passport) {
    var s = passport.summary || {};
    var flagged = (passport.lines || []).filter(function (line) {
      return line.tier === 'flagged' || line.counted === false;
    });
    var flaggedSum = flagged.reduce(function (sum, line) {
      return sum + Number(line.amount_thb || 0);
    }, 0);
    return el('div', { class: 'card totals' }, [
      el('div', { class: 'line' }, [
        el('strong', { text: t('totals_counted') }),
        el('strong', { class: 'num', text: TT.baht(s.counted_total_thb) }),
      ]),
      flagged.length
        ? el('div', { class: 'line excluded' }, [
            el('span', { text: t('totals_excluded', { n: flagged.length }) }),
            el('s', { class: 'num', text: TT.baht(flaggedSum) }),
          ])
        : el('div', { class: 'line muted small' }, [el('span', { text: t('totals_none_excluded') })]),
    ]);
  };

  PV.months = function (passport) {
    var months = passport.months || [];
    var top = months.reduce(function (max, m) {
      return Math.max(max, Number(m.counted_thb || 0));
    }, 1);
    return el('div', { class: 'card stack' }, [
      el('div', { class: 'months' }, months.map(function (m) {
        var counted = Number(m.counted_thb || 0);
        var verified = Math.min(counted, Number(m.verified_thb || 0));
        return el('div', { class: 'month' + (m.in_progress ? ' is-progress' : '') }, [
          el('div', { class: 'top' }, [
            el('span', { class: 'name' }, [
              TT.fmtMonth(m.month),
              m.in_progress ? [' ', el('span', { class: 'pill pill-info', text: t('month_in_progress') })] : null,
            ]),
            el('span', { class: 'amt', text: TT.baht(counted) }),
          ]),
          el('div', { class: 'bar', 'aria-hidden': 'true' }, [
            el('span', { class: 'counted', style: 'width:' + (counted / top) * 100 + '%' }),
            el('span', { class: 'verified', style: 'width:' + (verified / top) * 100 + '%' }),
          ]),
          el('div', {
            class: 'xs muted',
            text: m.in_progress
              ? t('month_progress_note', { verified: TT.baht(verified) })
              : t('month_verified_note', { verified: TT.baht(verified) }),
          }),
        ]);
      })),
      el('div', { class: 'legend' }, [
        el('span', {}, [el('i', { style: 'background:var(--ok)' }), t('legend_verified')]),
        el('span', {}, [el('i', { style: 'background:var(--counted)' }), t('legend_counted')]),
      ]),
    ]);
  };

  // ---------- Lines ----------

  function lineRow(line, opts, withId) {
    var flagged = line.tier === 'flagged';
    var amount = flagged ? el('s', { text: TT.baht(line.amount_thb) }) : TT.baht(line.amount_thb);
    var source = line.source || {};
    return el(
      'button',
      {
        class: 'line-row',
        type: 'button',
        id: withId ? 'line-' + line.id : null,
        'data-tone': TT.tierTone(line.tier),
        'aria-haspopup': 'dialog',
        onclick: function () {
          PV.openTrail(line, opts);
        },
      },
      [
        el('span', { class: 'date num', text: TT.fmtDay(line.earned_on) }),
        el('span', { class: 'label', text: TT.name(line.label) }),
        el('span', { class: 'amount' }, amount),
        el('span', { class: 'meta', text: source.name ? TT.name(source.name) : '' }),
        flagged ? el('span', { class: 'issue', text: t('flagged_notice') }) : null,
        el('span', { class: 'foot' }, [
          TT.tierBadge(line.tier),
          el('span', { class: 'open' }, [t('line_open_trail'), TT.icon('chevron', 'icon-sm')]),
        ]),
      ]
    );
  }

  // What the reader chose (tier filter, open months) survives the automatic redraws.
  var view = { filter: 'all', open: {}, touched: false };
  var TIER_ORDER = ['bank_verified', 'payment_verified', 'platform_reported', 'confirmed_estimate', 'self_declared', 'flagged'];

  // Opens the month that holds a line (used by links such as /passport#line-<id>).
  PV.reveal = function (line) {
    view.open[String(line.earned_on || '').slice(0, 7)] = true;
    view.touched = true;
  };

  // Every line, grouped by month. A Passport built from daily payments can hold
  // hundreds of lines, so months fold away and a one-tap filter narrows by tier.
  PV.lines = function (passport, opts) {
    var lines = passport.lines || [];
    var host = el('div', { class: 'stack' });
    var monthInfo = {};
    (passport.months || []).forEach(function (m) {
      monthInfo[m.month] = m;
    });
    var counts = {};
    lines.forEach(function (line) {
      counts[line.tier] = (counts[line.tier] || 0) + 1;
    });

    function chip(key, label, count) {
      return el('button', {
        class: 'chip chip-sm',
        type: 'button',
        'aria-pressed': view.filter === key ? 'true' : 'false',
        onclick: function () {
          view.filter = key;
          view.touched = false;
          view.open = {};
          paint();
        },
      }, [label, el('span', { class: 'count num', text: String(count) })]);
    }

    function paint() {
      var shown = lines.filter(function (line) {
        return view.filter === 'all' || line.tier === view.filter;
      });
      var groups = [];
      var byMonth = {};
      shown.forEach(function (line) {
        var month = String(line.earned_on || '').slice(0, 7);
        if (!byMonth[month]) {
          byMonth[month] = [];
          groups.push(month);
        }
        byMonth[month].push(line);
      });
      // Short lists open fully; long ones open only the latest month.
      if (!view.touched) {
        view.open = {};
        groups.forEach(function (month, index) {
          view.open[month] = shown.length <= 24 || index === groups.length - 1;
        });
      }
      var flagged = view.filter === 'all' ? lines.filter(function (line) { return line.tier === 'flagged'; }) : [];

      TT.fill(host, [
        el('div', { class: 'chips chips-scroll', role: 'group', 'aria-label': t('lines_filter') }, [
          chip('all', t('lines_all'), lines.length),
          TIER_ORDER.filter(function (tier) { return counts[tier]; }).map(function (tier) {
            return chip(tier, TT.tierLabel(tier), counts[tier]);
          }),
        ]),
        flagged.length
          ? el('div', { class: 'lines' }, [
              el('div', { class: 'month-label' }, [el('span', { class: 'excluded-label', text: t('lines_not_counted', { n: flagged.length }) })]),
              flagged.map(function (line) { return lineRow(line, opts, false); }),
            ])
          : null,
        groups.map(function (month) {
          var info = monthInfo[month];
          var group = el('details', { class: 'fold month-group', open: !!view.open[month] }, [
            el('summary', {}, [
              el('span', { class: 'grow' }, [
                el('span', { class: 'm-name', text: TT.fmtMonth(month) }),
                info && info.in_progress ? [' ', el('span', { class: 'pill pill-info', text: t('month_in_progress') })] : null,
                el('span', { class: 'm-meta', text: t('lines_n', { n: byMonth[month].length }) + (info && view.filter === 'all' ? ' · ' + t('month_counted', { amount: TT.baht(info.counted_thb) }) : '') }),
              ]),
            ]),
            el('div', { class: 'fold-body lines' }, byMonth[month].map(function (line) { return lineRow(line, opts, true); })),
          ]);
          group.addEventListener('toggle', function () {
            view.open[month] = group.open;
            view.touched = true;
          });
          return group;
        }),
        shown.length ? null : el('p', { class: 'muted', text: t('lines_none') }),
      ]);
    }

    paint();
    return host;
  };

  // ---------- Source trail ----------

  var sheet = null;

  function ensureSheet() {
    if (sheet) return sheet;
    sheet = el('dialog', { class: 'sheet', 'aria-labelledby': 'trail-title' });
    sheet.addEventListener('click', function (event) {
      if (event.target === sheet) sheet.close();
    });
    document.body.appendChild(sheet);
    return sheet;
  }

  function kvRow(label, value) {
    return el('div', {}, [el('dt', { text: label }), el('dd', {}, value)]);
  }

  function documentCell(line, owner) {
    var s = line.source || {};
    if (!s.document) {
      var key = s.type === 'promptpay' ? 'trail_doc_payment' : s.type === 'checkin' ? 'trail_doc_checkin' : 'trail_doc_none';
      return t(key);
    }
    var ref = [];
    if (s.page_ref) ref.push(t('trail_page', { n: s.page_ref }));
    if (s.line_ref) ref.push(String(s.line_ref));
    var kids = [el('span', { text: s.document })];
    if (ref.length) kids.push(el('span', { class: 'muted small', text: ' (' + ref.join(', ') + ')' }));
    if (owner && s.file_url) {
      kids.push(el('div', {}, [el('a', { class: 'tap-link', href: s.file_url, target: '_blank', rel: 'noopener', text: t('trail_open_file') })]));
    } else if (!owner) {
      kids.push(el('div', { class: 'muted xs', text: t('trail_file_not_shared') }));
    }
    return kids;
  }

  function confidenceCell(line) {
    var c = line.extraction_confidence;
    if (typeof c !== 'number') return t('trail_conf_na');
    var kids = [el('span', { class: 'num', text: TT.pct(c) })];
    if (c < LOW_CONFIDENCE) kids.push(el('span', { class: 'pill pill-warn', style: 'margin-left:8px', text: t('trail_conf_low') }));
    return kids;
  }

  function verifiedBy(line) {
    var v = line.verification || {};
    var d = v.matched_deposit;
    if (d) {
      return el('div', { class: 'verified-by' }, [
        el('h3', {}, [TT.icon('bank'), t('trail_verified_by')]),
        el('p', { text: t('trail_deposit_line', { amount: TT.baht(d.amount_thb), date: TT.fmtDate(d.date) }) }),
        el('dl', { class: 'kv' }, [
          kvRow(t('trail_deposit_account'), d.account_name || '-'),
          d.document ? kvRow(t('trail_document'), d.document + (d.page_ref ? ' (' + t('trail_page', { n: d.page_ref }) + ')' : '')) : null,
          v.reason ? kvRow(t('trail_match_reason'), v.reason) : null,
        ]),
      ]);
    }
    if (line.tier === 'payment_verified') {
      return el('div', { class: 'verified-by' }, [
        el('h3', {}, [TT.icon('coin'), t('trail_verified_by')]),
        el('p', { text: t('trail_payment_record') }),
        v.reason ? el('p', { class: 'small', text: v.reason }) : null,
      ]);
    }
    return el('div', { class: 'verified-by is-none' }, [
      el('h3', {}, [TT.icon('info'), t('trail_verified_by')]),
      el('p', { text: t('trail_no_match') }),
    ]);
  }

  // opts.owner: true on the owner's own page (adds the link to the original file).
  PV.openTrail = function (line, opts) {
    var owner = !!(opts && opts.owner);
    var dialog = ensureSheet();
    var s = line.source || {};
    var flagged = line.tier === 'flagged';
    var flags = line.flags || [];
    var period = s.period_start || s.period_end ? t('trail_period_range', { from: TT.fmtDate(s.period_start), to: TT.fmtDate(s.period_end) }) : '-';

    TT.fill(dialog, [
      el('div', { class: 'sheet-head' }, [
        el('div', { class: 'grow stack', style: 'gap:4px' }, [
          el('span', { class: 'xs muted', text: t('trail_title') }),
          el('h2', { id: 'trail-title', text: TT.name(line.label) }),
          el('div', { class: 'row wrap' }, [
            el('strong', { class: 'num', style: 'font-size:var(--fs-xl)' }, flagged ? el('s', { text: TT.baht(line.amount_thb) }) : TT.baht(line.amount_thb)),
            TT.tierBadge(line.tier, true),
          ]),
        ]),
        el(
          'button',
          {
            class: 'icon-btn',
            type: 'button',
            'aria-label': t('close'),
            onclick: function () {
              dialog.close();
            },
          },
          TT.icon('x')
        ),
      ]),
      el('div', { class: 'sheet-body' }, [
        flagged
          ? el('div', { class: 'note note-danger' }, [
              TT.icon('alert'),
              el('div', {}, [el('strong', { text: t('flagged_notice') }), el('div', { text: t('flagged_explain') })]),
            ])
          : null,
        line.edited_by_worker ? el('div', { class: 'note note-warn' }, [TT.icon('edit'), el('span', { text: t('trail_edited') })]) : null,
        el('dl', { class: 'kv' }, [
          kvRow(t('trail_source_type'), TT.t('src_' + (s.type || 'unknown'))),
          kvRow(t('trail_document'), documentCell(line, owner)),
          kvRow(t('trail_account'), s.name || '-'),
          kvRow(t('trail_period'), period),
          kvRow(t('trail_uploaded'), s.uploaded_at ? TT.fmtDateTime(s.uploaded_at) : '-'),
          kvRow(t('trail_confidence'), confidenceCell(line)),
          kvRow(t('trail_result'), [el('div', { text: TT.tierLabel(line.tier) }), el('div', { class: 'muted small', style: 'font-weight:400', text: t('tier_' + line.tier + '_why') })]),
          kvRow(
            t('trail_flags'),
            flags.length
              ? el('div', { class: 'chips' }, flags.map(function (flag) {
                  return el('span', { class: 'pill pill-danger', text: TT.flagLabel(flag) });
                }))
              : t('trail_flags_none')
          ),
        ]),
        verifiedBy(line),
        owner && !opts.hideReview && PV.needsReview(line)
          ? el('a', { class: 'btn btn-2', href: TT.url('/review') }, [TT.icon('edit'), t('trail_go_review')])
          : null,
      ]),
    ]);

    if (typeof dialog.showModal === 'function') {
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute('open', '');
    }
  };
})();
