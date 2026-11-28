/* TangTua AI: /gateway. The demo stage for the simulated payment gateway.
   The two phones are plain iframes; this script draws the middle column: the
   gateway's step log, polled about once a second, and the three demo buttons.

   The log arrives as single steps (charge created, paid, notification sent,
   signature checked, income recorded). They are gathered into one slip per
   delivery, newest slip on top, with the steps inside in the order they
   happened so each slip reads as a short story. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var slipsNode = document.getElementById('gw-slips');
  var tallyNode = document.getElementById('gw-tally');
  var alertNode = document.getElementById('gw-alert');
  var saidNode = document.getElementById('gw-said');

  var MAX_SLIPS = 40;
  // A slip is finished once one of these has happened to it.
  var OUTCOMES = { income_recorded: 'recorded', duplicate_ignored: 'duplicate', signature_rejected: 'rejected', notification_refused: 'refused' };

  var slips = []; // newest first
  var current = {}; // charge id -> the slip still being written for it
  var lastId = null; // highest step id seen; null until the first load
  var loaded = false;
  var poller = null;

  var clock;
  try {
    clock = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false, timeZone: 'Asia/Bangkok' });
  } catch (err) {
    clock = null;
  }
  function timeOf(iso) {
    var d = new Date(iso);
    if (!clock || !iso || isNaN(d.getTime())) return TT.fmtTime(iso);
    return clock.format(d);
  }

  function shortId(id) {
    var text = String(id || '');
    return text.length > 18 ? text.slice(0, 11) + '…' + text.slice(-4) : text;
  }

  // ---------- Steps into slips ----------

  function addStep(step) {
    var key = step.charge_id || 'step-' + step.id;
    var slip = current[key];
    var fresh = !slip || slip.outcome || step.kind === 'charge_created' || (step.kind === 'webhook_sent' && slip.sent);
    if (fresh) {
      slip = { steps: [], sent: false, outcome: '', node: null, drawn: 0, dirty: true };
      current[key] = slip;
      slips.unshift(slip);
    }
    slip.steps.push(step);
    slip.dirty = true;
    if (step.kind === 'webhook_sent') slip.sent = true;
    if (OUTCOMES[step.kind]) slip.outcome = OUTCOMES[step.kind];
    return fresh;
  }

  function find(slip, kind) {
    for (var i = 0; i < slip.steps.length; i += 1) if (slip.steps[i].kind === kind) return slip.steps[i];
    return null;
  }

  function amountOf(slip) {
    for (var i = 0; i < slip.steps.length; i += 1) {
      var value = slip.steps[i].amount_thb;
      if (value !== null && value !== undefined) return value;
    }
    return null;
  }

  // ---------- One step, in plain words ----------

  function sentence(step) {
    var d = step.detail || {};
    var amount = TT.baht(step.amount_thb);
    switch (step.kind) {
      case 'charge_created':
        return t(d.via === 'stall_qr' ? 'gw_step_created_stall' : 'gw_step_created_request', { amount: amount });
      case 'charge_paid':
        return t('gw_step_paid', { name: d.payer_name || t('gw_who_customer'), amount: amount });
      case 'webhook_sent':
        if (d.forged) return t('gw_step_forged', { amount: amount });
        return t(d.resend ? 'gw_step_resent' : 'gw_step_sent');
      case 'signature_verified':
        return t('gw_step_verified');
      case 'income_recorded':
        return t('gw_step_recorded', { amount: amount });
      case 'duplicate_ignored':
        return t('gw_step_duplicate');
      case 'signature_rejected':
        return t('gw_step_rejected', { code: d.status_code || 401 });
      case 'notification_refused':
        return t('gw_step_refused', { code: d.status_code || '' });
      default:
        return String(step.kind);
    }
  }

  // The small printed reference under a step: a shortened signature or a line id.
  function reference(step) {
    var d = step.detail || {};
    if (step.kind === 'webhook_sent' || step.kind === 'signature_rejected') {
      return d.signature ? t('gw_step_signature', { signature: d.signature }) : t('gw_step_no_signature');
    }
    if (step.kind === 'income_recorded' || step.kind === 'duplicate_ignored') {
      return d.line_id ? t('gw_step_line', { id: d.line_id }) : '';
    }
    return '';
  }

  function stepRow(step, index, delay) {
    var ref = reference(step);
    return el('li', { class: 'slip-step' + (delay === null ? '' : ' is-new'), 'data-actor': step.actor, style: delay === null ? null : '--i:' + delay }, [
      el('span', { class: 'n num', 'aria-hidden': 'true', text: String(index + 1) }),
      el('span', { class: 'who', text: t('gw_who_' + step.actor) }),
      el('span', { class: 'say' }, [
        sentence(step),
        ref ? el('span', { class: 'ref num', text: ref }) : null,
        step.kind === 'income_recorded' && step.detail && step.detail.tier ? TT.tierBadge(step.detail.tier) : null,
      ]),
    ]);
  }

  // ---------- One slip ----------

  function headline(slip) {
    var created = find(slip, 'charge_created');
    var sent = find(slip, 'webhook_sent');
    var forged = !!(sent && sent.detail && sent.detail.forged);
    var amount = amountOf(slip);
    var last = slip.steps[slip.steps.length - 1];
    var code = (last.detail && last.detail.status_code) || '';
    var paid = find(slip, 'charge_paid');
    var chargeId = slip.steps[0].charge_id;
    var meta = [];
    if (paid && paid.detail && paid.detail.payer_name) meta.push(paid.detail.payer_name);
    if (forged) meta.push(t('gw_meta_forged'));
    else if (chargeId) meta.push(t('gw_meta_charge', { id: shortId(chargeId) }));

    var out = { time: timeOf(last.created_at), meta: meta.join(' · '), amount: amount === null ? '' : TT.baht(amount), struck: false, badge: null };
    if (slip.outcome === 'recorded') {
      var via = created && created.detail ? created.detail.via : '';
      out.title = t(via === 'stall_qr' ? 'gw_slip_stall' : via === 'owner_request' ? 'gw_slip_request' : 'gw_slip_paid');
      out.amount = amount === null ? '' : '+' + TT.baht(amount);
      var recorded = find(slip, 'income_recorded');
      out.badge = TT.tierBadge((recorded.detail && recorded.detail.tier) || 'payment_verified');
    } else if (slip.outcome === 'duplicate') {
      out.title = t('gw_slip_duplicate');
      out.amount = '+' + TT.baht(0);
      out.badge = el('span', { class: 'badge badge-neutral' }, [TT.icon('copy'), t('gw_badge_duplicate')]);
    } else if (slip.outcome === 'rejected') {
      out.title = t(forged ? 'gw_slip_forged' : 'gw_slip_bad_signature');
      out.struck = true;
      out.badge = el('span', { class: 'badge badge-danger' }, [TT.icon('shield-x'), t('gw_badge_rejected', { code: code || 401 })]);
    } else if (slip.outcome === 'refused') {
      out.title = t('gw_slip_refused');
      out.struck = true;
      out.badge = el('span', { class: 'badge badge-danger' }, [TT.icon('x'), t('gw_badge_refused', { code: code })]);
    } else {
      out.title = t(paid ? 'gw_slip_progress' : 'gw_slip_waiting');
      out.badge = el('span', { class: 'badge badge-info' }, [TT.icon('clock'), t('gw_badge_waiting')]);
    }
    return out;
  }

  // Once a slip has made its entrance the marks are removed, so that folding it
  // and opening it again later does not play the entrance a second time.
  function settle(node) {
    node.classList.remove('is-new');
    Array.prototype.forEach.call(node.querySelectorAll('.is-new'), function (row) {
      row.classList.remove('is-new');
    });
  }

  function paintSlip(slip, animate) {
    var h = headline(slip);
    var isNew = !slip.node;
    if (isNew) {
      slip.node = el('details', { class: 'slip' + (animate ? ' is-new' : '') });
    }
    var from = slip.drawn;
    var summary = el('summary', { class: 'line-row' }, [
      el('span', { class: 'date num', text: h.time }),
      el('span', { class: 'label', text: h.title }),
      el('span', { class: 'amount' }, h.struck && h.amount ? el('s', { text: h.amount }) : h.amount),
      h.meta ? el('span', { class: 'meta', text: h.meta }) : null,
      el('span', { class: 'foot' }, [h.badge, el('span', { class: 'open' }, [t('gw_steps'), TT.icon('chevron', 'icon-sm')])]),
    ]);
    var steps = el(
      'ol',
      { class: 'slip-steps' },
      slip.steps.map(function (step, index) {
        return stepRow(step, index, animate && index >= from ? index - from : null);
      })
    );
    slip.node.setAttribute('data-outcome', slip.outcome || 'pending');
    TT.fill(slip.node, [summary, steps]);
    slip.drawn = slip.steps.length;
    slip.dirty = false;
    if (animate) setTimeout(settle, 3000, slip.node);
    return isNew;
  }

  // ---------- The whole log ----------

  function paintTally(summary) {
    summary = summary || {};
    TT.fill(tallyNode, [
      el('span', {}, [
        el('strong', { text: t('gw_tally_recorded', { n: summary.recorded || 0 }) }),
        el('span', { class: 'gw-tally-other', text: t('gw_tally_other', { dup: summary.duplicates_ignored || 0, bad: summary.rejected || 0 }) }),
      ]),
      el('span', { class: 'num gw-tally-sum', text: TT.baht(summary.recorded_thb || 0) }),
    ]);
  }

  function showEmpty() {
    TT.fill(slipsNode, TT.stateBox({ icon: 'coin', title: t('gw_empty_title'), body: t('gw_empty_body') }));
  }

  function forgetAll() {
    slips = [];
    current = {};
    lastId = null;
    loaded = false;
  }

  function oldestShown() {
    var oldest = null;
    slips.forEach(function (slip) {
      var id = slip.steps[0].id;
      if (oldest === null || id < oldest) oldest = id;
    });
    return oldest;
  }

  function draw(items, animate) {
    var opened = null;
    items.forEach(function (step) {
      if (addStep(step)) opened = slips[0];
      if (lastId === null || step.id > lastId) lastId = step.id;
    });
    if (!slips.length) {
      if (!slipsNode.querySelector('.state')) showEmpty();
      return;
    }
    if (!slipsNode.querySelector('.slip')) TT.clear(slipsNode);

    // Oldest first, so that each new slip lands above the ones before it.
    for (var i = slips.length - 1; i >= 0; i -= 1) {
      var slip = slips[i];
      if (slip.dirty && paintSlip(slip, animate)) slipsNode.insertBefore(slip.node, slipsNode.firstChild);
    }
    while (slips.length > MAX_SLIPS) {
      var gone = slips.pop();
      if (gone.node && gone.node.parentNode) gone.node.parentNode.removeChild(gone.node);
      Object.keys(current).forEach(function (key) {
        if (current[key] === gone) delete current[key];
      });
    }
    // The newest slip is open; the ones before it fold down to a single line.
    if (opened || !loaded) {
      slips.forEach(function (slip, index) {
        slip.node.open = index === 0;
      });
    }
  }

  function fetchNew() {
    return TT.get('/api/gateway/events' + (lastId === null ? '' : '?after=' + lastId))
      .then(function (data) {
        alertNode.hidden = true;
        // The log was cleared (a demo reset): what is on screen no longer exists.
        var shownFrom = oldestShown();
        var cleared = shownFrom !== null && (data.oldest_id === null || data.oldest_id > shownFrom || (data.latest_id !== null && data.latest_id < lastId));
        if (cleared) {
          forgetAll();
          TT.clear(slipsNode);
          paintTally(data.summary);
          showEmpty();
          return;
        }
        draw(data.items || [], loaded);
        paintTally(data.summary);
        loaded = true;
      })
      .catch(function (err) {
        TT.fill(alertNode, [TT.icon('alert'), el('span', { text: t('gw_poll_failed') + ' ' + ((err && err.message) || '') })]);
        alertNode.hidden = false;
      });
  }

  // ---------- Demo buttons ----------

  function say(text, tone) {
    saidNode.className = 'gw-said' + (tone ? ' is-' + tone : '');
    saidNode.textContent = text;
    saidNode.hidden = false;
  }

  var controls = {
    replay: function () {
      return TT.post('/api/gateway/demo/replay').then(
        function (sent) {
          say(t(sent.duplicate ? 'gw_replay_done' : 'gw_replay_recorded', { amount: TT.baht(sent.amount_thb) }));
        },
        function (err) {
          if (err && err.status === 409) return say(t('gw_replay_none'), 'warn');
          throw err;
        }
      );
    },
    forge: function () {
      return TT.post('/api/gateway/demo/forge').then(function (sent) {
        var held = sent.status_code === 401 && !sent.recorded;
        say(t(held ? 'gw_forge_done' : 'gw_forge_unexpected', { amount: TT.baht(sent.amount_thb), code: sent.status_code }), held ? '' : 'warn');
      });
    },
    busy: function () {
      return TT.get('/api/gateway/stall').then(function (stall) {
        if (!stall.accepting) return say(t('gw_need_consent'), 'warn');
        return TT.post('/api/gateway/demo/busy-lunch').then(
          function (plan) {
            say(t('gw_busy_started', { n: plan.count, total: TT.baht(plan.total_thb) }));
            // Held until the last customer has paid, so two lunches cannot overlap.
            return new Promise(function (resolve) {
              setTimeout(resolve, ((plan.count - 1) * plan.gap_seconds + 1) * 1000);
            });
          },
          function (err) {
            if (err && err.status === 409) return say(t('gw_busy_running'), 'warn');
            throw err;
          }
        );
      });
    },
  };

  function run(button) {
    var action = controls[button.getAttribute('data-control')];
    if (!action) return;
    TT.busy(button, Promise.resolve().then(action))
      .catch(function (err) {
        say((err && err.message) || t('err_generic'), 'warn');
      })
      .then(function () {
        if (poller) poller.now();
      });
  }

  Array.prototype.forEach.call(document.querySelectorAll('[data-control]'), function (button) {
    button.addEventListener('click', function () {
      run(button);
    });
  });

  paintTally(null);
  poller = TT.poll(fetchNew, 1000);
})();
