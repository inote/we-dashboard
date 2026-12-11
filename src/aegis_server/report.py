"""센서별 기간 수위 보고서 계산 (DB 없이 시험할 수 있게 따로 둠).

입력: (유닉스 초, 수위 mm) 목록, 시각 순서.
출력: 현재·최고·최저 수위, 그래프용 점(많으면 구간마다 최저·최고만 남김), 날짜(한국 시간)별 요약.
"""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

KST = timezone(timedelta(hours=9))


def _pt(p: tuple[float, float] | None) -> dict[str, float] | None:
    return None if p is None else {"ts": p[0], "v": p[1]}


def thin(points: list[tuple[float, float]], max_points: int) -> list[tuple[float, float]]:
    """점이 많으면 같은 개수씩 묶어 각 묶음의 최저·최고 점만 시각 순서로 남김 (봉우리 보존)."""
    if len(points) <= max_points:
        return points
    buckets = max(1, max_points // 2)
    size = -(-len(points) // buckets)
    out: list[tuple[float, float]] = []
    for i in range(0, len(points), size):
        chunk = points[i:i + size]
        lo = min(chunk, key=lambda p: p[1])
        hi = max(chunk, key=lambda p: p[1])
        out.extend(sorted({lo, hi}, key=lambda p: p[0]))
    return out


def summarize(points: Iterable[tuple[float, float]], max_points: int = 3000) -> dict[str, Any]:
    pts = [(float(t), float(v)) for t, v in points if v is not None]
    if not pts:
        return {"count": 0, "current": None, "max": None, "min": None, "points": [], "daily": []}
    # 같은 값이면 먼저 나온 시각을 씀
    hi = max(pts, key=lambda p: (p[1], -p[0]))
    lo = min(pts, key=lambda p: (p[1], p[0]))
    days: dict[str, list[float]] = {}
    for t, v in pts:
        days.setdefault(datetime.fromtimestamp(t, KST).strftime("%Y-%m-%d"), []).append(v)
    daily = [{"date": d, "count": len(vs), "mean": round(statistics.fmean(vs), 2),
              "median": statistics.median(vs), "max": max(vs), "min": min(vs)}
             for d, vs in sorted(days.items())]
    return {"count": len(pts), "current": _pt(pts[-1]), "max": _pt(hi), "min": _pt(lo),
            "points": [[t, v] for t, v in thin(pts, max_points)], "daily": daily}
