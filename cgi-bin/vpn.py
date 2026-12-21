#!/opt/bin/python3
# -*- coding: utf-8 -*-
"""VPN по https-подписке: хранилище, парсинг, запуск sing-box.

    POST /cgi-bin/vpn.py {"url": "https://..."}   — сохранить подписку и разобрать
    GET  /cgi-bin/vpn.py?info=1                   — статус, серверы, настройки
    POST /cgi-bin/vpn.py {"start": 1, "index": 0} — поднять туннель
    POST /cgi-bin/vpn.py {"start": 1, "verify": 0} — поднять без проверки интернета
    POST /cgi-bin/vpn.py {"stop": 1}              — опустить
    POST /cgi-bin/vpn.py {"auto": 1}              — автовыбор лучшего сервера
    GET  /cgi-bin/vpn.py?log=1                    — последние строки лога

sing-box качается один раз с GitHub в /data/mypult/bin. Конфиг и pid —
в /data/mypult/vpn, права 600: в подписке и конфиге есть секреты.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request

import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

BASE = "/data/mypult"
VPN_DIR = os.path.join(BASE, "vpn")
SETTINGS = os.path.join(BASE, "vpn.json")
BINARY = os.path.join(BASE, "bin", "sing-box")
BINARY_HASH = os.path.join(BASE, "sing-box.sha256")
MAX_BINARY = 30 * 1024 * 1024
CONFIG = os.path.join(VPN_DIR, "config.json")
PIDFILE = os.path.join(VPN_DIR, "sing-box.pid")
LOG = os.path.join(VPN_DIR, "sing-box.log")
AUTOSTART = os.path.join(BASE, "vpn.autostart")
VERSION = "1.10.7"
TUN = "tun0"
MAX_SUBSCRIPTIONS = 10
MAX_SERVERS = 300
TUNNEL_PROBES = (
    "https://www.gstatic.com/generate_204",
    "https://ya.ru/",
)


# --------------------------------------------------------------------------- #
#  Настройки
# --------------------------------------------------------------------------- #

def load_settings():
    try:
        with open(SETTINGS, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return normalize_settings(data if isinstance(data, dict) else {})
    except (OSError, ValueError):
        return normalize_settings({})


def save_settings(data):
    os.makedirs(BASE, exist_ok=True)
    try:
        os.chmod(BASE, 0o700)
    except OSError:
        pass
    common.write_json(SETTINGS, data, indent=2)


def mask_url(url):
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    host = parsed.hostname or ""
    return "%s://%s/…" % (parsed.scheme or "https", host)


def _clean_name(value, fallback):
    text = str(value or "").strip()
    return (text or fallback)[:120]


def _default_subscription_name(url):
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except ValueError:
        host = ""
    return (host or "Подписка")[:120]


def subscription_id(url):
    """Стабильный id подписки по ссылке (сама ссылка наружу не отдаётся)."""
    return hashlib.sha256(str(url).strip().encode("utf-8")).hexdigest()[:16]


def server_key(sub_id, outbound):
    """Ключ сервера для сохранения выбора после обновления подписки."""
    payload = json.dumps(outbound or {}, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":"))
    return hashlib.sha1(("%s|%s" % (sub_id, payload)).encode("utf-8")).hexdigest()[:16]


def _clean_subscription(raw):
    if not isinstance(raw, dict):
        return None
    url = str(raw.get("url") or "").strip()
    if not url:
        return None
    sid = str(raw.get("id") or subscription_id(url)).strip() or subscription_id(url)
    return {
        "id": sid,
        "name": _clean_name(raw.get("name"), _default_subscription_name(url)),
        "url": url,
        "updated": common.to_int(raw.get("updated"), default=0, lo=0),
        "upload": common.to_int(raw.get("upload"), default=0, lo=0),
        "download": common.to_int(raw.get("download"), default=0, lo=0),
        "total": common.to_int(raw.get("total"), default=0, lo=0),
        "expire": common.to_int(raw.get("expire"), default=0, lo=0),
        "truncated": bool(raw.get("truncated")),
    }


def _legacy_subscription():
    return {
        "id": "legacy",
        "name": "Сохранённые серверы",
        "url": "",
        "updated": 0,
        "upload": 0,
        "download": 0,
        "total": 0,
        "expire": 0,
        "truncated": False,
    }


def normalize_settings(data):
    """Привести настройки к формату нескольких подписок.

    Старый vpn.json (url + servers + selected) мигрируется на лету: его
    серверы становятся первой подпиской, а выбранный сервер сохраняется по
    стабильному ключу, а не по индексу.
    """
    data = dict(data) if isinstance(data, dict) else {}
    subs = []
    raw_subs = data.get("subscriptions")
    if isinstance(raw_subs, list):
        for raw in raw_subs:
            sub = _clean_subscription(raw)
            if sub is None:
                continue
            if any(item.get("id") == sub["id"] or item.get("url") == sub["url"]
                   for item in subs):
                continue
            subs.append(sub)
    if not subs and data.get("url"):
        sub = _clean_subscription({"url": data.get("url")})
        if sub:
            subs.append(sub)
    raw_servers = data.get("servers")
    if not isinstance(raw_servers, list):
        raw_servers = []
    if not subs and raw_servers:
        subs.append(_legacy_subscription())
    sub_ids = {item["id"] for item in subs}
    servers = []
    seen = set()
    for raw in raw_servers:
        if not isinstance(raw, dict):
            continue
        outbound = raw.get("outbound")
        if not isinstance(outbound, dict):
            continue
        sid = str(raw.get("sub") or "").strip()
        if sid not in sub_ids:
            if len(subs) == 1:
                sid = subs[0]["id"]
            else:
                if not any(item["id"] == "legacy" for item in subs):
                    subs.append(_legacy_subscription())
                    sub_ids.add("legacy")
                sid = "legacy"
        key = server_key(sid, outbound)
        if key in seen:
            continue
        seen.add(key)
        name = str(raw.get("name") or outbound.get("server") or "сервер").strip()[:120]
        servers.append({
            "name": name or "сервер",
            "outbound": outbound,
            "sub": sid,
            "key": key,
        })
    if len(subs) > MAX_SUBSCRIPTIONS:
        keep = {item["id"] for item in subs[:MAX_SUBSCRIPTIONS]}
        subs = subs[:MAX_SUBSCRIPTIONS]
        servers = [item for item in servers if item["sub"] in keep]
    selected_key = str(data.get("selected_key") or "")
    if not any(item.get("key") == selected_key for item in servers):
        if servers:
            index = common.to_int(data.get("selected"), default=0,
                                  lo=0, hi=len(servers) - 1)
            selected_key = servers[index]["key"]
        else:
            selected_key = ""
    selected = next((i for i, item in enumerate(servers)
                     if item.get("key") == selected_key), 0)
    result = dict(data)
    result["subscriptions"] = subs
    result["servers"] = servers
    result["selected_key"] = selected_key
    result["selected"] = selected
    # Поле url оставляем ради совместимости со старыми версиями/бэкапами.
    result["url"] = subs[0]["url"] if subs else ""
    return result


def find_subscription(settings, sub_id):
    for item in settings.get("subscriptions") or []:
        if item.get("id") == sub_id:
            return item
    return None


def selected_index(settings):
    servers = settings.get("servers") or []
    if not servers:
        return 0
    key = str(settings.get("selected_key") or "")
    if key:
        for index, item in enumerate(servers):
            if item.get("key") == key:
                return index
    return common.to_int(settings.get("selected"), default=0,
                         lo=0, hi=len(servers) - 1)


def auto_order(settings, servers=None):
    """В urltest активный сервер должен идти первым.

    До первых проверок sing-box выбирает первый outbound из urltest. Если
    первым окажется мёртвый сервер подписки, стартовая проверка интернета
    упадёт при живом выбранном сервере.
    """
    items = list(servers if servers is not None else (settings.get("servers") or []))
    index = selected_index(settings)
    if 0 < index < len(items):
        return [items[index]] + items[:index] + items[index + 1:]
    return items


def servers_for_subscription(sub_id, parsed):
    result = []
    seen = set()
    for item in parsed or []:
        if not isinstance(item, dict):
            continue
        outbound = item.get("outbound")
        if not isinstance(outbound, dict):
            continue
        key = server_key(sub_id, outbound)
        if key in seen:
            continue
        seen.add(key)
        name = str(item.get("name") or outbound.get("server") or "сервер").strip()[:120]
        result.append({
            "name": name or "сервер",
            "outbound": outbound,
            "sub": sub_id,
            "key": key,
        })
    return result


def apply_subscription(settings, url, parsed, headers=None):
    """Добавить новую подписку или обновить существующую.

    Возвращает (настройки, серверов_из_подписки, было_обновление).
    При обновлении выбранный сервер сохраняется по ключу, если он ещё есть.
    """
    settings = normalize_settings(settings)
    url = str(url or "").strip()
    if not url:
        raise ValueError("Нужна https-ссылка на подписку")
    old_subs = settings.get("subscriptions") or []
    existing = find_subscription(settings, subscription_id(url))
    if existing is None:
        existing = next((item for item in old_subs if item.get("url") == url), None)
    sid = existing["id"] if existing else subscription_id(url)
    if existing is None and len(old_subs) >= MAX_SUBSCRIPTIONS:
        raise ValueError("Слишком много подписок (максимум %d)" % MAX_SUBSCRIPTIONS)
    new_servers = servers_for_subscription(sid, parsed)
    if not new_servers:
        raise ValueError("В подписке не найдено поддерживаемых серверов")
    total_parsed = len(new_servers)
    other_count = sum(1 for item in settings.get("servers") or []
                      if item.get("sub") != sid)
    room = max(0, MAX_SERVERS - other_count)
    if len(new_servers) > room:
        new_servers = new_servers[:room]
    if not new_servers:
        raise ValueError("Достигнут лимит серверов (%d); удалите другую подписку"
                         % MAX_SERVERS)
    truncated = total_parsed > len(new_servers)

    merged = []
    inserted = False
    for item in settings.get("servers") or []:
        if item.get("sub") == sid:
            if not inserted:
                merged.extend(new_servers)
                inserted = True
            continue
        merged.append(item)
    if not inserted:
        merged.extend(new_servers)

    selection = str(settings.get("selected_key") or "")
    if selection not in {item["key"] for item in merged}:
        selection = new_servers[0]["key"]

    headers = {str(key).lower(): value for key, value in (headers or {}).items()}
    traffic = decode_userinfo(headers.get("subscription-userinfo"))
    title = decode_profile_title(headers.get("profile-title"))
    old = existing or {}
    sub = {
        "id": sid,
        "name": title or old.get("name") or _default_subscription_name(url),
        "url": url,
        "updated": int(time.time()),
        "upload": traffic["upload"] if "subscription-userinfo" in headers
                  else int(old.get("upload") or 0),
        "download": traffic["download"] if "subscription-userinfo" in headers
                    else int(old.get("download") or 0),
        "total": traffic["total"] if "subscription-userinfo" in headers
                 else int(old.get("total") or 0),
        "expire": traffic["expire"] if "subscription-userinfo" in headers
                  else int(old.get("expire") or 0),
        "truncated": truncated,
    }
    if existing is not None:
        subs = [sub if item.get("id") == sid else item for item in old_subs]
    else:
        subs = list(old_subs) + [sub]
    result = normalize_settings({
        **settings,
        "servers": merged,
        "subscriptions": subs,
        "selected_key": selection,
    })
    return result, len(new_servers), existing is not None


def delete_subscription(settings, sub_id):
    settings = normalize_settings(settings)
    subs = [item for item in settings.get("subscriptions") or []
            if item.get("id") != sub_id]
    servers = [item for item in settings.get("servers") or []
               if item.get("sub") != sub_id]
    selection = str(settings.get("selected_key") or "")
    if selection not in {item["key"] for item in servers}:
        selection = servers[0]["key"] if servers else ""
    return normalize_settings({
        **settings,
        "subscriptions": subs,
        "servers": servers,
        "selected_key": selection,
    })


# --------------------------------------------------------------------------- #
#  Подписка
# --------------------------------------------------------------------------- #

def fetch_subscription(url, timeout=20):
    """Скачать подписку и вернуть (текст, заголовки в нижнем регистре)."""
    url = common.url_guard(url, allow_http=False, allow_private=False, allow_loopback=False)
    request = urllib.request.Request(url, headers={"User-Agent": "mypult/1.0"})
    with common.open_checked(request, timeout=timeout, allow_http=False,
                             allow_private=False, allow_loopback=False) as response:
        raw = response.read(2_000_000)
        headers = {str(key).lower(): str(value)
                   for key, value in response.headers.items()}
    return raw.decode("utf-8", "replace"), headers


def fetch(url, timeout=20):
    return fetch_subscription(url, timeout)[0]


def _b64decode_text(raw):
    compact = re.sub(r"\s+", "", str(raw or ""))
    if not compact:
        return ""
    padded = compact + "=" * (-len(compact) % 4)
    decoders = (base64.b64decode, base64.urlsafe_b64decode)
    if "-" in compact or "_" in compact:
        decoders = (base64.urlsafe_b64decode, base64.b64decode)
    for decoder in decoders:
        try:
            return decoder(padded).decode("utf-8")
        except Exception:  # noqa: BLE001
            continue
    return ""


def decode_profile_title(raw):
    """profile-title из заголовков подписки: обычный или base64:…"""
    value = str(raw or "").strip()
    if not value:
        return ""
    body = value[7:] if value.lower().startswith("base64:") else value
    decoded = _b64decode_text(body).strip()
    if decoded and all(ch.isalnum() or ch in " ._-—()" for ch in decoded):
        return decoded[:120]
    return value[:120]


def decode_userinfo(raw):
    """subscription-userinfo: upload/download/total/expire в байтах/секундах."""
    result = {"upload": 0, "download": 0, "total": 0, "expire": 0}
    for part in str(raw or "").split(";"):
        key, sep, value = part.partition("=")
        key = key.strip().lower()
        if not sep or key not in result:
            continue
        try:
            result[key] = max(0, int(value.strip()))
        except ValueError:
            pass
    return result


def decode_subscription(text):
    text = text.strip()
    if "://" in text:
        return text.splitlines()
    decoded = _b64decode_text(text)
    if not decoded:
        return []
    return decoded.splitlines()


def parse_link(line):
    line = line.strip()
    if not line or "://" not in line:
        return None
    scheme = line.split("://", 1)[0].lower()
    if scheme == "vless":
        return parse_vless(line)
    if scheme == "vmess":
        return parse_vmess(line)
    if scheme == "trojan":
        return parse_trojan(line)
    if scheme in ("ss", "shadowsocks"):
        return parse_ss(line)
    return None


def _query(parsed):
    # «+» в query здесь обычно часть base64/path, а не пробел.
    query = parsed.query.replace("+", "%2B")
    return {key: values[-1] for key, values in urllib.parse.parse_qs(query).items()}


def _ws_transport(query, host):
    return {
        "type": "ws",
        "path": query.get("path") or "/",
        "headers": {"Host": query.get("host") or host},
    }


def _alpn_list(value):
    if isinstance(value, list):
        parts = value
    else:
        parts = re.split(r"[,\s]+", str(value or ""))
    return [str(part).strip() for part in parts if str(part).strip()]


def _transport_kind(raw):
    """Имена транспортов Xray → имена sing-box + нормализация псевдонимов."""
    kind = str(raw or "tcp").strip().lower()
    if kind in ("", "tcp", "raw", "none"):
        return "tcp"
    if kind == "websocket":
        return "ws"
    if kind == "gun":
        return "grpc"
    return kind


def _query_transport(query, host):
    """Вернуть (поддерживается, transport|None)."""
    kind = _transport_kind(query.get("type"))
    if kind == "tcp":
        return True, None
    if kind == "ws":
        return True, _ws_transport(query, host)
    if kind == "grpc":
        return True, {"type": "grpc",
                      "service_name": query.get("serviceName") or query.get("path") or ""}
    if kind == "httpupgrade":
        return True, {"type": "httpupgrade",
                      "path": query.get("path") or "/",
                      "host": query.get("host") or host}
    if kind == "http":
        return True, {"type": "http",
                      "path": query.get("path") or "/",
                      "host": [query.get("host") or host]}
    return False, None


def _vmess_transport(data, server):
    kind = _transport_kind(data.get("net"))
    if kind == "tcp":
        return True, None
    if kind == "ws":
        return True, {
            "type": "ws",
            "path": data.get("path") or "/",
            "headers": {"Host": data.get("host") or server},
        }
    if kind == "grpc":
        return True, {"type": "grpc",
                      "service_name": data.get("path") or data.get("serviceName") or ""}
    if kind == "httpupgrade":
        return True, {"type": "httpupgrade",
                      "path": data.get("path") or "/",
                      "host": data.get("host") or server}
    if kind == "http":
        return True, {"type": "http",
                      "path": data.get("path") or "/",
                      "host": [data.get("host") or server]}
    return False, None


def parse_vless(line):
    parsed = urllib.parse.urlparse(line)
    if not parsed.hostname or not parsed.username:
        return None
    query = _query(parsed)
    name = urllib.parse.unquote(parsed.fragment) or parsed.hostname
    security = (query.get("security") or "none").lower()
    tls = {"enabled": security in ("tls", "reality", "xtls")}
    if tls["enabled"]:
        tls["server_name"] = query.get("sni") or query.get("host") or parsed.hostname
        alpn = _alpn_list(query.get("alpn"))
        if alpn:
            tls["alpn"] = alpn
        fingerprint = query.get("fp") or ("chrome" if security == "reality" else "")
        if fingerprint:
            tls["utls"] = {"enabled": True, "fingerprint": fingerprint}
        if security == "reality":
            tls["reality"] = {
                "enabled": True,
                "public_key": query.get("pbk", ""),
                "short_id": query.get("sid", ""),
            }
    outbound = {
        "type": "vless",
        "tag": "proxy",
        "server": parsed.hostname,
        "server_port": parsed.port or 443,
        "uuid": parsed.username,
        "packet_encoding": "xudp",
    }
    if query.get("flow"):
        outbound["flow"] = query["flow"]
    if tls["enabled"]:
        outbound["tls"] = tls
    supported, transport = _query_transport(query, parsed.hostname)
    if not supported:
        return None
    if transport:
        outbound["transport"] = transport
    return {"name": name, "outbound": outbound}


def parse_vmess(line):
    payload = line[8:]
    try:
        raw = _b64decode_text(payload)
        data = json.loads(raw)
    except Exception:
        return None
    server = data.get("add")
    if not server:
        return None
    outbound = {
        "type": "vmess",
        "tag": "proxy",
        "server": server,
        "server_port": int(data.get("port") or 443),
        "uuid": data.get("id"),
        "security": data.get("scy") or "auto",
        "alter_id": int(data.get("aid") or 0),
    }
    tls_on = str(data.get("tls") or "").lower() in ("tls", "reality", "true")
    if tls_on:
        tls = {
            "enabled": True,
            "server_name": data.get("sni") or data.get("host") or server,
        }
        alpn = _alpn_list(data.get("alpn"))
        if alpn:
            tls["alpn"] = alpn
        security = str(data.get("tls") or "").lower()
        fingerprint = data.get("fp") or ("chrome" if security == "reality" else "")
        if fingerprint:
            tls["utls"] = {"enabled": True, "fingerprint": fingerprint}
        if security == "reality":
            tls["reality"] = {
                "enabled": True,
                "public_key": data.get("pbk", ""),
                "short_id": data.get("sid", ""),
            }
        outbound["tls"] = tls
    supported, transport = _vmess_transport(data, server)
    if not supported:
        return None
    if transport:
        outbound["transport"] = transport
    return {"name": data.get("ps") or server, "outbound": outbound}


def parse_trojan(line):
    parsed = urllib.parse.urlparse(line)
    if not parsed.hostname or not parsed.username:
        return None
    query = _query(parsed)
    security = (query.get("security") or "").lower()
    tls = {
        "enabled": True,
        "server_name": query.get("sni") or query.get("host") or parsed.hostname,
    }
    alpn = _alpn_list(query.get("alpn"))
    if alpn:
        tls["alpn"] = alpn
    fingerprint = query.get("fp") or ("chrome" if security == "reality" else "")
    if fingerprint:
        tls["utls"] = {"enabled": True, "fingerprint": fingerprint}
    if security == "reality":
        tls["reality"] = {
            "enabled": True,
            "public_key": query.get("pbk", ""),
            "short_id": query.get("sid", ""),
        }
    outbound = {
        "type": "trojan",
        "tag": "proxy",
        "server": parsed.hostname,
        "server_port": parsed.port or 443,
        "password": parsed.username,
        "tls": tls,
    }
    supported, transport = _query_transport(query, parsed.hostname)
    if not supported:
        return None
    if transport:
        outbound["transport"] = transport
    return {"name": urllib.parse.unquote(parsed.fragment) or parsed.hostname, "outbound": outbound}


def parse_ss(line):
    body = line.split("://", 1)[1]
    name = ""
    if "#" in body:
        body, name = body.split("#", 1)
        name = urllib.parse.unquote(name)
    if "@" in body:
        userinfo, hostpart = body.split("@", 1)
        try:
            method, password = base64.b64decode(
                userinfo + "=" * (-len(userinfo) % 4)).decode("utf-8").split(":", 1)
        except Exception:
            return None
        host, port = hostpart.rsplit(":", 1)
    else:
        try:
            decoded = base64.b64decode(body + "=" * (-len(body) % 4)).decode("utf-8")
        except Exception:
            return None
        method, rest = decoded.split(":", 1)
        password, hostport = rest.split("@", 1)
        host, port = hostport.rsplit(":", 1)
    return {
        "name": name or host,
        "outbound": {
            "type": "shadowsocks",
            "tag": "proxy",
            "server": host.strip("[]"),
            "server_port": int(port),
            "method": method,
            "password": password,
        },
    }


def parse_subscription(text):
    servers = []
    for line in decode_subscription(text):
        try:
            parsed = parse_link(line)
        except Exception:
            parsed = None
        if parsed:
            servers.append(parsed)
    return servers


# --------------------------------------------------------------------------- #
#  sing-box
# --------------------------------------------------------------------------- #

def ensure_binary():
    if os.path.isfile(BINARY) and os.access(BINARY, os.X_OK):
        return BINARY

    os.makedirs(os.path.dirname(BINARY), exist_ok=True)
    archive = "/tmp/sing-box.tar.gz"
    url = ("https://github.com/SagerNet/sing-box/releases/download/v%s/"
           "sing-box-%s-linux-arm64.tar.gz" % (VERSION, VERSION))
    url = common.url_guard(url, allow_http=False, allow_private=False,
                           allow_loopback=False)
    code, _, err = common.run(["/opt/bin/curl", "-L", "-f", "-s", "-m", "180",
                               "-o", archive, url], timeout=200)
    if code != 0 or not os.path.exists(archive):
        raise RuntimeError("не скачался sing-box: %s" % (err or code))
    size = os.path.getsize(archive)
    if size <= 0 or size > MAX_BINARY:
        raise RuntimeError("sing-box: недопустимый размер архива (%d байт)" % size)

    expected = str(os.environ.get("MYPULT_SINGBOX_SHA256") or "").strip().lower()
    if not expected:
        try:
            with open(BINARY_HASH, "r", encoding="utf-8") as fh:
                expected = fh.read(64).strip().split()[0].lower()
        except (OSError, IndexError):
            expected = ""
    if expected:
        digest = hashlib.sha256()
        with open(archive, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise RuntimeError("sing-box: SHA-256 не совпал")

    extract = "/tmp/sing-box-extract"
    if os.path.isdir(extract):
        shutil.rmtree(extract, ignore_errors=True)
    os.makedirs(extract, exist_ok=True)
    code, _, err = common.run(
        ["/bin/sh", "-c", "gzip -dc %s | tar -xf - -C %s" % (archive, extract)], timeout=60)
    if code != 0:
        raise RuntimeError("не распаковался sing-box: %s" % err)

    found = None
    for root, _dirs, files in os.walk(extract):
        if "sing-box" in files:
            found = os.path.join(root, "sing-box")
            break
    if not found:
        raise RuntimeError("в архиве нет sing-box")

    shutil.move(found, BINARY)
    os.chmod(BINARY, 0o755)
    return BINARY


def build_config(outbound, auto_servers=None):
    if auto_servers:
        proxies = []
        tags = []
        for index, server in enumerate(auto_servers):
            item = dict((server or {}).get("outbound") or {})
            if not item:
                continue
            item = resolve_server(item)
            tag = "proxy-%d" % index
            item["tag"] = tag
            proxies.append(item)
            tags.append(tag)
        if not tags:
            raise ValueError("Нет серверов для автовыбора")
        proxies.append({
            "type": "urltest",
            "tag": "auto",
            "outbounds": tags,
            # sing-box сам тестирует серверы и переключается на лучший.
            # Адрес по IP: проверка не зависит от DNS, который сам идёт
            # через этот же туннель.
            "url": "https://1.1.1.1/cdn-cgi/trace",
            "interval": "3m",
            "tolerance": 50,
        })
        proxies.append({"type": "direct", "tag": "direct"})
        proxies.append({"type": "dns", "tag": "dns-out"})
        outbounds = proxies
        final = "auto"
        proxy_tag = "auto"
    else:
        outbounds = [outbound, {"type": "direct", "tag": "direct"},
                     {"type": "dns", "tag": "dns-out"}]
        final = "proxy"
        proxy_tag = "proxy"
    return {
        "log": {"level": "info", "timestamp": True, "output": LOG},
        "dns": {
            # DoH по TCP внутри туннеля: имена работают даже на серверах,
            # которые не пропускают UDP/DNS. Запросы к локальному DNS
            # роутера (частные адреса) при этом идут напрямую.
            "strategy": "prefer_ipv4",
            "servers": [
                {"tag": "dns-local", "address": "223.5.5.5", "detour": "direct"},
                {"tag": "dns-proxy", "address": "https://1.1.1.1/dns-query",
                 "detour": proxy_tag},
            ],
            "final": "dns-proxy",
        },
        "inbounds": [{
            "type": "tun",
            "tag": "tun-in",
            "interface_name": TUN,
            "address": ["172.19.0.1/30"],
            "mtu": 1500,
            "auto_route": True,
            "strict_route": False,
            "stack": "gvisor",
            "sniff": True,
        }],
        "outbounds": outbounds,
        "route": {
            "rules": [
                {
                    "ip_cidr": ["127.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10",
                                "169.254.0.0/16", "172.16.0.0/12",
                                "192.168.0.0/16"],
                    "outbound": "direct",
                },
                # Публичный DNS от приложений не отправляем сырым UDP через
                # VPN: его резолвит sing-box через DoH (TCP) внутри туннеля.
                {"port": 53, "outbound": "dns-out"},
            ],
            "final": final,
            "auto_detect_interface": True,
        },
    }


def read_pid():
    try:
        with open(PIDFILE, "r", encoding="utf-8") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def pid_alive(pid):
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running():
    pid = read_pid()
    return pid_alive(pid), pid


def log_tail(lines=25):
    try:
        with open(LOG, "r", encoding="utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:])
    except OSError:
        return ""


def stop():
    pid = read_pid()
    if pid and pid_alive(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        for _ in range(30):
            if not pid_alive(pid):
                break
            time.sleep(0.1)
        if pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    try:
        os.remove(PIDFILE)
    except OSError:
        pass
    return True


def resolve_server(outbound):
    """Разрешить домен сервера до IP до поднятия туннеля.

    Иначе sing-box резолвит адрес прокси через собственный DNS, который идёт
    через этот же прокси — классический loopback.
    """
    import ipaddress
    import socket

    server = outbound.get("server")
    if not server:
        return outbound
    try:
        ipaddress.ip_address(server)
        return outbound
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(server, outbound.get("server_port", 443), socket.AF_INET)
        if infos:
            outbound = dict(outbound)
            outbound["server"] = infos[0][4][0]
    except OSError:
        pass
    return outbound


def ping_server(server, timeout=2.5):
    """Проверить TCP-доступность сервера: резолв, соединение и задержка.

    ICMP часто закрыт у VPN-хостов, поэтому для списка подписки полезнее
    TCP-проверка того же host:port, к которому затем подключается sing-box.
    """
    outbound = server.get("outbound") or {}
    host = str(outbound.get("server") or "").strip()
    port = common.to_int(outbound.get("server_port"), default=443, lo=1, hi=65535)
    result = {
        "index": server.get("index"),
        "name": server.get("name") or host or "сервер",
        "type": outbound.get("type"),
        "sub": server.get("sub"),
        "sub_name": server.get("sub_name"),
        "key": server.get("key"),
        "transport": protocol_meta(outbound)["transport"],
        "security": protocol_meta(outbound)["security"],
        "ok": False,
        "ms": None,
        "error": None,
    }
    if not host:
        result["error"] = "нет адреса"
        return result
    started = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            elapsed = time.monotonic() - started
        result["ok"] = True
        result["ms"] = max(1, int(round(elapsed * 1000)))
    except socket.timeout:
        result["error"] = "таймаут"
    except OSError as exc:
        result["error"] = str(exc)[:120] or "нет ответа"
    return result


def protocol_meta(outbound):
    """Транспорт и тип шифрования сервера — для списка и диагностики."""
    outbound = outbound or {}
    tls = outbound.get("tls") or {}
    security = "none"
    if tls.get("enabled"):
        security = "reality" if (tls.get("reality") or {}).get("enabled") else "tls"
    transport = (outbound.get("transport") or {}).get("type") or "tcp"
    return {"transport": transport, "security": security}


def ping_servers(servers, timeout=2.5, workers=12, deadline=30.0):
    """Проверить все серверы подписки параллельно, сохранив их порядок.

    Общий дедлайн важен: DNS-резолв не ограничивается socket-таймаутом,
    поэтому зависший lookup не должен держать CGI дольше запроса панели.
    """
    items = list(enumerate(servers or []))
    if not items:
        return []
    results = [None] * len(items)
    pending = queue.Queue()
    for pair in items:
        pending.put(pair)

    def worker():
        while True:
            try:
                index, server = pending.get_nowait()
            except queue.Empty:
                return
            data = dict(server) if isinstance(server, dict) else {}
            data["index"] = index
            results[index] = ping_server(data, timeout=timeout)

    # Обычный ThreadPoolExecutor дожидается всех потоков при выходе из
    # процесса, поэтому для общего дедлайна используем daemon-потоки.
    limit = max(1, min(int(workers or 1), len(items)))
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(limit)]
    for thread in threads:
        thread.start()
    stop = time.monotonic() + max(0.1, float(deadline))
    for thread in threads:
        thread.join(max(0.0, stop - time.monotonic()))
    out = []
    for index, server in items:
        result = results[index]
        if result is None:
            data = dict(server) if isinstance(server, dict) else {}
            result = {
                "index": index,
                "name": data.get("name") or "сервер",
                "type": (data.get("outbound") or {}).get("type"),
                "ok": False,
                "ms": None,
                "error": "таймаут проверки",
            }
        out.append(result)
    return out


def tunnel_online(timeout=4.0):
    """Проверить, что трафик через поднятый tun0 доходит до интернета.

    Запрос идёт обычным curl, то есть по системному маршруту через tun.
    Поэтому «сервер принял TCP» ещё не значит, что VPN работает: эта
    проверка ловит именно случай, когда интернет через туннель пропал.
    """
    for url in TUNNEL_PROBES:
        code, out, err = common.run(
            ["/opt/bin/curl", "-4", "-s", "-o", "/dev/null",
             "-w", "%{http_code}", "-m", str(timeout), url],
            timeout=timeout + 3)
        if code == 127 and "not found" in (err or ""):
            # curl нет — проверить нечем; не выключаем рабочий VPN из-за этого.
            return True
        answer = (out or "").strip()
        if code == 0 and answer.isdigit() and 200 <= int(answer) < 400:
            return True
    return False


def wait_tunnel(attempts=3, pause=1.5, timeout=4.0):
    """Подождать, пока туннель начнёт пропускать трафик."""
    attempts = max(1, int(attempts))
    for index in range(attempts):
        if tunnel_online(timeout=timeout):
            return True
        if index + 1 < attempts:
            time.sleep(pause)
    return False


def start_selected():
    """Поднять VPN: выбранный сервер или автовыбор по настройке."""
    settings = load_settings()
    servers = settings.get("servers") or []
    if not servers:
        return False
    if settings.get("auto"):
        start(None, auto_servers=auto_order(settings))
        return True
    start(servers[selected_index(settings)]["outbound"])
    return True


def restart_if_running():
    """Перезапустить активный туннель на выбранном сервере после сети.

    Нужен сторожу Wi-Fi: после долгого отсутствия сети sing-box может
    сохранить старые маршруты tun0. Возвращает False, если VPN был выключен.
    """
    alive, _ = running()
    if not alive:
        return False
    return start_selected()


def start(outbound, auto_servers=None, verify=True):
    stop()
    os.makedirs(VPN_DIR, exist_ok=True)
    if auto_servers:
        config = build_config(None, auto_servers=auto_servers)
    else:
        outbound = resolve_server(outbound)
        config = build_config(outbound)
    with open(CONFIG, "w", encoding="utf-8") as fh:
        json.dump(config, fh, ensure_ascii=False, indent=2)
    os.chmod(CONFIG, 0o600)

    binary = ensure_binary()

    code, out, err = common.run([binary, "check", "-c", CONFIG], timeout=30)
    if code != 0:
        raise RuntimeError("конфиг не прошёл проверку: %s" % ((err or out).strip()[:400]))

    # Лог прошлых запусков только путает — начинаем с чистого листа.
    try:
        open(LOG, "wb").close()
    except OSError:
        pass

    with open(LOG, "ab") as log_file:
        proc = subprocess.Popen(
            [binary, "run", "-c", CONFIG],
            stdout=log_file, stderr=subprocess.STDOUT,
            start_new_session=True, close_fds=True,
        )
    with open(PIDFILE, "w", encoding="utf-8") as fh:
        fh.write(str(proc.pid))

    time.sleep(2.5)
    if proc.poll() is not None:
        raise RuntimeError("sing-box завершился: %s" % log_tail(6))
    if verify and not wait_tunnel():
        # Не оставляем колонку без интернета: если туннель не пропускает
        # трафик, выключаем его и показываем ошибку с логом sing-box.
        stop()
        raise RuntimeError(
            "туннель поднят, но интернет через него не работает — VPN остановлен. "
            "Сервер не подходит или заблокирован.")

    return proc.pid


def status():
    alive, pid = running()
    settings = load_settings()
    servers = settings.get("servers") or []
    subs = settings.get("subscriptions") or []
    names = {item.get("id"): item.get("name") for item in subs}
    counts = {}
    for item in servers:
        sub_id = item.get("sub")
        counts[sub_id] = counts.get(sub_id, 0) + 1
    selected = selected_index(settings)
    return {
        "ok": True,
        "running": alive,
        "pid": pid if alive else None,
        "tun": os.path.exists("/sys/class/net/%s" % TUN),
        "binary": os.path.isfile(BINARY),
        "url_set": bool(subs),
        "url_hint": mask_url(subs[0].get("url")) if subs else None,
        "servers": [{"index": i, "key": item.get("key"), "name": item.get("name"),
                     "sub": item.get("sub"), "sub_name": names.get(item.get("sub"), ""),
                     "type": item.get("outbound", {}).get("type"),
                     "transport": protocol_meta(item.get("outbound"))["transport"],
                     "security": protocol_meta(item.get("outbound"))["security"]}
                    for i, item in enumerate(servers)],
        "subscriptions": [{
            "id": item.get("id"),
            "name": item.get("name"),
            "url_hint": mask_url(item.get("url")),
            "updated": item.get("updated") or 0,
            "servers": counts.get(item.get("id"), 0),
            "upload": item.get("upload") or 0,
            "download": item.get("download") or 0,
            "total": item.get("total") or 0,
            "expire": item.get("expire") or 0,
            "truncated": bool(item.get("truncated")),
        } for item in subs],
        "selected": selected,
        "selected_key": (servers[selected].get("key") if servers else ""),
        "auto": bool(settings.get("auto")),
        "autostart": os.path.exists(AUTOSTART),
        "log": log_tail(10) if alive else None,
    }


# --------------------------------------------------------------------------- #
#  Точка входа
# --------------------------------------------------------------------------- #

def main():
    data = common.params()

    if common.truthy(data.get("log")):
        common.ok(log=log_tail(120))
        return

    if data.get("url") is not None:
        url = str(data.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            common.fail(400, "Нужна https-ссылка на подписку")
            return
        settings = load_settings()
        existing = find_subscription(settings, subscription_id(url))
        if existing is None:
            existing = next((item for item in settings.get("subscriptions") or []
                             if item.get("url") == url), None)
        if existing is None and len(settings.get("subscriptions") or []) >= MAX_SUBSCRIPTIONS:
            common.fail(409, "Слишком много подписок (максимум %d)" % MAX_SUBSCRIPTIONS)
            return
        try:
            text, headers = fetch_subscription(url)
        except ValueError as exc:
            common.fail(400, "Некорректный адрес подписки: %s" % exc)
            return
        except Exception as exc:  # noqa: BLE001
            common.fail(502, "Не удалось скачать подписку: %s" % exc)
            return
        servers = parse_subscription(text)
        if not servers:
            common.fail(422, "В подписке не найдено поддерживаемых серверов",
                        hint="поддерживаются vless, vmess, trojan, shadowsocks")
            return
        try:
            settings, count, updated = apply_subscription(settings, url, servers, headers)
        except ValueError as exc:
            code = 409 if ("Слишком много" in str(exc) or "лимит" in str(exc)) else 422
            common.fail(code, str(exc))
            return
        save_settings(settings)
        result = status()
        result.update({"subscription_id": subscription_id(url), "count": count,
                       "updated": bool(updated)})
        common.respond(200, result)
        return

    if data.get("refresh") is not None:
        sub_id = str(data.get("refresh") or "").strip()
        settings = load_settings()
        subscription = find_subscription(settings, sub_id)
        if subscription is None:
            common.fail(404, "Подписка не найдена")
            return
        url = str(subscription.get("url") or "").strip()
        if not url:
            common.fail(400, "У этой подписки нет ссылки для обновления")
            return
        try:
            text, headers = fetch_subscription(url)
        except ValueError as exc:
            common.fail(400, "Некорректный адрес подписки: %s" % exc)
            return
        except Exception as exc:  # noqa: BLE001
            common.fail(502, "Не удалось обновить подписку: %s" % exc)
            return
        servers = parse_subscription(text)
        if not servers:
            common.fail(422, "В подписке не найдено поддерживаемых серверов")
            return
        try:
            settings, count, _updated = apply_subscription(settings, url, servers, headers)
        except ValueError as exc:
            code = 409 if ("Слишком много" in str(exc) or "лимит" in str(exc)) else 422
            common.fail(code, str(exc))
            return
        save_settings(settings)
        result = status()
        result.update({"refreshed": sub_id, "count": count})
        common.respond(200, result)
        return

    if data.get("delete_sub") is not None:
        sub_id = str(data.get("delete_sub") or "").strip()
        settings = load_settings()
        if find_subscription(settings, sub_id) is None:
            common.fail(404, "Подписка не найдена")
            return
        settings = delete_subscription(settings, sub_id)
        save_settings(settings)
        result = status()
        result.update({"deleted": sub_id})
        common.respond(200, result)
        return

    if common.truthy(data.get("start")):
        settings = load_settings()
        servers = settings.get("servers") or []
        if not servers:
            common.fail(400, "Сначала сохраните подписку", hint="POST {\"url\": \"https://...\"}")
            return
        current = selected_index(settings)
        if data.get("index") is not None:
            index = common.to_int(data.get("index"), default=current,
                                  lo=0, hi=len(servers) - 1)
        else:
            index = current
        verify = True
        if "verify" in data:
            verify = common.truthy(data.get("verify"))
        try:
            if settings.get("auto"):
                pid = start(None, auto_servers=auto_order(settings), verify=verify)
                server_name = "автовыбор"
            else:
                pid = start(servers[index]["outbound"], verify=verify)
                server_name = servers[index].get("name")
        except Exception as exc:  # noqa: BLE001
            common.fail(502, "VPN не поднялся: %s" % exc, log=log_tail(20))
            return
        if not settings.get("auto"):
            settings["selected"] = index
            settings["selected_key"] = servers[index].get("key") or ""
            save_settings(settings)
        time.sleep(0.5)
        common.ok(running=True, pid=pid, tun=os.path.exists("/sys/class/net/%s" % TUN),
                  server=server_name)
        return

    if common.truthy(data.get("stop")):
        stop()
        common.ok(running=False)
        return

    if "auto" in data:
        settings = load_settings()
        enabled = common.truthy(data.get("auto"))
        settings["auto"] = enabled
        servers = settings.get("servers") or []
        save_settings(settings)
        if running()[0] and servers:
            try:
                if enabled:
                    start(None, auto_servers=auto_order(settings))
                else:
                    index = selected_index(settings)
                    start(servers[index]["outbound"])
            except Exception as exc:  # noqa: BLE001
                common.fail(502, "VPN не перезапустился: %s" % exc,
                            log=log_tail(20))
                return
        common.respond(200, status())
        return

    if data.get("action") == "ping" or common.truthy(data.get("ping")):
        settings = load_settings()
        servers = settings.get("servers") or []
        if not servers:
            common.fail(400, "Сначала сохраните подписку")
            return
        if running()[0]:
            common.fail(409, "VPN включён: проверка идёт через туннель. "
                             "Выключите VPN, чтобы проверить серверы напрямую",
                        hint="при включённом VPN «Проверить пинг» показывает "
                             "доступность через туннель, а не прямой доступ к серверам")
            return
        try:
            sub_names = {item.get("id"): item.get("name")
                         for item in settings.get("subscriptions") or []}
            pingable = [dict(item, sub_name=sub_names.get(item.get("sub"), ""))
                        for item in servers]
            if data.get("index") is not None:
                index = common.to_int(data.get("index"), default=0,
                                      lo=0, hi=len(servers) - 1)
                server = dict(pingable[index])
                server["index"] = index
                results = ping_servers([server], workers=1, deadline=8.0)
            else:
                results = ping_servers(pingable)
        except Exception as exc:  # noqa: BLE001
            common.fail(500, "Проверка серверов не удалась: %s" % exc)
            return
        common.respond(200, {"ok": True, "servers": results})
        return

    if "autostart" in data:
        try:
            if common.truthy(data.get("autostart")):
                with open(AUTOSTART, "w", encoding="utf-8") as fh:
                    fh.write("1\n")
                os.chmod(AUTOSTART, 0o600)
            else:
                os.remove(AUTOSTART)
        except OSError:
            pass
        common.respond(200, status())
        return

    common.respond(200, status())


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
    except Exception as exc:  # noqa: BLE001
        try:
            common.fail(500, "Внутренняя ошибка vpn.py: %s" % exc)
        except Exception:
            pass
