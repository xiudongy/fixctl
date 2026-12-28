// Checks the content files, the facts and dist/. Run it after a build. `node scripts/check.mjs de fr` checks only those translations.
import { createHash } from "node:crypto";
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { LANGS, SITE, home } from "../src/langs.js";
import { REVIEWER, RUNTIMES, STEPS, recording, setup } from "../src/facts.js";

const root = join(import.meta.dirname, "..");
const only = process.argv.slice(2);
const problems = [];
const bad = (where, what) => problems.push(`${where}: ${what}`);
const read = (p) => readFileSync(join(root, p), "utf8");
const flat = (x, at = "") => typeof x === "string" ? [[at, x]] : Object.entries(x).flatMap(([k, v]) => flat(v, at ? `${at}.${k}` : k));
const tokens = (s) => [...s.matchAll(/`[^`]+`|\{\w+\}/g)].map((m) => m[0]).sort().join(" ");

const en = new Map(flat(JSON.parse(read("content/en.json"))));
const SAME_OK = /^(nav\.(github|faq)|hero\.facts\.(0\.t|2\.d)|demo\.output|how\.steps\.3\.name|compare\.columns\.\d|files\.name\.(probe|evidence|review)|rule\.tasks\.\d\.t|record\.(fail|pass))$/;
const HAN = /\p{Script=Han}/u;
const SCRIPT = { zh: HAN, "zh-hant": HAN, ja: /[\p{Script=Hiragana}\p{Script=Katakana}]/u, ko: /\p{Script=Hangul}/u, ru: /\p{Script=Cyrillic}/u };
// Characters that only exist in Simplified Chinese
const SIMPLIFIED = /[们这对时说会过还发验证审码写个试软检错误开关应该谁门]/u;
// The language hint offers the page in the reader's own language, so it names that language and not English
const OWN = { zh: /简体中文/, "zh-hant": /繁體中文/, ja: /日本語/, ko: /한국어/, de: /Deutsch/, fr: /français/, es: /español/, pt: /português/, ru: /русском/ };
const ENGLISH = /engl|angl|ingl|англ|英[文語语]|영어/i;
// Chinese headings and leads are only broken at punctuation and spaces. A longer stretch than this would be cut inside a word on a small phone
const wide = (s) => [...s].reduce((sum, c) => sum + (/[\u2e80-\uffff“”]/.test(c) ? 1 : 0.55), 0);
const stretches = (s) => s.replace(/`/g, "").split(/(?<=[，。；：、？！」”）])|(?=[（「“])| /).map((x) => x.replace(/[，。；：、？！]$/, ""));
const HEADING = /^(hero\.title|(proof|demo|how|compare|files|start|faq|end)\.title|(proof|how)\.steps\.\d\.(t|name)|start\.(install|project|reviewer|ask)|faq\.items\.\d\.q)$/, LEAD = /^(hero\.sub|(proof|demo|how|compare|files|faq)\.lead|start\.need|end\.text)$/;
for (const { code } of LANGS.filter((l) => l.code !== "en" && (!only.length || only.includes(l.code)))) {
  if (!existsSync(join(root, `content/${code}.json`))) { bad(code, "no content file"); continue; }
  const words = new Map(flat(JSON.parse(read(`content/${code}.json`))));
  for (const k of en.keys()) if (!words.has(k)) bad(code, `missing ${k}`);
  for (const [k, s] of words) {
    const source = en.get(k);
    if (source === undefined) { bad(code, `extra ${k}`); continue; }
    if (!s.trim()) bad(code, `empty ${k}`);
    if (tokens(s) !== tokens(source)) bad(code, `${k}: code or placeholders differ (${tokens(source)} / ${tokens(s)})`);
    if (s === source && source.length > 3 && !SAME_OK.test(k)) bad(code, `${k} is still English`);
    if (SCRIPT[code] && source.split(" ").length > 3 && !SCRIPT[code].test(s)) bad(code, `${k} is not in the right script`);
    if (!["zh", "zh-hant", "ja"].includes(code) && HAN.test(s)) bad(code, `${k} contains Chinese characters`);
    if (code === "zh-hant" && SIMPLIFIED.test(s)) bad(code, `${k} has simplified characters: ${s.match(SIMPLIFIED).join("")}`);
    if (code === "fr" && /[^\u00a0\u202f][;?!»]|«[^\u00a0\u202f]|[^\u00a0\u202f\d]:(?!\/)/.test(s.replace(/`[^`]*`/g, ""))) bad(code, `${k} needs a no-break space before : ; ? ! or inside « »`);
    if (/^nav\.hint(Go)?$/.test(k) && (!OWN[code].test(s) || ENGLISH.test(s))) bad(code, `${k} must name its own language, not English: ${s}`);
    if (code.startsWith("zh")) for (const x of stretches(s)) if (wide(x) > (HEADING.test(k) ? 10.5 : LEAD.test(k) ? 14.5 : Infinity)) bad(code, `${k} needs a comma or a space in “${x}”`);
    if (code !== "ru" && /[—]/.test(s)) bad(code, `${k} has an em dash`);
  }
}
for (const { code } of LANGS.filter((l) => !only.length || only.includes(l.code))) {
  if (!existsSync(join(root, `content/${code}.json`))) continue;
  const { description } = JSON.parse(read(`content/${code}.json`)).meta, most = ["zh", "zh-hant", "ja", "ko"].includes(code) ? 90 : 160;
  if (description.length > most) bad(code, `meta.description has ${description.length} characters, the limit is ${most}`);
}

// Facts: every subcommand, option and task exists in the Python source, and the recording is as old as the source
const files = readdirSync(join(root, "../fixctl"), { recursive: true }).filter((f) => f.endsWith(".py")).sort((a, b) => { const x = a.split("/"), y = b.split("/"); for (let i = 0; ; i++) if (x[i] !== y[i]) return (x[i] ?? "") < (y[i] ?? "") ? -1 : 1; });
const python = files.map((f) => read(`../fixctl/${f}`)).join("\n");
const source = createHash("sha256");
for (const f of files) source.update(readFileSync(join(root, "../fixctl", f)));
if (source.digest("hex") !== recording.source) bad("src/recording.json", "fixctl has changed since the recording. Run npm run record");
for (const c of [...STEPS, setup("codex").split("\n")[1]]) {
  const [, sub, ...rest] = c.split(" ");
  if (!new RegExp(`add_parser\\(\\s*"${sub}"`).test(python)) bad("facts", `no such command: ${c}`);
  for (const o of rest.filter((x) => x.startsWith("--"))) if (!python.includes(`"${o}"`)) bad("facts", `no such option: ${c}`);
}
if (!python.includes(`"${REVIEWER.split(" ")[3]}"`)) bad("facts", `no such setting: ${REVIEWER}`);
for (const { t } of JSON.parse(read("content/en.json")).rule.tasks) if (!read("../fixctl/decision.py").includes(`"${t}"`)) bad("facts", `no such task: ${t}`);
for (const [id] of RUNTIMES) if (!python.includes(`"${id}": (`)) bad("facts", `no such runtime: ${id}`);

if (!only.length) {
  const sitemap = read("dist/sitemap.xml");
  for (const lang of LANGS) {
    const path = home(lang.code), file = `dist${path}index.html`;
    if (!existsSync(join(root, file))) { bad(file, "not built"); continue; }
    const html = read(file);
    const count = (re) => (html.match(re) ?? []).length;
    if (!html.includes(`<html lang="${lang.html}">`)) bad(file, "wrong lang");
    if (!html.includes(`rel="canonical" href="${SITE}${path}"`)) bad(file, "wrong canonical");
    if (count(/rel="alternate" hreflang=/g) !== LANGS.length + 1) bad(file, "hreflang incomplete");
    if (count(/<h1[ >]/g) !== 1) bad(file, "needs exactly one h1");
    if (/undefined|\[object|\{(?:sha|task)\}/.test(html.replace(/<script[\s\S]*?<\/script>/g, ""))) bad(file, "unfilled value");
    const title = html.match(/<title>(.*?)<\/title>/)[1];
    if (title.length > 70) bad(file, `title has ${title.length} characters`);
    for (const l of LANGS) if (!html.includes(`hreflang="${l.html}" href="${SITE}${home(l.code)}"`)) bad(file, `no hreflang for ${l.code}`);
    for (const [, id] of html.matchAll(/href="#([^"]+)"/g)) if (!html.includes(`id="${id}"`)) bad(file, `no anchor #${id}`);
    for (const [, href] of html.matchAll(/(?:href|src)="(\/[^"?#]*)/g)) if (!existsSync(join(root, "dist", href.endsWith("/") ? `${href}index.html` : href))) bad(file, `broken link ${href}`);
    const ids = [...html.matchAll(/\sid="([^"]+)"/g)].map((m) => m[1]);
    if (new Set(ids).size !== ids.length) bad(file, "duplicate id");
    if (!existsSync(join(root, `dist/og/${lang.code}.png`))) bad(file, "no share image");
    if (!existsSync(join(root, `dist${path}404.html`))) bad(file, "no 404 page");
    if (!sitemap.includes(`<loc>${SITE}${path}</loc>`)) bad("sitemap", `no ${path}`);
  }
}
// The repository is public
const walk = (d) => readdirSync(join(root, d), { withFileTypes: true }).flatMap((f) => f.isDirectory() ? walk(join(d, f.name)) : [join(d, f.name)]);
for (const f of ["src", "content", "scripts", "l10n", "test"].flatMap(walk)) if (new RegExp(["/Us" + "ers/", "/Vol" + "umes/"].join("|")).test(read(f))) bad(f, "local path");

console.log(problems.length ? `${problems.length} problems\n  ${problems.join("\n  ")}` : `OK: ${only.length ? only.join(", ") : `${LANGS.length} languages, facts, links, hreflang, sitemap, share images`}`);
process.exitCode = problems.length ? 1 : 0;
