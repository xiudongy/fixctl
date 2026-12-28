import { LANGS, SITE, fonts, home, joins } from "./langs.js";
import { DECIDE, DECISION, DOCS, INSTALL, KIT, RECORDER, REPO, REVIEWER, RUNTIMES, STEPS, recording, replay, setup } from "./facts.js";
import { START, bars, record, steps } from "./demo.js";

export const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const rich = (s) => esc(s).replace(/`([^`]+)`/g, '<code class="xxd-code-inline" translate="no">$1</code>');
// Icons from xxd-icons: 24 grid, 1.5 stroke, miter joins
const ICONS = {
  Globe: '<circle cx="12" cy="12" r="8.5"/><path d="M4.5 8h15M4.5 16h15"/><path d="M12 3.5c-5 5-5 12 0 17 5-5 5-12 0-17Z"/>',
  Sun: '<circle cx="12" cy="12" r="3.5"/><path d="M12 2.5V6M12 18v3.5M2.5 12H6M18 12h3.5"/><path d="M5.28 5.28 7.76 7.76M18.72 5.28l-2.48 2.48M5.28 18.72l2.48-2.48M18.72 18.72l-2.48-2.48"/>',
  Copy: '<rect x="8" y="8" width="12" height="12"/><path d="M16 4H4v12"/>',
  Lock: '<rect x="5" y="10" width="14" height="10.5"/><path d="M8 10V7a4 4 0 0 1 8 0v3"/>',
  X: '<path d="m6 6 12 12M18 6 6 18"/>',
  Check: '<path d="m6 12 4 4 8-8"/>',
};
const icon = (name, size = 16) => `<svg class="ui-icon" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="miter" aria-hidden="true" focusable="false">${ICONS[name]}</svg>`;

const head = (t, lang, v, { title, description, path }) => `<!doctype html>
<html lang="${lang.html}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(title)}</title>
${path ? `<meta name="description" content="${esc(description)}">
<link rel="canonical" href="${SITE}${path}">
${LANGS.map((l) => `<link rel="alternate" hreflang="${l.html}" href="${SITE}${home(l.code)}">`).join("\n")}
<link rel="alternate" hreflang="x-default" href="${SITE}/en/">
<meta property="og:type" content="website">
<meta property="og:site_name" content="fixctl">
<meta property="og:title" content="${esc(title)}">
<meta property="og:description" content="${esc(description)}">
<meta property="og:url" content="${SITE}${path}">
<meta property="og:locale" content="${lang.html.replace("-", "_")}">
<meta property="og:image" content="${SITE}/og/${lang.code}.png">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="${esc(t.hero.title)}">
<meta name="twitter:card" content="summary_large_image">` : '<meta name="robots" content="noindex">'}
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<style>@layer theme, base, xxd, components, utilities, site;</style>
<script>document.documentElement.classList.add("js")</script>
<script src="/xxd/boot.js?${v}" data-key="fixctl-site" data-default-theme="system"></script>
${fonts(lang.code).map((n) => `<link rel="preload" href="/fonts/${n}.woff2" as="font" type="font/woff2" crossorigin>`).join("\n")}
<link rel="stylesheet" href="/xxd/xxd.min.css?${v}">
<link rel="stylesheet" href="/site.css?${v}">
</head>`;

const topbar = (t, lang, inPage) => `<a class="skip xxd-btn" data-variant="primary" href="#main">${esc(t.nav.skip)}</a>
<header class="row"><div class="top frame">
  <a class="top__name" href="${home(lang.code)}" translate="no">fixctl</a>
  ${inPage ? `<nav class="top__nav">${["how", "record", "setup", "faq"].map((id) => `<a href="#${id}">${esc(t.nav[id])}</a>`).join("")}</nav>` : ""}
  <div class="top__tools">
  <details class="langs">
    <summary class="xxd-btn" data-variant="ghost" aria-label="${esc(t.nav.language + joins(lang.code).colon + lang.name)}">${icon("Globe")}<span>${lang.name}</span></summary>
    <ul>${LANGS.map((l) => `<li><a class="xxd-menu__item" lang="${l.html}" hreflang="${l.html}" href="${home(l.code)}"${l === lang ? ' aria-current="page"' : ""}>${l.name}</a></li>`).join("")}</ul>
  </details>
  <button class="xxd-btn js-only" data-variant="ghost" data-icon-only id="theme" aria-label="${esc(t.nav.theme)}" title="${esc(t.nav.theme)}">${icon("Sun")}</button>
  <a class="xxd-btn" href="${REPO}">${esc(t.nav.github)}</a>
  </div>
