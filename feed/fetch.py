"""Market-data feed for AI 모의투자 리그. Runs inside GitHub Actions (full internet).

Modes
  python feed/fetch.py loop --minutes 350 --every 60   # live: quotes every minute, push to `data` branch
  python feed/fetch.py daily                            # daily history (2y) + news, once per run

Outputs (in ./out, pushed to the `data` branch):
  quotes.json      latest price per ticker incl. pre/post-market, timestamp, session
  bars5m.json      today's 5-minute closes per ticker (pre/post included)
  macro.json       USD/KRW, VIX, CNN Fear & Greed (now + history)
  history.csv.gz   daily closes, wide (date x ticker), ~2 years
  volume.csv.gz    daily volumes, wide
  news.json        recent headlines per ticker (Yahoo Finance)
"""
from __future__ import annotations
import zoneinfo
import argparse, datetime as dt, gzip, json, os, subprocess, sys, time
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from league.universe import all_tickers, EXTRA_NAMES, YF_TO_GICS, build_pools  # noqa: E402
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import alpaca  # noqa: E402  (feed/alpaca.py)
import extras  # noqa: E402  (feed/extras.py)

OUT = Path("out")
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
TICKERS = all_tickers()


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def session_label(ts: dt.datetime) -> str:
    import zoneinfo
    t = ts.astimezone(zoneinfo.ZoneInfo("America/New_York"))
    if t.weekday() >= 5:
        return "closed"
    m = t.hour * 60 + t.minute
    if 4 * 60 <= m < 9 * 60 + 30:
        return "pre"
    if 9 * 60 + 30 <= m < 16 * 60:
        return "regular"
    if 16 * 60 <= m < 20 * 60:
        return "post"
    return "closed"


def _quotes_chunk(tks, quotes, bars):
    try:
        df = yf.download(tks, period="1d", interval="5m", prepost=True, group_by="ticker",
                         auto_adjust=False, progress=False, threads=True)
    except Exception as e:
        print("quote chunk failed", e, flush=True); return
    for t in tks:
        try:
            sub = df[t] if isinstance(df.columns, pd.MultiIndex) else df
            c = sub["Close"].dropna()
        except KeyError:
            continue
        if c.empty:
            continue
        ts = c.index[-1].to_pydatetime()
        quotes[t] = {"px": round(float(c.iloc[-1]), 4), "time": ts.astimezone(dt.timezone.utc).isoformat(),
                     "session": session_label(ts)}
        bars[t] = [[i.astimezone(dt.timezone.utc).strftime("%H:%M"), round(float(v), 4)] for i, v in c.items()]


_LAST_BARS = {}
_LAST_YQ = {}


def fetch_quotes(n=0):
    """With Alpaca keys: every quote from Alpaca's real-time snapshots, Yahoo only for names Alpaca
    lacks, and 5-minute bars from Yahoo every 5th loop. Without keys: Yahoo for everything.
    """
    global _LAST_BARS
    if alpaca.enabled():
        quotes = alpaca.snapshots(TICKERS, session_label)
        miss = [t for t in TICKERS if t not in quotes and not t.startswith("^") and "=" not in t]
        global _LAST_YQ
        yq = {}
        if n % 5 == 0 or not _LAST_BARS:
            _LAST_YQ, _LAST_BARS = fetch_quotes_yahoo()
        else:
            for i in range(0, len(miss), 150):
                _quotes_chunk(miss[i:i + 150], yq, {})
        yq = {**_LAST_YQ, **yq}  # Yahoo's last pass (extended hours) stays in play between its refreshes
        for t, y in yq.items():
            # IEX (free plan) sees few extended-hours trades: keep whichever price is more recent
            if t not in quotes or y.get("time", "") > quotes[t].get("time", ""):
                quotes[t] = {**y, "src": "yahoo"}
        print("alpaca", sum(1 for v in quotes.values() if v.get("src") == "alpaca"),
              "yahoo", sum(1 for v in quotes.values() if v.get("src") == "yahoo"), flush=True)
        return quotes, _LAST_BARS
    return fetch_quotes_yahoo()


def fetch_quotes_yahoo():
    """Core names first (benchmarks, held positions), then the rest in chunks of 300; whatever came
    back empty is asked for once more. One huge request made Yahoo drop random names (even SPY)."""
    quotes, bars = {}, {}
    try:
        held = set(json.loads(Path("held.json").read_text()).get("tickers", []))
    except Exception:
        held = set()
    core = [t for t in TICKERS if t in held or t in ("SPY", "QQQ", "IEF", "GLD", "TLT", "SMH", "SCHD")]
    rest = [t for t in TICKERS if t not in set(core)]
    for i in range(0, len(core), 150):
        _quotes_chunk(core[i:i + 150], quotes, bars)
    for i in range(0, len(rest), 300):
        _quotes_chunk(rest[i:i + 300], quotes, bars)
    miss = [t for t in TICKERS if t not in quotes and not t.startswith("^") and "=" not in t]
    for i in range(0, len(miss), 150):
        _quotes_chunk(miss[i:i + 150], quotes, bars)
    return quotes, bars


