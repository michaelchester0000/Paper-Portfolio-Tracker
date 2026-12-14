"""Pure portfolio math: replay trades into positions, cash and P&L.

All money amounts here are in the portfolio's currency unless named *_native.
Cost basis uses the average-cost method.

Trades are stocks by default. Option trades carry asset_type='OPTION' plus
option_type ('CALL'/'PUT'), strike and expiry; their quantity is in contracts
and their price is the premium per share (1 contract = 100 shares).
"""

from __future__ import annotations

from dataclasses import dataclass, field

EPS = 1e-9
OPTION_MULTIPLIER = 100


class TradeError(ValueError):
    pass


def is_option(trade: dict) -> bool:
    return trade.get("asset_type") == "OPTION"


def option_label(underlying: str, expiry: str, strike: float, option_type: str) -> str:
    """e.g. 'AAPL 2026-12-18 250C'"""
    return f"{underlying} {expiry} {strike:g}{option_type[0]}"


def position_key(trade: dict) -> str:
    if is_option(trade):
        return option_label(trade["ticker"], trade["expiry"], trade["strike"], trade["option_type"])
    return trade["ticker"]


def multiplier(trade: dict) -> int:
    return OPTION_MULTIPLIER if is_option(trade) else 1


def trade_value(trade: dict) -> float:
    """Trade amount converted into the portfolio's currency."""
    return trade["shares"] * trade["price"] * multiplier(trade) * trade["fx_rate"]


@dataclass
class Position:
    ticker: str                 # position key: the symbol for stocks, the contract label for options
    shares: float = 0.0         # shares, or contracts for options
    cost: float = 0.0           # remaining cost basis
    realized: float = 0.0       # realized gain/loss from sells
    price_currency: str = ""
    kind: str = "STOCK"         # STOCK or OPTION
    underlying: str = ""
    option_type: str | None = None
    strike: float | None = None
    expiry: str | None = None   # ISO date

    @property
    def is_option(self) -> bool:
        return self.kind == "OPTION"

    @property
    def multiplier(self) -> int:
        return OPTION_MULTIPLIER if self.is_option else 1

    @property
    def avg_cost(self) -> float:
        """Average cost per share (stocks) or per contract (options)."""
        return self.cost / self.shares if self.shares > EPS else 0.0


@dataclass
class Book:
    cash: float
    positions: dict[str, Position] = field(default_factory=dict)

    @property
    def open_positions(self) -> list[Position]:
        return [p for p in self.positions.values() if p.shares > EPS]

    @property
    def stocks(self) -> list[Position]:
        return [p for p in self.open_positions if not p.is_option]

    @property
    def options(self) -> list[Position]:
        return [p for p in self.open_positions if p.is_option]

    @property
    def realized(self) -> float:
        return sum(p.realized for p in self.positions.values())


def _new_position(t: dict) -> Position:
    if is_option(t):
        return Position(
            position_key(t), kind="OPTION", underlying=t["ticker"],
            option_type=t["option_type"], strike=t["strike"], expiry=t["expiry"],
        )
    return Position(t["ticker"], underlying=t["ticker"])


def replay(starting_cash: float, trades: list[dict]) -> Book:
    """Apply trades in chronological order.

    Raises TradeError if, at any point, cash would go negative or more shares
    (or contracts) would be sold than are held. Use this to validate a candidate
    trade list before saving or deleting anything.
    """
    book = Book(cash=float(starting_cash))
    ordered = sorted(trades, key=lambda t: (t["trade_date"], t.get("id") or float("inf")))
    for t in ordered:
        key = position_key(t)
        pos = book.positions.get(key) or book.positions.setdefault(key, _new_position(t))
        pos.price_currency = t["price_currency"]
        unit = "contracts" if is_option(t) else "shares"
        amount = trade_value(t)
        if t["side"] == "BUY":
            if amount > book.cash + EPS:
                raise TradeError(
                    f"Not enough cash for {key} buy on {t['trade_date']}: "
                    f"needs {amount:,.2f}, only {book.cash:,.2f} available at that date."
                )
            book.cash -= amount
            pos.shares += t["shares"]
            pos.cost += amount
        else:
            if t["shares"] > pos.shares + EPS:
                raise TradeError(
                    f"Cannot sell {t['shares']:g} {key} on {t['trade_date']}: "
                    f"only {pos.shares:g} {unit} held at that date."
                )
            cost_removed = pos.avg_cost * t["shares"]
            book.cash += amount
            pos.realized += amount - cost_removed
            pos.cost -= cost_removed
            pos.shares -= t["shares"]
            if pos.shares <= EPS:
                pos.shares, pos.cost = 0.0, 0.0
    return book
