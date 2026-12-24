// Commands, addresses and recorded output. Never translated. Read at build time only.
import { readFileSync } from "node:fs";
import { join } from "node:path";

export const REPO = "https://github.com/xiudongy/fixctl";
export const DOCS = `${REPO}/blob/main/docs/TECH-DESIGN.md`;
export const KIT = "https://ui.xiaoxiaodong.ai";
export const RECORDER = `${REPO}/blob/main/site/scripts/record.py`;
export const DECISION = `${REPO}/blob/main/fixctl/decision.py`;

export const STEPS = ["fixctl start 468", "fixctl verify 468", "fixctl verify 468", "fixctl verify 468 --review", "fixctl publish 468"];
export const RUNTIMES = [["codex", "Codex", "$fixctl 468"], ["claude", "Claude", "/fixctl 468"], ["antigravity", "Antigravity", "/fixctl 468"]];
export const INSTALL = `git clone ${REPO}.git\ncd fixctl\nuv tool install .`;
export const setup = (runtime) => `cd /path/to/project\nfixctl init --runtime ${runtime}`;
export const REVIEWER = "git config --local fixctl.reviewer /absolute/path/to/reviewer";

/** A real run, written by scripts/record.py. */
export const recording = JSON.parse(readFileSync(join(import.meta.dirname, "recording.json"), "utf8"));
/** decide() as it stands in the Python source. */
export const DECIDE = readFileSync(join(import.meta.dirname, "../../fixctl/decision.py"), "utf8").match(/^def decide\([\s\S]*?(?=\n\n\n)/m)[0];

const SHOWN = ["task", "red", "green", "verdict", "findings"];
/** One recorded answer the way the page shows it: an error as it is, JSON cut down to the fields that matter here. */
function answer(result) {
  if (!result) return null;
  if (result.error) return { command: result.command, ok: false, text: result.error };
  const o = result.output;
  return { command: result.command, ok: o.verdict !== "changes_requested", text: o.preview?.trim() ?? JSON.stringify(Object.fromEntries(SHOWN.filter((k) => k in o).map((k) => [k, o[k]])), null, 1).replace(/([{[])\n\s*/g, "$1").replace(/\n\s*([}\]])/g, "$1").replace(/\n\s*/g, " ") };
}

/** What the demo needs in the browser. */
export const replay = {
  base: recording.red.output.base,
  commits: Object.fromEntries(Object.entries(recording.diffs).map(([k, d]) => [k, { sha: recording.states[k].next.output.head, message: d.message, diff: d.diff.split("\n").slice(d.diff.split("\n").findIndex((l) => l.startsWith("@@"))).filter((l) => l.trim()) }])),
  logs: Object.fromEntries(Object.entries(recording.logs).map(([k, l]) => [k, l.split("\n")[0]])),
  states: Object.fromEntries(Object.entries(recording.states).map(([k, s]) => [k, { task: s.next.output.task, ...Object.fromEntries(["next", "publish", "probe", "dirty", "verify", "review", "preview"].flatMap((a) => (s[a] ? [[a, answer(s[a])]] : []))) }])),
};
