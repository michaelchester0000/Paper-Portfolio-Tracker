"""Paper Portfolio Tracker - run with:  streamlit run app.py"""

from __future__ import annotations

import sqlite3
from datetime import date

import pandas as pd
import streamlit as st

import market
import storage
from portfolio import TradeError, replay, trade_value

CURRENCIES = ["USD", "CAD"]

st.set_page_config(page_title="Paper Portfolio Tracker", page_icon="📈", layout="wide")
storage.init_db()


# ------------------------------------------------------------ cached market data

@st.cache_data(ttl=300, show_spinner=False)
def quote(ticker: str):
    return market.get_quote(ticker)


@st.cache_data(ttl=300, show_spinner=False)
def fx_live(from_ccy: str, to_ccy: str):
    return market.get_fx_rate(from_ccy, to_ccy)


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def fx_on(from_ccy: str, to_ccy: str, on: date):
    return market.get_fx_rate(from_ccy, to_ccy, on)


@st.cache_data(ttl=6 * 3600, show_spinner=False)
def close_on(ticker: str, on: date):
    return market.get_close_on(ticker, on)


# ---------------------------------------------------------------- formatting

def money(v: float, ccy: str, signed: bool = False) -> str:
    sign = "-" if v < -0.005 else ("+" if signed and v > 0.005 else "")
    return f"{sign}${abs(v):,.2f} {ccy}"


def esc(text: str) -> str:
    """Escape $ so Streamlit markdown doesn't treat it as LaTeX."""
    return text.replace("$", "\\$")


def pct(part: float, whole: float) -> float:
    p = part / whole * 100 if whole else 0.0
    return 0.0 if abs(p) < 0.005 else p  # avoid "-0.00%"


def gain_color(v) -> str:
    if not isinstance(v, (int, float)) or pd.isna(v):
        return ""
    return "color: #1a7f37" if v > 0 else ("color: #cf222e" if v < 0 else "")


# ------------------------------------------------------------------ navigation

def go(view, rerun: bool = True) -> None:
    st.session_state.view = view
    if rerun:
        st.rerun()


if "view" not in st.session_state:
    st.session_state.view = "overview"


# ------------------------------------------------------------------- valuation

def summarize(pf: dict) -> dict:
    """Replay trades and value open positions at live prices."""
    ccy = pf["currency"]
    trades = storage.list_trades(pf["id"])
    book = replay(pf["starting_cash"], trades)

    rows, unpriced = [], []
    holdings_value = unrealized = 0.0
    for pos in sorted(book.open_positions, key=lambda p: p.ticker):
        q = quote(pos.ticker)
        rate = fx_live(q.currency, ccy) if q else None
        if q and rate:
            value = pos.shares * q.price * rate
            native_price, native_ccy = q.price, q.currency
        else:  # price unavailable: carry at cost so totals stay sensible
            value = pos.cost
            native_price, native_ccy = None, pos.price_currency
            unpriced.append(pos.ticker)
        gl = value - pos.cost
        holdings_value += value
        unrealized += gl
        rows.append(
            {
                "Ticker": pos.ticker,
                "Shares": pos.shares,
                f"Avg cost ({ccy})": pos.avg_cost,
                "Last price": native_price,
                "Price ccy": native_ccy,
                f"Market value ({ccy})": value,
                f"Unrealized G/L ({ccy})": gl,
                "G/L %": pct(gl, pos.cost),
                "Weight %": 0.0,
            }
        )

    total = book.cash + holdings_value
    for r in rows:
        r["Weight %"] = pct(r[f"Market value ({ccy})"], total)

    return {
        "trades": trades,
        "book": book,
        "rows": rows,
        "unpriced": unpriced,
        "cash": book.cash,
        "holdings_value": holdings_value,
        "unrealized": unrealized,
        "realized": book.realized,
        "total": total,
        "gain": total - pf["starting_cash"],
    }


# ------------------------------------------------------------------- sidebar

