"""Rule-based decision logic for every investor.

Each investor looks at chart analysis (trend, SMA, RSI, MACD, Bollinger, momentum)
and the market mood (Fear & Greed). Nobody is forced to buy on day one: entries
happen only when the investor's own conditions are met. Every order carries a
reason built from the numbers that triggered it.

In live runs Claude uses these signals as a starting point and adds news,
earnings and company announcements on top; in backtests they run as-is.
"""
from __future__ import annotations
import math
from dataclasses import dataclass
from .broker import Portfolio
from .indicators import fear_greed_label
from .universe import STYLE, SECTORS


@dataclass
class Ctx:
    date: str            # YYYY-MM-DD
    day: int             # trading-day index since start (cadence)
    px: dict             # ticker -> price
    tech: dict           # ticker -> indicator snapshot
    fg: float | None     # fear & greed 0-100
    fx: float
    vix: float | None = None
    session: str | None = None
    news: dict | None = None  # ticker -> [{title, publisher, time, url}]
    live: set | None = None   # tickers with a price from the current session (extended hours: only these trade)
    fund: dict | None = None  # ticker -> fundamentals (per, fwdPer, eps, revGrowth, margin, fcfYield, nextEarnings, ...)
    research: dict | None = None  # ticker -> {stars, total, entry, cycle} from the research dossiers (live runs only)


def fu(ctx, t):
    return (ctx.fund or {}).get(t) or {}


def earnings_soon(ctx, t, days=2):
    """True when the next earnings report is within `days` calendar days (binary event risk)."""
    n = fu(ctx, t).get("nextEarnings")
    if not n:
        return False
    from datetime import date
    try:
        y, m, d = map(int, n[:10].split("-")); y2, m2, d2 = map(int, ctx.date[:10].split("-"))
        return 0 <= (date(y, m, d) - date(y2, m2, d2)).days <= days
    except ValueError:
        return False


def fund_ok(ctx, t, **need):
    """Fundamental filter. Missing data never blocks (backtests have no point-in-time fundamentals)."""
    f_ = fu(ctx, t)
    if not f_:
        return True
    for key, (op, val) in need.items():
        v = f_.get(key)
        if v is None:
            continue
        if key in ("per", "fwdPer", "peg") and v <= 0:
            return False  # negative P/E = losses, never "cheap"
        if op == "<" and not v < val: return False
        if op == ">" and not v > val: return False
    return True


def fund_txt(ctx, t):
    f_ = fu(ctx, t)
    bits = []
    pe = f_.get("fwdPer") if f_.get("fwdPer") is not None else f_.get("per")
    if pe is not None:
        bits.append("선행 적자" if pe <= 0 else f"{'선행' if f_.get('fwdPer') is not None else ''}PER {pe:.1f}")
    if f_.get("epsGrowth") is not None: bits.append(f"EPS성장 {f_['epsGrowth']*100:+.0f}%")
    if f_.get("revGrowth") is not None: bits.append(f"매출성장 {f_['revGrowth']*100:+.0f}%")
    if f_.get("fcfYield") is not None: bits.append(f"FCF수익률 {f_['fcfYield']:.1f}%")
    if f_.get("lastSurprisePct") is not None: bits.append(f"직전 실적 EPS 서프라이즈 {f_['lastSurprisePct']:+.1f}%")
    return (" · " + ", ".join(bits)) if bits else ""


def f(x, d=1):
    return "?" if x is None else f"{x:.{d}f}"


def _mood(ctx):
    return f"공탐 {f(ctx.fg, 0)}({fear_greed_label(ctx.fg)})"


EXTENDED = ("pre", "post")


def _ok(ctx, t):
    """Tradable now: valid price, indicators, and in extended hours a price from this very session."""
    p = ctx.px.get(t)
    if not (p is not None and p > 0 and math.isfinite(p) and t in ctx.tech):
        return False
    if ctx.live and t not in ctx.live:
        return False  # live run: only names with a quote from this very session (never yesterday's close)
    if ctx.session in EXTENDED and ctx.live is not None and t not in ctx.live:
        return False
    return True


def _sell_all(p: Portfolio, t, ctx, why):
    q = p.qty(t)
    if q > 0 and _ok(ctx, t):
        p.sell(t, q, ctx.px[t], why, ctx.date, ctx.fx)


COOLDOWN_DAYS = 7


def _buy_weight(p: Portfolio, t, w, ctx, why, cooldown=True):
    """Buy up to weight w of portfolio value in t (never sells). Skips tickers sold in the last week."""
    if not _ok(ctx, t) or (cooldown and p.cooling(t, ctx.date, COOLDOWN_DAYS)):
        return
    if p.qty(t) == 0 and earnings_soon(ctx, t):
        return  # no fresh position into a binary earnings event
    if p.qty(t) and p.entry.get(t) == ctx.date:
        return  # already bought today: a staged entry waits at least a trading day
    why = why + fund_txt(ctx, t)
    px = ctx.px[t]
    have = p.qty(t) * px
    want = w * p.value_usd() - have
    q = p.max_buy_qty(px, want)
    if q > 0 and q * px > 0.01 * p.value_usd():  # ignore dust orders
        p.buy(t, q, px, why, ctx.date, ctx.fx)


def _k(p):
    from .adapt import knobs
    return knobs(p)


