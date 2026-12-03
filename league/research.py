"""Per-stock research dossier built from fundamentals.json + research.json + price history.

Each dossier is factual (numbers with dates) and scored relative to the stock's sector peers:
growth, value, quality, earnings (beats + estimate revisions) and price momentum, 0-100.
Investors cite these dossiers in their trade evidence; the dashboard shows them.
"""
from __future__ import annotations
import math
import statistics as st
import pandas as pd

from .indicators import snapshot


def _num(x):
    return x if isinstance(x, (int, float)) and x is not None and math.isfinite(x) else None


def _pct(a, b):
    return (a / b - 1) * 100 if a is not None and b not in (None, 0) else None


def _fmt_money(v):
    if v is None:
        return "?"
    a = abs(v)
    s = f"{a/1e9:.2f}B" if a >= 1e9 else f"{a/1e6:.1f}M"
    return ("-" if v < 0 else "") + "$" + s


def _cagr(first, last, years):
    if not first or not last or first <= 0 or last <= 0 or years <= 0:
        return None
    return ((last / first) ** (1 / years) - 1) * 100


def _rank(values: dict, key, higher_better=True):
    """Percentile 0-100 of each ticker's value among those with data."""
    vals = {t: v for t, v in values.items() if v is not None}
    if len(vals) < 3:
        return {t: 50.0 for t in vals}
    order = sorted(vals, key=lambda t: vals[t], reverse=higher_better)  # best first -> 100
    n = len(order)
    return {t: round(100 * (1 - i / (n - 1)), 1) for i, t in enumerate(order)}


def dossier(t, f: dict, r: dict, close: pd.Series | None, vol: pd.Series | None):
    d = {"t": t, "sector": f.get("sector"), "industry": f.get("industry"), "mcap": f.get("mcap")}
    # valuation
    d["valuation"] = {k: f.get(k) for k in ("per", "fwdPer", "peg2", "pbr", "fcfYield", "divYield") if f.get(k) is not None}
    # latest-year growth and last surprise from the daily fundamentals: used when the deep history is missing
    d["dataFlags"] = f.get("dataFlags") or []
    d["scale"] = {"mcap": f.get("mcap"), "debtToEq": f.get("debtToEq"), "revGrowth": f.get("revGrowth")}
    d["fundGrowth"] = {"rev": None if f.get("revGrowth") is None else round(f["revGrowth"] * 100, 1),
                       "eps": None if f.get("epsGrowth") is None else round(f["epsGrowth"] * 100, 1),
                       "surprise": f.get("lastSurprisePct")}
    # growth: quarterly YoY
    q = r.get("quarters") or []
    yoy = [x for x in q if x.get("revYoY") is not None]
    d["quarters"] = q[-8:]
    last4 = yoy[-4:]
    if last4:
        d["revYoYLast"] = last4[-1]["revYoY"]
        d["revYoYTrend"] = [x["revYoY"] for x in last4]
        d["revAccel"] = (last4[-1]["revYoY"] - last4[0]["revYoY"]) if len(last4) >= 2 else None
    nm = [x.get("netMargin") for x in q[-4:] if x.get("netMargin") is not None]
    om = [x.get("opMargin") for x in q[-4:] if x.get("opMargin") is not None]
    if nm:
        d["netMarginTrend"] = nm
    if om:
        d["opMarginTrend"] = om
    ann = [a for a in (r.get("annual") or []) if a.get("revenue")]
    d["annual"] = ann
    if len(ann) >= 2:
        d["revCAGR"] = _cagr(ann[0]["revenue"], ann[-1]["revenue"], len(ann) - 1)
        e0, e1 = ann[0].get("eps"), ann[-1].get("eps")
        d["epsCAGR"] = _cagr(e0, e1, len(ann) - 1)
    # earnings track record
    eh = r.get("epsHistory") or []
    d["epsHistory"] = eh
    # each quarter's surprise is capped at +/-50%: a tiny estimate (a few cents) makes a +300% that says little
    s_ = [max(-50.0, min(50.0, x["surprisePct"])) for x in eh if x.get("surprisePct") is not None]
    if s_ and f.get("thinForeign"):
        s_ = []  # foreign ADR with fewer than 5 analysts: estimates often in a different unit
        d["surpriseSkipped"] = True
    if s_:
        d["beats"] = sum(1 for x in s_ if x > 0)
        d["reports"] = len(s_)
        d["avgSurprise"] = round(st.mean(s_), 2)
    # estimate revisions (current year EPS estimate now vs 30 / 90 days ago)
    tr = (r.get("epsTrend") or {}).get("0y") or {}
    cur, d30, d90 = tr.get("current"), tr.get("30daysAgo"), tr.get("90daysAgo")
    if cur is not None and d90:
        d["epsRev90"] = round(_pct(cur, d90), 2) if d90 > 0 else None
    if cur is not None and d30:
        d["epsRev30"] = round(_pct(cur, d30), 2) if d30 > 0 else None
    ge = (r.get("growthEst") or {})
    d["growthEst"] = {k: (v.get("stockTrend") if isinstance(v, dict) else v) for k, v in ge.items()}
    # analysts
    rc = r.get("ratingChanges") or []
    d["ratingChanges"] = rc[:8]
    d["ups"] = sum(1 for x in rc if (x.get("action") or "").lower() in ("up", "upgrade"))
    d["downs"] = sum(1 for x in rc if (x.get("action") or "").lower() in ("down", "downgrade"))
    d["analyst"] = {"rating": f.get("rating"), "n": f.get("analysts"), "target": f.get("target")}
    d["quality"] = {k: f.get(k) for k in ("margin", "opMargin", "roe", "debtToEq") if f.get(k) is not None}
    d["nextEarnings"] = f.get("nextEarnings"); d["nextEpsEst"] = f.get("nextEpsEst")
    # price context
    if close is not None and len(close.dropna()) > 30:
        s = snapshot(close.dropna(), vol)
        d["price"] = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in s.items()
                      if k in ("last", "sma50", "sma200", "rsi14", "ret20", "ret63", "ret126", "off_high252", "vol20", "trend")}
        if f.get("target") and s.get("last"):
            d["analyst"]["upside"] = round(_pct(f["target"], s["last"]), 1)
    return d


