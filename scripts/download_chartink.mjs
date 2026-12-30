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

// GitHub's Ubuntu machines already have Google Chrome, so use it and skip
// downloading a browser. Fall back to Playwright's own Chromium elsewhere.
let browser;
try {
  browser = await chromium.launch({ channel: 'chrome' });
} catch {
  browser = await chromium.launch();
}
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

// Close cookie banners, ad overlays, login prompts and similar popups that
// can sit on top of the Download button.
async function clearOverlays() {
  await page.keyboard.press('Escape').catch(() => {});
  const closers = page.locator([
    'button:has-text("Accept")', 'button:has-text("Got it")', 'button:has-text("I agree")',
    'button:has-text("Close")', 'button:has-text("No thanks")', 'button:has-text("Not now")',
    '[aria-label="Close"]', '[aria-label="close"]', '.modal .close', '.btn-close',
  ].join(', '));
  const n = await closers.count().catch(() => 0);
  for (let i = 0; i < n; i++) {
    const c = closers.nth(i);
    if (await c.isVisible().catch(() => false)) await c.click({ timeout: 2_000 }).catch(() => {});
  }
}

// Report what is sitting on top of an element (shows up in the Actions log).
async function whatCovers(loc) {
  return loc.evaluate(el => {
    const r = el.getBoundingClientRect();
    const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    if (!top || top === el || el.contains(top)) return 'nothing';
    const d = top.closest('[class],[id]') || top;
    return `${d.tagName.toLowerCase()}#${d.id}.${String(d.className).slice(0, 80)} "${(d.innerText || '').trim().slice(0, 80)}"`;
  }).catch(e => 'unknown: ' + e.message);
}

// Try a normal click, then a forced click, then a JS click.
async function robustClick(loc, label) {
  await loc.scrollIntoViewIfNeeded().catch(() => {});
  try { await loc.click({ timeout: 8_000 }); return; } catch (e) {
    console.log(`${label}: normal click blocked, covered by: ${await whatCovers(loc)}`);
  }
  await clearOverlays();
  try { await loc.click({ timeout: 5_000, force: true }); return; } catch {}
  await loc.evaluate(el => el.click());
}

async function attempt() {
  console.log('Opening', URL);
  await page.goto(URL, { waitUntil: 'domcontentloaded', timeout: 90_000 });

  // The backtest section loads after the page; wait for its heading.
  const heading = page.getByText(/backtest history/i).first();
  await heading.waitFor({ timeout: 90_000 });
  await heading.scrollIntoViewIfNeeded();
  // Give the chart time to fetch its data, then clear any popups.
  await page.waitForTimeout(8_000);
  await clearOverlays();

  // Open the "Download" dropdown that comes after the "Backtest History" heading.
  const dl = heading.locator(
    'xpath=following::*[self::button or @role="button"][contains(normalize-space(.), "Download")][1]');
  await dl.waitFor({ timeout: 60_000 });
  await robustClick(dl, 'Download');

  // Click "CSV" in the dropdown and capture the file.
  const csvItem = page.getByText(/^\s*CSV\s*$/).locator('visible=true').first();
  await csvItem.waitFor({ timeout: 15_000 });
  const [download] = await Promise.all([
    page.waitForEvent('download', { timeout: 60_000 }),
    robustClick(csvItem, 'CSV'),
  ]);
  const target = path.join(outDir, `chartink-${today}.csv`);
  await download.saveAs(target);

  const lines = fs.readFileSync(target, 'utf8').trim().split('\n').length;
  console.log(`Saved ${target} (${lines} lines)`);
  const header = fs.readFileSync(target, 'utf8').split('\n')[0];
  console.log('Header:', header);
  if (lines < 2) throw new Error('Downloaded CSV is empty');
  if (!/date/i.test(header)) console.warn('Note: no Date column; this is the results table (today\'s list), which is expected');
}

try {
  let lastErr;
  for (let i = 1; i <= 3; i++) {
    try { await attempt(); lastErr = null; break; } catch (e) {
      lastErr = e;
      console.log(`Attempt ${i} failed: ${e.message.split('\n')[0]}`);
      await shot(`attempt${i}`);
    }
  }
  if (lastErr) throw lastErr;
} catch (err) {
  console.error('Download failed:', err.message);
  await shot('failure');
  process.exitCode = 1;
} finally {
  await browser.close();
}
