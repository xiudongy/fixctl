import { START, bars, parse, record, steps } from "./demo.js";

const $ = (id) => document.getElementById(id);
const calm = matchMedia("(prefers-reduced-motion: reduce)");

$("theme")?.addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme === "dark";
  window.XxdTheme?.set({ theme: dark ? "light" : "dark" });
});

// Language menu: Escape and a click elsewhere close it, like any menu
const langs = document.querySelector(".langs");
if (langs) {
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && langs.open) { langs.open = false; langs.querySelector("summary").focus(); } });
  document.addEventListener("click", (e) => { if (!langs.contains(e.target)) langs.open = false; });
  langs.addEventListener("focusout", (e) => { if (e.relatedTarget && !langs.contains(e.relatedTarget)) langs.open = false; });
}

if ($("words")) {
  const words = JSON.parse($("words").textContent);
  demo(words, JSON.parse($("replay").textContent));
  install(words);
}
offerLanguage();

function demo({ demo: w, record: r, comma }, { base, commits, logs, states }) {
  let state = START, previewed = false, busy = false;
  const short = (sha) => sha.slice(0, 7);
  const el = (tag, props = {}, ...kids) => { const x = Object.assign(document.createElement(tag), props); x.append(...kids); return x; };
  const commit = (sha) => {
    const tag = el("span", { className: "commit", dir: "ltr", translate: false });
    tag.innerHTML = `<svg class="print" viewBox="0 0 38 18" width="38" height="18" aria-hidden="true" focusable="false">${bars(sha)}</svg>`;
    tag.append(el("code", { textContent: short(sha) }));
    return tag;
  };
  const lines = (list) => list.flatMap(([kind, text], i) => { const x = el("span", { textContent: text }); x.dataset.line = kind; return i ? ["\n", x] : [x]; });
  const print = (...answers) => $("output").replaceChildren(...lines(answers.flatMap((a) => [["cmd", `$ ${a.command}`], ...(a.text ? [[a.ok ? "out" : "no", a.text]] : [])])));
  const git = (message) => ({ command: `git commit -am "${message}"`, ok: true });

  function entry(key, x, fact) {
    const li = document.querySelector(`[data-entry="${key}"]`);
    li.dataset.state = x.state;
    li.querySelector("[data-state-text]").textContent = r[x.state];
    li.querySelector("[data-fact]").replaceChildren(fact);
    li.querySelector("[data-commit]").replaceChildren(...(x.sha ? [commit(x.sha)] : []));
  }
  const stale = (x) => (x.state === "outdated" ? r.stale.replace("{sha}", short(x.sha)) : r.none);

  function draw() {
    const { commit: name } = parse(state), now = commits[name], { task } = states[state], { fix, review } = record(state, commits);
    $("message").textContent = now.message;
    $("head").replaceChildren(commit(now.sha));
    $("diff").replaceChildren(...lines(now.diff.map((l) => [{ "+": "add", "-": "del", "@": "at" }[l[0]] ?? "", l])));
    entry("fix", fix, fix.state === "pass" ? el("span", {}, el("code", { textContent: logs[fix.commit], translate: false }), comma + r.tests) : stale(fix));
    entry("review", review, { approve: r.approved, changes_requested: r.rejected }[review.state] ?? stale(review));
    const open = task === "publish";
    $("gate").dataset.state = open ? "open" : "shut";
    $("gate-text").textContent = open ? r.open.replace("{sha}", short(now.sha)) : r.shut.replace("{task}", task);
    const todo = steps(state, previewed).map(([a]) => a);
    $("steps").replaceChildren(...[...todo, ...(state === START ? [] : ["reset"])].map((a, i) => {
      const b = el("button", { className: "xxd-btn", textContent: w.do[a] });
      b.dataset.step = a;
      b.dataset.size = "lg";
      if (!i) b.dataset.variant = "primary";
      if (a === "reset") b.dataset.variant = "ghost";
      return b;
    }));
    document.querySelector('[data-cheat="publish"]').hidden = open;
  }

  const say = (text) => { $("say").textContent = text; };
  const ACT = {
    verify: () => print(states[state].verify),
    review: () => print(states[state].review),
    fix: () => print(git(commits.right.message), states[state].next),
    comment: () => print(git(commits.comment.message), states[state].next),
    preview: () => print(states[state].preview),
  };

  $("steps").addEventListener("click", async (e) => {
    const button = e.target.closest("[data-step]");
    if (!button || busy) return;
    const step = button.dataset.step;
    if (step === "reset") {
      state = START; previewed = false;
      draw(); say(w.say[START]);
      $("output").replaceChildren(...lines([["note", w.ready]]));
    } else {
      if (step === "verify" || step === "review") {
        busy = true;
        button.setAttribute("aria-busy", "true");
        await wait(step === "review" ? 700 : 450);
        busy = false;
      }
      state = steps(state, previewed).find(([a]) => a === step)[1];
      previewed = step === "preview";
      draw(); ACT[step](); say(w.say[step === "preview" ? "preview" : state]);
    }
    // The buttons were replaced. Keep the keyboard where it was.
    $("steps").querySelector("button").focus({ preventScroll: true });
    reveal(step === "preview" ? [document.querySelector(".demo__out")] : [$("say"), document.querySelector(".demo__record"), $("steps")]);
  });
  for (const b of document.querySelectorAll("[data-cheat]")) b.addEventListener("click", () => {
    if (busy) return;
    print(states[state][b.dataset.cheat]);
    say(w.refused[b.dataset.cheat]);
    reveal([b, document.querySelector(".demo__out")]);
  });
  draw();
}

