"""Chart-analysis indicators computed from daily closes (pandas Series indexed by date)."""
from __future__ import annotations
import numpy as np
import pandas as pd


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = up / dn.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.where(dn != 0, 100.0).where(up.notna())


def macd(close: pd.Series, fast=12, slow=26, sig=9):
    m = close.ewm(span=fast, adjust=False).mean() - close.ewm(span=slow, adjust=False).mean()
    s = m.ewm(span=sig, adjust=False).mean()
    return m, s, m - s


def snapshot(close: pd.Series, volume: pd.Series | None = None) -> dict:
    """Latest technical picture for one ticker. Keys are None when history is too short."""
    c = close.dropna()
    n = len(c)
    last = float(c.iloc[-1]) if n else None

    def sma(k):
        return float(c.tail(k).mean()) if n >= k else None

    def chg(k):
        return float(c.iloc[-1] / c.iloc[-1 - k] - 1) * 100 if n > k else None

    r = rsi(c) if n >= 15 else None
    m, s, h = macd(c) if n >= 35 else (None, None, None)
    bb_mid = sma(20)
    bb_sd = float(c.tail(20).std()) if n >= 20 else None
    out = {
        "last": last,
        "sma20": bb_mid, "sma50": sma(50), "sma200": sma(200),
        "rsi14": float(r.iloc[-1]) if r is not None and pd.notna(r.iloc[-1]) else None,
        "macd": float(m.iloc[-1]) if m is not None else None,
        "macd_sig": float(s.iloc[-1]) if s is not None else None,
        "macd_hist": float(h.iloc[-1]) if h is not None else None,
        "macd_cross_up": bool(h.iloc[-1] > 0 >= h.iloc[-2]) if h is not None else False,
        "macd_cross_dn": bool(h.iloc[-1] < 0 <= h.iloc[-2]) if h is not None else False,
        "bb_upper": bb_mid + 2 * bb_sd if bb_sd is not None else None,
        "bb_lower": bb_mid - 2 * bb_sd if bb_sd is not None else None,
        "ret5": chg(5), "ret20": chg(20), "ret63": chg(63), "ret126": chg(126),
        "off_high252": float(last / c.tail(252).max() - 1) * 100 if n >= 20 else None,
        "vol20": float(c.pct_change().tail(20).std() * np.sqrt(252) * 100) if n >= 21 else None,
    }
    if volume is not None:
        v = volume.dropna()
        if len(v) >= 21 and v.tail(20).mean() > 0:
            out["vol_ratio"] = float(v.iloc[-1] / v.iloc[-21:-1].mean())
    out["trend"] = trend_label(out)
    return out


def trend_label(s: dict) -> str:
    last, s50, s200 = s.get("last"), s.get("sma50"), s.get("sma200")
    if last is None or s50 is None:
        return "데이터 부족"
    if s200 is not None:
        if last > s50 > s200:
            return "상승 추세"
        if last < s50 < s200:
            return "하락 추세"
    return "상승 우위" if last > s50 else "하락 우위"


def fear_greed_label(v: float | None) -> str:
    if v is None:
        return "알 수 없음"
    return "극단적 공포" if v < 25 else "공포" if v < 45 else "중립" if v <= 55 else "탐욕" if v <= 75 else "극단적 탐욕"


def proxy_fear_greed(spy_close: pd.Series, vix_close: pd.Series | None = None) -> pd.Series:
    """0-100 fear/greed proxy for backtests when CNN history is missing.
    Blend of SPY momentum vs 125d SMA, SPY RSI, and inverted VIX percentile."""
    c = spy_close.dropna()
    mom = (c / c.rolling(125, min_periods=60).mean() - 1).clip(-0.15, 0.15)
    mom_s = (mom + 0.15) / 0.30 * 100
    r = rsi(c)
    parts = [mom_s, r]
    if vix_close is not None and len(vix_close.dropna()) > 60:
        v = vix_close.reindex(c.index).ffill()
        pct = v.rolling(252, min_periods=60).rank(pct=True)
        parts.append((1 - pct) * 100)
    return pd.concat(parts, axis=1).mean(axis=1).clip(0, 100)
