"""MariaDB 저장소 (사용자 결정 2026-12-11: 처음부터 MariaDB).

표 (프로그램이 처음 실행될 때 없으면 만듦. 데이터베이스와 계정은 미리 만들어야 함:
    config/mariadb-init.example.sql)
  readings  data 메시지 원본(JSON) + 자주 쓰는 값 몇 개. ts 는 서버 PC가 받은 시각(한국 시간)
  events    status 변화, 경보 발생/해제, resp 수신 기록
  devices   장비별 최신 상태(마지막 수신 시각, online/offline, 마지막 data)
            + 화면에서 입력하는 이름·위치(위도/경도)·메모
  settings  화면에서 바꾸는 설정(JSON). 예: thresholds = 경보 기준값, map = 지도 설정

시각은 DATETIME(3)에 한국 시간(KST, 일광절약시간 없음)으로 저장해 DB 도구에서 바로 읽을 수 있게 함.
프로그램 안에서는 유닉스 초(float)로 다룸.
"""
from __future__ import annotations

import csv
import io
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import pymysql
import pymysql.cursors

from .config import DbConfig

KST = timezone(timedelta(hours=9))

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS readings (
        id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
        dev             VARCHAR(16)  NOT NULL,
        ts              DATETIME(3)  NOT NULL,
        uptime_s        BIGINT       NULL,
        water_level_mm  DOUBLE       NULL,
        alarm           VARCHAR(64)  NULL,
        person          VARCHAR(64)  NULL,
        payload         LONGTEXT     NOT NULL,
        KEY ix_readings_dev_ts (dev, ts),
        KEY ix_readings_ts (ts)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS events (
        id      BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
        dev     VARCHAR(16)  NOT NULL,
        ts      DATETIME(3)  NOT NULL,
        kind    VARCHAR(16)  NOT NULL,
        detail  TEXT         NULL,
        KEY ix_events_ts (ts),
        KEY ix_events_dev_ts (dev, ts)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    """CREATE TABLE IF NOT EXISTS devices (
        dev           VARCHAR(16)  NOT NULL PRIMARY KEY,
        status        VARCHAR(16)  NULL,
        status_ts     DATETIME(3)  NULL,
        last_ts       DATETIME(3)  NULL,
        last_payload  LONGTEXT     NULL,
        name          VARCHAR(40)  NULL,
        lat           DOUBLE       NULL,
        lon           DOUBLE       NULL,
        memo          VARCHAR(200) NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
    # 장소(브로커) 구분 (2026-12-11 추가). 이미 있는 표에도 열을 더함
    "ALTER TABLE readings ADD COLUMN IF NOT EXISTS site VARCHAR(16) NULL AFTER dev",
    "ALTER TABLE devices ADD COLUMN IF NOT EXISTS site VARCHAR(16) NULL AFTER dev",
    """CREATE TABLE IF NOT EXISTS settings (
        k   VARCHAR(64)  NOT NULL PRIMARY KEY,
        v   LONGTEXT     NOT NULL,
        ts  DATETIME(3)  NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci""",
]


def to_dt(ts: float) -> datetime:
    """유닉스 초 → 한국 시간 DATETIME (시간대 정보 없음)."""
    return datetime.fromtimestamp(ts, KST).replace(tzinfo=None)


def from_dt(dt: datetime | None) -> float | None:
    return None if dt is None else dt.replace(tzinfo=KST).timestamp()


def _text(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)[:64]
    return str(v)[:64]


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


class Store:
    def __init__(self, cfg: DbConfig):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.conn = self._connect()
        with self.lock, self.conn.cursor() as c:
            for sql in SCHEMA:
                c.execute(sql)
        self.conn.commit()

    def _connect(self):
        c = self.cfg
        return pymysql.connect(host=c.host, port=c.port, user=c.user, password=c.password or "",
                               database=c.database, charset="utf8mb4", autocommit=False,
                               cursorclass=pymysql.cursors.DictCursor, connect_timeout=5)

    def _run(self, fn):
        """연결이 끊겼으면 다시 붙고, 한 번에 한 스레드만 DB 를 쓰게 함."""
        with self.lock:
            try:
                self.conn.ping()
            except pymysql.err.Error:
                try:
                    self.conn.close()
                except pymysql.err.Error:
                    pass
                self.conn = self._connect()
            try:
                with self.conn.cursor() as c:
                    out = fn(c)
                self.conn.commit()
                return out
            except Exception:
                self.conn.rollback()
                raise

    def close(self) -> None:
        with self.lock:
            self.conn.close()

    # ---------- 쓰기 ----------
    def add_reading(self, dev: str, payload: dict[str, Any], ts: float | None = None,
                    site: str | None = None) -> str | None:
        """저장하고, 이 장비가 전에 다른 장소(site)에서 왔으면 그 장소를 돌려줌."""
        dt = to_dt(time.time() if ts is None else ts)
        raw = json.dumps(payload, ensure_ascii=False)
        up = payload.get("uptime_s")

        def fn(c):
            c.execute("SELECT site FROM devices WHERE dev=%s", (dev,))
            row = c.fetchone()
            c.execute(
                "INSERT INTO readings(dev, site, ts, uptime_s, water_level_mm, alarm, person, payload)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (dev, site, dt, up if isinstance(up, int) and not isinstance(up, bool) else None,
                 _num(payload.get("water_level_mm")), _text(payload.get("alarm")),
                 _text(payload.get("person")), raw))
            c.execute(
                "INSERT INTO devices(dev, site, last_ts, last_payload) VALUES (%s,%s,%s,%s)"
                # 늦게 도착한 옛 데이터가 최신값을 덮지 않게 (SET 은 왼쪽부터 적용됨)
                " ON DUPLICATE KEY UPDATE"
                " site=IF(last_ts IS NULL OR VALUES(last_ts) >= last_ts, COALESCE(VALUES(site), site), site),"
                " last_payload=IF(last_ts IS NULL OR VALUES(last_ts) >= last_ts,"
                "                 VALUES(last_payload), last_payload),"
                " last_ts=IF(last_ts IS NULL OR VALUES(last_ts) >= last_ts, VALUES(last_ts), last_ts)",
                (dev, site, dt, raw))
            old = row["site"] if row else None
            return old if old and site and old != site else None
        return self._run(fn)

    def set_status(self, dev: str, status: str, ts: float | None = None, site: str | None = None) -> bool:
        """status 를 저장하고, 값이 바뀌었으면 True."""
        dt = to_dt(time.time() if ts is None else ts)
        status = status[:16]

        def fn(c):
            c.execute("SELECT status FROM devices WHERE dev=%s FOR UPDATE", (dev,))
            row = c.fetchone()
            c.execute(
                "INSERT INTO devices(dev, site, status, status_ts) VALUES (%s,%s,%s,%s)"
                " ON DUPLICATE KEY UPDATE status=VALUES(status), status_ts=VALUES(status_ts),"
                " site=COALESCE(site, VALUES(site))",
                (dev, site, status, dt))
            return row is None or row["status"] != status
        return self._run(fn)

    def add_event(self, dev: str, kind: str, detail: Any = None, ts: float | None = None) -> None:
        dt = to_dt(time.time() if ts is None else ts)
        d = detail if isinstance(detail, str) or detail is None else json.dumps(detail, ensure_ascii=False)
        self._run(lambda c: c.execute(
            "INSERT INTO events(dev, ts, kind, detail) VALUES (%s,%s,%s,%s)", (dev, dt, kind, d)))

    def set_meta(self, dev: str, name: str | None, lat: float | None, lon: float | None,
                 memo: str | None) -> None:
        """장비 이름·위치·메모 (화면에서 입력). 아직 데이터가 없는 장비도 미리 등록 가능."""
        self._run(lambda c: c.execute(
            "INSERT INTO devices(dev, name, lat, lon, memo) VALUES (%s,%s,%s,%s,%s)"
            " ON DUPLICATE KEY UPDATE name=VALUES(name), lat=VALUES(lat), lon=VALUES(lon),"
            " memo=VALUES(memo)", (dev, name, lat, lon, memo)))

    def add_device(self, dev: str) -> None:
        """장비 미리 등록. 이미 있으면 그대로 둠."""
        self._run(lambda c: c.execute("INSERT IGNORE INTO devices(dev) VALUES (%s)", (dev,)))

    def get_setting(self, key: str, default: Any = None) -> Any:
        def fn(c):
            c.execute("SELECT v FROM settings WHERE k=%s", (key,))
            return c.fetchone()
        row = self._run(fn)
        return default if row is None else json.loads(row["v"])

    def set_setting(self, key: str, value: Any) -> None:
        self._run(lambda c: c.execute(
            "INSERT INTO settings(k, v, ts) VALUES (%s,%s,%s)"
            " ON DUPLICATE KEY UPDATE v=VALUES(v), ts=VALUES(ts)",
            (key, json.dumps(value, ensure_ascii=False), to_dt(time.time()))))

    def purge(self, retention_days: int, now: float | None = None) -> int:
        """보관 기간이 지난 readings/events 삭제(1만 행씩 나눠서). 지운 readings 행 수를 돌려줌."""
        if retention_days <= 0:
            return 0
        cutoff = to_dt((time.time() if now is None else now) - retention_days * 86400)
        total = 0
        for table in ("readings", "events"):
            while True:
                n = self._run(lambda c, t=table: c.execute(
                    f"DELETE FROM {t} WHERE ts < %s LIMIT 10000", (cutoff,)))
                if table == "readings":
                    total += n
                if n < 10000:
                    break
        return total

    # ---------- 읽기 ----------
    def devices(self) -> list[dict[str, Any]]:
        def fn(c):
            c.execute("SELECT * FROM devices ORDER BY dev")
            return c.fetchall()
        out = []
        for r in self._run(fn):
            d = dict(r)
            d["status_ts"] = from_dt(r["status_ts"])
            d["last_ts"] = from_dt(r["last_ts"])
            d["last_payload"] = json.loads(r["last_payload"]) if r["last_payload"] else None
            out.append(d)
        return out

    def series(self, dev: str, since: float, until: float | None = None,
               max_points: int = 2000) -> list[dict[str, Any]]:
        until = time.time() if until is None else until

        def fn(c):
            c.execute("SELECT ts, payload FROM readings WHERE dev=%s AND ts>=%s AND ts<=%s"
                      " ORDER BY ts", (dev, to_dt(since), to_dt(until)))
            return c.fetchall()
        rows = self._run(fn)
        step = max(1, -(-len(rows) // max_points))   # 너무 많으면 고르게 솎아냄
        return [{"ts": from_dt(r["ts"]), "data": json.loads(r["payload"])} for r in rows[::step]]

    def level_points(self, dev: str, since: float, until: float) -> list[tuple[float, float]]:
        """보고서용: 기간 안의 (시각, 수위) 전체. 수위가 없는 행은 뺌."""
        def fn(c):
            c.execute("SELECT ts, water_level_mm FROM readings WHERE dev=%s AND ts>=%s AND ts<%s"
                      " AND water_level_mm IS NOT NULL ORDER BY ts", (dev, to_dt(since), to_dt(until)))
            return c.fetchall()
        return [(from_dt(r["ts"]), r["water_level_mm"]) for r in self._run(fn)]

    def events(self, dev: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        q = "SELECT dev, ts, kind, detail FROM events"
        args: list[Any] = []
        if dev:
            q += " WHERE dev=%s"
            args.append(dev)
        q += " ORDER BY ts DESC, id DESC LIMIT %s"
        args.append(int(limit))

        def fn(c):
            c.execute(q, args)
            return c.fetchall()
        return [dict(r, ts=from_dt(r["ts"])) for r in self._run(fn)]

    def export_csv(self, dev: str | None, since: float, until: float) -> str:
        """Excel 에서 한글이 깨지지 않게 BOM 을 붙인 CSV 문자열."""
        q = "SELECT dev, site, ts, payload FROM readings WHERE ts>=%s AND ts<%s"
        args: list[Any] = [to_dt(since), to_dt(until)]
        if dev:
            q += " AND dev=%s"
            args.append(dev)
        q += " ORDER BY dev, ts"

        def fn(c):
            c.execute(q, args)
            return c.fetchall()
        rows = self._run(fn)
        payloads = [json.loads(r["payload"]) for r in rows]
        keys: list[str] = []
        for p in payloads:
            for k in p:
                if k not in keys and k != "dev":
                    keys.append(k)
        buf = io.StringIO()
        buf.write("﻿")
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(["time_kst", "dev", "site"] + keys)
        for r, p in zip(rows, payloads):
            w.writerow([r["ts"].strftime("%Y-%m-%d %H:%M:%S"), r["dev"], r["site"] or ""]
                       + [_csv_cell(p.get(k)) for k in keys])
        return buf.getvalue()


def _csv_cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return v