</div></header>`;

const foot = (t, { gap }) => `<footer class="row"><div class="foot frame">
  <p>${esc(t.foot.license)}${gap}<a class="xxd-link" href="${REPO}/tree/main/site">${esc(t.foot.source)}</a></p>
  <p>${esc(t.foot.kit)}${/[：:]$/.test(t.foot.kit) ? gap : " "}<a class="xxd-link" href="${KIT}" translate="no">XXD UI Kit</a></p>
</div></footer>`;

const codeBlock = (t, id, label, code) => `<div class="xxd-code-block">
  <div class="xxd-code__head">${esc(label)}<button class="xxd-btn js-only" data-variant="ghost" data-size="xs" data-copy="${id}">${icon("Copy", 14)}<span>${esc(t.start.copy)}</span></button></div>
  <pre class="xxd-code" tabindex="0" aria-label="${esc(label)}" translate="no" dir="ltr"><code id="${id}">${esc(code)}</code></pre>
</div>`;

/** One section: a full-width line, then a claim and one sentence, then its cells. */
const row = (id, title, lead, content) => `<section class="row" id="${id}" aria-labelledby="${id}-title"><div class="frame">
  <div class="head"><h2 id="${id}-title">${esc(title)}</h2><p class="lead">${lead}</p></div>
  ${content}
