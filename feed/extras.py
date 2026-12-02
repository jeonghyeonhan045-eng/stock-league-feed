"""Optional free data sources, each used only when its key is in the repository secrets.
FRED (FRED_KEY): US rates and macro.  Finnhub (FINNHUB_KEY): earnings calendar for the next two weeks."""
import datetime as dt
import os

import requests


def fred():
    key = os.environ.get("FRED_KEY")
    if not key:
        return None
    series = {"DGS10": "us10y", "DGS2": "us2y", "DFF": "fedFunds", "T10Y2Y": "curve10y2y", "UNRATE": "unemployment",
              "CPIAUCSL": "cpiIndex", "BAMLH0A0HYM2": "hySpread"}
    out = {}
    for sid, name in series.items():
        try:
            js = requests.get("https://api.stlouisfed.org/fred/series/observations", timeout=30,
                              params={"series_id": sid, "api_key": key, "file_type": "json", "sort_order": "desc", "limit": 14}).json()
            obs = [o for o in js.get("observations", []) if o.get("value") not in (".", None)]
            if obs:
                out[name] = {"value": float(obs[0]["value"]), "date": obs[0]["date"]}
                if name == "cpiIndex" and len(obs) >= 13:
                    out["cpiYoY"] = {"value": round((float(obs[0]["value"]) / float(obs[12]["value"]) - 1) * 100, 2), "date": obs[0]["date"]}
        except Exception as e:
            print("fred failed", sid, e, flush=True)
    return out


def finnhub_earnings(tickers):
    key = os.environ.get("FINNHUB_KEY")
    if not key:
        return None
    today = dt.date.today()
    try:
        js = requests.get("https://finnhub.io/api/v1/calendar/earnings", timeout=30,
                          params={"from": today.isoformat(), "to": (today + dt.timedelta(days=14)).isoformat(), "token": key}).json()
    except Exception as e:
        print("finnhub failed", e, flush=True)
        return None
    keep = set(tickers)
    out = {}
    for e in js.get("earningsCalendar", []):
        t = (e.get("symbol") or "").replace(".", "-")
        if t in keep:
            out[t] = {"date": e.get("date"), "hour": e.get("hour"), "epsEst": e.get("epsEstimate"), "revEst": e.get("revenueEstimate")}
    return out