def stop_level(base_pct, tech, mult=1.0):
    """Stop distance in % (negative): the mandate's base, widened for volatile names to
    ~2.5x the daily move so a normal day's noise cannot trigger it (3x ETFs, small caps)."""
    vol = (tech or {}).get("vol20")
    daily = vol / 16 if vol else 0
    return -max(abs(base_pct), min(2.5 * daily, 25)) * mult


def _stop_checks(p, ctx, stop_pct, label="손절"):
    for t in list(p.holdings):
        h = p.holdings[t]
        lvl = stop_level(stop_pct, ctx.tech.get(t), _k(p)["stop_mult"])
        if _ok(ctx, t) and ctx.px[t] <= h.avg * (1 + lvl / 100):
            _sell_all(p, t, ctx, f"{label} {lvl:.0f}% 도달(변동성 반영): 평단 ${h.avg:.2f} → ${ctx.px[t]:.2f}")


# ---------------------------------------------------------------- style
def balanced(p, ctx):
    uni = [t for t in STYLE["balanced"] if _ok(ctx, t)]
    tp = p.drift.setdefault("tp", {})
    for t in list(p.holdings):
        s = ctx.tech.get(t, {}); h = p.holdings[t]; px_ = ctx.px.get(t)
        if not px_:
            continue
        # sell only on a real break (5% under the 200-day line with MACD negative), not on a touch
        if s.get("sma200") and px_ < s["sma200"] * 0.95 and (s.get("macd_hist") or 0) < 0:
            _sell_all(p, t, ctx, f"200일선(${f(s['sma200'],2)})보다 5% 넘게 이탈 + MACD 음전환, 추세 훼손")
            continue
        # take half the profit once per position at +25% (the backtest had only stop-loss exits)
        gain = px_ / h.avg - 1
        if gain >= 0.25 and tp.get(t) != p.entry.get(t) and _ok(ctx, t):
            q = math.floor(h.qty / 2)
            if q >= 1:
                p.sell(t, q, px_, f"평단 대비 +{gain*100:.0f}%, 절반 익절(나머지는 추세 유지 동안 보유)", ctx.date, ctx.fx)
                tp[t] = p.entry.get(t)
    if ctx.day % 5:
        return
    cash_floor = 0.15 if (ctx.fg or 50) > 80 else 0.05
    good = [t for t in uni if ctx.tech[t].get("sma200") and ctx.px[t] > ctx.tech[t]["sma200"] * 1.03
            and (ctx.tech[t].get("macd_hist") or 0) > 0 and (ctx.tech[t].get("rsi14") or 50) < 75 + _k(p)["rsi_shift"]
            and fund_ok(ctx, t, margin=(">", 0.08), roe=(">", 0.10))]
    good.sort(key=lambda t: -(ctx.tech[t].get("ret126") or 0))
    pick = good[:10]
    w = (1 - cash_floor) / 10
    for t in pick:
        s = ctx.tech[t]
        _buy_weight(p, t, w, ctx, f"200일선 위 우량주, RSI {f(s.get('rsi14'),0)}, 6개월 {f(s.get('ret126'))}% · {_mood(ctx)}")
    if (ctx.fg or 50) > 80:
        for t, h in list(p.holdings.items()):
            if p.weight(t) > 0.15:
                p.target(t, 0.12, ctx.px[t], f"{_mood(ctx)} 과열, 비중 {p.weight(t)*100:.0f}%→12% 축소", ctx.date, ctx.fx)


def aggressive(p, ctx):
    _stop_checks(p, ctx, -8)
    for t in list(p.holdings):
        s = ctx.tech.get(t, {})
        if s.get("sma20") and ctx.px.get(t, 1e9) < s["sma20"] and s.get("macd_cross_dn"):
            _sell_all(p, t, ctx, f"20일선 이탈 + MACD 데드크로스, 모멘텀 꺾임 ({f(s.get('ret5'))}% 5일)")
    lev = {"TQQQ", "SOXL"}
    cands = []
    for t in STYLE["aggressive"]:
        if not _ok(ctx, t) or p.qty(t):
            continue
        s = ctx.tech[t]
        if s.get("sma50") and s.get("sma20") and ctx.px[t] > s["sma20"] * 1.01 and s["sma20"] > s["sma50"] \
                and fund_ok(ctx, t, epsGrowth=(">", 0)) and 45 < (s.get("rsi14") or 50) < 70 + _k(p)["rsi_shift"] and (s.get("macd_hist") or 0) > 0 and (s.get("ret63") or 0) > 0 \
                and (s.get("bb_upper") is None or ctx.px[t] < s["bb_upper"]):      # not above the upper band
            cands.append(t)
    if (ctx.fg or 50) < 25:
        cands = [t for t in cands if t not in lev]  # no leverage in panic
    cands.sort(key=lambda t: -(ctx.tech[t].get("ret63") or 0))
    slots = 5 - len(p.holdings)
    lev_w = sum(p.weight(t) for t in p.holdings if t in lev)
    for t in cands[:max(0, slots)]:
        if t in lev and lev_w >= 0.3:
            continue
        s = ctx.tech[t]
        _buy_weight(p, t, 0.19, ctx, f"정배열(가>20일>50일), 3개월 {f(s.get('ret63'))}%, MACD+, RSI {f(s.get('rsi14'),0)}(과열 전), 볼린저 상단 아래")
        if t in lev:
            lev_w += 0.19


