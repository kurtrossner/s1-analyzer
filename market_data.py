"""
market_data.py -- keyless peer multiples via yfinance, saved as a dated snapshot.

Multiples move every day. The brief reads them from a snapshot file, never live,
so a valuation can be reproduced and audited later.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

SCHEMA_VERSION = 1
METRICS = {  # our name -> yfinance field
    "trailing_pe": "trailingPE",
    "price_to_sales": "priceToSalesTrailing12Months",
    "ev_to_revenue": "enterpriseToRevenue",
    "revenue_growth": "revenueGrowth",  # context for picking peers, not a multiple
}
STATS = ("min", "p25", "median", "p75", "max")
MIN_PEERS = 3


def fetch_comps(tickers: list[str]) -> dict:
    """Snapshot of trailing multiples for a peer set. A peer that fails to load is
    recorded with its error, so a gap is visible instead of silently blank."""
    import yfinance as yf  # lazy, so offline paths do not need it

    peers: dict[str, dict] = {}
    for sym in dict.fromkeys(t.upper() for t in tickers):
        try:
            info = yf.Ticker(sym).info or {}
            row = {m: (str(info[f]) if isinstance(info.get(f), (int, float)) else None)
                   for m, f in METRICS.items()}
            row["name"] = info.get("shortName")
        except Exception as e:  # noqa: BLE001 -- yfinance raises many types
            row = {"error": f"{type(e).__name__}: {e}"[:200]}
        peers[sym] = row
    return {"schema_version": SCHEMA_VERSION, "source": "yfinance (trailing)",
            "as_of": datetime.now().astimezone().isoformat(timespec="seconds"),
            "peers": peers}


def load_comps(path: Path | str) -> dict:
    comps = json.loads(Path(path).read_text())
    check_comps(comps)
    return comps


def check_comps(comps: dict) -> None:
    """Raise ValueError unless this is a dated, sourced snapshot with usable numbers."""
    if not isinstance(comps, dict) or not isinstance(comps.get("peers"), dict) or not comps.get("as_of"):
        raise ValueError("not a comps snapshot (run.py comps writes one)")
    try:
        datetime.fromisoformat(str(comps["as_of"]))
    except ValueError:
        raise ValueError(f"comps as_of {comps['as_of']!r} is not a date") from None
    if not str(comps.get("source") or "").strip():
        raise ValueError("comps snapshot needs a source")
    for sym, row in comps["peers"].items():
        for metric in METRICS:
            raw = row.get(metric) if isinstance(row, dict) else "not an object"
            try:
                Decimal(raw if raw is not None else 0)
            except (ArithmeticError, TypeError, ValueError):
                raise ValueError(f"comps {sym} {metric} {raw!r} is not a number") from None


def peer_values(comps: dict, metric: str) -> dict[str, Decimal]:
    """Positive values only: a negative or zero multiple is not a comparable."""
    out = {}
    for sym, row in comps["peers"].items():
        raw = row.get(metric)
        if raw is not None and Decimal(raw).is_finite() and Decimal(raw) > 0:
            out[sym] = Decimal(raw)
    return out


def comps_stat(comps: dict, metric: str, stat: str) -> Decimal:
    """`stat` is one of STATS over the peer set, or a single peer's ticker."""
    if metric not in METRICS or metric == "revenue_growth":
        raise ValueError(f"unknown multiple {metric!r}")
    vals = peer_values(comps, metric)
    if stat.upper() in comps["peers"]:
        if stat.upper() not in vals:
            raise ValueError(f"{stat} has no usable {metric}")
        return vals[stat.upper()]
    if stat not in STATS:
        raise ValueError(f"stat {stat!r} is not one of {STATS} or a peer in the snapshot")
    if len(vals) < MIN_PEERS:
        raise ValueError(f"{stat} {metric} needs {MIN_PEERS}+ peers with data, have {len(vals)}")
    s = sorted(vals.values())
    pos = {"min": Decimal(0), "p25": Decimal("0.25"), "median": Decimal("0.5"),
           "p75": Decimal("0.75"), "max": Decimal(1)}[stat] * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)