portfolios = storage.list_portfolios()

with st.sidebar:
    st.title("📈 Paper Portfolios")
    if st.button("Overview", use_container_width=True, type="secondary"):
        go("overview")
    if st.button("➕ New portfolio", use_container_width=True, type="primary"):
        go("new")
    st.divider()
    if not portfolios:
        st.caption("No portfolios yet.")
    for p in portfolios:
        active = st.session_state.view == ("portfolio", p["id"])
        label = f"{'▸ ' if active else ''}{p['name']}  ·  {p['currency']}"
        if st.button(label, key=f"nav_{p['id']}", use_container_width=True):
            go(("portfolio", p["id"]))
    st.divider()
    if st.button("🔄 Refresh prices", use_container_width=True):
        st.cache_data.clear()
        st.rerun()
    st.caption("Prices from Yahoo Finance via yfinance, cached for 5 minutes.")


# ------------------------------------------------------------------- views

def view_overview() -> None:
    st.header("Overview")
    if not portfolios:
        st.info("Create your first paper portfolio with **➕ New portfolio** in the sidebar.")
        return

    rows = []
    with st.spinner("Fetching prices…"):
        for p in portfolios:
            s = summarize(p)
            rows.append(
                {
                    "Portfolio": p["name"],
                    "Currency": p["currency"],
                    "Starting": p["starting_cash"],
                    "Cash": s["cash"],
                    "Holdings": s["holdings_value"],
                    "Total value": s["total"],
                    "Gain/Loss": s["gain"],
                    "Gain/Loss %": pct(s["gain"], p["starting_cash"]),
                    "Positions": len(s["rows"]),
                    "Description": p["description"],
                }
            )
    df = pd.DataFrame(rows)
    money_cols = ["Starting", "Cash", "Holdings", "Total value", "Gain/Loss"]
    styled = (
        df.style.format({c: "{:,.2f}" for c in money_cols} | {"Gain/Loss %": "{:+.2f}%"})
        .map(gain_color, subset=["Gain/Loss", "Gain/Loss %"])
    )
    st.dataframe(styled, hide_index=True, use_container_width=True)
    st.caption("Each portfolio is shown in its own currency.")


def view_new() -> None:
    st.header("New portfolio")
    with st.form("new_portfolio", clear_on_submit=False):
        name = st.text_input("Name", placeholder="e.g. Dividend growth")
        c1, c2 = st.columns([1, 3])
        with c1:
            ccy = st.segmented_control("Currency", CURRENCIES, default="USD")
        with c2:
            amount = st.number_input(
                "Starting cash", min_value=0.0, value=10_000.0, step=1_000.0, format="%.2f"
            )
        description = st.text_area("Description", placeholder="Strategy, goals, rules… (editable later)")
        submitted = st.form_submit_button("Create portfolio", type="primary")

    if submitted:
        if not name.strip():
            st.error("Please give the portfolio a name.")
        elif ccy not in CURRENCIES:
            st.error("Please choose USD or CAD.")
        elif amount <= 0:
            st.error("Starting cash must be greater than zero.")
        else:
            try:
                pid = storage.create_portfolio(name, ccy, amount, description)
            except sqlite3.IntegrityError:
                st.error(f"A portfolio named “{name.strip()}” already exists.")
            else:
                st.toast(f"Created {name.strip()}", icon="✅")
                go(("portfolio", pid))


def toggle_trade(pid: int, ticker: str, side: str) -> None:
    """Button callback: open (or close, if already open) the inline trade panel for a row."""
    key = f"open_trade_{pid}"
    st.session_state[key] = None if st.session_state.get(key) == (ticker, side) else (ticker, side)


def close_trade(pid: int) -> None:
    st.session_state[f"open_trade_{pid}"] = None


