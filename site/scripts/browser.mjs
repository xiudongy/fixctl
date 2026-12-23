// Opens the built site in Chrome: the demo, keyboard, themes, overflow and accessibility in every built language.
//   npm run build && npm run test:browser
// SHOTS=<folder> also saves screenshots, OG=1 also redraws public/og, BASE_URL=https://… tests a deployed copy
import { createServer } from "node:http";
import { existsSync, mkdirSync, readFileSync, statSync } from "node:fs";
import { extname, join } from "node:path";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { LANGS, home } from "../src/langs.js";

const root = join(import.meta.dirname, "..");
const dist = join(root, "dist");
const shots = process.env.SHOTS;
if (shots) mkdirSync(shots, { recursive: true });
const TYPES = { ".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".png": "image/png" };
const server = createServer((req, res) => {
  let p = join(dist, decodeURI(req.url.split("?")[0]));
  if (existsSync(p) && statSync(p).isDirectory()) p = join(p, "index.html");
  if (!existsSync(p)) return res.writeHead(404).end();
  res.writeHead(200, { "content-type": `${TYPES[extname(p)] ?? "text/plain"}; charset=utf-8` }).end(readFileSync(p));
});
await new Promise((r) => server.listen(0, "127.0.0.1", r));
const base = process.env.BASE_URL ?? `http://localhost:${server.address().port}`;
const browser = await chromium.launch({ channel: "chrome" });
const langs = LANGS.filter((l) => existsSync(join(dist, home(l.code), "index.html")) && (!process.env.ONLY || process.env.ONLY.split(",").includes(l.code)));
const problems = [];
let passed = 0;

const open = async (path, options = {}) => {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: "en-US", ...options });
  const p = await context.newPage();
  p.on("pageerror", (e) => problems.push(`${path}: ${e.message}`));
  p.on("console", (m) => m.type() === "error" && problems.push(`${path}: console: ${m.text()}`));
  await p.goto(base + path);
  return p;
};
const jobs = [];
const test = (name, run) => jobs.push(async () => {
  const pages = [];
  try { await run(async (...a) => { const p = await open(...a); pages.push(p); return p; }); passed++; }
  catch (e) { problems.push(`${name}: ${e.message.split("\n").slice(0, 6).join(" ")}`); }
  finally { await Promise.all(pages.map((p) => p.context().close())); }
});
const shot = (p, name, target = p) => shots && target.screenshot({ path: join(shots, `${name}.png`), ...(target === p && { fullPage: true }), animations: "disabled" });
const ready = (p) => p.waitForFunction(() => document.getElementById("next").getAttribute("aria-busy") !== "true");
const step = async (p) => { await p.click("#next"); await ready(p); };
const row = (p, key) => p.locator(`[data-row="${key}"]`).getAttribute("data-state");
const stub = (p) => p.getAttribute("#stub", "data-state");

