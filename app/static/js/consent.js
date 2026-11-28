/* TangTua AI: /consent. One tap creates a share link (30 days by default) and
   copies it. Existing links show who looked and can be revoked in one tap. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var form = document.getElementById('share-form');
  var recipient = document.getElementById('recipient');
  var created = document.getElementById('created');
  var listNode = document.getElementById('links');
  var days = 30;
  var lastJson = null;

  // ---------- Choices (all optional: the defaults already work) ----------

  Array.prototype.forEach.call(document.querySelectorAll('[data-recipient]'), function (chip) {
    chip.addEventListener('click', function () {
      recipient.value = chip.getAttribute('data-recipient');
    });
  });

  var dayChips = document.querySelectorAll('[data-days]');
  Array.prototype.forEach.call(dayChips, function (chip) {
    chip.addEventListener('click', function () {
      days = Number(chip.getAttribute('data-days'));
      Array.prototype.forEach.call(dayChips, function (other) {
        other.setAttribute('aria-pressed', other === chip ? 'true' : 'false');
      });
    });
  });

  // ---------- Create ----------

  // The server builds the link from BASE_URL. If that is still a local default
  // (localhost on another port) while this page is open somewhere else, the
  // address this page was opened on is the one that works.
  function shareUrl(res) {
    var here = window.location.origin + '/share/' + res.token;
    try {
      var given = new URL(res.url);
      var local = given.hostname === '127.0.0.1' || given.hostname === 'localhost';
      return local && given.origin !== window.location.origin ? here : res.url;
    } catch (err) {
      return here;
    }
  }

  function showCreated(res, name, copied) {
    var link = shareUrl(res);
    var localPath = TT.url('/share/' + encodeURIComponent(res.token));
    var copyButton = el('button', {
      class: 'btn btn-sm',
      type: 'button',
      onclick: function () {
        TT.copy(link).then(function (ok) {
          TT.toast(ok ? t('consent_copied') : t('consent_copy_failed'), ok ? 'ok' : 'error');
        });
      },
    }, [TT.icon('copy', 'icon-sm'), t('consent_copy_again')]);
    TT.fill(created, el('div', { class: 'linkbox', role: 'status' }, [
      el('strong', {}, [copied ? t('consent_created_copied', { name: name }) : t('consent_created', { name: name })]),
      el('code', { text: link }),
      el('span', { class: 'small', text: t('consent_expires', { when: TT.fmtDateTime(res.expires_at) }) }),
      el('div', { class: 'row wrap' }, [
        copyButton,
        el('a', { class: 'btn btn-sm btn-2', href: localPath, target: '_blank', rel: 'noopener' }, [TT.icon('eye', 'icon-sm'), t('consent_preview')]),
      ]),
    ]));
    created.hidden = false;
    created.scrollIntoView({ block: 'nearest' });
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var name = recipient.value.trim() || t('consent_recipient_default');
    var button = form.querySelector('button[type="submit"]');
    TT.busy(button, TT.post('/api/share', { recipient_name: name, expires_in_days: days }))
      .then(function (res) {
        return TT.copy(shareUrl(res)).then(function (copied) {
          showCreated(res, name, copied);
          if (copied) TT.toast(t('consent_copied'), 'ok');
          poller.now();
        });
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  });

  // ---------- Existing links ----------

  var STATUS_TONE = { active: 'ok', expired: 'warn', revoked: 'danger' };

  function revoke(item, button) {
    TT.busy(button, TT.post('/api/share/' + encodeURIComponent(item.id) + '/revoke'))
      .then(function () {
        TT.toast(t('consent_revoked_done'), 'ok');
        poller.now();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  }

  function linkCard(item) {
    var views = item.access_log || [];
    var status = STATUS_TONE[item.status] ? item.status : 'active';
    return el('li', { class: 'card share-item' }, [
      el('div', { class: 'row between wrap' }, [
        el('span', { class: 'who', text: item.recipient_name || '-' }),
        el('span', { class: 'pill pill-' + STATUS_TONE[status], text: t('share_status_' + status) }),
      ]),
      el('dl', { class: 'kv' }, [
        el('div', {}, [el('dt', { text: t('share_created') }), el('dd', { text: TT.fmtDateTime(item.created_at) })]),
        item.revoked_at
          ? el('div', {}, [el('dt', { text: t('share_revoked_at') }), el('dd', { text: TT.fmtDateTime(item.revoked_at) })])
          : el('div', {}, [el('dt', { text: t('share_expires') }), el('dd', { text: TT.fmtDateTime(item.expires_at) })]),
        el('div', {}, [el('dt', { text: t('share_link_end') }), el('dd', { class: 'num', text: '…' + (item.token_hint || '') })]),
      ]),
      views.length
        ? el('details', { class: 'fold' }, [
            el('summary', {}, [TT.icon('eye', 'icon-sm'), t('share_views', { n: views.length })]),
            el('ul', { class: 'fold-body views' }, views.map(function (view) {
              return el('li', {}, [TT.icon('clock', 'icon-sm'), TT.fmtDateTime(view.viewed_at)]);
            })),
          ])
        : el('p', { class: 'muted small', text: t('share_no_views') }),
      status === 'active'
        ? el('button', {
            class: 'btn btn-danger btn-sm',
            type: 'button',
            onclick: function (event) {
              revoke(item, event.currentTarget);
            },
          }, [TT.icon('x', 'icon-sm'), t('share_revoke')])
        : null,
    ]);
  }

  function openFolds() {
    var open = {};
    Array.prototype.forEach.call(listNode.querySelectorAll('li.share-item'), function (li, index) {
      var fold = li.querySelector('details');
      if (fold && fold.open) open[index] = true;
    });
    return open;
  }

  function load() {
    return TT.get('/api/share')
      .then(function (data) {
        var items = data.items || [];
        var json = JSON.stringify(items);
        if (json === lastJson) return;
        var open = lastJson === null ? {} : openFolds();
        lastJson = json;
        if (!items.length) {
          TT.fill(listNode, TT.stateBox({ icon: 'link', title: t('share_empty_title'), body: t('share_empty_body') }));
          return;
        }
        TT.fill(listNode, el('ul', { class: 'stack' }, items.map(linkCard)));
        Array.prototype.forEach.call(listNode.querySelectorAll('li.share-item'), function (li, index) {
          var fold = li.querySelector('details');
          if (fold && open[index]) fold.open = true;
        });
      })
      .catch(function (err) {
        if (lastJson !== null) return;
        TT.showError(listNode, err, function () {
          TT.showLoading(listNode, 2);
          poller.now();
        });
      });
  }

  TT.showLoading(listNode, 2);
  var poller = TT.poll(load, 5000);
})();
