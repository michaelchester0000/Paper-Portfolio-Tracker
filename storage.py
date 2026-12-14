"""SQLite persistence for portfolios and trades."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

DB_PATH = Path(__file__).with_name("portfolios.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS portfolios (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL UNIQUE,
    currency      TEXT    NOT NULL CHECK (currency IN ('USD', 'CAD')),
    starting_cash REAL    NOT NULL CHECK (starting_cash >= 0),
    description   TEXT    NOT NULL DEFAULT '',
    created_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    portfolio_id   INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    ticker         TEXT    NOT NULL,
    side           TEXT    NOT NULL CHECK (side IN ('BUY', 'SELL')),
    shares         REAL    NOT NULL CHECK (shares > 0),
    price          REAL    NOT NULL CHECK (price > 0),   -- per share, in price_currency
    price_currency TEXT    NOT NULL,                     -- the stock's trading currency
    fx_rate        REAL    NOT NULL CHECK (fx_rate > 0), -- price_currency -> portfolio currency
    trade_date     TEXT    NOT NULL,
    created_at     TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trades_portfolio ON trades(portfolio_id);

CREATE TABLE IF NOT EXISTS watchlist (
    portfolio_id INTEGER NOT NULL REFERENCES portfolios(id) ON DELETE CASCADE,
    ticker       TEXT    NOT NULL,
    added_at     TEXT    NOT NULL,
    PRIMARY KEY (portfolio_id, ticker)
);
"""


@contextmanager
def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# Columns added after the first version; added to existing databases on startup.
_TRADE_MIGRATIONS = {
    "asset_type": "TEXT NOT NULL DEFAULT 'STOCK'",  # STOCK or OPTION
    "option_type": "TEXT",                          # CALL or PUT (options only)
    "strike": "REAL",                               # options only
    "expiry": "TEXT",                               # ISO date, options only
}


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(SCHEMA)
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(trades)")}
        for column, ddl in _TRADE_MIGRATIONS.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE trades ADD COLUMN {column} {ddl}")


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- portfolios

def create_portfolio(name: str, currency: str, starting_cash: float, description: str) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO portfolios (name, currency, starting_cash, description, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (name.strip(), currency, float(starting_cash), description.strip(), _now()),
        )
        return cur.lastrowid


def list_portfolios() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM portfolios ORDER BY created_at, id").fetchall()
    return [dict(r) for r in rows]


def get_portfolio(portfolio_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM portfolios WHERE id = ?", (portfolio_id,)).fetchone()
    return dict(row) if row else None


def update_portfolio(portfolio_id: int, *, name: str | None = None, description: str | None = None) -> None:
    with _connect() as conn:
        if name is not None:
            conn.execute("UPDATE portfolios SET name = ? WHERE id = ?", (name.strip(), portfolio_id))
        if description is not None:
            conn.execute(
                "UPDATE portfolios SET description = ? WHERE id = ?", (description.strip(), portfolio_id)
            )


def delete_portfolio(portfolio_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM portfolios WHERE id = ?", (portfolio_id,))


# -------------------------------------------------------------------- trades

def add_trade(
    portfolio_id: int,
    ticker: str,
    side: str,
    shares: float,
    price: float,
    price_currency: str,
    fx_rate: float,
    trade_date: date,
    *,
    option_type: str | None = None,
    strike: float | None = None,
    expiry: date | str | None = None,
) -> int:
    """Record a stock trade, or an option trade when option_type/strike/expiry are given.

    For options, `shares` is the number of contracts and `price` the premium per share.
    """
    asset_type = "OPTION" if option_type else "STOCK"
    if isinstance(expiry, date):
        expiry = expiry.isoformat()
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO trades (portfolio_id, ticker, side, shares, price, price_currency, "
            "fx_rate, trade_date, created_at, asset_type, option_type, strike, expiry) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                portfolio_id,
                ticker.upper().strip(),
                side,
                float(shares),
                float(price),
                price_currency,
                float(fx_rate),
                trade_date.isoformat(),
                _now(),
                asset_type,
                option_type,
                float(strike) if strike is not None else None,
                expiry,
            ),
        )
        return cur.lastrowid


def list_trades(portfolio_id: int) -> list[dict]:
    """Trades in chronological order (trade date, then entry order)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM trades WHERE portfolio_id = ? ORDER BY trade_date, id", (portfolio_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def delete_trade(trade_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM trades WHERE id = ?", (trade_id,))


# ----------------------------------------------------------------- watchlist

def add_watch(portfolio_id: int, ticker: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO watchlist (portfolio_id, ticker, added_at) VALUES (?, ?, ?)",
            (portfolio_id, ticker.upper().strip(), _now()),
        )


def list_watch(portfolio_id: int) -> list[str]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT ticker FROM watchlist WHERE portfolio_id = ? ORDER BY added_at, ticker", (portfolio_id,)
        ).fetchall()
    return [r["ticker"] for r in rows]


def remove_watch(portfolio_id: int, ticker: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM watchlist WHERE portfolio_id = ? AND ticker = ?", (portfolio_id, ticker))
