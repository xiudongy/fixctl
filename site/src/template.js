import { LANGS, SITE, home } from "./langs.js";
import { COMMANDS, DOCS, INSTALL, KIT, REFUSALS, REPO, RUN, RUNTIMES, setup } from "./facts.js";
import { BASE } from "./bench.js";

export const esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
// Options like --refresh stay on one line
const message = (s) => esc(s).replace(/--[a-z-]+/g, '<span class="keep">$&</span>');
const rich = (s) => esc(s).replace(/`([^`]+)`/g, '<code class="xxd-code-inline" translate="no">$1</code>');
// A sum like 2 + 3 stays on one line
const tie = (x) => typeof x === "string" ? x.replace(/(?<=[\d}]) ([+=]) (?=[\d{])/g, "\u00a0$1\u00a0") : Array.isArray(x) ? x.map(tie) : Object.fromEntries(Object.entries(x).map(([k, v]) => [k, tie(v)]));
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
<meta property="og:image:alt" content="${esc(`${t.hero.claim} ${t.hero.ask}`)}">
<meta name="twitter:card" content="summary_large_image">` : '<meta name="robots" content="noindex">'}
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<style>@layer theme, base, xxd, components, utilities, site;</style>
<script>document.documentElement.classList.add("js")</script>
<script src="/xxd/boot.js?${v}" data-key="fixctl-site" data-default-theme="system"></script>
<link rel="stylesheet" href="/xxd/xxd.min.css?${v}">
<link rel="stylesheet" href="/site.css?${v}">
</head>`;

const topbar = (t, lang) => `<a class="skip xxd-btn" data-variant="primary" href="#main">${esc(t.nav.skip)}</a>
<header class="xxd-topbar top">
  <a class="top__name" href="${home(lang.code)}" translate="no">fixctl</a>
  <details class="langs">
    <summary class="xxd-btn" data-variant="ghost" aria-label="${esc(`${t.nav.language}: ${lang.name}`)}">${icon("Globe")}<span>${lang.name}</span></summary>
    <ul>${LANGS.map((l) => `<li><a class="xxd-menu__item" lang="${l.html}" hreflang="${l.html}" href="${home(l.code)}"${l === lang ? ' aria-current="page"' : ""}>${l.name}</a></li>`).join("")}</ul>
  </details>
  <button class="xxd-btn" data-variant="ghost" data-icon-only id="theme" aria-label="${esc(t.nav.theme)}" title="${esc(t.nav.theme)}">${icon("Sun")}</button>
  <a class="xxd-btn" href="${REPO}">${esc(t.nav.github)}</a>
</header>`;

const foot = (t) => `<footer class="foot">
  <p>${esc(t.foot.license)} <a class="xxd-link" href="${REPO}">${esc(t.foot.source)}</a></p>
  <p>${esc(t.foot.kit)} <a class="xxd-link" href="${KIT}" translate="no">XXD UI Kit</a></p>
</footer>`;

const codeBlock = (t, id, label, code) => `<div class="xxd-code-block">
  <div class="xxd-code__head">${esc(label)}<button class="xxd-btn js-only" data-variant="ghost" data-size="xs" data-copy="${id}">${icon("Copy", 14)}<span>${esc(t.start.copy)}</span></button></div>
  <pre class="xxd-code" tabindex="0" translate="no" dir="ltr"><code id="${id}">${esc(code)}</code></pre>
</div>`;

const slipRow = (key, title, wait, extra = "") => `<li class="row" data-row="${key}" data-state="wait">
  <span class="row__mark" aria-hidden="true"></span>
  <span class="row__title">${esc(title)}</span>
  <span class="row__fact" data-fact>${esc(wait)}</span>${extra}
</li>`;

export function page(words, lang, v) {
  const t = tie(words);
  const { hero, toy, bench, slip, life, run, cmds, no, limits, start } = t;
  const client = { toy: { said: toy.said, check: toy.check, again: toy.again, wrong: toy.wrong, ask: toy.ask, you: toy.you }, bench: { do: bench.do, say: bench.say }, slip, copied: start.copied, copy: start.copy };
  return `${head(t, lang, v, { ...t.meta, path: home(lang.code) })}
