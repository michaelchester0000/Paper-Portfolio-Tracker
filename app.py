"""Paper Portfolio Tracker - run with:  streamlit run app.py"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pandas as pd
import streamlit as st

import market
import storage
from portfolio import OPTION_MULTIPLIER, Position, TradeError, is_option, position_key, replay, trade_value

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


@st.cache_data(ttl=3600, show_spinner=False)
def option_expiries(ticker: str) -> list[str]:
    return market.get_option_expiries(ticker)


@st.cache_data(ttl=300, show_spinner=False)
def option_chain(ticker: str, expiry: str, option_type: str):
    return market.get_option_chain(ticker, expiry, option_type)


def option_price(pos: Position) -> tuple[float | None, bool]:
    """(premium per share in the contract's currency, expired?) for an option position.

    Live contracts use the chain's bid/ask midpoint (or last trade). Expired ones are
    worth their intrinsic value at the underlying's close on the expiry date.
    """
    expiry = date.fromisoformat(pos.expiry)
    if expiry < date.today():
        s = close_on(pos.underlying, expiry)
        if s is None:
            return None, True
        intrinsic = s - pos.strike if pos.option_type == "CALL" else pos.strike - s
        return max(0.0, intrinsic), True
    df = option_chain(pos.underlying, pos.expiry, pos.option_type)
    if df is None:
        return None, False
    match = df[(df["strike"] - pos.strike).abs() < 1e-6]
    return (market.option_mark(match.iloc[0]) if not match.empty else None), False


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


def dash(fmt: str):
    """Formatter that shows — for missing values."""
    return lambda v: "—" if v is None or pd.isna(v) else fmt.format(v)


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
    today = date.today()

    rows, option_rows, unpriced = [], [], []
    holdings_value = unrealized = 0.0

    for pos in sorted(book.stocks, key=lambda p: p.ticker):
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

    for pos in sorted(book.options, key=lambda p: (p.underlying, p.expiry, p.strike)):
        premium, expired = option_price(pos)
        rate = fx_live(pos.price_currency, ccy)
        if premium is not None and rate:
            value = pos.shares * premium * OPTION_MULTIPLIER * rate
        else:
            value = pos.cost
            if not expired:
                unpriced.append(pos.ticker)
        gl = value - pos.cost
        holdings_value += value
        unrealized += gl
        days_left = (date.fromisoformat(pos.expiry) - today).days
        option_rows.append(
            {
                "Contract": pos.ticker,
                "Type": pos.option_type,
                "Strike": pos.strike,
                "Expiry": pos.expiry,
                "Days left": "expired" if expired else str(days_left),
                "Contracts": pos.shares,
                f"Avg premium ({ccy})": pos.avg_cost / OPTION_MULTIPLIER,
                "Premium now": premium,
                "Price ccy": pos.price_currency,
                f"Market value ({ccy})": value,
                f"Unrealized G/L ({ccy})": gl,
                "G/L %": pct(gl, pos.cost),
                "Weight %": 0.0,
            }
        )

    total = book.cash + holdings_value
    for r in rows + option_rows:
        r["Weight %"] = pct(r[f"Market value ({ccy})"], total)

    return {
        "trades": trades,
        "book": book,
        "rows": rows,
        "option_rows": option_rows,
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
                    "Positions": len(s["rows"]) + len(s["option_rows"]),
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


# ------------------------------------------------------------- trade panels

def toggle_trade(pid: int, ticker: str, side: str) -> None:
    """Button callback: open (or close, if already open) the inline panel for a row."""
    key = f"open_trade_{pid}"
    st.session_state[key] = None if st.session_state.get(key) == (ticker, side) else (ticker, side)


def close_trade(pid: int) -> None:
    st.session_state[f"open_trade_{pid}"] = None


def fx_input(from_ccy: str, to_ccy: str, trade_date: date, key: str) -> float:
    """FX rate field: hidden when currencies match, else prefilled for the trade date."""
    if from_ccy == to_ccy:
        st.text_input("FX rate", value="—  (same currency)", disabled=True, key=f"fxna_{key}")
        return 1.0
    is_today = trade_date >= date.today()
    default_rate = fx_live(from_ccy, to_ccy) if is_today else fx_on(from_ccy, to_ccy, trade_date)
    rate = st.number_input(
        f"FX rate ({from_ccy} → {to_ccy})", min_value=0.0001,
        value=round(float(default_rate or 1.0), 6), step=0.0001, format="%.6f",
        key=f"fx_{key}_{trade_date}",
    )
    if default_rate is None:
        st.warning(f"Couldn't fetch {from_ccy}→{to_ccy}; enter it manually.")
    return rate


def submit_row(pf: dict, s: dict, candidate: dict, k: str, label: str) -> bool:
    """Cost line + Record/Cancel buttons. Returns True if the trade validated and was clicked."""
    pid, ccy = pf["id"], pf["currency"]
    verb = "Cost" if candidate["side"] == "BUY" else "Proceeds"
    b0, b1, b2 = st.columns([4, 1, 1], vertical_alignment="center")
    b0.markdown(
        esc(f"**{verb}: {money(trade_value(candidate), ccy)}** · cash available now: {money(s['cash'], ccy)}")
    )
    record = b1.button(label, type="primary", key=f"submit_{k}", use_container_width=True)
    b2.button("Cancel", key=f"cancel_{k}", on_click=close_trade, args=(pid,), use_container_width=True)
    if not record:
        return False
    try:
        replay(pf["starting_cash"], s["trades"] + [candidate])
    except TradeError as e:
        st.error(esc(str(e)))
        return False
    return True


def trade_panel(pf: dict, s: dict, ticker: str, side: str, q, pos) -> None:
    """Inline stock buy/sell entry shown under a watchlist row."""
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
            rate = fx_input(q.currency, ccy, trade_date, k)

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
        if submit_row(pf, s, candidate, k, f"Record {side.lower()}"):
            storage.add_trade(pid, ticker, side, shares, price, q.currency, rate, trade_date)
            storage.add_watch(pid, ticker)
            close_trade(pid)
            st.toast(f"{side.title()} {shares:g} {ticker} recorded", icon="✅")
            st.rerun()


def strike_label(row) -> str:
    parts = [f"{row['strike']:g}"]
    if market._valid(row.get("lastPrice")):
        parts.append(f"last {row['lastPrice']:.2f}")
    if market._valid(row.get("bid")) and market._valid(row.get("ask")):
        parts.append(f"bid {row['bid']:.2f} / ask {row['ask']:.2f}")
    iv = row.get("impliedVolatility")
    if iv is not None and not pd.isna(iv) and iv > 0:
        parts.append(f"IV {iv * 100:.0f}%")
    if row.get("inTheMoney"):
        parts.append("ITM")
    return "  ·  ".join(parts)


def options_panel(pf: dict, s: dict, ticker: str, q, held_opts: list[Position]) -> None:
    """Inline option entry: buy to open (pick or type a contract) or sell to close a held one."""
    pid, ccy = pf["id"], pf["currency"]
    k = f"{pid}_{ticker}_OPT"
    today = date.today()

    actions = ["Buy to open"] + (["Sell to close"] if held_opts else [])
    if st.session_state.get(f"optact_{k}") not in actions:
        st.session_state[f"optact_{k}"] = "Buy to open"
    st.session_state.setdefault(f"opttype_{k}", "CALL")

    with st.container(border=True):
        a0, a1, a2 = st.columns([1.4, 1, 1.6])
        with a0:
            action = st.segmented_control("Action", actions, key=f"optact_{k}") or "Buy to open"
        side = "BUY" if action == "Buy to open" else "SELL"
        with a2:
            trade_date = st.date_input("Trade date", value=today, max_value=today, key=f"optdate_{k}")

        ref_premium, held = None, None
        if side == "SELL":
            by_label = {p.ticker: p for p in held_opts}
            with a1:
                label = st.selectbox("Contract", list(by_label), key=f"optsel_{k}")
            held = by_label[label]
            opt_type, strike, expiry = held.option_type, held.strike, date.fromisoformat(held.expiry)
            ref_premium, _ = option_price(held)
        else:
            with a1:
                opt_type = st.segmented_control("Type", ["CALL", "PUT"], key=f"opttype_{k}") or "CALL"
            expiries = option_expiries(ticker)
            manual = st.toggle(
                "Enter strike & time to maturity manually",
                value=not expiries, disabled=not expiries, key=f"optman_{k}",
                help=None if expiries else f"Yahoo Finance has no option chain for {ticker}.",
            )
            r0, r1 = st.columns([1, 2])
            if not manual:
                with r0:
                    expiry_s = st.selectbox(
                        "Expiry", expiries, key=f"optexp_{k}",
                        format_func=lambda d: f"{d}   ({(date.fromisoformat(d) - today).days} days)",
                    )
                expiry = date.fromisoformat(expiry_s)
                df = option_chain(ticker, expiry_s, opt_type)
                with r1:
                    if df is None:
                        st.warning("No contracts listed for this expiry. Switch to manual entry.")
                        return
                    rows = {float(r["strike"]): r for _, r in df.iterrows()}
                    strikes = list(rows)
                    nearest = min(range(len(strikes)), key=lambda i: abs(strikes[i] - q.price))
                    strike = st.selectbox(
                        f"Strike ({q.currency})  ·  {ticker} is at {q.price:,.2f}", strikes, index=nearest,
                        format_func=lambda x: strike_label(rows[x]), key=f"optstrike_{k}_{opt_type}_{expiry_s}",
                    )
                ref_premium = market.option_mark(rows[strike])
            else:
                with r0:
                    days = st.number_input(
                        "Time to maturity (days)", min_value=0, value=30, step=1, key=f"optdays_{k}",
                        help="Counted from the trade date.",
                    )
                expiry = trade_date + timedelta(days=int(days))
                with r1:
                    strike = st.number_input(
                        f"Strike price ({q.currency})  ·  {ticker} is at {q.price:,.2f}", min_value=0.01,
                        value=float(round(q.price)), step=1.0, format="%.2f", key=f"optstrike_manual_{k}",
                    )

        c0, c1, c2 = st.columns(3)
        with c0:
            default_qty = int(held.shares) if held else 1
            contracts = st.number_input(
                "Contracts", min_value=1, value=max(1, default_qty), step=1, key=f"optqty_{k}_{side}",
                help=f"1 contract = {OPTION_MULTIPLIER} shares"
                + (f" · you hold {held.shares:g}" if held else ""),
            )
        with c1:
            premium = st.number_input(
                f"Premium per share ({q.currency})", min_value=0.01,
                value=round(float(ref_premium), 2) if ref_premium else 1.00, step=0.05, format="%.2f",
                key=f"optprem_{k}_{side}_{opt_type}_{strike}_{expiry}_{trade_date}",
                help="Prefilled with the bid/ask midpoint (or last trade) when Yahoo has one. "
                "Edit to match your fill.",
            )
        with c2:
            rate = fx_input(q.currency, ccy, trade_date, k)

        days_to_maturity = (expiry - trade_date).days
        breakeven = strike + premium if opt_type == "CALL" else strike - premium
        st.caption(
            esc(
                f"{opt_type.title()} · strike {strike:,.2f} · expires {expiry:%b %d, %Y} "
                f"({days_to_maturity} days to maturity) · breakeven at expiry {breakeven:,.2f} {q.currency}"
            )
        )

        if side == "BUY" and days_to_maturity < 0:
            st.error("This contract expires before the trade date.")
            return

        candidate = {
            "id": None,
            "ticker": ticker,
            "side": side,
            "shares": float(contracts),
            "price": premium,
            "price_currency": q.currency,
            "fx_rate": rate,
            "trade_date": trade_date.isoformat(),
            "asset_type": "OPTION",
            "option_type": opt_type,
            "strike": float(strike),
            "expiry": expiry.isoformat(),
        }
        if submit_row(pf, s, candidate, k, "Buy to open" if side == "BUY" else "Sell to close"):
            storage.add_trade(
                pid, ticker, side, contracts, premium, q.currency, rate, trade_date,
                option_type=opt_type, strike=strike, expiry=expiry,
            )
            storage.add_watch(pid, ticker)
            close_trade(pid)
            st.toast(f"{action}: {contracts} × {position_key(candidate)}", icon="✅")
            st.rerun()


# ----------------------------------------------------------------- watchlist

def watchlist(pf: dict, s: dict) -> None:
    pid, ccy = pf["id"], pf["currency"]
    stocks = {p.ticker: p for p in s["book"].stocks}
    opts_by_underlying: dict[str, list[Position]] = {}
    for p in s["book"].options:
        opts_by_underlying.setdefault(p.underlying, []).append(p)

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
    extra = (set(stocks) | set(opts_by_underlying)) - set(saved)
    tickers = saved + sorted(extra)
    if not tickers:
        st.caption("Your watchlist is empty. Add a ticker above; tickers you buy are added automatically.")
        return

    open_trade = st.session_state.get(f"open_trade_{pid}")
    widths = [1.1, 1.3, 0.9, 1.3, 1.3, 0.7, 0.7, 0.9, 0.45]
    head = st.columns(widths)
    labels = ["Ticker", "Price", "Day", "Owned", f"Stock value ({ccy})", "", "", "", ""]
    for col, label in zip(head, labels):
        col.markdown(f"**{label}**")

    for t in tickers:
        q = quote(t)
        pos = stocks.get(t)
        opts = opts_by_underlying.get(t, [])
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
        owned = f"{pos.shares:g} sh" if pos else "0"
        if opts:
            owned += f" · {sum(o.shares for o in opts):g} opt"
        cols[3].write(owned)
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
        cols[7].button(
            "Options", key=f"wl_opt_{pid}_{t}", use_container_width=True,
            type="primary" if open_trade == (t, "OPTION") else "secondary",
            on_click=toggle_trade, args=(pid, t, "OPTION"), disabled=q is None,
        )
        if t in saved and cols[8].button("✕", key=f"unwatch_{pid}_{t}", help=f"Remove {t} from watchlist"):
            storage.remove_watch(pid, t)
            if open_trade and open_trade[0] == t:
                close_trade(pid)
            st.rerun()

        if q and open_trade and open_trade[0] == t:
            if open_trade[1] == "OPTION":
                options_panel(pf, s, t, q, opts)
            elif open_trade[1] == "BUY" or pos:
                trade_panel(pf, s, t, open_trade[1], q, pos)


# ------------------------------------------------------------------- history

def trade_history(pf: dict, s: dict) -> None:
    ccy = pf["currency"]
    trades = s["trades"]
    if not trades:
        st.caption("No trades yet.")
        return

    widths = [1.1, 2, 0.7, 1, 1.4, 0.9, 1.4, 0.5]
    head = st.columns(widths)
    for col, label in zip(head, ["Date", "Instrument", "Side", "Qty", "Price / premium", "FX", f"Total ({ccy})", ""]):
        col.markdown(f"**{label}**")

    for t in reversed(trades):
        cols = st.columns(widths)
        cols[0].write(t["trade_date"])
        cols[1].write(position_key(t))
        cols[2].markdown(f":{'green' if t['side'] == 'BUY' else 'red'}[{t['side']}]")
        cols[3].write(f"{t['shares']:g} {'contracts' if is_option(t) else 'sh'}")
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


def holdings(pf: dict, s: dict) -> None:
    ccy = pf["currency"]
    gl_cols = [f"Unrealized G/L ({ccy})", "G/L %"]
    if not s["rows"] and not s["option_rows"]:
        st.caption("No open positions. Record a buy in the **Trade** tab.")
        return

    if s["rows"]:
        st.markdown("**Stocks**")
        df = pd.DataFrame(s["rows"])
        styled = df.style.format(
            {
                "Shares": "{:g}",
                f"Avg cost ({ccy})": "{:,.4f}",
                "Last price": dash("{:,.2f}"),
                f"Market value ({ccy})": "{:,.2f}",
                f"Unrealized G/L ({ccy})": "{:+,.2f}",
                "G/L %": "{:+.2f}%",
                "Weight %": "{:.1f}%",
            }
        ).map(gain_color, subset=gl_cols)
        st.dataframe(styled, hide_index=True, use_container_width=True)

    if s["option_rows"]:
        st.markdown("**Options**")
        df = pd.DataFrame(s["option_rows"])
        styled = df.style.format(
            {
                "Strike": "{:,.2f}",
                "Contracts": "{:g}",
                f"Avg premium ({ccy})": "{:,.2f}",
                "Premium now": dash("{:,.2f}"),
                f"Market value ({ccy})": "{:,.2f}",
                f"Unrealized G/L ({ccy})": "{:+,.2f}",
                "G/L %": "{:+.2f}%",
                "Weight %": "{:.1f}%",
            }
        ).map(gain_color, subset=gl_cols)
        st.dataframe(styled, hide_index=True, use_container_width=True)
        st.caption(
            f"1 contract = {OPTION_MULTIPLIER} shares. Live contracts are valued at the bid/ask midpoint; "
            "expired ones at their intrinsic value on the expiry date. Close a position with "
            "**Options → Sell to close** in the Trade tab."
        )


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
        holdings(pf, s)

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
