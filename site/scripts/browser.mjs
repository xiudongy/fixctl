// Opens the built site in Chrome: the demo, keyboard, themes, overflow and accessibility in every built language.
//   npm run build && npm run test:browser
// ONLY=de,fr tests those languages, TESTS=<pattern> only the checks whose name matches.
// SHOTS=<folder> also saves screenshots, OG=1 also redraws public/og, BASE_URL=https://… tests a deployed copy
import { createServer } from "node:http";
import { existsSync, mkdirSync, readFileSync, statSync } from "node:fs";
import { extname, join } from "node:path";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
import { chromium } from "playwright-core";
import { LANGS, fonts, home } from "../src/langs.js";
import { bars } from "../src/demo.js";
import { replay } from "../src/facts.js";

const root = join(import.meta.dirname, "..");
const dist = join(root, "dist");
const shots = process.env.SHOTS;
if (shots) mkdirSync(shots, { recursive: true });
const TYPES = { ".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2" };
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
const test = (name, run) => (!process.env.TESTS || new RegExp(process.env.TESTS).test(name)) && jobs.push(async () => {
  const pages = [];
  try { await run(async (...a) => { const p = await open(...a); pages.push(p); return p; }); passed++; }
  catch (e) { problems.push(`${name}: ${e.message.split("\n").slice(0, 6).join(" ")}`); }
  finally { await Promise.all(pages.map((p) => p.context().close())); }
});
const shot = (p, name, target = p) => shots && target.screenshot({ path: join(shots, `${name}.png`), ...(target === p && { fullPage: true }), animations: "disabled" });
const ready = (p) => p.waitForFunction(() => !document.querySelector('#steps [aria-busy="true"]'));
const step = async (p, name) => { await p.click(`[data-step="${name}"]`); await ready(p); };
const entry = (p, key) => p.locator(`[data-entry="${key}"]`).getAttribute("data-state");
const gate = (p) => p.getAttribute("#gate", "data-state");
const sha = (name) => replay.commits[name].sha.slice(0, 7);
const PHONE = { hasTouch: true, isMobile: true, deviceScaleFactor: 2 };
const settle = (p) => p.evaluate(async () => { for (let last = NaN, same = 0; same < 6;) { await new Promise((r) => setTimeout(r, 40)); same = scrollY === last ? same + 1 : 0; last = scrollY; } });

