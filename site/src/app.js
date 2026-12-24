import { check, edit, readable, review, start, task } from "./bench.js";

const $ = (id) => document.getElementById(id);
const calm = matchMedia("(prefers-reduced-motion: reduce)");
const minus = (n) => (typeof n !== "number" || Number.isSafeInteger(n) ? String(n) : n.toExponential(1)).replace("-", "−");
const fill = (text, values) => text.replace(/\{(\w+)\}/g, (_, k) => minus(values[k]));

$("theme")?.addEventListener("click", () => {
  const dark = document.documentElement.dataset.theme === "dark";
  window.XxdTheme?.set({ theme: dark ? "light" : "dark" });
});

// Language menu: Escape and a click elsewhere close it, like any menu
const langs = document.querySelector(".langs");
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && langs.open) { langs.open = false; langs.querySelector("summary").focus(); } });
document.addEventListener("click", (e) => { if (!langs.contains(e.target)) langs.open = false; });
langs.addEventListener("focusout", (e) => { if (e.relatedTarget && !langs.contains(e.relatedTarget)) langs.open = false; });

if ($("words")) main(JSON.parse($("words").textContent));
offerLanguage();

function main(words) {
  toy(words.toy);
  bench(words);
  install(words);
}

/** Hero: check the claim yourself. It breaks the same promise until you ask for proof. */
function toy(w) {
  const button = $("toy-check");
  let checks = 0;
  document.querySelector('.hero a[href="#bench"]').addEventListener("click", (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    enterBench();
  });
  button.addEventListener("click", async () => {
    if (checks >= w.said.length) {
      enterBench();
      return;
    }
    checks++;
    $("claim").dataset.doubt = checks;
    $("sum").textContent = "−1";
    $("sum").dataset.state = "fail";
    if (checks === w.said.length) {
      $("toy-verdict").textContent = $("toy-verdict").dataset.end;
      button.textContent = w.ask;
      button.dataset.variant = "primary";
      return;
    }
    $("toy-verdict").textContent = `${w.wrong} × ${checks}`;
    const now = checks;
    button.textContent = w.again;
    await wait(600);
    if (now !== checks) return;
    $("said").textContent = w.said[checks];
    replay($("said").parentElement);
    $("sum").textContent = "?";
    $("sum").dataset.state = "wait";
  });
}

/** The part of the page the reader can see: without the phone keyboard and the language hint. */
function visible() {
  const v = window.visualViewport, top = v?.offsetTop ?? 0;
  const hint = document.querySelector(".hint")?.getBoundingClientRect().top ?? Infinity;
  return { top: top + 16, bottom: Math.min(top + (v?.height ?? innerHeight), hint) - 16 };
}
const scroll = (by) => { if (Math.abs(by) >= 1) scrollBy({ top: by, behavior: calm.matches ? "instant" : "smooth" }); };

/** Start at the title if the next button fits below it. On a phone the button wins. */
function enterBench() {
  const see = visible();
  scroll(Math.max($("bench").getBoundingClientRect().top - see.top, $("next").getBoundingClientRect().bottom - see.bottom));
  $("next").focus({ preventScroll: true });
}

/** Scroll as little as possible until all of these are on screen. If they don't fit, the topmost wins. */
function reveal(...elements) {
  const see = visible(), boxes = elements.map((el) => el.getBoundingClientRect());
  const top = Math.min(...boxes.map((b) => b.top)) - see.top, bottom = Math.max(...boxes.map((b) => b.bottom)) - see.bottom;
  scroll(top < 0 ? top : Math.max(0, Math.min(bottom, top)));
}

