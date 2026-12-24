// Writes dist/. No dependencies. PREVIEW=1 adds noindex so a preview address never ends up in search results.
import { cpSync, existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { dirname, join } from "node:path";
import { LANGS, SITE, home } from "../src/langs.js";
import { notFound, page } from "../src/template.js";

const root = join(import.meta.dirname, "..");
const dist = join(root, "dist");
const preview = process.env.PREVIEW === "1";
const save = (file, text) => { const p = join(dist, file); mkdirSync(dirname(p), { recursive: true }); writeFileSync(p, text); };

rmSync(dist, { recursive: true, force: true });
cpSync(join(root, "public"), dist, { recursive: true });
for (const f of ["app.js", "bench.js", "site.css"]) cpSync(join(root, "src", f), join(dist, f));
const hash = createHash("sha256");
for (const f of ["app.js", "bench.js", "site.css", "xxd/xxd.min.css", "xxd/boot.js"]) hash.update(readFileSync(join(dist, f)));
const v = hash.digest("hex").slice(0, 8);
// app.js imports bench.js, so the import needs the same version as the page
save("app.js", readFileSync(join(dist, "app.js"), "utf8").replace('"./bench.js"', `"./bench.js?${v}"`).replace('"./langs-hint.js"', `"./langs-hint.js?${v}"`));

const words = Object.fromEntries(LANGS.filter((l) => existsSync(join(root, `content/${l.code}.json`))).map((l) => [l.code, JSON.parse(readFileSync(join(root, `content/${l.code}.json`), "utf8"))]));
const missing = LANGS.filter((l) => !words[l.code]).map((l) => l.code);
if (missing.length && process.env.DRAFT !== "1") throw new Error(`No content for ${missing.join(", ")}. DRAFT=1 builds without them.`);
for (const lang of LANGS) {
  const t = words[lang.code];
  if (!t) continue;
  const dir = home(lang.code).slice(1);
  save(`${dir}index.html`, page(t, lang, v));
  save(`${dir}404.html`, notFound(t, lang, v));
}
// Offers the reader's own language in that language. Loaded only when it differs from the page.
save("langs-hint.js", `export default ${JSON.stringify(Object.fromEntries(LANGS.filter((l) => words[l.code]).map((l) => [l.code, { html: l.html, href: home(l.code), text: words[l.code].nav.hint, go: words[l.code].nav.hintGo, close: words[l.code].nav.hintClose }])))};\n`);
const alternates = [...LANGS.map((l) => [l.html, home(l.code)]), ["x-default", "/en/"]].map(([h, p]) => `    <xhtml:link rel="alternate" hreflang="${h}" href="${SITE}${p}"/>`).join("\n");
save("sitemap.xml", `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">\n${LANGS.map((l) => `  <url>\n    <loc>${SITE}${home(l.code)}</loc>\n${alternates}\n  </url>`).join("\n")}\n</urlset>\n`);
save("robots.txt", preview ? "User-agent: *\nDisallow: /\n" : `User-agent: *\nAllow: /\n\nSitemap: ${SITE}/sitemap.xml\n`);
save("_headers", `/*
  X-Content-Type-Options: nosniff
  Referrer-Policy: strict-origin-when-cross-origin
  Content-Security-Policy: frame-ancestors 'none'${preview ? "\n  X-Robots-Tag: noindex" : ""}
/xxd/*
  Cache-Control: public, max-age=86400
`);
console.log(`dist/: ${readdirSync(dist).length} entries, ${Object.keys(words).length} languages, version ${v}${preview ? ", preview (noindex)" : ""}`);