def fetch_fear_greed():
    try:
        r = requests.get("https://production.dataviz.cnn.io/index/fearandgreed/graphdata/", headers=UA, timeout=20)
        j = r.json()
        hist = [[dt.datetime.utcfromtimestamp(p["x"] / 1000).strftime("%Y-%m-%d"), round(p["y"], 1)]
                for p in j.get("fear_and_greed_historical", {}).get("data", [])]
        fg = j.get("fear_and_greed", {})
        return {"now": round(fg.get("score", float("nan")), 1), "rating": fg.get("rating"),
                "time": fg.get("timestamp"), "history": hist}
    except Exception as e:  # keep the feed alive even if CNN changes
        return {"error": str(e)[:200]}


WIKI = {
    "sp500": "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
    "sp400": "https://en.wikipedia.org/wiki/List_of_S%26P_400_companies",
    "ndx": "https://en.wikipedia.org/wiki/Nasdaq-100",
    "sp600": "https://en.wikipedia.org/wiki/List_of_S%26P_600_companies",
    "r1000": "https://en.wikipedia.org/wiki/Russell_1000_Index",
}


def _col(df, *keys):
    for c in df.columns:
        cl = str(c).lower()
        if any(k in cl for k in keys):
            return c
    return None


def index_members():
    """ticker -> {name, sector (GICS), sub, index:[...]} from the Wikipedia constituent tables."""
    meta = {}
    for idx, url in WIKI.items():
        try:
            html = requests.get(url, headers=UA, timeout=30).text
            tables = [df for df in pd.read_html(StringIO(html)) if _col(df, "symbol", "ticker") is not None]
            tables.sort(key=len, reverse=True)
            print("index", idx, "tables", [len(x) for x in tables[:3]], flush=True)
            for df in tables[:1]:
                sym = _col(df, "symbol", "ticker")
                if len(df) < 90:
                    continue
                nm, sec, sub = _col(df, "security", "company"), _col(df, "gics sector", "sector"), _col(df, "sub-industry", "sub industry")
                for _, r in df.iterrows():
                    t = str(r[sym]).strip().replace(".", "-")
                    if not t or t == "nan" or len(t) > 6:
                        continue
                    m = meta.setdefault(t, {"index": []})
                    m["index"].append(idx)
                    if nm is not None and not m.get("name"): m["name"] = str(r[nm])
                    if sec is not None and not m.get("sector"): m["sector"] = str(r[sec])
                    if sub is not None and not m.get("sub"): m["sub"] = str(r[sub])
                break
        except Exception as e:
            print("index fetch failed", idx, e, flush=True)
    print("index members", len(meta), flush=True)
    return meta


UNIVERSE_SIZE = 3000  # 2,000 until 2026-12-09; widened for a bigger research sample
SYMDIR = ["https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqlisted.txt",
          "https://www.nasdaqtrader.com/dynamic/SymDir/otherlisted.txt"]
SKIP_WORDS = ("warrant", "unit", "right", "preferred", "depositary share", "notes due", "%", "acquisition corp")


def listed_stocks():
    """Every common stock on Nasdaq / NYSE / NYSE American from Nasdaq's public symbol directory
    (no ETFs, test issues, warrants, units, rights, preferreds or SPACs)."""
    out = []
    for url in SYMDIR:
        try:
            lines = requests.get(url, headers=UA, timeout=30).text.splitlines()
        except Exception as e:
            print("symbol directory failed", url, e, flush=True); continue
        head = lines[0].split("|")
        for ln in lines[1:]:
            r = dict(zip(head, ln.split("|")))
            sym = r.get("Symbol") or r.get("ACT Symbol") or ""
            name = (r.get("Security Name") or "").lower()
            if not sym or r.get("ETF") == "Y" or r.get("Test Issue") == "Y" or any(c in sym for c in "$.^="):
                continue
            if any(w in name for w in SKIP_WORDS):
                continue
            out.append(sym.replace(".", "-"))
    print("listed common stocks", len(out), flush=True)
    return sorted(set(out))


def top_by_dollar_volume(syms, keep):
    """Average daily dollar volume over the last month; returns the `keep` most traded."""
    dv = {}
    for i in range(0, len(syms), 800):
        chunk = syms[i:i + 800]
        try:
            df = yf.download(chunk, period="1mo", interval="1d", group_by="ticker", auto_adjust=False,
                             progress=False, threads=True)
        except Exception as e:
            print("dv chunk failed", e, flush=True); continue
        for t in chunk:
            try:
                sub = df[t]
                v = (sub["Close"] * sub["Volume"]).dropna()
                if len(v) >= 10:
                    dv[t] = float(v.mean())
            except Exception:
                pass
    ranked = sorted(dv, key=lambda t: -dv[t])
    print("dollar volume ranked", len(ranked), "keep", keep, flush=True)
    return ranked[:keep], ranked


FUND_KEYS = {
    "trailingPE": "per", "forwardPE": "fwdPer", "trailingEps": "eps", "forwardEps": "fwdEps",
    "priceToBook": "pbr", "pegRatio": "peg", "trailingPegRatio": "peg2", "revenueGrowth": "revGrowth",
    "earningsGrowth": "epsGrowth", "earningsQuarterlyGrowth": "epsGrowthQ", "profitMargins": "margin",
    "operatingMargins": "opMargin", "returnOnEquity": "roe", "freeCashflow": "fcf", "marketCap": "mcap",
    "debtToEquity": "debtToEq", "dividendYield": "divYield", "targetMeanPrice": "target",
    "recommendationKey": "rating", "payoutRatio": "payout", "dividendRate": "divRate", "exDividendDate": "exDivDate", "numberOfAnalystOpinions": "analysts", "sector": "sector", "industry": "industry",
    # short interest: exchange-reported (FINRA schedule, twice a month), relayed by Yahoo
    "shortPercentOfFloat": "shortPctFloat", "shortRatio": "shortDays", "sharesShort": "shortShares",
    "sharesShortPriorMonth": "shortSharesPrev", "dateShortInterest": "shortDate",
}