</div></section>`;

const short = (sha) => sha.slice(0, 7);
const print = (sha, size = 'width="38" height="18"') => `<svg class="print" viewBox="0 0 38 18" ${size} aria-hidden="true" focusable="false">${bars(sha)}</svg>`;
export const commitTag = (sha) => `<span class="commit" dir="ltr" translate="no">${print(sha)}<code>${short(sha)}</code></span>`;
export const diffLines = (lines) => lines.map((l) => `<span data-line="${{ "+": "add", "-": "del", "@": "at" }[l[0]] ?? ""}">${esc(l)}</span>`).join("\n");

/** The recorded run in three cells, readable without a click. The bars show that the review is about the measured commit. */
function proof({ proof: p, record: r }) {
  const shas = [replay.base, replay.commits.right.sha, replay.commits.right.sha], states = ["fail", "pass", "approve"];
  const facts = [`<code translate="no">${esc(replay.logs.base)}</code>`, `<code translate="no">${esc(replay.logs.right)}</code>`, esc(r.approved)];
  return `<ol class="cells proof">${p.steps.map((x, i) => `<li data-state="${states[i]}">
    <h3>${esc(x.t)}</h3><p>${esc(x.d)}</p>
    <p class="proof__code"><span>${esc(x.code)}</span><code translate="no">${short(shas[i])}</code></p>
    ${print(shas[i], 'preserveAspectRatio="none"')}
    <p class="proof__result"><span>${facts[i]}</span><b>${esc(r[states[i]])}</b></p>
  </li>`).join("")}</ol>
  <div class="cells split"><p class="gate" data-state="open">${esc(p.gate)}</p><p class="small">${esc(p.key)}</p></div>`;
}

function demo(t, { colon }) {
  const { demo: d, record: r } = t, commit = replay.commits[START], now = record(START, replay.commits);
  const entry = (key, state, label, fact, sha) => `<li class="entry" data-entry="${key}" data-state="${state}">
      <p class="entry__title">${esc(label)}</p><p class="entry__state" data-state-text>${esc({ fail: r.fail, missing: r.missing }[state])}</p>
      <p class="entry__fact" data-fact>${fact}</p><p class="entry__commit" data-commit>${sha ? commitTag(sha) : ""}</p>
    </li>`;
  return `<div class="demo" role="group" aria-label="${esc(d.region)}">
    <div class="demo__say"><p id="say" role="status">${esc(d.say[START])}</p></div>
    <div class="demo__act">
      <div class="actions js-only" id="steps">${steps(START).map(([a]) => `<button class="xxd-btn" data-variant="primary" data-size="lg" data-step="${a}">${esc(d.do[a])}</button>`).join("")}</div>
      <div class="bypass js-only" role="group" aria-labelledby="bypass"><p id="bypass">${esc(d.bypass)}</p>${["publish", "probe", "dirty"].map((k) => `<button class="xxd-btn" data-size="sm" data-cheat="${k}">${esc(d.cheat[k])}</button>`).join("")}</div>
    </div>
    <div class="demo__record" role="group" aria-label="${esc(r.title)}">
      <p class="demo__headline"><span>${esc(r.head)}</span><span id="head">${commitTag(commit.sha)}</span></p>
      <ol>
        ${entry("bug", "fail", r.bug, `<code translate="no">${esc(replay.logs.base)}</code>`, replay.base)}
        ${entry("fix", now.fix.state, r.fix, esc(r.none))}
        ${entry("review", now.review.state, r.review, esc(r.none))}
      </ol>
      <p class="gate" id="gate" data-state="shut"><span>${esc(r.gate)}</span><b id="gate-text">${esc(r.shut.replace("{task}", replay.states[START].task))}</b></p>
    </div>
    <div class="demo__out">
      <p class="pane">${esc(d.output)}</p>
      <pre class="code" id="output" tabindex="0" aria-label="${esc(d.output)}" translate="no" dir="ltr"><span data-line="note" translate="yes">${esc(d.ready)}</span></pre>
    </div>
    <div class="demo__patch">
      <p class="pane">${esc(d.patch)}${colon}<span id="message" translate="no">${esc(commit.message)}</span></p>
      <pre class="code" id="diff" tabindex="0" aria-label="${esc(d.patch)}" translate="no" dir="ltr">${diffLines(commit.diff)}</pre>
    </div>
  </div>
  <p class="line small">${esc(d.label)}</p>`;
}

const more = (title, content) => `<details class="more"><summary>${esc(title)}</summary>${content}</details>`;

function evidence(t, { gap }) {
  const { files: f, rule } = t, { files: file, states } = recording;
  const review = JSON.parse(file["review.json"]), digest = `<mark data-mark="digest" translate="no">${review.evidence.slice(0, 16)}</mark>`;
  // The two values that tie the files together
  const mark = (text) => esc(text).replaceAll(review.head, `<mark data-mark="commit">${review.head}</mark>`).replaceAll(review.evidence, `<mark data-mark="digest">${review.evidence}</mark>`);
  const name = (key) => `<h3${key === "pr" ? "" : ' class="mono" translate="no"'}>${esc(f.name[key])}</h3>`;
  const show = (key, text) => `<div class="file">${name(key)}${key === "probe" ? `<p>${esc(f.probe)}</p>` : ""}<pre class="code" tabindex="0" aria-label="${esc(f.name[key])}" translate="no" dir="ltr">${mark(text.trim())}</pre></div>`;
  return `<div class="cells ties">${["evidence", "review", "pr"].map((k) => `<div>${name(k)}<p>${esc(f[k])}</p><dl><div><dt>${esc(f.commit[k])}</dt><dd>${commitTag(review.head)}</dd></div><div><dt>${esc(f.digest[k])}</dt><dd>${digest}</dd></div></dl></div>`).join("")}</div>
  ${more(f.open, `<div class="cells files">${show("evidence", file["evidence.json"])}${show("review", file["review.json"])}${show("pr", states["right-reviewed"].preview.output.preview)}${show("probe", file["run.sh"])}</div><p class="line small">${esc(f.note)}${gap}<a class="xxd-link" href="${RECORDER}">${esc(f.script)}</a></p>`)}
  ${more(rule.title, `<div class="cells rule"><pre class="code" tabindex="0" aria-label="decide()" translate="no" dir="ltr">${esc(DECIDE)}</pre>
    <div><p>${rich(rule.lead)}${gap}<a class="xxd-link" href="${DECISION}">${esc(rule.source)}</a></p><dl>${rule.tasks.map((x) => `<div><dt translate="no" dir="ltr">${x.t}</dt><dd>${esc(x.d)}</dd></div>`).join("")}</dl></div></div>`)}`;
}

const compare = ({ columns, rows, note }) => `<table class="cells versus" role="table">
  <thead role="rowgroup"><tr role="row"><td role="cell"></td>${columns.map((c) => `<th role="columnheader" scope="col">${esc(c)}</th>`).join("")}</tr></thead>
  <tbody role="rowgroup">${rows.map((r) => `<tr role="row"><th role="rowheader" scope="row">${esc(r.q)}</th>${r.a.map((a, i) => `<td role="cell"><span class="versus__who" aria-hidden="true">${esc(columns[i])}</span>${esc(a)}</td>`).join("")}</tr>`).join("")}</tbody>
</table>
<p class="line small">${esc(note)}</p>`;

/** The last step is outside fixctl and has no command. A note covers the two steps before it. */
const flow = ({ steps: all, notes }) => `<ol class="cells flow">${all.map((s, i) => `<li${STEPS[i] ? "" : ' data-after'}><p class="small">${esc(s.who)}</p><h3>${esc(s.name)}</h3><p>${esc(s.text)}</p>${STEPS[i] ? `<code translate="no" dir="ltr">${STEPS[i].replace("--review", "<span>--review</span>")}</code>` : ""}${i % 2 ? `<span class="flow__note">${esc(notes[(i - 1) / 2])}</span>` : ""}</li>`).join("")}</ol>`;

/** Chinese has no spaces, so a browser may break a line inside a word. Mark the places between words in headings and leads. Japanese has word-break: auto-phrase for this. */
const phrases = (html, { html: tag }) => {
  if (!tag.startsWith("zh")) return html;
  const words = new Intl.Segmenter(tag, { granularity: "word" });
  const mark = (text) => [...words.segment(text)].reduce((out, { segment: s }) => out + (out && !/^[\s\p{P}了的吗呢吧]/u.test(s) && !/[\s“「（]$/.test(out) ? "<wbr>" : "") + s, "");
  return html.replace(/<(h[123]|p class="lead")[^>]*>[\s\S]*?<\/(?:h[123]|p)>/g, (block) => block.split(/(<[^>]+>|&\w+;)/).map((x, n) => (n % 2 ? x : mark(x))).join(""));
};

export function page(t, lang, v) {
  const { hero, start } = t, join = joins(lang.code), { gap, comma } = join;
  const words = { demo: { do: t.demo.do, say: t.demo.say, refused: t.demo.refused, ready: t.demo.ready }, record: t.record, comma, copied: start.copied, copy: start.copy };
  return phrases(`${head(t, lang, v, { ...t.meta, path: home(lang.code) })}
