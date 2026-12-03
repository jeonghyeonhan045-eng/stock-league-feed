"""Investor roster, candidate universes and benchmark ETFs."""

SECTORS = {
    "tech": {"etf": "XLK", "names": ["MSFT", "AAPL", "GOOGL", "META", "AMZN", "ORCL", "CRM", "NOW", "ADBE", "PANW", "CRWD", "NFLX", "SHOP", "UBER"]},
    "semis": {"etf": "SOXX", "names": ["NVDA", "AVGO", "AMD", "TSM", "MU", "ASML", "AMAT", "LRCX", "KLAC", "QCOM", "MRVL", "ARM", "INTC", "TXN"]},
    "health": {"etf": "XLV", "names": ["LLY", "UNH", "JNJ", "ABBV", "MRK", "PFE", "TMO", "ISRG", "ABT", "AMGN", "VRTX", "REGN", "BSX", "DHR"]},
    "fin": {"etf": "XLF", "names": ["JPM", "BAC", "WFC", "GS", "MS", "V", "MA", "AXP", "BLK", "SCHW", "BRK-B", "CB", "PGR", "ICE"]},
    "energy": {"etf": "XLE", "names": ["XOM", "CVX", "COP", "EOG", "SLB", "PSX", "MPC", "OXY", "CCJ", "FCX", "NEM", "LIN", "VST", "CEG"]},
    "consumer": {"etf": "XLY", "names": ["AMZN", "TSLA", "HD", "MCD", "NKE", "SBUX", "BKNG", "TJX", "COST", "WMT", "PG", "KO", "PEP", "CMG"]},
    "industrial": {"etf": "XLI", "names": ["GE", "RTX", "LMT", "NOC", "BA", "CAT", "DE", "HON", "ETN", "GEV", "UNP", "UPS", "PH", "PWR"]},
    "reit": {"etf": "XLRE", "names": ["PLD", "AMT", "EQIX", "DLR", "O", "SPG", "WELL", "PSA", "NEE", "DUK", "SO", "AEP", "SRE", "CCI"]},
}

STYLE = {
    "balanced": ["AAPL", "MSFT", "GOOGL", "AMZN", "NVDA", "JPM", "LLY", "COST", "XOM", "V", "UNH", "HD", "BRK-B", "PG"],
    "aggressive": ["NVDA", "AVGO", "AMD", "PLTR", "TSLA", "META", "APP", "CRWD", "MU", "ANET", "VST", "COIN", "HOOD", "SMCI", "TQQQ", "SOXL"],
    "defensive": ["SCHD", "VIG", "JNJ", "PG", "KO", "PEP", "IEF", "TLT", "GLD", "XLU"],
    "value": ["BRK-B", "JPM", "CVX", "XOM", "PFE", "VZ", "CMCSA", "BAC", "MO", "KHC", "GM", "C", "INTC", "CVS", "T", "WFC"],
    "contrarian": ["NKE", "PFE", "INTC", "BA", "UNH", "TGT", "EL", "DIS", "PYPL", "SBUX", "CVS", "MRNA", "LULU", "ADBE", "CRM", "MRK"],
    "smallcap": ["PL", "RKLB", "ASTS", "IONQ", "OKLO", "HIMS", "SOFI", "DUOL", "TOST", "ELF", "AFRM", "RDDT", "S", "PATH", "U"],
    "dividend": ["JNJ", "PG", "KO", "PEP", "ABBV", "XOM", "CVX", "VZ", "MO", "PM", "O", "HD", "MCD", "TXN",
                 "MRK", "LMT", "UPS", "KMB", "CL", "PFE", "IBM", "CSCO", "USB", "PNC", "NEE", "DUK", "SO", "SCHD"],
    "claude": ["SPY", "QQQ", "IEF", "GLD", "XLK", "XLV", "XLF", "XLE", "SMH"],
}

# Recent large IPOs: quotes, fundamentals and research dossiers are fetched; only the
# discretionary investors (claude, pure_a, pure_b) may trade them until they have enough history.
WATCH = ["SPCX", "ANT"]

BENCH = "SPY"
EXTRA = ["QQQ", "^VIX", "KRW=X"]


def all_tickers() -> list[str]:
    s = {BENCH} | set(EXTRA) | set(WATCH)
    if WIDE:
        s |= set(WIDE.get("meta") or {})
    for v in STYLE.values():
        s |= set(v)
    for v in SECTORS.values():
        s |= set(v["names"]) | {v["etf"]}
    from .strategies import ADJACENT
    for v in ADJACENT.values():
        s |= set(v)
    return sorted(s)


DISCRETIONARY = ["pure_a", "claude_pick", "claude_value", "claude_growth", "claude_event"]  # live-only, skipped in rule backtests
ROSTER = (DISCRETIONARY + ["balanced", "aggressive", "defensive", "value", "contrarian", "smallcap", "dividend", "stars", "claude"]
          + list(SECTORS) + ["spy", "me", "clone_hold", "clone_swing", "clone_reset"])