_FX = {}


def _fx_to_usd(cur):
    if cur not in _FX:
        try:
            _FX[cur] = float(yf.Ticker(f"{cur}USD=X").fast_info["last_price"])
        except Exception:
            _FX[cur] = None
    return _FX[cur]


def fetch_fundamentals():
    """Valuation, growth, quality and the next/last earnings (EPS estimate vs actual) per stock."""
    out = {}

    def one(t):
        try:
            tk = yf.Ticker(t)
            info = {}
            for i in range(3):  # Yahoo drops some parallel requests (401 crumb / 429): retry
                try:
                    info = tk.info or {}
                except Exception:
                    info = {}
                if info.get("quoteType") == "ETF" or info.get("marketCap"):
                    break
                time.sleep(2 * (i + 1))
            if info.get("quoteType") == "ETF":
                return
            row = {v: info.get(k) for k, v in FUND_KEYS.items() if info.get(k) is not None}
            row["name"] = info.get("shortName") or info.get("longName")
            if isinstance(row.get("shortDate"), (int, float)):
                row["shortDate"] = dt.datetime.fromtimestamp(row["shortDate"], dt.timezone.utc).date().isoformat()
            cur = info.get("financialCurrency")
            if cur:
                row["finCur"] = cur
            if row.get("fcf") and row.get("mcap"):
                fcf = row["fcf"]
                if cur and cur != "USD":  # statements in a local currency, market cap in USD
                    rate = _fx_to_usd(cur)
                    fcf = fcf * rate if rate else None
                    if fcf is not None:
                        row["fcfUsd"] = round(fcf)
                if fcf is not None:
                    row["fcfYield"] = round(fcf / row["mcap"] * 100, 2)
            try:
                ed = tk.get_earnings_dates(limit=6)
                if ed is not None and len(ed):
                    ed = ed.reset_index()
                    now = pd.Timestamp.now(tz=ed.iloc[:, 0].dt.tz)
                    fut = ed[ed.iloc[:, 0] > now]
                    past = ed[(ed.iloc[:, 0] <= now) & ed["Reported EPS"].notna()]
                    if len(fut):
                        r = fut.iloc[-1]
                        row["nextEarnings"] = r.iloc[0].isoformat()
                        if pd.notna(r.get("EPS Estimate")):
                            row["nextEpsEst"] = float(r["EPS Estimate"])
                    if len(past):
                        r = past.iloc[0]
                        row["lastEarnings"] = r.iloc[0].isoformat()
                        row["lastEpsEst"] = None if pd.isna(r.get("EPS Estimate")) else float(r["EPS Estimate"])
                        row["lastEpsAct"] = float(r["Reported EPS"])
                        if pd.notna(r.get("Surprise(%)")):
                            row["lastSurprisePct"] = float(r["Surprise(%)"])
            except Exception:
                pass
            out[t] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in row.items()}
        except Exception as e:
            out[t] = {"error": str(e)[:120]}

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(one, [t for t in TICKERS if not (t.startswith("^") or "=" in t)]))
    # names whose fetch failed today keep yesterday's numbers (marked stale) instead of vanishing
    prev = {}
    p = OUT / "fundamentals.json"
    if p.exists():
        try:
            prev = json.loads(p.read_text()).get("fundamentals", {})
        except Exception:
            prev = {}
    kept = 0
    for t in TICKERS:
        if (not out.get(t) or out[t].get("error") or not out[t].get("mcap")) and prev.get(t, {}).get("mcap"):
            out[t] = {**prev[t], "stale": True}; kept += 1
    print("fundamentals", len(out), "ok", sum(1 for v in out.values() if v.get("mcap")), "kept from previous", kept, flush=True)
    return out


def _q(df, row):
    """Last 8 quarterly values of an income-statement row, oldest first."""
    if df is None or row not in df.index:
        return []
    s = df.loc[row].dropna().sort_index().tail(8)
    return [[c.strftime("%Y-%m-%d"), float(v)] for c, v in s.items()]


def _get(fn, tries=3):
    """Yahoo answers some parallel calls with 401 'Invalid Crumb' and yfinance then returns an empty
    frame; retry those a few times with a pause."""
    for i in range(tries):
        try:
            v = fn()
        except Exception:
            v = None
        if v is not None and not (hasattr(v, "empty") and v.empty) and not (isinstance(v, (list, dict)) and not v):
            return v
        time.sleep(1.5 * (i + 1))
    return v


