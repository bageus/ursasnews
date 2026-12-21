// Screenshot a news article page and save its og:image.
// Usage: node video/screenshot.js <url> <out-dir> <name>
//   -> <out-dir>/<name>_page.png (top of the article), <out-dir>/<name>_image.<ext> (og:image, if any)
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const [url, outDir, name] = process.argv.slice(2);
if (!url || !outDir || !name) {
  console.error('usage: node video/screenshot.js <url> <out-dir> <name>');
  process.exit(2);
}

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch();
  const ctx = await browser.newContext({
    viewport: { width: 1000, height: 1600 },
    deviceScaleFactor: 1.5,
    userAgent: 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36',
  });
  const page = await ctx.newPage();
  const res = await page.goto(url, { timeout: 45000, waitUntil: 'domcontentloaded' });
  if (!res || res.status() >= 400) throw new Error(`HTTP ${res && res.status()} for ${url}`);
  await page.waitForTimeout(3000);
  // dismiss consent dialogs / sticky overlays that would cover the article
  for (const label of ['Accept all', 'Accept', 'I agree', 'Agree', 'Got it', 'Reject all']) {
    const b = page.getByRole('button', { name: label, exact: true }).first();
    if (await b.isVisible().catch(() => false)) { await b.click().catch(() => {}); await page.waitForTimeout(800); break; }
  }
  await page.addStyleTag({ content: '[class*="cookie" i],[id*="cookie" i],[class*="consent" i],[id*="consent" i],[class*="sticky" i][class*="ad" i]{display:none!important}' });
  // frame the article column, starting at the headline (skips side rails and empty ad slots)
  const box = await page.evaluate(() => {
    const h = document.querySelector('article h1, main h1, h1');
    if (!h) return { x: 0, y: 0, width: 1000 };
    const col = h.closest('article') || h.parentElement;
    const r = col.getBoundingClientRect();
    const x = Math.max(0, r.left - 24);
    return { x, y: Math.max(0, h.getBoundingClientRect().top + window.scrollY - 40), width: Math.min(1000 - x, r.width + 48) };
  });
  await page.screenshot({ path: path.join(outDir, `${name}_page.png`), clip: { ...box, height: 2200 }, fullPage: true });

  const og = await page.evaluate(() => document.querySelector('meta[property="og:image"]')?.content || '');
  if (og) {
    // load through the browser (same network path as the page), not ctx.request
    const r = await (await ctx.newPage()).goto(og, { timeout: 20000 }).catch((e) => console.error(`og:image: ${e.message.split('\n')[0]}`));
    if (r && r.ok()) {
      const ext = (r.headers()['content-type'] || '').includes('png') ? 'png' : 'jpg';
      fs.writeFileSync(path.join(outDir, `${name}_image.${ext}`), await r.body());
    }
  }
  console.log(JSON.stringify({ url, title: await page.title(), og_image: og }));
  await browser.close();
})().catch((e) => { console.error(e.message); process.exit(1); });
