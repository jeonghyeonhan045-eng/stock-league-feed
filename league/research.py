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
    s_ = [x["surprisePct"] for x in eh if x.get("surprisePct") is not None]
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


def score_all(dossiers: dict):
    """Sector-relative 0-100 scores; with fewer than 5 peers, rank against the whole universe."""
    by_sector = {}
    for t, d in dossiers.items():
        by_sector.setdefault(d.get("sector") or "?", []).append(t)

    def peers(t):
        g = by_sector.get(dossiers[t].get("sector") or "?", [])
        return g if len(g) >= 5 else list(dossiers)

    metrics = {
        "growth": [("revYoYLast", True), ("revCAGR", True), ("epsCAGR", True)],
        "value": [("fwdPer", False), ("fcfYield", True), ("peg2", False)],
        "quality": [("margin", True), ("roe", True), ("debtToEq", False)],
        "earnings": [("avgSurprise", True), ("beatRate", True), ("epsRev90", True)],
        "momentum": [("ret126", True), ("ret63", True), ("off_high252", True)],
    }

    def val(d, k):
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

    for t, d in dossiers.items():
        g = peers(t)
        sc = {}
        for name, ms in metrics.items():
            parts = []
            for k, hb in ms:
                r = _rank({x: val(dossiers[x], k) for x in g}, k, hb)
                if t in r:
                    parts.append(r[t])
            # each part averages up to 3 measures; with fewer, pull it toward 50 so one noisy number
            # (a one-off revenue jump, a single big surprise) cannot make a 100 on its own
            sc[name] = round(50 + (st.mean(parts) - 50) * len(parts) / len(ms)) if parts else None
        sc["entry"], d["entryWhy"] = entry_score(d)
        have = [v for v in sc.values() if v is not None]
        # a total needs at least 4 of the 5 parts, so one strong part cannot carry a half-empty score
        sc["total"] = round(st.mean(have)) if len(have) >= 5 else None
        d["scores"] = sc
        d["peers"] = len(g)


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
    return {"lines": lines, "strengths": plus, "risks": minus}


def build(fund: dict, res: dict, hist: pd.DataFrame, vols: pd.DataFrame | None = None) -> dict:
    out = {}
    for t, f in fund.items():
        if "error" in f:
            continue
        c = hist[t] if t in hist.columns else None
        v = vols[t] if vols is not None and t in vols.columns else None
        out[t] = dossier(t, f, res.get(t) or {}, c, v)
    score_all(out)
    for d in out.values():
        d["summary"] = summary_ko(d)
    return out