<body class="xxd-page">
${topbar(t, lang, true)}
<main id="main">
<section class="row"><div class="frame cells hero">
  <div class="hero__text">
    <h1>${esc(hero.title)}</h1>
    <p class="lead">${esc(hero.sub)}</p>
    <p class="actions"><a class="xxd-btn" data-variant="primary" data-size="lg" href="#setup">${esc(hero.install)}</a><a class="xxd-btn" data-size="lg" href="${REPO}">${esc(hero.github)}</a></p>
  </div>
  <dl class="cells hero__facts">${hero.facts.map((x) => `<div><dt>${esc(x.t)}</dt><dd>${esc(x.d)}</dd></div>`).join("")}</dl>
</div></section>
${row("proof", t.proof.title, esc(t.proof.lead), proof(t))}
${row("demo", t.demo.title, esc(t.demo.lead), demo(t, join))}
${row("how", t.how.title, esc(t.how.lead), flow(t.how))}
${row("compare", t.compare.title, esc(t.compare.lead), compare(t.compare))}
${row("record", t.files.title, `${esc(t.files.lead)}${gap}<a class="xxd-link" href="${DOCS}">${esc(t.files.contract)}</a>`, evidence(t, join))}
${row("setup", start.title, rich(start.need), `<ol class="cells setup">
  <li><h3>${esc(start.install)}</h3>${codeBlock(t, "c-install", "bash", INSTALL)}</li>
  <li><h3>${esc(start.project)}</h3><p>${rich(start.projectText)}</p>
    <div class="pick js-only" role="group" aria-label="${esc(start.agent)}"><div class="xxd-segmented" id="runtime" translate="no">${RUNTIMES.map(([id, name, ask], i) => `<button type="button" data-runtime="${id}" data-ask="${esc(ask)}" aria-pressed="${i === 0}">${name}</button>`).join("")}</div></div>
    ${codeBlock(t, "c-setup", "bash", setup("codex"))}</li>
  <li><h3>${esc(start.reviewer)}</h3><p>${rich(start.reviewerText)}${gap}<a class="xxd-link" href="${DOCS}#independent-review">${esc(start.reviewerLink)}</a></p>${codeBlock(t, "c-reviewer", "bash", REVIEWER)}</li>
  <li><h3>${esc(start.ask)}</h3><p>${rich(start.askText)}</p>${codeBlock(t, "c-ask", RUNTIMES[0][1], RUNTIMES[0][2])}</li>
</ol>`)}
${row("faq", t.faq.title, esc(t.faq.lead), `<div class="cells faq">${t.faq.items.map((x) => `<div><h3>${esc(x.q)}</h3><p>${rich(x.a)}</p></div>`).join("")}</div>`)}
${row("end", t.end.title, esc(t.end.text), `<p class="actions end"><a class="xxd-btn" data-variant="primary" data-size="lg" href="${REPO}">${esc(hero.github)}</a></p>`)}
</main>
${foot(t, join)}
<p class="xxd-sr-only" id="live" role="status"></p>
<script type="application/json" id="words">${JSON.stringify(words).replace(/</g, "\\u003c")}</script>
<script type="application/json" id="replay">${JSON.stringify(replay).replace(/</g, "\\u003c")}</script>
<script type="module" src="/app.js?${v}"></script>
</body>
</html>
`, lang);
}

export const notFound = (t, lang, v) => phrases(`${head(t, lang, v, { title: `404 · fixctl` })}
<body class="xxd-page">
${topbar(t, lang)}
<main id="main"><section class="row"><div class="frame lost"><h1>${esc(t.lost.title)}</h1><p>${esc(t.lost.text)}</p><p class="actions"><a class="xxd-btn" data-variant="primary" data-size="lg" href="${home(lang.code)}">${esc(t.lost.home)}</a></p></div></section></main>
${foot(t, joins(lang.code))}
<script type="module" src="/app.js?${v}"></script>
</body>
</html>
`, lang);
