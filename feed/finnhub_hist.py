"""Historical financial ratios from Finnhub (free plan) for factor backtests.

Per ticker, /stock/metric?metric=all returns "series": {"annual": {...}, "quarterly": {...}}, each a
list of {"period": "YYYY-MM-DD", "v": value} by fiscal period end. Period ends are not filing dates,
so the backtest must add a reporting lag (about 2-3 months) before using a value.

Writes finnhub_hist.json.gz to the `hist` branch:
  {"updated": iso, "tickers": {T: {"annual": {name: [[period, v], ...]}, "quarterly": {...}}}}
Run in GitHub Actions: python feed/finnhub_hist.py   (PROBE=AAPL,NU for a two-ticker test)
"""
import gzip
import json
import os
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

KEY = os.environ.get("FINNHUB_KEY", "")
OUT = Path("hist_out")
KEEP = {  # the series the factor backtest uses; the rest are dropped to keep the file small
    "eps", "salesPerShare", "pe", "pb", "ps", "pfcf", "roe", "roa", "roic", "netMargin", "operatingMargin",
    "grossMargin", "fcfMargin", "totalDebtToEquity", "currentRatio", "bookValue", "ev", "evRevenue",
    "fcfPerShareTTM", "netDebtToTotalEquity", "longtermDebtTotalEquity", "payoutRatio",
}


def get(sym):
    for attempt in range(5):
        r = requests.get("https://finnhub.io/api/v1/stock/metric", params={"symbol": sym, "metric": "all", "token": KEY},
                         timeout=30)
        if r.status_code == 429:  # 60 calls a minute on the free plan
            time.sleep(15 * (attempt + 1))
            continue
        if r.status_code in (401, 403):
            raise SystemExit(f"Finnhub refused ({r.status_code}): {r.text[:200]}")
        if not r.ok:
            return None
        return r.json()
    return None


def compact(js):
    s = (js or {}).get("series") or {}
    out = {}
    for freq in ("annual", "quarterly"):
        rows = {}
        for k, v in (s.get(freq) or {}).items():
            if k in KEEP and isinstance(v, list) and v:
                rows[k] = [[x.get("period"), x.get("v")] for x in v if x.get("period") and x.get("v") is not None]
        if rows:
            out[freq] = rows
    return out


def main():
    if not KEY:
        raise SystemExit("FINNHUB_KEY missing")
    repo = os.environ.get("GITHUB_REPOSITORY", "jeonghyeonhan045-eng/stock-league-feed")
    probe = [t for t in os.environ.get("PROBE", "").split(",") if t]
    if probe:
        tickers = probe
    else:
        uni = requests.get(f"https://raw.githubusercontent.com/{repo}/daily/universe.json", timeout=60).json()
        tickers = uni.get("tickers") or list((uni.get("meta") or {}).keys())
    out, empty = {}, []
    t0 = time.time()
    for i, t in enumerate(tickers):
        js = get(t)
        c = compact(js)
        if c:
            out[t] = c
        else:
            empty.append(t)
        if probe:
            q = c.get("quarterly", {})
            print(t, "annual:", {k: len(v) for k, v in c.get("annual", {}).items()},
                  "quarterly:", {k: (len(v), v[-1][0] if v else None) for k, v in q.items()}, flush=True)
        time.sleep(1.05)  # stay under 60 a minute
        if i % 200 == 0:
            print(i, len(out), f"{time.time() - t0:.0f}s", flush=True)
    print("done", len(out), "empty", len(empty), flush=True)
    if probe:
        return
    OUT.mkdir(exist_ok=True)
    with gzip.open(OUT / "finnhub_hist.json.gz", "wt", encoding="utf-8") as fh:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"), "empty": empty, "tickers": out},
                  fh, separators=(",", ":"))
    print("size MB", round((OUT / "finnhub_hist.json.gz").stat().st_size / 1e6, 1), flush=True)
    tok = os.environ["GITHUB_TOKEN"]
    for c in ["git -C hist_out init -q -b hist", 'git -C hist_out config user.name "league-feed"',
              'git -C hist_out config user.email "feed@users.noreply.github.com"',
              f"git -C hist_out remote add origin https://x-access-token:{tok}@github.com/{repo}.git",
              "git -C hist_out add -A", 'git -C hist_out commit -q -m "finnhub historical ratios"',
              "git -C hist_out push -q -f origin HEAD:hist"]:
        subprocess.run(c, shell=True, check=False)


if __name__ == "__main__":
    main()