def fetch_research(stocks):
    """Deep history per stock: 8 quarters of EPS estimate vs actual, quarterly revenue / net income /
    EPS with year-over-year growth, 4 annual years, margin trend, analyst rating changes (90 days),
    EPS estimate revisions and growth estimates."""
    out = {}

    def one(t):
        try:
            tk = yf.Ticker(t)
            r = {}
            try:
                ed = _get(lambda: tk.get_earnings_dates(limit=12))
                if ed is not None and len(ed):
                    ed = ed.reset_index()
                    rows = []
                    for _, x in ed.iterrows():
                        if pd.isna(x.get("Reported EPS")):
                            continue
                        rows.append({"date": x.iloc[0].isoformat()[:10],
                                     "est": None if pd.isna(x.get("EPS Estimate")) else round(float(x["EPS Estimate"]), 4),
                                     "act": round(float(x["Reported EPS"]), 4),
                                     "surprisePct": None if pd.isna(x.get("Surprise(%)")) else round(float(x["Surprise(%)"]), 2)})
                    r["epsHistory"] = rows[:8]
            except Exception:
                pass
            try:
                qi = _get(lambda: tk.quarterly_income_stmt)
                rev, ni, eps = _q(qi, "Total Revenue"), _q(qi, "Net Income"), _q(qi, "Diluted EPS")
                gp, op = _q(qi, "Gross Profit"), _q(qi, "Operating Income")
                q = []
                for i, (d, v) in enumerate(rev):
                    row = {"q": d, "revenue": v}
                    if i >= 4 and rev[i - 4][1]:
                        row["revYoY"] = round((v / rev[i - 4][1] - 1) * 100, 1)
                    m = {x[0]: x[1] for x in ni}; e = {x[0]: x[1] for x in eps}
                    g = {x[0]: x[1] for x in gp}; o = {x[0]: x[1] for x in op}
                    if d in m: row["netIncome"] = m[d]; row["netMargin"] = round(m[d] / v * 100, 1) if v else None
                    if d in e: row["eps"] = e[d]
                    if d in g and v: row["grossMargin"] = round(g[d] / v * 100, 1)
                    if d in o and v: row["opMargin"] = round(o[d] / v * 100, 1)
                    q.append(row)
                r["quarters"] = q
            except Exception:
                pass
            try:
                ai = _get(lambda: tk.income_stmt)
                yrs = []
                for c in sorted(ai.columns)[-4:]:
                    rv = ai.at["Total Revenue", c] if "Total Revenue" in ai.index else None
                    n_ = ai.at["Net Income", c] if "Net Income" in ai.index else None
                    e_ = ai.at["Diluted EPS", c] if "Diluted EPS" in ai.index else None
                    yrs.append({"year": c.strftime("%Y"), "revenue": None if pd.isna(rv) else float(rv),
                                "netIncome": None if pd.isna(n_) else float(n_), "eps": None if pd.isna(e_) else float(e_)})
                r["annual"] = yrs
            except Exception:
                pass
            try:
                ud = _get(lambda: tk.upgrades_downgrades, 2)
                if ud is not None and len(ud):
                    ud = ud.reset_index()
                    cut = pd.Timestamp.now() - pd.Timedelta(days=90)
                    ud = ud[pd.to_datetime(ud.iloc[:, 0]).dt.tz_localize(None) >= cut].head(12)
                    r["ratingChanges"] = [{"date": str(x.iloc[0])[:10], "firm": x.get("Firm"), "to": x.get("ToGrade"),
                                           "from": x.get("FromGrade"), "action": x.get("Action"),
                                           "target": None if pd.isna(x.get("currentPriceTarget", float("nan"))) else float(x.get("currentPriceTarget")),
                                           "prevTarget": None if pd.isna(x.get("priorPriceTarget", float("nan"))) else float(x.get("priorPriceTarget"))}
                                          for _, x in ud.iterrows()]
            except Exception:
                pass
            try:
                et = _get(lambda: tk.eps_trend, 2)
                if et is not None and len(et):
                    r["epsTrend"] = {str(i): {k: (None if pd.isna(v) else round(float(v), 4)) for k, v in row.items()}
                                     for i, row in et.iterrows()}
            except Exception:
                pass
            try:
                ge = _get(lambda: tk.growth_estimates, 2)
                if ge is not None and len(ge):
                    r["growthEst"] = {str(i): {k: (None if pd.isna(v) else round(float(v), 4)) for k, v in row.items()}
                                      for i, row in ge.iterrows()}
            except Exception:
                pass
            out[t] = r
        except Exception as e:
            out[t] = {"error": str(e)[:120]}

    with ThreadPoolExecutor(3) as ex:
        list(ex.map(one, stocks))
    # keep yesterday's fields for names whose fetch failed today
    prev = {}
    p = OUT / "research.json"
    if p.exists():
        try:
            prev = json.loads(p.read_text()).get("research", {})
        except Exception:
            prev = {}
    kept = 0
    for t, r in out.items():
        for k, v in (prev.get(t) or {}).items():
            if not r.get(k) and v:
                r[k] = v; kept += 1
    print("research", len(out), "with quarters", sum(1 for r in out.values() if r.get("quarters")), "fields kept from previous", kept, flush=True)
    return out


def write(name, obj):
    OUT.mkdir(exist_ok=True)
    (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))


def push(msg, branch="data"):
    """Commit ./out to an orphan branch (`data` live, `daily` history), replacing its single commit (keeps the repo small)."""
    if os.environ.get("NO_PUSH"):
        return
    cmds = [
        f"git -C out init -q -b {branch} 2>/dev/null || true",
        'git -C out config user.name "league-feed"', 'git -C out config user.email "feed@users.noreply.github.com"',
        f"git -C out remote add origin https://x-access-token:{os.environ['GITHUB_TOKEN']}@github.com/{os.environ['GITHUB_REPOSITORY']}.git 2>/dev/null || true",
        "git -C out add -A", f'git -C out commit -q --amend -m "{msg}" 2>/dev/null || git -C out commit -q -m "{msg}"',
        f"git -C out push -q -f origin HEAD:{branch}",
    ]
    for c in cmds:
        subprocess.run(c, shell=True, check=False)


