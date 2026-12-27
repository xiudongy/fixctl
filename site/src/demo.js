// The demo. It invents nothing: every state and every answer comes from recording.json.
// Pure functions only, so the rules can be tested with `node --test`.

const COMMITS = ["wrong", "right", "comment"];
export const START = "wrong";

/** "right-measured" is the second commit after `fixctl verify`. */
export const parse = (state) => { const [commit, stage = "new"] = state.split("-"); return { commit, stage }; };

/** Steps that lead on from a state, the next one first. */
export function steps(state, previewed = false) {
  const { commit, stage } = parse(state);
  if (stage === "new") return [["verify", `${commit}-measured`]];
  if (stage === "measured") return [["review", `${commit}-reviewed`]];
  if (commit === "wrong") return [["fix", "right"]];
  const preview = ["preview", state];
  if (commit === "comment") return [preview];
  return previewed ? [["comment", "comment"], preview] : [preview, ["comment", "comment"]];
}

/** The evidence record: what is on file and which commit it belongs to. Evidence for an earlier commit is outdated. */
export function record(state, commits) {
  const { commit, stage } = parse(state);
  const before = COMMITS[COMMITS.indexOf(commit) - 1];
  const old = before && { state: "outdated", commit: before, sha: commits[before].sha };
  const here = { commit, sha: commits[commit].sha };
  return {
    fix: stage === "new" ? old ?? { state: "missing" } : { state: "pass", ...here },
    review: stage === "reviewed" ? { state: commit === "wrong" ? "changes_requested" : "approve", ...here } : old ?? { state: "missing" },
  };
}

/** Eight hex digits as eight bars. Two commits that differ look different. Decoration: the hash is always next to it as text. */
export const bars = (sha) => [...sha.slice(0, 8)].map((c, i) => { const h = 3 + parseInt(c, 16); return `<rect x="${i * 5}" y="${18 - h}" width="3" height="${h}"/>`; }).join("");
