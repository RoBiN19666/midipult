  /* ─────────── главная: закреплённые карточки ─────────── */
  var HOME_PINS_KEY = 'home-pins';
  var HOME_FIXED_CLASS = 'c-home-model';
  var HOME_DEFAULT_PINS = ['h-home-now'];
  var homePinsSaveSeq = 0;

  function normalizeHomePins(items) {
    var out = [];
    if (!Array.isArray(items)) return out;
    items.forEach(function (id) {
      if (typeof id === 'string' && id && out.indexOf(id) < 0 &&
          out.length < 64) {
        out.push(id);
      }
    });
    return out;
  }

  function homePinnedList() {
    var saved = store.get(HOME_PINS_KEY, null);
    if (!Array.isArray(saved)) return HOME_DEFAULT_PINS.slice();
    return normalizeHomePins(saved);
  }

  function saveHomePinned(list) {
    store.set(HOME_PINS_KEY, list);
  }

  function applyHomePins() {
    if (State.tab === 'home') {
      applyHomeVisibility('home');
      loadHomePinnedData();
      if (typeof startBtCardPoll === 'function' &&
          typeof stopBtCardPoll === 'function') {
        if (homeCardVisible('h-bt')) startBtCardPoll();
        else stopBtCardPoll();
      }
    } else {
      updateHomePinButtons();
    }
  }

  function saveHomePinnedToStation(list) {
    var seq = ++homePinsSaveSeq;
    return cgi('home_pins.py', { pins: list }, { timeout: 10000, silent: true })
      .then(function (data) {
        if (seq !== homePinsSaveSeq) return;
        if (data && Array.isArray(data.pins)) {
          store.set(HOME_PINS_KEY, normalizeHomePins(data.pins));
        }
      }).catch(function (err) {
        if (seq !== homePinsSaveSeq) return;
        toast('Главная: ' + err.message, 'bad');
        loadHomePins();
      });
  }

  function loadHomePins() {
    var seq = homePinsSaveSeq;
    return cgi('home_pins.py', {}, { timeout: 10000, silent: true })
      .then(function (data) {
        if (seq !== homePinsSaveSeq) return;
        var pins;
        if (data && Array.isArray(data.pins)) {
          pins = normalizeHomePins(data.pins);
        } else {
          // Первый запуск: переносим локальный выбор (или «Сейчас») на станцию.
          var local = store.get(HOME_PINS_KEY, null);
          pins = Array.isArray(local)
            ? normalizeHomePins(local) : HOME_DEFAULT_PINS.slice();
          saveHomePinnedToStation(pins);
        }
        saveHomePinned(pins);
        applyHomePins();
      }).catch(function () {});
  }

  function homeCardById(id) {
    var cards = document.querySelectorAll('main.grid > .card');
    for (var i = 0; i < cards.length; i++) {
      if (cards[i].dataset.cardId === id) return cards[i];
    }
    return null;
  }

  function isFixedHomeCard(card) {
    return !!card && card.classList.contains(HOME_FIXED_CLASS);
  }

  function homeCardTitle(card) {
    var head = card && card.querySelector('h2');
    if (!head) return 'Пункт';
    var clone = head.cloneNode(true);
    Array.prototype.forEach.call(
      clone.querySelectorAll('.dot,.beta-badge,.exp-badge'), function (node) {
        if (node.parentNode) node.parentNode.removeChild(node);
      });
    return (clone.textContent || '').replace(/\s+/g, ' ').trim() || 'Пункт';
  }

  function homeGroupTitle(group) {
    if (group === 'home') return 'Главная';
    var label = el.tabs && el.tabs.querySelector(
      '.tab[data-tab="' + group + '"] .tab-label');
    return label ? label.textContent.trim() : group;
  }

  // Видна ли конкретная карточка сейчас. Нужна модулям, которые опрашивают
  // данные только на своём разделе (например, Bluetooth).
  function homeCardVisible(id) {
    var card = homeCardById(id);
    if (!card || card.hidden) return false;
    if (isFixedHomeCard(card)) return State.tab === 'home';
    if (State.tab === 'home') return homePinnedList().indexOf(id) >= 0;
    return card.dataset.group === State.tab;
  }

  function updateHomePinButtons() {
    var pinned = homePinnedList();
    Array.prototype.forEach.call(
      document.querySelectorAll('main.grid > .card .card-pin'), function (button) {
        var card = button.closest('.card');
        var on = !!card && pinned.indexOf(card.dataset.cardId) >= 0;
        button.setAttribute('aria-pressed', on ? 'true' : 'false');
        button.textContent = on ? '★' : '☆';
        button.title = on ? 'Убрать с главной' : 'Закрепить на главной';
        button.setAttribute('aria-label', button.title);
      });
  }

  function applyHomeVisibility(name) {
    var pinned = homePinnedList();
    var hasPinned = false;
    Array.prototype.forEach.call(
      document.querySelectorAll('main.grid > .card'), function (card) {
        if (name === 'home') {
          var fixed = isFixedHomeCard(card);
          var index = pinned.indexOf(card.dataset.cardId);
          var visible = fixed || index >= 0;
          if (index >= 0 && !card.hidden) hasPinned = true;
          card.classList.toggle('is-hidden', !visible);
          if (fixed) card.style.order = '0';
          else if (index >= 0) card.style.order = String(index + 1);
          else card.style.order = '';
        } else {
          card.style.order = '';
          card.classList.toggle('is-hidden', card.dataset.group !== name);
        }
      });
    if (name === 'home') document.body.classList.toggle('home-no-pins', !hasPinned);
    else document.body.classList.remove('home-no-pins');
    updateHomePinButtons();
  }

  function loadHomePinnedData() {
    if (State.tab !== 'home' || typeof loadTabData !== 'function') return;
    var groups = [];
    homePinnedList().forEach(function (id) {
      var card = homeCardById(id);
      var group = card && card.dataset.group;
      if (group && group !== 'home' && !card.hidden &&
          groups.indexOf(group) < 0) {
        groups.push(group);
      }
    });
    groups.forEach(function (group) { loadTabData(group); });
  }

  function setHomePin(id, on) {
    var list = homePinnedList();
    var index = list.indexOf(id);
    if (on && index < 0) list.push(id);
    if (!on && index >= 0) list.splice(index, 1);
    saveHomePinned(list);
    applyHomePins();
    saveHomePinnedToStation(list);
  }

  function toggleHomePin(card) {
    if (!card || isFixedHomeCard(card) || !card.dataset.cardId) return;
    var on = homePinnedList().indexOf(card.dataset.cardId) < 0;
    setHomePin(card.dataset.cardId, on);
    toast((on ? 'Закреплено на главной: ' : 'Убрано с главной: ') +
      homeCardTitle(card), 'ok');
  }

  function renderHomePinsDialog() {
    var list = el.homePinsList;
    if (!list) return;
    var pinned = homePinnedList();
    list.innerHTML = '';
    var groups = ['home'].concat(TABS.filter(function (group) {
      return group !== 'home';
    }));
    groups.forEach(function (group) {
      var cards = Array.prototype.filter.call(
        document.querySelectorAll(
          'main.grid > .card[data-group="' + group + '"]'),
        function (card) { return !isFixedHomeCard(card) && !card.hidden; });
      if (!cards.length) return;
      var section = document.createElement('section');
      section.className = 'home-pins-group';
      var title = document.createElement('h4');
      title.textContent = homeGroupTitle(group);
      section.appendChild(title);
      cards.forEach(function (card) {
        var label = document.createElement('label');
        label.className = 'home-pins-item';
        var input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = pinned.indexOf(card.dataset.cardId) >= 0;
        input.addEventListener('change', function () {
          setHomePin(card.dataset.cardId, input.checked);
        });
        var text = document.createElement('span');
        text.textContent = homeCardTitle(card);
        label.appendChild(input);
        label.appendChild(text);
        section.appendChild(label);
      });
      list.appendChild(section);
    });
  }

  function initHomePins() {
    Array.prototype.forEach.call(
      document.querySelectorAll('main.grid > .card'), function (card) {
        if (isFixedHomeCard(card)) return;
        var controls = card.querySelector('.card-move');
        if (!controls || !card.dataset.cardId) return;
        if (controls.querySelector('.card-pin')) return;
        var button = document.createElement('button');
        button.type = 'button';
        button.className = 'card-pin';
        button.textContent = '☆';
        button.title = 'Закрепить на главной';
        button.setAttribute('aria-label', 'Закрепить на главной');
        button.addEventListener('click', function (event) {
          event.stopPropagation();
          toggleHomePin(card);
        });
        // Важно: первые два ребёнка .card-move — кнопки ↑/↓,
        // updateMoveButtons() обращается к ним по индексам.
        controls.appendChild(button);
      });
    updateHomePinButtons();
    if (el.btnHomePins && el.homePinsDlg) {
      el.btnHomePins.addEventListener('click', function () {
        renderHomePinsDialog();
        if (typeof el.homePinsDlg.showModal === 'function') {
          el.homePinsDlg.showModal();
        } else {
          el.homePinsDlg.setAttribute('open', '');
        }
      });
      if (el.btnHomePinsClose) {
        el.btnHomePinsClose.addEventListener('click', function () {
          if (typeof el.homePinsDlg.close === 'function') el.homePinsDlg.close();
          else el.homePinsDlg.removeAttribute('open');
        });
      }
      el.homePinsDlg.addEventListener('click', function (event) {
        if (event.target !== el.homePinsDlg) return;
        var rect = el.homePinsDlg.getBoundingClientRect();
        if (event.clientX < rect.left || event.clientX > rect.right ||
            event.clientY < rect.top || event.clientY > rect.bottom) {
          if (typeof el.homePinsDlg.close === 'function') el.homePinsDlg.close();
          else el.homePinsDlg.removeAttribute('open');
        }
      });
    }
    loadHomePins();
  }