def trade_panel(pf: dict, s: dict, ticker: str, side: str, q, pos) -> None:
    """Inline buy/sell entry shown under a watchlist row."""
    pid, ccy = pf["id"], pf["currency"]
    k = f"{pid}_{ticker}_{side}"
    today = date.today()

    with st.container(border=True):
        c0, c1, c2, c3 = st.columns(4)
        with c0:
            trade_date = st.date_input("Trade date", value=today, max_value=today, key=f"date_{k}")
        is_today = trade_date >= today
        ref_price = q.price if is_today else (close_on(ticker, trade_date) or q.price)
        with c1:
            default_shares = pos.shares if side == "SELL" else 1.0
            shares = st.number_input(
                "Shares", min_value=0.0001, value=float(default_shares), step=1.0, format="%.4f",
                key=f"shares_{k}",
                help=f"You hold {pos.shares:g}" if side == "SELL" else None,
            )
        with c2:
            price = st.number_input(
                f"Price per share ({q.currency})", min_value=0.0001, value=round(float(ref_price), 4),
                step=0.01, format="%.4f", key=f"price_{k}_{trade_date}",
                help=None if is_today else f"Close on {trade_date:%b %d, %Y}: {ref_price:,.2f}",
            )
        with c3:
            if q.currency == ccy:
                rate = 1.0
                st.text_input("FX rate", value="—  (same currency)", disabled=True, key=f"fxna_{k}")
            else:
                default_rate = fx_live(q.currency, ccy) if is_today else fx_on(q.currency, ccy, trade_date)
                rate = st.number_input(
                    f"FX rate ({q.currency} → {ccy})", min_value=0.0001,
                    value=round(float(default_rate or 1.0), 6), step=0.0001, format="%.6f",
                    key=f"fx_{k}_{trade_date}",
                )
                if default_rate is None:
                    st.warning(f"Couldn't fetch {q.currency}→{ccy}; enter it manually.")

        candidate = {
            "id": None,
            "ticker": ticker,
            "side": side,
            "shares": shares,
            "price": price,
            "price_currency": q.currency,
            "fx_rate": rate,
            "trade_date": trade_date.isoformat(),
        }
        verb = "Cost" if side == "BUY" else "Proceeds"
        b0, b1, b2 = st.columns([4, 1, 1], vertical_alignment="center")
        b0.markdown(
            esc(f"**{verb}: {money(trade_value(candidate), ccy)}** · cash available now: {money(s['cash'], ccy)}")
        )
        record = b1.button(f"Record {side.lower()}", type="primary", key=f"submit_{k}", use_container_width=True)
        b2.button("Cancel", key=f"cancel_{k}", on_click=close_trade, args=(pid,), use_container_width=True)

        if record:
            try:
                replay(pf["starting_cash"], s["trades"] + [candidate])
            except TradeError as e:
                st.error(esc(str(e)))
                return
            storage.add_trade(pid, ticker, side, shares, price, q.currency, rate, trade_date)
            storage.add_watch(pid, ticker)
            close_trade(pid)
            st.toast(f"{side.title()} {shares:g} {ticker} recorded", icon="✅")
            st.rerun()