/** Scroll as little as possible until all of these are on screen. If they don't fit, the lowest wins: that is where the buttons are. */
function reveal(elements) {
  const top = window.visualViewport?.offsetTop ?? 0, hint = document.querySelector(".hint")?.getBoundingClientRect().top ?? Infinity;
  const bottom = Math.min(top + (window.visualViewport?.height ?? innerHeight), hint) - 16;
  const boxes = elements.map((x) => x.getBoundingClientRect());
  const above = Math.min(...boxes.map((b) => b.top)) - top - 16, below = Math.max(...boxes.map((b) => b.bottom)) - bottom;
  const by = below > 0 ? below : Math.min(0, Math.max(above, below));
  if (Math.abs(by) >= 1) scrollBy({ top: by, behavior: calm.matches ? "instant" : "smooth" });
}

function install(w) {
  for (const b of document.querySelectorAll("[data-runtime]")) b.addEventListener("click", () => {
    for (const x of document.querySelectorAll("[data-runtime]")) x.setAttribute("aria-pressed", x === b);
    $("c-setup").textContent = $("c-setup").textContent.replace(/--runtime \w+/, `--runtime ${b.dataset.runtime}`);
    $("c-ask").textContent = b.dataset.ask;
    $("c-ask").closest(".xxd-code-block").querySelector(".xxd-code__head").firstChild.data = b.textContent;
  });
  for (const b of document.querySelectorAll("[data-copy]")) b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($(b.dataset.copy).textContent); } catch { getSelection().selectAllChildren($(b.dataset.copy)); return; }
    const label = b.querySelector("span");
    label.textContent = w.copied;
    $("live").textContent = w.copied;
    setTimeout(() => { label.textContent = w.copy; $("live").textContent = ""; }, 1600);
  });
}

async function offerLanguage() {
  const KEY = "fixctl-site-lang-hint";
  let closed = true;
  try { closed = Boolean(localStorage.getItem(KEY)); } catch {}
  const pick = (tag) => /^zh\b.*(hant|tw|hk|mo)/i.test(tag) ? "zh-hant" : tag.toLowerCase().split("-")[0];
  const here = pick(document.documentElement.lang);
  const wants = [...new Set((navigator.languages ?? []).map(pick))];
  if (closed || !wants.length || wants.includes(here)) return;
  const all = (await import("./langs-hint.js")).default;
  const l = all[wants.find((c) => all[c])];
  if (!l) return;
  const bar = Object.assign(document.createElement("aside"), { className: "hint", lang: l.html });
  const link = Object.assign(document.createElement("a"), { className: "xxd-btn", href: l.href, textContent: l.go });
  const close = Object.assign(document.createElement("button"), { className: "xxd-btn", textContent: l.close });
  link.dataset.size = close.dataset.size = "sm";
  link.dataset.variant = "primary";
  close.dataset.variant = "ghost";
  close.addEventListener("click", () => { bar.remove(); try { localStorage.setItem(KEY, "1"); } catch {} });
  bar.append(Object.assign(document.createElement("p"), { textContent: l.text }), close, link);
  document.body.append(bar);
}

function wait(ms) { return new Promise((done) => setTimeout(done, calm.matches ? 0 : ms)); }
