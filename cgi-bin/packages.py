#!/opt/bin/python3
# -*- coding: utf-8 -*-
"""Дополнительные пакеты Entware из «Системы»: только разрешённый каталог.

Команды выполняются без shell, имя пакета берётся из этого файла, а не из
запроса. Системные пакеты панели (python3, lighttpd, curl, ffmpeg и их
зависимости) в каталог намеренно не входят, поэтому удалить их через эту
страницу нельзя. Для остальных пакетов используется штатный opkg Entware.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402


OPKG = os.environ.get("MYPULT_OPKG") or "/opt/bin/opkg"
LOCK_PATH = "/data/mypult/opkg-panel.lock"
LOCK_STALE = 900
MAX_LOG = 8000
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]{0,63}$")

# Только дополнительные утилиты. Имена должны существовать в лентах Entware.
CATALOG = (
    {"name": "htop", "category": "Система",
     "description": "Интерактивный монитор процессов"},
    {"name": "bottom", "category": "Система",
     "description": "Системный монитор btm"},
    {"name": "ncdu", "category": "Система",
     "description": "Анализ занятого места на диске"},
    {"name": "file", "category": "Система",
     "description": "Определение типа файла"},
    {"name": "less", "category": "Терминал",
     "description": "Удобный просмотр длинных файлов"},
    {"name": "nano", "category": "Терминал",
     "description": "Простой редактор в терминале"},
    {"name": "micro", "category": "Терминал",
     "description": "Редактор micro с подсветкой"},
    {"name": "tmux", "category": "Терминал",
     "description": "Терминальный мультиплексор"},
    {"name": "screen", "category": "Терминал",
     "description": "Терминальный мультиплексор"},
    {"name": "jq", "category": "Утилиты",
     "description": "Обработка JSON в командной строке"},
    {"name": "tree", "category": "Утилиты",
     "description": "Показ дерева каталогов"},
    {"name": "unzip", "category": "Утилиты",
     "description": "Распаковка ZIP-архивов"},
    {"name": "pv", "category": "Утилиты",
     "description": "Индикатор прогресса для конвейеров"},
    {"name": "gawk", "category": "Утилиты",
     "description": "GNU awk"},
    {"name": "make", "category": "Утилиты",
     "description": "GNU make"},
    {"name": "fzf", "category": "Терминал",
     "description": "Нечёткий поиск в списках и файлах"},
    {"name": "ripgrep", "category": "Терминал",
     "description": "Быстрый поиск по содержимому файлов"},
    {"name": "fd", "category": "Терминал",
     "description": "Быстрый поиск файлов"},
    {"name": "eza", "category": "Терминал",
     "description": "Современная замена ls"},
    {"name": "zoxide", "category": "Терминал",
     "description": "Умное переключение каталогов"},
    {"name": "aria2", "category": "Сеть",
     "description": "Многопоточная загрузка файлов"},
    {"name": "nmap", "category": "Сеть",
     "description": "Сетевой сканер и диагностика"},
    {"name": "tcpdump", "category": "Сеть",
     "description": "Перехват сетевых пакетов"},
    {"name": "socat", "category": "Сеть",
     "description": "Мультиплексор TCP/UDP"},
    {"name": "iperf3", "category": "Сеть",
     "description": "Измерение пропускной способности сети"},
    {"name": "nload", "category": "Сеть",
     "description": "График сетевого трафика"},
    {"name": "iftop", "category": "Сеть",
     "description": "Трафик по соединениям"},
    {"name": "bind-dig", "category": "Сеть",
     "description": "DNS-утилита dig"},
    {"name": "strace", "category": "Система",
     "description": "Трассировка системных вызовов"},
    {"name": "lsof", "category": "Система",
     "description": "Открытые файлы и сетевые сокеты"},
    {"name": "git", "category": "Разработка",
     "description": "Система контроля версий Git"},
    {"name": "xz", "category": "Утилиты",
     "description": "Сжатие XZ"},
    {"name": "zstd", "category": "Утилиты",
     "description": "Сжатие Zstandard"},
    {"name": "openssl-util", "category": "Сеть",
     "description": "OpenSSL CLI"},
    {"name": "python3-pip", "category": "Python",
     "description": "pip для Python 3"},
    {"name": "python3-requests", "category": "Python",
     "description": "HTTP-библиотека requests для Python 3"},
)
_BY_NAME = {item["name"]: item for item in CATALOG}


class PackageError(Exception):
    def __init__(self, message, status=400, log=""):
        super().__init__(message)
        self.status = status
        self.log = log


class BusyError(PackageError):
    pass


def clip(text, limit=MAX_LOG):
    text = str(text or "")
    if len(text) <= limit:
        return text
    return "…\n" + text[-limit:]


def clean_name(value):
    name = str(value or "").strip()
    if not NAME_RE.match(name) or name not in _BY_NAME:
        raise PackageError("Пакет не входит в разрешённый каталог")
    return name


def parse_list(text):
    """Разобрать `opkg list`/`list-installed` в {имя: версия}."""
    result = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(" - ", 2)
        if len(parts) >= 2:
            name, version = parts[0].strip(), parts[1].strip()
        else:
            fields = line.split(None, 2)
            if len(fields) < 3 or fields[1] != "-":
                continue
            name, version = fields[0], fields[2]
        if NAME_RE.match(name):
            result[name] = version
    return result


def run_opkg(args, timeout=120, yes=False):
    """Запустить opkg без shell. Возвращает (код, объединённый вывод)."""
    argv = [OPKG] + [str(arg) for arg in args]
    env = os.environ.copy()
    # CGI-окружение с куками/заголовками команде не нужно.
    for key in ("HTTP_COOKIE", "HTTP_AUTHORIZATION", "HTTP_ORIGIN"):
        env.pop(key, None)
    env["LC_ALL"] = "C"
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            env=env,
        )
    except OSError as exc:
        return 127, str(exc)
    try:
        out, _ = proc.communicate(
            input=(b"y\ny\ny\n" if yes else b""), timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            out, _ = proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            out = b""
        return 124, (out or b"").decode("utf-8", "replace") + \
            "\n[операция прервана по таймауту]"
    return proc.returncode, (out or b"").decode("utf-8", "replace")


def _acquire_lock():
    folder = os.path.dirname(LOCK_PATH)
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        pass
    for _ in range(2):
        try:
            fd = os.open(LOCK_PATH, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                os.write(fd, str(os.getpid()).encode("ascii"))
            finally:
                os.close(fd)
            return
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(LOCK_PATH) > LOCK_STALE:
                    os.remove(LOCK_PATH)
                    continue
            except OSError:
                pass
            raise BusyError("Другая операция с пакетами уже выполняется", 409)
    raise BusyError("Не удалось получить блокировку пакетного менеджера", 409)


def _release_lock():
    try:
        os.remove(LOCK_PATH)
    except OSError:
        pass


def _installed():
    code, out = run_opkg(["list-installed"], timeout=20)
    if code != 0:
        raise PackageError("opkg list-installed завершился с ошибкой",
                           502, clip(out))
    return parse_list(out)


def _available():
    code, out = run_opkg(["list"], timeout=30)
    if code != 0:
        return {}, clip(out)
    return parse_list(out), ""


def _item_dict(item, installed, available):
    name = item["name"]
    return {
        "name": name,
        "category": item["category"],
        "description": item["description"],
        "installed": name in installed,
        "installed_version": installed.get(name) or "",
        "available": name in available,
        "latest_version": available.get(name) or "",
    }


def info():
    if not os.access(OPKG, os.X_OK):
        return {
            "available": False,
            "feeds": False,
            "error": "opkg не найден: %s" % OPKG,
            "packages": [_item_dict(item, {}, {}) for item in CATALOG],
            "busy": os.path.exists(LOCK_PATH),
        }
    installed = _installed()
    available, feed_error = _available()
    return {
        "available": True,
        "feeds": not feed_error,
        "error": ("Списки Entware не прочитаны: " + feed_error) if feed_error else "",
        "packages": [_item_dict(item, installed, available) for item in CATALOG],
        "busy": os.path.exists(LOCK_PATH),
    }


def _install(name):
    name = clean_name(name)
    _acquire_lock()
    try:
        installed = _installed()
        if name in installed:
            raise PackageError("Пакет «%s» уже установлен" % name, 409)
        code, log = run_opkg(["install", name], timeout=300, yes=True)
        if code != 0:
            raise PackageError("opkg install «%s» не удался" % name, 502, clip(log))
        common.log("packages", "установлен %s" % name)
        return log
    finally:
        _release_lock()


def _remove(name):
    name = clean_name(name)
    _acquire_lock()
    try:
        installed = _installed()
        if name not in installed:
            raise PackageError("Пакет «%s» не установлен" % name, 409)
        code, log = run_opkg(["remove", name], timeout=180, yes=True)
        if code != 0:
            raise PackageError("opkg remove «%s» не удался" % name, 502, clip(log))
        common.log("packages", "удалён %s" % name)
        return log
    finally:
        _release_lock()


def _update():
    _acquire_lock()
    try:
        code, log = run_opkg(["update"], timeout=180, yes=True)
        if code != 0:
            raise PackageError("opkg update не удался", 502, clip(log))
        common.log("packages", "обновлены списки Entware")
        return log
    finally:
        _release_lock()


def main():
    data = common.params()
    try:
        if data.get("install") is not None:
            common.require_post()
            log = _install(data.get("install"))
            common.ok(installed=clean_name(data.get("install")), log=clip(log))
            return
        if data.get("remove") is not None:
            common.require_post()
            log = _remove(data.get("remove"))
            common.ok(removed=clean_name(data.get("remove")), log=clip(log))
            return
        if common.truthy(data.get("update")):
            common.require_post()
            log = _update()
            common.ok(updated=True, log=clip(log))
            return
        common.ok(**info())
    except PackageError as exc:
        common.fail(exc.status, str(exc), log=clip(exc.log))


if __name__ == "__main__":
    main()
