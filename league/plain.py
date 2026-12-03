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


RULES = {
    "stars": "별점형 규칙: 리서치 별점 ★4 이상(전체 상위 10% 안쪽) 회사를 종목당 약 10%씩 담아",
    "contrarian": "역발상형 규칙: 사업은 멀쩡한데 주가가 과하게 빠진 종목(RSI 30 근처, 고점 대비 크게 하락)을 공포 구간에 나눠 사",
    "value": "가치투자형 규칙: 싸고 재무가 튼튼한 회사가 일시적으로 눌렸을 때 사서 오래 들고 가",
    "balanced": "균형형 규칙: 200일선 위에 있는 대형 우량주를 업종이 겹치지 않게 고르게 담아",
    "aggressive": "모멘텀형 규칙: 이동평균이 정배열이고 최근 크게 오르는 종목을 따라가",
    "smallcap": "중소형 성장형 규칙: 50일선 위에서 매출이 빠르게 크는 중소형주를 15% 이하로 담아",
    "dividend": "배당형 규칙: 배당을 여러 해 꾸준히 늘린 회사를 모아",
    "defensive": "안정형 규칙: 배당·채권·금 목표 비중에서 모자란 만큼 채워",
    "spy": "벤치마크 규칙: SPY를 사서 그대로 들고 가",
}
SECTOR_KO = {"tech": "빅테크·소프트웨어", "semis": "반도체", "health": "헬스케어", "fin": "금융", "energy": "에너지",
             "consumer": "소비재", "industrial": "산업재", "reit": "부동산·유틸리티"}
DISCRETION = {"claude", "pure_a", "pure_b", "claude_pick", "claude_value", "claude_growth", "claude_event", "clone_hold"}


def rule_line(pid, reason):
    trig = (reason or "").split(" · ")[0].strip()
    if pid in DISCRETION:
        return f"Claude 판단: {trig}."
    if pid in SECTOR_KO:
        return f"{SECTOR_KO[pid]} 규칙: 섹터 안에서 주가 강도·매출·이익 성장을 합친 순위가 상위인 종목을 사. 이번 신호: {trig}."
    base = RULES.get(pid)
    return f"{base}. 이번 신호: {trig}." if base else f"이번 신호: {trig}."


def plain_lines(t, side, qty, reason, s, f, stars, w, plan, comp, pid=None):
    """Four short lines: what, which rule fired (the actual decision), what the company side looks like, when it is wrong."""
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
    good = []  # (middle form, last form)
    pe, fcf, rg, sp = f.get("fwdPer"), f.get("fcfYield"), f.get("revGrowth"), f.get("lastSurprisePct")
    if pe and 0 < pe < 16: good.append((f"이익에 비해 주가가 싸고(선행 PER {pe:.0f})", f"이익에 비해 주가가 싸(선행 PER {pe:.0f})"))
    if fcf and fcf > 5: good.append((f"현금을 잘 벌고(FCF 수익률 {fcf:.0f}%)", f"현금을 잘 벌어(FCF 수익률 {fcf:.0f}%)"))
    if rg and rg > 0.15: good.append((f"매출이 {rg*100:.0f}% 늘고", f"매출이 {rg*100:.0f}% 늘었어"))
    if sp and sp > 10: good.append((f"직전 실적이 예상보다 {sp:.0f}% 좋았고", f"직전 실적이 예상보다 {sp:.0f}% 좋았어"))
    good = good[:3]
    bad = []
    if pe is not None and pe <= 0: bad.append("아직 적자")
    elif pe and pe > 40: bad.append(f"이익에 비해 비싸(선행 PER {pe:.0f})")
    if fcf is not None and fcf < 0: bad.append("현금흐름이 마이너스")
    if rg is not None and rg < 0: bad.append(f"매출이 줄어드는 중({rg*100:.0f}%)")
    if pe and 0 < pe < 5 and rg and rg > 1: bad.append("이익이 업황 정점이라 PER이 낮아 보일 수 있음")
    comp_line = "회사 쪽: " + (", ".join([g[0] for g in good[:-1]] + [good[-1][1]]) + "." if good else "뚜렷한 강점 수치는 없어.")
    if bad:
        comp_line += " 걸리는 점: " + ", ".join(bad) + "."
    return [l1, rule_line(pid, reason) if pid else f"신호: {(reason or '').split(' · ')[0]}.", comp_line, f"틀렸다고 보는 때: {plan['stop']}."]
