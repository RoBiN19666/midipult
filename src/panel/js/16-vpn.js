  /* ─────────── VPN ─────────── */
  function vpnPingMatches(servers, results) {
    if (!Array.isArray(results) || results.length !== servers.length) return false;
    for (var i = 0; i < servers.length; i++) {
      var server = servers[i] || {};
      var result = results[i] || {};
      if (result.index !== server.index || result.name !== server.name ||
          result.type !== server.type ||
          (server.key && result.key && result.key !== server.key)) {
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

  function vpnFormatDate(ts) {
    if (!ts) return '';
    var date = new Date(Number(ts) * 1000);
    if (isNaN(date.getTime())) return '';
    function pad(value) { return value < 10 ? '0' + value : '' + value; }
    return pad(date.getDate()) + '.' + pad(date.getMonth() + 1) + '.' +
      date.getFullYear() + ' ' + pad(date.getHours()) + ':' + pad(date.getMinutes());
  }

  function vpnFormatBytes(value) {
    var bytes = Number(value) || 0;
    if (bytes <= 0) return '0 Б';
    var units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
    var index = 0;
    while (bytes >= 1024 && index < units.length - 1) {
      bytes /= 1024;
      index += 1;
    }
    return (index ? bytes.toFixed(1) : Math.round(bytes)) + ' ' + units[index];
  }

  function renderVpnSubs(items) {
    var box = el.vpnSubs;
    if (!box) return;
    items = items || [];
    box.innerHTML = '';
    if (!items.length) {
      box.hidden = true;
      return;
    }
    box.hidden = false;
    items.forEach(function (sub) {
      var row = document.createElement('div');
      row.className = 'vpn-sub-item';
      var main = document.createElement('div');
      main.className = 'vpn-sub-main';
      var name = document.createElement('b');
      name.className = 'vpn-sub-name';
      name.textContent = sub.name || 'Подписка';
      if (sub.url_hint) name.title = sub.url_hint;
      main.appendChild(name);
      var meta = document.createElement('span');
      meta.className = 'vpn-sub-meta';
      var parts = ['серверов: ' + (sub.servers || 0)];
      if (sub.updated) parts.push('обновлено ' + vpnFormatDate(sub.updated));
      if (sub.total) {
        parts.push(vpnFormatBytes((sub.upload || 0) + (sub.download || 0)) +
          ' / ' + vpnFormatBytes(sub.total));
      }
      if (sub.expire) parts.push('до ' + vpnFormatDate(sub.expire));
      if (sub.truncated) parts.push('показаны первые ' + (sub.servers || 0));
      meta.textContent = parts.join(' · ');
      main.appendChild(meta);
      row.appendChild(main);
      var actions = document.createElement('div');
      actions.className = 'vpn-sub-actions';
      var refresh = document.createElement('button');
      refresh.type = 'button';
      refresh.className = 'btn sm ghost';
      refresh.textContent = State.vpnSubBusy === sub.id ? 'Обновляю…' : 'Обновить';
      refresh.title = 'Перекачать подписку и обновить список серверов';
      refresh.setAttribute('data-vpn-sub-refresh', sub.id);
      refresh.disabled = !!State.vpnSubBusy || !sub.url_hint;
      actions.appendChild(refresh);
      var remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'btn sm ghost icon-sm';
      remove.textContent = '×';
      remove.title = 'Удалить подписку и её серверы';
      remove.setAttribute('data-vpn-sub-delete', sub.id);
      remove.disabled = !!State.vpnSubBusy;
      actions.appendChild(remove);
      row.appendChild(actions);
      box.appendChild(row);
    });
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
    renderVpnSubs(data.subscriptions || []);

    var servers = data.servers || [];
    var manySubs = (data.subscriptions || []).length > 1;
    var previous = el.vpnServer.value;
    el.vpnServer.innerHTML = '';
    servers.forEach(function (server) {
      var option = document.createElement('option');
      option.value = String(server.index);
      var meta = vpnServerMeta(server);
      var label = server.name || ('сервер ' + (server.index + 1));
      if (manySubs && server.sub_name) label = server.sub_name + ' · ' + label;
      option.textContent = label +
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
      var manySubs = State.vpn && (State.vpn.subscriptions || []).length > 1;
      var label = item.name || 'сервер';
      if (manySubs && item.sub_name) label = item.sub_name + ' · ' + label;
      name.textContent = label +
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

  function refreshVpnSub(id) {
    if (!id || State.vpnSubBusy) return;
    State.vpnSubBusy = id;
    if (State.vpn) renderVpnSubs(State.vpn.subscriptions || []);
    return cgi('vpn.py', { refresh: id }, { timeout: 90000 }).then(function (data) {
      State.vpnPing = null;
      renderVpnPing([]);
      renderVpn(data);
      var count = data.count != null ? data.count : 0;
      toast('Подписка обновлена: ' + count + ' серверов', 'ok');
    }).catch(function (err) {
      toast('VPN: ' + err.message, 'bad');
    }).then(function () {
      State.vpnSubBusy = null;
      if (State.vpn) renderVpn(State.vpn);
    });
  }

  function deleteVpnSub(id) {
    if (!id || State.vpnSubBusy) return;
    var subs = (State.vpn && State.vpn.subscriptions) || [];
    var sub = subs.filter(function (item) { return item.id === id; })[0];
    var name = sub ? (sub.name || 'подписка') : 'подписка';
    return askConfirm('Удалить подписку «' + name + '» и её серверы?',
      { yes: 'Удалить' }).then(function (ok) {
      if (!ok) return;
      State.vpnSubBusy = id;
      if (State.vpn) renderVpnSubs(State.vpn.subscriptions || []);
      return cgi('vpn.py', { delete_sub: id }, { timeout: 30000 }).then(function (data) {
        State.vpnPing = null;
        renderVpnPing([]);
        renderVpn(data);
        toast('Подписка удалена', 'ok');
      }).catch(function (err) {
        toast('VPN: ' + err.message, 'bad');
      }).then(function () {
        State.vpnSubBusy = null;
        if (State.vpn) renderVpn(State.vpn);
      });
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
        var count = data.count != null ? data.count : (data.servers || []).length;
        toast((data.updated ? 'Подписка обновлена: ' : 'Подписка добавлена: ') +
          count + ' серверов', 'ok');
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
