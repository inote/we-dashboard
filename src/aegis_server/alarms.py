"""경보 판정. 장비 한 대의 최신 상태로 지금 켜져 있는 경보 목록을 만듭니다.

경보 종류
  offline     /status 가 offline (단말 LWT 또는 정상 종료)
  stale       stale_s 초 넘게 data 가 없음
  alarm       data 의 alarm 값이 켜짐 (센서가 판단한 경보)
  person      data 의 person 값이 켜짐 (사람 감지)
  interest / caution / warning / critical
              water_level_mm 4단계 (관심 / 주의 / 경계 / 심각). 기준값 '이상'(>=)이면 해당 단계
              (사용자 결정 2026-12-11). 가장 높은 단계 하나만 켜짐.
              기준값은 웹 화면에서 바꾸며 DB 에 저장됨(공통값 + 장비별 덮어쓰기).
              처음 값은 server.yaml 의 alarm 항목.
"""
from __future__ import annotations

from typing import Any

from .config import AlarmConfig

LABELS = {
    "offline": "연결 끊김(offline)",
    "stale": "수신 끊김",
    "alarm": "센서 경보",
    "person": "사람 감지",
    "interest": "관심",
    "caution": "주의",
    "warning": "경계",
    "critical": "심각",
}
LEVEL_KEYS = ("interest_mm", "caution_mm", "warning_mm", "critical_mm")

# alarm/person 값의 형식은 펌웨어 기준으로 확인 필요. 아래 값은 '꺼짐'으로 봅니다.
_OFF_TEXT = {"", "0", "false", "off", "none", "normal", "ok", "no"}


class ThresholdError(ValueError):
    pass


def is_on(v: Any) -> bool:
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() not in _OFF_TEXT
    if isinstance(v, (list, dict)):
        return len(v) > 0
    return True


def defaults_from(cfg: AlarmConfig) -> dict[str, float | None]:
    return {k: getattr(cfg, k) for k in LEVEL_KEYS}


def validate_levels(levels: Any, partial: bool = False) -> dict[str, float | None]:
    """기준값 검사. partial=True 면 보낸 단계만 담음(장비별 덮어쓰기)."""
    if not isinstance(levels, dict):
        raise ThresholdError("기준값은 사전 형식이어야 합니다")
    unknown = set(levels) - set(LEVEL_KEYS)
    if unknown:
        raise ThresholdError(f"모르는 항목: {sorted(unknown)}")
    out: dict[str, float | None] = {}
    for k in LEVEL_KEYS:
        if k not in levels:
            if not partial:
                out[k] = None
            continue
        v = levels[k]
        if v is None or v == "":
            if not partial:
                out[k] = None
            continue
        if isinstance(v, bool):
            raise ThresholdError(f"{k}: 숫자가 아닙니다")
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ThresholdError(f"{k}: 숫자가 아닙니다") from None
        if not (0 <= f <= 100000):
            raise ThresholdError(f"{k}: 0~100000 mm 범위여야 합니다")
        out[k] = f
    return out


def check_order(levels: dict[str, float | None]) -> None:
    vals = [levels[k] for k in LEVEL_KEYS if levels.get(k) is not None]
    if vals != sorted(vals):
        raise ThresholdError("관심 <= 주의 <= 경계 <= 심각 순서여야 합니다")


def current_thresholds(store, cfg: AlarmConfig) -> dict[str, Any]:
    """DB 에 저장된 기준값. 아직 없으면 server.yaml 값으로 시작."""
    th = store.get_setting("thresholds")
    if not isinstance(th, dict):
        th = {}
    # 나중에 단계가 늘어도 저장된 값에 없는 단계는 server.yaml 값으로 채움
    default = defaults_from(cfg)
    default.update({k: v for k, v in (th.get("default") or {}).items() if k in LEVEL_KEYS})
    return {"default": default, "devices": th.get("devices") or {}}


def resolve(thresholds: dict[str, Any], dev: str) -> dict[str, float | None]:
    """공통값에 장비별 덮어쓰기를 합친 실제 기준값."""
    merged = dict(thresholds.get("default") or {})
    merged.update((thresholds.get("devices") or {}).get(dev) or {})
    return {k: merged.get(k) for k in LEVEL_KEYS}


def level_stage(level: Any, levels: dict[str, float | None]) -> str | None:
    """수위 단계: 'critical' / 'warning' / 'caution' / 'interest' / None. 기준값 이상(>=)이면 해당 단계."""
    if isinstance(level, bool) or not isinstance(level, (int, float)):
        return None
    for kind in ("critical", "warning", "caution", "interest"):
        th = levels.get(f"{kind}_mm")
        if th is not None and level >= th:
            return kind
    return None


def active(device: dict[str, Any], now: float, stale_s: float,
           levels: dict[str, float | None]) -> list[str]:
    out: list[str] = []
    if device.get("status") == "offline":
        out.append("offline")
    last_ts = device.get("last_ts")
    if last_ts is not None and now - last_ts > stale_s:
        out.append("stale")
    p = device.get("last_payload") or {}
    if is_on(p.get("alarm")):
        out.append("alarm")
    if is_on(p.get("person")):
        out.append("person")
    stage = level_stage(p.get("water_level_mm"), levels)
    if stage:
        out.append(stage)
    return out
