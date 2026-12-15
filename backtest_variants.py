#!/usr/bin/env python3
"""Variants of the 52-week-high system (price rules only). Same biases as backtest_52w.py."""
import os, sys, time
import numpy as np
import pandas as pd
import yfinance as yf
from backtest_52w import (universe, load_prices, telegram, log, CAPITAL, LOOKBACK, MIN_MCAP, COST_RT)


def sim(P, ok, start, regime=None, rank="break", sl=0.10, tp=0.20, trail=None, maxpos=10):
    O, H, L, C = (P[k].values for k in ("Open", "High", "Low", "Close"))
    dates = P["Close"].index; T, N = C.shape
    slot = CAPITAL / maxpos
    hh = pd.DataFrame(H).rolling(LOOKBACK).max().shift(1).values
    mom = pd.DataFrame(C).pct_change(126).values
    with np.errstate(invalid="ignore"):
        brk = C > hh
        fresh = brk & ~np.vstack([np.zeros((1, N), bool), brk[:-1]])
        strength = C / hh - 1.0
    fresh &= ok.values
    if regime is not None:
        fresh &= regime.reindex(dates).fillna(False).values[:, None]
    score = strength if rank == "break" else np.nan_to_num(mom, nan=-9)
    t0 = max(int(np.searchsorted(dates, pd.Timestamp(start))), LOOKBACK + 2)
    pos, realized, eq, tr = {}, 0.0, [], []
    for t in range(t0, T):
        free = maxpos - len(pos)
        if free > 0:
            c = [j for j in np.where(fresh[t - 1])[0] if j not in pos and np.isfinite(O[t, j]) and O[t, j] > 0]
            c.sort(key=lambda j: -score[t - 1, j])
            for j in c[:free]:
                pos[j] = [O[t, j], max(int(slot // O[t, j]), 1), t, O[t, j]]   # entry, qty, t_in, peak
        for j in list(pos):
            e, q, td, peak = pos[j]
            o, h, l = O[t, j], H[t, j], L[t, j]
            if not np.isfinite(o): continue
            stop = e * (1 - sl)
            if trail: stop = max(stop, peak * (1 - trail))
            tgt = None if trail else e * (1 + tp)
            px = None
            if td < t and o <= stop: px = o
            elif td < t and tgt and o >= tgt: px = o
            elif l <= stop: px = stop
            elif tgt and h >= tgt: px = tgt
            if px is not None:
                p = (px - e) * q - COST_RT * e * q
                tr.append(p); realized += p; del pos[j]
            else:
                pos[j][3] = max(peak, h)
        mtm = sum((C[t, j] - v[0]) * v[1] for j, v in pos.items() if np.isfinite(C[t, j]))
        eq.append(CAPITAL + realized + mtm)
    eq = pd.Series(eq, index=dates[t0:])
    yrs = (eq.index[-1] - eq.index[0]).days / 365.25
    tr = np.array(tr)
    w, l = tr[tr > 0].sum(), -tr[tr <= 0].sum()
    return dict(n=len(tr), win=(tr > 0).mean() * 100 if len(tr) else 0, pf=w / l if l else np.inf,
                net=(eq.iloc[-1] / CAPITAL - 1) * 100, cagr=((eq.iloc[-1] / CAPITAL) ** (1 / yrs) - 1) * 100,
                dd=(eq / eq.cummax() - 1).min() * 100)


def main():
    syms = universe(); log(f"universe {len(syms)}")
    P = load_prices(syms)
    P = {k: v.dropna(how="all").sort_index() for k, v in P.items()}
    idx = P["Close"].index
    for k in P: P[k] = P[k].reindex(idx)
    nifty = yf.download("^NSEI", period="6y", interval="1d", auto_adjust=True, progress=False)["Close"].squeeze()
    nifty = nifty.reindex(idx).ffill()
    reg200 = nifty > nifty.rolling(200).mean()
    reg100 = nifty > nifty.rolling(100).mean()
    mc = {}
    for s in P["Close"].columns:
        try: mc[s] = float(yf.Ticker(s + ".NS").fast_info.get("marketCap") or 0)
        except Exception: mc[s] = 0.0
    cl = P["Close"].ffill()
    ok = (cl / cl.iloc[-1] * pd.Series(mc)) >= MIN_MCAP
    V = [("0 baseline (SL10 TP20, 10 slots)", {}),
         ("1 + NIFTY>200DMA filter", dict(regime=reg200)),
         ("2 + NIFTY>100DMA filter", dict(regime=reg100)),
         ("3 rank by 6m momentum", dict(rank="mom")),
         ("4 trailing 15% instead of TP", dict(trail=0.15)),
         ("5 trailing 20% instead of TP", dict(trail=0.20)),
         ("6 NIFTY>200DMA + trail 15%", dict(regime=reg200, trail=0.15)),
         ("7 NIFTY>200DMA + trail 15% + mom rank", dict(regime=reg200, trail=0.15, rank="mom")),
         ("8 SL7 TP20", dict(sl=0.07)),
         ("9 NIFTY>200DMA, SL7 TP20", dict(regime=reg200, sl=0.07))]
    end = idx[-1]
    wins = [("3y", end - pd.DateOffset(years=3)), ("2y", end - pd.DateOffset(years=2))]
    out = ["52W-high VARIANTS (price rules; net = % on Rs 1L; same biases as before)",
           "NIFTY50 buy&hold: " + ", ".join(f"{n} {(nifty.iloc[-1]/nifty.loc[:s].iloc[-1]-1)*100:.0f}%" for n, s in wins), ""]
    for name, kw in V:
        row = []
        for wn, st in wins:
            r = sim(P, ok, st, **kw)
            row.append(f"{wn}: net {r['net']:.0f}% cagr {r['cagr']:.0f}% dd {r['dd']:.0f}% pf {r['pf']:.2f} n{r['n']} w{r['win']:.0f}%")
        out.append(name + "\n   " + "\n   ".join(row))
    msg = "\n".join(out); log(msg); telegram(msg)


if __name__ == "__main__":
    main()
