"""Turn data/history.csv into public/insights.json for the dashboard.

Rules (a "week" is Monday to Friday; the scan reprints the same names every
day, so repeats are counted in weeks, not days):

  score = weeks_total + 2*hits_last8 + 3*hits_last4 + 3*hits_last2
          + 0.5*months_active + 3*(in current week)

  Tier A, strong repeater : in current week AND (in both of the last 2 weeks,
                            or >= 2 of last 4 weeks with >= 4 weeks in total)
  Tier B, sector cluster  : in current week, its sector has >= 3 names this
                            week, and the stock hit >= 2 of the last 8 weeks
                            (>= 3 weeks in total)
  Tier C, fresh largecap  : in current week for the first time ever, Largecap
  Watch                   : everything else in the current week

Index ETFs are reported as a market-breadth signal, never as buys.

Prices (optional, via Yahoo Finance) add: last close, weekly pivot levels
(entry/stop/target), and forward returns of past signals so the rules can be
judged on results. Backtest entry = close of the LAST trading day of the
signal week (the weekly candle is only final then), exit after 5/10/20 days.
"""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
HIST = ROOT / "data" / "history.csv"
OUT = ROOT / "public" / "insights.json"

ETF_HINTS = ("BEES", "ETF", "IETF", "NIFTY")


def is_etf(sym: str, sector) -> bool:
    return (isinstance(sector, str) and sector.lower() == "indices") or \
        any(h in sym for h in ETF_HINTS)


def clean(o):
    """Make values JSON-safe."""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        return None if (o is None or math.isnan(o) or math.isinf(o)) else round(float(o), 2)
    if isinstance(o, (pd.Timestamp, datetime)):
        return o.strftime("%Y-%m-%d")
    if o is pd.NaT:
        return None
    return o


# --------------------------------------------------------------------------
# Core stats
# --------------------------------------------------------------------------
def load() -> pd.DataFrame:
    df = pd.read_csv(HIST)
    df["Date"] = pd.to_datetime(df["Date"])
    df["Week"] = df["Date"].dt.to_period("W-SUN").dt.start_time
    df["Month"] = df["Date"].dt.to_period("M").astype(str)
    df["Sector"] = df["Sector"].fillna("Unknown")
    df["Cap"] = df["Cap"].fillna("Unknown")
    return df


def symbol_stats(df: pd.DataFrame, weeks: list) -> pd.DataFrame:
    wi = {w: i for i, w in enumerate(weeks)}
    latest = len(weeks) - 1
    sym_weeks = df.groupby("Symbol")["Week"].apply(lambda s: sorted({wi[w] for w in s}))
    meta = df.sort_values("Date").groupby("Symbol")[["Cap", "Sector"]].last()
    g = df.groupby("Symbol")

    rows = []
    for sym, ws in sym_weeks.items():
        st = set(ws)
        cur = 0
        i = latest
        while i in st:
            cur += 1
            i -= 1
        best = run = 1
        for a, b in zip(ws, ws[1:]):
            run = run + 1 if b == a + 1 else 1
            best = max(best, run)
        rows.append({
            "symbol": sym,
            "weeks": len(ws),
            "w2": sum(1 for w in ws if w > latest - 2),
            "w4": sum(1 for w in ws if w > latest - 4),
            "w8": sum(1 for w in ws if w > latest - 8),
            "streak": cur,
            "best_streak": best,
            "pattern": "".join("█" if j in st else "·" for j in range(latest - 7, latest + 1)),
            "now": latest in st,
        })
    s = pd.DataFrame(rows).set_index("symbol")
    s = s.join(meta)
    s["months"] = g["Month"].nunique()
    s["first_seen"] = g["Date"].min()
    s["last_seen"] = g["Date"].max()
    s["days_this_week"] = df[df["Week"] == weeks[-1]].groupby("Symbol").size()
    s["days_this_week"] = s["days_this_week"].fillna(0).astype(int)
    s["etf"] = [is_etf(sym, sec) for sym, sec in zip(s.index, s["Sector"])]
    s["score"] = (s.weeks + 2 * s.w8 + 3 * s.w4 + 3 * s.w2
                  + 0.5 * s.months + 3 * s.now.astype(int))
    return s