<body class="xxd-page">
${topbar(t, lang)}
<main id="main">

<section class="hero wrap">
  <div class="hero__text">
    <h1><span class="claim" id="claim" data-doubt="0">${esc(hero.claim)}</span> <span class="ask">${esc(hero.ask)}</span></h1>
    <p class="lead">${esc(hero.sub)}</p>
    <p class="actions"><a class="xxd-btn" data-variant="primary" data-size="lg" href="#bench">${esc(hero.cta)}</a><a class="xxd-btn" data-size="lg" href="${REPO}">${esc(hero.github)}</a></p>
    <p class="fine">${esc(hero.note)}</p>
  </div>
  <div class="toy" role="group" aria-label="${esc(toy.label)}">
    <p class="toy__label">${esc(toy.label)}</p>
    <div class="toy__talk" id="talk" aria-live="polite"><p class="bubble"><b>${esc(toy.who)}</b><span id="said">${esc(toy.said[0])}</span></p></div>
    <p class="toy__sum" dir="ltr"><span>2 + 3 =</span> <output id="sum" data-state="wait">?</output></p>
    <p class="toy__verdict" id="toy-verdict" aria-live="polite" data-end="${esc(toy.end)}"></p>
    <noscript><p class="toy__verdict">2 + 3 = −1</p></noscript>
    <button class="xxd-btn js-only" data-block id="toy-check">${esc(toy.check)}</button>
  </div>
</section>

<section class="bench wrap" id="bench" tabindex="-1" aria-labelledby="bench-title">
  <h2 id="bench-title">${esc(bench.title)}</h2>
  <p class="lead">${esc(bench.lead)}</p>
  <div class="bench__grid">
    <div class="desk">
      <p class="label" id="code-label">${esc(bench.code)}</p>
      <div class="editor" dir="ltr" translate="no">
        <div>def add(a, b):</div>
        <label><span>    return </span><input id="code" value="${esc(BASE)}" maxlength="60" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off" enterkeyhint="done" readonly aria-label="${esc(bench.input)}" aria-describedby="say"></label>
      </div>
      <div class="ideas" id="ideas" role="group" aria-labelledby="ideas-label">
        <p class="label" id="ideas-label">${esc(bench.ideas)}</p>
        <div class="ideas__row" dir="ltr" translate="no">${["5", "b - a", "a * b - 1", "a + b"].map((c) => `<button class="xxd-btn" data-size="sm" data-idea="${esc(c)}" aria-disabled="true">return ${esc(c)}</button>`).join("")}</div>
      </div>
      <p class="say" id="say" role="status">${esc(bench.say.investigate)}</p>
      <div class="actions">
        <button class="xxd-btn js-only" data-variant="primary" data-size="lg" id="next">${esc(bench.do.investigate)}</button>
        <button class="xxd-btn js-only" data-variant="ghost" data-size="lg" id="reset" hidden>${esc(bench.reset)}</button>
      </div>
      <p class="same"><span>${esc(bench.same)}</span> <code id="same" translate="no" dir="ltr">fixctl verify 468</code></p>
    </div>
    <div class="slip" id="slip" aria-label="${esc(slip.title)}" role="group">
      <div class="slip__paper">
        <p class="slip__head"><span>${esc(slip.title)}</span><span translate="no" dir="ltr">#468</span></p>
        <p class="slip__version"><span>${esc(slip.version)}</span> <code id="version" translate="no" dir="ltr"></code></p>
        <ol>
          ${slipRow("bug", slip.bug, slip.bugWait)}
          ${slipRow("check", slip.check, slip.checkWait)}
          ${slipRow("review", slip.review, slip.reviewWait)}
        </ol>
      </div>
      <div class="slip__stub" id="stub" data-state="wait"><p class="stamp" id="stamp">${esc(slip.stub)}</p><p class="slip__for" id="stub-for"></p></div>
    </div>
  </div>
  <p class="fine">${esc(bench.demo)}</p>
</section>

