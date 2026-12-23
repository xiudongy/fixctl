// The demo bench. Same order of questions as decide() in fixctl/decision.py, on a one-line function.
// Pure functions only: no DOM, so the rules can be tested with `node --test`.

export const BASE = "a - b";
export const PROBE = { a: 2, b: 3, want: 5 };

/** Evaluate a one-line expression. Knows a, b, whole numbers and + - * ( ). Returns null for anything else.
 * Works in BigInt so long numbers stay exact. Past the safe range the result is only good for showing, and never equals a small sum. */
export function evaluate(source, a, b) {
  const text = source.replace(/#.*$/, "").replace(/^\s*return\b/, "");
  const tokens = text.match(/\s*(\d+|[ab]\b|[-+*()]|\S)/g)?.map((t) => t.trim()) ?? [];
  let at = 0;
  const fail = () => { throw new SyntaxError("unsupported"); };
  const atom = () => {
    const t = tokens[at++];
    if (t === "a") return BigInt(a);
    if (t === "b") return BigInt(b);
    if (t === "-") return -atom();
    if (t === "+") return atom();
    if (t === "(") { const v = sum(); if (tokens[at++] !== ")") fail(); return v; }
    if (/^\d+$/.test(t ?? "") && !/^0\d/.test(t)) return BigInt(t);
    return fail();
  };
  const product = () => { let v = atom(); while (tokens[at] === "*" && ++at) v *= atom(); return v; };
  const sum = () => {
    let v = product();
    while (tokens[at] === "+" || tokens[at] === "-") v = tokens[at++] === "+" ? v + product() : v - product();
    return v;
  };
  try {
    const v = sum();
    return at === tokens.length ? Number(v) : null;
  } catch { return null; }
}

/** Short id for a demo commit: depends on the parent and the text, like a real one. */
export function commitId(parent, text) {
  let h = 0x811c9dc5;
  for (const c of `${parent}\n${text}`) h = Math.imul(h ^ c.codePointAt(0), 0x01000193) >>> 0;
  return h.toString(16).padStart(8, "0").slice(0, 7);
}

export const start = () => {
  const base = commitId("", BASE);
  return { base, head: base, code: BASE, red: false, green: false, failed: false, verdict: "", lost: false, got: null, tried: null };
};

/** What has to happen next. The order matters and matches fixctl. */
export function task(s) {
  if (!s.red) return "investigate";
  if (s.head === s.base || s.verdict === "changes_requested") return "fix";
  if (!s.green) return "verify";
  if (s.verdict !== "approve") return "review";
  return "publish";
}

/** Any edit is a new commit. The proof that the bug exists stays. Everything about the fix is gone. */
export function edit(s, code) {
  if (!s.red || code === s.code) return s;
  return { ...s, code, head: commitId(s.head, code), green: false, failed: false, verdict: "", got: null, tried: null,
    lost: s.lost || s.verdict === "approve" };
}

export const readable = (s) => evaluate(s.code, 1, 1) !== null;

export function check(s) {
  if (!s.red) return { ...s, red: true };
  const got = evaluate(s.code, PROBE.a, PROBE.b);
  return { ...s, got, green: got === PROBE.want, failed: got !== PROBE.want };
}

const TRIES = [[10, 4], [7, 7], [0, 9], [-3, 8], [41, -6]];
/** The reviewer looks for a pair of numbers the fix gets wrong. */
export function review(s, random = Math.random) {
  const extra = Array.from({ length: 12 }, () => [1, 2].map(() => Math.floor(random() * 199) - 99));
  const miss = [...TRIES, ...extra].find(([a, b]) => evaluate(s.code, a, b) !== a + b);
  const [a, b] = miss ?? TRIES[0];
  return { ...s, tried: { a, b, got: evaluate(s.code, a, b), want: a + b }, verdict: miss ? "changes_requested" : "approve", lost: false };
}
