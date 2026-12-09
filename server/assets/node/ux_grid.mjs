// The UX grid: every route at every width and theme, one headless Chromium, run by the ux_grid tool.
//
//   node ux_grid.mjs <config.json>
//
// The config (written by the tool, no secrets in it) names the frontend URL, the routes, the widths and themes, the
// width axe runs at, the output folder, the node_modules folder that holds playwright and axe-core, and optionally a
// mode-600 cookie file for the signed-in actor. Per shot it records the HTTP status, horizontal overflow
// (scrollWidth > clientWidth), console errors, failed requests and a screenshot; at the axe width it runs axe
// (WCAG 2.0 to 2.2, A and AA). It only loads pages: it never clicks or types. Output: <out>/manifest.json.
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';

const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const req = createRequire(path.join(cfg.modules, 'noop.js'));
const { chromium } = req('playwright');
const AXE = req.resolve('axe-core/axe.min.js');
const AXE_TAGS = ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'];
const HEIGHT = { 320: 640, 375: 812, 720: 900, 1440: 900, 2560: 1080 };
const cookies = cfg.cookieFile ? JSON.parse(fs.readFileSync(cfg.cookieFile, 'utf8')).map((c) => ({ ...c, url: cfg.fe })) : [];
const manifest = { fe: cfg.fe, shots: [], axe: [] };
const t0 = Date.now();
const local = (url) => url.replace(cfg.fe, '');

const browser = await chromium.launch({ headless: true });
try {
  for (const route of cfg.routes) {
    for (const theme of cfg.themes) {
      const ctx = await browser.newContext({ viewport: { width: cfg.widths[0], height: HEIGHT[cfg.widths[0]] || 900 }, colorScheme: theme, reducedMotion: 'reduce' });
      if (cookies.length) await ctx.addCookies(cookies);
      const page = await ctx.newPage();
      let errors = [], failed = [];
      page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 300)); });
      page.on('pageerror', (e) => errors.push('pageerror: ' + e.message.slice(0, 300)));
      page.on('response', (r) => { if (r.status() >= 400) failed.push(`${r.status()} ${r.request().method()} ${local(r.url()).slice(0, 200)}`); });
      page.on('requestfailed', (r) => failed.push(`failed ${r.method()} ${local(r.url()).slice(0, 200)}: ${(r.failure() || {}).errorText || ''}`));
      for (const width of cfg.widths) {
        await page.setViewportSize({ width, height: HEIGHT[width] || 900 });
        errors = []; failed = [];
        const shot = { route: route.id, path: route.path, theme, width, file: path.join(route.id, theme, `w${width}.png`), status: null, error: null };
        try {
          const resp = await page.goto(cfg.fe + route.path, { waitUntil: 'load', timeout: 45000 });
          shot.status = resp && resp.status();
        } catch (e) { shot.error = 'goto: ' + e.message.split('\n')[0]; }
        // Apps that stream or poll never reach networkidle: wait for it at most 3 s, then a short settle.
        await page.waitForLoadState('networkidle', { timeout: 3000 }).catch(() => {});
        await page.waitForTimeout(300);
        const size = await page.evaluate(() => ({ scrollWidth: document.documentElement.scrollWidth, clientWidth: document.documentElement.clientWidth })).catch(() => null);
        shot.overflow = size && size.scrollWidth > size.clientWidth ? size : null;
        fs.mkdirSync(path.join(cfg.out, route.id, theme), { recursive: true });
        await page.screenshot({ path: path.join(cfg.out, shot.file) }).catch((e) => { shot.error = shot.error || 'screenshot: ' + e.message.split('\n')[0]; });
        shot.finalPath = local(page.url());
        shot.consoleErrors = errors;
        shot.failedRequests = failed;
        manifest.shots.push(shot);
        if (width === cfg.axeWidth && !shot.error) {
          try {
            await page.addScriptTag({ path: AXE });
            const res = await page.evaluate((tags) => window.axe.run(document, { runOnly: { type: 'tag', values: tags } }), AXE_TAGS);
            manifest.axe.push({ route: route.id, path: route.path, theme, width, violations: res.violations.map((v) => ({ id: v.id, impact: v.impact, nodes: v.nodes.length, targets: v.nodes.slice(0, 3).map((n) => n.target.join(' ')) })) });
          } catch (e) { manifest.axe.push({ route: route.id, path: route.path, theme, width, error: e.message.split('\n')[0] }); }
        }
      }
      await ctx.close();
    }
  }
} finally {
  await browser.close();
}
manifest.seconds = Math.round((Date.now() - t0) / 1000);
fs.writeFileSync(path.join(cfg.out, 'manifest.json'), JSON.stringify(manifest, null, 1));
console.log(`ux-grid: ${manifest.shots.length} shots, ${manifest.axe.length} axe runs in ${manifest.seconds} s`);
