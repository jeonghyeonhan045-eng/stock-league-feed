"""One league step: price the book, credit dividends, apply stops, let each investor decide, attach the
evidence (company analysis, chart, fundamentals, news), check the result and write the state.

Runs in two places:
  * GitHub Actions, every 5 minutes inside the live feed loop, for the rule-based investors (--pids public).
    That state (data branch, league.json) never holds the user's account or the clones of it.
  * Claude's hourly run, for the private investors (--pids private: me, the clones, and the
    discretionary investors whose orders Claude writes into a discretion file).

python -m league.live_run --state S.json --feed DIR --research R.json --companies C.json --pids public|private
       [--discretion D.json] [--ref-state public.json] [--commit] [--note TEXT]
"""
import argparse
import json, sys, os
from datetime import datetime, timezone, timedelta
import pandas as pd
ap = argparse.ArgumentParser()
for a_ in ("--state", "--feed", "--research", "--companies", "--pids"):
    ap.add_argument(a_, required=True)
ap.add_argument("--discretion"); ap.add_argument("--ref-state"); ap.add_argument("--note", default="")
ap.add_argument("--commit", action="store_true")
A = ap.parse_args()
D = A.feed
os.environ.setdefault("LEAGUE_UNIVERSE", os.path.join(D, "universe.json"))
from league.broker import Portfolio
from league.strategies import Ctx, DECIDE, stop_level, fu
from league.indicators import snapshot, fear_greed_label
from league.explain import evidence
from league import adapt
from league.universe import ROSTER, SECTORS, STYLE

PRIVATE = ["me", "clone_hold", "clone_swing", "clone_reset", "claude", "pure_a", "pure_b", "claude_pick"]
PIDS = [p_ for p_ in ROSTER if (p_ in PRIVATE) == (A.pids == "private")]
KST = timezone(timedelta(hours=9))
now = datetime.now(timezone.utc); ts = now.isoformat(timespec="seconds"); kst = now.astimezone(KST)
import zoneinfo
stamp = kst.strftime("%Y%m%d%H%M"); today = now.astimezone(zoneinfo.ZoneInfo("America/New_York")).strftime("%Y-%m-%d")  # US trading date
state = json.load(open(A.state))
REF = json.load(open(A.ref_state)) if A.ref_state and os.path.exists(A.ref_state) else {"portfolios": {}}
q = json.load(open(f"{D}/quotes.json"))["quotes"]
macro = json.load(open(f"{D}/macro.json"))
bars = json.load(open(f"{D}/bars5m.json")).get("bars", {})
from league.fundclean import clean_all
fund = clean_all(json.load(open(f"{D}/fundamentals.json"))["fundamentals"])
FRED = json.load(open(f"{D}/fred.json"))["fred"] if os.path.exists(f"{D}/fred.json") else {}
# Finnhub's calendar is the better source for the next report date when it has the name
if os.path.exists(f"{D}/earnings_calendar.json"):
    for _t, _e in json.load(open(f"{D}/earnings_calendar.json"))["earnings"].items():
        if _e.get("date") and _t in fund:
            fund[_t] = {**fund[_t], "nextEarnings": _e["date"], "earningsHour": _e.get("hour")}
news = json.load(open(f"{D}/news.json"))["news"]
hist = pd.read_csv(f"{D}/history.csv", index_col=0)
vols = pd.read_csv(f"{D}/volume.csv", index_col=0)
dos = json.load(open(A.research))["dossiers"]
fx = macro["usdkrw"]; fg = macro["fear_greed"]["now"]; vix = macro.get("vix")
# The session comes from the clock (US Eastern), not from the quotes: a quote counts as live only if it
# was printed in this same session today and in the last 45 minutes. (Alpaca's free IEX feed keeps
# yesterday's last trade overnight; it must never pass for a live price.)
from zoneinfo import ZoneInfo
_et = datetime.now(ZoneInfo("America/New_York"))
_m = _et.hour * 60 + _et.minute
session = ("closed" if _et.weekday() >= 5 else "pre" if 240 <= _m < 570 else "regular" if 570 <= _m < 960
           else "post" if 960 <= _m < 1200 else "closed")
if session == "closed":
    print("CLOSED"); sys.exit(0)
