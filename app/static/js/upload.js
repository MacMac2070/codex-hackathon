/* TangTua AI: /upload. One drop zone for any file (the type is detected by the
   server), a live evidence list, and an optional self-declared line. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var zone = document.getElementById('dropzone');
  var fileInput = document.getElementById('file-input');
  var listNode = document.getElementById('evidence');
  var noteNode = document.getElementById('passport-note');
  var form = document.getElementById('declare-form');
  var monthSelect = document.getElementById('declare-month');
  var formError = document.getElementById('declare-error');

  var FAST_MS = 2000;
  var SLOW_MS = 10000;
  var LOCAL_WAIT_MS = 30000;

  var pending = []; // uploads accepted by the server but not yet in its list
  var failed = []; // uploads that did not go through, kept so they can be retried
  var serverItems = null;
  var wasProcessing = false;
  var poller = null;
  var speed = 0;

  function isProcessing() {
    var now = Date.now();
    var local = pending.some(function (p) {
      return now - p.sentAt < LOCAL_WAIT_MS;
    });
    var remote = (serverItems || []).some(function (item) {
      return item.status === 'processing';
    });
    return local || remote;
  }

  function statusPill(status) {
    if (status === 'processing') return el('span', { class: 'pill pill-info' }, [el('span', { class: 'spinner', 'aria-hidden': 'true' }), t('evi_processing')]);
    if (status === 'failed') return el('span', { class: 'pill pill-danger' }, [TT.icon('alert', 'icon-sm'), t('evi_failed')]);
    return el('span', { class: 'pill pill-ok' }, [TT.icon('check', 'icon-sm'), t('evi_done')]);
  }

  function evidenceCard(item) {
    var meta = [];
    if (item.source_name) meta.push(item.source_name);
    if (item.source_type) meta.push(t('evi_detected', { type: t('src_' + item.source_type) }));
    var period = item.period_start || item.period_end ? t('trail_period_range', { from: TT.fmtDate(item.period_start), to: TT.fmtDate(item.period_end) }) : '';
    var flags = item.flags || [];
    if (item.error) console.warn('Evidence ' + item.id + ' failed:', item.error);
    return el('li', { class: 'evi' }, [
      TT.icon('file'),
      el('div', { class: 'grow' }, [
        el('div', { class: 'name', text: item.filename || t('chat_file') }),
        meta.length ? el('div', { class: 'meta', text: meta.join(' · ') }) : null,
        period ? el('div', { class: 'meta', text: period }) : null,
        item.uploaded_at ? el('div', { class: 'meta', text: t('evi_uploaded', { when: TT.fmtDateTime(item.uploaded_at) }) }) : null,
      ]),
      el('div', { class: 'tags' }, [
        statusPill(item.status),
        item.status === 'done' && typeof item.line_count === 'number' ? el('span', { class: 'pill', text: t('evi_lines', { n: item.line_count }) }) : null,
        item.used_fallback ? el('span', { class: 'pill pill-warn', text: t('evi_fallback') }) : null,
        flags.map(function (flag) {
          return el('span', { class: 'pill pill-danger', text: TT.flagLabel(flag) });
        }),
      ]),
      item.status === 'failed' ? el('div', { class: 'extra note note-danger' }, [TT.icon('alert'), el('span', { text: t('evi_failed_help') })]) : null,
      flags.length ? el('div', { class: 'extra note note-warn' }, [TT.icon('alert'), el('span', { text: t('evi_flag_help') })]) : null,
      item.local_slow ? el('div', { class: 'extra muted small', text: t('evi_local_slow') }) : null,
    ]);
  }

  function failedCard(entry) {
    return el('li', { class: 'evi' }, [
      TT.icon('alert'),
      el('div', { class: 'grow' }, [el('div', { class: 'name', text: entry.file.name }), el('div', { class: 'meta', text: entry.message })]),
      el('div', { class: 'tags' }, [
        el('span', { class: 'pill pill-danger', text: t('evi_not_sent') }),
        el('button', {
          class: 'btn btn-sm btn-2',
          type: 'button',
          text: t('retry'),
          onclick: function () {
            failed.splice(failed.indexOf(entry), 1);
            send(entry.file);
          },
        }),
      ]),
    ]);
  }

  function render() {
    if (serverItems === null && !pending.length && !failed.length) return;
    var known = {};
    (serverItems || []).forEach(function (item) {
      known[item.id] = true;
    });
    pending = pending.filter(function (p) {
      return !known[p.id];
    });
    var now = Date.now();
    var cards = failed.map(failedCard).concat(
      pending.map(function (p) {
        return evidenceCard({ id: p.id, filename: p.filename, status: 'processing', local_slow: now - p.sentAt >= LOCAL_WAIT_MS });
      }),
      (serverItems || []).map(evidenceCard)
    );
    if (!cards.length) {
      TT.fill(listNode, TT.stateBox({ icon: 'upload', title: t('evi_empty_title'), body: t('evi_empty_body') }));
      return;
    }
    TT.fill(listNode, el('ul', { class: 'stack' }, cards));
  }

  function refreshPassport() {
    return TT.get('/api/passport')
      .then(function (passport) {
        var lines = (passport.lines || []).length;
        if (!lines) {
          noteNode.hidden = true;
          return;
        }
        var total = passport.summary ? passport.summary.counted_total_thb : null;
        TT.fill(noteNode, [
          TT.icon('check'),
          el('div', { class: 'grow' }, [
            el('strong', { text: t('upload_passport_ready', { n: lines, total: TT.baht(total) }) }),
            el('div', {}, el('a', { class: 'tap-link', href: TT.url('/passport'), text: t('open_passport') })),
          ]),
        ]);
        noteNode.hidden = false;
      })
      .catch(function (err) {
        TT.fill(noteNode, [TT.icon('alert'), el('span', { text: t('upload_passport_failed') + ' ' + err.message })]);
        noteNode.hidden = false;
      });
  }

  function setSpeed(ms) {
    if (speed === ms && poller) return;
    speed = ms;
    if (poller) poller.stop();
    poller = TT.poll(tick, ms);
  }

  function tick() {
    return TT.get('/api/evidence')
      .then(function (data) {
        serverItems = data.items || [];
        render();
        var busy = isProcessing();
        if (wasProcessing && !busy) refreshPassport();
        wasProcessing = busy;
        // Fast while something is being read, slow otherwise (files can also arrive from the chat).
        var want = busy ? FAST_MS : SLOW_MS;
        if (want !== speed) setTimeout(function () { setSpeed(want); }, 0);
      })
      .catch(function (err) {
        if (serverItems === null && !pending.length && !failed.length) {
          TT.showError(listNode, err, function () {
            TT.showLoading(listNode, 2);
            poller.now();
          });
        } else {
          render();
        }
      });
  }

  function send(file) {
    var body = new FormData();
    body.append('file', file, file.name);
    var entry = { id: 'local-' + Date.now() + '-' + Math.random(), filename: file.name, sentAt: Date.now() };
    pending.unshift(entry);
    wasProcessing = true;
    render();
    TT.api('POST', '/api/evidence', body)
      .then(function (res) {
        entry.id = res.evidence_id || entry.id;
        entry.sentAt = Date.now();
        setSpeed(FAST_MS);
        poller.now();
      })
      .catch(function (err) {
        pending.splice(pending.indexOf(entry), 1);
        failed.unshift({ file: file, message: err.message });
        render();
      });
  }

  function sendAll(files) {
    Array.prototype.forEach.call(files || [], send);
  }

  zone.addEventListener('click', function () {
    fileInput.click();
  });
  fileInput.addEventListener('change', function () {
    sendAll(fileInput.files);
    fileInput.value = '';
  });
  ['dragenter', 'dragover'].forEach(function (name) {
    zone.addEventListener(name, function (event) {
      event.preventDefault();
      zone.classList.add('is-over');
    });
  });
  ['dragleave', 'drop'].forEach(function (name) {
    zone.addEventListener(name, function (event) {
      event.preventDefault();
      zone.classList.remove('is-over');
    });
  });
  zone.addEventListener('drop', function (event) {
    if (event.dataTransfer) sendAll(event.dataTransfer.files);
  });

  // ---------- Self-declared line (optional) ----------

  (function fillMonths() {
    var now = new Date();
    for (var i = 0; i < 12; i += 1) {
      var d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() - i, 1));
      var ym = d.getUTCFullYear() + '-' + ('0' + (d.getUTCMonth() + 1)).slice(-2);
      monthSelect.appendChild(el('option', { value: ym, text: TT.fmtMonth(ym) }));
    }
  })();

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var labelInput = document.getElementById('declare-label');
    var amountInput = document.getElementById('declare-amount');
    var label = labelInput.value.trim();
    var amount = Math.round(Number(amountInput.value));
    labelInput.classList.toggle('is-bad', !label);
    amountInput.classList.toggle('is-bad', !(amount > 0));
    if (!label || !(amount > 0)) {
      formError.textContent = t('declare_invalid');
      formError.hidden = false;
      (label ? amountInput : labelInput).focus();
      return;
    }
    formError.hidden = true;
    var button = form.querySelector('button[type="submit"]');
    TT.busy(button, TT.post('/api/lines/self-declared', { label: label, amount_thb: amount, month: monthSelect.value }))
      .then(function () {
        labelInput.value = '';
        amountInput.value = '';
        TT.toast(t('declare_done'), 'ok');
        refreshPassport();
      })
      .catch(function (err) {
        formError.textContent = err.message;
        formError.hidden = false;
      });
  });

  TT.showLoading(listNode, 2);
  setSpeed(FAST_MS);
  refreshPassport();
})();
