"""MQTT 수신 → SQLite 저장, 경보 상태 감시.

구독 ({p} = topic_prefix)
  {p}/+/data     측정값(JSON)
  {p}/+/status   online / offline (retain)
  {p}/+/resp     명령 응답(JSON) → events 에 기록
서버 계정(ACL)은 {p}/# 읽기, {p}/+/cmd 쓰기만 가능합니다. 이 프로그램은 아직 cmd 를 보내지 않습니다.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from typing import Any

import paho.mqtt.client as mqtt

from . import alarms
from .config import ServerConfig
from .store import Store

log = logging.getLogger(__name__)
DEVICE_ID_RE = re.compile(r"WE-[0-9]{4}")


class Collector:
    def __init__(self, cfg: ServerConfig, store: Store):
        self.cfg = cfg
        self.store = store
        self.p = cfg.mqtt.topic_prefix
        self.connected = False
        self.last_alarms: dict[str, set[str]] = {}
        self.alarm_lock = threading.Lock()
        self.stop_event = threading.Event()

        m = cfg.mqtt
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=m.client_id)
        if m.username:
            self.client.username_pw_set(m.username, m.password)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)

    # ---------- MQTT ----------
    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            log.error("브로커 접속 실패: %s (계정·비밀번호·ACL 확인)", reason_code)
            return
        self.connected = True
        log.info("브로커 접속됨 %s:%s", self.cfg.mqtt.host, self.cfg.mqtt.port)
        for leaf in ("data", "status", "resp"):
            client.subscribe(f"{self.p}/+/{leaf}", qos=self.cfg.mqtt.qos)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected = False
        log.warning("브로커 연결 끊김: %s (자동 재접속)", reason_code)

    def _on_message(self, client, userdata, msg):
        try:
            self.handle(msg.topic, msg.payload)
        except Exception:  # 메시지 하나 때문에 수신이 멈추지 않게
            log.exception("메시지 처리 오류: %s", msg.topic)

    # ---------- 처리 ----------
    def handle(self, topic: str, payload: bytes, now: float | None = None) -> None:
        now = time.time() if now is None else now
        head = self.p + "/"
        if not topic.startswith(head):
            return
        parts = topic[len(head):].split("/")
        if len(parts) != 2:
            return
        dev, leaf = parts
        if not DEVICE_ID_RE.fullmatch(dev):
            log.warning("장비 ID 형식이 아님, 무시: %s", topic)
            return
        text = payload.decode("utf-8", "replace").strip()

        if leaf == "data":
            try:
                data = json.loads(text)
            except ValueError:
                log.warning("%s data 가 JSON 이 아님: %.80s", dev, text)
                self.store.add_event(dev, "bad_data", text[:200], ts=now)
                return
            if not isinstance(data, dict):
                self.store.add_event(dev, "bad_data", text[:200], ts=now)
                return
            if data.get("dev") not in (None, dev):
                log.warning("%s: 토픽과 dev 값(%s)이 다름", dev, data.get("dev"))
            self.store.add_reading(dev, data, ts=now)
            self.check_alarms(now)
        elif leaf == "status":
            status = text.lower() or "offline"
            if self.store.set_status(dev, status, ts=now):
                self.store.add_event(dev, "status", status, ts=now)
            self.check_alarms(now)
        elif leaf == "resp":
            self.store.add_event(dev, "resp", text[:1000], ts=now)

    def check_alarms(self, now: float | None = None) -> None:
        """경보가 새로 켜지거나 꺼지면 events 에 기록."""
        now = time.time() if now is None else now
        with self.alarm_lock:
            th = alarms.current_thresholds(self.store, self.cfg.alarm)
            for d in self.store.devices():
                cur = set(alarms.active(d, now, self.cfg.alarm.stale_s,
                                        alarms.resolve(th, d["dev"])))
                prev = self.last_alarms.get(d["dev"], set())
                for k in sorted(cur - prev):
                    self.store.add_event(d["dev"], "alarm_on", alarms.LABELS[k], ts=now)
                for k in sorted(prev - cur):
                    self.store.add_event(d["dev"], "alarm_off", alarms.LABELS[k], ts=now)
                self.last_alarms[d["dev"]] = cur

    # ---------- 실행 ----------
    def start(self) -> None:
        m = self.cfg.mqtt
        self.client.connect_async(m.host, m.port, keepalive=m.keepalive)
        self.client.loop_start()

    def run_monitor(self, interval_s: float = 10.0) -> None:
        """메인 스레드에서 돌림: 수신 끊김 감시, 하루 한 번 오래된 데이터 삭제."""
        next_purge = 0.0
        while not self.stop_event.wait(interval_s):
            self.check_alarms()
            if time.time() >= next_purge:
                n = self.store.purge(self.cfg.retention_days)
                if n:
                    log.info("보관 기간(%d일) 지난 데이터 %d행 삭제", self.cfg.retention_days, n)
                next_purge = time.time() + 86400

    def stop(self) -> None:
        self.stop_event.set()
        self.client.disconnect()
        self.client.loop_stop()

    def info(self) -> dict[str, Any]:
        return {"broker": f"{self.cfg.mqtt.host}:{self.cfg.mqtt.port}", "connected": self.connected}
