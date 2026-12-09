// The generic Bombadil specification run_bombadil uses. Property names become BOMB-n candidate titles.
// It runs only against a scratch frontend behind the run's cookie proxy; the actions skip sign-out, delete and payment
// controls. The default HTTP 4xx/5xx property is left out: seeded roles get expected 401, 402 and 403 answers.
import { always, extract, actions, weighted } from "@antithesishq/bombadil";
import { isAction } from "@antithesishq/bombadil/actions";
import { noUncaughtExceptions, noUnhandledPromiseRejections } from "@antithesishq/bombadil/browser/defaults/properties";
import { clicks, inputs, scroll, back, forward, reload, navigation } from "@antithesishq/bombadil/browser/defaults/actions";

export { noUncaughtExceptions, noUnhandledPromiseRejections };

// A page counts as loaded once it is complete, has a main region or a heading, and shows nothing busy.
const loaded = extract((s) => {
  const d = s.document;
  if (d.readyState !== "complete" || !d.querySelector("main, [role=main], h1")) return false;
  return !d.querySelector('[aria-busy="true"], [role="progressbar"], [data-loading="true"]');
});

const visible = (el: Element): boolean => {
  const r = el.getBoundingClientRect();
  if (r.width === 0 || r.height === 0) return false;
  const cs = getComputedStyle(el);
  return cs.visibility !== "hidden" && cs.display !== "none" && cs.opacity !== "0";
};

const h1Count = extract((s) => Array.from(s.document.querySelectorAll("h1")).filter(visible).length);

const overflow = extract((s) => ({ scrollW: s.document.documentElement.scrollWidth, clientW: s.document.documentElement.clientWidth }));

// Headings cut off: straddling a viewport edge, or wider than a box that hides overflow.
const clippedHeadings = extract((s) => {
  const out: string[] = [];
  const vw = s.window.innerWidth;
  for (const el of Array.from(s.document.querySelectorAll("h1, h2, [role=heading]"))) {
    if (!visible(el)) continue;
    const r = el.getBoundingClientRect();
    const cutByBox = el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== "visible";
    const offscreen = (r.left < -1 && r.right > 1) || (r.right > vw + 1 && r.left < vw - 1);
    if (cutByBox || offscreen) out.push((el.textContent || "").trim().slice(0, 40) + (offscreen ? " [offscreen]" : " [clipped]"));
  }
  return out.slice(0, 5);
});

// Console errors, minus what a scratch environment always logs (no analytics or error-reporting keys, blocked hosts).
const NOISE = /Failed to load resource|favicon|ResizeObserver loop|net::ERR_/i;
const consoleErrors = extract((s) =>
  s.console
    .filter((e) => e.level === "error")
    .map((e) => e.args.map((a) => (typeof a === "string" ? a : JSON.stringify(a))).join(" ").slice(0, 200))
    .filter((m) => !NOISE.test(m))
    .slice(0, 5),
);

export const noConsoleErrors = always(() => consoleErrors.current.length === 0);
export const exactlyOneH1 = always(() => !loaded.current || h1Count.current === 1);
export const noHorizontalOverflow = always(() => !loaded.current || overflow.current.scrollW <= overflow.current.clientW + 1);
export const noClippedHeadings = always(() => !loaded.current || clippedHeadings.current.length === 0);

// Controls a random click must never hit: signing out, deleting, and anything that pays.
const danger = extract((s) => {
  const words = /(sign ?out|log ?out|delete|remove|cancel (plan|subscription)|downgrade|upgrade|checkout|purchase|pay now|billing|buy)/i;
  const out: { l: number; t: number; r: number; b: number }[] = [];
  for (const el of Array.from(s.document.querySelectorAll("a, button, [role=button], [role=menuitem]"))) {
    const label = ((el.textContent || "") + " " + (el.getAttribute("aria-label") || "") + " " + (el.getAttribute("href") || "")).slice(0, 200);
    if (!words.test(label) && !/\/(logout|signout|billing|checkout)/i.test(el.getAttribute("href") || "")) continue;
    const r = el.getBoundingClientRect();
    out.push({ l: r.left - 4, t: r.top - 4, r: r.right + 4, b: r.bottom + 4 });
  }
  return out.slice(0, 200);
});

const safeClicks = clicks.filter((a) => {
  if (!isAction(a, "Click")) return true;
  const p = a.Click.point;
  if (typeof p.x !== "number" || typeof p.y !== "number") return true;
  return !danger.current.some((b) => p.x >= b.l && p.x <= b.r && p.y >= b.t && p.y <= b.b);
});

// A page mid-load may have nothing to click: waiting keeps the run from ending for lack of actions.
const patience = actions(() => ["Wait"]);

export const gatekeeperActions = weighted([
  [100, safeClicks],
  [40, inputs],
  [30, scroll],
  [10, back],
  [5, forward],
  [2, reload],
  [3, navigation],
  [1, patience],
]);
