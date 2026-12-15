  /* ───────── пакеты Entware ───────── */
  var PkgState = { packages: [], busy: false, remoteBusy: false, loaded: false };

  function pkgShowLog(text) {
    if (!el.pkgLog) return;
    var value = String(text || '').trim();
    el.pkgLog.textContent = value;
    el.pkgLog.hidden = !value;
  }

  function pkgSetStatus(text) {
    if (el.pkgStatus) el.pkgStatus.textContent = text;
  }

  function pkgRender() {
    if (!el.pkgList) return;
    var query = String((el.pkgSearch && el.pkgSearch.value) || '').trim().toLowerCase();
    var items = PkgState.packages.filter(function (item) {
      if (!query) return true;
      return (item.name + ' ' + item.description + ' ' + item.category)
        .toLowerCase().indexOf(query) >= 0;
    });
    el.pkgList.innerHTML = '';
    if (!PkgState.loaded) return;
    if (!items.length) {
      var empty = document.createElement('div');
      empty.className = 'seg-note';
      empty.textContent = query ? 'Ничего не найдено.' : 'Каталог пуст.';
      el.pkgList.appendChild(empty);
      return;
    }
    items.forEach(function (item) {
      var row = document.createElement('div');
      row.className = 'pkg-row' + (item.installed ? ' installed' : '');

      var main = document.createElement('div');
      main.className = 'pkg-main';
      var name = document.createElement('div');
      name.className = 'pkg-name';
      name.textContent = item.name;
      var category = document.createElement('span');
      category.className = 'pkg-cat';
      category.textContent = item.category || '';
      name.appendChild(category);
      main.appendChild(name);
      var desc = document.createElement('div');
      desc.className = 'pkg-desc';
      desc.textContent = item.description || '';
      main.appendChild(desc);
      var meta = document.createElement('div');
      meta.className = 'pkg-meta' + (item.installed ? ' ok' : '');
      if (item.installed) {
        meta.textContent = 'Установлен' +
          (item.installed_version ? ' · ' + item.installed_version : '');
      } else if (item.available) {
        meta.textContent = 'Доступен' +
          (item.latest_version ? ' · ' + item.latest_version : '');
      } else {
        meta.textContent = 'Нет в текущем списке Entware';
      }
      main.appendChild(meta);
      row.appendChild(main);

      var actions = document.createElement('div');
      actions.className = 'pkg-actions';
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn sm' + (item.installed ? ' ghost danger' : '');
      if (item.installed) {
        button.textContent = 'Удалить';
        button.onclick = function () { pkgConfirm('remove', item); };
      } else if (item.available) {
        button.textContent = 'Установить';
        button.onclick = function () { pkgConfirm('install', item); };
      } else {
        button.textContent = 'Недоступен';
        button.disabled = true;
      }
      if (PkgState.busy || PkgState.remoteBusy) button.disabled = true;
      actions.appendChild(button);
      row.appendChild(actions);
      el.pkgList.appendChild(row);
    });
  }

  function loadPackages(force) {
    if (!el.pkgList || PkgState.busy) return Promise.resolve(null);
    if (!force && PkgState.loaded) return Promise.resolve(null);
    pkgSetStatus('Загружаю список пакетов…');
    return cgi('packages.py', {}, { timeout: 45000, silent: true }).then(function (data) {
      PkgState.packages = (data && data.packages) || [];
      PkgState.remoteBusy = !!(data && data.busy);
      PkgState.loaded = true;
      var installed = PkgState.packages.filter(function (item) {
        return item.installed;
      }).length;
      if (data && data.error) {
        pkgSetStatus(data.error);
      } else if (PkgState.remoteBusy) {
        pkgSetStatus('Другая операция с пакетами уже выполняется…');
      } else {
        pkgSetStatus('Установлено из каталога: ' + installed + ' из ' +
          PkgState.packages.length + '. Пакеты ставятся через opkg Entware.');
      }
      if (data && data.error) pkgShowLog(data.error);
      pkgRender();
      return data;
    }).catch(function (err) {
      PkgState.loaded = true;
      PkgState.remoteBusy = false;
      pkgSetStatus('Не удалось прочитать пакеты: ' + err.message);
      pkgShowLog((err.data && err.data.log) || '');
      pkgRender();
      return null;
    });
  }

  function pkgOperate(action, name) {
    if (PkgState.busy || PkgState.remoteBusy) return;
    PkgState.busy = true;
    pkgShowLog('');
    if (action === 'update') pkgSetStatus('Обновляю списки Entware…');
    else if (action === 'install') pkgSetStatus('Устанавливаю «' + name + '»…');
    else pkgSetStatus('Удаляю «' + name + '»…');
    pkgRender();
    var payload = {};
    payload[action] = name || 1;
    return cgi('packages.py', payload, { timeout: 320000, silent: true }).then(function (data) {
      PkgState.busy = false;
      pkgShowLog(data && data.log);
      if (action === 'update') toast('Списки Entware обновлены', 'ok');
      else if (action === 'install') toast('Пакет установлен: ' + name, 'ok');
      else toast('Пакет удалён: ' + name, 'ok');
      return loadPackages(true);
    }).catch(function (err) {
      PkgState.busy = false;
      pkgSetStatus('Ошибка: ' + err.message);
      pkgShowLog((err.data && err.data.log) || err.message);
      toast('Пакеты: ' + err.message, 'bad');
      pkgRender();
    });
  }

  function pkgConfirm(action, item) {
    if (action === 'update') {
      askConfirm('Обновить списки доступных пакетов Entware? Это может занять время и изменит доступные версии.',
        { yes: 'Обновить', danger: false }).then(function (ok) {
        if (ok) pkgOperate('update');
      });
      return;
    }
    var name = item && item.name || '';
    var message = action === 'remove'
      ? 'Удалить пакет «' + name + '»? Зависимые пакеты удаляться не будут; opkg может отказать.'
      : 'Установить пакет «' + name + '» из Entware?';
    askConfirm(message, { yes: action === 'remove' ? 'Удалить' : 'Установить',
      danger: action === 'remove' }).then(function (ok) {
      if (ok) pkgOperate(action, name);
    });
  }

  function initPackages() {
    if (!el.pkgList) return;
    if (el.btnPkgRefresh) {
      el.btnPkgRefresh.addEventListener('click', function () { loadPackages(true); });
    }
    if (el.btnPkgUpdate) {
      el.btnPkgUpdate.addEventListener('click', function () {
        if (!PkgState.busy && !PkgState.remoteBusy) pkgConfirm('update');
      });
    }
    if (el.pkgSearch) {
      el.pkgSearch.addEventListener('input', pkgRender);
    }
    pkgRender();
  }