_now = datetime.now(timezone.utc)
def _fresh(v):
    try:
        t_ = datetime.fromisoformat(v["time"])
    except Exception:
        return False
    return v.get("session") == session and (_now - t_).total_seconds() < 45 * 60
q = {t: v for t, v in q.items() if _fresh(v)}
print("session", session, "fresh quotes", len(q))
if len(q) < 20:
    print("NO FRESH QUOTES"); sys.exit(0)

px, live = {}, set()
for t in hist.columns:
    if t.startswith("^") or "=" in t:
        continue
    if t in q and q[t].get("session") == session:
        px[t] = q[t]["px"]; live.add(t)
    else:
        c = hist[t].dropna()
        if len(c): px[t] = float(c.iloc[-1])
# held names must always be valued at a live price, even if the daily history lacks them
for _pid, _d in state["portfolios"].items():
    for _h in _d.get("holdings") or []:
        _t = _h["t"]
        if _t not in px and _t in q and q[_t].get("session") == session:
            px[_t] = q[_t]["px"]; live.add(_t)
missing_held = sorted({h["t"] for d_ in state["portfolios"].values() for h in d_.get("holdings") or []} - set(px))
if missing_held: print("WARNING held without price:", missing_held)
tech = {}
for t in px:
    if t not in hist.columns:
        continue
    c = hist[t].dropna()
    if len(c) >= 20:
        c = pd.concat([c[c.index < today], pd.Series([px[t]], index=[today])])
        tech[t] = snapshot(c, vols[t].dropna() if t in vols.columns else None)
days = sorted({s["ts"][:10] for s in state["snapshots"]} | {today})
ctx = Ctx(today, len(days) - 1, px, tech, fg, fx, vix=vix, session=session, news=news, fund=fund, live=live)
ctx.ext_used = {t_["pid"] for t_ in state["trades"] if t_.get("side") in ("BUY", "SELL")
                and (now - datetime.fromisoformat(t_["ts"])).total_seconds() < 3600}
ctx.research = {t: {"stars": d.get("stars"), "total": (d.get("scores") or {}).get("total"),
                    "entry": (d.get("scores") or {}).get("entry"), "cycle": d.get("cycle"), "rating": d.get("rating")} for t, d in dos.items()}

NEW_PF = {"claude_pick": {"name": "Claude 종목형", "style": "기업 분석으로 고른 6~8종목", "group": "pure", "color": "#6b4fd6", "order": 0.5,
                          "thesis": "Claude가 리서치 별점 상위 종목 중에서 최근 실적, 위험, 가격을 직접 조사해 6~8종목을 고르고 업종이 겹치지 않게 나눠 담아. 규칙 대신 매번 판단과 근거를 남기고, 실적이 꺾이거나 산 이유가 깨지면 판다. 규칙대로 사는 별점형과 비교하려고 2026-12-03에 합류했고, 수익률은 이 날부터 넣은 원금 기준이야."},
          "stars": {"name": "별점형", "style": "리서치 추천도 ★4개 이상 모으기", "group": "style", "color": "#e6a700", "order": 6.6,
                    "thesis": "섹터와 상관없이 종목 리서치의 추천도(총점 60% + 지금 매수 타이밍 40%, 업황 감점 반영)가 ★4개 이상인 회사를 10개 안팎, 종목당 약 10%로 모아. 별이 2개 이하로 떨어지거나 평단 대비 손절선(변동성 반영 약 -12%)을 깨면 팔아. 실적 발표 2일 전에는 새로 사지 않아. 2026-12-02에 합류해서 수익률은 이 날부터 넣은 원금 기준이야."},
          "dividend": {"name": "배당형", "style": "배당 성장주 모으기", "group": "style", "color": "#b8860b", "order": 6.5,
                       "thesis": "배당을 3년 이상 꾸준히 늘려온 회사(배당수익률 2~9%, 배당성향 85% 미만)를 12개 안팎으로 모아. 받은 배당은 현금으로 쌓았다가 다시 사. 배당을 깎거나 평단 대비 크게 떨어지면 팔아. 2026-12-02에 합류해서 수익률은 이 날부터 넣은 원금 기준이야."}}
