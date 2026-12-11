"""로컬 웹 대시보드 (표준 라이브러리 http.server, 외부 CDN 없음. 지도 라이브러리는 static/vendor 에 포함).

로그인 (auth.py): /login 화면, POST /api/login {"user","password"}, POST /api/logout, GET /api/me
  로그인하지 않으면 화면은 /login 으로 보내고 /api/* 는 401. 저장(POST)과 /api/users 는 관리자만(403)

읽기
  /                         대시보드 화면
  /static/...               화면 파일
  /api/devices              장비별 최신 상태, 위치, 켜진 경보, 적용 중인 수위 기준
  /api/settings             경보 기준값, 지도 설정
  /api/series?dev=&hours=   시계열 (data 원본 JSON 목록)
  /api/events?dev=&limit=   상태·경보·응답 기록
  /api/export.csv?dev=&from=YYYY-MM-DD&to=YYYY-MM-DD   CSV 내려받기 (to 날짜 포함)
저장 (POST, JSON)
  /api/thresholds           {"default": {interest_mm, caution_mm, warning_mm, critical_mm},
                             "devices": {"WE-0001": {...일부만 가능...}}}
  /api/device_meta          {"dev", "name", "lat", "lon", "memo"}
  /api/map                  {"vworld_key", "vworld_layer"}
  /api/password             {"user", "password"}   (관리자가 계정 비밀번호 변경)
"""
from __future__ import annotations

import json
import logging
import mimetypes
import re
import threading
import time
from datetime import datetime
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

from . import alarms, auth, report
from .config import ServerConfig
from .store import KST, Store

log = logging.getLogger(__name__)
DEV_RE = re.compile(r"WE-[0-9]{4}")
KEY_RE = re.compile(r"[A-Za-z0-9-]{0,64}")
# 브이월드 WMTS 지도 종류와 파일 형식 (Base 외 종류는 [확인 필요])
VWORLD_LAYERS = {"Base": "png", "white": "png", "midnight": "png", "Hybrid": "png",
                 "Satellite": "jpeg"}
STATIC_RE = re.compile(r"/static/([A-Za-z0-9_./-]+)")
MAX_BODY = 64 * 1024


class BadRequest(ValueError):
    pass


def _static(rel: str) -> bytes:
    if ".." in rel.split("/"):
        raise FileNotFoundError(rel)
    f = resources.files("aegis_server").joinpath("static").joinpath(rel)
    if not f.is_file():
        raise FileNotFoundError(rel)
    return f.read_bytes()


def _opt_float(v: Any, name: str, lo: float, hi: float) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        raise BadRequest(f"{name}: 숫자가 아닙니다")
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise BadRequest(f"{name}: 숫자가 아닙니다") from None
    if not (lo <= f <= hi):
        raise BadRequest(f"{name}: {lo}~{hi} 범위여야 합니다")
    return f


def _opt_text(v: Any, name: str, n: int) -> str | None:
    if v is None:
        return None
    if not isinstance(v, str):
        raise BadRequest(f"{name}: 글자여야 합니다")
    v = v.strip()
    if len(v) > n:
        raise BadRequest(f"{name}: {n}자 이하")
    return v or None


