"""Market data via yfinance: live quotes, historical closes and FX rates."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

import yfinance as yf


@dataclass(frozen=True)
class Quote:
    ticker: str
    price: float
    currency: str
    prev_close: float | None = None

    @property
    def day_change_pct(self) -> float | None:
        if not self.prev_close:
            return None
        return (self.price / self.prev_close - 1) * 100


def _normalize(price: float, currency: str) -> tuple[float, str]:
    # London listings quote in pence (GBp); convert to pounds so FX works.
    if currency == "GBp":
        return price / 100.0, "GBP"
    return price, (currency or "USD").upper()


def _valid(x) -> bool:
    return x is not None and not (isinstance(x, float) and math.isnan(x)) and x > 0


def get_quote(ticker: str) -> Quote | None:
    """Latest price and trading currency, or None if the ticker can't be found."""
    try:
        info = yf.Ticker(ticker).fast_info
        price = info["lastPrice"]
        currency = info["currency"]
    except Exception:
        return None
    if not _valid(price):
        return None
    try:
        prev = info["previousClose"]
    except Exception:
        prev = None
    raw_ccy = currency
    price, currency = _normalize(float(price), raw_ccy)
    prev = _normalize(float(prev), raw_ccy)[0] if _valid(prev) else None
    return Quote(ticker.upper(), price, currency, prev)


def get_close_on(ticker: str, on: date) -> float | None:
    """Closing price on `on`, or the most recent close before it (weekends/holidays)."""
    try:
        hist = yf.Ticker(ticker).history(start=on - timedelta(days=10), end=on + timedelta(days=1))
    except Exception:
        return None
    if hist is None or hist.empty:
        return None
    close = float(hist["Close"].iloc[-1])
    return close if _valid(close) else None


def get_option_expiries(ticker: str) -> list[str]:
    """Listed option expiry dates (ISO strings). Empty if Yahoo has no chain (e.g. most TSX tickers)."""
    try:
        return list(yf.Ticker(ticker).options)
    except Exception:
        return []


def get_option_chain(ticker: str, expiry: str, option_type: str):
    """DataFrame of contracts for one expiry: strike, lastPrice, bid, ask, impliedVolatility, …"""
    try:
        chain = yf.Ticker(ticker).option_chain(expiry)
    except Exception:
        return None
    df = chain.calls if option_type == "CALL" else chain.puts
    return df if df is not None and not df.empty else None


def option_mark(row) -> float | None:
    """Fair premium for one contract row: bid/ask midpoint when quoted, else last trade."""
    bid, ask, last = row.get("bid"), row.get("ask"), row.get("lastPrice")
    if _valid(bid) and _valid(ask):
        return (float(bid) + float(ask)) / 2
    return float(last) if _valid(last) else None


def get_fx_rate(from_ccy: str, to_ccy: str, on: date | None = None) -> float | None:
    """How many `to_ccy` one unit of `from_ccy` buys (live, or on a past date)."""
    from_ccy, to_ccy = from_ccy.upper(), to_ccy.upper()
    if from_ccy == to_ccy:
        return 1.0
    pair = f"{from_ccy}{to_ccy}=X"
    if on is None or on >= date.today():
        quote = get_quote(pair)
        return quote.price if quote else None
    return get_close_on(pair, on)
