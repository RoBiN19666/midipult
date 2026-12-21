  /* ─────────── VPN ─────────── */
  function vpnPingMatches(servers, results) {
    if (!Array.isArray(results) || results.length !== servers.length) return false;
    for (var i = 0; i < servers.length; i++) {
      var server = servers[i] || {};
      var result = results[i] || {};
      if (result.index !== server.index || result.name !== server.name ||
          result.type !== server.type) {
        return false;
      }
    }
    return true;
  }

  function vpnServerMeta(item) {
    var parts = [];
    if (item.type) parts.push(item.type);
    if (item.transport && item.transport !== 'tcp') parts.push(item.transport);
    if (item.security && item.security !== 'none') parts.push(item.security);
    return parts.join(' · ');
  }

  function renderVpn(data) {
    State.vpn = data;
    var status = data.running
      ? ('включён' + (data.tun ? ' · tun0' : ' · tun0 нет'))
      : (data.url_set ? 'выключен' : 'не настроено');
    el.vpnStatus.textContent = status;
    renderVpnButton();
    el.vpnAutostart.checked = !!data.autostart;
    if (data.url_hint) el.vpnUrl.placeholder = data.url_hint;
    if (el.vpnAuto) {
      el.vpnAuto.checked = !!data.auto;
      el.vpnAuto.disabled = !!State.vpnAutoBusy;
    }
    if (el.vpnAutoNote) {
      el.vpnAutoNote.textContent = State.vpnAutoBusy ? 'переключаю…'
        : (data.auto ? 'включён' : 'выключен');
    }

    var servers = data.servers || [];
    var previous = el.vpnServer.value;
    el.vpnServer.innerHTML = '';
    servers.forEach(function (server) {
      var option = document.createElement('option');
      option.value = String(server.index);
      var meta = vpnServerMeta(server);
      option.textContent = (server.name || ('сервер ' + (server.index + 1))) +
        (meta ? ' · ' + meta : '');
      el.vpnServer.appendChild(option);
    });
    el.vpnServer.disabled = !servers.length || !!data.auto;
    if (servers.length) {
      var exists = false;
      for (var i = 0; i < el.vpnServer.options.length; i++) {
        if (el.vpnServer.options[i].value === previous) exists = true;
      }
      el.vpnServer.value = exists ? previous : String(data.selected || 0);
    }
    if (State.vpnPing && !vpnPingMatches(servers, State.vpnPing)) {
      State.vpnPing = null;
      renderVpnPing([]);
    } else if (State.vpnPing) {
      renderVpnPing(State.vpnPing);
    }
    if (el.btnVpnPing) {
      el.btnVpnPing.disabled = !servers.length || State.vpnPingBusy || !!data.running;
      el.btnVpnPing.title = data.running
        ? 'Выключите VPN: при включённом туннеле проверка идёт через него'
        : 'TCP-проверка доступности серверов';
    }
  }

  function renderVpnPing(items) {
    var list = el.vpnPingList;
    var note = el.vpnPingStatus;
    if (!list) return;
    items = items || [];
    if (!items.length) {
      list.hidden = true;
      list.innerHTML = '';
      if (note) note.textContent = '';
      return;
    }
    list.hidden = false;
    list.innerHTML = '';
    var okCount = 0;
    items.forEach(function (item) {
      if (item.ok) okCount += 1;
      var row = document.createElement('div');
      row.className = 'vpn-ping-item ' + (item.ok ? 'ok' : 'bad');
      var name = document.createElement('span');
      name.className = 'vpn-ping-name';
      var meta = vpnServerMeta(item);
      name.textContent = (item.name || 'сервер') +
        (meta ? ' · ' + meta : '');
      var result = document.createElement('b');
      result.className = 'vpn-ping-result';
      result.textContent = item.ok
        ? (item.ms + ' мс')
        : (item.error || 'нет ответа');
      row.appendChild(name);
      row.appendChild(result);
      list.appendChild(row);
    });
    if (note) {
      note.textContent = 'ответили ' + okCount + ' из ' + items.length + ' · TCP';
    }
  }

  function pingVpn() {
    var button = el.btnVpnPing;
    if (!button || State.vpnPingBusy) return;
    if (State.vpn && State.vpn.running) {
      toast('VPN включён — выключите его для проверки серверов', 'warn');
      return;
    }
    var servers = (State.vpn && State.vpn.servers) || [];
    if (!servers.length) {
      toast('Сначала сохраните подписку', 'warn');
      return;
    }
    State.vpnPingBusy = true;
    button.disabled = true;
    button.classList.add('is-busy');
    el.vpnPingStatus.textContent = 'проверяю ' + servers.length + ' серверов…';
    el.vpnPingList.hidden = false;
    el.vpnPingList.innerHTML = '<div class="seg-note">Идёт проверка доступности…</div>';
    return cgi('vpn.py', { action: 'ping' }, { timeout: 60000 }).then(function (data) {
      State.vpnPing = data.servers || [];
      renderVpnPing(State.vpnPing);
      var okCount = State.vpnPing.filter(function (item) { return item.ok; }).length;
      toast('VPN: ответили ' + okCount + ' из ' + State.vpnPing.length, 'ok');
    }).catch(function (err) {
      State.vpnPing = null;
      el.vpnPingStatus.textContent = 'ошибка проверки';
      el.vpnPingList.hidden = false;
      el.vpnPingList.innerHTML = '<div class="seg-note">Не удалось проверить серверы</div>';
      toast('VPN: ' + err.message, 'bad');
    }).then(function () {
      State.vpnPingBusy = false;
      renderVpn(State.vpn || {});
      button.classList.remove('is-busy');
    });
  }

  function toggleVpnAuto() {
    var box = el.vpnAuto;
    if (!box || State.vpnAutoBusy) return;
    var on = box.checked;
    State.vpnAutoBusy = true;
    box.disabled = true;
    if (el.vpnAutoNote) el.vpnAutoNote.textContent = 'переключаю…';
    return cgi('vpn.py', { auto: on ? 1 : 0 }, { timeout: 30000 })
      .then(function (data) {
        renderVpn(data);
        toast(on ? 'VPN: автовыбор включён' : 'VPN: автовыбор выключен', 'ok');
      }).catch(function (err) {
        box.checked = !on;
        toast('VPN: ' + err.message, 'bad');
        loadVpn();
      }).then(function () {
        State.vpnAutoBusy = false;
        if (State.vpn) renderVpn(State.vpn);
      });
  }

  function loadVpn() {
    return cgi('vpn.py', { info: 1 }, { timeout: 10000, silent: true })
      .then(renderVpn)
      .catch(function (err) { el.vpnStatus.textContent = 'VPN: ' + err.message; });
  }

  function saveVpn() {
    var url = el.vpnUrl.value.trim();
    if (!url) { toast('Вставьте ссылку на подписку', 'warn'); return; }
    return withBusy(el.btnVpnSave, function () {
      el.vpnStatus.textContent = 'скачиваю подписку…';
      return cgi('vpn.py', { url: url }, { timeout: 90000 }).then(function (data) {
        toast('Подписка: ' + data.servers.length + ' серверов', 'ok');
        el.vpnUrl.value = '';
        State.vpnPing = null;
        renderVpnPing([]);
        return loadVpn();
      }).catch(function (err) {
        el.vpnStatus.textContent = 'ошибка подписки';
        toast('VPN: ' + err.message, 'bad');
      });
    });
  }

  function renderVpnButton() {
    var button = el.btnVpnToggle;
    if (!button) return;
    var data = State.vpn || {};
    var running = !!data.running;
    var busy = !!State.vpnBusy;
    button.classList.toggle('primary', !running);
    button.classList.toggle('danger', running);
    button.classList.toggle('is-busy', busy);
    button.textContent = busy
      ? (State.vpnBusy === 'stop' ? 'Выключаю…' : 'Включаю…')
      : (running ? 'Выключить' : 'Включить');
    button.disabled = busy || (!running && !data.url_set);
    button.setAttribute('aria-busy', busy ? 'true' : 'false');
  }

  function toggleVpn() {
    var button = el.btnVpnToggle;
    if (!button || State.vpnBusy || button.dataset.busy === '1') return;
    var data = State.vpn || {};
    var running = !!data.running;
    if (!running && !data.url_set) return;
    var index = parseInt(el.vpnServer.value, 10) || 0;
    State.vpnBusy = running ? 'stop' : 'start';
    button.dataset.busy = '1';
    renderVpnButton();
    el.vpnStatus.textContent = running ? 'выключаю…' : 'поднимаю туннель…';
    busyStart();
    var request = running
      ? cgi('vpn.py', { stop: 1 }, { timeout: 30000 })
      : cgi('vpn.py', { start: 1, index: index }, { timeout: 240000 });
    return request.then(function () {
      if (!running) {
        el.vpnLog.hidden = true;
        toast('VPN включён', 'ok');
      } else {
        toast('VPN выключен', 'ok');
      }
      State.vpn = Object.assign({}, State.vpn || {}, { running: !running });
      renderVpnButton();
      return loadVpn();
    }).catch(function (err) {
      if (!running) {
        var details = err.data && err.data.log;
        if (details) {
          el.vpnLog.hidden = false;
          el.vpnLog.textContent = details;
        }
      }
      if (State.vpn) renderVpn(State.vpn);
      el.vpnStatus.textContent = running ? 'ошибка остановки' : 'ошибка запуска';
      toast('VPN: ' + err.message, 'bad');
    }).then(function () {
      State.vpnBusy = null;
      delete button.dataset.busy;
      busyEnd();
      renderVpnButton();
    });
  }
