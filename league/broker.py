"""Paper-trading accounting. All money in USD inside a portfolio; KRW only for valuation."""
from __future__ import annotations
import math
from dataclasses import dataclass, field

FEE_RATE = 0.001
LOT = 1.0  # whole shares only (user rule)


def floor_lot(x: float) -> float:
    return float(math.floor(x / LOT + 1e-6) * LOT) if x > 0 else 0.0


@dataclass
class Holding:
    t: str
    qty: float
    avg: float
    px: float

    def to_dict(self):
        return {"t": self.t, "qty": round(self.qty, 4), "avg": round(self.avg, 4), "px": round(self.px, 4)}


@dataclass
class Fill:
    pid: str
    side: str
    t: str
    qty: float
    px: float
    fee: float
    reason: str
    ts: str = ""
    fx: float = 0.0
    meta: dict = field(default_factory=dict)  # why / whyNow / evidence (indicators, mood, news, session)

    def to_dict(self):
        d = {"pid": self.pid, "side": self.side, "t": self.t, "qty": round(self.qty, 4), "px": round(self.px, 4),
             "feeUsd": round(self.fee, 4), "reason": self.reason, "ts": self.ts, "fx": round(self.fx, 4)}
        d.update(self.meta)
        return d


class TradeError(ValueError):
    pass


