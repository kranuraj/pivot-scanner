# RichRoad Pivot Scanner

Every weekday after market close, a GitHub Action:

1. opens the [Chartink screener](https://chartink.com/screener/richroad-pivot-points-weekly-scan) in a headless browser and clicks **Download → CSV** in Backtest History
2. merges the file into `data/history.csv` (the full history is kept, even beyond Chartink's 9-month window)
3. runs `scripts/analyze.py` → `public/insights.json`
4. commits the results, and Vercel redeploys the dashboard

## Dashboard

| Tab | What it shows |
|---|---|
| Buy shortlist | Tier A (strong repeaters), B (sector clusters), C (fresh Largecap breakouts), then the rest as Watch |
| Repeaters | Both of the last 2 weeks, 2+ of the last 4, 3+ of the last 8, plus long-term repeaters not in this week's scan |
| New this week | First appearance ever |
| Sectors | Sector clusters this week, plus a sector × month heatmap with last-4 vs prior-4 week momentum |
| Breadth | Stocks per week, split by cap |
| Performance | 1/2/4-week forward returns and win rate of past signals (needs Yahoo prices) |
| Rules | The exact scoring rules |

The scoring rules are in the docstring at the top of `scripts/analyze.py`.

## Setup (one time)

1. Push this repo to GitHub.
2. GitHub → repo **Settings → Actions → General → Workflow permissions** → choose **Read and write permissions**.
3. On [vercel.com/new](https://vercel.com/new), import the repo. Framework preset: **Other**. No other settings are needed (`vercel.json` serves `public/`).
4. GitHub → **Actions → Daily scan → Run workflow** to test it now.

## If the Chartink download fails

Chartink may block automated browsers or change its page. In that case the workflow run turns red and uploads a screenshot named `chartink-debug` to the run's artifacts.

Manual fallback: download the CSV yourself and upload it to `data/inbox/` on github.com (**Add file → Upload files**). The commit triggers the workflow, which merges the file and rebuilds the dashboard.

## Run locally

```bash
pip install -r requirements.txt
npm install && npx playwright install chromium
node scripts/download_chartink.mjs   # optional
python scripts/ingest.py
python scripts/analyze.py
cd public && python -m http.server 8000
```

Not financial advice. The signals come from rules based on how often and how recently a stock appears in the scan.