<section class="life wrap" aria-labelledby="life-title">
  <h2 id="life-title">${esc(life.title)}</h2>
  <ul>${life.items.map((x) => `<li><p class="life__life">${esc(x.life)}</p><p class="life__rule">${esc(x.rule)}</p></li>`).join("")}</ul>
  <p class="life__end">${esc(life.end)}</p>
</section>

<section class="run wrap" aria-labelledby="run-title">
  <h2 id="run-title">${esc(run.title)}</h2>
  <p class="lead">${esc(run.lead)}</p>
  <ol>${run.steps.map((s, i) => `<li><p>${rich(s)}</p><pre class="term" translate="no" dir="ltr" tabindex="0">${RUN[i].map(([kind, text]) => `<span data-kind="${kind === "$" ? "cmd" : kind}">${kind === "$" ? "$ " : ""}${esc(text)}</span>`).join("\n")}</pre></li>`).join("")}</ol>
  <p class="fine">${esc(run.note)}</p>
</section>

<section class="cmds wrap" aria-labelledby="cmds-title">
  <h2 id="cmds-title">${esc(cmds.title)}</h2>
  <p class="lead">${esc(cmds.lead)}</p>
  <dl>${COMMANDS.map((c, i) => `<div><dt translate="no" dir="ltr">${c}</dt><dd>${rich(cmds.items[i])}</dd></div>`).join("")}</dl>
</section>

<section class="no wrap" aria-labelledby="no-title">
  <h2 id="no-title">${esc(no.title)}</h2>
  <p class="lead">${esc(no.lead)}</p>
  <ul>${REFUSALS.map((r, i) => `<li><code translate="no" dir="ltr">${message(r.text)}</code><p>${esc(no.items[i])}</p></li>`).join("")}</ul>
</section>

<section class="limits wrap" aria-labelledby="limits-title">
  <h2 id="limits-title">${esc(limits.title)}</h2>
  <dl>${limits.items.map((x) => `<div><dt>${esc(x.t)}</dt><dd>${esc(x.d)}</dd></div>`).join("")}</dl>
</section>

<section class="start wrap" id="install" aria-labelledby="start-title">
  <h2 id="start-title">${esc(start.title)}</h2>
  <p class="lead">${rich(start.need)}</p>
  <div class="start__steps">
    ${codeBlock(t, "c-install", start.install, INSTALL)}
    <div class="pick js-only" role="group" aria-label="${esc(start.agent)}"><span class="label">${esc(start.agent)}</span><div class="xxd-segmented" id="runtime" translate="no">${RUNTIMES.map(([id, name, ask], i) => `<button type="button" data-runtime="${id}" data-ask="${esc(ask)}" aria-pressed="${i === 0}">${name}</button>`).join("")}</div></div>
    ${codeBlock(t, "c-setup", start.project, setup("codex"))}
    <p>${esc(start.choose)} <a class="xxd-link" href="${DOCS}#independent-review">${esc(start.chooseLink)}</a></p>
    ${codeBlock(t, "c-ask", start.ask, RUNTIMES[0][2])}
  </div>
  <p class="start__end">${esc(start.end)}</p>
  <p class="actions"><a class="xxd-btn" data-variant="primary" data-size="lg" href="${REPO}">${esc(hero.github)}</a><a class="xxd-btn" data-size="lg" href="${DOCS}">${esc(start.docs)}</a></p>
</section>
</main>
${foot(t)}
<p class="xxd-sr-only" id="live" role="status"></p>
<script type="application/json" id="words">${JSON.stringify(client).replace(/</g, "\\u003c")}</script>
<script type="module" src="/app.js?${v}"></script>
</body>
</html>
`;
}

export const notFound = (t, lang, v) => `${head(t, lang, v, { title: `404 · fixctl` })}
<body class="xxd-page">
${topbar(t, lang)}
<main id="main" class="lost wrap"><h1>${esc(t.lost.title)}</h1><p class="lead">${esc(t.lost.text)}</p><p class="actions"><a class="xxd-btn" data-variant="primary" data-size="lg" href="${home(lang.code)}">${esc(t.lost.home)}</a></p></main>
${foot(t)}
<script type="module" src="/app.js?${v}"></script>
</body>
</html>
`;
