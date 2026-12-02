"""Point-in-time financials from SEC EDGAR (free XBRL companyfacts API) for the league universe.

Writes edgar.json.gz to the `edgar` branch:
  {"updated": iso, "tickers": {TICKER: {"cik": int, "facts": {name: [[start, end, filed, form, value], ...]}}}}
For each (start, end) period only the FIRST filing is kept, so a backtest sees what the market knew
on the filing date, not later restatements. Flow items keep quarterly (~3 months) and annual (~1 year)
periods; balance-sheet items keep instants (start = "").

Run in GitHub Actions: python feed/edgar.py
"""
import gzip
import json
import os
import subprocess
import time
from datetime import date, datetime, timezone
from pathlib import Path

import requests

# SEC asks every automated client to identify itself with a real name and contact email
# (https://www.sec.gov/os/accessing-edgar-data). Set the repo secret SEC_UA, e.g. "Hong Gildong you@example.com".
UA = {"User-Agent": os.environ.get("SEC_UA", ""), "Accept-Encoding": "gzip, deflate"}


def _json(url):
    for attempt in range(4):
        r = requests.get(url, headers=UA, timeout=60)
        if r.ok:
            return r.json()
        print("HTTP", r.status_code, url, r.text[:200].replace("\n", " "), flush=True)
        if r.status_code == 404:
            return None
        time.sleep(5 * (attempt + 1))
    r.raise_for_status()
OUT = Path("edgar_out")

# name -> candidate us-gaap / ifrs-full tags, first that exists wins per period
FLOW = {
    "revenue": ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet",
                "RevenueFromContractWithCustomerIncludingAssessedTax", "RevenuesNetOfInterestExpense", "Revenue"],
    "grossProfit": ["GrossProfit"],
    "opIncome": ["OperatingIncomeLoss", "ProfitLossFromOperatingActivities"],
    "netIncome": ["NetIncomeLoss", "ProfitLossAttributableToOwnersOfParent", "ProfitLoss"],
    "cfo": ["NetCashProvidedByUsedInOperatingActivities", "CashFlowsFromUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PurchaseOfPropertyPlantAndEquipmentClassifiedAsInvestingActivities"],
    "dividends": ["PaymentsOfDividendsCommonStock", "PaymentsOfDividends", "DividendsPaidClassifiedAsFinancingActivities"],
    "epsDiluted": ["EarningsPerShareDiluted", "DilutedEarningsLossPerShare"],
}
INSTANT = {
    "equity": ["StockholdersEquity", "EquityAttributableToOwnersOfParent",
               "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "Equity"],
    "liabilities": ["Liabilities"],
    "assets": ["Assets"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashAndCashEquivalents"],
    "debtLT": ["LongTermDebtNoncurrent", "LongTermDebt", "NoncurrentBorrowings"],
    "shares": ["EntityCommonStockSharesOutstanding", "CommonStockSharesOutstanding"],
}
FORMS = {"10-K", "10-Q", "20-F", "40-F", "10-K/A", "10-Q/A", "20-F/A"}


def _days(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def extract(cf: dict) -> dict:
    facts = {}
    pools = [cf.get("facts", {}).get(ns, {}) for ns in ("us-gaap", "ifrs-full", "dei")]

    def series(tags, instant):
        got = {}
        for tag in tags:
            for pool in pools:
                units = (pool.get(tag) or {}).get("units") or {}
                for unit, rows in units.items():
                    if not (unit.startswith("USD") or unit == "shares"):
                        continue
                    for r in rows:
                        if r.get("form") not in FORMS or "filed" not in r or "end" not in r:
                            continue
                        st_ = r.get("start", "")
                        if instant:
                            if st_:
                                continue
                        else:
                            if not st_:
                                continue
                            d = _days(st_, r["end"])
                            if not (80 <= d <= 100 or 350 <= d <= 380):
                                continue
                        key = (st_, r["end"])
                        if key in got and got[key][2] <= r["filed"]:
                            continue  # keep the first filing: what was known then
                        got[key] = [st_, r["end"], r["filed"], r["form"], r["val"]]
        return sorted(got.values(), key=lambda x: (x[1], x[0]))

    for name, tags in FLOW.items():
        s = series(tags, False)
        if s:
            facts[name] = s
    for name, tags in INSTANT.items():
        s = series(tags, True)
        if s:
            facts[name] = s
    return facts


def main():
    if not UA["User-Agent"].strip():
        raise SystemExit("SEC_UA secret is missing: add your name and email as the repo secret SEC_UA")
    repo = os.environ.get("GITHUB_REPOSITORY", "jeonghyeonhan045-eng/stock-league-feed")
    uni = requests.get(f"https://raw.githubusercontent.com/{repo}/daily/universe.json", timeout=60).json()
    tickers = uni.get("tickers") or list((uni.get("meta") or {}).keys())
    cikmap = {v["ticker"].upper(): int(v["cik_str"]) for v in
              _json("https://www.sec.gov/files/company_tickers.json").values()}
    out, miss, fail = {}, [], []
    t0 = time.time()
    for i, t in enumerate(tickers):
        cik = cikmap.get(t.upper()) or cikmap.get(t.upper().replace(".", "-")) or cikmap.get(t.upper().replace("-", "."))
        if not cik:
            miss.append(t)
            continue
        for attempt in range(3):
            try:
                j = _json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json")
                if j is None:
                    fail.append(t)
                    break
                f = extract(j)
                if f:
                    out[t] = {"cik": cik, "facts": f}
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    fail.append(t)
                    print("fail", t, e, flush=True)
                time.sleep(2 + attempt * 3)
        time.sleep(0.12)  # SEC asks for at most 10 requests a second
        if i % 200 == 0:
            print(i, len(out), f"{time.time() - t0:.0f}s", flush=True)
    print("done", len(out), "no CIK", len(miss), "failed", len(fail), flush=True)
    OUT.mkdir(exist_ok=True)
    with gzip.open(OUT / "edgar.json.gz", "wt", encoding="utf-8") as fh:
        json.dump({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "noCik": miss, "failed": fail, "tickers": out}, fh, separators=(",", ":"))
    print("size MB", round((OUT / "edgar.json.gz").stat().st_size / 1e6, 1), flush=True)
    if os.environ.get("NO_PUSH"):
        return
    tok = os.environ["GITHUB_TOKEN"]
    for c in ["git -C edgar_out init -q -b edgar", 'git -C edgar_out config user.name "league-feed"',
              'git -C edgar_out config user.email "feed@users.noreply.github.com"',
              f"git -C edgar_out remote add origin https://x-access-token:{tok}@github.com/{repo}.git",
              "git -C edgar_out add -A", 'git -C edgar_out commit -q -m "edgar point-in-time financials"',
              "git -C edgar_out push -q -f origin HEAD:edgar"]:
        subprocess.run(c, shell=True, check=False)


if __name__ == "__main__":
    main()
