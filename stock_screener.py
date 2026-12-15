#!/usr/bin/env python3
"""
52-week-high breakout screener (DRY RUN - sends nothing to Tradetron).

Pipeline
  1. Universe: NIFTY 500 constituents (NSE index file).
  2. Fresh 52-week high: the last completed daily close is above the highest
     HIGH of the previous 250 sessions, and the session before it was not
     (same rule as the Tradetron condition).
  3. Market cap above MIN_MCAP_CR crore.
  4. Fundamentals: hard gates + a points score, from Yahoo Finance data.
  5. Rank and report.

Public repo: stdout/logs carry COUNTS ONLY. The picks go to Telegram only.
"""
import argparse
import io
import os
import sys
import time
from datetime import datetime

import pandas as pd
import pytz
import requests
import yfinance as yf

IST = pytz.timezone("Asia/Kolkata")
LOOKBACK = 250
MIN_MCAP_CR = 5000.0
TOP_N = 10

NIFTY500_URLS = [
    "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
    "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
]
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept": "text/csv,*/*",
}


def log(msg):
    print(msg, flush=True)


# --------------------------------------------------------------------------
# 1. universe
# --------------------------------------------------------------------------
def load_universe():
    last = None
    for url in NIFTY500_URLS:
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            col = next(c for c in df.columns if c.strip().lower() == "symbol")
            syms = sorted({s.strip() for s in df[col].dropna()})
            if len(syms) > 300:
                return syms
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"could not load NIFTY 500 list: {last}")


# --------------------------------------------------------------------------
# 2. fresh 52-week highs
# --------------------------------------------------------------------------
def fresh_highs(symbols):
    """Return (list of dict, n_with_enough_history)."""
    today = datetime.now(IST).date()
    found, enough = [], 0
    for i in range(0, len(symbols), 100):
        chunk = symbols[i:i + 100]
        tickers = [s + ".NS" for s in chunk]
        data = yf.download(tickers, period="15mo", interval="1d",
                           auto_adjust=False, group_by="ticker",
                           threads=True, progress=False)
        for s, t in zip(chunk, tickers):
            try:
                df = data[t].dropna(subset=["Close", "High"])
            except Exception:  # noqa: BLE001
                continue
            # keep completed sessions only
            df = df[[d.date() < today for d in df.index]]
            if len(df) < LOOKBACK + 3:
                continue
            enough += 1
            hi, cl = df["High"].values, df["Close"].values
            h1 = hi[-LOOKBACK - 1:-1].max()   # prior 250 highs, ends day before last
            h2 = hi[-LOOKBACK - 2:-2].max()   # same window, one session earlier
            if cl[-1] > h1 and cl[-2] <= h2:
                found.append({"symbol": s, "close": float(cl[-1]),
                              "prior_high": float(h1),
                              "date": df.index[-1].date()})
        time.sleep(1)
    return found, enough


# --------------------------------------------------------------------------
# 3 + 4. market cap and fundamentals
# --------------------------------------------------------------------------
def _row(df, *labels):
    """First matching row of a yfinance statement as a list (newest first)."""
    if df is None or getattr(df, "empty", True):
        return []
    for lab in labels:
        if lab in df.index:
            return [None if pd.isna(v) else float(v) for v in df.loc[lab].tolist()]
    return []


def _growth(vals, back):
    """YoY growth between vals[0] and vals[back]; None if not computable."""
    if len(vals) <= back or vals[0] is None or vals[back] is None or vals[back] <= 0:
        return None
    return (vals[0] / vals[back] - 1.0) * 100.0


def fundamentals(sym):
    t = yf.Ticker(sym + ".NS")
    info = t.info or {}
    mcap_cr = (info.get("marketCap") or 0) / 1e7
    fin_sector = info.get("sector") == "Financial Services"

    ann = t.financials
    qtr = t.quarterly_financials
    cfl = t.cashflow

    rev_a = _row(ann, "Total Revenue", "Operating Revenue")
    ni_a = _row(ann, "Net Income", "Net Income Common Stockholders")
    rev_q = _row(qtr, "Total Revenue", "Operating Revenue")
    ni_q = _row(qtr, "Net Income", "Net Income Common Stockholders")
    ocf = _row(cfl, "Operating Cash Flow", "Cash Flow From Continuing Operating Activities")
    fcf = _row(cfl, "Free Cash Flow")

    roe = info.get("returnOnEquity")
    roe = roe * 100.0 if roe is not None else None
    de = info.get("debtToEquity")
    de = de / 100.0 if de is not None else None

    g = {
        "rev_a": _growth(rev_a, 1), "ni_a": _growth(ni_a, 1),
        "rev_q": _growth(rev_q, 4), "ni_q": _growth(ni_q, 4),
    }
    ocf0 = ocf[0] if ocf else None
    ni0 = ni_a[0] if ni_a else None
    fcf0 = fcf[0] if fcf else None

    gates = {
        "profit_positive": ni0 is not None and ni0 > 0,
        "qtr_profit_up": g["ni_q"] is not None and g["ni_q"] > 0,
        "ocf_positive": True if fin_sector else (ocf0 is not None and ocf0 > 0),
        "debt_ok": True if fin_sector else (de is not None and de <= 1.0),
    }
    tests = {
        "rev_a>10": g["rev_a"] is not None and g["rev_a"] > 10,
        "ni_a>15": g["ni_a"] is not None and g["ni_a"] > 15,
        "rev_q>10": g["rev_q"] is not None and g["rev_q"] > 10,
        "ni_q>15": g["ni_q"] is not None and g["ni_q"] > 15,
        "roe>15": roe is not None and roe > 15,
        "cash_conv": True if fin_sector else (
            ocf0 is not None and ni0 is not None and ni0 > 0 and ocf0 >= 0.8 * ni0),
        "fcf>0": True if fin_sector else (fcf0 is not None and fcf0 > 0),
        "de<0.5": True if fin_sector else (de is not None and de < 0.5),
    }
    return {
        "mcap_cr": mcap_cr, "fin": fin_sector, "gates": gates, "tests": tests,
        "score": sum(tests.values()), "roe": roe, "g": g,
    }


# --------------------------------------------------------------------------
# output
# --------------------------------------------------------------------------
def telegram(token, chat, text):
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text[:4000]}, timeout=20)
    if r.status_code != 200:
        raise RuntimeError(f"Telegram error HTTP {r.status_code}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="debug: first N symbols only")
    args = ap.parse_args()

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    try:
        universe = load_universe()
        if args.limit:
            universe = universe[:args.limit]
        log(f"universe: {len(universe)}")

        highs, enough = fresh_highs(universe)
        log(f"with enough history: {enough}; fresh 52w highs: {len(highs)}")

        passed, fails = [], {"mcap": 0, "no_data": 0}
        for h in highs:
            try:
                f = fundamentals(h["symbol"])
            except Exception:  # noqa: BLE001
                fails["no_data"] += 1
                continue
            time.sleep(0.5)
            if f["mcap_cr"] < MIN_MCAP_CR:
                fails["mcap"] += 1
                continue
            bad = [k for k, v in f["gates"].items() if not v]
            for k in bad:
                fails[k] = fails.get(k, 0) + 1
            if bad:
                continue
            passed.append({**h, **f})
        log(f"after mcap + fundamental gates: {len(passed)}; fails: {fails}")

        passed.sort(key=lambda x: (-x["score"],
                                   -(x["close"] / x["prior_high"] - 1)))
        top = passed[:TOP_N]

        today = datetime.now(IST).strftime("%d %b %Y %H:%M")
        lines = [f"52-week-high screener (DRY RUN) - {today} IST",
                 f"Universe {len(universe)} | history ok {enough} | fresh highs {len(highs)} "
                 f"| mcap>={MIN_MCAP_CR:.0f}cr + gates {len(passed)}",
                 f"Rejected: {fails}", ""]
        if not top:
            lines.append("No qualifying stocks today.")
        for n, p in enumerate(top, 1):
            lines.append(
                f"{n}. {p['symbol']}  score {p['score']}/8  mcap {p['mcap_cr']:,.0f}cr  "
                f"close {p['close']:.2f} (prior high {p['prior_high']:.2f})  "
                f"ROE {p['roe']:.0f}%" if p["roe"] is not None else
                f"{n}. {p['symbol']}  score {p['score']}/8  mcap {p['mcap_cr']:,.0f}cr  "
                f"close {p['close']:.2f} (prior high {p['prior_high']:.2f})")
        msg = "\n".join(lines)
        if token and chat:
            telegram(token, chat, msg)
            log("Telegram report sent.")
        else:
            log("(no Telegram credentials - nothing sent)")
    except Exception as e:  # noqa: BLE001
        log(f"FAILED: {type(e).__name__}: {str(e)[:200]}")
        if token and chat:
            try:
                telegram(token, chat, f"Screener failed: {type(e).__name__}: {str(e)[:300]}")
            except Exception:  # noqa: BLE001
                pass
        sys.exit(1)


if __name__ == "__main__":
    main()