def assign_tiers(s: pd.DataFrame) -> pd.DataFrame:
    cur = s[s.now & ~s.etf]
    sector_counts = cur["Sector"].value_counts()
    tiers, reasons = {}, {}
    for sym, r in cur.iterrows():
        if r.w2 == 2 or (r.w4 >= 2 and r.weeks >= 4):
            tiers[sym] = "A"
            why = []
            if r.w2 == 2:
                why.append("in scan both of the last 2 weeks")
            if r.w4 >= 2:
                why.append(f"{int(r.w4)} of the last 4 weeks")
            why.append(f"{int(r.weeks)} weeks in total")
            reasons[sym] = ", ".join(why)
        elif (sector_counts.get(r.Sector, 0) >= 3 and r.w8 >= 2 and r.weeks >= 3
              and r.Sector != "Unknown"):
            tiers[sym] = "B"
            reasons[sym] = (f"{r.Sector} has {sector_counts[r.Sector]} names this week; "
                            f"stock also hit {int(r.w8)} of the last 8 weeks")
        elif r.weeks == 1 and r.Cap == "Largecap":
            tiers[sym] = "C"
            reasons[sym] = "first ever appearance, Largecap breakout"
        else:
            tiers[sym] = "Watch"
            reasons[sym] = ("first appearance" if r.weeks == 1
                            else f"returned after a gap ({int(r.weeks)} weeks in total)")
    s["tier"] = pd.Series(tiers)
    s["reason"] = pd.Series(reasons)
    return s


# --------------------------------------------------------------------------
# Optional prices
# --------------------------------------------------------------------------
def fetch_prices(symbols: list[str], start: pd.Timestamp) -> dict[str, pd.DataFrame]:
    try:
        import yfinance as yf
    except ImportError:
        print("yfinance not installed, skipping prices")
        return {}
    tickers = [f"{s}.NS" for s in symbols]
    out: dict[str, pd.DataFrame] = {}
    for i in range(0, len(tickers), 150):
        chunk = tickers[i:i + 150]
        try:
            data = yf.download(chunk, start=start.strftime("%Y-%m-%d"), interval="1d",
                               group_by="ticker", auto_adjust=False, progress=False,
                               threads=True)
        except Exception as e:  # network / rate limit
            print("price download failed:", e)
            continue
        for t in chunk:
            try:
                d = data[t] if len(chunk) > 1 else data
                d = d.dropna(subset=["Close"])
                if len(d):
                    out[t[:-3]] = d[["Open", "High", "Low", "Close"]].copy()
            except KeyError:
                pass
    print(f"prices: {len(out)}/{len(symbols)} symbols")
    return out


def pivot_levels(px: pd.DataFrame, this_week: pd.Timestamp) -> dict | None:
    """Classic pivots from the last completed week before `this_week`."""
    prev = px[px.index < this_week]
    if prev.empty:
        return None
    wk_start = prev.index[-1].to_period("W-SUN").start_time
    w = prev[prev.index >= wk_start]
    h, l, c = w["High"].max(), w["Low"].min(), w["Close"].iloc[-1]
    p = (h + l + c) / 3
    return {"P": p, "R1": 2 * p - l, "S1": 2 * p - h,
            "R2": p + (h - l), "S2": p - (h - l)}


