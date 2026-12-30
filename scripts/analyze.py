"""Turn data/history.csv into public/insights.json for the dashboard.

Each stock in this week's scan gets points (a "week" is Monday to Friday; the
scan reprints the same names every day, so repeats are counted in weeks):

  +2  Back-to-back       also in last week's scan
  +1  Fresh breakout     no hit in the previous 8 weeks
  -2  Retry              last hit 2-4 weeks ago (broke out, failed, trying again)
  +1  Midcap             best cap group in the backtest
  -1  Smallcap           weakest cap group
  +1  Strong week        weekly gain of 10% or more        (needs prices)
  +1  Closed at the high close in the top 10% of the week's range (needs prices)

  Tier A = 3+ points, Tier B = 2, Tier C = 1, Watch = 0 or less.

These factors were chosen because each one held up in BOTH halves of the
Mar-Nov 2026 backtest. Factors that did not hold up (sector clusters, being
near a 20-day high, how often a stock repeated overall) are shown for
information only and do not change the tier.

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

MAX_RISK = 0.08  # widest stop-loss allowed, as a fraction of the close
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


POINTS_HELP = [
    ("Back-to-back", "+2", "also in last week's scan: the breakout is holding"),
    ("Fresh", "+1", "first hit in 8+ weeks: a new breakout"),
    ("Retry", "-2", "last hit 2-4 weeks ago: it broke out, failed and is trying again"),
    ("Midcap", "+1", "best cap group in the backtest"),
    ("Smallcap", "-1", "weakest cap group; lowest win rate"),
    ("Strong week", "+1", "up 10%+ on the week: real demand behind the move"),
    ("Closed at the high", "+1", "closed in the top 10% of the week's range: no selling into the close"),
]
TIER_OF = lambda pts: "A" if pts >= 3 else "B" if pts == 2 else "C" if pts == 1 else "Watch"


def signal_features(df: pd.DataFrame, weeks: list, prices: dict) -> pd.DataFrame:
    """One row per (stock, week) signal with its points. Uses only information
    available at the end of that week, so it can be backtested honestly."""
    wi = {w: i for i, w in enumerate(weeks)}
    seen = df.groupby("Symbol")["Week"].apply(lambda s: {wi[w] for w in s}).to_dict()
    first = df.sort_values("Date").drop_duplicates(["Symbol", "Week"])
    recs = []
    for r in first.itertuples():
        k = wi[r.Week]
        st = seen[r.Symbol]
        prior = [k - j for j in range(1, 9) if k - j in st]
        last = max(prior) if prior else None
        f = {"symbol": r.Symbol, "week": r.Week, "cap": r.Cap, "sector": r.Sector,
             "etf": is_etf(r.Symbol, r.Sector),
             "b2b": last == k - 1, "fresh": last is None,
             "retry": last is not None and k - 4 <= last <= k - 2,
             "wk_ret": np.nan, "close_pos": np.nan}
        px = prices.get(r.Symbol)
        if px is not None:
            week_end = r.Week + pd.Timedelta(days=6)
            i0 = px.index.searchsorted(r.Week)
            i1 = px.index.searchsorted(week_end, side="right") - 1
            if i0 >= 1 and i1 >= i0:
                wk = px.iloc[i0:i1 + 1]
                c = px["Close"].values
                f["wk_ret"] = (c[i1] / c[i0 - 1] - 1) * 100
                rng = wk["High"].max() - wk["Low"].min()
                f["close_pos"] = (c[i1] - wk["Low"].min()) / rng if rng > 0 else 1.0
                for n, lab in ((5, "r1w"), (10, "r2w"), (20, "r4w")):
                    f[lab] = (c[i1 + n] / c[i1] - 1) * 100 if i1 + n < len(c) else np.nan
        recs.append(f)
    t = pd.DataFrame(recs)
    for lab in ("r1w", "r2w", "r4w"):
        if lab not in t:
            t[lab] = np.nan
    t["strong"] = t["wk_ret"] >= 10
    t["top_close"] = t["close_pos"] >= 0.9
    t["points"] = (2 * t.b2b + 1 * t.fresh - 2 * t.retry
                   + (t.cap == "Midcap").astype(int) - (t.cap == "Smallcap").astype(int)
                   + t.strong.astype(int) + t.top_close.astype(int))
    t["tier"] = t["points"].map(TIER_OF)
    return t


def explain(f) -> str:
    bits = []
    if f.b2b: bits.append("back-to-back +2")
    if f.fresh: bits.append("fresh breakout +1")
    if f.retry: bits.append("retry after failing −2")
    if f.cap == "Midcap": bits.append("Midcap +1")
    if f.cap == "Smallcap": bits.append("Smallcap −1")
    if f.strong: bits.append(f"strong week {f.wk_ret:+.0f}% +1")
    if f.top_close: bits.append("closed at week high +1")
    if not bits: bits.append("no edge factors")
    return f"{int(f.points):+d} pts: " + ", ".join(bits)


def assign_tiers(s: pd.DataFrame, feats: pd.DataFrame, this_wk) -> pd.DataFrame:
    cur = feats[(feats.week == this_wk) & ~feats.etf].set_index("symbol")
    s["points"] = cur["points"]
    s["tier"] = cur["tier"]
    s["reason"] = pd.Series({sym: explain(f) for sym, f in cur.iterrows()})
    s["wk_ret"] = cur["wk_ret"]
    return s


# --------------------------------------------------------------------------
# Optional prices
# --------------------------------------------------------------------------
def _download(symbols: list[str], start: pd.Timestamp) -> dict[str, pd.DataFrame]:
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
    return out


PRICE_CACHE = ROOT / ".cache" / "prices.pkl"


def fetch_prices(symbols: list[str], start: pd.Timestamp) -> dict[str, pd.DataFrame]:
    """Daily prices from `start`, using a local cache so a daily run only
    downloads the last few days instead of every stock's full history."""
    import pickle
    cache: dict[str, pd.DataFrame] = {}
    try:
        cache = pickle.loads(PRICE_CACHE.read_bytes())
    except Exception:
        pass
    covered = [s for s in symbols if s in cache and len(cache[s]) and cache[s].index[0] <= start + pd.Timedelta(days=5)]
    missing = [s for s in symbols if s not in set(covered)]
    fresh: dict[str, pd.DataFrame] = {}
    if covered:
        # Re-fetch a week of overlap so late corrections from Yahoo replace old rows.
        since = min(cache[s].index[-1] for s in covered) - pd.Timedelta(days=7)
        fresh.update(_download(covered, since))
    if missing:
        fresh.update(_download(missing, start))
    for s, d in fresh.items():
        old = cache.get(s)
        merged = d if old is None else pd.concat([old[old.index < d.index[0]], d])
        cache[s] = merged[~merged.index.duplicated(keep="last")]
    try:
        PRICE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        PRICE_CACHE.write_bytes(pickle.dumps(cache))
    except Exception as e:
        print("could not save price cache:", e)
    out = {s: cache[s][cache[s].index >= start] for s in symbols if s in cache and len(cache[s])}
    print(f"prices: {len(out)}/{len(symbols)} symbols "
          f"({len(covered)} from cache + recent days, {len(missing)} full downloads)")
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