def entry_score(d) -> tuple[int | None, list[str]]:
    """Is now a reasonable time to buy? Absolute 0-100 from where the price sits in its trend
    (200/50-day lines), RSI, room to the analyst target, earnings within a week and volatility.
    Recomputed whenever the dossiers are rebuilt (each daily feed, twice a day)."""
    p, a = d.get("price") or {}, d.get("analyst") or {}
    last, s50, s200, rsi = p.get("last"), p.get("sma50"), p.get("sma200"), p.get("rsi14")
    if not (last and s200 and s50 and rsi is not None):
        return None, ["주가 이력이 짧아 타이밍 점수 없음"]
    why, parts = [], []
    r = (last / s200 - 1) * 100
    parts.append(15 if r < -15 else 35 if r < 0 else 85 if r < 15 else 60 if r < 30 else 30)
    why.append(f"200일선 대비 {r:+.0f}%" + (" (장기 하락 추세)" if r < 0 else " (과열권)" if r >= 30 else ""))
    if last >= s50:
        parts.append(70); why.append("50일선 위")
    elif s50 >= s200 and last >= s200:
        parts.append(85); why.append("상승 추세 속 50일선 아래 눌림")
    else:
        parts.append(25); why.append("50일선 아래 하락 흐름")
    parts.append(55 if rsi < 30 else 80 if rsi < 45 else 70 if rsi < 60 else 45 if rsi < 70 else 20)
    why.append(f"RSI {rsi:.0f}" + (" 과매도" if rsi < 30 else " 과열" if rsi >= 70 else ""))
    if a.get("upside") is not None and (a.get("n") or 0) >= 3:
        u = max(-20, min(50, a["upside"]))
        parts.append(round((u + 20) / 70 * 100)); why.append(f"애널리스트 목표가까지 {a['upside']:+.0f}%")
    sc = sum(parts) / len(parts)
    ne = d.get("nextEarnings")
    if ne:
        try:
            days = (pd.Timestamp(ne).tz_localize(None) if pd.Timestamp(ne).tzinfo is None else pd.Timestamp(ne).tz_convert(None)) - pd.Timestamp.now()
            if 0 <= days.days <= 7:
                sc -= 15; why.append(f"실적 발표 {days.days}일 남음(변동 위험)")
        except Exception:
            pass
    if (p.get("vol20") or 0) > 80:
        sc -= 10; why.append(f"변동성 연 {p['vol20']:.0f}%로 큼")
    return max(0, min(100, round(sc))), why


CYCLICAL = ("marine shipping", "oil & gas", "steel", "copper", "aluminum", "coal", "gold", "silver",
             "other industrial metals", "agricultural inputs", "chemicals", "semiconductor memory",
             "oil and gas", "trucking", "airlines")


