"""Plain-words summary of a trade (three short lines) and an exit plan that fits the entry.
Shared by the live run and by merge_state (which back-fills trades made before this existed)."""
from league.strategies import stop_level


def num(x, d=1, suf=""):
    return "?" if x is None else f"{x:,.{d}f}{suf}"


def plan_for(side, px, s, f, w):
    """A buy far below the 50-day line (a dip buy) gets a price stop, not 'below the 50-day line',
    which would already be true at entry."""
    tgt = f"애널리스트 평균 목표가 ${f['target']:.2f} 참고" if (f or {}).get("target") else "목표가 데이터 없음"
    sma50 = (s or {}).get("sma50")
    if side == "BUY" and sma50 and px < sma50:
        lvl = stop_level(-12, s)
        return {"sizing": f"약 {w:.0f}%", "target": tgt, "stop": f"${px * (1 + lvl / 100):.2f}({lvl:.0f}%) 아래로 더 빠지면 손절",
                "horizon": "수주~수개월", "invalidation": f"반등 없이 손절선을 깨거나 실적·가이던스가 꺾일 때 (50일선 ${sma50:.2f} 회복이 1차 목표)"}
    return {"sizing": f"약 {w:.0f}%", "target": tgt, "stop": f"50일선 ${num(sma50, 2)} 이탈 시 재검토", "horizon": "수주~수개월",
            "invalidation": "50일선 아래 마감 또는 MACD 음전환"}


def plain_lines(t, side, qty, reason, s, f, stars, w, plan, comp):
    s, f = s or {}, f or {}
    c = comp.get(t) or []
    name = c[2] if len(c) > 2 and c[2] else (c[0] if c else t)
    what = (c[1] if len(c) > 1 else "").split(",")[0].split("(")[0].strip()
    if what.startswith("업종:"):
        what = ""
    act = "샀어" if side == "BUY" else "팔았어"
    l1 = f"{name}{f'({what})' if what else ''} {qty:.0f}주를 {act}" + (f". 포트폴리오의 {w:.0f}%야." if w else ".")
    if side == "SELL":
        return [l1, f"이유: {(reason or '').split(' · ')[0]}.", "판 뒤 다시 오르면 놓칠 수 있지만, 정한 규칙을 지키는 쪽을 택했어."]
    state = []
    off, r63, rsi = s.get("off_high252"), s.get("ret63"), s.get("rsi14")
    if (rsi is not None and rsi < 32) or (off is not None and off < -25):
        state.append(f"주가가 1년 고점보다 {abs(off or 0):.0f}% 빠져 과하게 싸진 상태")
    elif r63 is not None and r63 > 15:
        state.append(f"최근 3개월 {r63:.0f}% 오르며 흐름이 강하고")
    good = []
    pe, fcf, rg, sp = f.get("fwdPer"), f.get("fcfYield"), f.get("revGrowth"), f.get("lastSurprisePct")
    if pe and 0 < pe < 16: good.append((f"이익에 비해 주가가 싸고(선행 PER {pe:.0f})", f"이익에 비해 주가가 싸서(선행 PER {pe:.0f})"))
    if fcf and fcf > 5: good.append((f"현금을 잘 벌고(FCF 수익률 {fcf:.0f}%)", f"현금을 잘 벌어서(FCF 수익률 {fcf:.0f}%)"))
    if rg and rg > 0.15: good.append((f"매출이 {rg*100:.0f}% 늘고", f"매출이 {rg*100:.0f}% 늘어서"))
    if sp and sp > 10: good.append((f"직전 실적이 예상보다 {sp:.0f}% 좋았고", f"직전 실적이 예상보다 {sp:.0f}% 좋아서"))
    if stars and stars >= 4: good.append((f"리서치 별점이 ★{stars}이고", f"리서치 별점이 ★{stars}라서"))
    g = good[:2]
    why = (", ".join([x[0] for x in g[:-1]] + [g[-1][1]]) + " ") if g else "규칙 신호가 맞아서 "
    l2 = ((f"{state[0]}인데 회사는 " if state[0].endswith("상태") else f"{state[0]}, 회사도 ") if state else "") + why + "샀어."
    return [l1, l2, f"틀렸다고 보는 때: {plan['stop']}."]