def watchlist(pf: dict, s: dict) -> None:
    pid, ccy = pf["id"], pf["currency"]
    held = {p.ticker: p for p in s["book"].open_positions}

    with st.form(f"wl_form_{pid}", clear_on_submit=True, border=False):
        c1, c2 = st.columns([4, 1], vertical_alignment="bottom")
        new = c1.text_input(
            "Add ticker", placeholder="AAPL, SHOP.TO, …",
            help="Yahoo Finance symbols. Canadian (TSX) listings end in .TO, e.g. RY.TO",
        )
        add = c2.form_submit_button("➕ Add", use_container_width=True)
    if add and new.strip():
        t = new.upper().strip()
        with st.spinner(f"Looking up {t}…"):
            found = quote(t)
        if found is None:
            st.error(f"Couldn't find **{t}**. Check the symbol (TSX stocks need .TO).")
        else:
            storage.add_watch(pid, t)
            st.rerun()

    # Saved tickers, plus anything currently held (in case it predates the watchlist).
    saved = storage.list_watch(pid)
    tickers = saved + sorted(t for t in held if t not in saved)
    if not tickers:
        st.caption("Your watchlist is empty. Add a ticker above; tickers you buy are added automatically.")
        return

    open_trade = st.session_state.get(f"open_trade_{pid}")
    widths = [1.2, 1.3, 1, 1, 1.5, 0.7, 0.7, 0.5]
    head = st.columns(widths)
    for col, label in zip(head, ["Ticker", "Price", "Day", "Shares owned", f"Value ({ccy})", "", "", ""]):
        col.markdown(f"**{label}**")

    for t in tickers:
        q = quote(t)
        pos = held.get(t)
        cols = st.columns(widths, vertical_alignment="center")
        cols[0].write(t)
        if q:
            cols[1].write(f"{q.price:,.2f} {q.currency}")
            chg = q.day_change_pct
            if chg is None:
                cols[2].write("—")
            else:
                color = "green" if chg > 0 else ("red" if chg < 0 else "gray")
                cols[2].markdown(f":{color}[{chg:+.2f}%]")
        else:
            cols[1].write("unavailable")
            cols[2].write("—")
        cols[3].write(f"{pos.shares:g}" if pos else "0")
        if pos and q:
            rate = fx_live(q.currency, ccy)
            cols[4].write(f"{pos.shares * q.price * rate:,.2f}" if rate else "—")
        else:
            cols[4].write("—")
        cols[5].button(
            "Buy", key=f"wl_buy_{pid}_{t}", use_container_width=True,
            type="primary" if open_trade == (t, "BUY") else "secondary",
            on_click=toggle_trade, args=(pid, t, "BUY"), disabled=q is None,
        )
        if pos:
            cols[6].button(
                "Sell", key=f"wl_sell_{pid}_{t}", use_container_width=True,
                type="primary" if open_trade == (t, "SELL") else "secondary",
                on_click=toggle_trade, args=(pid, t, "SELL"), disabled=q is None,
            )
        if t in saved and cols[7].button("✕", key=f"unwatch_{pid}_{t}", help=f"Remove {t} from watchlist"):
            storage.remove_watch(pid, t)
            if open_trade and open_trade[0] == t:
                close_trade(pid)
            st.rerun()

        if q and open_trade and open_trade[0] == t and (open_trade[1] == "BUY" or pos):
            trade_panel(pf, s, t, open_trade[1], q, pos)


def trade_history(pf: dict, s: dict) -> None:
    ccy = pf["currency"]
    trades = s["trades"]
    if not trades:
        st.caption("No trades yet.")
        return

    head = st.columns([1.3, 1.2, 0.8, 1, 1.4, 1, 1.6, 0.6])
    for col, label in zip(head, ["Date", "Ticker", "Side", "Shares", "Price", "FX", f"Total ({ccy})", ""]):
        col.markdown(f"**{label}**")

    for t in reversed(trades):
        cols = st.columns([1.3, 1.2, 0.8, 1, 1.4, 1, 1.6, 0.6])
        cols[0].write(t["trade_date"])
        cols[1].write(t["ticker"])
        cols[2].markdown(f":{'green' if t['side'] == 'BUY' else 'red'}[{t['side']}]")
        cols[3].write(f"{t['shares']:g}")
        cols[4].write(f"{t['price']:,.4f} {t['price_currency']}")
        cols[5].write("—" if t["fx_rate"] == 1 else f"{t['fx_rate']:.4f}")
        cols[6].write(f"{trade_value(t):,.2f}")
        if cols[7].button("🗑", key=f"del_trade_{t['id']}", help="Delete this trade"):
            remaining = [x for x in trades if x["id"] != t["id"]]
            try:
                replay(pf["starting_cash"], remaining)
            except TradeError as e:
                st.error(esc(f"Can't delete this trade - later trades depend on it. {e}"))
            else:
                storage.delete_trade(t["id"])
                st.toast("Trade deleted", icon="🗑")
                st.rerun()


