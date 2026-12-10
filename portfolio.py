"""Pure portfolio math: replay trades into positions, cash and P&L.

All money amounts here are in the portfolio's currency unless named *_native.
Cost basis uses the average-cost method.
"""

from __future__ import annotations

from dataclasses import dataclass, field

EPS = 1e-9


class TradeError(ValueError):
    pass


@dataclass
class Position:
    ticker: str
    shares: float = 0.0
    cost: float = 0.0          # remaining cost basis
    realized: float = 0.0      # realized gain/loss from sells
    price_currency: str = ""

    @property
    def avg_cost(self) -> float:
        return self.cost / self.shares if self.shares > EPS else 0.0


@dataclass
class Book:
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)

    @property
    def open_positions(self) -> list[Position]:
        return [p for p in self.positions.values() if p.shares > EPS]

    @property
    def realized(self) -> float:
        return sum(p.realized for p in self.positions.values())


def trade_value(trade: dict) -> float:
    """Trade amount converted into the portfolio's currency."""
    return trade["shares"] * trade["price"] * trade["fx_rate"]


def replay(starting_cash: float, trades: list[dict]) -> Book:
    """Apply trades in chronological order.

    Raises TradeError if, at any point, cash would go negative or more shares
    would be sold than are held. Use this to validate a candidate trade list
    before saving or deleting anything.
    """
    book = Book(cash=float(starting_cash))
    ordered = sorted(trades, key=lambda t: (t["trade_date"], t.get("id") or float("inf")))
    for t in ordered:
        pos = book.positions.setdefault(t["ticker"], Position(t["ticker"]))
        pos.price_currency = t["price_currency"]
        amount = trade_value(t)
        if t["side"] == "BUY":
            if amount > book.cash + EPS:
                raise TradeError(
                    f"Not enough cash for {t['ticker']} buy on {t['trade_date']}: "
                    f"needs {amount:,.2f}, only {book.cash:,.2f} available at that date."
                )
            book.cash -= amount
            pos.shares += t["shares"]
            pos.cost += amount
        else:
            if t["shares"] > pos.shares + EPS:
                raise TradeError(
                    f"Cannot sell {t['shares']:g} {t['ticker']} on {t['trade_date']}: "
                    f"only {pos.shares:g} held at that date."
                )
            cost_removed = pos.avg_cost * t["shares"]
            book.cash += amount
            pos.realized += amount - cost_removed
            pos.cost -= cost_removed
            pos.shares -= t["shares"]
            if pos.shares <= EPS:
                pos.shares, pos.cost = 0.0, 0.0
    return book
