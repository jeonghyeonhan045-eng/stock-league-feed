"""Daily backtest of every investor's rule set, with invariant and mandate checks.

python -m league.backtest --history PATH_OR_URL [--start 2026-06-01] [--end 2026-11-30]
python -m league.backtest --synthetic 7     # random-walk market, seed 7 (engine stress test)
"""
from __future__ import annotations
import argparse, io, json, math, sys, traceback
import numpy as np
import pandas as pd

from .broker import Portfolio, TradeError, FEE_RATE
from .indicators import snapshot, proxy_fear_greed
from .strategies import Ctx, DECIDE, init_me_like
from . import adapt
from .universe import ROSTER, SECTORS, STYLE, DISCRETIONARY, all_tickers

SEED_KRW = 10_000_000
MONTHLY_KRW = 1_300_000
DEPOSIT_DAY = 25


def deposit_due(d: str, prev: str | None) -> bool:
    """True on the first trading day on/after the 25th of a month (25th may be a weekend/holiday)."""
    day = int(d[8:10])
    if day < DEPOSIT_DAY:
        return False
    return prev is None or prev[:7] != d[:7] or int(prev[8:10]) < DEPOSIT_DAY


def load_history(src: str) -> pd.DataFrame:
    if src.startswith("http"):
        import urllib.request
        raw = urllib.request.urlopen(src, timeout=60).read()
        df = pd.read_csv(io.BytesIO(raw), compression="gzip", index_col=0)
    else:
        df = pd.read_csv(src, index_col=0)
    df.index = pd.to_datetime(df.index).strftime("%Y-%m-%d")
    return df.sort_index()


def synthetic(seed: int, days=520) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2024-10-01", periods=days).strftime("%Y-%m-%d")
    cols = {}
    mkt = rng.normal(0.0003, 0.011, days)
    for t in all_tickers():
        beta = rng.uniform(0.3, 2.0)
        vol = rng.uniform(0.008, 0.045)
        drift = rng.normal(0.0002, 0.0008)
        r = drift + beta * mkt + rng.normal(0, vol, days)
        if rng.random() < 0.08:  # occasional crash / gap / missing data
            k = rng.integers(50, days - 1); r[k] -= rng.uniform(0.2, 0.5)
        px = rng.uniform(5, 600) * np.exp(np.cumsum(r))
        s = pd.Series(px, index=idx)
        if rng.random() < 0.1:
            s.iloc[: rng.integers(30, 300)] = np.nan  # late listing
        if rng.random() < 0.05:
            s.iloc[rng.integers(100, days):rng.integers(100, days) + 3] = np.nan  # gaps
        cols[t] = s
    df = pd.DataFrame(cols)
    df["KRW=X"] = 1450 * np.exp(np.cumsum(rng.normal(0, 0.004, days)))
    df["^VIX"] = (18 * np.exp(np.cumsum(rng.normal(0, 0.05, days)))).clip(9, 80)
    return df


ACCOUNT_IDS = ("me", "clone_hold", "clone_swing", "clone_reset")