for pid, info in NEW_PF.items():
    if pid in PIDS and pid not in state["portfolios"]:
        state["portfolios"][pid] = {**info, "seedKrw": 10_000_000, "cashUsd": round(10_000_000 / fx, 4), "holdings": [],
                                    "startedAt": ts}
ports = {pid: Portfolio.from_doc(pid, state["portfolios"][pid]) for pid in PIDS}
for pid, p in ports.items():
    p.seed_krw = float(state["portfolios"][pid].get("seedKrw") or p.seed_krw)
    p.drift = dict(state["portfolios"][pid].get("drift") or {})
    p.mark(px)

# Monthly deposit on/after the 25th (KST), once a month, for everyone but 'me' (the clones get it too)
if kst.day >= int(state["config"].get("depositDay") or 25):
    for pid, p in ports.items():
        if pid != "me" and p.deposit(float(state["config"].get("monthlyKrw") or 1_300_000), fx, kst.strftime("%Y-%m-%d")):
            print("deposit", pid)
            p.mark(px)

# Dividends: shares held before the ex-date get the cash, after 15% US withholding. Not for 'me'
# (the real account changes only when the user reports it).
div_recs = []
DIVS = json.load(open(f"{D}/dividends.json"))["dividends"] if os.path.exists(f"{D}/dividends.json") else {}
done = state["config"].setdefault("divDone", {})
start = state["config"]["startDate"][:10]
for pid, p in ports.items():
    if pid == "me":
        continue
    for t in list(p.holdings):
        for exd, amt in DIVS.get(t, []):
            if exd < start or exd > today or exd <= done.get(pid, {}).get(t, ""):
                continue
            usd = p.dividend(t, amt, exd, fx=fx)
            done.setdefault(pid, {})[t] = exd
            if usd:
                div_recs.append({"id": f"{stamp}-{pid}-{t}-div", "pid": pid, "side": "DIV", "t": t, "qty": p.holdings[t].qty,
                                 "px": amt, "ts": ts, "fx": fx, "feeUsd": 0, "usd": usd,
                                 "reason": f"배당 {t} 주당 ${amt:.4f} × {p.holdings[t].qty:.0f}주, 세금 15% 떼고 ${usd:.2f} 입금 (배당락일 {exd})"})
    p.mark(px)
if div_recs: print("dividends", [(r["pid"], r["t"], r["usd"]) for r in div_recs])

disc = json.load(open(A.discretion)) if A.discretion and os.path.exists(A.discretion) else {}
NAMES = {"pure_a": "Claude 순수 A", "pure_b": "Claude 순수 B", "claude_pick": "Claude 종목형"}


def news_for(t, k=3):
    return [{k_: i.get(k_) for k_ in ("title", "publisher", "time", "url")} for i in (news.get(t) or [])[:k]
            if (i.get("url") or "").startswith("https://")]


def num(x, d=1, suf=""):
    return "?" if x is None else f"{x:,.{d}f}{suf}"


SKIP_LABEL = {"pre": "프리마켓", "regular": "정규장", "post": "애프터마켓"}


def candidates(pid, picked):
    uni = SECTORS[pid]["names"] if pid in SECTORS else STYLE.get(pid, [])
    alts = []
    for t in uni:
        if t == picked or t not in tech: continue
        s, f = tech[t], fu(ctx, t); why = None
        if session != "regular" and t not in live: why = f"{SKIP_LABEL[session]} 체결가 없음"
        elif (s.get("rsi14") or 50) >= 70: why = f"RSI {s['rsi14']:.0f}로 과열"
        elif s.get("sma50") and px[t] < s["sma50"]: why = f"50일선(${s['sma50']:.2f}) 아래"
        elif (s.get("ret63") or 0) <= 0: why = f"3개월 {s.get('ret63', 0):+.1f}%"
        elif (f.get("nextEarnings") or "")[:10] and f["nextEarnings"][:10] <= (kst + timedelta(days=2)).strftime("%Y-%m-%d"):
            why = f"실적 발표 임박({f['nextEarnings'][:10]})"
        if why: alts.append(f"{t}: {why}")
        if len(alts) >= 3: break
    return alts or ["비교 대상 없음"]


COMP = json.load(open(A.companies))