def ensure_out(branch="data"):
    """Start from the current branch contents so files not rewritten this run survive."""
    if (OUT / ".git").exists() or os.environ.get("NO_PUSH"):
        OUT.mkdir(exist_ok=True)
        return
    url = f"https://x-access-token:{os.environ['GITHUB_TOKEN']}@github.com/{os.environ['GITHUB_REPOSITORY']}.git"
    r = subprocess.run(f"git clone -q --depth 1 -b {branch} {url} out", shell=True)
    if r.returncode != 0:
        OUT.mkdir(exist_ok=True)


def macro_update(fg=None):
    m = {}
    p = OUT / "macro.json"
    if p.exists():
        m = json.loads(p.read_text())
    try:
        fx = yf.Ticker("KRW=X").fast_info
        m["usdkrw"] = round(float(fx["last_price"]), 3)
        vix = yf.Ticker("^VIX").fast_info
        m["vix"] = round(float(vix["last_price"]), 2)
    except Exception as e:
        m["fx_error"] = str(e)[:200]
    if fg is not None:
        m["fear_greed"] = fg
    m["updated"] = now_iso()
    write("macro.json", m)


def refresh_universe():
    """Live loop: take the ticker list from universe.json on the `daily` branch."""
    global TICKERS
    try:
        r = requests.get(f"https://raw.githubusercontent.com/{os.environ.get('GITHUB_REPOSITORY')}/daily/universe.json", timeout=30)
        if r.ok:
            TICKERS = sorted(set(TICKERS) | set(all_tickers()) | set(r.json().get("meta", {})))  # never shrink
        try:
            TICKERS = sorted(set(TICKERS) | set(json.loads(Path("held.json").read_text()).get("tickers", [])))
        except Exception:
            pass
    except Exception as e:
        print("universe refresh failed", e, flush=True)
    print("tickers", len(TICKERS), flush=True)


# ---- League step in the loop (rule-based investors, every 5 minutes) --------------------------------
LC = Path("lc")
_LC_AT = [0.0]
_STEPS = [0]
RAW = "https://raw.githubusercontent.com/{repo}/{branch}/{path}"
DAILY_FILES = ["universe.json", "fundamentals.json", "news.json", "dividends.json", "fred.json",
               "earnings_calendar.json", "dossiers.json", "fear_greed.json"]


def _raw(path, branch):
    r = requests.get(RAW.format(repo=os.environ.get("GITHUB_REPOSITORY"), branch=branch, path=path), timeout=60)
    return r.content if r.ok else None


def refresh_league_cache():
    LC.mkdir(exist_ok=True)
    got = set()
    for f in DAILY_FILES:
        b = _raw(f, "daily")
        if b:
            (LC / f).write_bytes(b)
            got.add(f)
    if "dossiers.json" not in got:  # until the daily branch has its own: the copy Claude committed to main
        b = _raw("data/dossiers.json", "main")
        if b:
            (LC / "dossiers.json").write_bytes(b)
    for f in ("history.csv", "volume.csv"):
        b = _raw(f + ".gz", "daily")
        if b:
            (LC / f).write_bytes(gzip.decompress(b))
    _LC_AT[0] = time.time()
    print("league cache refreshed", flush=True)


def _gh_put(path, content: bytes, branch, msg):
    import base64
    api = f"https://api.github.com/repos/{os.environ.get('GITHUB_REPOSITORY')}/contents/{path}"
    h = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}
    sha = (requests.get(api, params={"ref": branch}, headers=h, timeout=30).json() or {}).get("sha")
    body = {"message": msg, "content": base64.b64encode(content).decode(), "branch": branch}
    if sha:
        body["sha"] = sha
    r = requests.put(api, json=body, headers=h, timeout=60)
    return r.status_code


def league_step():
    """One public league step. The state lives in out/league.json (pushed with the quotes) and is backed
    up to the `league` branch every hour. If it is missing, it is restored from that backup; if that is
    missing too, the step does nothing (it never starts a fresh league on its own)."""
    if session_label(dt.datetime.now(dt.timezone.utc)) == "closed":
        return
    st = OUT / "league.json"
    if not st.exists():
        b = _raw("league.json", "league")
        if not b:
            print("league: no state, skipped", flush=True)
            return
        st.write_bytes(b)
    if time.time() - _LC_AT[0] > 3600 or not (LC / "history.csv").exists():
        refresh_league_cache()
    for f in ("quotes.json", "bars5m.json", "macro.json"):
        if (OUT / f).exists():
            (LC / f).write_bytes((OUT / f).read_bytes())
    r = subprocess.run([sys.executable, "-m", "league.live_run", "--state", str(st), "--feed", str(LC),
                        "--research", str(LC / "dossiers.json"), "--companies", "data/companies.json",
                        "--pids", "public", "--commit"], capture_output=True, text=True, timeout=280)
    out = (r.stdout or "").strip().splitlines()
    print("league:", " | ".join(x for x in out if x.startswith(("trades", "COMMITTED", "NO FRESH", "session", "deposit", "dividends")))[:300],
          ("ERR " + r.stderr[-400:]) if r.returncode else "", flush=True)
    _STEPS[0] += 1
    if _STEPS[0] % 12 == 1 and st.exists():
        print("league backup", _gh_put("league.json", st.read_bytes(), "league", f"league backup {now_iso()}"), flush=True)