def stability_score(d) -> tuple[int | None, list[str]]:
    """Size and steadiness, absolute: market cap (log scale), 20-day volatility, debt. Small companies
    make extreme growth and valuation numbers easily, so they need this counterweight."""
    sc_, why = [], []
    mc = (d.get("scale") or {}).get("mcap")
    if mc:
        import math
        sc_.append(max(0, min(100, 30 + 25 * math.log10(mc / 1e9))))
        why.append(f"시총 ${mc/1e9:,.1f}B")
    v = (d.get("price") or {}).get("vol20")
    if v:
        sc_.append(max(0, min(100, 110 - v)))
        why.append(f"변동성 연 {v:.0f}%")
    de = (d.get("scale") or {}).get("debtToEq")
    if de is not None:
        sc_.append(85 if de < 50 else 65 if de < 150 else 35)
        why.append(f"부채비율 {de:.0f}%")
    return (round(sum(sc_) / len(sc_)) if sc_ else None), why


# industries enjoying unusually good conditions right now, with the reason (reviewed by hand)
CYCLE_WATCH = {
    "property & casualty": "2025~2026년 허리케인 피해가 적고 보험료가 크게 올라 손해율이 이례적으로 낮은 시기",
    "insurance - property": "2025~2026년 허리케인 피해가 적고 보험료가 크게 올라 손해율이 이례적으로 낮은 시기",
    "reinsurance": "대형 재해가 적었던 시기라 재보험 이익이 이례적으로 높음",
}


def cycle_level(d) -> tuple[int, str]:
    """0: none. 1: good industry conditions (mild haircut). 2: likely cycle top, an extreme boom like a
    memory-chip or tanker-rate spike (strong haircut and one star off)."""
    ind = (d.get("industry") or "").lower()
    rg = (d.get("scale") or {}).get("revGrowth")
    cyc = any(k in ind for k in CYCLICAL)
    if rg is not None and ((cyc and rg > 0.6) or (("semiconductor" in ind or "computer hardware" in ind) and rg > 1.5)):
        return 2, f"경기순환 업종에서 매출이 1년에 {rg*100:.0f}% 늘어 업황 정점 가능성이 큼"
    for k, why in CYCLE_WATCH.items():
        if k in ind:
            return 1, why
    if cyc and rg is not None and rg > 0.25:
        return 1, f"경기순환 업종 호황기(매출 +{rg*100:.0f}%)"
    # metal miners earn record margins when the metal price is high, even on modest revenue growth
    mg = (d.get("quality") or {}).get("margin")
    if any(k in ind for k in ("gold", "silver", "precious metals", "copper")) and mg is not None and mg > 0.25:
        return 1, f"금속 가격 강세로 순이익률이 {mg*100:.0f}%까지 올라간 시기(가격이 꺾이면 이익이 빠르게 줄어듦)"
    if "semiconductor" in ind and rg is not None and rg > 0.6:
        return 1, f"반도체 호황기(매출 +{rg*100:.0f}%)"
    if "computer hardware" in ind and rg is not None and rg > 0.4:
        return 1, f"저장장치·하드웨어 호황기(매출 +{rg*100:.0f}%)"
    return 0, ""