@dataclass
class Portfolio:
    pid: str
    seed_krw: float
    cash: float = 0.0
    holdings: dict = field(default_factory=dict)
    fills: list = field(default_factory=list)
    last_fill_px: dict = field(default_factory=dict)  # ticker -> price of last fill (swing logic)
    entry: dict = field(default_factory=dict)  # ticker -> date string of first buy of the current position
    sold_on: dict = field(default_factory=dict)  # ticker -> date of last sell (re-entry cooldown)
    base_weights: dict = field(default_factory=dict)  # reference mix for account-copy investors
    contrib_krw: float = 0.0  # monthly deposits added on top of the seed (KRW)
    deposits: list = field(default_factory=list)  # [{"ts", "krw", "fx", "usd"}]
    div_usd: float = 0.0  # dividends received after tax, all time
    div_krw: float = 0.0
    div_by: dict = field(default_factory=dict)  # ticker -> USD received
    drift: dict = field(default_factory=dict)  # evidence-based temperament drift (league.adapt)
    budget: int | None = None  # max fills allowed this run (extended hours: 1); None = unlimited
    skipped: list = field(default_factory=list)  # orders refused by the budget, for the log

    # ---------- construction ----------
    @classmethod
    def from_doc(cls, pid: str, doc: dict):
        p = cls(pid=pid, seed_krw=float(doc.get("seedKrw") or 10_000_000), cash=float(doc.get("cashUsd") or 0))
        for h in doc.get("holdings") or []:
            if float(h["qty"]) > 0:
                p.holdings[h["t"]] = Holding(h["t"], float(h["qty"]), float(h["avg"]), float(h.get("px") or h["avg"]))
        p.last_fill_px = dict(doc.get("lastFillPx") or {})
        p.entry = dict(doc.get("entry") or {})
        p.sold_on = dict(doc.get("soldOn") or {})
        p.base_weights = dict(doc.get("baseWeights") or {})
        p.contrib_krw = float(doc.get("contribKrw") or 0)
        p.deposits = list(doc.get("deposits") or [])
        p.div_usd = float(doc.get("dividendsUsd") or 0); p.div_krw = float(doc.get("dividendsKrw") or 0)
        p.div_by = dict(doc.get("dividendsBy") or {})
        p.drift = dict(doc.get("drift") or {})
        return p

    # ---------- queries ----------
    def qty(self, t: str) -> float:
        h = self.holdings.get(t)
        return h.qty if h else 0

    def mark(self, prices: dict):
        for t, h in self.holdings.items():
            p = prices.get(t)
            if p is not None and p > 0 and math.isfinite(p):
                h.px = float(p)

    def value_usd(self) -> float:
        return self.cash + sum(h.qty * h.px for h in self.holdings.values())

    def value_krw(self, fx: float) -> float:
        return self.value_usd() * fx

    def invested_krw(self) -> float:
        """Seed plus every monthly deposit, in KRW at the time each was made."""
        return self.seed_krw + self.contrib_krw

    def ret_pct(self, fx: float) -> float:
        return (self.value_krw(fx) / self.invested_krw() - 1) * 100

    def deposit(self, krw: float, fx: float, ts: str):
        """Monthly cash injection: KRW converted at the live rate, idempotent per month."""
        month = ts[:7]
        if any(d["ts"][:7] == month for d in self.deposits):
            return None
        if not (fx > 0):
            raise TradeError(f"{self.pid}: bad fx {fx}")
        usd = krw / fx
        self.cash += usd
        self.contrib_krw += krw
        d = {"ts": ts, "krw": krw, "fx": round(fx, 4), "usd": round(usd, 4)}
        self.deposits.append(d)
        return d

    def dividend(self, t: str, per_share: float, ex_date: str, tax: float = 0.15, fx: float = 0.0):
        """Cash dividend for shares held before the ex-date, after 15% US withholding tax
        (the treaty rate for Korean residents). Returns the credited USD or None."""
        h = self.holdings.get(t)
        if not h or h.qty <= 0 or per_share <= 0:
            return None
        if self.entry.get(t) and self.entry[t] >= ex_date:
            return None  # bought on/after the ex-date: no dividend
        usd = h.qty * per_share * (1 - tax)
        self.cash += usd
        self.div_usd += usd; self.div_krw += usd * fx
        self.div_by[t] = round(self.div_by.get(t, 0) + usd, 4)
        return round(usd, 4)

    def weight(self, t: str) -> float:
        v = self.value_usd()
        h = self.holdings.get(t)
        return (h.qty * h.px / v) if (h and v > 0) else 0.0

    # ---------- trading ----------
    def buy(self, t: str, qty: float, px: float, reason: str, ts: str = "", fx: float = 0.0, meta: dict | None = None) -> Fill | None:
        if self.budget is not None and self.budget <= 0:
            self.skipped.append({"side": "BUY", "t": t, "reason": reason})
            return None
        qty = floor_lot(qty)
        if qty <= 0:
            return None
        if not (px > 0 and math.isfinite(px)):
            raise TradeError(f"{self.pid}: bad price {px} for {t}")
        if not reason or not reason.strip():
            raise TradeError(f"{self.pid}: trade without reason")
        cost = qty * px
        fee = cost * FEE_RATE
        if cost + fee > self.cash + 1e-9:
            raise TradeError(f"{self.pid}: cash {self.cash:.2f} < {cost + fee:.2f} for {qty} {t}")
        self.cash -= cost + fee
        h = self.holdings.get(t)
        if h:
            h.avg = (h.avg * h.qty + px * qty) / (h.qty + qty)
            h.qty += qty
            h.px = px
        else:
            self.holdings[t] = Holding(t, qty, px, px)
            self.entry[t] = ts[:10]
        self.last_fill_px[t] = px
        if self.budget is not None:
            self.budget -= 1
        f = Fill(self.pid, "BUY", t, qty, px, fee, reason, ts, fx, dict(meta or self.next_meta(t)))
        self.fills.append(f)
        return f

    def sell(self, t: str, qty: float, px: float, reason: str, ts: str = "", fx: float = 0.0, meta: dict | None = None) -> Fill | None:
        if self.budget is not None and self.budget <= 0:
            self.skipped.append({"side": "SELL", "t": t, "reason": reason})
            return None
        qty = round(min(floor_lot(qty), self.qty(t)) if qty < self.qty(t) - 1e-9 else self.qty(t), 4)
        if qty <= 0:
            return None
        h = self.holdings.get(t)
        if not h or h.qty < qty - 1e-9:
            raise TradeError(f"{self.pid}: sell {qty} {t} but hold {h.qty if h else 0}")
        if not (px > 0 and math.isfinite(px)):
            raise TradeError(f"{self.pid}: bad price {px} for {t}")
        if not reason or not reason.strip():
            raise TradeError(f"{self.pid}: trade without reason")
        gross = qty * px
        fee = gross * FEE_RATE
        self.cash += gross - fee
        h.qty = round(h.qty - qty, 4)
        h.px = px
        if h.qty <= 1e-6:
            del self.holdings[t]
            self.entry.pop(t, None)
        self.last_fill_px[t] = px
        self.sold_on[t] = ts[:10]
        if self.budget is not None:
            self.budget -= 1
        m_ = dict(meta or self.next_meta(t))
        m_["avgCost"] = round(h.avg, 4)  # for win rate and realized P&L on the page
        m_["pnlUsd"] = round(qty * (px - h.avg) - fee, 2)
        f = Fill(self.pid, "SELL", t, qty, px, fee, reason, ts, fx, m_)
        self.fills.append(f)
        return f

    # evidence hook: strategies set self.evidence_fn(t) -> dict before trading
    evidence_fn = None

    def next_meta(self, t: str) -> dict:
        return self.evidence_fn(t) if self.evidence_fn else {}

    def cooling(self, t: str, today: str, days: int = 7) -> bool:
        """True if t was sold within `days` calendar days (no quick re-entry)."""
        s = self.sold_on.get(t)
        if not s or not today:
            return False
        from datetime import date
        y1, m1, d1 = map(int, s.split("-")); y2, m2, d2 = map(int, today[:10].split("-"))
        return (date(y2, m2, d2) - date(y1, m1, d1)).days < days

    def max_buy_qty(self, px: float, budget_usd: float | None = None) -> float:
        """Shares (4-decimal lots) affordable within budget (default: all cash), fee included."""
        if not (px > 0):
            return 0
        budget = self.cash if budget_usd is None else min(budget_usd, self.cash)
        if budget <= 0:
            return 0
        return floor_lot(budget / (px * (1 + FEE_RATE)) - 1e-6)

    def target(self, t: str, weight: float, px: float, reason: str, ts="", fx=0.0, tol=0.02) -> Fill | None:
        """Move position in t toward weight of total value. Skips if within tol."""
        v = self.value_usd()
        if v <= 0 or not (px > 0):
            return None
        cur = self.qty(t) * px / v
        if abs(cur - weight) < tol:
            return None
        want = floor_lot(weight * v / px)
        diff = round(want - self.qty(t), 4)
        if diff > 0:
            diff = min(diff, self.max_buy_qty(px))
            return self.buy(t, diff, px, reason, ts, fx)
        if diff < 0:
            return self.sell(t, -diff, px, reason, ts, fx)
        return None

    def check(self):
        assert self.cash >= -1e-6, f"{self.pid}: negative cash {self.cash}"
        for t, h in self.holdings.items():
            assert h.qty > 0, f"{self.pid}: non-positive qty {t}"
            assert h.avg > 0 and h.px > 0, f"{self.pid}: bad avg/px {t}"

    def to_doc(self, fx: float) -> dict:
        self.check()
        return {"seedKrw": round(self.seed_krw), "cashUsd": round(self.cash, 4),
                "holdings": [h.to_dict() for h in sorted(self.holdings.values(), key=lambda x: -x.qty * x.px)],
                "valueUsd": round(self.value_usd(), 2), "valueKrw": round(self.value_krw(fx)),
                "retPct": round(self.ret_pct(fx), 3), "lastFillPx": {k: round(v, 4) for k, v in self.last_fill_px.items()},
                "entry": dict(self.entry), "soldOn": dict(self.sold_on), "baseWeights": dict(self.base_weights),
                "contribKrw": round(self.contrib_krw), "investedKrw": round(self.invested_krw()),
                "deposits": self.deposits[-36:], "drift": self.drift,
                "dividendsUsd": round(self.div_usd, 4), "dividendsKrw": round(self.div_krw), "dividendsBy": self.div_by}
