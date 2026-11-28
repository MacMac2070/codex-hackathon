/* Ruam: /memory. What the assistant remembers about its owner: every note can be
   read and deleted here, and the owner can teach it directly. */
(function () {
  'use strict';

  var TT = window.TT;
  var el = TT.el;
  var t = TT.t;

  var notesNode = document.getElementById('memory-notes');
  var correctionsNode = document.getElementById('memory-corrections');
  var form = document.getElementById('memory-add');
  var input = document.getElementById('memory-text');
  var lastJson = null;

  function row(note) {
    var who = note.source === 'owner' ? t('memory_by_owner') : t('memory_by_ai');
    var kind = t('memory_kind_' + note.kind);
    return el('li', { class: 'ledger-row' }, [
      el('div', { class: 'what' }, [
        el('strong', { text: note.text }),
        el('span', { class: 'muted', text: [kind, who, TT.fmtDateTime(note.updated_at)].join(' · ') }),
        note.from_text ? el('span', { class: 'muted', text: t('memory_from', { text: note.from_text }) }) : null,
      ]),
      el('span', {}),
      el('button', {
        class: 'btn btn-quiet btn-sm',
        type: 'button',
        'aria-label': t('memory_forget'),
        title: t('memory_forget'),
        onclick: function (event) {
          TT.busy(event.currentTarget, TT.api('DELETE', '/api/memory/' + encodeURIComponent(note.id)))
            .then(function () {
              TT.toast(t('memory_forgotten'), 'ok');
              return load();
            })
            .catch(function (err) {
              TT.toast(err.message, 'error');
            });
        },
      }, TT.icon('x', 'icon-sm')),
    ]);
  }

  function list(node, items, empty) {
    TT.fill(node, items.length ? items.map(row) : [el('li', { class: 'muted small', text: empty })]);
  }

  function load() {
    return TT.get('/api/memory')
      .then(function (data) {
        var json = JSON.stringify(data.items);
        if (json === lastJson) return; // nothing new: leave the page as it is
        lastJson = json;
        var items = data.items || [];
        list(notesNode, items.filter(function (n) { return n.kind !== 'correction'; }), t('memory_empty'));
        list(correctionsNode, items.filter(function (n) { return n.kind === 'correction'; }), t('memory_corrections_empty'));
      })
      .catch(function (err) {
        TT.showError(notesNode, err, load);
      });
  }

  form.addEventListener('submit', function (event) {
    event.preventDefault();
    var text = input.value.trim();
    if (!text) {
      input.focus();
      return;
    }
    TT.post('/api/memory', { text: text, kind: 'fact' })
      .then(function () {
        input.value = '';
        TT.toast(t('memory_saved'), 'ok');
        return load();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  });

  TT.confirmTap(document.getElementById('memory-clear'), function (button) {
    TT.busy(button, TT.api('DELETE', '/api/memory'))
      .then(function () {
        TT.toast(t('memory_cleared'), 'ok');
        return load();
      })
      .catch(function (err) {
        TT.toast(err.message, 'error');
      });
  });

  TT.showLoading(notesNode, 2);
  TT.poll(load, 4000); // notes the model writes in the chat appear here by themselves
})();
