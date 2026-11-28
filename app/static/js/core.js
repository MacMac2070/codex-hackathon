/* Ruam: helpers shared by every page. Vanilla JS, no build step.
   Data from the API is always written with textContent, never as HTML. */
(function () {
  'use strict';

  function readJson(id, fallback) {
    var node = document.getElementById(id);
    if (!node) return fallback;
    try {
      return JSON.parse(node.textContent);
    } catch (err) {
      console.error('Could not read #' + id, err);
      return fallback;
    }
  }

  var cfg = readJson('tt-config', {});
  var strings = readJson('tt-i18n', {});
  var icons = readJson('tt-icons', {});

  var TT = (window.TT = window.TT || {});
  TT.cfg = cfg;
  TT.lang = cfg.lang === 'en' ? 'en' : 'th';
  TT.mock = !!cfg.mock;

  // ---------- Text ----------

  // A name stored in the records in English ("Cash sales", "Evening check-in") shown in
  // the page's language. Names the owner typed have no entry and are shown as typed.
  TT.name = function (english) {
    var key = 'name:' + english;
    return Object.prototype.hasOwnProperty.call(strings, key) ? strings[key] : english;
  };

  TT.t = function (key, vars) {
    var text = Object.prototype.hasOwnProperty.call(strings, key) ? strings[key] : key;
    if (vars) {
      Object.keys(vars).forEach(function (name) {
        text = text.split('{' + name + '}').join(String(vars[name]));
      });
      // English plurals are written as "line(s)": one line, two lines.
      if (vars.n !== undefined) text = text.split('(s)').join(Number(vars.n) === 1 ? '' : 's');
    }
    return text;
  };

  // Bilingual API values ({th, en}) shown in the current language.
  TT.pick = function (value) {
    if (value === null || value === undefined) return '';
    if (typeof value === 'string' || typeof value === 'number') return String(value);
    return value[TT.lang] || value.en || value.th || '';
  };

  // Some values come as a plain string plus a bilingual twin (`value` and `value_b`,
  // `label` and `label_b`). The bilingual one wins when it is there.
  TT.pickField = function (obj, name) {
    if (!obj) return '';
    var twin = obj[name + '_b'];
    return twin ? TT.pick(twin) : TT.pick(obj[name]);
  };

  // Internal links keep the mock switch when it is on.
  TT.url = function (path) {
    var carried = cfg.carried || {};
    var keys = Object.keys(carried);
    if (!keys.length) return path;
    var query = keys
      .map(function (k) {
        return encodeURIComponent(k) + '=' + encodeURIComponent(carried[k]);
      })
      .join('&');
    return path + (path.indexOf('?') === -1 ? '?' : '&') + query;
  };

  // ---------- Formatting ----------

  var locale = TT.lang === 'th' ? 'th-TH-u-ca-gregory' : 'en-GB';
  var BKK = 'Asia/Bangkok';

  function fmt(options) {
    try {
      return new Intl.DateTimeFormat(locale, options);
    } catch (err) {
      return new Intl.DateTimeFormat('en-GB', options);
    }
  }

  var fMonth = fmt({ month: 'long', year: 'numeric', timeZone: 'UTC' });
  var fDate = fmt({ day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' });
  var fDay = fmt({ day: '2-digit', month: 'short', timeZone: 'UTC' });
  var fDateTime = fmt({ day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false, timeZone: BKK });
  var fTime = fmt({ hour: '2-digit', minute: '2-digit', hour12: false, timeZone: BKK });

  TT.baht = function (n) {
    if (n === null || n === undefined || isNaN(Number(n))) return '-';
    return '฿' + Math.round(Number(n)).toLocaleString('en-US');
  };
  TT.pct = function (x) {
    if (x === null || x === undefined || isNaN(Number(x))) return '-';
    return Math.round(Number(x) * 100) + '%';
  };
  TT.fmtMonth = function (ym) {
    var m = /^(\d{4})-(\d{2})/.exec(ym || '');
    if (!m) return ym || '-';
    return fMonth.format(new Date(Date.UTC(+m[1], +m[2] - 1, 1)));
  };
  TT.fmtDate = function (ymd) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(ymd || '');
    if (!m) return ymd || '-';
    return fDate.format(new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])));
  };
  // "03 Nov": the date column of a passbook row, where the month heading gives the year.
  TT.fmtDay = function (ymd) {
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(ymd || '');
    if (!m) return ymd || '';
    return fDay.format(new Date(Date.UTC(+m[1], +m[2] - 1, +m[3])));
  };
  TT.fmtDateTime = function (iso) {
    var d = new Date(iso);
    if (!iso || isNaN(d.getTime())) return iso || '-';
    return fDateTime.format(d);
  };
  TT.fmtTime = function (iso) {
    var d = new Date(iso);
    if (!iso || isNaN(d.getTime())) return iso || '';
    return fTime.format(d);
  };
  // A wall-clock string that is already Bangkok time ("2026-11-28T18:02:00+07:00" or
  // "2026-11-28 18:02"): show its own date and time parts without converting.
  TT.fmtWall = function (text) {
    var m = /^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/.exec(text || '');
    if (!m) return text || '-';
    return fDate.format(new Date(Date.UTC(+m[1], +m[2] - 1, +m[3]))) + ' ' + m[4] + ':' + m[5];
  };
  TT.fmtSize = function (bytes) {
    var n = Number(bytes);
    if (!n || isNaN(n)) return '';
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return Math.round(n / 1024) + ' KB';
    return (n / (1024 * 1024)).toFixed(1) + ' MB';
  };

  // ---------- DOM ----------

  var SVG_NS = 'http://www.w3.org/2000/svg';

  function append(node, kids) {
    if (kids === null || kids === undefined || kids === false) return;
    if (Array.isArray(kids)) {
      kids.forEach(function (kid) {
        append(node, kid);
      });
    } else if (kids instanceof Node) {
      node.appendChild(kids);
    } else {
      node.appendChild(document.createTextNode(String(kids)));
    }
  }

  TT.el = function (tag, attrs, kids) {
    var node = document.createElement(tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (name) {
        var value = attrs[name];
        if (value === null || value === undefined || value === false) return;
        if (name === 'class') node.className = value;
        else if (name === 'text') node.textContent = value;
        else if (name.slice(0, 2) === 'on' && typeof value === 'function') node.addEventListener(name.slice(2), value);
        else if (value === true) node.setAttribute(name, '');
        else node.setAttribute(name, value);
      });
    }
    append(node, kids);
    return node;
  };

  // Icons come from the server-side set embedded in the page (trusted markup).
  TT.icon = function (name, cls) {
    var svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('class', ('icon ' + (cls || '')).trim());
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.innerHTML = icons[name] || icons.info || '';
    return svg;
  };

  TT.clear = function (node) {
    while (node.firstChild) node.removeChild(node.firstChild);
    return node;
  };
  TT.fill = function (node, kids) {
    TT.clear(node);
    append(node, kids);
    return node;
  };

  // ---------- API ----------

  function makeError(status, data) {
    var key = 'err_generic';
    if (status === 0) key = 'err_offline';
    else if (status === 404) key = 'err_not_ready';
    else if (status === 410) key = 'err_gone';
    else if (status === 400 || status === 422) key = 'err_check_input';
    else if (status >= 500) key = 'err_server';
    var err = new Error(TT.t(key));
    err.status = status;
    err.detail = data && data.error ? String(data.error) : '';
    return err;
  }

  // Resolves with the JSON body. Rejects with an Error whose message is a short
  // human sentence; the server's own wording is kept in `detail` and logged.
  TT.api = function (method, path, body) {
    var options = { method: method, headers: { Accept: 'application/json' } };
    if (body instanceof FormData) {
      options.body = body;
    } else if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    return fetch(path, options).then(
      function (res) {
        return res.text().then(function (text) {
          var data = null;
          if (text) {
            try {
              data = JSON.parse(text);
            } catch (err) {
              data = null;
            }
          }
          if (!res.ok) {
            var failure = makeError(res.status, data);
            console.warn(method + ' ' + path + ' -> ' + res.status, failure.detail);
            throw failure;
          }
          return data === null ? {} : data;
        });
      },
      function (cause) {
        console.warn(method + ' ' + path + ' failed', cause);
        throw makeError(0, null);
      }
    );
  };
  TT.get = function (path) {
    return TT.api('GET', path);
  };
  TT.post = function (path, body) {
    return TT.api('POST', path, body === undefined ? {} : body);
  };

  // Calls `fn` now and then every `ms`, one call at a time, pausing while the tab
  // is hidden. `fn` shows its own error state; failures never stop the loop.
  TT.poll = function (fn, ms) {
    var timer = null;
    var stopped = false;
    var busy = false;
    function schedule() {
      clearTimeout(timer);
      if (!stopped) timer = setTimeout(tick, ms);
    }
    function tick() {
      if (stopped) return;
      if (document.hidden || busy) return schedule();
      busy = true;
      Promise.resolve()
        .then(fn)
        .catch(function (err) {
          console.warn('poll', err);
        })
        .then(function () {
          busy = false;
          schedule();
        });
    }
    tick();
    return {
      stop: function () {
        stopped = true;
        clearTimeout(timer);
      },
      now: function () {
        clearTimeout(timer);
        tick();
      },
    };
  };

  // ---------- Feedback ----------

  TT.toast = function (text, tone) {
    var host = document.getElementById('tt-toasts');
    if (!host) return;
    var node = TT.el('div', { class: 'toast' + (tone ? ' toast-' + tone : ''), text: text });
    host.appendChild(node);
    setTimeout(function () {
      if (node.parentNode) node.parentNode.removeChild(node);
    }, 4200);
  };

  // A centred message with optional actions: used for empty, missing and error states.
  // opts: { icon, title, body, tone: 'error', actions: [{ label, href, onClick, kind }] }
  TT.stateBox = function (opts) {
    var actions = (opts.actions || []).map(function (a) {
      var cls = 'btn' + (a.kind ? ' btn-' + a.kind : '');
      if (a.href) return TT.el('a', { class: cls, href: a.href }, a.label);
      return TT.el('button', { class: cls, type: 'button', onclick: a.onClick }, a.label);
    });
    return TT.el('div', { class: 'state' + (opts.tone === 'error' ? ' state-error' : ''), role: opts.tone === 'error' ? 'alert' : null }, [
      TT.icon(opts.icon || 'info', 'icon-lg'),
      TT.el('h2', { text: opts.title }),
      opts.body ? TT.el('p', { text: opts.body }) : null,
      actions.length ? TT.el('div', { class: 'actions' }, actions) : null,
    ]);
  };

  TT.showError = function (container, err, retry) {
    TT.fill(
      container,
      TT.stateBox({
        tone: 'error',
        icon: 'alert',
        title: (err && err.message) || TT.t('err_generic'),
        body: TT.t('err_retry_hint'),
        actions: retry ? [{ label: TT.t('retry'), onClick: retry }] : [],
      })
    );
  };

  TT.showLoading = function (container, count) {
    var kids = [];
    for (var i = 0; i < (count || 3); i += 1) kids.push(TT.el('div', { class: 'skeleton', 'aria-hidden': 'true' }));
    kids.push(TT.el('span', { class: 'sr-only', text: TT.t('loading') }));
    TT.fill(container, kids);
  };

  // Disables a button and shows a spinner until the promise settles.
  TT.busy = function (button, promise) {
    button.classList.add('is-busy');
    button.setAttribute('aria-busy', 'true');
    button.disabled = true;
    function done() {
      button.classList.remove('is-busy');
      button.removeAttribute('aria-busy');
      button.disabled = false;
    }
    return promise.then(
      function (value) {
        done();
        return value;
      },
      function (err) {
        done();
        throw err;
      }
    );
  };

  // Destructive buttons ask for a second tap instead of opening a dialog.
  TT.confirmTap = function (button, run) {
    var armed = false;
    var timer = null;
    var label = button.textContent;
    function disarm() {
      armed = false;
      clearTimeout(timer);
      button.classList.remove('is-armed');
      button.textContent = label;
    }
    button.addEventListener('click', function () {
      if (!armed) {
        armed = true;
        button.classList.add('is-armed');
        button.textContent = TT.t('tap_again');
        timer = setTimeout(disarm, 4000);
        return;
      }
      disarm();
      run(button);
    });
  };

  TT.copy = function (text) {
    function fallback() {
      var area = TT.el('textarea', { readonly: true, 'aria-hidden': 'true', style: 'position:fixed;top:0;left:0;opacity:0' });
      area.value = text;
      document.body.appendChild(area);
      area.select();
      var ok = false;
      try {
        ok = document.execCommand('copy');
      } catch (err) {
        ok = false;
      }
      document.body.removeChild(area);
      return ok;
    }
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(
        function () {
          return true;
        },
        function () {
          return fallback();
        }
      );
    }
    return Promise.resolve(fallback());
  };

  // ---------- Tiers and flags ----------

  var TIER_TONE = {
    bank_verified: 'ok',
    payment_verified: 'ok',
    platform_reported: 'info',
    confirmed_estimate: 'warn',
    self_declared: 'neutral',
    flagged: 'danger',
  };
  var TIER_ICON = {
    bank_verified: 'check',
    payment_verified: 'check',
    platform_reported: 'file',
    confirmed_estimate: 'tap',
    self_declared: 'edit',
    flagged: 'alert',
  };
  TT.tierTone = function (tier) {
    return TIER_TONE[tier] || 'neutral';
  };
  TT.tierLabel = function (tier) {
    return TIER_TONE[tier] ? TT.t('tier_' + tier) : String(tier || '');
  };
  TT.tierBadge = function (tier, large) {
    return TT.el('span', { class: 'badge badge-' + TT.tierTone(tier) + (large ? ' badge-lg' : '') }, [
      TT.icon(TIER_ICON[tier] || 'info'),
      TT.tierLabel(tier),
    ]);
  };
  var FLAGS = ['possible_edit', 'duplicate', 'date_mismatch', 'total_mismatch'];
  TT.flagLabel = function (flag) {
    return FLAGS.indexOf(flag) === -1 ? String(flag) : TT.t('flag_' + flag);
  };
})();
