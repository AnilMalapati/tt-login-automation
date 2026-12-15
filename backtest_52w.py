#!/usr/bin/env python3
"""
Backtest of the 52-week-high breakout system (price rules, 3y / 2y windows).

Rules (same as the live design)
  signal  : close(t-1) > highest HIGH of the 250 sessions before t-1, and the
            day before was not (fresh high)
  filter  : approx. market cap >= 5,000 cr (current mcap scaled by price)
  entry   : at the OPEN of day t, only if a slot is free (max 10 positions),
            ~Rs 10,000 per stock, signals not taken that day are lost
  exit    : stop -10% / target +20% from entry (intraday via daily low/high;
            gaps fill at the open; stop wins if both hit the same day)
  costs   : COST_RT of turnover per round trip

Biases (printed in the report): survivorship (today's NIFTY 500), current
fundamentals (variant B) are hindsight, rank proxy = breakout strength.
"""
import io, os, sys, time, argparse
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import requests
import yfinance as yf

CAPITAL = 100000.0
SLOT = 10000.0
MAXPOS = 10
SL, TP = 0.10, 0.20
LOOKBACK = 250
MIN_MCAP = 5000e7          # INR
COST_RT = 0.0025           # 0.25% round trip (delivery STT, charges, slippage)

HEAD = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124.0"}
URLS = ["https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
        "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv"]


def log(m): print(m, flush=True)


def universe():
    for u in URLS:
        try:
            r = requests.get(u, headers=HEAD, timeout=30); r.raise_for_status()
            df = pd.read_csv(io.StringIO(r.text))
            c = next(c for c in df.columns if c.strip().lower() == "symbol")
            s = sorted({x.strip() for x in df[c].dropna()})
            if len(s) > 300: return s
        except Exception: pass
    raise RuntimeError("universe unavailable")


def load_prices(symbols, years=5):
    frames = {k: [] for k in ("Open", "High", "Low", "Close")}
    for i in range(0, len(symbols), 100):
        ch = symbols[i:i + 100]
        d = yf.download([s + ".NS" for s in ch], period=f"{years}y", interval="1d",
                        auto_adjust=True, group_by="column", threads=True, progress=False)
        for k in frames:
            x = d[k].copy(); x.columns = [c.replace(".NS", "") for c in x.columns]
            frames[k].append(x)
        time.sleep(1)
    out = {k: pd.concat(v, axis=1) for k, v in frames.items()}
    for k in out: out[k] = out[k].loc[:, ~out[k].columns.duplicated()]
    return out


