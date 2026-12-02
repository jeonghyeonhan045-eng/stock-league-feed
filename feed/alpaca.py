"""Alpaca market data (free plan: real-time IEX trades/quotes, news). Used only when the
ALPACA_KEY / ALPACA_SECRET repository secrets exist; otherwise the feed stays on Yahoo."""
import datetime as dt
import os

import requests

BASE = "https://data.alpaca.markets"
KEY, SECRET = os.environ.get("ALPACA_KEY"), os.environ.get("ALPACA_SECRET")
FEED = os.environ.get("ALPACA_FEED", "iex")  # "sip" needs a paid plan


def enabled():
    return bool(KEY and SECRET)


def _get(path, params):
    r = requests.get(BASE + path, params=params, timeout=30,
                     headers={"APCA-API-KEY-ID": KEY, "APCA-API-SECRET-KEY": SECRET})
    r.raise_for_status()
    return r.json()


def snapshots(symbols, session_label):
    """ticker -> {px, time, session, prevClose, dayVol, src}. Symbols Alpaca does not know are skipped."""
    out = {}
    syms = [s for s in symbols if not s.startswith("^") and "=" not in s]
    for i in range(0, len(syms), 200):
        chunk = syms[i:i + 200]
        try:
            js = _get("/v2/stocks/snapshots", {"symbols": ",".join(s.replace("-", ".") for s in chunk), "feed": FEED})
        except Exception as e:
            print("alpaca snapshot chunk failed", str(e)[:120], flush=True)
            continue
        for sym, s in (js or {}).items():
            tr = (s or {}).get("latestTrade") or {}
            if not tr.get("p") or not tr.get("t"):
                continue
            ts = dt.datetime.fromisoformat(tr["t"].replace("Z", "+00:00")[:26] + "+00:00" if "." in tr["t"] else tr["t"].replace("Z", "+00:00"))
            t = sym.replace(".", "-")
            out[t] = {"px": round(float(tr["p"]), 4), "time": ts.astimezone(dt.timezone.utc).isoformat(),
                      "session": session_label(ts), "src": "alpaca"}
            pdb, db = (s.get("prevDailyBar") or {}), (s.get("dailyBar") or {})
            if pdb.get("c"):
                out[t]["prevClose"] = pdb["c"]
            if db.get("v"):
                out[t]["dayVol"] = db["v"]
    return out


def news(symbols, days=3, limit_total=3000):
    """ticker -> [{title, url, source, time}] from Alpaca's news API (Benzinga), last `days` days."""
    out = {}
    start = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    syms = [s.replace("-", ".") for s in symbols if not s.startswith("^") and "=" not in s]
    n = 0
    for i in range(0, len(syms), 50):
        token = None
        while n < limit_total:
            p = {"symbols": ",".join(syms[i:i + 50]), "start": start, "limit": 50, "sort": "desc"}
            if token:
                p["page_token"] = token
            try:
                js = _get("/v1beta1/news", p)
            except Exception as e:
                print("alpaca news failed", str(e)[:120], flush=True)
                break
            for a in js.get("news", []):
                n += 1
                row = {"title": a.get("headline"), "url": a.get("url"), "source": a.get("source") or "benzinga",
                       "time": a.get("created_at"), "src": "alpaca"}
                for sym in a.get("symbols", []):
                    t = sym.replace(".", "-")
                    if len(out.setdefault(t, [])) < 8:
                        out[t].append(row)
            token = js.get("next_page_token")
            if not token:
                break
    return out
