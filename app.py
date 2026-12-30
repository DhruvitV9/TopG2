"""Streamlit dashboard. Reads the shared scanner state; never calls Upstox itself."""

from __future__ import annotations

from datetime import datetime
from html import escape

import streamlit as st

from scanner.config import IST
from scanner.engine import Engine, get_engine
from scanner.strategy import BULLISH, format_change

st.set_page_config(page_title="NSE F&O ORB Scanner", page_icon="📈", layout="wide")

CSS = """
<style>
[data-testid="stHeader"], [data-testid="stToolbar"], footer {display:none !important;}
.block-container {max-width:1100px; padding:1.5rem 1rem 3rem;}
.top {display:flex; justify-content:space-between; align-items:flex-end; flex-wrap:wrap; gap:12px;
      border-bottom:1px solid #202a3b; padding-bottom:14px;}
.brand {font-size:1.45rem; font-weight:700; color:#f1f5f9; letter-spacing:.02em;}
.sub {color:#7c8aa0; font-size:.8rem;}
.clock {text-align:right; font-variant-numeric:tabular-nums;}
.clock b {font-size:1.45rem; color:#f1f5f9;}
.badge {display:inline-block; padding:2px 9px; border-radius:99px; font-size:.7rem; font-weight:700;
        margin-right:8px; vertical-align:3px; border:1px solid #334155; color:#94a3b8;}
.badge.open {color:#22c55e; border-color:#14532d; background:#052e16;}
.cards {display:grid; grid-template-columns:repeat(4,1fr); gap:10px; margin:2px 0;}
.card {background:#111827; border:1px solid #202a3b; border-radius:10px; padding:12px 14px;}
.card span {display:block; color:#7c8aa0; font-size:.72rem; text-transform:uppercase; letter-spacing:.06em;}
.card b {font-size:1.4rem; color:#f1f5f9; font-variant-numeric:tabular-nums;}
.up, .card b.up {color:#22c55e;} .down, .card b.down {color:#ef4444;}
.wrap {background:#111827; border:1px solid #202a3b; border-radius:10px; overflow-x:auto; margin-top:12px;}
.wrap table {width:100%; border-collapse:collapse; margin:0; font-variant-numeric:tabular-nums;}
.wrap th, .wrap td {padding:11px 14px; border:0; border-bottom:1px solid #1c2537; text-align:right;
                    white-space:nowrap;}
.wrap th {color:#7c8aa0; font-size:.72rem; text-transform:uppercase; letter-spacing:.06em; background:#0f1523;}
.wrap th:first-child, .wrap td:first-child, .wrap th:nth-child(2), .wrap td:nth-child(2) {text-align:left;}
.wrap td:first-child {font-weight:700; color:#f1f5f9;}
.empty {padding:44px 16px; text-align:center; color:#7c8aa0;}
.note {color:#d6a840; font-size:.82rem; margin-top:8px;}
.foot {color:#56647a; font-size:.74rem; margin-top:10px; text-align:center;}
@media (max-width:640px) {
  .cards {grid-template-columns:repeat(2,1fr);}
  .wrap th, .wrap td {padding:9px 5px; font-size:.72rem; letter-spacing:0;}
  .wrap td:first-child {white-space:normal; overflow-wrap:anywhere;}
  .block-container {padding:1rem .6rem 2rem;}
}
</style>
"""


def header_html(now: datetime, status: str) -> str:
    cls = "open" if status == "OPEN" else ""
    return (
        '<div class="top"><div><div class="brand">NSE F&amp;O ORB Scanner</div>'
        f'<div class="sub">{now:%A, %d %B %Y}</div></div>'
        f'<div class="clock"><span class="badge {cls}">MARKET {escape(status)}</span>'
        f"<b>{now:%H:%M:%S}</b> <span class='sub'>IST</span></div></div>"
    )


def body_html(engine: Engine) -> str:
    snap = engine.snapshot()
    bullish = sum(r.direction == BULLISH for r in snap.rows)
    updated = f"{snap.last_update:%H:%M:%S}" if snap.last_update else "—"
    cards = (
        '<div class="cards">'
        f'<div class="card"><span>Last update</span><b>{updated}</b></div>'
        f'<div class="card"><span>Stocks scanned</span><b>{snap.scanned} / {snap.total}</b></div>'
        f'<div class="card"><span>Bullish signals</span><b class="up">{bullish}</b></div>'
        f'<div class="card"><span>Bearish signals</span><b class="down">{len(snap.rows) - bullish}</b></div>'
        "</div>"
    )
    rows = []
    for r in snap.rows:
        side = "up" if r.direction == BULLISH else "down"
        value = None if r.change is None else round(r.change, 2)
        tone = "" if not value else ("up" if value > 0 else "down")
        rows.append(
            f'<tr><td>{escape(r.symbol)}</td><td class="{side}">{r.direction}</td>'
            f'<td class="{tone}">{format_change(r.change)}</td>'
            f"<td>{r.orb_time.astimezone(IST):%H:%M}</td><td>{r.ext_time.astimezone(IST):%H:%M}</td></tr>"
        )
    empty = "Scanning…" if snap.scanning and not rows else "No confirmed signals today."
    table = (
        '<div class="wrap"><table><thead><tr><th>Stock</th><th>Direction</th><th>Change %</th>'
        f'<th>45 ORB</th><th>10M</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'
        + ("" if rows else f'<div class="empty">{empty}</div>')
        + "</div>"
    )
    note = f'<div class="note">{escape(snap.message)}</div>' if snap.message else ""
    ten = engine.ten_m_start
    ten_end = f"{ten.hour + (ten.minute + 10) // 60:02d}:{(ten.minute + 10) % 60:02d}"
    foot = (
        f'<div class="foot">10M window {ten:%H:%M}–{ten_end} · Signals 10:00–11:40 · '
        "All times IST</div>"
    )
    return cards + note + table + foot


engine = get_engine()
st.html(CSS)


@st.fragment(run_every=1)
def live_header() -> None:
    now = datetime.now(IST)
    st.html(header_html(now, engine.market_status(now)))


@st.fragment(run_every=10)
def live_body() -> None:
    st.html(body_html(engine))


live_header()
live_body()