def company_block(t):
    """What the company is and a fundamentals-based analysis, from the research dossier."""
    d = dos.get(t, {}); f = fu(ctx, t); sm = d.get("summary") or {}
    name, ko = (list(COMP.get(t) or [t, ""]) + [""])[:2]
    lines = list(sm.get("lines", []))[:7]
    q = [x for x in d.get("quarters", []) if x.get("revenue")][-4:]
    if q:
        lines.insert(0, "분기 매출 " + " → ".join(f"${x['revenue']/1e9:.2f}B" if x["revenue"] >= 1e9 else f"${x['revenue']/1e6:.0f}M" for x in q))
    return {"name": name, "ko": ko, "sector": d.get("sector") or f.get("sector"), "industry": d.get("industry") or f.get("industry"),
            "analysis": lines, "strengths": sm.get("strengths", []), "risks": sm.get("risks", []), "scores": d.get("scores", {})}


def company_text(t):
    c = company_block(t)
    if not c["ko"] and not c["analysis"]:
        return ""
    head = f"[어떤 회사] {c['name']}: {c['ko']}. " if c["ko"] else ""
    body = ("[회사 분석] " + "; ".join(c["analysis"][:5]) + ". ") if c["analysis"] else ""
    sw = (f"강점: {', '.join(c['strengths'][:3])}. " if c["strengths"] else "") + (f"위험: {', '.join(c['risks'][:3])}. " if c["risks"] else "")
    return head + body + sw


def plan_for(fill, s, f, w):
    """Exit plan that fits where the price is: a buy far below the 50-day line (a dip buy) gets a
    price stop, not 'below the 50-day line', which would already be true at entry."""
    tgt = f"애널리스트 평균 목표가 ${f['target']:.2f} 참고" if f.get("target") else "목표가 데이터 없음"
    sma50 = s.get("sma50")
    if fill.side == "BUY" and sma50 and fill.px < sma50:
        lvl = stop_level(-12, s)
        stop_px = fill.px * (1 + lvl / 100)
        return {"sizing": f"약 {w:.0f}%", "target": tgt, "stop": f"${stop_px:.2f}({lvl:.0f}%) 아래로 더 빠지면 손절",
                "horizon": "수주~수개월", "invalidation": f"반등 없이 손절선을 깨거나 실적·가이던스가 꺾일 때 (50일선 ${sma50:.2f} 회복이 1차 목표)"}
    return {"sizing": f"약 {w:.0f}%", "target": tgt, "stop": f"50일선 ${num(sma50,2)} 이탈 시 재검토", "horizon": "수주~수개월",
            "invalidation": "50일선 아래 마감 또는 MACD 음전환"}


def plain_lines(fill, s, f, d, w, plan):
    """Three short lines in plain words: what, why, when it is wrong. Numbers only where they carry the point."""
    c = COMP.get(fill.t) or []
    name = (c[2] if len(c) > 2 and c[2] else (c[0] if c else fill.t))
    what = (c[1] if len(c) > 1 else "").split(",")[0].split("(")[0].strip()
    act = "샀어" if fill.side == "BUY" else "팔았어"
    l1 = f"{name}{f'({what})' if what else ''} {fill.qty:.0f}주를 {act}. 포트폴리오의 {w:.0f}%야."
    if fill.side == "SELL":
        return [l1, f"이유: {fill.reason.split(' · ')[0]}.", "판 뒤 다시 오르면 놓칠 수 있지만, 정한 규칙을 지키는 쪽을 택했어."]
    state = []
    off, r63, rsi = s.get("off_high252"), s.get("ret63"), s.get("rsi14")
    if (rsi is not None and rsi < 32) or (off is not None and off < -25):
        state.append(f"주가가 1년 고점보다 {abs(off or 0):.0f}% 빠져 과하게 싸진 상태")
    elif r63 is not None and r63 > 15:
        state.append(f"최근 3개월 {r63:.0f}% 오르며 흐름이 강하고")
    good = []  # (middle form, last form)
    pe, fcf, rg, sp = f.get("fwdPer"), f.get("fcfYield"), f.get("revGrowth"), f.get("lastSurprisePct")
    if pe and 0 < pe < 16: good.append((f"이익에 비해 주가가 싸고(선행 PER {pe:.0f})", f"이익에 비해 주가가 싸서(선행 PER {pe:.0f})"))
    if fcf and fcf > 5: good.append((f"현금을 잘 벌고(FCF 수익률 {fcf:.0f}%)", f"현금을 잘 벌어서(FCF 수익률 {fcf:.0f}%)"))
    if rg and rg > 0.15: good.append((f"매출이 {rg*100:.0f}% 늘고", f"매출이 {rg*100:.0f}% 늘어서"))
    if sp and sp > 10: good.append((f"직전 실적이 예상보다 {sp:.0f}% 좋았고", f"직전 실적이 예상보다 {sp:.0f}% 좋아서"))
    if d.get("stars") and d["stars"] >= 4: good.append((f"리서치 별점이 ★{d['stars']}이고", f"리서치 별점이 ★{d['stars']}라서"))
    g = good[:2]
    why = (", ".join([x[0] for x in g[:-1]] + [g[-1][1]]) + " ") if g else "규칙 신호가 맞아서 "
    l2 = ((f"{state[0]}인데 회사는 " if state[0].endswith("상태") else f"{state[0]}, 회사도 ") if state else "") + why + "샀어."
    l3 = f"틀렸다고 보는 때: {plan['stop']}."
    return [l1, l2, l3]


