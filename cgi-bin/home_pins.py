#!/opt/bin/python3
# -*- coding: utf-8 -*-
"""Закреплённые карточки на главной странице панели.

    POST /cgi-bin/home_pins.py {}              — прочитать список
    POST /cgi-bin/home_pins.py {"pins":[...]}  — сохранить список

Список хранится на станции, чтобы он был одинаковым на телефоне и компьютере.
Файл `/data/mypult/home_pins.json` отсутствует до первого сохранения:
тогда панель переносит туда свой локальный выбор или значение по умолчанию.
"""

from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common  # noqa: E402

STORE = "/data/mypult/home_pins.json"
MAX_PINS = 64
PIN_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")


def clean_pins(items):
    """Оставить только безопасные уникальные id карточек."""
    result = []
    if not isinstance(items, list):
        return result
    for item in items:
        if not isinstance(item, str):
            continue
        value = item.strip()
        if not PIN_ID_RE.match(value) or value in result:
            continue
        result.append(value)
        if len(result) >= MAX_PINS:
            break
    return result


def load_pins():
    """Список с диска; None означает, что файла ещё нет."""
    data = common.read_json(STORE, None)
    if not isinstance(data, dict) or not isinstance(data.get("pins"), list):
        return None
    return clean_pins(data.get("pins"))


def save_pins(items):
    pins = clean_pins(items)
    common.write_json(STORE, {"pins": pins}, indent=2, mode=0o600)
    return pins


def main():
    data = common.params()
    if "pins" in data:
        if not isinstance(data.get("pins"), list):
            common.fail(400, "pins: нужен список")
            return
        common.ok(pins=save_pins(data.get("pins")))
        return
    pins = load_pins()
    common.ok(pins=pins, exists=pins is not None)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        pass
    except Exception as exc:  # noqa: BLE001
        try:
            common.fail(500, "Внутренняя ошибка home_pins.py: %s" % exc)
        except Exception:
            pass