def score_all(dossiers: dict):
    """Sector-relative 0-100 scores; with fewer than 5 peers, rank against the whole universe."""
    by_sector = {}
    for t, d in dossiers.items():
        by_sector.setdefault(d.get("sector") or "?", []).append(t)

    def peers(t):
        g = by_sector.get(dossiers[t].get("sector") or "?", [])
        return g if len(g) >= 5 else list(dossiers)

    metrics = {  # noqa
        "growth": [("revYoYLast", True), ("revCAGR", True), ("epsCAGR", True)],
        "value": [("fwdPer", False), ("fcfYield", True), ("peg2", False), ("pbrInv", False)],  # P/B only for lenders
        "quality": [("margin", True), ("roe", True), ("debtToEq", False)],
        "earnings": [("avgSurprise", True), ("beatRate", True), ("epsRev90", True)],
        "momentum": [("ret126", True), ("ret63", True), ("off_high252", True)],
    }

    def val(d, k):
        if is_lender(d) and k in ("fcfYield", "debtToEq"):
            return None  # loans and deposits run through cash flow and liabilities: not a measure here
        if k == "pbrInv":
            v = d["valuation"].get("pbr")
            return v if (v is not None and v > 0 and is_lender(d)) else None
        if k in ("fwdPer", "peg2", "fcfYield"):
            v = d["valuation"].get(k)
            if k in ("fwdPer", "peg2") and v is not None and v <= 0:
                return None  # losses: no valuation score from P/E
            return v
        if k in ("margin", "roe", "debtToEq"):
            return d["quality"].get(k)
        if k == "beatRate":
            return d["beats"] / d["reports"] if d.get("reports") else None
        if k in ("ret126", "ret63", "off_high252"):
            return (d.get("price") or {}).get(k)
        fg = d.get("fundGrowth") or {}
        if d.get(k) is None and k in ("revYoYLast", "epsCAGR", "avgSurprise"):
            return fg.get({"revYoYLast": "rev", "epsCAGR": "eps", "avgSurprise": "surprise"}[k])
        return d.get(k)

    lenders = [x for x, dx in dossiers.items() if is_lender(dx)]
    rank_cache = {}

    def ranked(g_key, g, k, hb):
        key = (g_key, k)
        if key not in rank_cache:
            rank_cache[key] = _rank({x: val(dossiers[x], k) for x in g}, k, hb)
        return rank_cache[key]

    for t, d in dossiers.items():
        g = peers(t)
        lend = is_lender(d)
        sc = {}
        for name, ms in metrics.items():
            parts = []
            applicable = [(k, hb) for k, hb in ms
                          if not (lend and k in ("fcfYield", "debtToEq")) and not (not lend and k == "pbrInv")]
            for k, hb in applicable:
                # P/B is compared among lenders only; everything else within the sector
                r = ranked("lenders", lenders, k, hb) if k == "pbrInv" else ranked(d.get("sector") if len(by_sector.get(d.get("sector") or "?", [])) >= 5 else "*", g, k, hb)
                if t in r:
                    parts.append(r[t])
            # each part averages its measures; with fewer than it could have, pull it toward 50 so one
            # noisy number (a one-off revenue jump, a single big surprise) cannot make a 100 on its own
            sc[name] = round(50 + (st.mean(parts) - 50) * len(parts) / len(applicable)) if parts else None
        sc["entry"], d["entryWhy"] = entry_score(d)
        sc["stability"], d["stabilityWhy"] = stability_score(d)
        d["cycle"], d["cycleWhy"] = cycle_level(d)
        d["cyclicalPeak"] = d["cycle"] == 2
        # good times inflate growth, cheapness and profitability: trust them less
        cut = {1: {"growth": .6, "value": .6, "quality": .6}, 2: {"growth": .5, "value": .5, "quality": .75}}.get(d["cycle"], {})
        for k, f_ in cut.items():
            if sc.get(k) is not None:
                sc[k] = round(50 + (sc[k] - 50) * f_)
        # smaller companies swing to extreme growth / valuation / surprise numbers more easily:
        # trust those parts less ($1B: 75%, $10B: 87.5%, $100B+: 100% of their distance from 50;
        # was 60/80/100 until 2026-12-03, which buried small caps: their average total sat at 39)
        mc = (d.get("scale") or {}).get("mcap")
        if mc:
            import math
            k_ = max(0.75, min(1.0, 0.75 + 0.125 * math.log10(max(mc, 1e9) / 1e9)))
            d["sizeTrust"] = round(k_, 2)
            for k in ("growth", "value", "earnings"):
                if sc.get(k) is not None:
                    sc[k] = round(50 + (sc[k] - 50) * k_)
        d["scores"] = sc
        d["peers"] = len(g)
    combine_scores(dossiers)
    assign_stars(dossiers)


# 총점 = the company score. Weights chosen 2026-12-03 after checking what really drove the old equal-weight
# total: momentum (widest spread, IC ~0.01 over 6 years) decided ~32% of it and value only ~3%.
# Each part is standardised across the universe first. Quality, stability and momentum overlap
# (corr 0.4-0.5), so their nominal weights are set lower to land the actual shares of the total at
# growth 15 / value 25 / quality 20 / earnings 15 / stability 15 / momentum 10 (2026-12-03, after a 5-year
# Finnhub backtest: value was the only part with a positive edge, growth had none).
# Buy timing (entry) is not in the total; it joins only in the star rating, at 25%.
LENDER_INDUSTRIES = {"Banks - Regional", "Banks - Diversified", "Credit Services", "Mortgage Finance",
                     "Capital Markets", "Financial Conglomerates", "Insurance - Life", "Insurance - Property & Casualty",
                     "Insurance - Diversified", "Insurance - Specialty", "Insurance - Reinsurance", "Insurance Brokers",
                     "Asset Management", "REIT - Mortgage", "Regional Banks", "Diversified Banks", "Consumer Finance"}