def enrich(pid, fill):
    t = fill.t; s = tech.get(t, {}); f = fu(ctx, t); d = dos.get(t, {}); sc = d.get("scores", {}); p = ports[pid]
    w = fill.qty * fill.px / max(p.value_usd(), 1) * 100
    side_ko = "매수" if fill.side == "BUY" else "매도"
    why = company_text(t) + (f"[판단] {t} {fill.qty:.0f}주 {side_ko}(포트폴리오의 약 {w:.0f}%). 차트: ${fill.px:.2f}, 20일선 ${num(s.get('sma20'),2)}·50일선 ${num(s.get('sma50'),2)}·200일선 ${num(s.get('sma200'),2)}, "
           f"RSI {num(s.get('rsi14'),0)}, MACD 히스토그램 {num(s.get('macd_hist'),2)}, 3개월 {num(s.get('ret63'),1,'%')}, 52주 고점 대비 {num(s.get('off_high252'),1,'%')}. ")
    if f:
        pe = f.get("fwdPer")
        why += ("재무: " + ("선행 적자" if pe is not None and pe <= 0 else f"선행 PER {num(pe)}") +
                f", 매출 성장 {num((f.get('revGrowth') or 0)*100,0,'%')}, 순이익률 {num((f.get('margin') or 0)*100,0,'%')}, 직전 EPS 서프라이즈 {num(f.get('lastSurprisePct'),1,'%')}. ")
    if sc:
        why += f"리서치 점수: 성장 {sc.get('growth')}, 밸류 {sc.get('value')}, 퀄리티 {sc.get('quality')}, 실적 {sc.get('earnings')}, 모멘텀 {sc.get('momentum')}. "
    why += f"시장: 공탐 {fg:.0f}({fear_greed_label(fg)}), VIX {vix:.1f}."
    fill.meta.update({"why": why,
                      "whyNow": f"{kst:%H:%M} {SKIP_LABEL[session]} 체결가 ${fill.px:.2f} 확인, 이번 실행에서 규칙 신호 충족: {fill.reason}" +
                                (" (시간외라 1건만)" if session != "regular" else ""),
                      "plan": plan_for(fill, s, f, w),
                      "alternatives": candidates(pid, t),
                      "risks": (([f"다음 실적 {f['nextEarnings'][:10]}"] if f.get("nextEarnings") else []) +
                               ([f"변동성 큼(연 {s['vol20']:.0f}%)"] if (s.get("vol20") or 0) > 45 else []) +
                               (["시간외 유동성 얇음"] if session != "regular" else []) +
                               ([f"매도 후 반등을 놓칠 수 있음(RSI {num(s.get('rsi14'),0)})"] if fill.side == "SELL" else
                                [f"50일선(${num(s.get('sma50'),2)})까지 {num((px[t]/s['sma50']-1)*100 if s.get('sma50') else None,1,'%')} 여유: 그 아래로 빠지면 손실 확정"]) +
                               ([f"시장 심리 공포 구간(공탐 {fg:.0f})"] if fg < 45 else []))[:3]})
    fill.meta["company"] = company_block(t)
    fill.meta["plain"] = plain_lines(fill, s, f, d, w, fill.meta["plan"])
    ev = fill.meta.setdefault("evidence", {}); ev["news"] = news_for(t)
    lines = (d.get("summary") or {}).get("lines", [])
    if lines: ev["data"] = {"리서치 요약": " / ".join(lines[:5]), "리서치 점수": sc}