def summarise(g: pd.DataFrame) -> dict:
    out = {"signals": int(g["r2w"].notna().sum())}
    for lab in ("r1w", "r2w", "r4w"):
        v = g[lab].dropna()
        out[f"avg_{lab}"] = v.mean() if len(v) else None
        out[f"win_{lab}"] = (v > 0).mean() * 100 if len(v) else None
    return out


def performance(feats: pd.DataFrame, weeks: list) -> dict | None:
    t = feats[~feats.etf & feats["r2w"].notna()]
    if t.empty:
        return None
    by = {"All signals": summarise(t)}
    for tier, name in (("A", "Tier A (3+ pts)"), ("B", "Tier B (2 pts)"),
                       ("C", "Tier C (1 pt)"), ("Watch", "Watch (0 or less)")):
        by[name] = summarise(t[t.tier == tier])
    for cap in ("Largecap", "Midcap", "Smallcap"):
        by[cap] = summarise(t[t.cap == cap])
    by["Back-to-back"] = summarise(t[t.b2b])
    by["Retry (failed, trying again)"] = summarise(t[t.retry])
    by["Strong week (+10%)"] = summarise(t[t.strong])
    # Is the edge still working? Compare the most recent 8 weeks with signals
    # that are complete, against everything before.
    done = sorted(t["week"].unique())
    recent = set(done[-8:])
    by["Recent 8 weeks"] = summarise(t[t.week.isin(recent)])
    by["Earlier weeks"] = summarise(t[~t.week.isin(recent)])
    by["Recent 8 weeks, Tier A"] = summarise(t[t.week.isin(recent) & (t.tier == "A")])
    per_stock = t.groupby("symbol")["r2w"].agg(["mean", "count"])
    per_stock["win"] = t.groupby("symbol")["r2w"].apply(lambda v: (v > 0).mean() * 100)
    return {"groups": by, "per_stock": per_stock,
            "edge_recent": by["Recent 8 weeks"]["avg_r2w"],
            "edge_earlier": by["Earlier weeks"]["avg_r2w"]}


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main() -> None:
    df = load()
    weeks = sorted(df["Week"].unique())
    this_wk, prev_wk = weeks[-1], weeks[-2] if len(weeks) > 1 else None
    recent_syms = sorted(set(df[df.Week.isin(weeks[-30:])].Symbol))
    prices = fetch_prices(recent_syms, df["Date"].min() - pd.Timedelta(days=14))
    feats = signal_features(df, weeks, prices)
    s = assign_tiers(symbol_stats(df, weeks), feats, this_wk)
    perf = performance(feats, weeks)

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

    def row(sym):
        r = s.loc[sym]
        d = {"symbol": sym, "cap": r.Cap, "sector": r.Sector, "weeks": r.weeks,
             "months": r.months, "w2": r.w2, "w4": r.w4, "w8": r.w8,
             "pattern": r.pattern, "first_seen": r.first_seen, "last_seen": r.last_seen,
             "score": r.score, "tier": r.get("tier"), "reason": r.get("reason"),
             "days_this_week": r.days_this_week, "points": r.get("points"),
             "wk_ret": r.get("wk_ret")}
        px = prices.get(sym)
        if px is not None and len(px):
            d["close"] = px["Close"].iloc[-1]
            lv = pivot_levels(px, this_wk)
            if lv:
                stop = lv["S1"] if d["close"] > lv["S1"] else lv["S2"]
                # After a big week S1 can be 20%+ away; never risk more than 8%.
                stop = max(stop, d["close"] * (1 - MAX_RISK))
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

    ordered = cur.assign(_p=cur["points"].fillna(-9)).sort_values(["_p", "score"], ascending=False)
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
    retries = cur[cur["points"].notna() & (cur["reason"].str.contains("retry", na=False))]
    if len(retries):
        notes.append(f"{len(retries)} stocks this week are retries (broke out 2-4 weeks ago, failed, and are back). "
                     "Historically a weak setup, so they lose 2 points.")
    if perf:
        g = perf["groups"]
        a, allg = g.get("Tier A (3+ pts)"), g["All signals"]
        if a and a["avg_r2w"] is not None:
            notes.append(f"Backtest: Tier A signals averaged {a['avg_r2w']:+.1f}% after 2 weeks "
                         f"({a['win_r2w']:.0f}% winners) against {allg['avg_r2w']:+.1f}% for all signals.")
        er, ee = perf["edge_recent"], perf["edge_earlier"]
        if er is not None and ee is not None and er < 0.5 * ee:
            notes.append(f"Caution: the scan's edge has faded. Signals from the last 8 completed weeks averaged "
                         f"{er:+.1f}% after 2 weeks against {ee:+.1f}% before. Trade smaller, hold about 2 weeks, "
                         "and take only Tier A until this recovers.")
    if latest_n < 0.6 * avg:
        notes.append(f"Narrow week ({latest_n} stocks). In the backtest, very narrow weeks (the 12-48 stock weeks of "
                     "late Sep-Oct) lagged the Nifty by 6-10% over the next 2 weeks: the scan was catching laggards "
                     "while the index rallied. Skip or trade very small.")
    elif latest_n > 1.5 * avg:
        notes.append(f"Broad week ({latest_n} stocks). Weeks with 110+ stocks have had the best follow-through "
                     "in the backtest (about 58% of signals up after 2 weeks).")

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
        "points_help": [{"factor": a, "points": b, "why": c} for a, b, c in POINTS_HELP],
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(clean(out), ensure_ascii=False, indent=1))
    print(f"wrote {OUT} | week {this_wk.date()} | {latest_n} stocks | "
          f"A={len(shortlist['A'])} B={len(shortlist['B'])} C={len(shortlist['C'])}")


if __name__ == "__main__":
    main()
