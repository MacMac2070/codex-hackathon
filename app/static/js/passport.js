/* TangTua AI: /passport, the owner's view. Keeps itself up to date (no refresh
   button) and opens the source trail for any line. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;
  var PV = TT.pv;

  var root = document.getElementById('passport-root');
  var REFRESH_MS = 5000;
  var lastJson = null;
  var hashHandled = false;
  var sigNode = null;
  var docsNode = null;

  function seed(event) {
    TT.busy(event.currentTarget, TT.post('/api/dev/seed'))
      .then(function () {
        TT.toast(t('demo_seed_done'), 'ok');
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function emptyState() {
    return TT.stateBox({
      icon: 'passport',
      title: t('passport_empty_title'),
      body: t('passport_empty_body'),
      actions: [
        { label: t('passport_empty_chat'), href: TT.url('/chat') },
        { label: t('demo_seed_simulated'), onClick: seed, kind: '2' },
      ],
    });
  }

  function section(titleKey, hintKey, body) {
    return el('section', { class: 'section' }, [
      el('div', { class: 'section-head' }, [el('h2', { text: t(titleKey) })]),
      hintKey ? el('p', { class: 'muted small', text: t(hintKey) }) : null,
      body,
    ]);
  }

  function reviewPrompt(passport) {
    var count = (passport.lines || []).filter(PV.needsReview).length;
    if (!count) return null;
    return el('a', { class: 'note note-warn', href: TT.url('/review'), style: 'text-decoration:none' }, [
      TT.icon('edit'),
      el('span', { class: 'grow' }, [el('strong', { text: t('passport_review_prompt', { n: count }) }), ' ', el('u', { text: t('passport_review_link') })]),
    ]);
  }

  // ---------- Signature ----------

  function paintSignature(passport) {
    var integrity = passport.integrity;
    if (!integrity || !integrity.passport_id) {
      TT.fill(sigNode, el('div', { class: 'sig is-none' }, [TT.icon('info'), el('div', {}, [el('strong', { text: t('sig_none') }), el('div', { class: 'muted small', text: t('sig_none_body') })])]));
      return;
    }
    var verifyHref = TT.url('/verify/' + encodeURIComponent(integrity.passport_id));
    var status = el('div', { class: 'muted small', text: t('sig_checking') });
    var box = el('div', { class: 'sig' }, [
      TT.icon('shield'),
      el('div', { class: 'grow stack', style: 'gap:4px' }, [
        el('strong', { text: t('sig_signed', { when: TT.fmtDateTime(integrity.signed_at) }) }),
        status,
        el('div', { class: 'xs muted', text: t('sig_id', { id: integrity.passport_id }) }),
        el('div', {}, el('a', { class: 'tap-link', href: verifyHref, text: t('sig_open_verify') })),
      ]),
    ]);
    TT.fill(sigNode, box);
    TT.get('/api/verify/' + encodeURIComponent(integrity.passport_id))
      .then(function (res) {
        box.classList.toggle('is-bad', !res.valid);
        box.replaceChild(TT.icon(res.valid ? 'shield' : 'shield-x'), box.firstChild);
        status.className = 'small';
        status.style.color = res.valid ? 'var(--ok)' : 'var(--danger)';
        status.style.fontWeight = '700';
        status.textContent = res.valid ? t('sig_valid') : t('sig_invalid');
      })
      .catch(function (err) {
        status.textContent = t('sig_unavailable') + ' ' + err.message;
      });
  }

  // ---------- Monthly statements ----------

  function loadStatements() {
    TT.get('/api/statements')
      .then(function (data) {
        var items = data.items || [];
        if (!items.length) {
          TT.fill(docsNode, el('p', { class: 'muted', text: t('statements_empty') }));
          return;
        }
        TT.fill(
          docsNode,
          el('div', { class: 'doc-list' }, items.map(function (item) {
            return el('a', { href: item.url, target: '_blank', rel: 'noopener' }, [
              TT.icon('download'),
              el('span', { class: 'grow' }, [
                t('statement_for', { month: TT.fmtMonth(item.month) }),
                item.in_progress ? [' ', el('span', { class: 'pill pill-info', text: t('month_in_progress') })] : null,
              ]),
              el('span', { class: 'num muted small', text: TT.baht(item.counted_thb) }),
            ]);
          }))
        );
      })
      .catch(function (err) {
        TT.fill(docsNode, [
          el('p', { class: 'muted', text: t('statements_failed') + ' ' + err.message }),
          el('button', { class: 'btn btn-sm btn-2', type: 'button', text: t('retry'), onclick: loadStatements }),
        ]);
      });
  }

  // ---------- Page ----------

  function render(passport) {
    if (!(passport.lines || []).length) {
      TT.fill(root, emptyState());
      return;
    }
    var target = null;
    if (!hashHandled && window.location.hash.indexOf('#line-') === 0) {
      var wanted = decodeURIComponent(window.location.hash.slice(6));
      target = (passport.lines || []).filter(function (l) {
        return l.id === wanted;
      })[0];
      if (target) PV.reveal(target);
    }
    sigNode = el('div', { class: 'card' });
    docsNode = el('div', { class: 'stack' }, el('p', { class: 'muted', text: t('loading') }));
    TT.fill(root, [
      PV.header(passport),
      PV.metrics(passport),
      PV.totals(passport),
      reviewPrompt(passport),
      section('passport_months', 'passport_months_hint', PV.months(passport)),
      section('passport_lines', 'passport_lines_hint', PV.lines(passport, { owner: true })),
      section('passport_signature', null, sigNode),
      section('passport_statements', 'passport_statements_hint', docsNode),
      el('a', { class: 'btn btn-block', href: TT.url('/consent') }, [TT.icon('share'), t('passport_share_cta')]),
    ]);
    paintSignature(passport);
    loadStatements();

    // A link from the chat (/passport#line-<id>) opens that line's source trail.
    if (target) {
      hashHandled = true;
      var node = document.getElementById('line-' + target.id);
      if (node) node.scrollIntoView({ block: 'center' });
      PV.openTrail(target, { owner: true });
    }
  }

  // The parts that matter for a redraw. `generated_at` and the signature time move
  // on every request, so they are left out of the comparison.
  function fingerprint(passport) {
    return JSON.stringify([passport.worker, passport.summary, passport.months, passport.lines, passport.integrity ? passport.integrity.passport_id : null]);
  }

  function sheetOpen() {
    return !!document.querySelector('dialog.sheet[open]');
  }

  function load() {
    return TT.get('/api/passport')
      .then(function (passport) {
        var json = fingerprint(passport);
        // Redraw only when something changed, and never under an open source trail.
        if (json === lastJson || (lastJson !== null && sheetOpen())) return;
        lastJson = json;
        render(passport);
      })
      .catch(function (err) {
        if (lastJson !== null) return; // keep showing the last good copy
        TT.showError(root, err, function () {
          TT.showLoading(root, 4);
          poller.now();
        });
      });
  }

  TT.showLoading(root, 4);
  var poller = TT.poll(load, REFRESH_MS);
})();
