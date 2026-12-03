"""Insider trades (SEC Form 4) for the league universe, from EDGAR.

For each company: its recent filings list (data.sec.gov/submissions), then every Form 4 from the last
180 days, parsed from the filing's own XML. Already-parsed filings are cached on the `insider` branch,
so after the first run only new filings are fetched.

Writes insider.json to the `insider` branch:
  {"updated": iso, "tickers": {T: {"rows": [[date, owner, title, code, shares, price, plan10b51], ...],
                                   "sum90": {...}}}, "cache": {accession: [rows]}}
Codes: P = bought in the open market, S = sold in the open market (others, like grants and option
exercises, are kept out of the summary because they are not a choice to buy or sell at market).

Run in GitHub Actions: python feed/insider.py
"""
import json
import os
import subprocess
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

UA = {"User-Agent": os.environ.get("SEC_UA", ""), "Accept-Encoding": "gzip, deflate"}
S = requests.Session()
S.headers.update(UA)
OUT = Path("insider_out")
REPO = os.environ.get("GITHUB_REPOSITORY", "jeonghyeonhan045-eng/stock-league-feed")
WINDOW = 180
_last = [0.0]


def _get(url, as_json=True):
    for attempt in range(4):
        wait = 0.13 - (time.time() - _last[0])  # SEC asks for at most 10 requests a second
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()
        try:
            r = S.get(url, timeout=60)
        except requests.RequestException as e:
            print("net", e, url, flush=True)
            time.sleep(3 * (attempt + 1))
            continue
        if r.ok:
            return r.json() if as_json else r.text
        if r.status_code == 404:
            return None
        print("HTTP", r.status_code, url, flush=True)
        time.sleep(5 * (attempt + 1))
    return None


def _v(el, path):
    x = el.find(path)
    return (x.text or "").strip() if x is not None and x.text else ""


def parse_form4(xml: str):
    root = ET.fromstring(xml)
    plan = _v(root, "aff10b5One").lower() in ("1", "true")
    owners = []
    for o in root.findall("reportingOwner"):
        rel = o.find("reportingOwnerRelationship")
        title = _v(rel, "officerTitle") if rel is not None else ""
        if not title and rel is not None:
            title = "이사" if _v(rel, "isDirector") in ("1", "true") else ("10% 대주주" if _v(rel, "isTenPercentOwner") in ("1", "true") else "")
        owners.append((_v(o, "reportingOwnerId/rptOwnerName"), title))
    who, title = (owners[0] if owners else ("", ""))
    rows = []
    for tx in root.findall("nonDerivativeTable/nonDerivativeTransaction"):
        code = _v(tx, "transactionCoding/transactionCode")
        if code not in ("P", "S"):
            continue
        try:
            sh = float(_v(tx, "transactionAmounts/transactionShares/value") or 0)
            px = float(_v(tx, "transactionAmounts/transactionPricePerShare/value") or 0)
        except ValueError:
            continue
        d = _v(tx, "transactionDate/value")[:10]
        if sh > 0 and d:
            rows.append([d, who, title, code, sh, round(px, 4), plan])
    return rows


def summarize(rows, today):
    cut = (today - timedelta(days=90)).isoformat()
    r90 = [r for r in rows if r[0] >= cut]
    buys = [r for r in r90 if r[3] == "P"]
    sells = [r for r in r90 if r[3] == "S"]
    usd = lambda rs: round(sum(r[4] * r[5] for r in rs))
    cluster = False
    bd = sorted(r for r in buys if r[4] * r[5] >= 20000)  # token buys (under $20k) don't count
    for i, r in enumerate(bd):  # two or more different insiders buying within 30 days
        lim = (date.fromisoformat(r[0]) + timedelta(days=30)).isoformat()
        if len({x[1] for x in bd[i:] if x[0] <= lim}) >= 2:
            cluster = True
            break
    return {"buyUsd": usd(buys), "buyers": len({r[1] for r in buys}), "buyN": len(buys),
            "sellUsd": usd(sells), "sellUsdNoPlan": usd([r for r in sells if not r[6]]), "sellers": len({r[1] for r in sells}),
            "cluster": cluster, "lastBuy": max((r[0] for r in buys), default=None)}


def main():
    if not UA["User-Agent"].strip():
        raise SystemExit("SEC_UA secret is missing")
    uni = requests.get(f"https://raw.githubusercontent.com/{REPO}/daily/universe.json", timeout=60).json()
    tickers = uni.get("tickers") or list((uni.get("meta") or {}).keys())
    try:
        old = requests.get(f"https://raw.githubusercontent.com/{REPO}/insider/insider.json", timeout=60).json()
    except Exception:
        old = {}
    cache = old.get("cache") or {}
    cikmap = {v["ticker"].upper(): int(v["cik_str"]) for v in (_get("https://www.sec.gov/files/company_tickers.json") or {}).values()}
    today = datetime.now(timezone.utc).date()
    since = (today - timedelta(days=WINDOW)).isoformat()
    out, new, t0 = {}, 0, time.time()
    keep = {}
    budget = float(os.environ.get("INSIDER_MINUTES", "95")) * 60  # stop in time to save; the cache lets the next run carry on
    partial = False
    for i, t in enumerate(tickers):
        if time.time() - t0 > budget:
            partial = True
            print("time budget reached at", i, "of", len(tickers), flush=True)
            break
        if t.startswith("^") or "=" in t:
            continue
        cik = cikmap.get(t.upper()) or cikmap.get(t.upper().replace(".", "-")) or cikmap.get(t.upper().replace("-", "."))
        if not cik:
            continue
        sub = _get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json")
        if not sub:
            continue
        rec = (sub.get("filings") or {}).get("recent") or {}
        rows = []
        for acc, fd, form, doc in zip(rec.get("accessionNumber", []), rec.get("filingDate", []), rec.get("form", []), rec.get("primaryDocument", [])):
            if form != "4" or fd < since:
                continue
            if acc not in cache:
                raw = doc.split("/")[-1]
                xml = _get(f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/{raw}", as_json=False)
                try:
                    cache[acc] = parse_form4(xml) if xml else []
                except ET.ParseError:
                    cache[acc] = []
                new += 1
            keep[acc] = cache[acc]
            rows += cache[acc]
        if rows:
            rows.sort(reverse=True)
            out[t] = {"rows": rows[:12], "sum90": summarize(rows, today)}
        if i % 100 == 0:
            print(i, len(out), "new filings", new, f"{time.time() - t0:.0f}s", flush=True)
    if partial:
        for t, v in (old.get("tickers") or {}).items():
            out.setdefault(t, v)
        keep = {**{a: r for a, r in cache.items()}, **keep}
    print("done", len(out), "tickers with insider trades, new filings", new, flush=True)
    OUT.mkdir(exist_ok=True)
    (OUT / "insider.json").write_text(json.dumps({"updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                                  "tickers": out, "cache": keep, "partial": partial}, separators=(",", ":")))
    if os.environ.get("NO_PUSH"):
        return
    tok = os.environ["GITHUB_TOKEN"]
    for c in ["git -C insider_out init -q -b insider", 'git -C insider_out config user.name "league-feed"',
              'git -C insider_out config user.email "feed@users.noreply.github.com"',
              f"git -C insider_out remote add origin https://x-access-token:{tok}@github.com/{REPO}.git",
              "git -C insider_out add -A", 'git -C insider_out commit -q -m "insider trades (Form 4)"',
              "git -C insider_out push -q -f origin HEAD:insider"]:
        subprocess.run(c, shell=True, check=False)


if __name__ == "__main__":
    main()
