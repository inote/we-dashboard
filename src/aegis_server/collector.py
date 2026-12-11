"""MQTT 수신 → MariaDB 저장, 경보 상태 감시.

계측 장소마다 브로커가 있고(사용자 결정 2026-12-11), 설정의 brokers 목록마다 MQTT 연결을 하나씩 만듦.
받은 데이터에는 어느 장소(브로커 id)에서 왔는지 site 로 함께 저장.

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
from .config import BrokerConfig, ServerConfig
from .store import Store

log = logging.getLogger(__name__)
DEVICE_ID_RE = re.compile(r"WE-[0-9]{4}")


class BrokerLink:
    """브로커 하나에 대한 MQTT 연결."""

    def __init__(self, b: BrokerConfig, on_message):
        self.b = b
        self.connected = False
        self.last_error: str | None = None
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=b.client_id)
        if b.username:
            self.client.username_pw_set(b.username, b.password)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = lambda c, u, msg: on_message(self, msg)
        self.client.reconnect_delay_set(min_delay=1, max_delay=30)

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.last_error = str(reason_code)
            log.error("[%s] 브로커 접속 실패: %s (계정·비밀번호·ACL 확인)", self.b.id, reason_code)
            return
        self.connected = True
        self.last_error = None
        log.info("[%s] 브로커 접속됨 %s:%s", self.b.id, self.b.host, self.b.port)
        for leaf in ("data", "status", "resp"):
            client.subscribe(f"{self.b.topic_prefix}/+/{leaf}", qos=self.b.qos)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected = False
        log.warning("[%s] 브로커 연결 끊김: %s (자동 재접속)", self.b.id, reason_code)

    def start(self) -> None:
        self.client.connect_async(self.b.host, self.b.port, keepalive=self.b.keepalive)
        self.client.loop_start()

    def stop(self) -> None:
        self.client.disconnect()
        self.client.loop_stop()

    def info(self) -> dict[str, Any]:
        return {"id": self.b.id, "name": self.b.name, "broker": f"{self.b.host}:{self.b.port}",
                "connected": self.connected, "error": self.last_error}


class Collector:
    def __init__(self, cfg: ServerConfig, store: Store):
        self.cfg = cfg
        self.store = store
        self.last_alarms: dict[str, set[str]] = {}
        self.alarm_lock = threading.Lock()
        self.stop_event = threading.Event()
        self.links = [BrokerLink(b, self._on_message) for b in cfg.brokers]
        self.prefix = {b.id: b.topic_prefix for b in cfg.brokers}

    @property
    def connected(self) -> bool:
        return all(link.connected for link in self.links)

    def _on_message(self, link: BrokerLink, msg):
        try:
            self.handle(msg.topic, msg.payload, site=link.b.id)
        except Exception:  # 메시지 하나 때문에 수신이 멈추지 않게
            log.exception("[%s] 메시지 처리 오류: %s", link.b.id, msg.topic)

    # ---------- 처리 ----------
    def handle(self, topic: str, payload: bytes, now: float | None = None, site: str | None = None) -> None:
        now = time.time() if now is None else now
        site = site or self.cfg.brokers[0].id
        head = self.prefix.get(site, self.cfg.brokers[0].topic_prefix) + "/"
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
            moved = self.store.add_reading(dev, data, ts=now, site=site)
            if moved:
                # 같은 장비 ID 가 다른 장소에서도 들어옴: ID 중복이거나 장비를 옮긴 경우
                log.warning("%s: 장소가 %s → %s 로 바뀜 (장비 ID 중복 여부 확인)", dev, moved, site)
                self.store.add_event(dev, "site", f"{moved} → {site}", ts=now)
            self.check_alarms(now)
        elif leaf == "status":
            status = text.lower() or "offline"
            if self.store.set_status(dev, status, ts=now, site=site):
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
        for link in self.links:
            link.start()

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
        for link in self.links:
            link.stop()

    def info(self) -> dict[str, Any]:
        links = [link.info() for link in self.links]
        return {"connected": all(x["connected"] for x in links),
                "count": len(links), "up": sum(x["connected"] for x in links), "brokers": links}
