import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { test } from "node:test";
import { START, parse, record, steps } from "../src/demo.js";
import { DECIDE, recording, replay } from "../src/facts.js";

const reachable = () => {
  const seen = new Set(), queue = [START];
  for (let s; (s = queue.shift());) if (!seen.has(s)) { seen.add(s); queue.push(...steps(s).map(([, to]) => to)); }
  return [...seen];
};

test("the demo reaches every recorded state and no other", () => {
  assert.deepEqual(reachable().sort(), Object.keys(recording.states).sort());
});
test("the record says what fixctl said", () => {
  for (const [name, state] of Object.entries(recording.states)) {
    const { green, verdict, head, red } = state.next.output, { fix, review } = record(name, replay.commits);
    assert.equal(red, true);
    assert.equal(fix.state === "pass", green, name);
    assert.equal(["approve", "changes_requested"].includes(review.state) ? review.state : "", verdict, name);
    for (const x of [fix, review]) if (x.sha) assert.equal(x.sha === head, x.state !== "outdated", name);
  }
});
test("every step shows the command fixctl was waiting for", () => {
  const task = { verify: "verify", review: "review", fix: "fix", preview: "publish", comment: "publish" };
  for (const name of reachable()) for (const [step] of steps(name)) {
    assert.equal(replay.states[name].task, task[step], `${name}: ${step}`);
    if (step === "verify" || step === "review") assert.ok(replay.states[`${parse(name).commit}-${step === "verify" ? "measured" : "reviewed"}`][step]);
  }
});
test("getting around it is refused everywhere, except publishing with an approval", () => {
  for (const [name, s] of Object.entries(replay.states)) {
    assert.equal(s.publish?.ok ?? null, s.task === "publish" ? null : false, name);
    assert.equal(s.probe.ok || s.dirty.ok, false);
  }
});
test("the approval on the page can be checked with shasum", () => {
  const { "evidence.json": evidence, "review.json": review } = recording.files;
  assert.equal(createHash("sha256").update(evidence).digest("hex"), JSON.parse(review).evidence);
  assert.equal(JSON.parse(evidence).fix.commit, JSON.parse(review).head);
  assert.ok(replay.states["right-reviewed"].preview.text.includes(JSON.parse(review).evidence));
});
test("decide() is taken from the Python source whole", () => {
  assert.match(DECIDE, /^def decide\(/);
  assert.match(DECIDE, /"done" if f\.published else "publish"$/);
});
