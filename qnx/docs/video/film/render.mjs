// Render film.html frame by frame (deterministic seek) and probe stills.
//
//   node render.mjs probe [t1 t2 ...]     -> probe/*.png + contact sheet sources
//   node render.mjs frames <outdir> <fps>  -> outdir/f%05d.png for every frame
//
// Screenshots are taken after seek(t) with two RAF waits, CSS transitions
// and animations are killed after load, per the motion-design pipeline.
import fs from 'node:fs';
import path from 'node:path';
import http from 'node:http';
import { chromium } from 'playwright';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HTML = path.join(HERE, 'film.html');
const FPS = 30;
const T_END = 160;

const MIME = { '.html': 'text/html', '.json': 'application/json', '.png': 'image/png' };
const server = http.createServer((req, res) => {
  const rel = req.url.split('?')[0].replace(/^\//, '') || 'film.html';
  const file = path.join(HERE, rel);
  if (!file.startsWith(HERE) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { 'Content-Type': MIME[path.extname(file)] || 'application/octet-stream' });
  fs.createReadStream(file).pipe(res);
});

async function main() {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const port = server.address().port;
  // The headless-shell build is not downloaded on this machine; use the
  // cached full Chromium instead (same fallback as the demo driver).
  const cache = path.join(process.env.HOME, 'Library/Caches/ms-playwright');
  let exe = null;
  if (fs.existsSync(cache)) {
    const dirs = fs.readdirSync(cache).filter(d => /^chromium-\d+$/.test(d))
      .sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
    for (const d of dirs) {
      const p = path.join(cache, d, 'chrome-mac-arm64', 'Google Chrome for Testing.app',
        'Contents', 'MacOS', 'Google Chrome for Testing');
      if (fs.existsSync(p)) { exe = p; break; }
    }
  }
  const browser = await chromium.launch(exe ? { executablePath: exe } : {});
  if (process.argv[2] === 'thumb') {
    const tp = await browser.newPage({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1 });
    await tp.goto(`http://127.0.0.1:${port}/thumbnail.html`);
    await tp.evaluate(async () => { await document.fonts.ready; });
    await tp.screenshot({ path: path.join(HERE, 'RIFT-THUMBNAIL.png') });
    console.log('thumb: wrote RIFT-THUMBNAIL.png');
    await browser.close(); server.close(); return;
  }
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  await page.goto(`http://127.0.0.1:${port}/film.html`);
  await page.evaluate(async () => {
    await document.fonts.ready;
    const st = document.createElement('style');
    st.textContent = '*{transition:none!important;animation:none!important;}';
    document.head.appendChild(st);
  });
  await page.waitForFunction(() => window.ready === true);
  page.setDefaultTimeout(180000);

  async function shot(t, out) {
    for (let attempt = 1; attempt <= 4; attempt++) {
      try {
        await page.evaluate(async (tt) => {
          await window.seek(tt);
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        }, t);
        await page.screenshot({ path: out });
        return;
      } catch (e) {
        if (attempt === 4) throw e;
        console.log(`shot t=${t} attempt ${attempt} failed (${e.message.split('\n')[0]}); reloading`);
        await page.goto(`http://127.0.0.1:${port}/film.html`);
        await page.waitForFunction(() => window.ready === true);
      }
    }
  }

  const mode = process.argv[2] || 'probe';
  if (mode === 'probe') {
    const times = process.argv.slice(3).length
      ? process.argv.slice(3).map(Number)
      : [2, 8, 20, 30, 44, 52, 66, 84, 102, 112, 128, 140, 152, 158];
    const dir = path.join(HERE, 'probe');
    fs.mkdirSync(dir, { recursive: true });
    for (const t of times) {
      const out = path.join(dir, `t${String(t).padStart(3, '0')}.png`);
      await shot(t, out);
      console.log('probe', t, out);
    }
  } else if (mode === 'frames') {
    const outDir = process.argv[3];
    const fps = Number(process.argv[4] || FPS);
    fs.mkdirSync(outDir, { recursive: true });
    const n = Math.round(T_END * fps);
    let skipped = 0;
    for (let i = 0; i < n; i++) {
      const t = i / fps;
      const out = path.join(outDir, `f${String(i).padStart(5, '0')}.png`);
      if (fs.existsSync(out)) { skipped++; continue; } // resume support
      await shot(t, out);
      if (i % 150 === 0) console.log(`frame ${i}/${n} t=${t.toFixed(1)}s`);
    }
    console.log(`frames: resumed past ${skipped} existing frames`);
    console.log(`frames: ${n} written to ${outDir}`);
  }
  await browser.close();
  server.close();
}
main().catch(e => { console.error(e); process.exit(1); });
