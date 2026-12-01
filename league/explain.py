"""Structured evidence attached to every fill, so the dashboard can show
what was looked at, why, and why now."""
from __future__ import annotations
from .indicators import fear_greed_label

KEYS = ["last", "sma20", "sma50", "sma200", "rsi14", "macd_hist", "bb_upper", "bb_lower",
        "ret5", "ret20", "ret63", "off_high252", "vol20", "vol_ratio", "trend"]


def evidence(ctx, t: str, news: dict | None = None, extra: dict | None = None) -> dict:
    s = (ctx.tech or {}).get(t, {})
    ind = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in s.items() if k in KEYS and v is not None}
    ev = {"session": getattr(ctx, "session", None) or "close", "price": ctx.px.get(t), "fx": ctx.fx,
          "fearGreed": ctx.fg, "fearGreedLabel": fear_greed_label(ctx.fg), "indicators": ind}
    if getattr(ctx, "vix", None) is not None:
        ev["vix"] = ctx.vix
    items = (news or {}).get(t) or []
    if items:
        ev["news"] = [{k: i.get(k) for k in ("title", "publisher", "time", "url")} for i in items[:3]]
    fund = (getattr(ctx, "fund", None) or {}).get(t)
    if fund:
        ev["fundamentals"] = {k: v for k, v in fund.items() if k not in ("error",)}
    if extra:
        ev.update(extra)
    return {"evidence": ev}
