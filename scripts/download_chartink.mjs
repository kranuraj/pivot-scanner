// Opens the Chartink screener in a headless browser and clicks
// "Download -> CSV" in the Backtest History section, the same as a person would.
// Saves the file to data/inbox/chartink-YYYY-MM-DD.csv
//
// Usage: node scripts/download_chartink.mjs [screener-url]
import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';

const URL = process.argv[2] || process.env.SCREENER_URL ||
  'https://chartink.com/screener/richroad-pivot-points-weekly-scan';
const outDir = path.resolve('data/inbox');
fs.mkdirSync(outDir, { recursive: true });
const today = new Date().toISOString().slice(0, 10);

const browser = await chromium.launch();
const context = await browser.newContext({
  acceptDownloads: true,
  viewport: { width: 1600, height: 1000 },
  userAgent:
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36',
});
const page = await context.newPage();

async function shot(name) {
  try { await page.screenshot({ path: `debug-${name}.png`, fullPage: true }); } catch {}
}

try {
  console.log('Opening', URL);
  await page.goto(URL, { waitUntil: 'domcontentloaded', timeout: 90_000 });

  // The backtest section loads after the page; wait for its heading.
  await page.getByText(/backtest history/i).first().waitFor({ timeout: 90_000 });
  await page.getByText(/backtest history/i).first().scrollIntoViewIfNeeded();
  // Give the chart time to fetch its data.
  await page.waitForTimeout(8_000);

  // Open the "Download" dropdown that sits next to Bars / Stocks / Zoom.
  // The page has more than one "Download" button (the results table has its
  // own). Pick the first one that comes AFTER the "Backtest History" heading.
  const heading = page.getByText(/backtest history/i).first();
  const dl = heading.locator(
    'xpath=following::*[self::button or @role="button"][contains(normalize-space(.), "Download")][1]');
  await dl.waitFor({ timeout: 60_000 });
  await dl.click();

  // Click "CSV" in the dropdown and capture the file.
  const csvItem = page.getByText(/^\s*CSV\s*$/).locator('visible=true').first();
  await csvItem.waitFor({ timeout: 15_000 });
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 60_000 }),
    csvItem.click(),
  ]);
  const target = path.join(outDir, `chartink-${today}.csv`);
  await download.saveAs(target);

  const lines = fs.readFileSync(target, 'utf8').trim().split('\n').length;
  console.log(`Saved ${target} (${lines} lines)`);
  const header = fs.readFileSync(target, 'utf8').split('\n')[0];
  console.log('Header:', header);
  if (lines < 2) throw new Error('Downloaded CSV is empty');
  if (!/date/i.test(header)) console.warn('Warning: no Date column; this looks like the results table, not the backtest file');
} catch (err) {
  console.error('Download failed:', err.message);
  await shot('failure');
  process.exitCode = 1;
} finally {
  await browser.close();
}