function bench({ bench: w, slip }) {
  let s = start();
  let busy = false;
  const input = $("code"), next = $("next");
  const COMMAND = { investigate: "fixctl verify 468", fix: "git commit", verify: "fixctl verify 468", review: "fixctl verify 468 --review", publish: "git commit" };

  const phrase = () => {
    const now = task(s);
    if (now === "fix") return s.verdict ? [w.do.rejected, fill(w.say.rejected, s.tried)] : [w.do.fix, w.say.fix];
    if (now === "verify" && !readable(s)) return [w.do.unreadable, w.say.unreadable];
    if (now === "verify" && s.failed) return [w.do.rejected, fill(w.say.failed, s)];
    if (now === "verify" && s.lost) return [w.do.verify, w.say.void];
    if (now === "publish") return [w.do.publish, fill(w.say.publish, s.tried)];
    return [w.do[now], w.say[now]];
  };
  const row = (key, state, fact) => {
    const el = document.querySelector(`[data-row="${key}"]`);
    el.dataset.state = state;
    el.querySelector("[data-fact]").textContent = fact;
  };
  const sum = (a, b, got) => `${minus(a)}\u00a0+\u00a0${minus(b)}\u00a0=\u00a0${minus(got)}`;

  /** Returns true when the stamp comes down: approved or void. */
  function draw() {
    const now = task(s), [label, say] = phrase();
    const stuck = now === "fix" || (now === "verify" && (s.failed || !readable(s)));
    next.textContent = label;
    next.setAttribute("aria-disabled", stuck);
    if ($("say").textContent !== say) $("say").textContent = say;
    $("say").dataset.tone = s.lost || s.failed || s.verdict === "changes_requested" ? "no" : s.verdict === "approve" ? "yes" : "";
    $("same").textContent = COMMAND[now];
    $("version").textContent = s.head;
    $("reset").hidden = !s.red;
    input.readOnly = !s.red;
    if (input.value !== s.code) input.value = s.code;
    for (const b of document.querySelectorAll("[data-idea]")) {
      b.setAttribute("aria-disabled", !s.red);
      b.setAttribute("aria-pressed", s.red && b.dataset.idea === s.code);
    }
    row("bug", s.red ? "red" : "wait", s.red ? `${slip.old}: ${sum(2, 3, -1)} · ${slip.fail}` : slip.bugWait);
    row("check", s.green ? "pass" : s.failed ? "fail" : s.lost ? "lost" : "wait",
      s.green ? `${slip.new}: ${sum(2, 3, 5)} · ${slip.pass}` : s.failed ? `${slip.new}: ${sum(2, 3, s.got)} · ${slip.fail}` : s.lost ? slip.lost : slip.checkWait);
    row("review", s.verdict === "approve" ? "pass" : s.verdict ? "fail" : s.lost ? "lost" : "wait",
      s.verdict ? `${sum(s.tried.a, s.tried.b, s.tried.got)} · ${s.verdict === "approve" ? slip.pass : slip.rejected}` : s.lost ? slip.lost : slip.reviewWait);
    const stub = s.verdict === "approve" ? "approved" : s.lost ? "void" : "wait";
    const stamped = $("stub").dataset.state !== stub && stub !== "wait";
    if ($("stub").dataset.state !== stub) {
      $("stub").dataset.state = stub;
      $("stamp").textContent = { approved: slip.approved, void: slip.void, wait: slip.stub }[stub];
      if (stub === "approved") $("stub-for").replaceChildren(`${slip.for} `, code(s.head));
      if (stub === "wait") $("stub-for").textContent = "";
    }
    return stamped;
  }

  // Show the stamp when it comes down, together with what the reader is using
  const show = (using, always) => { const stamped = draw(); if (stamped) reveal($("stub"), using); else if (always) reveal(using); };
  const change = (text, using = next) => { if (!busy) { s = edit(s, text); show(using, using === next); } };
  input.addEventListener("input", () => { if (busy) input.value = s.code; else change(input.value, input); });
  input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) next.click(); });
  for (const b of document.querySelectorAll("[data-idea]")) b.addEventListener("click", () => { if (b.getAttribute("aria-disabled") !== "true") change(b.dataset.idea); });
  $("reset").addEventListener("click", () => { if (!busy) { s = start(); draw(); next.focus(); } });
  next.addEventListener("click", async () => {
    if (busy || next.getAttribute("aria-disabled") === "true") return;
    const now = task(s);
    if (now === "publish") return change(s.code.endsWith(" + 0") ? s.code.slice(0, -4) : `${s.code} + 0`);
    busy = true;
    next.setAttribute("aria-busy", "true");
    await wait(now === "review" ? 700 : 450);
    s = now === "review" ? review(s) : check(s);
    busy = false;
    next.removeAttribute("aria-busy");
    show(next, true);
  });
  draw();
}

function install(w) {
  for (const b of document.querySelectorAll("[data-runtime]")) b.addEventListener("click", () => {
    for (const x of document.querySelectorAll("[data-runtime]")) x.setAttribute("aria-pressed", x === b);
    $("c-setup").textContent = $("c-setup").textContent.replace(/--runtime \w+/, `--runtime ${b.dataset.runtime}`);
    $("c-ask").textContent = b.dataset.ask;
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

function wait(ms) { return new Promise((r) => setTimeout(r, calm.matches ? 0 : ms)); }
function code(text) { const c = document.createElement("code"); c.textContent = text; c.dir = "ltr"; return c; }
function replay(el) { el.classList.remove("enter"); void el.offsetWidth; el.classList.add("enter"); }
