"""서버 PC 프로그램 설정(server.yaml) 읽기.

비밀번호는 server.yaml(git 제외) 또는 환경 변수 AEGIS_MQTT_PASSWORD / AEGIS_DB_PASSWORD 에 둡니다.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PASSWORD_ENV = "AEGIS_MQTT_PASSWORD"
DB_PASSWORD_ENV = "AEGIS_DB_PASSWORD"


class ConfigError(ValueError):
    pass


@dataclass
class MqttConfig:
    host: str = "192.168.1.100"
    port: int = 1883
    username: str | None = "server"
    password: str | None = None
    client_id: str = "server-pc"
    topic_prefix: str = "aegis/sensor"
    qos: int = 1
    keepalive: int = 60


@dataclass
class BrokerConfig(MqttConfig):
    """계측 장소 하나의 브로커 (사용자 결정 2026-12-11: 장소마다 브로커, 대시보드가 각각 접속)."""
    id: str = "site1"          # 장소 구분 키 (영문·숫자·_-, 16자). DB readings·devices 의 site 에 저장
    name: str = "현장 1"        # 화면에 보이는 장소 이름


BROKER_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,16}")


@dataclass
class DbConfig:
    # MariaDB (사용자 결정 2026-12-11). 데이터베이스·계정은 config/mariadb-init.example.sql 로 미리 만듦
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "aegis"
    password: str | None = None
    database: str = "aegis"


@dataclass
class WebConfig:
    host: str = "127.0.0.1"   # 이 PC에서만 열림. 다른 PC에서 보려면 0.0.0.0 + 방화벽 규칙
    port: int = 28000                 # 사용자 결정 2026-12-11 (8080 대신)
    # 로그인 계정 처음 비밀번호 (사용자 결정 2026-12-11: 관리자 aegis, 보기 전용 user1).
    # 계정이 DB에 처음 만들어질 때만 쓰임. 비워 두면 무작위로 정해 config/initial_passwords.txt 에 적음
    admin_password: str | None = None
    user1_password: str | None = None
    session_days: float = 30          # 로그인 유지 기간(일)


@dataclass
class AlarmConfig:
    stale_s: int = 180                      # 이 시간(초) 넘게 data 가 없으면 '수신 끊김'
    # 수위(water_level_mm) 4단계 기준 (사용자 결정 2026-12-11). 값 '이상'(>=)이면 해당 단계.
    # 처음 값이며, 실행 후에는 웹 화면에서 바꾼 값(DB)이 우선. null 이면 그 단계는 판정 안 함
    interest_mm: float | None = 30    # 관심
    caution_mm: float | None = 50     # 주의
    warning_mm: float | None = 100    # 경계
    critical_mm: float | None = 150   # 심각


@dataclass
class MapConfig:
    # 배경 지도: 브이월드 WMTS (사용자 결정 2026-12-11). 인증키와 인터넷이 필요.
    # 인증키는 화면(설정 탭)에서 넣으면 MariaDB settings 표에 저장됨(저장소에 안 올라감). 여기 값은 처음 값.
    # 인터넷이 없거나 키가 없으면 배경 없이 위치 점과 좌표 목록만 표시됨
    vworld_key: str | None = None
    vworld_layer: str = "Base"        # Base / white / midnight / Hybrid / Satellite
    center: list[float] = field(default_factory=lambda: [36.5, 127.8])  # 처음 화면 중심(위도, 경도)
    zoom: int = 7


@dataclass
class ServerConfig:
    mqtt: MqttConfig = field(default_factory=MqttConfig)
    # 장소별 브로커 목록. 설정 파일에 brokers 가 없으면 mqtt 항목 하나를 site1 로 씀
    brokers: list[BrokerConfig] = field(default_factory=lambda: [BrokerConfig()])
    web: WebConfig = field(default_factory=WebConfig)
    alarm: AlarmConfig = field(default_factory=AlarmConfig)
    map: MapConfig = field(default_factory=MapConfig)
    db: DbConfig = field(default_factory=DbConfig)
    retention_days: int = 365               # 원본 데이터 보관 기간. 0 이면 지우지 않음


def _section(cls, raw: Any, name: str):
    if raw is None:
        return cls()
    if not isinstance(raw, dict):
        raise ConfigError(f"{name} 항목은 사전 형식이어야 합니다")
    known = set(cls.__dataclass_fields__)
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(f"{name}: 모르는 항목 {sorted(unknown)}")
    return cls(**raw)


def _brokers(raw: Any, base: MqttConfig) -> list[BrokerConfig]:
    """brokers 목록 읽기. 각 항목에 없는 값은 mqtt 항목 값을 따름 (비밀번호 제외)."""
    if raw is None:
        return [BrokerConfig(**{**base.__dict__})]
    if not isinstance(raw, list) or not raw:
        raise ConfigError("brokers 는 하나 이상의 목록이어야 합니다")
    out: list[BrokerConfig] = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ConfigError(f"brokers[{i}] 는 사전 형식이어야 합니다")
        unknown = set(item) - set(BrokerConfig.__dataclass_fields__)
        if unknown:
            raise ConfigError(f"brokers[{i}]: 모르는 항목 {sorted(unknown)}")
        if "id" not in item or not BROKER_ID_RE.fullmatch(str(item["id"])):
            raise ConfigError(f"brokers[{i}].id 는 영문·숫자·_- 1~16자로 꼭 적어 주세요")
        merged = {**base.__dict__, "password": None, "client_id": f"{base.client_id}-{item['id']}"}
        b = BrokerConfig(**{**merged, "name": str(item["id"]), **item})
        if b.password in ("", "CHANGE_ME"):
            b.password = None
        out.append(b)
    for key in ("id", "client_id"):
        vals = [getattr(b, key) for b in out]
        dup = sorted({v for v in vals if vals.count(v) > 1})
        if dup:
            raise ConfigError(f"brokers: {key} 가 겹칩니다 {dup} (같은 client_id 는 브로커가 서로 끊음)")
    return out


def load(path: str | Path) -> ServerConfig:
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    if not isinstance(raw, dict):
        raise ConfigError("설정 파일 최상위는 사전 형식이어야 합니다")
    cfg = ServerConfig(
        mqtt=_section(MqttConfig, raw.get("mqtt"), "mqtt"),
        web=_section(WebConfig, raw.get("web"), "web"),
        alarm=_section(AlarmConfig, raw.get("alarm"), "alarm"),
        map=_section(MapConfig, raw.get("map"), "map"),
        db=_section(DbConfig, raw.get("db"), "db"),
        retention_days=int(raw.get("retention_days", 365)),
    )
    env_pw = os.environ.get(PASSWORD_ENV)
    if env_pw:
        cfg.mqtt.password = env_pw
    if cfg.mqtt.password in ("", "CHANGE_ME"):
        cfg.mqtt.password = None
    cfg.brokers = _brokers(raw.get("brokers"), cfg.mqtt)
    env_db = os.environ.get(DB_PASSWORD_ENV)
    if env_db:
        cfg.db.password = env_db
    if cfg.db.password in ("", "CHANGE_ME"):
        cfg.db.password = None
    for k in ("admin_password", "user1_password"):
        if getattr(cfg.web, k) in ("", "CHANGE_ME"):
            setattr(cfg.web, k, None)
    if cfg.web.session_days <= 0:
        raise ConfigError("web.session_days 는 0보다 커야 합니다")
    a = cfg.alarm
    levels = [v for v in (a.interest_mm, a.caution_mm, a.warning_mm, a.critical_mm) if v is not None]
    if levels != sorted(levels):
        raise ConfigError("alarm: interest_mm <= caution_mm <= warning_mm <= critical_mm 순서여야 합니다")
    if cfg.map.vworld_key in ("", "CHANGE_ME"):
        cfg.map.vworld_key = None
    if cfg.retention_days < 0:
        raise ConfigError("retention_days 는 0 이상이어야 합니다")
    return cfg
