"""대시보드 로그인 (사용자 결정 2026-12-11: 관리자 aegis, 보기 전용 user1).

* 계정은 MariaDB settings 표의 "users" 에 비밀번호 해시(PBKDF2-SHA256)로 저장. 원래 비밀번호는 저장하지 않음
* 로그인 상태는 무작위 토큰 쿠키. 서버에는 토큰의 SHA-256 만 settings "sessions" 에 저장(재시작해도 유지)
* 관리자(admin)만 경보 기준·장비 정보·지도·비밀번호를 바꿀 수 있고, 보기 전용(viewer)은 보기만 가능
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time
from typing import Any

from .store import Store

ADMIN, VIEWER = "admin", "viewer"
DEFAULT_USERS = (("aegis", ADMIN), ("user1", VIEWER))
ITERATIONS = 200_000
MIN_PASSWORD = 8
COOKIE = "aegis_session"
MAX_FAILS, LOCK_S = 5, 300          # 같은 IP에서 5번 틀리면 5분 동안 로그인 막음


def hash_password(pw: str, salt: bytes | None = None, iterations: int = ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, iterations)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"pbkdf2_sha256${iterations}${b64(salt)}${b64(dk)}"


def check_password(pw: str, stored: str) -> bool:
    try:
        algo, it, salt, dk = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), base64.b64decode(salt), int(it))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except (ValueError, TypeError):
        return False


def _tid(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Auth:
    def __init__(self, store: Store, initial: dict[str, str | None], session_days: float = 30):
        self.store = store
        self.session_s = session_days * 86400
        self.lock = threading.Lock()
        self.fails: dict[str, tuple[int, float]] = {}
        self.generated: dict[str, str] = {}   # 처음 만들 때 비밀번호가 설정에 없어 무작위로 정한 계정
        users = store.get_setting("users") or {}
        changed = False
        for name, role in DEFAULT_USERS:
            if name in users:
                continue
            pw = initial.get(name)
            if not pw:
                pw = secrets.token_urlsafe(9)
                self.generated[name] = pw
            users[name] = {"role": role, "hash": hash_password(pw)}
            changed = True
        if changed:
            store.set_setting("users", users)
        self.users = users
        self.sessions: dict[str, dict[str, Any]] = store.get_setting("sessions") or {}

    # ---------- 로그인 ----------
    def locked(self, ip: str) -> bool:
        n, until = self.fails.get(ip, (0, 0))
        return n >= MAX_FAILS and time.time() < until

    def login(self, ip: str, user: Any, pw: Any) -> str | None:
        """맞으면 새 토큰, 틀리면 None."""
        with self.lock:
            u = self.users.get(user) if isinstance(user, str) else None
            ok = isinstance(pw, str) and u is not None and check_password(pw, u["hash"])
            if not ok:
                n, _ = self.fails.get(ip, (0, 0))
                if n >= MAX_FAILS:
                    n = 0          # 잠금 시간이 지난 뒤 다시 셈
                self.fails[ip] = (n + 1, time.time() + LOCK_S)
                return None
            self.fails.pop(ip, None)
            token = secrets.token_urlsafe(32)
            now = time.time()
            self.sessions = {k: v for k, v in self.sessions.items() if v["exp"] > now}
            self.sessions[_tid(token)] = {"user": user, "exp": now + self.session_s}
            self.store.set_setting("sessions", self.sessions)
            return token

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self.lock:
            if self.sessions.pop(_tid(token), None) is not None:
                self.store.set_setting("sessions", self.sessions)

    def who(self, token: str | None) -> dict[str, str] | None:
        """쿠키 토큰 → {"user", "role"} 또는 None."""
        if not token:
            return None
        s = self.sessions.get(_tid(token))
        if not s or s["exp"] < time.time() or s["user"] not in self.users:
            return None
        return {"user": s["user"], "role": self.users[s["user"]]["role"]}

    # ---------- 관리 ----------
    def set_password(self, user: str, pw: str) -> None:
        if user not in self.users:
            raise ValueError("없는 계정입니다")
        if not isinstance(pw, str) or len(pw) < MIN_PASSWORD or len(pw) > 128:
            raise ValueError(f"비밀번호는 {MIN_PASSWORD}~128자로 정해 주세요")
        with self.lock:
            self.users[user] = dict(self.users[user], hash=hash_password(pw))
            self.store.set_setting("users", self.users)
            # 바꾼 계정으로 로그인해 있던 기기는 모두 다시 로그인
            self.sessions = {k: v for k, v in self.sessions.items() if v["user"] != user}
            self.store.set_setting("sessions", self.sessions)

    def list_users(self) -> list[dict[str, str]]:
        return [{"user": k, "role": v["role"]} for k, v in self.users.items()]