LENDER_EXTRA = {"MELI", "SOFI", "AFRM", "UPST", "PYPL", "SQ", "XYZ", "LC", "NU", "SE"}  # big loan books inside non-bank labels


def is_lender(d: dict) -> bool:
    """Banks, insurers, lenders: FCF and debt/equity mean little for them, so they are scored on
    P/E, P/B, ROE and margin instead (credit-quality data such as NPLs is not in the feed yet)."""
    return d.get("industry") in LENDER_INDUSTRIES or d.get("t") in LENDER_EXTRA


TOTAL_W = {"growth": .196, "value": .265, "quality": .144, "earnings": .141, "stability": .133, "momentum": .121}
RATING_W = (.75, .25)  # total, entry


def _z(dossiers, key):
    vals = [(d.get("scores") or {}).get(key) for d in dossiers.values()]
    vals = [v for v in vals if v is not None]
    if len(vals) < 20:
        return 50.0, 1.0
    return st.mean(vals), (st.pstdev(vals) or 1.0)


def combine_scores(dossiers: dict):
    zs = {k: _z(dossiers, k) for k in list(TOTAL_W) + ["entry"]}
    raw = {}
    for t, d in dossiers.items():
        sc = d["scores"]
        have = {k: (sc[k] - zs[k][0]) / zs[k][1] for k in TOTAL_W if sc.get(k) is not None}
        # at least 5 of the 6 parts, so one strong part cannot carry a half-empty score
        if len(have) >= 5:
            w = sum(TOTAL_W[k] for k in have)
            raw[t] = sum(TOTAL_W[k] * v for k, v in have.items()) / w
    if len(raw) >= 20:
        m, s_ = st.mean(raw.values()), (st.pstdev(raw.values()) or 1.0)
    else:
        m, s_ = 0.0, 1.0
    for t, d in dossiers.items():
        sc = d["scores"]
        zt = (raw[t] - m) / s_ if t in raw else None
        sc["total"] = None if zt is None else max(0, min(100, round(50 + 15 * zt)))  # mean 50, sd 15
        if sc["total"] is not None and d.get("cycle") == 2 and sc["total"] > 70:
            # likely cycle top: peak earnings make every ratio look great, so cap the company score
            zt = (70 - 50) / 15
            sc["total"] = 70
        d.pop("rating", None)
        if zt is not None and sc.get("entry") is not None:
            ze = (sc["entry"] - zs["entry"][0]) / zs["entry"][1]
            d["rating"] = round(RATING_W[0] * zt + RATING_W[1] * ze, 3)


STAR_CUTS = ((0.03, 5), (0.10, 4), (0.30, 3), (0.60, 2))  # top 3% ★5, next 7% ★4, next 20% ★3, next 30% ★2, rest ★1
STAR_MIN_TOTAL = {5: 62, 4: 56}  # total is mean 50 / sd 15: ★5 needs about the top 20%, ★4 the top 35%  # timing alone cannot lift a so-so company to ★4+


def assign_stars(dossiers: dict):
    """Stars by rank across the whole universe, so all five tiers are used every day."""
    rated = sorted((d for d in dossiers.values() if d.get("rating") is not None), key=lambda d: -d["rating"])
    n = len(rated)
    for i, d in enumerate(rated):
        pct = (i + 1) / n
        stars = next((s for cut, s in STAR_CUTS if pct <= cut), 1)
        while stars in STAR_MIN_TOTAL and d["scores"]["total"] < STAR_MIN_TOTAL[stars]:
            stars -= 1
        d["stars"] = max(1, stars - (1 if d.get("cyclicalPeak") else 0))
        d["ratingPct"] = round(pct * 100, 1)