DEF_W = {"SCHD": .18, "VIG": .08, "JNJ": .07, "PG": .07, "KO": .07, "PEP": .06, "XLU": .05, "IEF": .17, "TLT": .07, "GLD": .18}


def defensive(p, ctx):
    for t, w in DEF_W.items():
        if not _ok(ctx, t):
            continue
        cur = p.weight(t)
        if p.qty(t) == 0 and ctx.day == 0 and False:
            pass
        if abs(cur - w) > 0.05 or (p.cash > 0.05 * p.value_usd() and cur < w - 0.005):
            s = ctx.tech[t]
            why = (f"목표 {w*100:.0f}% 대비 {cur*100:.0f}%, 리밸런싱(적립금 포함)" if p.qty(t) else
                   f"방어 자산 편입(목표 {w*100:.0f}%), 추세 {s.get('trend')} · {_mood(ctx)}")
            p.target(t, w, ctx.px[t], why, ctx.date, ctx.fx, tol=0.02)


def value(p, ctx):
    traded = 0
    for t in list(p.holdings):
        h, s = p.holdings[t], ctx.tech.get(t, {})
        if not _ok(ctx, t):
            continue
        if ctx.px[t] >= h.avg * 1.35:
            _sell_all(p, t, ctx, f"평단 대비 +{(ctx.px[t]/h.avg-1)*100:.0f}%, 목표가 도달로 차익 실현"); traded += 1
        elif s.get("sma200") and ctx.px[t] < s["sma200"] * 0.85:
            _sell_all(p, t, ctx, f"200일선 −15% 아래({f(ctx.px[t]/s['sma200']*100-100)}%), 가치 함정 판단"); traded += 1
    if traded or len(p.holdings) >= 8:
        return
    cands = []
    for t in STYLE["value"]:
        if not _ok(ctx, t) or p.qty(t):
            continue
        s = ctx.tech[t]
        broken = s.get("sma200") and ctx.px[t] < s["sma200"] * 0.90  # stay clear of the value-trap exit zone
        if (s.get("rsi14") or 50) < 42 + _k(p)["rsi_shift"] and (s.get("off_high252") or 0) < -10 and s.get("sma50") and ctx.px[t] < s["sma50"] \
                and not broken and fund_ok(ctx, t, fwdPer=("<", 18), per=("<", 25), fcfYield=(">", 3), debtToEq=("<", 200)):
            cands.append(t)
    cands.sort(key=lambda t: ctx.tech[t].get("rsi14") or 50)
    if cands:
        t = cands[0]; s = ctx.tech[t]
        _buy_weight(p, t, 0.12, ctx, f"고점 대비 {f(s.get('off_high252'))}%, RSI {f(s.get('rsi14'),0)} 눌림 · {_mood(ctx)}")


def contrarian(p, ctx):
    n = 0
    for t in list(p.holdings):
        h = p.holdings[t]
        if not _ok(ctx, t):
            continue
        if ctx.px[t] >= h.avg * 1.15:
            _sell_all(p, t, ctx, f"반등 +{(ctx.px[t]/h.avg-1)*100:.0f}%, 익절 규칙(+15%)"); n += 1
        elif p.entry.get(t) and _days(p.entry[t], ctx.date) > 90 and ctx.px[t] < h.avg * 0.9:
            _sell_all(p, t, ctx, f"90일 보유에도 {(ctx.px[t]/h.avg-1)*100:.0f}%, 반등 실패로 정리"); n += 1
    fg = ctx.fg or 50
    size = 0.12 if fg < 25 else 0.08
    cash_min = 0.2 if fg < 25 else 0.3
    cands = []
    for t in STYLE["contrarian"]:
        if not _ok(ctx, t):
            continue
        s = ctx.tech[t]
        if (s.get("rsi14") or 50) < 30 + _k(p)["rsi_shift"] and (s.get("off_high252") or 0) < -20:
            cands.append(t)
    cands.sort(key=lambda t: ctx.tech[t].get("rsi14") or 50)
    for t in cands:
        if n >= 3 or p.cash / max(p.value_usd(), 1) - size < cash_min:
            break
        if p.weight(t) >= 0.16:
            continue
        s = ctx.tech[t]
        before = len(p.fills)
        _buy_weight(p, t, min(p.weight(t) + size, 0.17), ctx,
                    f"과매도 RSI {f(s.get('rsi14'),0)}, 고점 대비 {f(s.get('off_high252'))}% · {_mood(ctx)} 분할매수")
        n += len(p.fills) - before