def simulate(P, ok_mask, start, label=""):
    """P: dict of DataFrames; ok_mask: DataFrame bool (T x N) eligible on signal day."""
    O, H, L, C = (P[k].values for k in ("Open", "High", "Low", "Close"))
    dates = P["Close"].index; names = list(P["Close"].columns)
    T, N = C.shape
    hh = pd.DataFrame(H).rolling(LOOKBACK).max().shift(1).values   # prior 250 highs
    with np.errstate(invalid="ignore"):
        brk = C > hh
        fresh = brk & ~np.vstack([np.zeros((1, N), bool), brk[:-1]])
        strength = C / hh - 1.0
    fresh &= ok_mask.values
    t0 = int(np.searchsorted(dates, pd.Timestamp(start)))
    pos = {}          # j -> (entry, qty, entry_date_idx)
    cash_realized = 0.0
    trades = []
    equity = []
    for t in range(max(t0, LOOKBACK + 2), T):
        # entries at open of t from signals at t-1
        free = MAXPOS - len(pos)
        newly = []
        if free > 0:
            cand = [j for j in np.where(fresh[t - 1])[0]
                    if j not in pos and np.isfinite(O[t, j]) and O[t, j] > 0]
            cand.sort(key=lambda j: -strength[t - 1, j])
            for j in cand[:free]:
                q = max(int(SLOT // O[t, j]), 1)
                pos[j] = (O[t, j], q, t); newly.append(j)
        # exits during day t
        for j in list(pos):
            e, q, td = pos[j]
            o, h, l = O[t, j], H[t, j], L[t, j]
            if not np.isfinite(o): continue
            sl, tp = e * (1 - SL), e * (1 + TP)
            px = None
            if td < t and o <= sl: px = o
            elif td < t and o >= tp: px = o
            elif l <= sl: px = sl
            elif h >= tp: px = tp
            if px is not None:
                gross = (px - e) * q
                cost = COST_RT * e * q
                trades.append((names[j], dates[td], dates[t], e, px, q, gross - cost, "SL" if px <= sl else "TP"))
                cash_realized += gross - cost
                del pos[j]
        mtm = sum((C[t, j] - e) * q for j, (e, q, td) in pos.items() if np.isfinite(C[t, j]))
        equity.append((dates[t], CAPITAL + cash_realized + mtm, len(pos)))
    # mark open at end
    open_pl = sum((C[-1, j] - e) * q for j, (e, q, td) in pos.items() if np.isfinite(C[-1, j]))
    eq = pd.DataFrame(equity, columns=["date", "eq", "npos"]).set_index("date")
    return trades, eq, open_pl, len(pos)


def summarize(label, trades, eq, open_pl, n_open, bench):
    tr = pd.DataFrame(trades, columns=["sym", "d_in", "d_out", "entry", "exit", "qty", "pnl", "why"])
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    final = eq["eq"].iloc[-1]
    dd = (eq["eq"] / eq["eq"].cummax() - 1).min() * 100
    cagr = ((final / CAPITAL) ** (1 / yrs) - 1) * 100 if final > 0 else float("nan")
    lines = [f"== {label} =="]
    if len(tr):
        w = tr[tr.pnl > 0]; l = tr[tr.pnl <= 0]
        pf = w.pnl.sum() / abs(l.pnl.sum()) if len(l) and l.pnl.sum() != 0 else float("inf")
        hold = (tr.d_out - tr.d_in).dt.days.mean()
        lines += [f"closed trades {len(tr)} | win rate {len(w)/len(tr)*100:.0f}% | target hits {(tr.why=='TP').sum()}, stops {(tr.why=='SL').sum()}",
                  f"avg win Rs {w.pnl.mean():.0f} | avg loss Rs {l.pnl.mean():.0f} | profit factor {pf:.2f} | avg hold {hold:.0f}d"]
    lines += [f"net P&L on Rs 1L: Rs {final-CAPITAL:,.0f} ({(final/CAPITAL-1)*100:.1f}%) incl. open Rs {open_pl:,.0f} ({n_open} open)",
              f"CAGR {cagr:.1f}% | max drawdown {dd:.1f}% | avg positions {eq.npos.mean():.1f} | days fully invested {(eq.npos>=MAXPOS).mean()*100:.0f}%"]
    if bench is not None:
        b = bench.loc[eq.index[0]:eq.index[-1]]
        lines.append(f"NIFTY 50 buy&hold same window: {(b.iloc[-1]/b.iloc[0]-1)*100:.1f}% | max DD {((b/b.cummax()-1).min())*100:.1f}%")
    if len(tr):
        tr["y"] = tr.d_out.dt.year
        by = tr.groupby("y").pnl.agg(["count", "sum"])
        lines.append("by exit year: " + ", ".join(f"{y}: {int(r['count'])} trades Rs {r['sum']:,.0f}" for y, r in by.iterrows()))
    return "\n".join(lines)


def telegram(text):
    t, c = os.getenv("TELEGRAM_BOT_TOKEN", "").strip(), os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if t and c:
        requests.post(f"https://api.telegram.org/bot{t}/sendMessage",
                      data={"chat_id": c, "text": text[:4000]}, timeout=20)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-fund", action="store_true")
    a = ap.parse_args()
    syms = universe()
    if a.limit: syms = syms[:a.limit]
    log(f"universe {len(syms)}")
    P = load_prices(syms)
    P = {k: v.dropna(how="all").sort_index() for k, v in P.items()}
    idx = P["Close"].index
    for k in P: P[k] = P[k].reindex(idx)
    log(f"price panel {P['Close'].shape}, {idx[0].date()} -> {idx[-1].date()}")
    bench = yf.download("^NSEI", period="5y", interval="1d", auto_adjust=True, progress=False)["Close"]
    bench = bench.squeeze() if hasattr(bench, "squeeze") else bench

    # market-cap proxy: current mcap scaled by price path
    cols = list(P["Close"].columns)
    mc = {}
    for s in cols:
        try: mc[s] = float((yf.Ticker(s + ".NS").fast_info.get("marketCap") or 0))
        except Exception: mc[s] = 0.0
    last = P["Close"].ffill().iloc[-1]
    mcap_t = P["Close"].ffill() / last * pd.Series(mc)
    ok_mcap = mcap_t >= MIN_MCAP
    log(f"mcap known for {sum(1 for v in mc.values() if v>0)} names")

    end = idx[-1]
    runs = [("3y", end - pd.DateOffset(years=3)), ("2y", end - pd.DateOffset(years=2))]
    out = ["52-week-high system BACKTEST (price rules, daily bars)",
           f"max {MAXPOS} positions, Rs {SLOT:.0f}/stock, SL {SL*100:.0f}%, TP {TP*100:.0f}%, cost {COST_RT*100:.2f}% round trip",
           "Biases: today's NIFTY 500 list (survivorship), mcap = today's scaled by price, fundamentals not point-in-time", ""]
    for name, st in runs:
        tr, eq, op, no = simulate(P, ok_mcap, st)
        out.append(summarize(f"A: breakout + mcap | last {name}", tr, eq, op, no, bench)); out.append("")
    if not a.no_fund:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from stock_screener import fundamentals
        good = {}
        for i, s in enumerate(cols):
            if mc.get(s, 0) < MIN_MCAP: good[s] = False; continue
            try:
                f = fundamentals(s)
                g = f["gates"]; g2 = {k: v for k, v in g.items() if k != "qtr_profit_up"}
                good[s] = all(g2.values())
            except Exception: good[s] = False
            time.sleep(0.3)
        log(f"names passing TODAY's annual fundamental gates: {sum(good.values())}")
        ok_f = ok_mcap & pd.DataFrame({s: [good.get(s, False)] * len(idx) for s in cols}, index=idx)
        for name, st in runs:
            tr, eq, op, no = simulate(P, ok_f, st)
            out.append(summarize(f"B: + today's annual fundamentals (hindsight) | last {name}", tr, eq, op, no, bench)); out.append("")
    msg = "\n".join(out)
    log(msg); telegram(msg)


if __name__ == "__main__":
    main()
