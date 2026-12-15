#!/opt/bin/python3
# -*- coding: utf-8 -*-
"""Локальный будильник пульта.

Живёт в голосовом демоне: проверяет alarms.json раз в 5 секунд, включает
радио/фразу Алисы, плавно поднимает громкость, мигает кольцом и выключается
по кнопке Алисы, голосу («стоп»), таймауту или команде из панели.
"""

from __future__ import annotations

import datetime
import json
import math
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, "/data/myweb/cgi-bin")
import common  # noqa: E402
import display  # noqa: E402
import glagol  # noqa: E402
import volume  # noqa: E402

DATA = "/data/mypult/alarms.json"
STATE = "/tmp/mypult-alarm-state.json"
CMD = "/tmp/mypult-alarm-cmd.json"
FIRED = "/tmp/mypult-alarm-fired.json"
SNOOZE = "/data/mypult/alarm_snooze.json"
MAIND_LOG = "/data/quasar/daemons_logs/maind.log"
DEFAULT = {"alarms": []}
# Если колонка перезагрузилась/обновилась в момент срабатывания, будильник
# догоняем в пределах этого окна, а не теряем до следующего дня.
CATCHUP_MINUTES = 5
# Отложенный будильник, проспавший дольше этого окна (например, колонка
# стояла выключенной), не звоним задним числом — просто забываем.
SNOOZE_GRACE = 60


def log(message):
    try:
        common.log("alarm", message)
    except Exception:  # noqa: BLE001
        pass


def read_alarms():
    data = common.read_json(DATA, dict(DEFAULT)) or {}
    alarms = data.get("alarms")
    return alarms if isinstance(alarms, list) else []


def write_state(state):
    try:
        common.write_json(STATE, state)
    except Exception:  # noqa: BLE001
        pass