def run(df: pd.DataFrame, start: str | None, end: str | None, fg_hist: dict | None = None, me_cfg: dict | None = None):
    """me_cfg = {"weights": {...}, "valueKrw": ..., "seedKrw": ..., "lossMult": ...} from a private file;
    without it the account-copy investors are left out."""
    dates = list(df.index)
    i0 = next((i for i, d in enumerate(dates) if start is None or d >= start), None)
    i0 = max(i0 if i0 is not None else 0, 210 if start is None else 0)
    i1 = max(i for i, d in enumerate(dates) if end is None or d <= end)
    fg_proxy = proxy_fear_greed(df["SPY"], df.get("^VIX"))
    roster = [r for r in ROSTER if (me_cfg or r not in ACCOUNT_IDS) and r not in DISCRETIONARY]
    ports = {pid: Portfolio(pid, float(me_cfg.get("seedKrw") or SEED_KRW) if pid in ACCOUNT_IDS else SEED_KRW) for pid in roster}
    errors, snaps, log, drift_log = [], [], [], []
    for k, i in enumerate(range(i0, i1 + 1)):
        d = dates[i]
        hist = df.iloc[max(0, i - 300): i + 1]
        row = df.iloc[i]
        px = {t: float(v) for t, v in row.items() if pd.notna(v) and v > 0 and not t.startswith("^") and "=" not in t}
        fx = float(row.get("KRW=X")) if pd.notna(row.get("KRW=X")) else snaps[-1]["fx"]
        tech = {}
        for t in px:
            c = hist[t].dropna()
            if len(c) >= 20:
                tech[t] = snapshot(c)
        fg = (fg_hist or {}).get(d)
        if fg is None:
            v = fg_proxy.get(d)
            fg = float(v) if v is not None and pd.notna(v) else None
        ctx = Ctx(d, k, px, tech, fg, fx)
        if k == 0:
            for pid in roster:
                p = ports[pid]
                if pid in ACCOUNT_IDS:
                    init_me_like(p, ctx, me_cfg)
                else:
                    p.cash = SEED_KRW / fx
        if k > 0 and deposit_due(d, dates[i - 1]):
            for pid in roster:
                if pid != "me":  # the real account gets no simulated deposits (user rule)
                    ports[pid].deposit(MONTHLY_KRW, fx, d)
        for pid in roster:
            p = ports[pid]
            nf = len(p.fills)
            try:
                DECIDE[pid](p, ctx)
            except TradeError as e:
                errors.append({"date": d, "pid": pid, "kind": "TradeError", "msg": str(e)})
            except Exception as e:
                errors.append({"date": d, "pid": pid, "kind": type(e).__name__, "msg": str(e),
                               "tb": traceback.format_exc(limit=3)})
            p.mark(px)
            try:
                p.check()
            except AssertionError as e:
                errors.append({"date": d, "pid": pid, "kind": "Invariant", "msg": str(e)})
            for fl in p.fills[nf:]:
                log.append(fl.to_dict())
        for pid in roster:
            adapt.record(ports[pid], d, fx)
        spy_hist = ports["spy"].drift.get("hist", []) if "spy" in ports else []
        for pid in roster:
            m = adapt.review(pid, ports[pid], d, spy_hist)
            if m:
                drift_log.append({"date": d, "pid": pid, "msg": m})
        snaps.append({"date": d, "fx": fx, "fg": fg, **{pid: ports[pid].value_krw(fx) for pid in roster}})
    run.drift_log = drift_log
    return ports, pd.DataFrame(snaps).set_index("date"), errors, log


def audit(ports, snaps, log) -> list[dict]:
    """Mandate + accounting checks that the engine itself does not enforce."""
    probs = []
    from .strategies import ADJACENT
    allowed = {k: set(v["names"]) | {v["etf"]} | set(ADJACENT.get(k, [])) for k, v in SECTORS.items()}
    allowed.update({k: set(v) for k, v in STYLE.items()})
    allowed["spy"] = {"SPY"}
    for k in ("me", "clone_hold", "clone_swing"):
        if k in ports:
            allowed[k] = set(ports[k].base_weights)
    for f in log:
        a = allowed.get(f["pid"])
        if a is not None and f["t"] not in a:
            probs.append({"pid": f["pid"], "kind": "mandate", "msg": f"{f['t']} 매매는 허용 종목 밖"})
        if not f["reason"]:
            probs.append({"pid": f["pid"], "kind": "reason", "msg": "근거 없는 매매"})
    for pid, p in ports.items():
        # replay fills from initial state to verify cash accounting
        fills = [f for f in log if f["pid"] == pid]
        net = sum((-1 if f["side"] == "BUY" else 1) * f["qty"] * f["px"] - f["feeUsd"] for f in fills)
        qty = {}
        for f in fills:
            qty[f["t"]] = qty.get(f["t"], 0) + (f["qty"] if f["side"] == "BUY" else -f["qty"])
        for t, q in qty.items():
            if q < -1e-6 and pid not in ACCOUNT_IDS:
                probs.append({"pid": pid, "kind": "replay", "msg": f"{t} 순매수 수량 음수 {q}"})
        if pid not in ACCOUNT_IDS:
            start_cash = SEED_KRW / snaps["fx"].iloc[0] + sum(x["usd"] for x in p.deposits)
            if abs(start_cash + net - p.cash) > 0.05:
                probs.append({"pid": pid, "kind": "replay", "msg": f"현금 재계산 불일치 {start_cash + net:.2f} vs {p.cash:.2f}"})
        n_trades = len(fills)
        limit = {"value": 0.2, "defensive": 0.15, "balanced": 0.4, "clone_hold": 0.1, "spy": 0.01}.get(pid, 0.8)
        dep_allow = len(p.deposits) * max(2, len(p.holdings))  # each deposit is spread over the book
        if n_trades > limit * len(snaps) + 3 + dep_allow:
            probs.append({"pid": pid, "kind": "churn", "msg": f"거래 {n_trades}회 / {len(snaps)}일, 성향 대비 과매매"})
        from datetime import date as _d
        last_buy, last_px, rt = {}, {}, 0
        for f in fills:
            if f["side"] == "BUY":
                last_buy[f["t"]] = f["ts"]; last_px[f["t"]] = f["px"]
            elif f["t"] in last_buy:
                a_, b_ = [_d(*map(int, x.split("-"))) for x in (last_buy[f["t"]], f["ts"])]
                bp = last_px.get(f["t"], f["px"])
                if (b_ - a_).days <= 3 and abs(f["px"] / bp - 1) < 0.03:  # exit on noise, not on a real move
                    rt += 1
        if rt > 1:
            probs.append({"pid": pid, "kind": "round-trip", "msg": f"3일 내 매수→매도 왕복 {rt}회"})
        for t, h in p.holdings.items():
            w = p.weight(t)
            cap = {"balanced": .16, "smallcap": .2, "aggressive": .3}.get(pid, .25 if pid in SECTORS else None)
            if cap and w > cap + 0.12:
                probs.append({"pid": pid, "kind": "concentration", "msg": f"{t} 비중 {w*100:.0f}% (한도 {cap*100:.0f}%)"})
    v = snaps.drop(columns=["fx", "fg"])
    jumps = v.pct_change().abs()
    dep_days = {x["ts"] for p in ports.values() for x in p.deposits}
    jumps = jumps.drop(index=[d for d in dep_days if d in jumps.index])
    for pid in v.columns:
        big = jumps[pid][jumps[pid] > 0.35]
        for d, x in big.items():
            probs.append({"pid": pid, "kind": "jump", "msg": f"{d} 하루 평가액 {x*100:.0f}% 변동 (데이터/회계 의심)"})
    return probs


