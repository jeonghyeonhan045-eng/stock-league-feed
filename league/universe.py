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
    "claude": ["SPY", "QQQ", "IEF", "GLD", "XLK", "XLV", "XLF", "XLE", "SMH"],
}

# Recent large IPOs: quotes, fundamentals and research dossiers are fetched; only the
# discretionary investors (claude, pure_a, pure_b) may trade them until they have enough history.
WATCH = ["SPCX", "ANT"]

BENCH = "SPY"
EXTRA = ["QQQ", "^VIX", "KRW=X"]


def all_tickers() -> list[str]:
    s = {BENCH} | set(EXTRA) | set(WATCH)
    for v in STYLE.values():
        s |= set(v)
    for v in SECTORS.values():
        s |= set(v["names"]) | {v["etf"]}
    return sorted(s)


DISCRETIONARY = ["pure_a", "pure_b"]  # live-only, skipped in rule backtests
ROSTER = (DISCRETIONARY + ["balanced", "aggressive", "defensive", "value", "contrarian", "smallcap", "claude"]
          + list(SECTORS) + ["spy", "me", "clone_hold", "clone_swing", "clone_reset"])