def smallcap(p, ctx):
    _stop_checks(p, ctx, -15)
    for t in list(p.holdings):
        s = ctx.tech.get(t, {})
        if s.get("sma50") and ctx.px.get(t, 1e9) < s["sma50"] * 0.95:
            _sell_all(p, t, ctx, f"50일선 −5% 이탈(${f(s['sma50'],2)}), 성장 추세 훼손")
    if ctx.day % 5:
        return
    good = []
    for t in STYLE["smallcap"]:
        if not _ok(ctx, t) or p.qty(t):
            continue
        s = ctx.tech[t]
        if s.get("sma50") and s.get("sma20") and ctx.px[t] > s["sma20"] > s["sma50"] and (s.get("ret63") or 0) > 0 \
                and (s.get("rsi14") or 50) < 75 + _k(p)["rsi_shift"] and fund_ok(ctx, t, revGrowth=(">", 0.15)):
            good.append(t)
    good.sort(key=lambda t: -(ctx.tech[t].get("ret126") or ctx.tech[t].get("ret63") or 0))
    for t in good[:max(0, 7 - len(p.holdings))]:
        s = ctx.tech[t]
        _buy_weight(p, t, 0.13, ctx, f"50일선 위 성장주, 3개월 {f(s.get('ret63'))}%, RSI {f(s.get('rsi14'),0)}")


def dividend(p, ctx):
    """배당형: 배당을 꾸준히 늘려온 회사를 모아 배당을 재투자한다. 배당 삭감이나 큰 하락이면 판다."""
    for t in list(p.holdings):
        f_ = fu(ctx, t); s = ctx.tech.get(t, {}); h = p.holdings[t]
        if not _ok(ctx, t):
            continue
        if f_.get("divLast4") and f_.get("divPrev4") and f_["divLast4"] < f_["divPrev4"] * 0.9:
            _sell_all(p, t, ctx, f"배당 삭감: 최근 4회 합 ${f_['divLast4']:.2f} < 직전 4회 ${f_['divPrev4']:.2f}의 90%, 보유 근거 소멸")
        elif ctx.px[t] < h.avg * (1 + stop_level(-22, s, _k(p)["stop_mult"]) / 100):
            _sell_all(p, t, ctx, f"평단 ${h.avg:.2f} 대비 {f((ctx.px[t]/h.avg-1)*100)}%: 배당으로 메울 수 없는 하락, 손절")
    # dividend reinvestment: once the cash from dividends covers a share, add one to the most underweight holding
    if p.holdings and p.cash < 0.04 * p.value_usd():
        held = [t for t in p.holdings if _ok(ctx, t) and not p.cooling(t, ctx.date)]
        held.sort(key=lambda t: p.weight(t))
        for t in held[:1]:
            if p.max_buy_qty(ctx.px[t]) >= 1 and p.div_usd > 0 and p.entry.get(t) != ctx.date:
                p.buy(t, 1, ctx.px[t], f"배당 재투자: 그동안 받은 배당(세후 ${p.div_usd:,.2f}) 등 현금으로 비중이 가장 낮은 {t} 1주 추가", ctx.date, ctx.fx)
        return
    cands = []
    for t in STYLE["dividend"]:
        if not _ok(ctx, t) or p.qty(t) or p.cooling(t, ctx.date):
            continue
        f_ = fu(ctx, t); s = ctx.tech[t]
        y = f_.get("divYield") or 0
        if t == "SCHD":
            y = 3.5
        if not (2.0 <= y <= 9.0):
            continue  # too little to matter, or a yield trap
        payout = f_.get("payout")
        reit = "REIT" in (f_.get("industry") or "") or (f_.get("sector") == "Real Estate")
        if payout is not None and not reit and not (0 < payout < 0.85):
            continue  # paying out more than it earns (or losing money)
        if t != "SCHD" and (f_.get("divGrowthYears") is None or f_["divGrowthYears"] < 3):
            continue  # no verified record of raising the dividend: wait for the data
        if f_.get("divLast4") and f_.get("divPrev4") and f_["divLast4"] < f_["divPrev4"] * 0.97:
            continue
        if not (s.get("sma200") and ctx.px[t] > s["sma200"] * 0.9) or (s.get("rsi14") or 50) >= 65:
            continue  # not a falling knife, not chasing
        if earnings_soon(ctx, t):
            continue
        cands.append(t)
    if not cands:
        return
    def pr(vals):
        o = sorted(vals); return lambda v: (o.index(v) + 1) / len(o)
    yv = {t: (fu(ctx, t).get("divYield") or 3.5) for t in cands}
    gv = {t: min(fu(ctx, t).get("divGrowthYears") or 0, 10) for t in cands}
    sv = {t: -(fu(ctx, t).get("payout") or 0.6) for t in cands}
    ry, rg, rs = pr(list(yv.values())), pr(list(gv.values())), pr(list(sv.values()))
    cands.sort(key=lambda t: -(0.4 * ry(yv[t]) + 0.35 * rg(gv[t]) + 0.25 * rs(sv[t])))
    for t in cands[:max(0, 12 - len(p.holdings))]:
        f_ = fu(ctx, t); s = ctx.tech[t]
        _buy_weight(p, t, 0.08, ctx,
                    (f"배당수익률 {f(yv[t])}%, 배당 {gv[t]}년 연속 증가" if t != "SCHD" else "미국 배당성장 ETF, 배당수익률 약 3.5%")
                    + (f", 5년 배당 성장 연 {f(f_.get('divCagr5'))}%" if f_.get("divCagr5") is not None else "")
                    + (f", 배당성향 {f((f_.get('payout') or 0)*100,0)}%" if f_.get("payout") else "")
                    + f", 200일선 대비 {f((ctx.px[t]/s['sma200']-1)*100)}%, RSI {f(s.get('rsi14'),0)}")