for (const [device, options] of [["desktop", {}], ["phone", { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, deviceScaleFactor: 2 }]]) {
  test(`bench on ${device}`, async (open) => {
    const p = await open("/en/", options), bench = p.locator("#bench");
    assert.equal(await p.locator("#code").evaluate((x) => x.readOnly), true);
    await step(p);
    assert.equal(await row(p, "bug"), "red");
    assert.equal(await p.getAttribute("#next", "aria-disabled"), "true");
    await p.click('[data-idea="b - a"]'); await step(p);
    assert.equal(await row(p, "check"), "fail");
    await p.click('[data-idea="5"]'); await step(p);
    assert.equal(await row(p, "check"), "pass");
    await step(p);
    assert.equal(await row(p, "review"), "fail");
    assert.match(await p.textContent("#say"), /10 \+ 4 and got 5, not 14/);
    await shot(p, `bench-${device}-rejected`, bench);
    await p.fill("#code", "a + b"); await step(p); await step(p);
    assert.equal(await stub(p), "approved");
    const approved = await p.textContent("#version");
    await shot(p, `bench-${device}-approved`, bench);
    await p.locator("#code").press("End"); await p.locator("#code").pressSequentially(" ");
    assert.equal(await stub(p), "void");
    assert.equal(await row(p, "bug"), "red");
    assert.equal(await row(p, "check"), "lost");
    assert.notEqual(await p.textContent("#version"), approved);
    await shot(p, `bench-${device}-void`, bench);
    await p.fill("#code", "a +");
    assert.equal(await p.getAttribute("#next", "aria-disabled"), "true");
    await p.click("#reset");
    assert.equal(await row(p, "bug"), "wait");
  });
  test(`hero on ${device}`, async (open) => {
    const p = await open("/en/", options);
    for (let i = 1; i <= 4; i++) { await p.click("#toy-check"); assert.equal(await p.getAttribute("#claim", "data-doubt"), String(i)); await p.waitForTimeout(i < 4 ? 900 : 100); }
    if (shots) await p.screenshot({ path: join(shots, `hero-${device}.png`) });
    await p.click("#toy-check"); await p.waitForTimeout(1200);
    assert.ok(await p.evaluate(() => { const r = document.getElementById("bench").getBoundingClientRect(); return r.top < innerHeight / 2 && document.activeElement.id === "next"; }));
  });
}
test("keyboard only", async (open) => {
  const p = await open("/en/"), key = (k) => p.keyboard.press(k);
  const until = async (selector) => { for (let i = 0; i < 60; i++) { if (await p.evaluate((s) => document.activeElement.matches(s), selector)) return; await key("Tab"); } throw new Error(`cannot reach ${selector}`); };
  await key("Tab"); assert.ok(await p.evaluate(() => document.activeElement.classList.contains("skip")));
  await until(".langs summary"); await key("Enter"); assert.ok(await p.locator(".langs").evaluate((x) => x.open));
  await key("Escape"); assert.ok(!(await p.locator(".langs").evaluate((x) => x.open)));
  await until("#next"); await key("Enter"); await ready(p);
  await p.locator("#toy-check").focus(); await until("#code"); await key("ControlOrMeta+a"); await p.keyboard.type("a + b");
  await key("Enter"); await ready(p); await key("Enter"); await ready(p);
  assert.equal(await stub(p), "approved");
  await until("#next"); await key("Enter"); assert.equal(await stub(p), "void");
  assert.notEqual(await p.evaluate(() => getComputedStyle(document.activeElement).outlineStyle), "none");
});
test("reduced motion", async (open) => {
  const p = await open("/en/", { reducedMotion: "reduce" });
  await step(p); await p.click('[data-idea="a + b"]'); await step(p); await step(p);
  assert.equal(await stub(p), "approved");
  assert.ok(await p.locator("#stamp").evaluate((x) => parseFloat(getComputedStyle(x).animationDuration) < 0.01));
  assert.equal(await p.evaluate(() => getComputedStyle(document.documentElement).scrollBehavior), "auto");
});
test("without JavaScript", async (open) => {
  const p = await open("/en/", { javaScriptEnabled: false });
  assert.equal(await p.locator("#next").isVisible(), false);
  assert.equal(await p.locator("#install").isVisible(), true);
});
test("theme, runtime, copy", async (open) => {
  const p = await open("/en/", { colorScheme: "dark", permissions: ["clipboard-read", "clipboard-write"] });
  const theme = () => p.evaluate(() => document.documentElement.dataset.theme);
  assert.equal(await theme(), "dark");
  await p.click("#theme"); assert.equal(await theme(), "light");
  await p.reload(); assert.equal(await theme(), "light");
  await p.click('[data-runtime="claude"]');
  assert.match(await p.textContent("#c-setup"), /--runtime claude$/);
  await p.click('[data-copy="c-ask"]');
  assert.equal(await p.evaluate(() => navigator.clipboard.readText()), "/fixctl 468");
});
if (existsSync(join(dist, "index.html"))) test("language hint", async (open) => {
  const p = await open("/", { locale: "de-DE" });
  assert.equal(await p.getAttribute(".hint a", "href"), "/de/");
  await p.locator(".hint button").click(); await p.reload(); await p.waitForTimeout(300);
  assert.equal(await p.locator(".hint").count(), 0);
  const zh = await open("/", { locale: "zh-CN" }); await zh.waitForTimeout(300);
  assert.equal(await zh.locator(".hint").count(), 0);
});
const axe = readFileSync(join(root, "node_modules/axe-core/axe.min.js"), "utf8");
for (const l of langs) {
  for (const scheme of ["light", "dark"]) test(`accessibility ${l.code} ${scheme}`, async (open) => {
    const p = await open(home(l.code), { locale: l.html, colorScheme: scheme });
    await step(p); await p.click('[data-idea="a + b"]'); await step(p); await step(p); await p.waitForTimeout(300);
    await p.evaluate(axe);
    const { violations } = await p.evaluate(() => axe.run());
    assert.deepEqual(violations.map((v) => `${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target).join(", ")}`), []);
    await shot(p, `page-${l.code}-${scheme}`);
  });
  test(`fit ${l.code}`, async (open) => {
    const p = await open(home(l.code), { locale: l.html });
    const bad = [];
    for (const width of [320, 390, 768, 1024, 1440]) {
      await p.setViewportSize({ width, height: 900 });
      bad.push(...await p.evaluate((w) => {
        const out = [];
        if (document.documentElement.scrollWidth > w || document.body.scrollWidth > w) out.push(`${w}: page is ${document.body.scrollWidth} wide`);
        for (const el of document.querySelectorAll("main *, header *, footer *")) {
          if (el.closest(".langs ul, pre, .skip, .xxd-sr-only") || !el.getClientRects().length) continue;
          const r = el.getBoundingClientRect();
          if (r.right > w + 1 || r.left < -1) out.push(`${w}: ${el.tagName}.${el.className} sticks out to ${Math.round(r.right)}`);
          if (el.matches("button, a.xxd-btn, h1, h2, dt, .stamp, .row__title") && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== "inline") out.push(`${w}: ${el.tagName}#${el.id} text is cut: ${el.textContent.slice(0, 40)}`);
        }
        return out.slice(0, 4);
      }, width));
      if (width === 390) await shot(p, `phone-${l.code}`);
    }
    assert.deepEqual(bad, []);
  });
}
if (process.env.OG === "1") for (const l of langs) test(`share image ${l.code}`, async () => {
  const context = await browser.newContext({ viewport: { width: 1200, height: 630 } }), p = await context.newPage();
  try {
    const t = JSON.parse(readFileSync(join(root, `content/${l.code}.json`), "utf8"));
    await p.goto(pathToFileURL(join(root, "scripts/og.html")).href);
    const fits = await p.evaluate(({ html, claim, ask, s }) => {
      document.documentElement.lang = html;
      const set = (id, text) => { document.getElementById(id).textContent = text; };
      set("claim", claim); set("ask", ask);
      for (const k of ["title", "bug", "check", "review", "approved"]) set(k, s[k]);
      const h = document.querySelector("h1");
      let size = parseFloat(getComputedStyle(h).fontSize);
      while (size > 48 && (h.scrollWidth > h.clientWidth || h.offsetHeight > 380)) h.style.fontSize = `${size -= 4}px`;
      return h.scrollWidth <= h.clientWidth && document.body.scrollHeight <= 630;
    }, { html: l.html, claim: t.hero.claim, ask: t.hero.ask, s: t.slip });
    assert.ok(fits, "text does not fit");
    await p.screenshot({ path: join(root, `public/og/${l.code}.png`) });
  } finally { await context.close(); }
});

try {
  const queue = [...jobs];
  await Promise.all(Array.from({ length: 4 }, async () => { for (let job; (job = queue.shift());) await job(); }));
} finally {
  await browser.close();
  server.close();
}
console.log(problems.length ? `${passed}/${jobs.length} passed\n  ${[...new Set(problems)].join("\n  ")}` : `OK: ${passed} browser checks, ${langs.length} languages`);
process.exitCode = problems.length ? 1 : 0;