class AlarmScheduler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True, name="alarm-scheduler")
        self.stop_event = threading.Event()
        # _lock защищает ringing/state/снапшоты, _control сериализует
        # переходы «начать звонок» и «остановить звонок» вместе с их
        # блокирующими побочными эффектами (display/glagol/громкость).
        self._lock = threading.RLock()
        self._control = threading.RLock()
        self._generation = 0
        self._fire_active = False
        self._starting = False
        self.ringing = None
        self.snooze_until = 0.0
        self.snooze_alarm = None
        self._load_snooze()
        self.fired = self._load_fired()
        self.base_volume = None
        self._mixer = None
        self.log_offset = 0
        self.quiet_checks = 0
        self.last_check = 0.0

    # -- служебное --------------------------------------------------------- #

    def _load_snooze(self):
        data = common.read_json(SNOOZE, {}) or {}
        if not isinstance(data, dict):
            data = {}
        alarm = data.get("alarm")
        try:
            until = float(data.get("until") or 0)
        except (TypeError, ValueError):
            until = 0.0
        if not (isinstance(alarm, dict) and math.isfinite(until) and until > 0):
            # Битый/недописанный файл не должен оставаться на диске навсегда.
            self._clear_snooze()
            return
        # После долгого простоя запись уже истекла: не звоним задним числом.
        # Возраст записи — по saved (его пишет _save_snooze). Старые файлы без
        # saved считаем по until; свежий файл с until в прошлом разберёт tick().
        saved = None
        try:
            raw_saved = data.get("saved")
            if raw_saved is not None:
                saved = float(raw_saved)
        except (TypeError, ValueError):
            saved = None
        saved_recent = (saved is not None and math.isfinite(saved)
                        and time.time() - saved <= SNOOZE_GRACE)
        if time.time() - until > SNOOZE_GRACE and not saved_recent:
            log("отложенный будильник устарел — отбрасываю")
            self._clear_snooze()
            return
        self.snooze_alarm = alarm
        self.snooze_until = until

    def _save_snooze(self):
        try:
            if self.snooze_alarm and self.snooze_until:
                common.write_json(SNOOZE, {"until": self.snooze_until,
                                           "saved": time.time(),
                                           "alarm": self.snooze_alarm})
            else:
                self._clear_snooze()
        except OSError:
            pass

    def _clear_snooze(self):
        self.snooze_until = 0.0
        self.snooze_alarm = None
        try:
            os.unlink(SNOOZE)
        except OSError:
            pass

    def _load_fired(self):
        data = common.read_json(FIRED, {"keys": []}) or {}
        keys = data.get("keys") if isinstance(data.get("keys"), list) else []
        return set(str(key) for key in keys[-200:])

    def _save_fired(self):
        try:
            common.write_json(FIRED, {"keys": sorted(self.fired)[-200:]})
        except OSError:
            pass

    def _key(self, alarm, now):
        return "%s|%s|%s" % (alarm.get("id"), now.strftime("%Y-%m-%d"),
                             alarm.get("time"))

    def _is_once(self, alarm):
        if "once" in alarm:
            return bool(alarm.get("once"))
        # Старые записи без флага: пустые дни означали «один раз».
        return not (alarm.get("days") or [])

    def _due(self, alarm, now):
        if not alarm.get("enabled"):
            return False
        try:
            hour, minute = [int(part) for part in str(alarm.get("time") or "").split(":")]
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        except (TypeError, ValueError):
            return False
        if target.date() != now.date():
            return False
        delta = (now - target).total_seconds() / 60.0
        if delta < 0 or delta > CATCHUP_MINUTES:
            return False
        if self._is_once(alarm):
            return True
        days = alarm.get("days") or []
        return now.isoweekday() in days

    def _disable_once(self, alarm_id):
        """Одноразовый будильник выключаем до звонка, чтобы не повторился."""
        data = common.read_json(DATA, {"alarms": []}) or {}
        alarms = data.get("alarms") if isinstance(data.get("alarms"), list) else []
        changed = False
        for alarm in alarms:
            if alarm.get("id") == alarm_id and alarm.get("enabled", True):
                alarm["enabled"] = False
                changed = True
        if changed:
            common.write_json(DATA, data)
            log("одноразовый будильник выключен: %s" % alarm_id)

    # -- цикл -------------------------------------------------------------- #

    def run(self):
        while not self.stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001
                log("tick: %s" % exc)
            self.stop_event.wait(3)

    def _now(self):
        """Местное время будильника: пояс панели (браузера), иначе — станции."""
        try:
            from zoneinfo import ZoneInfo
            name = str((common.read_json(DATA, {}) or {}).get("timezone") or "")
            if name:
                return datetime.datetime.now(ZoneInfo(name))
        except Exception:  # noqa: BLE001
            pass
        return datetime.datetime.now().astimezone()

    def tick(self):
        self.handle_command()
        with self._lock:
            ringing = self.ringing
            starting = self._starting or self._fire_active
        if ringing or starting:
            if ringing:
                self.check_ringing()
            return
        now = self._now()
        now_ts = time.time()
        with self._lock:
            snooze_until = self.snooze_until
        if snooze_until and now_ts >= snooze_until:
            with self._lock:
                alarm = self.snooze_alarm
                until = self.snooze_until
                self._clear_snooze()
            if alarm and (now_ts - until) <= SNOOZE_GRACE:
                self._start_fire(alarm, snoozed=True)
            else:
                log("отложенный будильник устарел — не звоню")
            return
        for alarm in read_alarms():
            if not self._due(alarm, now):
                continue
            key = self._key(alarm, now)
            if key in self.fired:
                continue
            self.fired.add(key)
            self._save_fired()
            if self._is_once(alarm):
                self._disable_once(alarm.get("id"))
            self._start_fire(alarm)
            return

    def handle_command(self):
        command = common.read_json(CMD, None)
        if not command or not isinstance(command, dict):
            return
        try:
            os.remove(CMD)
        except OSError:
            pass
        action = str(command.get("cmd") or "")
        if action == "dismiss":
            with self._control:
                if self.ringing:
                    self.stop("dismiss")
        elif action == "snooze":
            with self._control:
                with self._lock:
                    ringing = self.ringing
                    alarm = ringing.get("alarm") if isinstance(ringing, dict) else None
                if alarm:
                    try:
                        minutes = max(1, min(60, int(alarm.get("snooze") or 5)))
                    except (TypeError, ValueError):
                        minutes = 5
                    self.stop("snooze")
                    with self._lock:
                        self.snooze_alarm = alarm
                        self.snooze_until = time.time() + minutes * 60
                        self._save_snooze()
                    log("отложен на %d мин" % minutes)
        elif action == "test":
            alarm = next((item for item in read_alarms()
                          if item.get("id") == command.get("id")), None)
            if alarm:
                # Запуск может занять до 120 с (свой звук) — только отдельный
                # поток, иначе планировщик перестанет читать команды.
                self._start_fire(alarm, test=True)

    # -- громкость --------------------------------------------------------- #

    def _volume_percent(self):
        try:
            state = ((glagol.send({"command": "softwareVersion"},
                                  timeout=6) or {}).get("state") or {})
            return int(round(float(state.get("volume") or 0.5) * 100))
        except Exception:  # noqa: BLE001
            return 50

    def _set_volume(self, percent):
        """Громкость через ALSA: sendText «громкость» перебивает запуск радио."""
        if self._mixer is None:
            try:
                amixer = volume.find_amixer()
                choice = None
                if amixer:
                    choice, _ = volume.discover(amixer)
                self._mixer = (amixer, choice) if amixer and choice else False
            except Exception:  # noqa: BLE001
                self._mixer = False
        mixer = self._mixer
        if mixer:
            amixer, choice = mixer
            try:
                ok, _ = volume.sset(amixer, choice.get("card"),
                                    choice.get("control"),
                                    "%d%%" % max(0, min(100, int(percent))))
                if ok:
                    return
            except Exception:  # noqa: BLE001
                pass
        level = max(0, min(10, int(round(percent / 10.0))))
        try:
            glagol.send({"command": "sendText",
                         "text": "громкость %d" % level}, timeout=15)
        except Exception:  # noqa: BLE001
            pass

    def _ramp(self, target, seconds, generation=None, base_volume=None):
        if generation is None:
            with self._lock:
                ringing = self.ringing
                if isinstance(ringing, dict):
                    generation = ringing.get("generation")
                if base_volume is None:
                    base_volume = self.base_volume

        def current():
            with self._lock:
                if generation is None:
                    return self.ringing is not None
                return self._is_current_locked(generation)

        start = max(1, min(10, target))
        if not current():
            return
        self._set_volume(start)
        if not current():
            self._restore_if_idle(base_volume, generation)
            return
        if seconds <= 0:
            self._set_volume(target)
            if not current():
                self._restore_if_idle(base_volume, generation)
            return
        steps = max(1, int(seconds / 3))

        def run():
            for step in range(1, steps + 1):
                if not current():
                    return
                self._set_volume(start + (target - start) * step / steps)
                if not current():
                    self._restore_if_idle(base_volume, generation)
                    return
                time.sleep(seconds / steps)

        threading.Thread(target=run, daemon=True, name="alarm-ramp").start()

    # -- запуск и остановка ------------------------------------------------ #

    def _start_fire(self, alarm, **kwargs):
        """Запуск будильника в отдельном потоке.

        Раньше fire() крутился прямо в tick(): запуск своего звука мог занять
        до 120 с, и на это время планировщик переставал видеть команды
        «выключить/отложить» и следующие будильники.
        """
        with self._lock:
            if self.ringing is not None or self._fire_active or self._starting:
                return False
            self._starting = True
            token = self._generation
        thread = threading.Thread(target=self._fire_entry, args=(alarm, token),
                                  kwargs=kwargs,
                                  daemon=True, name="alarm-fire")
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                if self._generation == token:
                    self._starting = False
            log("fire: %s" % exc)
            return False
        return True

    def _fire_entry(self, alarm, token, **kwargs):
        """Поток запуска: токен поколения отсекает старт после stop/dismiss."""
        try:
            with self._lock:
                if self._generation != token:
                    return False
            return self.fire(alarm, **kwargs)
        finally:
            with self._lock:
                self._starting = False

    def _is_current_locked(self, generation):
        ringing = self.ringing
        return (isinstance(ringing, dict)
                and ringing.get("generation") == generation
                and self._generation == generation)

    def _is_current(self, generation):
        with self._lock:
            return self._is_current_locked(generation)

    def _restore_if_idle(self, base_volume, generation):
        """Поздно пришедшая команда громкости не должна перебить stop()."""
        if base_volume is None or generation is None:
            return
        with self._lock:
            if self.ringing is not None:
                return
            if self._generation != generation + 1:
                return
        self._set_volume(base_volume)

    def _begin_fire(self, alarm, snoozed=False, test=False):
        if not isinstance(alarm, dict):
            log("fire: битый будильник")
            return None
        with self._control:
            with self._lock:
                if self._fire_active or self.ringing is not None:
                    return None
                label = alarm.get("label") or alarm.get("text") or "Будильник"
                state = {
                    "ringing": True,
                    "id": alarm.get("id"),
                    "label": label,
                    "mode": alarm.get("mode") or "radio",
                    "started": int(time.time()),
                    "snoozed": snoozed,
                    "test": test,
                }
                self._generation += 1
                generation = self._generation
                self._fire_active = True
                self._starting = False
                self.ringing = {
                    "alarm": alarm,
                    "started": time.time(),
                    "state": state,
                    "generation": generation,
                }
                self.quiet_checks = 0
                self.last_check = 0.0
                self.log_offset = 0
                if snoozed:
                    self._clear_snooze()
                # Состояние и self.ringing выставляются одной критической
                # секцией ДО запуска источника — dismiss/snooze теперь видят
                # звонок, даже пока источник ещё стартует.
                write_state(state)
                return generation

    def fire(self, alarm, snoozed=False, test=False):
        try:
            generation = self._begin_fire(alarm, snoozed=snoozed, test=test)
        except Exception as exc:  # noqa: BLE001
            log("fire: %s" % exc)
            return False
        if generation is None:
            return False
        return self._fire_worker(generation, alarm, snoozed=snoozed, test=test)

    def _start_source(self, alarm):
        mode = alarm.get("mode")
        if mode == "query":
            glagol.send({"command": "sendText",
                         "text": alarm.get("text") or "доброе утро"},
                        timeout=20)
        elif mode == "music":
            glagol.send({"command": "sendText",
                         "text": "включи " + (alarm.get("text") or "мою волну")},
                        timeout=20)
        elif mode == "sound":
            sound_id = str(alarm.get("text") or "")
            req = urllib.request.Request(
                "http://127.0.0.1:8055/cgi-bin/sounds.py",
                data=json.dumps({"play_custom": sound_id}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=120).read()
        else:
            glagol.send({"command": "sendText",
                         "text": "включи радио " + (alarm.get("text") or "Европа Плюс")},
                        timeout=20)

    def _fire_worker(self, generation, alarm, snoozed=False, test=False):
        base = None
        try:
            with self._lock:
                if not self._is_current_locked(generation):
                    return False
                if snoozed:
                    self._clear_snooze()
            base = self._volume_percent()
            with self._lock:
                if not self._is_current_locked(generation):
                    return False
                self.base_volume = base
            try:
                offset = os.path.getsize(MAIND_LOG)
            except OSError:
                offset = 0
            with self._lock:
                if not self._is_current_locked(generation):
                    return False
                self.log_offset = offset
            target = max(0, min(100, int(alarm.get("volume") or 40)))
            # Сначала тихо, потом включаем источник и плавно поднимаем ALSA.
            self._set_volume(max(1, min(10, target)))
            if not self._is_current(generation):
                self._restore_if_idle(base, generation)
                return False
            try:
                display.animation_play("alice_listening")
            except Exception:  # noqa: BLE001
                pass
            if not self._is_current(generation):
                return False
            try:
                self._start_source(alarm)
            except Exception:  # noqa: BLE001
                pass
            # Пока источник стартовал (до 120 с), будильник могли выключить
            # или отложить. Тогда не поднимаем громкость и не пишем state.
            if not self._is_current(generation):
                return False
            self._ramp(target, int(alarm.get("ramp") or 0),
                       generation=generation, base_volume=base)
            label = alarm.get("label") or alarm.get("text") or "Будильник"
            log("старт %s (%s)" % (label, "тест" if test else "будильник"))
            return True
        except Exception as exc:  # noqa: BLE001
            log("fire: %s" % exc)
            with self._control:
                with self._lock:
                    current = self._is_current_locked(generation)
                if current:
                    self.stop("error")
                else:
                    self._restore_if_idle(base, generation)
            return False
        finally:
            with self._lock:
                if self._generation == generation:
                    self._fire_active = False

    def _button_pressed(self):
        try:
            size = os.path.getsize(MAIND_LOG)
        except OSError:
            return False
        if size < self.log_offset:
            self.log_offset = 0
        if size == self.log_offset:
            return False
        try:
            with open(MAIND_LOG, "rb") as fh:
                fh.seek(self.log_offset)
                chunk = fh.read(size - self.log_offset)
        except OSError:
            return False
        self.log_offset = size
        return b"Button click: activate" in chunk or b"VOICEPRINT_MATCH" in chunk

    def check_ringing(self):
        with self._lock:
            ringing = self.ringing
            last_check = self.last_check
        if not isinstance(ringing, dict):
            return
        now = time.time()
        alarm = ringing.get("alarm")
        if not isinstance(alarm, dict):
            alarm = {}
        try:
            stop_after = int(alarm.get("stop_after") or 0)
        except (TypeError, ValueError):
            stop_after = 0
        started = ringing.get("started") or now
        if stop_after and now - started > stop_after * 60:
            self.stop("timeout")
            return
        if now - last_check < 8:
            return
        with self._lock:
            self.last_check = now
        if self._button_pressed():
            self.stop("button")
            return
        try:
            state = ((glagol.send({"command": "softwareVersion"},
                                  timeout=6) or {}).get("state") or {})
            playing = bool(state.get("playing"))
        except Exception:  # noqa: BLE001
            playing = True
        if not playing and now - started > 10:
            with self._lock:
                self.quiet_checks += 1
                quiet = self.quiet_checks
            if quiet >= 3:
                self.stop("ended")
        else:
            with self._lock:
                self.quiet_checks = 0

    def stop(self, why):
        with self._control:
            with self._lock:
                ringing = self.ringing
                state = ringing.get("state") if isinstance(ringing, dict) else {}
                if not isinstance(state, dict):
                    state = {}
                base = self.base_volume
                self.ringing = None
                self.base_volume = None
                self._fire_active = False
                # Новое поколение отменяет и запуск источника, и ramp.
                self._generation += 1
                if why == "dismiss":
                    self._clear_snooze()
                write_state({"ringing": False, "last": why,
                             "id": state.get("id")})
            try:
                display.animation_stop()
            except Exception:  # noqa: BLE001
                pass
            try:
                glagol.send({"command": "sendText", "text": "стоп"}, timeout=15)
            except Exception:  # noqa: BLE001
                pass
            if base is not None:
                self._set_volume(base)
            log("остановлен: %s" % why)


def start():
    scheduler = AlarmScheduler()
    scheduler.start()
    return scheduler
