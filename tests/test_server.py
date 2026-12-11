"""서버 PC 프로그램 시험 (브로커 없이, MariaDB 필요).

시험용 DB 접속 정보는 환경 변수로 줌. 없으면 DB 가 필요한 시험은 건너뜀:
  AEGIS_TEST_DB="host:port:user:password:database"   예) 127.0.0.1:3306:aegis_test:testpw:aegis_test
시험할 때마다 그 데이터베이스의 표를 지우므로 실제 운영 DB 를 넣지 마세요.
"""
import http.cookiejar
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
    cfg.web.admin_password, cfg.web.user1_password = ADMIN_PW, USER_PW
    store = fresh_store()
    col = Collector(cfg, store)
    web = DashboardServer(cfg, store, col.info, col.check_alarms)
    web.start()
    JAR.clear()
    assert post(web, "/api/login", {"user": "aegis", "password": ADMIN_PW})[0] == 200
    yield cfg, store, col, web
    web.stop()
    store.close()


ADMIN_PW, USER_PW = "admin-test-pw", "user1-test-pw"
JAR = http.cookiejar.CookieJar()
OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(JAR))


def get(web, path):
    with OPENER.open(f"http://127.0.0.1:{web.port}{path}") as r:
        return r.read()


def post(web, path, body, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    req = urllib.request.Request(f"http://127.0.0.1:{web.port}{path}",
                                 data=json.dumps(body).encode(), headers=h, method="POST")
    try:
        with OPENER.open(req) as r:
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
    assert lines[0].startswith("time_kst,dev,site,uptime_s") and len(lines) == 2 and ",site1," in lines[1]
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


def test_report_summarize_and_thin():
    from aegis_server import report
    from datetime import datetime
    t0 = datetime(2026, 12, 10, 23, 0, tzinfo=report.KST).timestamp()   # 한국 시간 12-10 23:00
    pts = [(t0, 10), (t0 + 1800, 30), (t0 + 3600, 20), (t0 + 5400, 40), (t0 + 7200, 5)]  # 12-11 00:00 부터 다음 날
    r = report.summarize(pts)
    assert r["count"] == 5 and r["current"]["v"] == 5
    assert r["max"] == {"ts": t0 + 5400, "v": 40} and r["min"] == {"ts": t0 + 7200, "v": 5}
    assert [d["date"] for d in r["daily"]] == ["2026-12-10", "2026-12-11"]
    d10, d11 = r["daily"]
    assert d10["count"] == 2 and d10["mean"] == 20 and d10["median"] == 20
    assert d11 == {"date": "2026-12-11", "count": 3, "mean": 21.67, "median": 20, "max": 40, "min": 5}
    assert report.summarize([])["current"] is None
    many = [(float(i), float(i % 97)) for i in range(10000)]
    thin = report.thin(many, 1000)
    assert len(thin) <= 1000 and max(v for _, v in thin) == 96 and min(v for _, v in thin) == 0
    assert [t for t, _ in thin] == sorted(t for t, _ in thin)


@needs_db
def test_report_api(env):
    cfg, store, col, web = env
    now = time.time()
    for i, lv in enumerate([12, 55, 31]):
        store.add_reading("WE-0001", dict(SAMPLE, water_level_mm=lv), ts=now - 600 + i * 60)
    store.add_reading("WE-0001", dict(SAMPLE, water_level_mm=99), ts=now - 3 * 86400)   # 기간 밖
    today = time.strftime("%Y-%m-%d", time.gmtime(now + 9 * 3600))
    j = json.loads(get(web, f"/api/report?dev=WE-0001&from={today}&to={today}"))
    if j["count"] != 3:   # 자정 직후라 10분 전이 어제인 경우
        pytest.skip("자정 근처")
    assert j["current"]["v"] == 31 and j["max"]["v"] == 55 and j["min"]["v"] == 12
    assert len(j["daily"]) == 1 and j["daily"][0]["median"] == 31
    for bad in ("dev=x&from=2026-01-01&to=2026-01-02", f"dev=WE-0001&from={today}&to=2020-01-01",
                "dev=WE-0001&from=2020-01-01&to=2026-01-01", "dev=WE-0001&from=bad&to=bad"):
        with pytest.raises(urllib.error.HTTPError) as e:
            get(web, f"/api/report?{bad}")
        assert e.value.code == 400


def test_password_hash():
    from aegis_server import auth
    h = auth.hash_password("비밀번호123", iterations=1000)
    assert h.startswith("pbkdf2_sha256$1000$") and "비밀번호" not in h
    assert auth.check_password("비밀번호123", h) and not auth.check_password("비밀번호124", h)
    assert not auth.check_password("x", "garbage")


@needs_db
def test_login_roles_and_password(env):
    cfg, store, col, web = env
    users = store.get_setting("users")
    assert set(users) == {"aegis", "user1"} and users["user1"]["role"] == "viewer"
    assert ADMIN_PW not in json.dumps(users)
    assert json.loads(get(web, "/api/me")) == {"user": "aegis", "role": "admin"}
    # 로그아웃하면 API 401, 화면은 /login 으로
    post(web, "/api/logout", {})
    with pytest.raises(urllib.error.HTTPError) as e:
        get(web, "/api/devices")
    assert e.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.build_opener(NoRedirect).open(f"http://127.0.0.1:{web.port}/")
    assert e.value.code == 302 and e.value.headers["Location"] == "/login"
    assert b"<form" in get(web, "/login")
    # 보기 전용: 읽기는 되고 저장은 403
    assert post(web, "/api/login", {"user": "user1", "password": "wrong"})[0] == 401
    assert post(web, "/api/login", {"user": "user1", "password": USER_PW})[0] == 200
    assert "devices" in json.loads(get(web, "/api/devices"))
    code, j = post(web, "/api/map", {"vworld_key": "ABCD"})
    assert code == 403
    assert post(web, "/api/password", {"user": "user1", "password": "new-pass-123"})[0] == 403
    # 관리자가 user1 비밀번호 변경 → user1 기존 로그인 끊김
    user1_cookies = list(JAR)
    JAR.clear()
    assert post(web, "/api/login", {"user": "aegis", "password": ADMIN_PW})[0] == 200
    assert post(web, "/api/password", {"user": "user1", "password": "short"})[0] == 400
    assert post(web, "/api/password", {"user": "user1", "password": "new-pass-123"})[0] == 200
    JAR.clear()
    for c in user1_cookies:
        JAR.set_cookie(c)
    assert post(web, "/api/map", {"vworld_key": "ABCD"})[0] == 401
    assert post(web, "/api/login", {"user": "user1", "password": "new-pass-123"})[0] == 200
    # 처음 비밀번호는 계정이 이미 있으면 다시 쓰지 않음 (재시작해도 바뀐 비밀번호 유지, 로그인도 유지)
    from aegis_server.web import DashboardServer
    web2 = DashboardServer(cfg, store)
    assert web2.auth.generated == {} and not web2.auth.login("1.1.1.1", "user1", USER_PW)
    assert any(v["user"] == "user1" for v in web2.auth.sessions.values())


@needs_db
def test_login_lockout_and_generated_passwords():
    from aegis_server import auth
    s = fresh_store()
    a = auth.Auth(s, {"aegis": None, "user1": "given-pw-1"})
    assert set(a.generated) == {"aegis"} and len(a.generated["aegis"]) >= 12
    assert a.login("ip", "aegis", a.generated["aegis"])
    for _ in range(auth.MAX_FAILS):
        assert a.login("ip2", "aegis", "bad") is None
    assert a.locked("ip2") and not a.locked("ip")
    s.close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def test_brokers_config(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("mqtt: {host: 1.1.1.1, password: pw0, client_id: srv}\n", encoding="utf-8")
    c = load(p)   # brokers 없으면 mqtt 하나를 site1 로
    assert [(b.id, b.host, b.password, b.client_id) for b in c.brokers] == [("site1", "1.1.1.1", "pw0", "srv")]
    p.write_text("mqtt: {host: 1.1.1.1, password: pw0, client_id: srv, username: server}\n"
                 "brokers:\n - {id: a, name: 본사, password: pa}\n - {id: b, host: 2.2.2.2, password: CHANGE_ME}\n",
                 encoding="utf-8")
    a, b = load(p).brokers
    assert (a.name, a.host, a.password, a.client_id, a.username) == ("본사", "1.1.1.1", "pa", "srv-a", "server")
    assert (b.name, b.host, b.password, b.client_id) == ("b", "2.2.2.2", None, "srv-b")
    for bad in ("brokers: []\n", "brokers:\n - {name: x}\n", "brokers:\n - {id: 'a b'}\n",
                "brokers:\n - {id: a}\n - {id: a}\n", "brokers:\n - {id: a, client_id: x}\n - {id: b, client_id: x}\n",
                "brokers:\n - {id: a, foo: 1}\n"):
        p.write_text(bad, encoding="utf-8")
        with pytest.raises(ConfigError):
            load(p)


@needs_db
def test_multi_broker_sites(env):
    cfg, store, col, web = env
    from aegis_server.collector import Collector
    from aegis_server.config import BrokerConfig
    cfg.brokers = [BrokerConfig(id="s1", name="본사", topic_prefix="aegis/sensor"),
                   BrokerConfig(id="s2", name="2호", topic_prefix="site2/sensor", client_id="x2")]
    c2 = Collector(cfg, store)
    assert len(c2.links) == 2 and c2.info()["count"] == 2 and c2.info()["up"] == 0
    c2.handle("aegis/sensor/WE-0001/data", json.dumps(SAMPLE).encode(), site="s1")
    c2.handle("site2/sensor/WE-0002/data", json.dumps(dict(SAMPLE, dev="WE-0002")).encode(), site="s2")
    c2.handle("aegis/sensor/WE-0003/data", b"{}", site="s2")   # s2 의 접두어가 아니면 무시
    web.cfg.brokers = cfg.brokers
    devs = {d["dev"]: d for d in json.loads(get(web, "/api/devices"))["devices"]}
    assert set(devs) == {"WE-0001", "WE-0002"}
    assert (devs["WE-0001"]["site"], devs["WE-0001"]["site_name"]) == ("s1", "본사")
    assert (devs["WE-0002"]["site"], devs["WE-0002"]["site_name"]) == ("s2", "2호")
    assert [s["id"] for s in json.loads(get(web, "/api/settings"))["sites"]] == ["s1", "s2"]
    # 같은 ID 가 다른 장소에서 오면 기록을 남김
    c2.handle("site2/sensor/WE-0001/data", json.dumps(SAMPLE).encode(), site="s2")
    ev = json.loads(get(web, "/api/events?dev=WE-0001"))
    assert any(e["kind"] == "site" and e["detail"] == "s1 → s2" for e in ev)
