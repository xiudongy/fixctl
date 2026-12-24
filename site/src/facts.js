// Commands, output and messages that are never translated. Each one can be found in this repository.
export const REPO = "https://github.com/xiudongy/fixctl";
export const DOCS = `${REPO}/blob/main/docs/TECH-DESIGN.md`;
export const KIT = "https://ui.xiaoxiaodong.ai";

export const COMMANDS = ["fixctl init", "fixctl start 468", "fixctl next 468", "fixctl verify 468", "fixctl publish 468"];

// Raised in fixctl/publish.py, decision.py, proof.py and store.py. scripts/check.mjs looks them up there.
export const REFUSALS = [
  { text: "Cannot publish. Next task is review", source: "Cannot publish. Next task is {now['task']}" },
  { text: "Fixer cannot review its patch" },
  { text: "Stale review" },
  { text: "Frozen oracle changed. Restore it or start --refresh" },
  { text: "Commit or remove uncommitted ticket changes" },
  { text: "Base changed. Fetch, integrate and start --refresh" },
];

// A real offline run at 671bc8d. Fields are left out, values are not changed. See README.md, "The recording".
export const RUN = [
  [["$", "fixctl verify 468"], ["out", '{"task": "fix", "red": true, "green": false}']],
  [["$", "fixctl verify 468"], ["out", '{"task": "review", "red": true, "green": true}']],
  [["$", "fixctl publish 468"], ["no", "fixctl: Cannot publish. Next task is review"]],
  [["$", "fixctl verify 468 --review"], ["no", '{"task": "fix", "verdict": "changes_requested",\n "findings": ["calc.py: add(10, 4) returned 5. The patch only satisfies the reported example."]}']],
  [["$", "fixctl verify 468"], ["out", '{"task": "review", "red": true, "green": true}'], ["$", "fixctl verify 468 --review"], ["yes", '{"task": "publish", "verdict": "approve"}']],
  [["$", "fixctl next 468"], ["no", '{"task": "verify", "red": true, "green": false, "verdict": ""}']],
];

export const RUNTIMES = [["codex", "Codex", "$fixctl 468"], ["claude", "Claude", "/fixctl 468"], ["antigravity", "Antigravity", "/fixctl 468"]];
export const INSTALL = "git clone https://github.com/xiudongy/fixctl.git\ncd fixctl\nuv tool install .";
export const setup = (runtime) => `cd /path/to/project\nfixctl init --runtime ${runtime}`;