def portfolio_settings(pf: dict) -> None:
    with st.form(f"edit_{pf['id']}"):
        name = st.text_input("Name", value=pf["name"])
        description = st.text_area("Description", value=pf["description"], height=150)
        if st.form_submit_button("Save changes", type="primary"):
            if not name.strip():
                st.error("Name can't be empty.")
            else:
                try:
                    storage.update_portfolio(pf["id"], name=name, description=description)
                except sqlite3.IntegrityError:
                    st.error(f"A portfolio named “{name.strip()}” already exists.")
                else:
                    st.toast("Saved", icon="✅")
                    st.rerun()

    st.caption(
        esc(
            f"Currency: {pf['currency']} · Starting cash: {money(pf['starting_cash'], pf['currency'])} · "
            f"Created {pf['created_at'][:10]}  (fixed at creation)"
        )
    )

    with st.expander("Danger zone"):
        confirm = st.checkbox(f"Yes, permanently delete “{pf['name']}” and all its trades", key=f"confirm_{pf['id']}")
        if st.button("Delete portfolio", disabled=not confirm, key=f"delete_{pf['id']}"):
            storage.delete_portfolio(pf["id"])
            st.toast("Portfolio deleted", icon="🗑")
            go("overview")


def view_portfolio(pid: int) -> None:
    pf = storage.get_portfolio(pid)
    if pf is None:
        go("overview")
        return
    ccy = pf["currency"]

    st.header(f"{pf['name']}  ·  {ccy}")
    if pf["description"]:
        st.markdown(esc(pf["description"]))
    else:
        st.caption("No description - add one in the Settings tab.")

    with st.spinner("Fetching prices…"):
        s = summarize(pf)

    m = st.columns(5)
    m[0].metric(
        "Total value", money(s["total"], ccy),
        delta=f"{money(s['gain'], ccy, signed=True)} ({pct(s['gain'], pf['starting_cash']):+.2f}%)",
    )
    m[1].metric("Cash", money(s["cash"], ccy))
    m[2].metric("Holdings", money(s["holdings_value"], ccy))
    m[3].metric("Unrealized G/L", money(s["unrealized"], ccy, signed=True))
    m[4].metric("Realized G/L", money(s["realized"], ccy, signed=True))
    st.caption(esc(f"Starting cash: {money(pf['starting_cash'], ccy)}"))

    if s["unpriced"]:
        st.warning(f"No live price for {', '.join(s['unpriced'])} - valued at cost.")

    tab_hold, tab_trade, tab_hist, tab_settings = st.tabs(["Holdings", "Trade", "Trade history", "Settings"])

    with tab_hold:
        if s["rows"]:
            df = pd.DataFrame(s["rows"])
            gl_cols = [f"Unrealized G/L ({ccy})", "G/L %"]
            styled = (
                df.style.format(
                    {
                        "Shares": "{:g}",
                        f"Avg cost ({ccy})": "{:,.4f}",
                        "Last price": lambda v: "—" if pd.isna(v) else f"{v:,.2f}",
                        f"Market value ({ccy})": "{:,.2f}",
                        f"Unrealized G/L ({ccy})": "{:+,.2f}",
                        "G/L %": "{:+.2f}%",
                        "Weight %": "{:.1f}%",
                    }
                ).map(gain_color, subset=gl_cols)
            )
            st.dataframe(styled, hide_index=True, use_container_width=True)
        else:
            st.caption("No open positions. Record a buy in the **Trade** tab.")

    with tab_trade:
        watchlist(pf, s)

    with tab_hist:
        trade_history(pf, s)

    with tab_settings:
        portfolio_settings(pf)


view = st.session_state.view
if view == "new":
    view_new()
elif isinstance(view, tuple) and view[0] == "portfolio":
    view_portfolio(view[1])
else:
    view_overview()