def claude_proxy(p, ctx):
    """Backtest stand-in for Claude's discretionary book: regime switching on trend + mood."""
    if ctx.day % 5:
        return
    s = ctx.tech.get("SPY", {})
    fg = ctx.fg or 50
    if s.get("sma200") and ctx.px.get("SPY", 0) > s["sma200"]:
        tgt = {"QQQ": .35, "SPY": .25, "SMH": .15, "GLD": .10, "IEF": .10} if fg < 80 else \
              {"QQQ": .25, "SPY": .25, "SMH": .05, "GLD": .15, "IEF": .20}
        why = f"SPY 200일선 위 위험선호 · {_mood(ctx)}"
    else:
        tgt = {"SPY": .20, "GLD": .30, "IEF": .40}
        why = f"SPY 200일선 아래 방어 전환 · {_mood(ctx)}"
    for t in list(p.holdings):
        if t not in tgt:
            _sell_all(p, t, ctx, why + ", 비중 제외")
    for t, w in sorted(tgt.items(), key=lambda kv: p.weight(kv[0]) - kv[1], reverse=True):
        if _ok(ctx, t):
            p.target(t, w, ctx.px[t], why + f", 목표 {w*100:.0f}%", ctx.date, ctx.fx, tol=0.05)


def discretionary(p, ctx):
    """Pure-judgment investors (no mandate). No rule signals: Claude decides live from the evidence."""
    return


def sector(key):
    cfg = SECTORS[key]

    def run(p, ctx):
        for t in list(p.holdings):
            s = ctx.tech.get(t, {})
            below = p.drift.setdefault("below50", {})
            if t != cfg["etf"] and s.get("sma50") and ctx.px.get(t, 1e9) < s["sma50"] * 0.95:
                # two trading days in a row under the line before selling: one bad day is often noise
                if below.get(t) is None:
                    below[t] = ctx.date
                elif below[t] != ctx.date:
                    _sell_all(p, t, ctx, f"50일선 −5% 아래 이틀째, 섹터 내 약세 ({f(s.get('ret20'))}% 20일)")
                    below.pop(t, None)
            else:
                below.pop(t, None)
        if ctx.day % 5:
            return
        good = [t for t in cfg["names"] if _ok(ctx, t) and ctx.tech[t].get("sma50") and ctx.tech[t].get("sma20")
                and ctx.px[t] > ctx.tech[t]["sma20"] > ctx.tech[t]["sma50"]      # short-term trend confirmed
                and (ctx.tech[t].get("ret63") or 0) > 0                          # ranking only among real gainers
                and fund_ok(ctx, t, epsGrowth=(">", -0.2), revGrowth=(">", -0.03), margin=(">", 0))  # a growing, profitable business
                and (ctx.tech[t].get("rsi14") or 50) < 75 + _k(p)["rsi_shift"]]
        # rank on price strength AND business growth, not momentum alone
        def pr(vals):
            o = sorted(vals); return lambda v: (o.index(v) + 1) / len(o) if v in o else 0.5
        r63 = pr([ctx.tech[t].get("ret63") or 0 for t in good])
        rg = pr([(fu(ctx, t).get("revGrowth") or 0) for t in good])
        eg = pr([(fu(ctx, t).get("epsGrowth") or 0) for t in good])
        good.sort(key=lambda t: -(0.5 * r63(ctx.tech[t].get("ret63") or 0) + 0.25 * rg(fu(ctx, t).get("revGrowth") or 0)
                                  + 0.25 * eg(fu(ctx, t).get("epsGrowth") or 0)))
        pick = good[:5]
        e = cfg["etf"]
        if p.qty(e) and _ok(ctx, e) and p.weight(e) > 0.33:
            p.target(e, 0.30, ctx.px[e], f"{e} 비중 {p.weight(e)*100:.0f}%로 ETF 한도 30% 초과, 축소", ctx.date, ctx.fx, tol=0.0)
        es = ctx.tech.get(e, {})
        etf_up = es.get("sma50") and ctx.px.get(e, 0) > es["sma50"]
        if len(pick) < 3 and _ok(ctx, e) and etf_up:
            _buy_weight(p, e, 0.30, ctx, f"강한 종목 {len(pick)}개뿐, 섹터 ETF {e}(50일선 ${es['sma50']:.2f} 위)로 분산")
        elif p.qty(e) and len(pick) >= 4:
            _sell_all(p, e, ctx, f"섹터 내 강세 종목 {len(pick)}개로 늘어 ETF→개별주 전환")
        for t in pick:
            s = ctx.tech[t]
            _buy_weight(p, t, 0.17, ctx, f"섹터 {len(cfg['names'])}개 중 주가 강도·매출·EPS 성장 종합 상위: 3개월 {f(s.get('ret63'))}%, 50일선 위, RSI {f(s.get('rsi14'),0)}")
        # like a person who follows one sector: up to 2 related names outside it (at most ~25% together)
        adj = ADJACENT.get(key) or {}
        if len(pick) >= 2:
            held_adj = [t for t in p.holdings if t in adj]
            cand = [t for t in adj if t not in held_adj and _ok(ctx, t) and ctx.tech[t].get("sma50") and ctx.tech[t].get("sma20")
                    and ctx.px[t] > ctx.tech[t]["sma20"] > ctx.tech[t]["sma50"] and (ctx.tech[t].get("ret63") or 0) > 0
                    and fund_ok(ctx, t, epsGrowth=(">", -0.2), margin=(">", 0)) and (ctx.tech[t].get("rsi14") or 50) < 72]
            cand.sort(key=lambda t: -(ctx.tech[t].get("ret63") or 0))
            for t in cand[:max(0, 2 - len(held_adj))]:
                s = ctx.tech[t]
                _buy_weight(p, t, 0.12, ctx, f"섹터 연관 종목: {adj[t]}. 3개월 {f(s.get('ret63'))}%, 50일선 위, RSI {f(s.get('rsi14'),0)}")
    return run