class DashboardServer:
    def __init__(self, cfg: ServerConfig, store: Store,
                 broker_info: Callable[[], dict[str, Any]] | None = None,
                 on_settings_changed: Callable[[], None] | None = None):
        self.cfg = cfg
        self.store = store
        self.broker_info = broker_info or (lambda: {})
        self.on_settings_changed = on_settings_changed or (lambda: None)
        self.auth = auth.Auth(store, {"aegis": cfg.web.admin_password, "user1": cfg.web.user1_password},
                              cfg.web.session_days)
        self.httpd = ThreadingHTTPServer((cfg.web.host, cfg.web.port), self._make_handler())
        self.thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.httpd.server_address[1]

    def start(self) -> None:
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # ---------- 읽기 ----------
    def thresholds(self) -> dict[str, Any]:
        return alarms.current_thresholds(self.store, self.cfg.alarm)

    def map_settings(self) -> dict[str, Any]:
        saved = self.store.get_setting("map") or {}
        m = self.cfg.map
        layer = saved.get("vworld_layer") or m.vworld_layer
        return {"vworld_key": saved.get("vworld_key", m.vworld_key) or "",
                "vworld_layer": layer, "ext": VWORLD_LAYERS.get(layer, "png"),
                "layers": list(VWORLD_LAYERS), "center": m.center, "zoom": m.zoom}

    def api_devices(self) -> dict[str, Any]:
        now = time.time()
        th = self.thresholds()
        sites = {b.id: b.name for b in self.cfg.brokers}
        devs = []
        for d in self.store.devices():
            levels = alarms.resolve(th, d["dev"])
            act = alarms.active(d, now, self.cfg.alarm.stale_s, levels)
            d["age_s"] = None if d["last_ts"] is None else round(now - d["last_ts"])
            d["levels"] = levels
            d["alarms"] = [{"kind": k, "label": alarms.LABELS[k]} for k in act]
            d["stage"] = alarms.level_stage((d["last_payload"] or {}).get("water_level_mm"), levels)
            d["site_name"] = sites.get(d.get("site") or "", d.get("site"))
            devs.append(d)
        return {"now": now, "broker": self.broker_info(), "devices": devs,
                "stale_s": self.cfg.alarm.stale_s}

    def api_settings(self) -> dict[str, Any]:
        return {"thresholds": self.thresholds(), "map": self.map_settings(),
                "sites": [{"id": b.id, "name": b.name} for b in self.cfg.brokers],
                "stale_s": self.cfg.alarm.stale_s,
                "stages": [{"key": k, "label": alarms.LABELS[k.removesuffix("_mm")]}
                           for k in alarms.LEVEL_KEYS]}

    # ---------- 저장 ----------
    def save_thresholds(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise BadRequest("JSON 사전이어야 합니다")
        try:
            default = alarms.validate_levels(body.get("default") or {})
            alarms.check_order(default)
            devices: dict[str, Any] = {}
            for dev, lv in (body.get("devices") or {}).items():
                if not DEV_RE.fullmatch(str(dev)):
                    raise BadRequest(f"장비 ID 형식 오류: {dev}")
                part = alarms.validate_levels(lv or {}, partial=True)
                if part:
                    alarms.check_order(alarms.resolve({"default": default,
                                                       "devices": {dev: part}}, dev))
                    devices[dev] = part
        except alarms.ThresholdError as e:
            raise BadRequest(str(e)) from None
        th = {"default": default, "devices": devices}
        self.store.set_setting("thresholds", th)
        log.info("경보 기준값 변경: %s", th)
        self.on_settings_changed()
        return th

    def save_meta(self, body: Any) -> None:
        if not isinstance(body, dict):
            raise BadRequest("JSON 사전이어야 합니다")
        dev = str(body.get("dev", ""))
        if not DEV_RE.fullmatch(dev):
            raise BadRequest("장비 ID 형식 오류 (예: WE-0001)")
        if set(body) == {"dev"}:          # '장비 추가' 버튼: 등록만, 기존 정보는 그대로
            self.store.add_device(dev)
            return
        lat = _opt_float(body.get("lat"), "위도", -90, 90)
        lon = _opt_float(body.get("lon"), "경도", -180, 180)
        if (lat is None) != (lon is None):
            raise BadRequest("위도와 경도는 함께 넣어야 합니다")
        self.store.set_meta(dev, _opt_text(body.get("name"), "이름", 40), lat, lon,
                            _opt_text(body.get("memo"), "메모", 200))

    def save_map(self, body: Any) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise BadRequest("JSON 사전이어야 합니다")
        key = str(body.get("vworld_key") or "").strip()
        if not KEY_RE.fullmatch(key):
            raise BadRequest("인증키는 영문·숫자·- 만 64자 이하")
        layer = str(body.get("vworld_layer") or "Base")
        if layer not in VWORLD_LAYERS:
            raise BadRequest(f"지도 종류: {list(VWORLD_LAYERS)}")
        self.store.set_setting("map", {"vworld_key": key, "vworld_layer": layer})
        return self.map_settings()

    # ---------- HTTP ----------
    def _make_handler(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                log.debug("web: " + fmt, *args)

            def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _json(self, obj: Any, code: int = 200):
                self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

            def _token(self) -> str | None:
                c = SimpleCookie()
                try:
                    c.load(self.headers.get("Cookie") or "")
                except Exception:
                    return None
                m = c.get(auth.COOKIE)
                return m.value if m else None

            def _ip(self) -> str:
                return self.client_address[0]

            def do_GET(self):
                u = urlparse(self.path)
                q = {k: v[-1] for k, v in parse_qs(u.query).items()}
                me = server.auth.who(self._token())
                try:
                    if u.path in ("/login", "/login.html"):
                        self._send(200, _static("login.html"), "text/html; charset=utf-8")
                    elif u.path in ("/", "/index.html") and not me:
                        self._send(302, b"", "text/plain", {"Location": "/login"})
                    elif u.path in ("/", "/index.html"):
                        self._send(200, _static("index.html"), "text/html; charset=utf-8")
                    elif u.path == "/favicon.ico":
                        self.send_response(204)
                        self.end_headers()
                    elif (m := STATIC_RE.fullmatch(u.path)):
                        try:
                            body = _static(m.group(1))
                        except FileNotFoundError:
                            return self._json({"error": "없는 파일"}, 404)
                        ctype = mimetypes.guess_type(m.group(1))[0] or "application/octet-stream"
                        if ctype.startswith("text/") or ctype.endswith("javascript"):
                            ctype += "; charset=utf-8"
                        self._send(200, body, ctype)
                    elif u.path.startswith("/api/") and not me:
                        self._json({"error": "로그인이 필요합니다"}, 401)
                    elif u.path == "/api/me":
                        self._json(me)
                    elif u.path == "/api/users":
                        if me["role"] != auth.ADMIN:
                            return self._json({"error": "관리자만 볼 수 있습니다"}, 403)
                        self._json(server.auth.list_users())
                    elif u.path == "/api/devices":
                        self._json(server.api_devices())
                    elif u.path == "/api/settings":
                        self._json(server.api_settings())
                    elif u.path == "/api/series":
                        dev = q.get("dev", "")
                        if not DEV_RE.fullmatch(dev):
                            raise BadRequest("dev 형식 오류")
                        hours = min(max(float(q.get("hours", 24)), 0.1), 24 * 400)
                        self._json(server.store.series(dev, time.time() - hours * 3600))
                    elif u.path == "/api/events":
                        dev = q.get("dev") or None
                        if dev and not DEV_RE.fullmatch(dev):
                            raise BadRequest("dev 형식 오류")
                        limit = min(max(int(q.get("limit", 200)), 1), 2000)
                        self._json(server.store.events(dev, limit))
                    elif u.path == "/api/report":
                        dev = q.get("dev", "")
                        if not DEV_RE.fullmatch(dev):
                            raise BadRequest("dev 형식 오류")
                        d_from, d_to = _day(q["from"]), _day(q["to"])
                        if d_to[0] < d_from[0]:
                            raise BadRequest("종료일이 시작일보다 빠릅니다")
                        if d_to[0] - d_from[0] > 366 * 86400:
                            raise BadRequest("기간은 1년 이내로 골라 주세요")
                        pts = server.store.level_points(dev, d_from[0], d_to[0] + 86400)
                        self._json({"dev": dev, "from": d_from[1], "to": d_to[1], **report.summarize(pts)})
                    elif u.path == "/api/export.csv":
                        dev = q.get("dev") or None
                        if dev and not DEV_RE.fullmatch(dev):
                            raise BadRequest("dev 형식 오류")
                        d_from, d_to = _day(q["from"]), _day(q["to"])
                        body = server.store.export_csv(dev, d_from[0], d_to[0] + 86400).encode("utf-8")
                        name = f"aegis_{dev or 'all'}_{d_from[1]}_{d_to[1]}.csv"
                        self._send(200, body, "text/csv; charset=utf-8",
                                   {"Content-Disposition": f'attachment; filename="{name}"'})
                    else:
                        self._json({"error": "없는 주소"}, 404)
                except (KeyError, ValueError) as e:
                    self._json({"error": f"요청 값 오류: {e}"}, 400)

            def do_POST(self):
                u = urlparse(self.path)
                # 다른 사이트가 브라우저를 통해 몰래 값을 바꾸지 못하게: JSON 형식 + 같은 출처만
                if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                    return self._json({"error": "Content-Type: application/json 필요"}, 415)
                origin = self.headers.get("Origin")
                if origin and urlparse(origin).netloc != self.headers.get("Host"):
                    return self._json({"error": "다른 출처의 요청은 받지 않습니다"}, 403)
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > MAX_BODY:
                        raise BadRequest("요청이 너무 큽니다")
                    body = json.loads(self.rfile.read(n) or b"{}")
                    if not isinstance(body, dict):
                        raise BadRequest("JSON 객체가 필요합니다")
                    if u.path == "/api/login":
                        if server.auth.locked(self._ip()):
                            return self._json({"ok": False, "error": "여러 번 틀려 잠시 막혔습니다. 5분 뒤 다시 하세요"}, 429)
                        token = server.auth.login(self._ip(), body.get("user"), body.get("password"))
                        if not token:
                            log.warning("로그인 실패: %s (%s)", str(body.get("user"))[:20], self._ip())
                            return self._json({"ok": False, "error": "아이디 또는 비밀번호가 틀립니다"}, 401)
                        age = int(server.auth.session_s)
                        body_out = json.dumps({"ok": True, **server.auth.who(token)}, ensure_ascii=False).encode()
                        return self._send(200, body_out, "application/json; charset=utf-8", {
                            "Set-Cookie": f"{auth.COOKIE}={token}; Max-Age={age}; Path=/; HttpOnly; SameSite=Strict"})
                    if u.path == "/api/logout":
                        server.auth.logout(self._token())
                        return self._send(200, b'{"ok": true}', "application/json; charset=utf-8", {
                            "Set-Cookie": f"{auth.COOKIE}=; Max-Age=0; Path=/; HttpOnly; SameSite=Strict"})
                    me = server.auth.who(self._token())
                    if not me:
                        return self._json({"ok": False, "error": "로그인이 필요합니다"}, 401)
                    if me["role"] != auth.ADMIN:
                        return self._json({"ok": False, "error": "보기 전용 계정은 바꿀 수 없습니다"}, 403)
                    if u.path == "/api/password":
                        try:
                            server.auth.set_password(body.get("user"), body.get("password"))
                        except ValueError as e:
                            raise BadRequest(str(e)) from None
                        log.info("비밀번호 변경: %s (%s가 변경)", body.get("user"), me["user"])
                        self._json({"ok": True, "relogin": body.get("user") == me["user"]})
                    elif u.path == "/api/thresholds":
                        self._json({"ok": True, "thresholds": server.save_thresholds(body)})
                    elif u.path == "/api/device_meta":
                        server.save_meta(body)
                        self._json({"ok": True})
                    elif u.path == "/api/map":
                        self._json({"ok": True, "map": server.save_map(body)})
                    else:
                        self._json({"error": "없는 주소"}, 404)
                except (BadRequest, ValueError) as e:
                    self._json({"ok": False, "error": str(e)}, 400)

        return Handler


def _day(s: str) -> tuple[float, str]:
    """YYYY-MM-DD (한국 시간 0시) → (유닉스 초, 정리된 날짜 글자)."""
    d = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=KST)
    return d.timestamp(), d.strftime("%Y-%m-%d")
