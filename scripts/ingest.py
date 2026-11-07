"""Merge every CSV in data/inbox/ into data/history.csv.

Accepts the Chartink backtest export ("Date","Symbol","Marketcapname","Sector",
dates as DD-MM-YYYY). Processed files are moved to data/snapshots/.
"""
from pathlib import Path
import re
import shutil
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
INBOX = ROOT / "data" / "inbox"
SNAP = ROOT / "data" / "snapshots"
HIST = ROOT / "data" / "history.csv"


def read_export(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, encoding="utf-8-sig")
    df.columns = [c.strip().lower() for c in df.columns]
    rename = {"date": "Date", "symbol": "Symbol", "marketcapname": "Cap",
              "market cap": "Cap", "sector": "Sector", "nsecode": "Symbol"}
    df = df.rename(columns=rename)
    print(f"{path.name}: columns {list(df.columns)}")
    if "Symbol" not in df.columns:
        raise ValueError(f"{path.name}: no Symbol column in {list(df.columns)}")
    if "Date" not in df.columns:
        # Results-table export (today's list only): stamp it with the file's date.
        m = re.search(r"(\d{4}-\d{2}-\d{2})", path.name)
        df["Date"] = m.group(1) if m else pd.Timestamp.today().strftime("%Y-%m-%d")
        print(f"{path.name}: no Date column, treating as today's scan ({df['Date'].iloc[0]})")
    for col in ("Cap", "Sector"):
        if col not in df.columns:
            df[col] = None
    iso = df["Date"].astype(str).str.match(r"\d{4}-\d{2}-\d{2}$")
    df["Date"] = pd.to_datetime(df["Date"], dayfirst=not iso.all(), errors="coerce")
    df = df.dropna(subset=["Date", "Symbol"])
    df["Date"] = df["Date"].dt.strftime("%Y-%m-%d")
    df["Symbol"] = df["Symbol"].astype(str).str.strip().str.upper()
    return df[["Date", "Symbol", "Cap", "Sector"]]


def main() -> None:
    hist = pd.read_csv(HIST) if HIST.exists() else pd.DataFrame(
        columns=["Date", "Symbol", "Cap", "Sector"])
    files = sorted(p for p in INBOX.glob("*.csv"))
    if not files:
        print("Inbox empty, nothing to ingest")
        return
    SNAP.mkdir(parents=True, exist_ok=True)
    known = hist.dropna(subset=["Sector"]).drop_duplicates("Symbol", keep="last").set_index("Symbol")
    frames = [hist]
    for f in files:
        new = read_export(f)
        for col in ("Cap", "Sector"):
            new[col] = new[col].fillna(new["Symbol"].map(known[col]))
        print(f"{f.name}: {len(new)} rows, {new.Date.min()} to {new.Date.max()}")
        frames.append(new)
        shutil.move(str(f), SNAP / f.name)
    # Newest file wins when the same Date+Symbol appears twice.
    merged = (pd.concat(frames, ignore_index=True)
              .drop_duplicates(["Date", "Symbol"], keep="last")
              .sort_values(["Date", "Symbol"]))
    merged.to_csv(HIST, index=False)
    print(f"history.csv: {len(hist)} -> {len(merged)} rows")


if __name__ == "__main__":
    main()