# ---- Wide universe -------------------------------------------------------------------------
# The daily feed builds universe.json (S&P 500 + S&P MidCap 400 + Nasdaq-100 + EXTRA_NAMES), with
# GICS sector, sub-industry and market cap per name, and assigns each investor a candidate pool.
# When that file is present, the static lists above are extended with those pools; without it
# (old backtests) the static lists are used as they are.
EXTRA_NAMES = [
    # popular growth and small/mid caps that are often outside the big indexes, and recent IPOs
    "BE", "PL", "RKLB", "ASTS", "IONQ", "RGTI", "QBTS", "OKLO", "SMR", "NNE", "LUNR", "ACHR", "JOBY", "HIMS",
    "SOFI", "HOOD", "COIN", "MSTR", "PLTR", "APP", "RDDT", "DUOL", "TOST", "ELF", "AFRM", "S", "PATH", "U",
    "NBIS", "CRWV", "CRCL", "FIG", "KLAR", "CIFR", "IREN", "APLD", "WULF", "TEM", "SOUN", "BBAI", "UPST",
    "CELH", "CAVA", "ONON", "BIRK", "ARM", "TSM", "ASML", "SHOP", "SE", "MELI", "NU", "BABA", "PDD", "JD",
    "SNOW", "NET", "MDB", "ZS", "TEAM", "DDOG", "CRWD", "NVO", "AZN", "SAP", "SONY", "TM", "UBER", "SPOT",
    "RIVN", "LCID", "NIO", "XPEV", "LI", "GRAB", "CPNG", "RBLX", "TTD", "ROKU", "PINS", "SNAP", "DKNG",
    "MRNA", "CRSP", "VKTX", "RXRX", "ALAB", "CRDO", "VRT", "ANET", "SMCI", "MP", "UUUU", "LEU", "GEV",
    "SPCX", "ANT", "ZETA", "SNDK", "CRWV", "OKLO", "RKLB", "IONQ",
]

GICS_TO_SECTOR = {
    "Information Technology": "tech", "Communication Services": "tech", "Health Care": "health",
    "Financials": "fin", "Energy": "energy", "Materials": "energy", "Utilities": "reit",
    "Real Estate": "reit", "Consumer Discretionary": "consumer", "Consumer Staples": "consumer",
    "Industrials": "industrial",
}
YF_TO_GICS = {  # Yahoo's sector names for names that are not in an index
    "Technology": "Information Technology", "Communication Services": "Communication Services",
    "Healthcare": "Health Care", "Financial Services": "Financials", "Energy": "Energy",
    "Basic Materials": "Materials", "Utilities": "Utilities", "Real Estate": "Real Estate",
    "Consumer Cyclical": "Consumer Discretionary", "Consumer Defensive": "Consumer Staples",
    "Industrials": "Industrials",
}


def league_sector(gics: str | None, sub: str | None) -> str | None:
    if sub and "semiconductor" in sub.lower():
        return "semis"
    return GICS_TO_SECTOR.get(gics or "")


def build_pools(meta: dict) -> dict:
    """meta: ticker -> {sector (GICS), sub, mcap, index:[...]}. Returns investor -> tickers."""
    B = 1e9
    pools = {k: [] for k in list(SECTORS) + ["balanced", "aggressive", "value", "contrarian", "smallcap", "dividend"]}
    for t, m in sorted(meta.items()):
        mc = m.get("mcap") or 0
        sp = "sp500" in (m.get("index") or [])
        sec = league_sector(m.get("sector"), m.get("sub"))
        if sec and mc >= 2 * B:
            pools[sec].append(t)
        if sp and mc >= 150 * B:
            pools["balanced"].append(t)
        if mc >= 5 * B:
            pools["aggressive"].append(t)
            pools["value"].append(t)
        if sp and mc >= 10 * B:
            pools["contrarian"].append(t)
        if 0.3 * B <= mc <= 25 * B:
            pools["smallcap"].append(t)
        if mc >= 5 * B and 2.0 <= (m.get("divYield") or 0) <= 9.0:
            pools["dividend"].append(t)
    return pools


def _load_wide():
    import json, os
    from pathlib import Path
    p = Path(os.environ.get("LEAGUE_UNIVERSE") or Path(__file__).resolve().parents[1] / "universe.json")
    if not p.exists():
        return None
    try:
        u = json.loads(p.read_text())
    except Exception:
        return None
    for k, names in (u.get("pools") or {}).items():
        if k in SECTORS:
            SECTORS[k]["names"] = list(dict.fromkeys(SECTORS[k]["names"] + names))
        elif k in STYLE:
            STYLE[k] = list(dict.fromkeys(STYLE[k] + names))
    return u


WIDE = _load_wide()
