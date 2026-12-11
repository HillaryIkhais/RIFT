// Export logo PNGs (transparent + app-icon variants) via Chromium screenshots.
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { chromium } from 'playwright';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const server = http.createServer((req, res) => {
  const rel = req.url.split('?')[0].replace(/^\//, '');
  const file = path.join(HERE, rel);
  if (!file.startsWith(HERE) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { 'Content-Type': 'image/svg+xml' });
  fs.createReadStream(file).pipe(res);
});

function cachedChromium() {
  const cache = path.join(process.env.HOME, 'Library/Caches/ms-playwright');
  if (!fs.existsSync(cache)) return null;
  const dirs = fs.readdirSync(cache).filter(d => /^chromium-\d+$/.test(d))
    .sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) {
    const p = path.join(cache, d, 'chrome-mac-arm64', 'Google Chrome for Testing.app',
      'Contents', 'MacOS', 'Google Chrome for Testing');
    if (fs.existsSync(p)) return p;
  }
  return null;
}

// [output, svg, displayWidth, displayHeight, kind]
// kind 'alpha': transparent PNG of the artwork only.
// kind 'icon': artwork centered on a dark rounded square (radius 22.5%).
const SPECS = [
  ['mark-dark-1024.png', 'mark-dark.svg', 1024, 1024, 'alpha'],
  ['mark-light-1024.png', 'mark-light.svg', 1024, 1024, 'alpha'],
  ['lockup-dark-2048.png', 'lockup-dark.svg', 2048, 754, 'alpha'],
  ['lockup-light-2048.png', 'lockup-light.svg', 2048, 754, 'alpha'],
  ['favicon-32.png', 'mark-dark.svg', 32, 32, 'alpha'],
  ['apple-touch-icon-180.png', 'mark-dark.svg', 180, 180, 'icon'],
  ['avatar-512.png', 'mark-dark.svg', 512, 512, 'icon'],
];

async function main() {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  const exe = cachedChromium();
  const browser = await chromium.launch(exe ? { executablePath: exe } : {});
  const page = await browser.newPage({ viewport: { width: 2200, height: 1200 }, deviceScaleFactor: 1 });

  for (const [out, svg, w, h, kind] of SPECS) {
    const url = `http://127.0.0.1:${port}/${svg}`;
    let html;
    if (kind === 'alpha') {
      html = `<div id="stage" style="display:inline-block;line-height:0;"><img src="${url}" width="${w}" height="${h}"></div>`;
    } else {
      const r = Math.round(w * 0.225);
      const iw = Math.round(w * 0.72);
      html = `<div id="stage" style="width:${w}px;height:${h}px;background:#0a0a0b;border-radius:${r}px;display:flex;align-items:center;justify-content:center;"><img src="${url}" width="${iw}" height="${iw}"></div>`;
    }
    await page.setContent(`<!DOCTYPE html><body style="margin:0;background:transparent;">${html}</body>`);
    await page.evaluate(async () => { await document.fonts.ready; });
    await page.waitForTimeout(150);
    const el = await page.locator('#stage');
    await el.screenshot({ path: path.join(HERE, out), omitBackground: kind === 'alpha' });
    console.log('wrote', out);
  }
  await browser.close();
  server.close();
}
main().catch(e => { console.error(e); process.exit(1); });