# Related names a sector follower would also own, with the link to the sector.
ADJACENT = {
    "tech": {"SMH": "반도체 ETF(기술 기업 실적의 원가·수요 지표)", "IGV": "소프트웨어 ETF", "ANET": "데이터센터 네트워크 장비",
             "VRT": "데이터센터 전력·냉각 설비", "EQIX": "데이터센터 리츠", "NBIS": "AI 클라우드 인프라"},
    "semis": {"VRT": "AI 데이터센터 전력·냉각", "ANET": "AI 데이터센터 네트워크", "ETN": "데이터센터 전력 설비",
              "GEV": "전력망·가스터빈(데이터센터 전력 수요)", "VST": "데이터센터용 전력 판매", "CEG": "원전 전력(빅테크 장기계약)",
              "SMCI": "AI 서버 조립", "DELL": "AI 서버", "COHR": "광통신 부품", "GLW": "광섬유·유리기판"},
    "health": {"XBI": "바이오 ETF", "WELL": "요양·의료 시설 리츠", "CI": "건강보험·약제 관리", "HIMS": "원격진료·약 구독",
               "IDXX": "동물 진단", "ZTS": "동물 의약품"},
    "fin": {"PYPL": "온라인 결제", "XYZ": "블록(스퀘어) 결제·캐시앱", "COIN": "가상자산 거래소", "HOOD": "개인 투자 앱",
            "SOFI": "디지털 은행", "NU": "남미 디지털 은행", "KRE": "지역은행 ETF", "IBKR": "온라인 증권"},
    "energy": {"KMI": "가스 파이프라인", "WMB": "가스 파이프라인", "ET": "에너지 수송 파이프라인", "CCJ": "우라늄 채굴",
               "LEU": "농축 우라늄", "NEE": "재생에너지 전력", "XLU": "유틸리티 ETF", "XLB": "소재 ETF"},
    "consumer": {"V": "카드 결제(소비 지출)", "MA": "카드 결제(소비 지출)", "XRT": "소매 ETF", "UBER": "모빌리티·배달",
                 "DASH": "음식 배달", "ABNB": "여행 숙박", "SPOT": "음악 구독"},
    "industrial": {"PLTR": "국방·정부 데이터 소프트웨어", "VST": "전력(공장·데이터센터 수요)", "CEG": "원전 전력",
                   "XLB": "소재 ETF", "IYT": "운송 ETF", "FDX": "택배·물류", "VMC": "건설 골재"},
    "reit": {"DHI": "주택 건설", "LEN": "주택 건설", "VMC": "건설 골재", "MLM": "건설 골재", "XLU": "유틸리티 ETF",
             "ITB": "주택건설 ETF", "HD": "주택 수리·자재 유통"},
}


def stars(p, ctx):
    """별점형: 섹터와 상관없이 리서치 추천도 ★4개 이상 종목을 모은다. 별이 2개 이하로 떨어지면 판다."""
    rs = ctx.research or {}
    if not rs:
        return  # no research ratings (backtests): nothing to act on
    for t in list(p.holdings):
        r = rs.get(t) or {}
        if not _ok(ctx, t):
            continue
        s = ctx.tech.get(t, {})
        if r.get("stars") is not None and r["stars"] <= 2:
            _sell_all(p, t, ctx, f"추천도가 ★{r['stars']}개로 떨어짐(총점 {r.get('total')}, 매수 타이밍 {r.get('entry')})")
        elif ctx.px[t] < p.holdings[t].avg * (1 + stop_level(-12, s, _k(p)["stop_mult"]) / 100):
            _sell_all(p, t, ctx, f"평단 ${p.holdings[t].avg:.2f} 대비 {f((ctx.px[t]/p.holdings[t].avg-1)*100)}% 손절")
    cand = [t for t, r in rs.items() if (r.get("stars") or 0) >= 4 and not p.qty(t) and _ok(ctx, t)
            and not p.cooling(t, ctx.date) and not earnings_soon(ctx, t)]
    cand.sort(key=lambda t: -(rs[t].get("rating") if rs[t].get("rating") is not None else -9))
    for t in cand[:max(0, 10 - len(p.holdings))]:
        r = rs[t]; s = ctx.tech.get(t, {})
        _buy_weight(p, t, 0.10, ctx, f"리서치 추천도 ★{r['stars']}개: 총점 {r.get('total')}, 매수 타이밍 {r.get('entry')}"
                    + (", 업황 호황 감안됨" if r.get("cycle") == 1 else "") + f", RSI {f(s.get('rsi14'),0)}")