def forward_returns(df: pd.DataFrame, prices: dict, weeks: list) -> dict | None:
    """For each (stock, week) signal: entry = close on first day it appeared
    that week; returns after 5, 10 and 20 trading days."""
    if not prices:
        return None
    wi = {w: i for i, w in enumerate(weeks)}
    first = df.sort_values("Date").drop_duplicates(["Symbol", "Week"])
    seen = df.groupby("Symbol")["Week"].apply(lambda s: {wi[w] for w in s}).to_dict()
    recs = []
    for r in first.itertuples():
        px = prices.get(r.Symbol)
        if px is None or is_etf(r.Symbol, r.Sector):
            continue
        # Weekly signals are computed from the whole week's candle, so the
        # signal is only known once the week closes. Enter at the close of the
        # last trading day of the signal week (no look-ahead).
        week_end = r.Week + pd.Timedelta(days=6)
        idx = px.index.searchsorted(week_end, side="right") - 1
        if idx < 0 or px.index[idx] < r.Week or idx >= len(px) - 1:
            continue
        entry = px["Close"].iloc[idx]
        k = wi[r.Week]
        rec = {"symbol": r.Symbol, "week": r.Week, "cap": r.Cap,
               "kind": "Repeat" if any(k - j in seen[r.Symbol] for j in range(1, 5)) else "New"}
        for n, lab in ((5, "r1w"), (10, "r2w"), (20, "r4w")):
            rec[lab] = (px["Close"].iloc[idx + n] / entry - 1) * 100 if idx + n < len(px) else np.nan
        recs.append(rec)
    if not recs:
        return None
    t = pd.DataFrame(recs)

    def summarise(g):
        out = {"signals": int(g["r2w"].notna().sum())}
        for lab in ("r1w", "r2w", "r4w"):
            v = g[lab].dropna()
            out[f"avg_{lab}"] = v.mean() if len(v) else None
            out[f"win_{lab}"] = (v > 0).mean() * 100 if len(v) else None
        return out

    by = {"All signals": summarise(t)}
    for kind in ("Repeat", "New"):
        by[f"{kind} (seen in prior 4 weeks)" if kind == "Repeat" else "New / after long gap"] = \
            summarise(t[t.kind == kind])
    for cap in ("Largecap", "Midcap", "Smallcap"):
        by[cap] = summarise(t[t.cap == cap])
    per_stock = t.groupby("symbol")["r2w"].agg(["mean", "count"])
    per_stock["win"] = t.groupby("symbol")["r2w"].apply(lambda v: (v.dropna() > 0).mean() * 100)
    return {"groups": by, "per_stock": per_stock}


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main() -> None:
    df = load()
    weeks = sorted(df["Week"].unique())
    this_wk, prev_wk = weeks[-1], weeks[-2] if len(weeks) > 1 else None
    s = assign_tiers(symbol_stats(df, weeks))

    # ---- breadth ----
    wk_unique = df.drop_duplicates(["Week", "Symbol"])
    breadth = (wk_unique.groupby(["Week", "Cap"]).size().unstack(fill_value=0))
    breadth["total"] = breadth.sum(axis=1)
    avg = breadth["total"].mean()
    latest_n = int(breadth["total"].iloc[-1])
    rank = int((breadth["total"] >= latest_n).sum())
    breadth_list = [{"week": w, "total": int(r["total"]),
                     **{c: int(r.get(c, 0)) for c in ("Largecap", "Midcap", "Smallcap")}}
                    for w, r in breadth.iterrows()]
    cap_share = {c: (breadth[c].sum() / breadth["total"].sum() * 100) if c in breadth else 0
                 for c in ("Largecap", "Midcap", "Smallcap")}
    cap_now = {c: (breadth[c].iloc[-1] / latest_n * 100) if c in breadth else 0
               for c in ("Largecap", "Midcap", "Smallcap")}
    overlap = len(set(df[df.Week == this_wk].Symbol) & set(df[df.Week == prev_wk].Symbol)) if prev_wk is not None else 0

    # ---- sectors ----
    cur = s[s.now & ~s.etf]
    sector_now = cur["Sector"].value_counts()
    last4, prior4 = weeks[-4:], weeks[-8:-4]
    sec_l4 = wk_unique[wk_unique.Week.isin(last4)].groupby("Sector").size()
    sec_p4 = wk_unique[wk_unique.Week.isin(prior4)].groupby("Sector").size()
    months = sorted(df["Month"].unique())
    sec_month = (df.drop_duplicates(["Month", "Symbol"])
                 .pivot_table(index="Sector", columns="Month", values="Symbol",
                              aggfunc="count", fill_value=0))
    sec_month["total"] = sec_month.sum(axis=1)
    sec_month = sec_month.sort_values("total", ascending=False)
    sector_rows = []
    for sec in sec_month.index:
        sector_rows.append({
            "sector": sec, "now": int(sector_now.get(sec, 0)),
            "last4": int(sec_l4.get(sec, 0)), "prior4": int(sec_p4.get(sec, 0)),
            "months": [int(sec_month.loc[sec, m]) for m in months],
            "total": int(sec_month.loc[sec, "total"]),
            "names_now": sorted(cur[cur.Sector == sec].index.tolist()),
        })
    clusters = [r for r in sector_rows if r["now"] >= 3]
    clusters.sort(key=lambda r: -r["now"])

    # ---- prices (optional) ----
    recent_syms = sorted(set(df[df.Week.isin(weeks[-20:])].Symbol))
    prices = fetch_prices(recent_syms, df["Date"].min() - pd.Timedelta(days=14))
    perf = forward_returns(df, prices, weeks)

    def row(sym):
        r = s.loc[sym]
        d = {"symbol": sym, "cap": r.Cap, "sector": r.Sector, "weeks": r.weeks,
             "months": r.months, "w2": r.w2, "w4": r.w4, "w8": r.w8,
             "pattern": r.pattern, "first_seen": r.first_seen, "last_seen": r.last_seen,
             "score": r.score, "tier": r.get("tier"), "reason": r.get("reason"),
             "days_this_week": r.days_this_week}
        px = prices.get(sym)
        if px is not None and len(px):
            d["close"] = px["Close"].iloc[-1]
            lv = pivot_levels(px, this_wk)
            if lv:
                stop = lv["S1"] if d["close"] > lv["S1"] else lv["S2"]
                d.update({"pivot": lv["P"], "r1": lv["R1"], "r2": lv["R2"], "s1": stop})
                d["stop_pct"] = (stop / d["close"] - 1) * 100
                tgt = next((x for x in (lv["R1"], lv["R2"]) if x > d["close"]), None)
                d["target_pct"] = (tgt / d["close"] - 1) * 100 if tgt else None
                d["extended"] = tgt is None  # already above R2: don't chase
        if perf is not None and sym in perf["per_stock"].index:
            ps = perf["per_stock"].loc[sym]
            d["past_avg_2w"] = ps["mean"]
            d["past_win_2w"] = ps["win"]
            d["past_signals"] = ps["count"]
        return d

    def rows(idx):
        return [row(x) for x in idx]

    ordered = cur.sort_values("score", ascending=False)
    shortlist = {t: rows(ordered[ordered.tier == t].index) for t in ("A", "B", "C")}
    watch = rows(ordered[ordered.tier == "Watch"].index)
    both2 = rows(s[(s.w2 == 2) & ~s.etf].sort_values("score", ascending=False).index)
    rep4 = rows(s[(s.w4 >= 2) & ~s.etf].sort_values("score", ascending=False).index)
    rep8 = rows(s[(s.w8 >= 3) & ~s.etf].sort_values("score", ascending=False).index)
    new = rows(cur[cur.weeks == 1].sort_values(["Cap", "days_this_week"], ascending=[True, False]).index)
    longterm = rows(s[~s.now & ~s.etf].sort_values(["weeks", "score"], ascending=False).head(20).index)
    etfs_now = sorted(s[s.now & s.etf].index.tolist())

    # ---- plain-English insights ----
    notes = []
    mood = ("much broader than usual" if latest_n > 1.5 * avg else
            "broader than usual" if latest_n > 1.1 * avg else
            "narrower than usual" if latest_n < 0.7 * avg else "about average")
    notes.append(f"{latest_n} stocks are in this week's scan against an average of {avg:.0f}: "
                 f"the market move is {mood} (#{rank} of {len(weeks)} weeks).")
    if etfs_now:
        notes.append(f"Index ETFs triggered ({', '.join(etfs_now)}), so the index itself is crossing weekly pivots.")
    lc_now, lc_avg = cap_now.get("Largecap", 0), cap_share.get("Largecap", 0)
    if lc_now > lc_avg + 8:
        notes.append(f"Largecaps are {lc_now:.0f}% of this week's list against {lc_avg:.0f}% normally: money is rotating into bigger names.")
    elif cap_now.get("Smallcap", 0) > cap_share.get("Smallcap", 0) + 8:
        notes.append(f"Smallcaps are {cap_now['Smallcap']:.0f}% of this week's list against {cap_share['Smallcap']:.0f}% normally: risk appetite is high.")
    if clusters:
        notes.append("Sector clusters this week: " + "; ".join(
            f"{c['sector']} ({c['now']})" for c in clusters[:5]) + ".")
    rising = sorted((r for r in sector_rows if r["last4"] >= 6 and r["last4"] >= 1.5 * max(r["prior4"], 1)),
                    key=lambda r: -r["last4"])
    fading = sorted((r for r in sector_rows if r["prior4"] >= 6 and r["last4"] <= 0.5 * r["prior4"]),
                    key=lambda r: -r["prior4"])
    if rising:
        notes.append("Rising sectors (last 4 weeks vs the 4 before): " + ", ".join(
            f"{r['sector']} {r['prior4']}→{r['last4']}" for r in rising[:5]) + ".")
    if fading:
        notes.append("Fading sectors: " + ", ".join(
            f"{r['sector']} {r['prior4']}→{r['last4']}" for r in fading[:5]) + ". Be careful with new signals here.")
    notes.append(f"Only {overlap} stocks carried over from last week. Signals rarely last two weeks in a row, "
                 f"so a back-to-back hit ({len(both2)} stocks) is the stronger signal.")
    if perf:
        g = perf["groups"]
        rp, nw = g.get("Repeat (seen in prior 4 weeks)"), g.get("New / after long gap")
        if rp and nw and rp["win_r2w"] is not None and nw["win_r2w"] is not None:
            better = "Repeat" if rp["avg_r2w"] > nw["avg_r2w"] else "New"
            notes.append(f"Backtest: 2-week win rate is {rp['win_r2w']:.0f}% for repeat signals and "
                         f"{nw['win_r2w']:.0f}% for new ones (avg {rp['avg_r2w']:+.1f}% vs {nw['avg_r2w']:+.1f}%). "
                         f"{better} signals have done better on average so far.")

    out = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "data_from": df["Date"].min(), "data_to": df["Date"].max(),
        "current_week": this_wk, "weeks_count": len(weeks),
        "symbols_count": int(s.shape[0]), "rows": int(len(df)),
        "prices_available": bool(prices),
        "insights": notes,
        "breadth": {"weeks": breadth_list, "average": avg, "latest": latest_n, "rank": rank,
                    "cap_share_avg": cap_share, "cap_share_now": cap_now,
                    "carried_over": overlap},
        "etfs_now": etfs_now,
        "shortlist": shortlist,
        "watch": watch,
        "repeaters": {"both_last_2": both2, "two_of_last_4": rep4, "three_of_last_8": rep8},
        "new_entries": new,
        "long_term_not_now": longterm,
        "sectors": {"months": months, "rows": sector_rows, "clusters": clusters},
        "performance": perf["groups"] if perf else None,
        "rules": __doc__,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(clean(out), ensure_ascii=False, indent=1))
    print(f"wrote {OUT} | week {this_wk.date()} | {latest_n} stocks | "
          f"A={len(shortlist['A'])} B={len(shortlist['B'])} C={len(shortlist['C'])}")


if __name__ == "__main__":
    main()
