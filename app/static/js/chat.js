/* Ruam: the chat front door. Polls for new messages, draws every message
   kind in docs/API.md section 2, and runs the simulated demo controls. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var thread = document.getElementById('thread');
  var alertBar = document.getElementById('thread-alert');
  var quick = document.getElementById('quick');
  var form = document.getElementById('composer');
  var input = document.getElementById('composer-text');
  var fileInput = document.getElementById('composer-file');
  var clockNode = document.getElementById('demo-clock');
  var plusBtn = document.getElementById('composer-plus');
  var micBtn = document.getElementById('composer-mic');
  var sendBtn = document.getElementById('composer-send');
  var liveStatus = document.getElementById('live-status');
  var recording = null; // { recorder, stream, chunks } while a voice note is being recorded

  var POLL_MS = 1500;
  var lastId = 0;
  var drawn = {}; // message id -> element
  var approvals = {}; // action_id -> { payload, node }
  var loadedOnce = false;
  var emptyNode = null;
  var pollCount = 0;
  var clockOffsetMs = 0; // demo clock minus this device's clock

  // A link such as /chat?do=readiness (from the More page) opens that card once.
  // Only actions that show something are allowed: a link can never share or move money.
  var DEEP_LINK_ACTIONS = ['charge_start', 'summary', 'open_passport', 'readiness', 'statement'];
  var deepLink = (function () {
    var params = new URLSearchParams(window.location.search);
    var action = params.get('do');
    if (!action) return null;
    params.delete('do');
    var query = params.toString();
    // Drop it from the address so a reload does not ask again.
    window.history.replaceState(null, '', window.location.pathname + (query ? '?' + query : '') + window.location.hash);
    return DEEP_LINK_ACTIONS.indexOf(action) === -1 ? null : action;
  })();

  function serverNow() {
    return Date.now() + clockOffsetMs;
  }

  // The thread follows new messages while the reader is at the bottom. `pinned`
  // is remembered, so the view also stays at the bottom when the thread changes
  // size (demo panel opening, on-screen keyboard).
  var pinned = true;
  function nearBottom() {
    return thread.scrollHeight - thread.scrollTop - thread.clientHeight < 160;
  }
  function scrollDown() {
    thread.scrollTop = thread.scrollHeight;
  }
  thread.addEventListener('scroll', function () {
    pinned = nearBottom();
  });
  if (window.ResizeObserver) {
    new ResizeObserver(function () {
      if (pinned) scrollDown();
    }).observe(thread);
  }

  // ---------- Message kinds ----------

  // A reply the model wrote names the model next to its time.
  function timeOf(msg) {
    var by = msg.payload && msg.payload.ai ? ' · ' + msg.payload.ai : '';
    return el('time', { datetime: msg.created_at || '', text: TT.fmtTime(msg.created_at) + by });
  }

  function wrap(msg, bodyKids) {
    var user = msg.sender === 'user';
    return el('div', { class: 'msg ' + (user ? 'msg-user' : 'msg-bot') }, [
      user ? null : el('span', { class: 'avatar', 'aria-hidden': 'true', text: t('brand_letter') }),
      el('div', { class: 'body' }, [bodyKids, timeOf(msg)]),
    ]);
  }

  function sendAction(action, messageId, button) {
    var body = { action: action };
    if (messageId !== undefined && messageId !== null) body.message_id = messageId;
    var call = TT.post('/api/chat/action', body).then(function () {
      poller.now();
    });
    if (button) call = TT.busy(button, call);
    return call.catch(function (err) {
      TT.toast(err.message, 'error');
    });
  }

  function buttonRow(buttons, msg) {
    if (!buttons || !buttons.length) return null;
    return el('div', { class: 'btns' }, buttons.map(function (b, index) {
      var cls = 'btn btn-sm' + (index === 0 ? '' : ' btn-2');
      if (b.url) return el('a', { class: cls, href: TT.url(b.url), text: TT.pickField(b, 'label') });
      return el('button', {
        class: cls,
        type: 'button',
        text: TT.pickField(b, 'label'),
        onclick: function (event) {
          sendAction(b.action, msg.id, event.currentTarget);
        },
      });
    }));
  }

  function drawText(msg) {
    return wrap(msg, el('div', { class: 'bubble', text: TT.pick(msg.payload.text) }));
  }

  function drawStatus(msg) {
    var state = msg.payload.state || 'done';
    var mark =
      state === 'working'
        ? el('span', { class: 'spinner', 'aria-hidden': 'true' })
        : TT.icon(state === 'warn' ? 'alert' : state === 'ai' ? 'spark' : 'check');
    return el('div', { class: 'statusline', 'data-state': state }, [mark, el('span', { text: TT.pick(msg.payload.text) })]);
  }

  function drawFile(msg) {
    var p = msg.payload;
    return wrap(
      msg,
      el('div', { class: 'bubble bubble-file' }, [
        TT.icon('file'),
        el('div', {}, [el('div', { class: 'fname', text: p.filename || t('chat_file') }), el('div', { class: 'xs muted', text: TT.fmtSize(p.size) })]),
      ])
    );
  }

  function payTime(value) {
    if (!value) return '';
    return /^\d{4}-\d{2}-\d{2}T/.test(value) ? TT.fmtTime(value) : String(value);
  }

  // Income recorded with no typing: amount, source and time, with its tier.
  function drawPayment(msg) {
    var p = msg.payload;
    var into = p.account ? t('payreq_into', { account: TT.pick(p.account) }) : null;
    var detail = [TT.pick(p.source), into, payTime(p.time)].filter(Boolean).join(' · ');
    var href = p.line_id ? TT.url('/passport') + '#line-' + encodeURIComponent(p.line_id) : TT.url('/passport');
    return wrap(
      msg,
      el('a', { class: 'pay', href: href, 'aria-label': t('pay_aria', { amount: TT.baht(p.amount_thb), detail: detail }) }, [
        el('span', { class: 'coin' }, TT.icon('coin')),
        el('span', { class: 'auto', text: t('pay_auto') }),
        el('span', { class: 'amount', text: TT.baht(p.amount_thb) }),
        el('span', { class: 'src', text: detail }),
        TT.tierBadge(p.tier || 'payment_verified'),
      ])
    );
  }

  // Amounts, counts and percentages are printed in the figure face; words are not.
  function figureSpan(value) {
    var text = String(value == null ? '' : value);
    var isFigure = /^[\s฿+\-−]*[\d,.]+\s*(%|฿)?\s*$/.test(text);
    return el('span', { class: isFigure ? 'num' : null, text: text });
  }

  function drawCard(msg) {
    var p = msg.payload;
    return wrap(
      msg,
      el('article', { class: 'receipt' }, [
        el('h3', { text: TT.pick(p.title) }),
        p.subtitle ? el('p', { class: 'sub', text: TT.pick(p.subtitle) }) : null,
        p.rows && p.rows.length
          ? el('dl', { class: 'rows' }, p.rows.map(function (row) {
              return el('div', {}, [
                el('dt', { text: TT.pick(row.label) }),
                el('dd', {}, [figureSpan(TT.pickField(row, 'value')), row.tier ? TT.tierBadge(row.tier) : null]),
              ]);
            }))
          : null,
        p.total ? el('div', { class: 'total' }, [el('span', { text: TT.pick(p.total.label) }), el('strong', { text: TT.pickField(p.total, 'value') })]) : null,
        p.note ? el('p', { class: 'memo', text: TT.pick(p.note) }) : null,
        buttonRow(p.buttons, msg),
      ])
    );
  }

  // ---------- Approval cards (fixed UI: only a tap can run the action) ----------

  function remainingText(ms) {
    var total = Math.max(0, Math.floor(ms / 1000));
    var h = Math.floor(total / 3600);
    var m = Math.floor((total % 3600) / 60);
    var s = total % 60;
    var mm = (m < 10 ? '0' : '') + m;
    var ss = (s < 10 ? '0' : '') + s;
    return h > 0 ? h + ':' + mm + ':' + ss : mm + ':' + ss;
  }

  function paintApproval(entry) {
    var p = entry.payload;
    var card = entry.card;
    var status = p.status || 'pending';
    var left = new Date(p.expires_at).getTime() - serverNow();
    if (status === 'pending' && !isNaN(left) && left <= 0) status = 'expired';
    var closed = status !== 'pending';

    card.setAttribute('data-status', status);
    card.classList.toggle('is-closed', closed);
    TT.fill(entry.eyebrow, [TT.icon('lock', 'icon-sm'), t(closed ? 'approval_closed' : 'approval_eyebrow')]);
    entry.buttons.forEach(function (button) {
      button.disabled = closed || entry.sending;
    });
    if (closed) {
      var icon = status === 'approved' ? 'check' : status === 'expired' ? 'clock' : 'x';
      TT.fill(entry.foot, el('div', { class: 'outcome' }, [TT.icon(icon), t('approval_' + status)]));
    } else {
      TT.fill(entry.foot, el('div', { class: 'countdown' }, [
        TT.icon('clock', 'icon-sm'),
        isNaN(left) ? t('approval_waiting') : t('approval_expires_in', { time: remainingText(left) }),
      ]));
    }
    return closed;
  }

  function decide(entry, decision) {
    entry.sending = true;
    paintApproval(entry);
    TT.post('/api/actions/' + encodeURIComponent(entry.payload.action_id) + '/decide', { decision: decision })
      .then(function (res) {
        entry.sending = false;
        entry.payload.status = (res && res.status) || (decision === 'yes' ? 'approved' : 'declined');
        paintApproval(entry);
        poller.now();
      })
      .catch(function (err) {
        entry.sending = false;
        if (err.status === 410) {
          // The server says it ran out of time: nothing was done.
          entry.payload.status = 'expired';
          paintApproval(entry);
          return;
        }
        paintApproval(entry);
        if (err.status === 409) {
          // Already decided somewhere else: show what was decided.
          TT.toast(t('approval_already'));
          reconcile().catch(function (again) {
            TT.toast(again.message, 'error');
          });
          return;
        }
        TT.toast(err.message, 'error');
      });
  }

  function drawApproval(msg) {
    var p = msg.payload;
    var entry = { payload: p, buttons: [], sending: false };
    var defaults = [
      { label: t('approval_yes'), decision: 'yes' },
      { label: t('approval_not_now'), decision: 'no' },
    ];
    var buttons = p.buttons && p.buttons.length ? p.buttons : defaults;
    entry.buttons = buttons.map(function (b) {
      return el('button', {
        class: 'btn' + (b.decision === 'yes' ? '' : ' btn-2'),
        type: 'button',
        text: TT.pickField(b, 'label'),
        onclick: function () {
          decide(entry, b.decision);
        },
      });
    });
    entry.foot = el('div', { 'aria-live': 'polite' });
    entry.eyebrow = el('span', { class: 'eyebrow' });
    entry.card = el('article', { class: 'approval' }, [
      entry.eyebrow,
      el('h3', { text: TT.pick(p.title) }),
      p.rows && p.rows.length
        ? el('dl', { class: 'kv' }, p.rows.map(function (row) {
            return el('div', {}, [el('dt', { text: TT.pick(row.label) }), el('dd', { text: TT.pickField(row, 'value') })]);
          }))
        : null,
      entry.foot,
      el('div', { class: 'btns' }, entry.buttons),
      // The one-line trust promise, under the buttons, as Muse does.
      el('p', { class: 'promise' }, [TT.icon('lock', 'icon-sm'), el('span', { text: t('approval_promise') })]),
    ]);
    approvals[p.action_id] = entry;
    paintApproval(entry);
    return wrap(msg, entry.card);
  }

  setInterval(function () {
    Object.keys(approvals).forEach(function (id) {
      var entry = approvals[id];
      if ((entry.payload.status || 'pending') === 'pending') paintApproval(entry);
    });
  }, 1000);

  // A payment request: the QR the customer scans. The card watches the (simulated)
  // gateway and turns to "Paid" by itself; the income arrives as its own message.
  function drawPayRequest(msg) {
    var p = msg.payload;
    var statusNode = el('p', { class: 'payreq-status' });
    var qr = el('img', {
      class: 'payreq-qr',
      src: p.qr_url,
      alt: t('payreq_qr_alt', { amount: TT.baht(p.amount_thb) }),
      width: '220',
      height: '220',
    });
    var link = el('a', {
      class: 'btn btn-2 btn-block',
      href: '/pay/' + encodeURIComponent(p.charge_id),
      target: '_blank',
      rel: 'noopener',
      text: t('payreq_open_customer'),
    });
    // Which of the owner's accounts this QR pays into, and a one-tap switch to the others.
    var switches = el('div', { class: 'btns payreq-switch' }, (p.switch || []).map(function (other) {
      return el('button', {
        class: 'btn btn-2 btn-sm',
        type: 'button',
        text: t('payreq_switch', { account: TT.pick(other.label) }),
        onclick: function (event) {
          sendAction('charge_switch:' + p.charge_id + ':' + other.account_id, msg.id, event.currentTarget);
        },
      });
    }));
    var card = el('article', { class: 'payreq' }, [
      el('span', { class: 'eyebrow' }, [TT.icon('coin', 'icon-sm'), t('payreq_eyebrow')]),
      el('h3', { text: TT.pick(p.title) }),
      el('p', { class: 'payreq-amount', text: TT.baht(p.amount_thb) }),
      p.account ? el('p', { class: 'payreq-into', text: t('payreq_into', { account: TT.pick(p.account) }) }) : null,
      qr,
      statusNode,
      link,
      switches,
      p.note ? el('p', { class: 'memo', text: TT.pick(p.note) }) : null,
    ]);

    function paint(status) {
      var open = status === 'waiting';
      card.setAttribute('data-status', status);
      qr.hidden = !open;
      link.hidden = !open;
      switches.hidden = !open || !(p.switch || []).length;
      var icon = status === 'paid' ? 'check' : 'clock';
      TT.fill(statusNode, [TT.icon(icon, 'icon-sm'), t('payreq_' + status)]);
    }

    var status = p.status === 'paid' || p.status === 'expired' ? p.status : 'waiting';
    paint(status);
    if (status === 'waiting') {
      var watch = TT.poll(function () {
        return TT.get('/api/gateway/charges/' + encodeURIComponent(p.charge_id)).then(function (charge) {
          var now = charge.status === 'successful' ? 'paid' : charge.status === 'expired' ? 'expired' : 'waiting';
          if (now !== 'waiting') {
            paint(now);
            watch.stop();
          }
        });
      }, 2000);
    }
    return wrap(msg, card);
  }

  var DRAW = {
    text: drawText,
    status: drawStatus,
    file: drawFile,
    payment: drawPayment,
    payment_request: drawPayRequest,
    card: drawCard,
    approval: drawApproval,
  };

  function draw(msg) {
    var fn = DRAW[msg.kind];
    if (!fn || !msg.payload) {
      // An unknown kind is shown as a low-key line instead of being dropped.
      console.warn('Unknown chat message kind', msg);
      return el('div', { class: 'statusline', text: t('chat_unknown_kind') });
    }
    return fn(msg);
  }

  // ---------- Quick replies ----------

  // The main actions live behind the + in the composer (as in Muse), not in a row of
  // buttons. Only replies to the question just asked (Agree, an amount, Undo) show here.
  var consented = false;
  // Keep in step with main_quick_replies() in lib/chat.py.
  var MENU = [
    { label: t('menu_take_payment'), action: 'charge_start' },
    { label: t('menu_summary'), action: 'summary' },
    { label: t('menu_passport'), action: 'open_passport' },
    { label: t('menu_readiness'), action: 'readiness' },
    { label: t('menu_statements'), action: 'statement' },
  ];

  // The tray's main actions carry an icon so they can be found without reading.
  var QUICK_ICON = {
    charge_start: 'coin',
    summary: 'summary',
    open_passport: 'passport',
    readiness: 'check',
    statement: 'file',
    share_start: 'share',
    attach: 'attach',
  };

  // Everything in the + sheet: the main menu, then sharing and adding a file.
  var SHEET = MENU.concat([
    { label: t('menu_share'), action: 'share_start' },
    { label: t('sheet_attach'), action: 'attach' },
  ]);
  var SHEET_ACTIONS = {};
  SHEET.forEach(function (item) {
    SHEET_ACTIONS[item.action] = true;
  });

  function setQuick(msg) {
    var replies = msg && msg.sender === 'bot' && msg.kind === 'text' && msg.payload ? msg.payload.quick_replies : null;
    // The server often attaches the main menu to a reply; those actions are in the +
    // sheet (or the rich menu on /line), so only this message's own answers stay as chips.
    replies = (replies || []).filter(function (reply) {
      return !SHEET_ACTIONS.hasOwnProperty(reply.action);
    });
    if (!replies.length) {
      quick.hidden = true;
      TT.clear(quick);
      return;
    }
    TT.fill(
      quick,
      replies.map(function (reply) {
        var iconName = QUICK_ICON[reply.action];
        return el(
          'button',
          {
            class: 'chip' + (reply.action === 'charge_start' ? ' is-main' : ''),
            type: 'button',
            onclick: function () {
              quick.hidden = true;
              sendAction(reply.action, msg ? msg.id : null);
            },
          },
          [iconName ? TT.icon(iconName, 'icon-sm') : null, el('span', { text: TT.pickField(reply, 'label') })]
        );
      })
    );
    quick.hidden = false;
  }

  // ---------- The + sheet ----------

  var sheet = document.getElementById('sheet');
  var sheetBackdrop = document.getElementById('sheet-backdrop');
  var sheetList = document.getElementById('sheet-list');

  // /line uses this script too, with LINE's own composer and rich menu instead.
  if (sheet && plusBtn) {
  TT.fill(
    sheetList,
    SHEET.map(function (item) {
      return el(
        'li',
        {},
        el(
          'button',
          {
            type: 'button',
            onclick: function () {
              closeSheet(false);
              if (item.action === 'attach') fileInput.click();
              else sendAction(item.action);
            },
          },
          [
            el('span', { class: 'ico', 'aria-hidden': 'true' }, TT.icon(QUICK_ICON[item.action] || 'chevron')),
            el('span', {}, [el('strong', { text: item.label }), el('span', { class: 'd', text: t('sheet_d_' + item.action) })]),
          ]
        )
      );
    })
  );

  function openSheet() {
    sheet.hidden = false;
    sheetBackdrop.hidden = false;
    plusBtn.setAttribute('aria-expanded', 'true');
    hideHint();
    var first = sheetList.querySelector('button');
    if (first) first.focus();
  }

  function closeSheet(returnFocus) {
    if (sheet.hidden) return;
    sheet.hidden = true;
    sheetBackdrop.hidden = true;
    plusBtn.setAttribute('aria-expanded', 'false');
    if (returnFocus !== false) plusBtn.focus();
  }

  plusBtn.addEventListener('click', function () {
    if (sheet.hidden) openSheet();
    else closeSheet();
  });
  sheetBackdrop.addEventListener('click', function () {
    closeSheet();
  });
  document.getElementById('sheet-close').addEventListener('click', function () {
    closeSheet();
  });
  document.addEventListener('keydown', function (event) {
    if (sheet.hidden) return;
    if (event.key === 'Escape') {
      closeSheet();
      return;
    }
    // Keep Tab inside the open sheet (it is a modal dialog).
    if (event.key === 'Tab') {
      var stops = sheet.querySelectorAll('button');
      var first = stops[0];
      var last = stops[stops.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  });
  } // end of the + sheet (chat page only)

  // ---------- First-visit hint for the + ----------

  var hint = document.getElementById('plus-hint');
  var HINT_KEY = 'ruam-plus-hint-seen';

  function hintSeen() {
    try {
      return window.localStorage.getItem(HINT_KEY) === '1';
    } catch (e) {
      return false; // storage blocked: the hint simply shows again next visit
    }
  }

  function hideHint() {
    if (!hint || hint.hidden) return;
    hint.hidden = true;
    try {
      window.localStorage.setItem(HINT_KEY, '1');
    } catch (e) {
      /* storage blocked: nothing to remember, the page still works */
    }
  }

  function maybeShowHint() {
    if (hint && consented && hint.hidden && !hintSeen()) hint.hidden = false;
  }

  if (hint) document.getElementById('plus-hint-ok').addEventListener('click', hideHint);

  // ---------- Live status under the assistant's name ----------

  // What Ruam is doing right now, read from the conversation: listening, thinking,
  // reading a file, or waiting for a customer to pay. Otherwise "Online".
  function updateLiveStatus() {
    if (!liveStatus) return;
    var text = t('status_online');
    var busy = true;
    var last = thread.lastElementChild;
    if (recording) text = t('status_listening');
    else if (thinking) text = t('chat_thinking') + '…';
    else if (last && last.classList.contains('statusline') && last.querySelector('.spinner')) text = last.textContent.trim();
    else if (thread.querySelector('.payreq[data-status="waiting"]')) text = t('payreq_waiting');
    else busy = false;
    if (liveStatus.textContent !== text) liveStatus.textContent = text;
    liveStatus.setAttribute('data-state', busy ? 'busy' : 'idle');
  }

  setInterval(updateLiveStatus, 700);

  // ---------- Polling ----------

  var latest = null;
  var latestNode = null;
  var thinking = null; // the "Thinking" line shown while a model is answering

  function showAlert(err) {
    TT.fill(alertBar, [
      TT.icon('alert', 'icon-sm'),
      el('span', { text: err.message + ' ' + t('chat_retrying') }),
      el('button', {
        class: 'btn btn-sm btn-danger',
        type: 'button',
        text: t('retry'),
        onclick: function () {
          poller.now();
        },
      }),
    ]);
    alertBar.hidden = false;
  }

  function showEmpty() {
    if (emptyNode || Object.keys(drawn).length) return;
    emptyNode = TT.stateBox({
      icon: 'chat',
      title: t('chat_empty_title'),
      body: t('chat_empty_body'),
      actions: [{ label: t('demo_seed'), onClick: seedFromEmpty }],
    });
    thread.appendChild(emptyNode);
  }

  function seedFromEmpty(event) {
    TT.busy(event.currentTarget, TT.post('/api/dev/seed'))
      .then(function () {
        TT.toast(t('demo_seed_done'), 'ok');
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function addMessages(items) {
    var stick = pinned || !loadedOnce;
    var added = 0;
    items.forEach(function (msg) {
      if (drawn[msg.id]) return;
      if (emptyNode) {
        thread.removeChild(emptyNode);
        emptyNode = null;
      }
      var node = draw(msg);
      drawn[msg.id] = node;
      // One time per run: messages from the same side in the same minute share the last one's time.
      if (latest && latestNode && latest.sender === msg.sender && String(latest.created_at).slice(0, 16) === String(msg.created_at).slice(0, 16)) {
        latestNode.classList.add('is-run');
      }
      latestNode = node;
      if (thinking && thinking.parentNode === thread) thread.insertBefore(node, thinking);
      else thread.appendChild(node);
      if (Number(msg.id) > lastId) lastId = Number(msg.id);
      latest = msg;
      added += 1;
    });
    if (added) {
      setQuick(latest);
      if (stick) scrollDown();
    }
  }

  // Approval statuses can change after the message was sent (decided elsewhere,
  // or expired), so every few polls the whole thread is checked again.
  function reconcile() {
    return TT.get('/api/chat/messages?after=0').then(function (data) {
      (data.items || []).forEach(function (msg) {
        if (msg.kind !== 'approval' || !msg.payload) return;
        var entry = approvals[msg.payload.action_id];
        if (entry && !entry.sending && entry.payload.status !== msg.payload.status) {
          entry.payload.status = msg.payload.status;
          paintApproval(entry);
        }
      });
    });
  }

  function fetchNew() {
    pollCount += 1;
    return TT.get('/api/chat/messages?after=' + lastId)
      .then(function (data) {
        alertBar.hidden = true;
        var wasConsented = consented;
        consented = !!(data.worker && data.worker.consented);
        maybeShowHint();
        addMessages(data.items || []);
        if (wasConsented !== consented) setQuick(latest);
        if (!loadedOnce) {
          loadedOnce = true;
          showEmpty();
          scrollDown();
          if (deepLink) {
            sendAction(deepLink);
            deepLink = null;
          }
        }
        if (pollCount % 10 === 0 && Object.keys(approvals).length) return reconcile();
      })
      .catch(function (err) {
        showAlert(err);
      });
  }

  var poller = TT.poll(fetchNew, POLL_MS);

  // ---------- Composer ----------

  function localLine(text, tone) {
    var node = el('div', { class: 'statusline' + (tone === 'error' ? ' is-error' : '') }, [
      tone === 'error' ? TT.icon('alert') : el('span', { class: 'spinner', 'aria-hidden': 'true' }),
      el('span', { text: text }),
    ]);
    thread.appendChild(node);
    scrollDown();
    return node;
  }

  function sendText() {
    var text = input.value.trim();
    if (!text) return;
    input.value = '';
    autosize();
    // The server stores the message before any model is asked, so it can be shown at once.
    var early = setTimeout(function () {
      poller.now();
      if (!thinking) thinking = localLine(t('chat_thinking'));
    }, 350);
    function settle() {
      clearTimeout(early);
      if (thinking && thinking.parentNode) thinking.parentNode.removeChild(thinking);
      thinking = null;
    }
    TT.post('/api/chat/send', { text: text })
      .then(function () {
        settle();
        poller.now();
      })
      .catch(function (err) {
        settle();
        // Put the words back so nothing the owner typed is lost.
        if (!input.value) input.value = text;
        autosize();
        TT.toast(err.message, 'error');
      });
  }

  function uploadFile(file) {
    var line = localLine(t('chat_sending_file', { name: file.name }));
    var body = new FormData();
    body.append('file', file, file.name);
    TT.api('POST', '/api/chat/upload', body)
      .then(function () {
        if (line.parentNode) line.parentNode.removeChild(line);
        poller.now();
      })
      .catch(function (err) {
        if (line.parentNode) line.parentNode.removeChild(line);
        var failed = localLine(t('chat_file_failed', { name: file.name }) + ' ' + err.message, 'error');
        failed.appendChild(
          el('button', {
            class: 'btn btn-sm btn-danger',
            type: 'button',
            text: t('retry'),
            onclick: function () {
              if (failed.parentNode) failed.parentNode.removeChild(failed);
              uploadFile(file);
            },
          })
        );
      });
  }

  function uploadAll(list) {
    Array.prototype.forEach.call(list || [], uploadFile);
  }

  function autosize() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight + 4, 120) + 'px';
    syncComposerButtons();
  }

  // ---------- Mic: a voice note, sent like a file and transcribed on the server ----------

  // Only the chat page has the mic (/line keeps LINE's own composer).
  var canRecord = !!(micBtn && sendBtn && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);

  // The mic shows while the box is empty; once there is text it becomes send.
  function syncComposerButtons() {
    if (!micBtn || !sendBtn) return;
    var showMic = canRecord && (!!recording || !input.value.trim());
    micBtn.hidden = !showMic;
    sendBtn.hidden = showMic;
  }

  function setRecordingUi(on) {
    form.classList.toggle('is-recording', on);
    micBtn.classList.toggle('is-recording', on);
    var label = t(on ? 'composer_mic_stop' : 'composer_mic');
    micBtn.setAttribute('aria-label', label);
    micBtn.title = label;
    input.disabled = on;
    input.placeholder = on ? t('composer_recording') : t('chat_placeholder');
    syncComposerButtons();
    updateLiveStatus();
  }

  function audioType() {
    var types = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
    for (var i = 0; i < types.length; i++) {
      if (window.MediaRecorder.isTypeSupported && window.MediaRecorder.isTypeSupported(types[i])) return types[i];
    }
    return '';
  }

  var micStarting = false; // true while the browser asks for the microphone

  function releaseStream(stream) {
    stream.getTracks().forEach(function (track) {
      track.stop();
    });
  }

  function startRecording() {
    if (micStarting || recording) return; // a second tap during the permission prompt
    micStarting = true;
    navigator.mediaDevices
      .getUserMedia({ audio: true })
      .then(
        function (stream) {
          micStarting = false;
          var type = audioType();
          var recorder;
          var chunks = [];
          try {
            recorder = type ? new window.MediaRecorder(stream, { mimeType: type }) : new window.MediaRecorder(stream);
            recorder.addEventListener('dataavailable', function (event) {
              if (event.data && event.data.size) chunks.push(event.data);
            });
            recorder.addEventListener('error', function () {
              releaseStream(stream);
              recording = null;
              setRecordingUi(false);
              TT.toast(t('mic_failed'), 'error');
            });
            recorder.addEventListener('stop', function () {
              releaseStream(stream);
              recording = null;
              setRecordingUi(false);
              var mime = (recorder.mimeType || type || 'audio/webm').split(';')[0];
              var blob = new Blob(chunks, { type: mime });
              if (!blob.size) return;
              var ext = mime.indexOf('mp4') !== -1 ? 'm4a' : mime.indexOf('ogg') !== -1 ? 'ogg' : 'webm';
              uploadFile(new File([blob], t('voice_note_name') + '.' + ext, { type: mime }));
            });
            recorder.start();
          } catch (err) {
            // The microphone opened but this browser could not record: let it go.
            releaseStream(stream);
            recording = null;
            setRecordingUi(false);
            TT.toast(t('mic_failed'), 'error');
            return;
          }
          recording = { recorder: recorder };
          setRecordingUi(true);
        },
        function () {
          micStarting = false;
          TT.toast(t('mic_denied'), 'error');
        }
      );
  }

  if (micBtn) {
    micBtn.addEventListener('click', function () {
      if (!recording) {
        startRecording();
        return;
      }
      // A second tap between stop() and the stop event finds it already inactive.
      if (recording.recorder.state === 'recording') recording.recorder.stop();
    });
  }
  syncComposerButtons();

  // /line keeps a plain attach button; on the chat page, adding a file is in the + sheet.
  var attachBtn = document.getElementById('composer-attach');
  if (attachBtn) {
    attachBtn.addEventListener('click', function () {
      fileInput.click();
    });
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    sendText();
  });
  input.addEventListener('input', autosize);
  input.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendText();
    }
  });
  fileInput.addEventListener('change', function () {
    uploadAll(fileInput.files);
    fileInput.value = '';
  });

  // Dropping a file anywhere on the conversation sends it too.
  ['dragenter', 'dragover'].forEach(function (name) {
    thread.addEventListener(name, function (event) {
      event.preventDefault();
      thread.classList.add('is-drop');
    });
  });
  ['dragleave', 'drop'].forEach(function (name) {
    thread.addEventListener(name, function (event) {
      event.preventDefault();
      thread.classList.remove('is-drop');
    });
  });
  thread.addEventListener('drop', function (event) {
    if (event.dataTransfer) uploadAll(event.dataTransfer.files);
  });

  // ---------- Demo controls (simulated) ----------

  var demoPanel = document.getElementById('demo');
  var demoToggle = document.getElementById('demo-toggle');
  var driverNode = document.getElementById('demo-driver');

  function setDemoOpen(open) {
    demoPanel.hidden = !open;
    demoToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) refreshDriver();
  }
  demoToggle.addEventListener('click', function () {
    setDemoOpen(demoPanel.hidden);
  });

  // Who is answering in this chat: an OpenAI model, or the built-in rules.
  function refreshDriver() {
    return TT.get('/api/ai/status')
      .then(function (status) {
        var model = status.driver === 'model';
        TT.fill(driverNode, [
          TT.icon('spark', 'icon-sm'),
          el('span', { text: model ? t('demo_driver_model', { model: status.model }) : t('demo_driver_rules') }),
          model ? el('button', { class: 'demo-link', type: 'button', text: t('demo_probe'), onclick: probeModel }) : null,
          model && status.last_error ? el('span', { class: 'demo-driver-error', text: t('demo_driver_error', { error: status.last_error }) }) : null,
        ]);
      })
      .catch(function (err) {
        driverNode.textContent = err.message;
      });
  }

  function probeModel(event) {
    TT.busy(event.currentTarget, TT.post('/api/ai/probe'))
      .then(function (res) {
        if (res.ok) TT.toast(t('demo_probe_ok', { model: res.model }), 'ok');
        else TT.toast(t('demo_probe_failed') + ' ' + res.error, 'error');
        refreshDriver();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function refreshClock() {
    return TT.get('/api/dev/clock')
      .then(function (clock) {
        var now = new Date(clock.now).getTime();
        if (!isNaN(now)) clockOffsetMs = now - Date.now();
        TT.fill(clockNode, [
          el('span', { text: t('demo_clock', { time: TT.fmtWall(clock.now_bkk) }) }),
          clock.quiet_hours ? [el('br'), el('span', { text: t('demo_quiet_hours') })] : null,
        ]);
      })
      .catch(function () {
        clockNode.textContent = t('demo_clock_unavailable');
      });
  }
  TT.poll(refreshClock, 10000);

  var CONTROLS = {
    pay: function () {
      return TT.post('/api/dev/simulate-payment').then(function (res) {
        var amount = res && res.line ? res.line.amount_thb : null;
        return amount !== null ? t('demo_pay_done', { amount: TT.baht(amount) }) : t('demo_done');
      });
    },
    evening: function () {
      return runJob('evening_checkin');
    },
    morning: function () {
      return runJob('morning_brief');
    },
    weekly: function () {
      return runJob('weekly_brief');
    },
    day: function () {
      return TT.post('/api/dev/advance-time', { days: 1 }).then(function (res) {
        return t('demo_day_done', { time: TT.fmtWall(res.now_bkk) });
      });
    },
    seed: function () {
      return TT.post('/api/dev/seed').then(function () {
        setDemoOpen(false); // back to the conversation, where the data now shows
        return t('demo_seed_done');
      });
    },
    reset: function () {
      return TT.post('/api/dev/reset').then(function () {
        // The conversation is gone on the server, so start the page afresh.
        window.location.reload();
        return t('demo_reset_done');
      });
    },
  };

  function runJob(job) {
    return TT.post('/api/dev/run-job', { job: job }).then(function (res) {
      return t('demo_job_done', { n: res && typeof res.sent === 'number' ? res.sent : 0 });
    });
  }

  function runControl(button) {
    var fn = CONTROLS[button.getAttribute('data-control')];
    if (!fn) return;
    button.classList.add('is-busy');
    fn()
      .then(function (message) {
        TT.toast(message, 'ok');
        poller.now();
        refreshClock();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      })
      .then(function () {
        button.classList.remove('is-busy');
      });
  }

  Array.prototype.forEach.call(document.querySelectorAll('[data-control]'), function (button) {
    if (button.getAttribute('data-control') === 'reset') TT.confirmTap(button, runControl);
    else
      button.addEventListener('click', function () {
        runControl(button);
      });
  });
})();