def loop(minutes, every):
    refresh_universe()
    ensure_out()
    end = time.time() + minutes * 60
    n = 0
    while time.time() < end:
        t0 = time.time()
        try:
            q, b = fetch_quotes(n)
            write("quotes.json", {"updated": now_iso(), "quotes": q})
            write("bars5m.json", {"updated": now_iso(), "bars": b})
            macro_update(fetch_fear_greed() if n % 15 == 0 else None)
            push(f"quotes {now_iso()}")
            print(now_iso(), len(q), "quotes", flush=True)
        except Exception as e:
            print("loop error:", e, flush=True)
        if n % 10 == 2:  # rule investors trade every 10 minutes (quotes stay every minute)
            try:
                league_step()
            except Exception as e:
                print("league step error:", e, flush=True)
        n += 1
        if n % 60 == 0:
            refresh_universe()
            _daily_watchdog()
        time.sleep(max(5, every - (time.time() - t0)))
    # GitHub's own cron often skips runs: if the US session (pre, regular or after-hours) is still
    # open, start the next loop ourselves so quotes and trades never stop mid-session
    if session_label(dt.datetime.now(dt.timezone.utc)) != "closed":
        print("chain next feed-live:", _dispatch("feed-live.yml", {"minutes": "340"}), flush=True)


_DAILY_ASKED = [False]


def _dispatch(workflow, inputs=None):
    repo, tok = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not (repo and tok):
        return "no token"
    r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches",
                      headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                      json={"ref": "main", **({"inputs": inputs} if inputs else {})}, timeout=30)
    return r.status_code


def _daily_watchdog():
    """Research (scores, stars) is rebuilt by feed-daily. Its cron is unreliable, so if the daily branch
    is more than 20 hours old, ask for a run (once per loop)."""
    if _DAILY_ASKED[0]:
        return
    try:
        repo = os.environ.get("GITHUB_REPOSITORY")
        r = requests.get(f"https://api.github.com/repos/{repo}/commits/daily",
                         headers={"Authorization": f"Bearer {os.environ.get('GITHUB_TOKEN')}"}, timeout=30).json()
        when = dt.datetime.fromisoformat(r["commit"]["committer"]["date"].replace("Z", "+00:00"))
        if (dt.datetime.now(dt.timezone.utc) - when).total_seconds() > 20 * 3600:
            _DAILY_ASKED[0] = True
            print("daily is stale, dispatch feed-daily:", _dispatch("feed-daily.yml"), flush=True)
    except Exception as e:
        print("daily watchdog error:", e, flush=True)


def dividend_stats(fund):
    """For dividend payers: years of consecutive annual dividend growth (complete years, up to 10),
    5-year dividend CAGR, and last-4 vs previous-4 payments (a cut shows up here). Added to fundamentals."""
    cands = [t for t, f_ in fund.items() if (f_.get("divYield") or 0) >= 1.0]
    if not cands:
        return
    df = yf.download(cands, period="11y", interval="1d", group_by="ticker", auto_adjust=False,
                     progress=False, threads=True, actions=True)
    this_year = dt.date.today().year
    for t in cands:
        try:
            d = df[t]["Dividends"]; d = d[d > 0]
        except KeyError:
            continue
        if len(d) < 2:
            continue
        yearly = d.groupby(d.index.year).sum()
        yrs = [y for y in yearly.index if y < this_year]
        streak = 0
        for a, b in zip(reversed(yrs[:-1]), reversed(yrs[1:])):
            if yearly[b] > yearly[a] * 1.001:
                streak += 1
            else:
                break
        f_ = fund[t]
        f_["divGrowthYears"] = streak
        f_["divYearsPaid"] = len(yrs)
        if len(yrs) >= 6 and yearly[yrs[-6]] > 0:
            f_["divCagr5"] = round(((yearly[yrs[-1]] / yearly[yrs[-6]]) ** 0.2 - 1) * 100, 2)
        vals = list(d.values)
        if len(vals) >= 8:
            f_["divLast4"] = round(float(sum(vals[-4:])), 4)
            f_["divPrev4"] = round(float(sum(vals[-8:-4])), 4)