def summary_ko(d) -> dict:
    """Plain-Korean factual summary, strengths and risks, all with numbers."""
    t = d["t"]
    v, qn, p, a = d["valuation"], d["quality"], d.get("price") or {}, d["analyst"]
    lines, plus, minus = [], [], []
    if d.get("revYoYTrend"):
        tr = " → ".join(f"{x:+.0f}%" for x in d["revYoYTrend"])
        lines.append(f"최근 분기 매출 전년비 {tr}" + (" (가속)" if (d.get("revAccel") or 0) > 3 else " (둔화)" if (d.get("revAccel") or 0) < -3 else ""))
    fg = d.get("fundGrowth") or {}
    if not d.get("revYoYTrend") and (fg.get("rev") is not None or fg.get("eps") is not None):
        lines.append("최근 매출 성장 " + ("?" if fg.get("rev") is None else f"{fg['rev']:+.0f}%")
                     + ", EPS 성장 " + ("?" if fg.get("eps") is None else f"{fg['eps']:+.0f}%") + " (전년비)")
    if not d.get("reports") and fg.get("surprise") is not None:
        lines.append(f"직전 실적 EPS 서프라이즈 {fg['surprise']:+.1f}%")
    if d.get("revCAGR") is not None:
        lines.append(f"연간 매출 연평균 {d['revCAGR']:+.1f}% ({d['annual'][0]['year']}→{d['annual'][-1]['year']})")
    if d.get("netMarginTrend"):
        lines.append("순이익률 최근 분기 " + " → ".join(f"{x:.0f}%" for x in d["netMarginTrend"]))
    if d.get("reports"):
        lines.append(f"실적 {d['reports']}회 중 {d['beats']}회 EPS 예상 상회, 평균 서프라이즈 {d['avgSurprise']:+.1f}%")
    if d.get("epsRev90") is not None:
        lines.append(f"올해 EPS 컨센서스 90일간 {d['epsRev90']:+.1f}% 수정")
    pe = v.get("fwdPer")
    if pe is not None:
        lines.append("선행 기준 적자" if pe <= 0 else f"선행 PER {pe:.1f}" + (f", FCF 수익률 {v['fcfYield']:.1f}%" if v.get("fcfYield") is not None else ""))
    if a.get("target") and a.get("upside") is not None:
        lines.append(f"애널리스트 {a.get('n') or '?'}명 평균 목표가 ${a['target']:.2f} (현재가 대비 {a['upside']:+.0f}%), 의견 {a.get('rating')}")
    if d.get("ups") or d.get("downs"):
        lines.append(f"최근 90일 투자의견 상향 {d['ups']}건 / 하향 {d['downs']}건")
    if d.get("nextEarnings"):
        lines.append(f"다음 실적 발표 {d['nextEarnings'][:10]}" + (f", EPS 예상 {d['nextEpsEst']}" if d.get("nextEpsEst") is not None else ""))
    if p:
        lines.append(f"주가: {p.get('trend')}, 52주 고점 대비 {p.get('off_high252', 0):.0f}%, RSI {p.get('rsi14', 0):.0f}")
    for fl in d.get("dataFlags") or []:
        lines.append("데이터 점검: " + fl)
    if (d.get("scores") or {}).get("stability") is not None:
        lines.append(f"규모·안정성 {d['scores']['stability']}점: " + ", ".join(d.get("stabilityWhy") or []))
    if d.get("sizeTrust") is not None and d["sizeTrust"] < 0.95:
        lines.append(f"중소형주 보정: 성장·밸류·실적 점수를 {round((1-d['sizeTrust'])*100)}% 덜 반영(작은 회사일수록 숫자가 극단적으로 나오기 쉬움)")
    if d.get("cycle") == 2:
        lines.append(f"업황 정점 의심: {d['cycleWhy']} → 성장·밸류 점수 절반, 퀄리티 25% 덜 반영, 추천도 별 1개 감점")
    elif d.get("cycle") == 1:
        lines.append(f"업황 호황 감안: {d['cycleWhy']} → 성장·밸류·퀄리티 점수를 40% 덜 반영")
    if (d.get("scores") or {}).get("entry") is not None:
        lines.append(f"지금 매수 타이밍 {d['scores']['entry']}점: " + ", ".join(d.get("entryWhy") or []))
    # strengths / risks
    if (d.get("revYoYLast") or 0) > 20: plus.append(f"매출 성장 전년비 {d['revYoYLast']:+.0f}%")
    if (d.get("revAccel") or 0) > 3: plus.append("성장 가속")
    if d.get("reports") and d["beats"] / d["reports"] >= 0.75: plus.append(f"실적 신뢰도: {d['reports']}회 중 {d['beats']}회 상회")
    if (d.get("epsRev90") or 0) > 3: plus.append(f"EPS 전망 상향 {d['epsRev90']:+.1f}%")
    if (qn.get("margin") or 0) > 0.2: plus.append(f"순이익률 {qn['margin']*100:.0f}%")
    if v.get("fcfYield") and v["fcfYield"] > 5: plus.append(f"FCF 수익률 {v['fcfYield']:.1f}%")
    if pe is not None and pe <= 0: minus.append("적자 (선행 EPS 음수)")
    elif pe and pe > 40: minus.append(f"고평가 부담: 선행 PER {pe:.0f}")
    if (d.get("revAccel") or 0) < -5: minus.append("매출 성장 둔화")
    if (d.get("epsRev90") or 0) < -3: minus.append(f"EPS 전망 하향 {d['epsRev90']:+.1f}%")
    if (qn.get("debtToEq") or 0) > 200: minus.append(f"부채비율 {qn['debtToEq']:.0f}%")
    if d.get("downs", 0) > d.get("ups", 0): minus.append("투자의견 하향 우세")
    if (p.get("off_high252") or 0) < -40: minus.append(f"고점 대비 {p['off_high252']:.0f}% 하락 중")
    if d.get("nextEarnings"):
        minus.append(f"실적 발표 이벤트 {d['nextEarnings'][:10]}")
    sh, ins = d.get("short") or {}, d.get("insider") or {}
    if sh:
        lines.append(f"공매도 잔고: 유통주식의 {sh['pctFloat']:.1f}%" + (f", 다 갚는 데 거래일 {sh['days']:.1f}일" if sh.get("days") else "")
                     + (f", 직전 대비 {sh['chgPct']:+.0f}%" if sh.get("chgPct") is not None else "") + (f" ({sh['date']} 기준)" if sh.get("date") else ""))
        if sh["pctFloat"] >= 15:
            minus.append(f"공매도 많음: 유통주식의 {sh['pctFloat']:.0f}%")
    if ins:
        bits = []
        if ins.get("buyN"):
            bits.append(f"장내 매수 {ins['buyers']}명 ${ins['buyUsd']/1e6:.2f}M")
        if ins.get("sellUsd"):
            bits.append(f"장내 매도 {ins['sellers']}명 ${ins['sellUsd']/1e6:.1f}M" + (f"(사전계획 아닌 매도 ${ins['sellUsdNoPlan']/1e6:.1f}M)" if ins.get("sellUsdNoPlan") != ins.get("sellUsd") else ""))
        if bits:
            lines.append("최근 90일 내부자: " + ", ".join(bits))
        if ins.get("cluster"):
            plus.append(f"내부자 여러 명이 30일 안에 장내 매수 (최근 {ins.get('lastBuy')})")
        elif (ins.get("buyUsd") or 0) >= 1e6:
            plus.append(f"내부자 장내 매수 ${ins['buyUsd']/1e6:.1f}M")
    return {"lines": lines, "strengths": plus, "risks": minus}