# stops between runs (5-minute bars since the last run)
last = state["config"]["lastRun"]
trades, skipped, views = [], {}, {}
for pid in [x for x in ("aggressive", "smallcap") if x in ports]:
    p = ports[pid]
    for t in list(p.holdings):
        h = p.holdings[t]; lvl = stop_level(-8 if pid == "aggressive" else -15, tech.get(t), adapt.knobs(p)["stop_mult"])
        stop = h.avg * (1 + lvl / 100)
        hit = next(((hm, v) for hm, v in bars.get(t, []) if v <= stop), None)
        if hit:
            p.evidence_fn = lambda t_: evidence(ctx, t_, news)
            f_ = p.sell(t, h.qty, hit[1], f"[예약손절 {hit[0]} UTC] 변동성 반영 손절선 ${stop:.2f}({lvl:.0f}%) 터치", ts, fx)
            enrich(pid, f_)

spy_hist = ((ports["spy"].drift if "spy" in ports else (REF["portfolios"].get("spy") or {}).get("drift") or {}).get("hist", []))
for pid in PIDS:
    p = ports[pid]; n = len(p.fills)
    if pid in disc:
        p.evidence_fn = lambda t_, p=p: evidence(ctx, t_, news)
        p.budget = 1 if session != "regular" else None
        for o in disc[pid].get("orders", []):
            fn = p.buy if o["side"] == "BUY" else p.sell
            f_ = fn(o["t"], o["qty"], px[o["t"]], o["reason"], ts, fx)
            if f_:
                f_.meta.update({k: o[k] for k in ("why", "whyNow", "plan", "alternatives", "risks", "plain") if k in o})
                f_.meta.setdefault("evidence", {})["news"] = news_for(o["t"])
                f_.meta["company"] = company_block(o["t"])
                f_.meta["why"] = company_text(o["t"]) + "[판단] " + f_.meta.get("why", "")
        p.budget = None
        if disc[pid].get("view"): views[pid] = {"ts": ts, **disc[pid]["view"]}
    elif pid != "me":
        DECIDE[pid](p, ctx)
        for f_ in p.fills[n:]:
            enrich(pid, f_)
    p.mark(px); adapt.record(p, today, fx)
    m = adapt.review(pid, p, today, spy_hist)
    for i, f_ in enumerate(p.fills[n:]):
        d = f_.to_dict(); d["ts"] = ts; d["id"] = f"t-{stamp}-{pid}-{i+1}"; trades.append(d)
    skipped[pid] = list(p.skipped); p.skipped = []

for pid in PIDS:
    if pid in views: continue
    p = ports[pid]; mine = [t for t in trades if t["pid"] == pid]; old = state["portfolios"][pid].get("view")
    if mine:
        views[pid] = {"ts": ts, "stance": "매수 대기" if p.cash > 0.3 * p.value_usd() else "보유 유지",
                      "summary": f"{', '.join(t['t'] for t in mine)} 체결. " + (f"남은 현금 ${p.cash:,.0f}는 신호가 이어지는 종목에 순차 투입." if p.cash > 100 else ""),
                      "watching": [{"t": s_["t"], "trigger": "다음 실행에서 신호 유지 시"} for s_ in skipped[pid][:3]]}
    elif skipped[pid]:
        views[pid] = {"ts": ts, "stance": "매수 대기", "summary": "신호는 있었지만 시간외 1건 제한으로 넘김: " + ", ".join(s_["t"] for s_ in skipped[pid][:4]),
                      "watching": [{"t": s_["t"], "trigger": s_["reason"][:80]} for s_ in skipped[pid][:3]]}
    elif old:
        views[pid] = old  # unchanged stance

