/* TangTua AI: /activity. Every automatic action in one list, plus the owner's
   controls over proactive messages: pause, resume, stop, and less or more often. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var statusNode = document.getElementById('contact-status');
  var logNode = document.getElementById('activity-root');
  var lastJson = null;
  var DAY_MS = 24 * 60 * 60 * 1000;

  // ---------- Contact status ----------

  function paintStatus(me) {
    var w = (me && me.worker) || {};
    // "Paused" is judged on the demo clock when the server sends it.
    var demo = me && me.clock ? new Date(me.clock.now_bkk).getTime() : NaN;
    var now = isNaN(demo) ? Date.now() : demo;
    var paused = w.paused_until && new Date(w.paused_until).getTime() > now;
    var tone = 'ok';
    var icon = 'bell';
    var title = t('contact_on');
    if (!w.contact_consent_at) {
      tone = 'neutral';
      icon = 'stop';
      title = t('contact_off');
    } else if (paused) {
      tone = 'warn';
      icon = 'pause';
      title = t('contact_paused', { when: TT.fmtDateTime(w.paused_until) });
    }
    var levelKey = 'level_' + (w.nudge_level || 'normal');
    var level = t(levelKey) === levelKey ? String(w.nudge_level) : t(levelKey);
    TT.fill(statusNode, [
      el('span', { class: 'pill pill-' + (tone === 'neutral' ? 'info' : tone) }, [TT.icon(icon, 'icon-sm'), title]),
      el('span', { class: 'small muted', text: t('contact_level', { level: level }) }),
    ]);
  }

  function loadStatus() {
    return TT.get('/api/me')
      .then(paintStatus)
      .catch(function (err) {
        TT.fill(statusNode, [
          el('span', { class: 'small muted', text: t('contact_unknown') + ' ' + err.message }),
          el('button', { class: 'btn btn-sm btn-2', type: 'button', text: t('retry'), onclick: loadStatus }),
        ]);
      });
  }

  // Pauses are measured on the demo clock when it is available.
  function demoNow() {
    return TT.get('/api/dev/clock').then(
      function (clock) {
        var now = new Date(clock.now).getTime();
        return isNaN(now) ? Date.now() : now;
      },
      function () {
        return Date.now();
      }
    );
  }

  function iso(ms) {
    return new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
  }

  var ACTIONS = {
    pause_day: function () {
      return demoNow().then(function (now) {
        return TT.post('/api/contact', { consent: true, paused_until: iso(now + DAY_MS) });
      });
    },
    pause_week: function () {
      return demoNow().then(function (now) {
        return TT.post('/api/contact', { consent: true, paused_until: iso(now + 7 * DAY_MS) });
      });
    },
    resume: function () {
      return TT.post('/api/contact', { consent: true, paused_until: null });
    },
    stop: function () {
      return TT.post('/api/contact', { consent: false });
    },
    less: function () {
      return TT.post('/api/chat/action', { action: 'nudge_less' });
    },
    more: function () {
      return TT.post('/api/chat/action', { action: 'nudge_more' });
    },
    reset: function () {
      return TT.post('/api/dev/reset');
    },
  };

  function run(button) {
    var name = button.getAttribute('data-act');
    TT.busy(button, ACTIONS[name]())
      .then(function () {
        TT.toast(t('act_done_' + name), 'ok');
        loadStatus();
        lastJson = null;
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  Array.prototype.forEach.call(document.querySelectorAll('[data-act]'), function (button) {
    var name = button.getAttribute('data-act');
    if (name === 'stop' || name === 'reset') TT.confirmTap(button, run);
    else
      button.addEventListener('click', function () {
        run(button);
      });
  });

  // ---------- Log ----------

  function loadLog() {
    return TT.get('/api/activity')
      .then(function (data) {
        var items = data.items || [];
        var json = JSON.stringify(items);
        if (json === lastJson) return;
        lastJson = json;
        if (!items.length) {
          TT.fill(logNode, TT.stateBox({ icon: 'list', title: t('activity_empty_title'), body: t('activity_empty_body') }));
          return;
        }
        TT.fill(
          logNode,
          el('ol', { class: 'timeline' }, items.map(function (item) {
            return el('li', {}, [el('span', { class: 'when', text: TT.fmtDateTime(item.created_at) }), el('span', { class: 'what', text: TT.pick(item.text) })]);
          }))
        );
      })
      .catch(function (err) {
        if (lastJson !== null) return;
        TT.showError(logNode, err, function () {
          TT.showLoading(logNode, 3);
          poller.now();
        });
      });
  }

  TT.showLoading(logNode, 3);
  loadStatus();
  var poller = TT.poll(loadLog, 5000);
})();
