"""Sanity checks on Yahoo fundamentals. Applied wherever fundamentals are loaded (research build,
live runs). Each fix is recorded in f["dataFlags"] so the page can say what was dropped and why."""

FX_TOO_HIGH_FCF = 30.0  # % FCF yield; above this without a currency fix, the cash flow is almost surely in a local currency


def clean_fund(f: dict) -> dict:
    if not f or f.get("error"):
        return f
    f = dict(f)
    flags = list(f.get("dataFlags") or [])
    cur = f.get("finCur")
    if cur and cur != "USD" and not f.get("fcfUsd"):
        if f.pop("fcfYield", None) is not None:
            flags.append(f"현금흐름이 {cur} 기준이라 FCF 수익률 제외")
    elif not cur and (f.get("fcfYield") or 0) > FX_TOO_HIGH_FCF:
        f.pop("fcfYield", None)
        flags.append("FCF 수익률이 비현실적으로 높아(통화 단위 불일치 의심) 제외")
    per, fpe = f.get("per"), f.get("fwdPer")
    if per and fpe and per > 0 and fpe > 0:
        r = per / fpe  # = forward EPS / trailing EPS
        if r > 3:
            # forward EPS more than 3x trailing: adjusted-vs-GAAP gaps, a split not applied to the
            # estimates, or a hoped-for recovery. Value it on what it actually earned instead.
            f["fwdPerRaw"] = fpe
            f["fwdPer"] = per
            f.pop("peg2", None)
            flags.append(f"예상 EPS가 최근 실제 EPS의 {r:.1f}배로 차이가 커서(조정 EPS·액면분할 미반영 등) 선행 PER 대신 최근 PER {per:.1f}로 평가")
        elif r < 1 / 3:
            # trailing EPS more than 3x forward: a one-off gain or a data error in the trailing numbers
            for k in ("per", "margin", "roe", "epsGrowth"):
                f.pop(k, None)
            flags.append(f"최근 EPS가 예상 EPS의 {1/r:.1f}배라(일회성 이익·데이터 오류 의심) 최근 PER·이익률·ROE 제외")
    if flags:
        f["dataFlags"] = flags
    return f


def clean_all(fund: dict) -> dict:
    return {t: clean_fund(v) for t, v in fund.items()}
