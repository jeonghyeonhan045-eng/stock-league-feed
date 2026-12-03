"""Evidence-based temperament drift (no emotions).

About once a month each investor reviews its own last ~3 months against SPY and
nudges two of its own knobs, within bounds, logging why:
  rsi_shift  – how strict its RSI entry thresholds are (negative = pickier)
  stop_mult  – how wide its stops are (>1 = wider)
Passive or rule-fixed players (spy, me, pure_a/pure_b, defensive) never drift.
"""
from __future__ import annotations
from datetime import date

FIXED = {"spy", "me", "pure_a", "claude_pick", "claude_value", "claude_growth", "claude_event", "defensive", "claude", "clone_hold", "clone_swing"}  # no knob to turn
REVIEW_DAYS = 30          # calendar days between reviews
BOUNDS = {"rsi_shift": (-8.0, 6.0), "stop_mult": (0.8, 1.4)}


def knobs(p) -> dict:
    d = p.drift or {}
    return {"rsi_shift": float(d.get("rsi_shift", 0.0)), "stop_mult": float(d.get("stop_mult", 1.0))}


def _days(a, b):
    return (date(*map(int, b[:10].split("-"))) - date(*map(int, a[:10].split("-")))).days


def record(p, d: str, fx: float):
    """Track value net of deposits (so deposits are not mistaken for gains)."""
    v = p.value_krw(fx) - p.contrib_krw
    p.drift.setdefault("hist", [])
    p.drift["hist"] = (p.drift["hist"] + [[d, round(v)]])[-80:]


def _ret(hist, d, back_days):
    pts = [x for x in hist if _days(x[0], d) <= back_days]
    if len(pts) < 2 or not pts[0][1]:
        return None
    return (pts[-1][1] / pts[0][1] - 1) * 100


def review(pid, p, d: str, spy_hist: list):
    if pid in FIXED:
        return None
    last = p.drift.get("lastReview")
    if last and _days(last, d) < REVIEW_DAYS:
        return None
    hist = p.drift.get("hist", [])
    if not hist or _days(hist[0][0], d) < 60:
        return None  # need ~2 months of history before judging itself
    mine, spy = _ret(hist, d, 92), _ret(spy_hist, d, 92)
    p.drift["lastReview"] = d
    if mine is None or spy is None:
        return None
    k = knobs(p)
    gap = mine - spy
    stops = sum(1 for f in p.fills if f.side == "SELL" and "손절" in f.reason and _days(f.ts, d) <= 92)
    msg = None
    if gap < -8 and stops >= 3:
        k["stop_mult"] += 0.1; k["rsi_shift"] -= 2
        msg = f"최근 3개월 SPY 대비 {gap:.1f}%p, 손절 {stops}회 → 진입은 더 까다롭게, 손절폭은 넓게"
    elif gap < -8:
        k["rsi_shift"] -= 2
        msg = f"최근 3개월 SPY 대비 {gap:.1f}%p → 더 확실한 자리에서만 진입"
    # (removed 2026-12-03) loosening entry after a strong quarter: the 1-year backtest showed it fired
    # near cycle tops (semis, energy) and made the drawdown that followed worse
    if not msg:
        return None
    for key, (lo, hi) in BOUNDS.items():
        k[key] = round(max(lo, min(hi, k[key])), 2)
    p.drift.update(k)
    p.drift["log"] = (p.drift.get("log", []) + [{"ts": d, "msg": msg, **k}])[-24:]
    return msg