def flows(f: dict, ins: dict | None) -> dict:
    """Short interest (exchange-reported twice a month, via Yahoo) and insider open-market trades
    (SEC Form 4). Shown as facts and flags only: not part of the total until backtested."""
    o = {}
    if f.get("shortPctFloat") is not None:
        sp = f["shortPctFloat"] * 100
        o["short"] = {"pctFloat": round(sp, 1), "days": f.get("shortDays"), "date": f.get("shortDate"),
                      "chgPct": round((f["shortShares"] / f["shortSharesPrev"] - 1) * 100, 1)
                      if f.get("shortShares") and f.get("shortSharesPrev") else None}
    if ins:
        o["insider"] = {**(ins.get("sum90") or {}), "recent": (ins.get("rows") or [])[:6]}
    return o


def build(fund: dict, res: dict, hist: pd.DataFrame, vols: pd.DataFrame | None = None, insider: dict | None = None) -> dict:
    from .fundclean import clean_all
    fund = clean_all(fund)
    out = {}
    for t, f in fund.items():
        if "error" in f:
            continue
        c = hist[t] if t in hist.columns else None
        v = vols[t] if vols is not None and t in vols.columns else None
        out[t] = dossier(t, f, res.get(t) or {}, c, v)
        out[t].update(flows(f, (insider or {}).get(t)))
    score_all(out)
    for d in out.values():
        d["summary"] = summary_ko(d)
        d["why3"] = why3(d)
    return out


def _f(x, nd=0):
    return f"{x:,.{nd}f}"