def daily():
    global TICKERS
    ensure_out("daily")
    idx = index_members()  # S&P 500/400/600, Nasdaq-100, Russell 1000: GICS sector tags
    listed = listed_stocks()
    top, ranked = top_by_dollar_volume(listed, UNIVERSE_SIZE)
    within = set(ranked[:int(UNIVERSE_SIZE * 1.5)])
    try:  # last universe: names still reasonably traded stay (held positions keep their quotes)
        old = json.loads((OUT / "universe.json").read_text()).get("meta", {})
    except Exception:
        old = {}
    try:
        held = set(json.loads(Path("held.json").read_text()).get("tickers", []))
    except Exception:
        held = set()
    pick = held | set(top) | {t for t, m in idx.items() if "sp500" in m["index"]} | set(EXTRA_NAMES) \
        | {t for t in old if t in within}
    meta = {}
    for t in pick:
        m = dict(idx.get(t) or {"index": []})
        if t in EXTRA_NAMES and "extra" not in m["index"]:
            m["index"] = m["index"] + ["extra"]
        if not m["index"]:
            m["index"] = ["listed"]
        meta[t] = m
    TICKERS = sorted(set(all_tickers()) | set(meta))
    fund = fetch_fundamentals()
    for t in list(meta):
        f_ = fund.get(t) or {}
        if not f_ or f_.get("error") or not f_.get("mcap"):
            meta.pop(t)  # no data: delisted, renamed or not yet trading
            continue
        m = meta[t]
        m["mcap"] = f_["mcap"]
        if f_.get("divYield"):
            m["divYield"] = f_["divYield"]
        m.setdefault("name", f_.get("name") or t)
        m.setdefault("sector", YF_TO_GICS.get(f_.get("sector") or "", f_.get("sector")))
        m.setdefault("sub", f_.get("industry"))
    pools = build_pools(meta)
    write("universe.json", {"updated": now_iso(), "meta": meta, "pools": pools})
    print("universe", len(meta), {k: len(v) for k, v in pools.items()}, flush=True)
    TICKERS = sorted(set(all_tickers()) | set(meta))
    stocks = [t for t in TICKERS if t in fund and not fund[t].get("error")]
    df = yf.download(TICKERS, period="6y", interval="1d", group_by="ticker", auto_adjust=True,
                     progress=False, threads=True, actions=True)
    closes = pd.DataFrame({t: df[t]["Close"] for t in TICKERS if t in df.columns.get_level_values(0)})
    # Yahoo sometimes rate-limits a whole batch (12/11: 887 failed, SPY included). Retry the empty
    # columns in small chunks, then fall back to the previous daily's columns so nothing goes blank.
    _lv = df.columns.get_level_values(0)
    def _empty(t):
        return t not in closes.columns or closes[t].dropna().empty
    miss = [t for t in TICKERS if _empty(t)]
    if miss:
        print("history empty", len(miss), "-> retry", flush=True)
        for i in range(0, len(miss), 80):
            ch = miss[i:i + 80]
            try:
                time.sleep(8)
                d2 = yf.download(ch, period="6y", interval="1d", group_by="ticker", auto_adjust=True,
                                 progress=False, threads=False, actions=True)
            except Exception as e:
                print("retry fail", e, flush=True); continue
            for t in ch:
                if t in d2.columns.get_level_values(0) and not d2[t]["Close"].dropna().empty:
                    closes[t] = d2[t]["Close"]
                    df = df.drop(columns=t, level=0, errors="ignore") if t in df.columns.get_level_values(0) else df
                    df = pd.concat([df, d2[[t]]], axis=1)
        miss = [t for t in TICKERS if _empty(t)]
        print("history still empty after retry", len(miss), miss[:20], flush=True)
    _prev_hist = None
    if miss:
        try:
            _b = _raw("history.csv.gz", "daily")
            if _b:
                import io as _io
                _prev_hist = pd.read_csv(_io.BytesIO(gzip.decompress(_b)), index_col=0)
                _prev_hist.index = pd.to_datetime(_prev_hist.index)
        except Exception as e:
            print("prev history unavailable", e, flush=True)
    if _prev_hist is not None:
        kept = 0
        for t in miss:
            if t in _prev_hist.columns and not _prev_hist[t].dropna().empty:
                closes[t] = _prev_hist[t].reindex(closes.index.union(_prev_hist.index)).reindex(closes.index); kept += 1
        print("history filled from previous daily", kept, flush=True)
    if "SPY" in closes.columns and closes["SPY"].dropna().empty:
        raise SystemExit("SPY history empty -- refusing to publish a broken history.csv")
    # 12/16, 12/18: columns were filled but the LAST day was missing for most names (Yahoo served a
    # stale bar). Re-ask those names for a short window and patch the recent rows.
    if len(closes.index):
        n = max(1, len([t for t in TICKERS if t in closes.columns]))
        cov = closes.notna().sum(axis=1) / n
        # drop junk trailing rows (weekend bar for a handful of names)
        while len(cov) and cov.iloc[-1] < 0.05:
            print("dropping sparse row", closes.index[-1].date(), int(cov.iloc[-1] * n), flush=True)
            closes = closes.iloc[:-1]; cov = cov.iloc[:-1]
        last = closes.index.max()
        recent = [d for d in closes.index[-3:] if cov.loc[d] < 0.9]
        lack = sorted({t for d in recent for t in TICKERS if t in closes.columns and pd.isna(closes.at[d, t]) and not closes[t].dropna().empty})
        if lack:
            print("recent rows", [str(d.date()) for d in recent], "missing", len(lack), "-> short retry", flush=True)
            fixed = 0
            for i in range(0, len(lack), 100):
                ch = lack[i:i + 100]
                try:
                    time.sleep(6)
                    d3 = yf.download(ch, period="1mo", interval="1d", group_by="ticker", auto_adjust=True,
                                     progress=False, threads=False)
                except Exception as e:
                    print("short retry fail", e, flush=True); continue
                for t in ch:
                    if t in d3.columns.get_level_values(0):
                        s = d3[t]["Close"].dropna()
                        idx = s.index.intersection(closes.index)
                        if len(idx):
                            closes.loc[idx, t] = s.loc[idx]
                            if not pd.isna(closes.at[last, t]):
                                fixed += 1
            print("last day patched", fixed, "of", len(lack), flush=True)
        # 12/23: a daily run that finished mid-session wrote today's unfinished bar as a close and
        # left 12/22 nearly empty. Never keep today's row before the close.
        _et = dt.datetime.now(zoneinfo.ZoneInfo("America/New_York"))
        if len(closes.index) and closes.index[-1].date() >= _et.date() and (_et.hour, _et.minute) < (16, 20):
            print("dropping unfinished today row", closes.index[-1].date(), flush=True)
            closes = closes.iloc[:-1]
        # Still thin? fill the last rows from Alpaca daily bars (IEX close) so the league never trades on a hole.
        if len(closes.index) and alpaca.enabled():
            n = max(1, len([t for t in TICKERS if t in closes.columns]))
            for d in list(closes.index[-3:]):
                c = closes.loc[d].notna().sum() / n
                if c >= 0.9:
                    continue
                need = [t for t in TICKERS if t in closes.columns and pd.isna(closes.at[d, t])]
                bars = alpaca.daily_closes(need, d.strftime("%Y-%m-%d"))
                for t, v in bars.items():
                    closes.at[d, t] = v
                print("alpaca filled", d.date(), len(bars), "of", len(need), flush=True)
    divs = {}
    for t in TICKERS:
        if t in df.columns.get_level_values(0) and "Dividends" in df[t].columns:
            d = df[t]["Dividends"]; d = d[d > 0]
            if len(d):
                divs[t] = [[i.strftime("%Y-%m-%d"), round(float(v), 6)] for i, v in d.items()]
    write("dividends.json", {"updated": now_iso(), "dividends": divs})
    dividend_stats(fund)
    vols = pd.DataFrame({t: df[t]["Volume"] for t in TICKERS if t in df.columns.get_level_values(0)})
    closes.index = closes.index.strftime("%Y-%m-%d"); vols.index = vols.index.strftime("%Y-%m-%d")
    OUT.mkdir(exist_ok=True)
    with gzip.open(OUT / "history.csv.gz", "wt") as fh:
        closes.round(4).to_csv(fh)
    with gzip.open(OUT / "volume.csv.gz", "wt") as fh:
        vols.to_csv(fh)
    news = {}

    def one_news(t):
        try:
            items = yf.Ticker(t).news or []
        except Exception:
            items = []
        rows = []
        for it in items[:6]:
            c = it.get("content", it)
            rows.append({"title": c.get("title"), "publisher": (c.get("provider") or {}).get("displayName") or c.get("publisher"),
                         "time": c.get("pubDate") or c.get("providerPublishTime"),
                         "url": (c.get("canonicalUrl") or {}).get("url") or c.get("link")})
        if rows:
            news[t] = rows

    with ThreadPoolExecutor(8) as ex:
        list(ex.map(one_news, [t for t in TICKERS if not (t.startswith("^") or "=" in t)]))
    if alpaca.enabled():  # Benzinga headlines from Alpaca first, Yahoo's after them
        try:
            an = alpaca.news(TICKERS)
            for t, rows in an.items():
                seen = {r["title"] for r in rows}
                news[t] = (rows + [r for r in news.get(t, []) if r.get("title") not in seen])[:10]
            print("alpaca news for", len(an), "tickers", flush=True)
        except Exception as e:
            print("alpaca news failed", e, flush=True)
    write("news.json", {"updated": now_iso(), "news": news})
    fr = extras.fred()
    if fr:
        write("fred.json", {"updated": now_iso(), "fred": fr})
    ec = extras.finnhub_earnings(TICKERS)
    if ec is not None:
        write("earnings_calendar.json", {"updated": now_iso(), "earnings": ec})
    write("fundamentals.json", {"updated": now_iso(), "fundamentals": fund})
    res = fetch_research(stocks)
    write("research.json", {"updated": now_iso(), "research": res})
    try:  # the scored dossiers the live league step uses (stars, company analysis)
        from league.research import build, slim
        try:  # insider trades from the `insider` branch (feed/insider.py, SEC Form 4)
            ins = json.loads(_raw("insider.json", "insider") or b"{}").get("tickers")
        except Exception:
            ins = None
        dos = build(fund, res, closes, vols, ins)
        write("dossiers.json", {"updated": now_iso(), "dossiers": {t: slim(d) for t, d in dos.items()}})
        print("dossiers", len(dos), flush=True)
    except Exception as e:
        print("dossier build failed", e, flush=True)
    write("fear_greed.json", fetch_fear_greed())
    push(f"daily {now_iso()}", "daily")
    print("daily done", closes.shape, len(news), "news tickers")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["loop", "daily", "once", "extras"])
    ap.add_argument("--minutes", type=int, default=350)
    ap.add_argument("--every", type=int, default=60)
    a = ap.parse_args()
    if a.mode == "daily":
        daily()
    elif a.mode == "extras":  # quick check of FRED / Finnhub keys, pushed to the daily branch
        ensure_out("daily")
        fr = extras.fred()
        print("fred", fr, flush=True)
        if fr:
            write("fred.json", {"updated": now_iso(), "fred": fr})
        ec = extras.finnhub_earnings(all_tickers())
        print("finnhub earnings", None if ec is None else len(ec), flush=True)
        if ec is not None:
            write("earnings_calendar.json", {"updated": now_iso(), "earnings": ec})
        push(f"extras {now_iso()}", "daily")
    elif a.mode == "once":
        loop(0.01, 1)
    else:
        loop(a.minutes, a.every)