docs = {}
for pid, p in ports.items():
    d = {**state["portfolios"][pid], **p.to_doc(fx), "updatedAt": ts}
    if pid in views: d["view"] = views[pid]
    docs[pid] = d

# checks (5c)
P = []
for pid, d in docs.items():
    sd = d.get("investedKrw") or ((d.get("seedKrw") or 1e7) + (d.get("contribKrw") or 0))
    if abs((d["valueKrw"] / sd - 1) * 100 - d["retPct"]) > 0.01: P.append(f"{pid} app/engine return mismatch")
    if abs(sum(h["qty"] * h["px"] for h in d["holdings"]) + d["cashUsd"] - d["valueUsd"]) > 0.05: P.append(f"{pid} value mismatch")
    if any(h["qty"] != int(h["qty"]) for h in d["holdings"]): P.append(f"{pid} fractional")
    if d["cashUsd"] < -0.01: P.append(f"{pid} negative cash")
from collections import Counter
if session != "regular":
    P += [f"{k} {v} fills in extended hours" for k, v in Counter(t["pid"] for t in trades).items() if v > 1 and not any("예약손절" in x["reason"] for x in trades if x["pid"] == k)]
for t in trades:
    for k in ("reason", "why", "whyNow", "plan", "alternatives", "risks", "evidence"):
        if not t.get(k): P.append(f"{t['id']} missing {k}")
json.dumps(docs, allow_nan=False); json.dumps(trades, allow_nan=False)

spy = tech["SPY"]; _sc = hist["SPY"].dropna(); _sc = _sc[_sc.index < today]; spy_chg = (px["SPY"] / float(_sc.iloc[-1]) - 1) * 100
market = (f"{SKIP_LABEL[session]} {kst:%H:%M} 기준 SPY ${px['SPY']:.2f}(전일 종가 대비 {spy_chg:+.2f}%), 공탐 {fg:.0f}({fear_greed_label(fg)}), VIX {vix:.1f}, 환율 {fx:,.1f}원.")
rank = sorted(docs.items(), key=lambda kv: -kv[1]["retPct"])
print(market); print("trades", len(trades), "| checks", P or "OK")
for t in trades: print(f"  {t['pid']:11s} {t['side']} {t['t']:5s} {t['qty']:>4.0f} @ {t['px']:.2f}  {t['reason'][:80]}")
print("skipped", {k: [x['t'] for x in v] for k, v in skipped.items() if v})
print("top", [(k, round(v['retPct'], 2)) for k, v in rank[:3]], "bottom", (rank[-1][0], round(rank[-1][1]['retPct'], 2)))

if A.commit and not P:
    state["portfolios"] = docs
    state["trades"] = (div_recs + sorted(trades, key=lambda t: t["ts"], reverse=True) + state["trades"])[:400]
    last_snap = state["snapshots"][-1]["ts"] if state["snapshots"] else ""
    if trades or not last_snap or (now - datetime.fromisoformat(last_snap)).total_seconds() > 25 * 60:
        state["snapshots"] = (state["snapshots"] + [{"ts": ts, "fx": fx, "v": {pid: d["valueKrw"] for pid, d in docs.items()}}])[-2000:]
    note = market + ("\n매매: " + ", ".join(f"{t['pid']} {('매수' if t['side']=='BUY' else '매도')} {t['t']}" for t in trades) if trades else "\n매매 없음.")
    if A.note: note += "\n" + A.note
    if trades or A.pids == "private" or A.note:
        state["runs"] = ([{"ts": ts, "title": f"{kst:%H:%M} {SKIP_LABEL[session]} · 매매 {len(trades)}건", "note": note}] + state["runs"])[:60]
    state["config"].update({"lastRun": ts, "fx": fx, "fg": fg, "vix": vix, "session": session, "fred": FRED,
                            "priceSource": "알파카 실시간(IEX) + 야후 보조"})
    tmp = A.state + ".tmp"
    json.dump(state, open(tmp, "w"), ensure_ascii=False, allow_nan=False)
    os.replace(tmp, A.state)
    if A.discretion and os.path.exists(A.discretion): os.remove(A.discretion)
    print("COMMITTED")