def spy(p, ctx):
    """Buy-and-hold SPY; every deposit is invested the day it arrives (적립식)."""
    if _ok(ctx, "SPY") and p.cash > 0.01 * p.value_usd():
        q = p.max_buy_qty(ctx.px["SPY"])
        if q:
            why = "벤치마크: 첫날 전액 매수 후 보유" if not p.holdings else "벤치마크: 월 적립금 전액 SPY 매수"
            p.buy("SPY", q, ctx.px["SPY"], why, ctx.date, ctx.fx)


def me(p, ctx):
    return  # real account: only the user's reported trades


def clone_hold(p, ctx):
    W = p.base_weights
    if p.cash > 0.05 * p.value_usd():  # deposits go straight into the same two names
        for t, w in W.items():
            _buy_weight(p, t, w, ctx, f"월 적립금 투입: 기준 비중 {w*100:.0f}%까지 매수", cooldown=False)
        return
    for t, w in W.items():
        if _ok(ctx, t) and abs(p.weight(t) - w) > 0.10:
            other = [x for x in W if x != t][0]
            if p.weight(t) > w:  # sell overweight first, then buy the other with proceeds
                p.target(t, w, ctx.px[t], f"비중 {p.weight(t)*100:.0f}%로 기준 {w*100:.0f}%에서 10%p 넘게 벗어나 리밸런싱", ctx.date, ctx.fx)
                if _ok(ctx, other):
                    _buy_weight(p, other, W[other], ctx, "리밸런싱 매도 대금으로 비중 복원")
            return


def clone_swing(p, ctx):
    W = p.base_weights
    n = 0
    for t in W:
        if not _ok(ctx, t) or n >= 2:
            continue
        ref = p.last_fill_px.get(t)
        if ref is None:
            continue
        px = ctx.px[t]
        if px >= ref * 1.08 and p.qty(t) > 0:
            p.sell(t, p.qty(t) / 3, px, f"직전 체결 ${ref:.2f} 대비 +{(px/ref-1)*100:.1f}%, 1/3 차익", ctx.date, ctx.fx); n += 1
        elif px <= ref * 0.92 and p.cash > 0:
            v = p.value_usd()
            budget = min(p.cash, v * W[t] - p.qty(t) * px)
            q = p.max_buy_qty(px, budget)
            if q > 0:
                p.buy(t, q, px, f"직전 체결 ${ref:.2f} 대비 {(px/ref-1)*100:.1f}%, 눌림 재매수", ctx.date, ctx.fx); n += 1
            else:
                p.last_fill_px[t] = px  # reset reference so the band follows price
    # cash cap 50%
    if p.cash > 0.5 * p.value_usd():
        t = min(W, key=lambda x: p.weight(x) / W[x])
        if _ok(ctx, t):
            _buy_weight(p, t, W[t], ctx, "현금 50% 초과, 규칙상 재투입", cooldown=False)


def clone_reset(p, ctx):
    if ctx.day % 5:
        return
    for t in list(p.holdings):
        s = ctx.tech.get(t, {})
        h = p.holdings[t]
        if t not in p.base_weights and _ok(ctx, t) and ctx.px[t] <= h.avg * (1 + stop_level(-12, s, _k(p)["stop_mult"]) / 100):
            _sell_all(p, t, ctx, f"갈아탄 종목 손절선 도달: 평단 ${h.avg:.2f} → ${ctx.px[t]:.2f}")
            continue
        if t in p.base_weights and s.get("sma50") and _ok(ctx, t) and ctx.px[t] < s["sma50"] * 0.9 \
                and (s.get("ret20") or 0) < -20:
            _sell_all(p, t, ctx, f"50일선 −10% 아래, 20일 {f(s.get('ret20'))}% 급락: 보유 근거 붕괴로 손절")
            continue
        if t in p.base_weights and s.get("sma200") and ctx.px.get(t, 1e9) < s["sma200"] \
                and (s.get("macd_hist") or 0) < 0 and (s.get("ret63") or 0) < 0:
            _sell_all(p, t, ctx, f"200일선 아래 + MACD 음수 + 3개월 {f(s.get('ret63'))}%, 보유 근거 약화로 손절")
    pool = STYLE["balanced"] + SECTORS["semis"]["names"]
    good = [t for t in dict.fromkeys(pool) if _ok(ctx, t) and not p.cooling(t, ctx.date) and ctx.tech[t].get("sma50") and ctx.px[t] > ctx.tech[t]["sma50"]
            and (ctx.tech[t].get("rsi14") or 50) < 75]
    good.sort(key=lambda t: -(ctx.tech[t].get("ret63") or 0))
    if p.cash > 0.05 * p.value_usd():
        slots = [t for t in good if not p.qty(t)][:max(0, min(3, 6 - len(p.holdings)))]
        for i, t in enumerate(slots):
            s = ctx.tech[t]
            share = p.cash / (len(slots) - i)
            q = p.max_buy_qty(ctx.px[t], share)
            if q:
                p.buy(t, q, ctx.px[t], f"갈아타기: 3개월 {f(s.get('ret63'))}% 강세, 50일선 위, RSI {f(s.get('rsi14'),0)}", ctx.date, ctx.fx)


def _days(a, b):
    from datetime import date
    y1, m1, d1 = map(int, a.split("-")); y2, m2, d2 = map(int, b.split("-"))
    return (date(y2, m2, d2) - date(y1, m1, d1)).days