def summary(ports, snaps, log):
    rows = []
    fx = snaps["fx"].iloc[-1]
    for pid, p in ports.items():
        s = snaps[pid]
        dd = (s / s.cummax() - 1).min() * 100
        rows.append({"pid": pid, "ret%": round(p.ret_pct(fx), 2), "start%": round((s.iloc[0] / p.seed_krw - 1) * 100, 2),
                     "period%": round((s.iloc[-1] / (s.iloc[0] + p.contrib_krw) - 1) * 100, 2),
                     "depositsKrw": round(p.contrib_krw), "maxDD%": round(dd, 2),
                     "trades": sum(1 for f in log if f["pid"] == pid), "holdings": len(p.holdings),
                     "cash%": round(p.cash / max(p.value_usd(), 1) * 100, 1)})
    return pd.DataFrame(rows).set_index("pid").sort_values("period%", ascending=False)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--history"); ap.add_argument("--synthetic", type=int)
    ap.add_argument("--start"); ap.add_argument("--end"); ap.add_argument("--fg")
    ap.add_argument("--out", default="bt_result.json")
    ap.add_argument("--me", help="private JSON with the account to copy (never commit it)")
    a = ap.parse_args(argv)
    df = synthetic(a.synthetic) if a.synthetic is not None else load_history(a.history)
    fg = None
    if a.fg:
        j = json.load(open(a.fg)); fg = {d: v for d, v in j.get("history", [])}
    me_cfg = json.load(open(a.me)) if a.me else None
    ports, snaps, errors, log = run(df, a.start, a.end, fg, me_cfg)
    probs = audit(ports, snaps, log)
    tab = summary(ports, snaps, log)
    pd.set_option("display.width", 160)
    print(tab.to_string())
    print(f"\nperiod {snaps.index[0]} → {snaps.index[-1]} ({len(snaps)} days), trades {len(log)}")
    print(f"engine errors: {len(errors)}")
    for e in errors[:15]:
        print("  ", e["date"], e["pid"], e["kind"], e["msg"][:150])
    print(f"temperament drift events: {len(run.drift_log)}")
    for x in run.drift_log[:12]:
        print("  ", x["date"], x["pid"], x["msg"])
    print(f"audit problems: {len(probs)}")
    for p in probs[:25]:
        print("  ", p)
    json.dump({"summary": tab.reset_index().to_dict("records"), "errors": errors, "audit": probs,
               "trades": log, "snaps": snaps.reset_index().to_dict("records"), "drift": run.drift_log},
              open(a.out, "w"), ensure_ascii=False, default=str)
    return len(errors) + len(probs)


if __name__ == "__main__":
    sys.exit(1 if main() else 0)
