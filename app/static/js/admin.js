/* TangTua AI: /admin. Demo controls: seed, reset, the demo clock and jobs.
   Everything here drives simulated integrations. /admin/seed loads the demo data
   by itself and then opens the chat. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var statusNode = document.getElementById('admin-status');
  var clockNode = document.getElementById('admin-clock');
  var seedNode = document.getElementById('autoseed');

  // ---------- /admin/seed ----------

  function autoseed() {
    TT.fill(seedNode, el('div', { class: 'state' }, [el('span', { class: 'spinner', 'aria-hidden': 'true' }), el('h2', { text: t('admin_seeding') })]));
    seedNode.hidden = false;
    TT.post('/api/dev/seed')
      .then(function () {
        window.location.replace(TT.url('/chat'));
      })
      .catch(function (err) {
        TT.fill(
          seedNode,
          TT.stateBox({
            tone: 'error',
            icon: 'alert',
            title: t('admin_seed_failed'),
            body: err.message,
            actions: [
              { label: t('retry'), onClick: autoseed },
              { label: t('passport_empty_chat'), href: TT.url('/chat'), kind: '2' },
            ],
          })
        );
      });
  }
  if (TT.cfg.autoseed) autoseed();

  // ---------- Status ----------

  function onOff(flag, onKey, offKey) {
    return el('span', { class: 'pill ' + (flag ? 'pill-ok' : 'pill-warn'), text: t(flag ? onKey : offKey) });
  }

  function loadStatus() {
    return TT.get('/api/me')
      .then(function (me) {
        var w = me.worker || {};
        TT.fill(statusNode, el('dl', { class: 'kv' }, [
          el('div', {}, [el('dt', { text: t('admin_worker') }), el('dd', { text: w.display_name || '-' })]),
          el('div', {}, [el('dt', { text: t('admin_llm') }), el('dd', {}, onOff(me.llm_enabled, 'admin_llm_on', 'admin_llm_off'))]),
          el('div', {}, [el('dt', { text: t('admin_line') }), el('dd', {}, onOff(me.line_enabled, 'admin_line_on', 'admin_line_off'))]),
          el('div', {}, [el('dt', { text: t('admin_consent') }), el('dd', { text: w.consented_at ? TT.fmtDateTime(w.consented_at) : t('admin_not_yet') })]),
        ]));
      })
      .catch(function (err) {
        TT.fill(statusNode, [
          el('p', { class: 'muted', text: t('admin_status_failed') + ' ' + err.message }),
          el('button', { class: 'btn btn-sm btn-2', type: 'button', text: t('retry'), onclick: loadStatus }),
        ]);
      });
  }

  function loadClock() {
    return TT.get('/api/dev/clock')
      .then(function (clock) {
        TT.fill(clockNode, [
          el('strong', { class: 'num', style: 'font-size:var(--fs-xl)', text: TT.fmtWall(clock.now_bkk) }),
          el('span', { class: 'pill ' + (clock.quiet_hours ? 'pill-warn' : 'pill-ok'), text: clock.quiet_hours ? t('demo_quiet_hours') : t('admin_awake_hours') }),
        ]);
      })
      .catch(function (err) {
        TT.fill(clockNode, el('span', { class: 'muted', text: t('demo_clock_unavailable') + ' ' + err.message }));
      });
  }

  // ---------- Controls ----------

  function job(name) {
    return function () {
      return TT.post('/api/dev/run-job', { job: name }).then(function (res) {
        return t('demo_job_done', { n: res && typeof res.sent === 'number' ? res.sent : 0 });
      });
    };
  }
  function advance(body) {
    return function () {
      return TT.post('/api/dev/advance-time', body).then(function (res) {
        return t('demo_day_done', { time: TT.fmtWall(res.now_bkk) });
      });
    };
  }

  var CONTROLS = {
    seed: function () {
      return TT.post('/api/dev/seed').then(function (res) {
        return res && typeof res.lines === 'number' ? t('admin_seed_done', { lines: res.lines, evidence: res.evidence }) : t('demo_seed_done');
      });
    },
    reset: function () {
      return TT.post('/api/dev/reset').then(function () {
        return t('demo_reset_done');
      });
    },
    pay: function () {
      var raw = document.getElementById('pay-amount').value;
      var amount = Math.round(Number(raw));
      var body = raw && amount > 0 ? { amount_thb: amount } : {};
      return TT.post('/api/dev/simulate-payment', body).then(function (res) {
        return res && res.line ? t('demo_pay_done', { amount: TT.baht(res.line.amount_thb) }) : t('demo_done');
      });
    },
    hour: advance({ hours: 1 }),
    day: advance({ days: 1 }),
    week: advance({ days: 7 }),
    morning: job('morning_brief'),
    evening: job('evening_checkin'),
    weekly: job('weekly_brief'),
    nudges: job('nudges'),
  };

  function run(button) {
    var fn = CONTROLS[button.getAttribute('data-control')];
    if (!fn) return;
    TT.busy(button, fn())
      .then(function (message) {
        TT.toast(message, 'ok');
        loadClock();
        loadStatus();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  Array.prototype.forEach.call(document.querySelectorAll('[data-control]'), function (button) {
    if (button.getAttribute('data-control') === 'reset') TT.confirmTap(button, run);
    else
      button.addEventListener('click', function () {
        run(button);
      });
  });

  loadStatus();
  TT.poll(loadClock, 10000);
})();