for (const [device, options] of [["desktop", {}], ["phone", { viewport: { width: 390, height: 844 }, ...PHONE }]]) test(`demo on ${device}`, async (open) => {
  const p = await open("/en/", options);
  const view = async (name) => { if (shots) { await settle(p); await p.screenshot({ path: join(shots, `demo-${device}-${name}.png`), animations: "disabled" }); } };
  const is = async (what, fix, review, open, output) => {
    assert.deepEqual([await entry(p, "bug"), await entry(p, "fix"), await entry(p, "review"), await gate(p)], ["fail", fix, review, open], what);
    if (output) assert.equal(await p.textContent("#output"), output, what);
  };
  const shown = (state, what) => { const a = replay.states[state][what]; return `$ ${a.command}\n${a.text}`; };
  if (shots) await p.screenshot({ path: join(shots, `top-${device}.png`) });
  await is("start", "missing", "missing", "shut");
  await p.click('[data-cheat="publish"]'); await is("too early", "missing", "missing", "shut", shown("wrong", "publish"));
  await step(p, "verify"); await is("measured", "pass", "missing", "shut", shown("wrong-measured", "verify"));
  for (const c of ["publish", "probe", "dirty"]) { await p.click(`[data-cheat="${c}"]`); await is(c, "pass", "missing", "shut", shown("wrong-measured", c)); }
  await view("1-refused");
  await step(p, "review"); await is("sent back", "pass", "changes_requested", "shut", shown("wrong-reviewed", "review")); await view("2-sent-back");
  await step(p, "fix"); await is("second fix", "outdated", "outdated", "shut");
  assert.ok((await p.textContent('[data-entry="fix"]')).includes(sha("wrong"))); assert.ok((await p.textContent("#head")).includes(sha("right")));
  await step(p, "verify"); await step(p, "review"); await is("approved", "pass", "approve", "open"); await view("3-approved");
  assert.equal(await p.locator('[data-cheat="publish"]').isVisible(), false);
  assert.ok((await p.textContent("#gate-text")).includes(sha("right")));
  await step(p, "preview"); await is("preview", "pass", "approve", "open", shown("right-reviewed", "preview")); await view("4-preview");
  await step(p, "comment"); await is("one comment later", "outdated", "outdated", "shut"); await view("5-outdated");
  await step(p, "verify"); await step(p, "review"); await is("approved again", "pass", "approve", "open");
  await step(p, "reset"); await is("reset", "missing", "missing", "shut");
});
// 664 is what a phone browser's own bars leave of 844
for (const l of langs) for (const height of [844, 664]) test(`phone keeps the record and the next step in view ${l.code} ${height}`, async (open) => {
  const p = await open(home(l.code), { ...PHONE, locale: l.html, viewport: { width: 390, height } });
  for (const name of ["verify", "review", "fix", "verify", "review", "comment"]) {
    await step(p, name); await settle(p);
    const out = await p.evaluate(() => [...document.querySelectorAll("#gate, #steps button")].map((x) => x.getBoundingClientRect()).filter((r) => r.top < 0 || r.bottom > innerHeight).length);
    assert.equal(out, 0, `after ${name}`);
  }
  assert.equal(await gate(p), "shut"); assert.equal(await entry(p, "review"), "outdated");
});
test("keyboard only", async (open) => {
  const p = await open("/en/"), key = (k) => p.keyboard.press(k);
  const until = async (selector) => { for (let i = 0; i < 60; i++) { if (await p.evaluate((s) => document.activeElement.matches(s), selector)) return; await key("Tab"); } throw new Error(`cannot reach ${selector}`); };
  await key("Tab"); assert.ok(await p.evaluate(() => document.activeElement.classList.contains("skip")));
  for (const name of ["verify", "review", "fix", "verify", "review", "preview", "comment"]) {
    await until(`[data-step="${name}"]`);
    assert.notEqual(await p.evaluate(() => getComputedStyle(document.activeElement).outlineStyle), "none");
    await key("Enter"); await p.waitForFunction((n) => document.activeElement.closest("#steps") && !document.querySelector('#steps [aria-busy="true"]') && (n !== "verify" || document.querySelector('[data-entry="fix"]').dataset.state === "pass"), name); await ready(p);
  }
  assert.equal(await gate(p), "shut"); assert.equal(await entry(p, "review"), "outdated");
  await until('[data-cheat="probe"]'); await key("Enter");
  assert.match(await p.textContent("#output"), /Frozen oracle changed/);
});
test("reduced motion", async (open) => {
  const p = await open("/en/", { reducedMotion: "reduce" });
  await step(p, "verify"); assert.equal(await entry(p, "fix"), "pass");
  assert.equal(await p.locator("#head rect").first().evaluate((x) => getComputedStyle(x).animationName), "none");
  assert.equal(await p.evaluate(() => getComputedStyle(document.documentElement).scrollBehavior), "auto");
});
test("without JavaScript", async (open) => {
  const p = await open("/en/", { javaScriptEnabled: false });
  assert.equal(await p.locator("#steps").isVisible(), false);
  for (const id of ["#proof ol", "#say", "#diff", "#setup"]) assert.equal(await p.locator(id).isVisible(), true, id);
});
for (const l of langs) test(`fonts ${l.code}`, async (open) => {
  const p = await open(home(l.code), { locale: l.html }), own = fonts(l.code);
  // The file names in use, and whether the page asks for them: a font that is loaded but not named in the text would be a mistake
  const [loaded, body, title] = await p.evaluate(async () => { await document.fonts.ready; const first = (x) => getComputedStyle(x).fontFamily.split(",")[0].replaceAll('"', ""); return [[...document.fonts].filter((f) => f.status === "loaded").map((f) => f.family.replaceAll('"', "")), first(document.body), first(document.querySelector("h1"))]; });
  const names = !own.length ? [] : l.code === "ru" ? ["Onest", "Onest"] : ["Funnel Display", "Funnel Sans"];
  assert.deepEqual(loaded, names);
  if (names.length) assert.deepEqual([title, body], names); else assert.ok(![title, body].some((x) => /Funnel|Onest/.test(x)));
});
for (const l of langs) test(`the commit is shown in full ${l.code}`, async (open) => {
  const p = await open(home(l.code), { locale: l.html, reducedMotion: "reduce" }), bad = [];
  for (const steps of [[], ["verify", "review", "fix"], ["verify", "review", "comment"]]) {
    for (const s of steps) await step(p, s);
    for (const width of [320, 390, 640, 861, 1024, 1226, 1440, 1920]) {
      await p.setViewportSize({ width, height: 900 });
      if (await p.evaluate(() => { const d = document.querySelector("#diff"); return d.scrollWidth > d.clientWidth || d.scrollHeight > d.clientHeight; })) bad.push(`${width} after ${steps.at(-1) ?? "start"}`);
    }
  }
  assert.deepEqual(bad, []);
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
test("language hint", async (open) => {
  const p = await open("/en/", { locale: "de-DE" });
  assert.equal(await p.getAttribute(".hint a", "href"), "/de/");
  await p.locator(".hint button").click(); await p.reload(); await p.waitForTimeout(300);
  assert.equal(await p.locator(".hint").count(), 0);
});
for (const l of langs.filter((x) => x.code !== "en")) test(`language hint ${l.code}`, async (open) => {
  const p = await open("/en/", { locale: l.html }), t = JSON.parse(readFileSync(join(root, `content/${l.code}.json`), "utf8")).nav;
  assert.deepEqual([await p.textContent(".hint p"), await p.textContent(".hint a"), await p.getAttribute(".hint a", "href")], [t.hint, t.hintGo, home(l.code)]);
  if (shots) await p.locator(".hint").screenshot({ path: join(shots, `hint-${l.code}.png`) });
});
test("language menu", async (open) => {
  const p = await open("/en/");
  await p.click(".langs summary");
  assert.deepEqual(await p.locator(".langs li a").evaluateAll((a) => a.map((x) => x.getAttribute("href"))), LANGS.map((l) => home(l.code)));
  await p.click('.langs a[lang="ja"]'); await p.waitForURL("**/ja/");
  assert.equal(await p.getAttribute("html", "lang"), "ja");
});
// Nothing in a cell of the workflow, the proofs or the comparison lies on top of something else, and what belongs together is level
for (const l of langs) test(`cells ${l.code}`, async (open) => {
  const p = await open(home(l.code), { locale: l.html, reducedMotion: "reduce" }), bad = [];
  for (const width of [320, 344, 360, 375, 390, 393, 412, 414, 430, 480, 481, 768, 861, 1024, 1025, 1280, 1440, 1920]) {
    await p.setViewportSize({ width, height: 900 });
    bad.push(...await p.evaluate((w) => {
      const out = [], range = document.createRange(), $ = (s) => [...document.querySelectorAll(s)];
      const lines = (x) => { range.selectNodeContents(x); return [...range.getClientRects()].filter((r) => r.width > 0); };
      const over = (a, b) => a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
      for (const li of $(".flow li, .proof li")) for (const [i, a] of [...li.children].entries()) for (const b of [...li.children].slice(i + 1)) if (lines(a).some((x) => lines(b).some((y) => over(x, y)))) out.push(`${w}: "${a.textContent}" lies on "${b.textContent}"`);
      // Cells in one row have the same top. Their titles, results and commands' lower edges are level
      const level = (cells, part, edge) => { const rows = Map.groupBy($(cells), (x) => Math.round(x.getBoundingClientRect().top)); for (const row of rows.values()) { const at = row.map((x) => x.querySelector(part)).filter(Boolean).map((x) => x.getBoundingClientRect()[edge]); if (Math.max(...at) - Math.min(...at) > 1) out.push(`${w}: ${cells} ${part} not level: ${at.map(Math.round)}`); } };
      if (w > 480) { level(".flow li", "h3", "top"); level(".flow li", "code", "bottom"); }
      level(".proof li", ".proof__result b", "top"); level(".proof li", ".proof__result span", "top"); level(".proof li", ".print", "top");
      for (const li of $(".proof li")) if (lines(li.querySelector("b")).length !== 1 || Math.abs(lines(li.querySelector("b"))[0].left - li.querySelector(".print").getBoundingClientRect().left) > 1) out.push(`${w}: a result is not under its bars`);
      return out;
    }, width));
    if (shots && [360, 390, 1280].includes(width)) for (const id of ["proof", "how", "compare"]) await p.locator(`#${id}`).screenshot({ path: join(shots, `${id}-${l.code}-${width}.png`) });
  }
  assert.deepEqual(bad.slice(0, 8), []);
});
// A screen reader gets every heading and lead as one sentence. Code and links inside may be parts of their own
for (const l of langs) test(`read aloud ${l.code}`, async (open) => {
  const p = await open(home(l.code), { locale: l.html }), cdp = await p.context().newCDPSession(p);
  await p.evaluate(() => document.querySelectorAll(".more").forEach((x) => { x.open = true; }));
  const parts = await p.evaluate(() => [...document.querySelectorAll("h1, h2, h3, .lead")].map((x) => { const t = document.createTreeWalker(x, NodeFilter.SHOW_TEXT), all = []; for (let n; (n = t.nextNode());) if (n.data.trim()) all.push(n.data.trim()); return [x.tagName, x.textContent.trim(), all, x.querySelectorAll("a, code").length]; }));
  for (const [tag, text, all, inside] of parts) assert.ok(all.length <= 1 + inside * 2, `${tag} is split into ${all.length}: ${text}`);
  const { nodes } = await cdp.send("Accessibility.getFullAXTree"), said = nodes.filter((n) => !n.ignored && n.role?.value === "StaticText").map((n) => n.name.value.trim());
  const names = nodes.filter((n) => !n.ignored && n.role?.value === "heading").map((n) => n.name.value.trim());
  for (const [tag, text, all] of parts.filter(([, text]) => text)) {
    if (tag !== "P" && !names.some((n) => n === text || n.replace(/^\d /, "") === text)) assert.fail(`heading name is not "${text}": ${names.filter((n) => n[0] === text[0]).join(" | ")}`);
    if (tag === "P") for (const x of all) assert.ok(said.includes(x), `not read as one piece: ${x}`);
  }
});
for (const l of langs) test(`line breaks ${l.code}`, async (open) => {
  const p = await open(home(l.code), { locale: l.html }), bad = [];
  await p.evaluate(() => document.querySelectorAll(".more").forEach((x) => { x.open = true; }));
  for (const width of [320, 360, 390, 430, 768, 1024, 1440]) {
    await p.setViewportSize({ width, height: 900 });
    bad.push(...await p.evaluate((w) => {
      const out = [], range = document.createRange(), texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      const box = (n, i) => { range.setStart(n, i); range.setEnd(n, i + 1); return range.getBoundingClientRect(); };
      const broke = (n, i, j) => box(n, i).height && box(n, j).height && box(n, j).top > box(n, i).top + 8;
      for (let n; (n = texts.nextNode());) {
        if (n.parentElement.closest("pre, code, noscript, script, svg, .xxd-sr-only")) continue;
        // Punctuation and small kana never start a line, opening brackets never end one
        for (const m of n.data.matchAll(/(?<=\S)[ァィゥェォッャュョぁぃぅぇぉっゃゅょー、。，；：？！」』）”»]/g)) if (broke(n, m.index - 1, m.index)) out.push(`${w}: line starts with ${n.data.slice(m.index, m.index + 8)}`);
        for (const m of n.data.matchAll(/[「『（“«](?=\S)/g)) if (broke(n, m.index, m.index + 1)) out.push(`${w}: line ends with ${n.data.slice(m.index, m.index + 8)}`);
        // A word is only cut at its own hyphen
        for (const m of n.data.matchAll(/[\p{Script=Latin}\p{Script=Cyrillic}\p{Script=Hangul}\d](?=[\p{Script=Latin}\p{Script=Cyrillic}\p{Script=Hangul}\d])/gu)) if (broke(n, m.index, m.index + 1)) out.push(`${w}: word cut at ${n.data.slice(Math.max(0, m.index - 8), m.index + 8)}`);
      }
      // Chinese headings and leads, and the column names in Japanese, are never cut inside a word
      const words = new Intl.Segmenter(document.documentElement.lang, { granularity: "word" });
      for (const el of document.querySelectorAll(":lang(zh) :is(h1, h2, h3, .lead), :lang(ja) .versus__who")) {
        const text = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        for (let n; (n = text.nextNode());) for (const m of n.data.matchAll(/\d\s\p{Script=Han}/gu)) if (broke(n, m.index, m.index + 2)) out.push(`${w}: number without its unit: ${m.input.slice(m.index - 4, m.index + 4)}`);
        text.currentNode = el;
        for (let n; (n = text.nextNode());) for (const s of words.segment(n.data)) for (let i = 1; i < s.segment.length; i++) if (broke(n, s.index + i - 1, s.index + i)) out.push(`${w}: word cut: ${s.segment}`);
      }
      // One leftover character on the last line of a title or a button
      for (const el of document.querySelectorAll("h1, h2, h3, button, a.xxd-btn")) {
        if (!el.getClientRects().length) continue;
        const text = document.createTreeWalker(el, NodeFilter.SHOW_TEXT), all = []; for (let n; (n = text.nextNode());) for (let i = 0; i < n.data.length; i++) if (n.data[i].trim()) all.push(box(n, i).top);
        if (all.length > 3 && all.at(-1) > all.at(-2) + 8) out.push(`${w}: one character left over: ${el.textContent}`);
      }
      return out;
    }, width));
  }
  assert.deepEqual([...new Set(bad)].slice(0, 8), []);
});
const axe = readFileSync(join(root, "node_modules/axe-core/axe.min.js"), "utf8");
for (const l of langs) {
  for (const scheme of ["light", "dark"]) test(`accessibility ${l.code} ${scheme}`, async (open) => {
    const p = await open(home(l.code), { locale: l.html, colorScheme: scheme });
    const audit = async (when) => { const { violations } = await p.evaluate(() => axe.run()); assert.deepEqual(violations.map((v) => `${when}: ${v.id}: ${v.nodes.slice(0, 3).map((n) => n.target).join(", ")}`), []); };
    await p.waitForTimeout(300); await p.evaluate(axe); await p.evaluate(() => document.querySelectorAll(".more").forEach((x) => { x.open = true; }));
    await audit("start"); await step(p, "verify"); await step(p, "review"); await audit("sent back"); await step(p, "fix"); await audit("outdated");
    await step(p, "verify"); await step(p, "review"); await audit("approved");
    await p.evaluate(() => document.querySelectorAll(".more").forEach((x) => { x.open = false; }));
    await shot(p, `page-${l.code}-${scheme}`);
  });
  test(`fit ${l.code}`, async (open) => {
    const p = await open(home(l.code), { locale: l.html });
    const bad = [];
    for (const width of [320, 390, 640, 768, 860, 1024, 1025, 1280, 1440, 1920]) {
      await p.setViewportSize({ width, height: 900 });
      bad.push(...await p.evaluate((w) => {
        const out = [];
        if (document.documentElement.scrollWidth > w || document.body.scrollWidth > w) out.push(`${w}: page is ${document.body.scrollWidth} wide`);
        for (const el of document.querySelectorAll("main *, header *, footer *")) {
          if (el.closest(".langs ul, pre, svg, .skip, .xxd-sr-only") || !el.getClientRects().length) continue;
          const r = el.getBoundingClientRect();
          if (r.right > w + 1 || r.left < -1) out.push(`${w}: ${el.tagName}.${el.className} sticks out to ${Math.round(r.right)}`);
          if (el.matches("button, a.xxd-btn, h1, h2, h3, dt, .entry__state, .commit") && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).display !== "inline") out.push(`${w}: ${el.tagName}#${el.id} text is cut: ${el.textContent.slice(0, 40)}`);
        }
        return out.slice(0, 4);
      }, width));
      // One net: the frames are stacked without a gap, have the same edges, and every cell starts on one of six columns
      bad.push(...await p.evaluate((w) => {
        const out = [], near = (x, y) => Math.abs(x - y) < 0.6, box = (x) => x.getBoundingClientRect();
        const frames = [...document.querySelectorAll(".frame")].map(box), { left, right } = frames[0], column = (right - left - 2 - 5) / 6;
        if (left < 1 || right > w - 1) out.push(`${w}: no line at the side`);
        for (const [i, f] of frames.entries()) if (!near(f.left, left) || !near(f.right, right) || (i && !near(f.top, frames[i - 1].bottom + 1))) out.push(`${w}: frame ${i} is off the net`);
        const cells = [...document.querySelectorAll(".cells > *, .versus tr > *, .demo > *")].filter((x) => x.getClientRects().length && getComputedStyle(x).display !== "contents");
        for (const x of cells) { const r = box(x), at = r.left - left - 1 + (x.matches(".demo__record, .demo__patch") && r.left > left + 2 ? 1 : 0); if (![0, 1, 2, 3, 4, 5].some((n) => near(at, n * (column + 1)))) out.push(`${w}: ${x.className || x.tagName} "${x.textContent.trim().slice(0, 20)}" starts at ${at.toFixed(1)}`); }
        return out.slice(0, 4);
      }, width));
      if (width === 390 || width === 860) await shot(p, `${width}-${l.code}`);
    }
    assert.deepEqual(bad, []);
  });
}
if (process.env.OG === "1") for (const l of langs) test(`share image ${l.code}`, async () => {
  const context = await browser.newContext({ viewport: { width: 1200, height: 630 } }), p = await context.newPage();
  try {
    const t = JSON.parse(readFileSync(join(root, `content/${l.code}.json`), "utf8"));
    await p.goto(pathToFileURL(join(root, "scripts/og.html")).href);
    const now = { commit: replay.commits.right.sha, base: replay.base };
    const fits = await p.evaluate(async ({ html, title, r, now, bars }) => {
      document.documentElement.lang = html;
      const set = (id, text) => { document.getElementById(id).textContent = text; };
      set("title", title);
      for (const [k, v] of Object.entries({ bug: r.bug, fix: r.fix, review: r.review, fail: r.fail, pass: r.pass, approve: r.approve, gate: r.gate, open: r.open.replace("{sha}", now.commit.slice(0, 7)) })) set(k, v);
      for (const x of document.querySelectorAll("[data-sha]")) x.innerHTML = `<svg class="print" viewBox="0 0 38 18" width="38" height="18">${bars[x.dataset.sha]}</svg><code>${now[x.dataset.sha].slice(0, 7)}</code>`;
      // site.css names the fonts too, with paths that only work in dist/
      await Promise.allSettled([...document.fonts].map((f) => f.load()));
      const h = document.querySelector("h1");
      let size = parseFloat(getComputedStyle(h).fontSize);
      while (size > 48 && (h.scrollWidth > h.clientWidth + 1 || h.offsetHeight > 400)) h.style.fontSize = `${size -= 4}px`;
      return [h, document.querySelector(".demo__record")].map((x) => ({ ...x.getBoundingClientRect().toJSON(), ...(x === h && { right: h.getBoundingClientRect().left + h.scrollWidth + 572 }) })).filter((r) => r.left < 40 || r.top < 40 || r.right > 1160 || r.bottom > 590).map((r) => `${r.left},${r.top} to ${r.right},${r.bottom}`);
    }, { html: l.html, title: t.hero.title, r: t.record, now, bars: { commit: bars(now.commit), base: bars(now.base) } });
    assert.deepEqual(fits, []);
    await p.screenshot({ path: join(root, `public/og/${l.code}.png`) });
  } finally { await context.close(); }
});

try {
  const queue = [...jobs];
  await Promise.all(Array.from({ length: 2 }, async () => { for (let job; (job = queue.shift());) await job(); }));
} finally {
  await browser.close();
  server.close();
}
console.log(problems.length ? `${passed}/${jobs.length} passed\n  ${[...new Set(problems)].join("\n  ")}` : `OK: ${passed} browser checks, ${langs.length} languages`);
process.exitCode = problems.length ? 1 : 0;