DECIDE = {"pure_a": discretionary, "claude_pick": discretionary, "claude_value": discretionary, "claude_growth": discretionary, "claude_event": discretionary, "balanced": balanced, "aggressive": aggressive, "defensive": defensive, "value": value,
          "contrarian": contrarian, "smallcap": smallcap, "dividend": dividend, "stars": stars, "claude": claude_proxy, "spy": spy, "me": me,
          "clone_hold": clone_hold, "clone_swing": clone_swing, "clone_reset": clone_reset}
DECIDE.update({k: sector(k) for k in SECTORS})


def init_me_like(p: Portfolio, ctx: Ctx, account: dict):
    """Copy the user's real account. `account` comes from the private league database, never from
    this repo: either {"holdings": [{t, qty, avg}], "cashUsd"} (exact) or legacy {weights, valueKrw, lossMult}.
    seedKrw = cost basis in USD x today's rate unless the account gives one."""
    from .broker import Holding
    p.cash = float(account.get("cashUsd") or 0)
    if account.get("holdings"):
        cost = 0.0
        for h in account["holdings"]:
            t, q, avg = h["t"], int(h["qty"]), float(h["avg"])
            px = ctx.px.get(t, avg)
            p.holdings[t] = Holding(t, q, avg, px)
            p.last_fill_px[t] = px
            p.entry[t] = ctx.date
            cost += q * avg
        p.seed_krw = float(account.get("seedKrw") or round((cost + p.cash) * ctx.fx))
        v = sum(h.qty * h.px for h in p.holdings.values())
        p.base_weights = {t: round(h.qty * h.px / v, 4) for t, h in p.holdings.items()} if v else {}
    else:
        weights, value_krw, loss_mult = account["weights"], account["valueKrw"], account["lossMult"]
        usd = value_krw / ctx.fx
        p.cash = usd
        p.base_weights = dict(weights)
        for t, w in weights.items():
            px = ctx.px[t]
            q = int(math.floor(usd * w / px))
            p.cash -= q * px
            p.holdings[t] = Holding(t, q, px * loss_mult, px)
            p.last_fill_px[t] = px
            p.entry[t] = ctx.date
    p.check()

CAPS = {"stars": .12, "dividend": .12, "balanced": .15, "aggressive": .25, "smallcap": .18, "value": .18, "contrarian": .18, "claude": .40}
CAPS.update({k: .22 for k in SECTORS})


NO_PROTECT = {"spy", "defensive", "me", "clone_hold", "clone_swing", "clone_reset", "pure_a", "claude_pick", "claude_value",
              "claude_growth", "claude_event"}


def _protect_gains(p, ctx):
    """Rule investors: once a position has been +10% or more, a 15% fall from its best price sells
    half (once per position). The 1-year backtest had semis give back 40% from its peak."""
    if p.pid in NO_PROTECT:
        return
    peak, done = p.drift.setdefault("peak", {}), p.drift.setdefault("protected", {})
    for t in list(p.holdings):
        px_ = ctx.px.get(t); h = p.holdings[t]
        if not px_:
            continue
        key = p.entry.get(t) or ""
        pk = peak.get(t)
        if not pk or pk[1] != key:
            pk = [max(px_, h.avg), key]
        pk[0] = max(pk[0], px_)
        peak[t] = pk
        if done.get(t) == key or pk[0] < h.avg * 1.10 or px_ > pk[0] * 0.85 or not _ok(ctx, t):
            continue
        q = math.floor(h.qty / 2)
        if q >= 1:
            p.sell(t, q, px_, f"고점 ${pk[0]:.2f} 대비 {(px_/pk[0]-1)*100:.0f}% 하락, 번 것의 절반 지키기(절반 매도)", ctx.date, ctx.fx)
            done[t] = key
    for t in list(peak):
        if t not in p.holdings:
            peak.pop(t, None)


def _with_trim(pid, fn):
    cap = CAPS.get(pid)

    def run(p, ctx):
        from .explain import evidence
        p.evidence_fn = lambda t: evidence(ctx, t, ctx.news)
        # extended hours: at most one order per investor per hour (the live step runs every few minutes)
        p.budget = (0 if p.pid in (getattr(ctx, 'ext_used', None) or ()) else 1) if ctx.session in EXTENDED else None
        _protect_gains(p, ctx)
        fn(p, ctx)
        if cap is None or ctx.day % 5:
            p.budget = None
            return
        for t in list(p.holdings):
            if t in {SECTORS.get(pid, {}).get("etf")} or not _ok(ctx, t):
                continue
            w = p.weight(t)
            if w > cap + 0.05:
                h = p.holdings[t]
                gain = (ctx.px[t] / h.avg - 1) * 100
                why = (f"평단 대비 +{gain:.0f}% 상승해 비중 {w*100:.0f}%, 한도 {cap*100:.0f}% 초과분 차익 실현" if gain > 0
                       else f"비중 {w*100:.0f}%로 한도 {cap*100:.0f}% 초과, 초과분 축소")
                p.target(t, cap, ctx.px[t], why, ctx.date, ctx.fx, tol=0.0)
        p.budget = None
    return run


DECIDE = {k: _with_trim(k, v) for k, v in DECIDE.items()}