def _part_words(d, k, strong):
    """Plain phrase for a score part. strong=True -> (middle form, last form); False -> sentence."""
    v, q, p = d.get("valuation") or {}, d.get("quality") or {}, d.get("price") or {}
    mc = (d.get("mcap") or 0) / 1e9
    def two(stem_mid, stem_last, num=""):
        n = f"({num})" if num else ""
        return (f"{stem_mid}{n}", f"{stem_last}{n}")
    if k == "growth":
        r = d.get("revYoYLast")
        if strong: return two("매출이 빠르게 늘고", "매출이 빠르게 늘어서", f"+{r:.0f}%" if r is not None else "")
        return f"매출 성장이 더뎌" + (f"({r:+.0f}%)" if r is not None else "")
    if k == "value":
        if is_lender(d) and v.get("pbr"):
            return two("장부가 대비 싸고", "장부가 대비 싸서", f"PBR {v['pbr']:.1f}") if strong else f"장부가 대비 비싸(PBR {v['pbr']:.1f})"
        pe = v.get("fwdPer")
        if strong: return two("이익에 비해 싸고", "이익에 비해 싸서", f"선행 PER {pe:.0f}" if pe and pe > 0 else "")
        return f"이익에 비해 비싸(선행 PER {pe:.0f})" if pe and pe > 0 else "아직 이익이 없어 가격이 부담돼"
    if k == "quality":
        m, roe = q.get("margin"), q.get("roe")
        bits = ", ".join(x for x in ([f"순이익률 {m*100:.0f}%"] if m is not None else []) + ([f"ROE {roe*100:.0f}%"] if roe is not None else []))
        return two("돈을 잘 남기고", "돈을 잘 남겨서", bits) if strong else f"수익성이 낮아{f'({bits})' if bits else ''}"
    if k == "earnings":
        b, n = d.get("beats"), d.get("reports")
        if strong: return two("실적이 예상을 자주 넘고", "실적이 예상을 자주 넘어서", f"{b}/{n}회" if n else "")
        return f"실적이 예상에 못 미친 적이 많아" + (f"({b}/{n}회)" if n else "")
    if k == "stability":
        return two("규모가 크고 안정적이고", "규모가 크고 안정적이라서", f"시총 ${mc:,.0f}B") if strong else f"작거나 주가 변동이 커(시총 ${mc:,.1f}B)"
    if k == "momentum":
        r, o = p.get("ret126"), p.get("off_high252")
        if strong: return two("주가 흐름이 강하고", "주가 흐름이 강해서", f"6개월 {r:+.0f}%" if r is not None else "")
        return f"주가가 하락 흐름이야" + (f"(고점 대비 {o:.0f}%)" if o is not None else "")
    return ("", "") if strong else ""


def why3(d) -> list[str]:
    """Three short lines in plain words: where the company stands, what lifts its total, what holds it back."""
    sc = d.get("scores") or {}
    tot = sc.get("total")
    if tot is None:
        return []
    parts = [k for k in TOTAL_W if sc.get(k) is not None]
    ranked = sorted(parts, key=lambda k: -(sc[k] - 50) * TOTAL_W[k])
    top = [k for k in ranked if sc[k] >= 60][:2]
    weak = [k for k in sorted(parts, key=lambda k: sc[k]) if sc[k] <= 45][:1]
    pct = d.get("ratingPct")
    l1 = f"총점 {tot}점" + (f", 별점 순위로 전체 상위 {max(1, round(pct))}%" if pct is not None else "") + "."
    if top:
        ws = [_part_words(d, k, True) for k in top]
        body = ", ".join([w[0] for w in ws[:-1]] + [ws[-1][1]])
        l2 = ("높은 이유: " if tot >= 60 else "받쳐주는 것: ") + body + " 점수를 받아."
    else:
        l2 = "특별히 강한 항목 없이 고르게 평범해."
    l3 = "약한 점: " + (_part_words(d, weak[0], False) + "." if weak else "크게 빠지는 항목은 없어.")
    if d.get("cycle"):
        l3 += " 업황이 좋은 시기라 점수를 일부 깎았어."
    return [l1, l2, l3]


def slim(d):
    """What the page and the trade cards use; keeps the published file small enough for a phone."""
    d = {k: v for k, v in d.items() if k not in ("annual", "growthEst", "epsTrend", "ups", "downs", "entryWhy", "fundGrowth", "stabilityWhy", "scale")}
    d["quarters"] = [{k: x.get(k) for k in ("q", "revenue", "revYoY", "opMargin", "netMargin")} for x in (d.get("quarters") or [])[-5:]]
    d["epsHistory"] = (d.get("epsHistory") or [])[:6]
    d["ratingChanges"] = [{k: r.get(k) for k in ("date", "firm", "from", "to", "target")} for r in (d.get("ratingChanges") or [])[:3]]
    return d
