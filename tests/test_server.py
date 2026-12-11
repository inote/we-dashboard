"""서버 PC 프로그램 시험 (브로커 없이, MariaDB 필요).

시험용 DB 접속 정보는 환경 변수로 줌. 없으면 DB 가 필요한 시험은 건너뜀:
  AEGIS_TEST_DB="host:port:user:password:database"   예) 127.0.0.1:3306:aegis_test:testpw:aegis_test
시험할 때마다 그 데이터베이스의 표를 지우므로 실제 운영 DB 를 넣지 마세요.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from aegis_server import alarms  # noqa: E402
from aegis_server.config import ServerConfig, DbConfig, load, ConfigError  # noqa: E402

TEST_DB = os.environ.get("AEGIS_TEST_DB")
needs_db = pytest.mark.skipif(not TEST_DB, reason="AEGIS_TEST_DB 없음 (MariaDB 시험 건너뜀)")


def db_cfg() -> DbConfig:
    host, port, user, pw, name = TEST_DB.split(":")
    return DbConfig(host=host, port=int(port), user=user, password=pw, database=name)


def fresh_store():
    from aegis_server.store import Store
    s = Store(db_cfg())
    s._run(lambda c: [c.execute(f"DELETE FROM {t}") for t in ("readings", "events", "devices", "settings")])
    return s

SAMPLE = {"dev": "WE-0001", "uptime_s": 1200, "ok": True, "water_level_mm": 51,
          "water_distance_mm": 949, "raw": [950, 949, 948], "hum_pct": 60.5,
          "alarm": 0, "person": 0, "next_s": 60}


@pytest.fixture
def env():
    from aegis_server.collector import Collector
    from aegis_server.web import DashboardServer
    cfg = ServerConfig()
    cfg.web.port = 0
    store = fresh_store()
    col = Collector(cfg, store)
    web = DashboardServer(cfg, store, col.info, col.check_alarms)
    web.start()
    yield cfg, store, col, web
    web.stop()
    store.close()


def get(web, path):
    with urllib.request.urlopen(f"http://127.0.0.1:{web.port}{path}") as r:
        return r.read()


def post(web, path, body, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(f"http://127.0.0.1:{web.port}{path}",
                                 data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_level_stage_is_inclusive():
    lv = alarms.defaults_from(ServerConfig().alarm)
    assert lv == {"interest_mm": 30, "caution_mm": 50, "warning_mm": 100, "critical_mm": 150}
    assert alarms.level_stage(29.9, lv) is None
    assert alarms.level_stage(30, lv) == "interest"
    assert alarms.level_stage(50, lv) == "caution"
    assert alarms.level_stage(99, lv) == "caution"
    assert alarms.level_stage(100, lv) == "warning"
    assert alarms.level_stage(150, lv) == "critical"
    assert alarms.level_stage(True, lv) is None


@needs_db
def test_data_saved_and_alarm_events(env):
    cfg, store, col, web = env
    t = time.time()
    col.handle("aegis/sensor/WE-0001/status", b"online", now=t)
    col.handle("aegis/sensor/WE-0001/data", json.dumps(SAMPLE).encode(), now=t)
    devs = json.loads(get(web, "/api/devices"))["devices"]
    assert devs[0]["dev"] == "WE-0001" and devs[0]["stage"] == "caution"
    kinds = [(e["kind"], e["detail"]) for e in store.events("WE-0001")]
    assert ("alarm_on", "주의") in kinds and ("status", "online") in kinds
    # 수신 끊김
    col.check_alarms(now=t + cfg.alarm.stale_s + 1)
    assert ("alarm_on", "수신 끊김") in [(e["kind"], e["detail"]) for e in store.events()]
    # 잘못된 토픽·ID·JSON
    col.handle("aegis/sensor/we-1/data", b"{}", now=t)
    col.handle("aegis/sensor/WE-0001/data", b"not json", now=t)
    assert len(store.series("WE-0001", t - 10, t + 10)) == 1
    # 늦게 온 옛 데이터는 최신값을 덮지 않음
    col.handle("aegis/sensor/WE-0001/data", json.dumps(dict(SAMPLE, water_level_mm=5)).encode(), now=t - 600)
    assert store.devices()[0]["last_payload"]["water_level_mm"] == 51


@needs_db
def test_thresholds_editable(env):
    cfg, store, col, web = env
    col.handle("aegis/sensor/WE-0001/data", json.dumps(SAMPLE).encode())
    code, j = post(web, "/api/thresholds", {
        "default": {"interest_mm": 30, "caution_mm": 60, "warning_mm": 100, "critical_mm": 150},
        "devices": {"WE-0001": {"interest_mm": 10}}})
    assert code == 200, j
    d = json.loads(get(web, "/api/devices"))["devices"][0]
    assert d["levels"]["caution_mm"] == 60 and d["levels"]["interest_mm"] == 10
    assert d["stage"] == "interest"
    # 순서 틀림
    code, j = post(web, "/api/thresholds", {"default": {"interest_mm": 80, "caution_mm": 50}})
    assert code == 400
    # 다른 출처, 형식
    code, _ = post(web, "/api/thresholds", {"default": {}}, {"Origin": "http://evil.example"})
    assert code == 403


@needs_db
def test_meta_map_and_csv(env):
    cfg, store, col, web = env
    code, _ = post(web, "/api/device_meta", {"dev": "WE-0002", "name": "시험", "lat": 37.5, "lon": 127.0})
    assert code == 200
    code, _ = post(web, "/api/device_meta", {"dev": "WE-0002", "lat": 37.5})
    assert code == 400
    code, _ = post(web, "/api/device_meta", {"dev": "WE-0002"})   # 장비 추가: 기존 정보 유지
    assert code == 200
    d = [x for x in json.loads(get(web, "/api/devices"))["devices"] if x["dev"] == "WE-0002"][0]
    assert d["name"] == "시험" and d["lat"] == 37.5
    code, j = post(web, "/api/map", {"vworld_key": "ABCD-1234", "vworld_layer": "Satellite"})
    assert code == 200 and j["map"]["ext"] == "jpeg"
    code, _ = post(web, "/api/map", {"vworld_key": "x'><script>"})
    assert code == 400
    col.handle("aegis/sensor/WE-0001/data", json.dumps(SAMPLE).encode())
    today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 9 * 3600))
    csv = get(web, f"/api/export.csv?from={today}&to={today}").decode("utf-8-sig")
    lines = csv.strip().splitlines()
    assert lines[0].startswith("time_kst,dev,uptime_s") and len(lines) == 2
    assert b"<html" in get(web, "/") and b"Leaflet" in get(web, "/static/vendor/leaflet/leaflet.js")


@needs_db
def test_purge():
    s = fresh_store()
    now = time.time()
    s.add_reading("WE-0001", SAMPLE, ts=now - 400 * 86400)
    s.add_reading("WE-0001", SAMPLE, ts=now)
    assert s.purge(365, now=now) == 1
    assert s.purge(0, now=now) == 0
    s.close()


def test_example_config_loads(monkeypatch):
    monkeypatch.delenv("AEGIS_MQTT_PASSWORD", raising=False)
    monkeypatch.delenv("AEGIS_DB_PASSWORD", raising=False)
    cfg = load(Path(__file__).resolve().parents[1] / "config" / "server.example.yaml")
    assert cfg.mqtt.host == "192.168.1.100" and cfg.mqtt.password is None
    assert cfg.alarm.interest_mm == 30 and cfg.map.vworld_key is None
    assert cfg.db.database == "aegis" and cfg.db.password is None


def test_bad_order_config(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("alarm:\n  caution_mm: 200\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load(p)
