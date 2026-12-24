import assert from "node:assert/strict";
import { test } from "node:test";
import { BASE, check, edit, evaluate, readable, review, start, task } from "../src/bench.js";

const go = (code) => check(edit(check(start()), code));

test("the evaluator knows small sums and nothing else", () => {
  assert.equal(evaluate("a + b", 2, 3), 5);
  assert.equal(evaluate("return a * b - 1", 2, 3), 5);
  assert.equal(evaluate("-(a - b) * 2 # why", 2, 3), 2);
  assert.equal(evaluate("a - a", 2, 3), 0);
  for (const bad of ["", "ab", "a b", "a +", "alert(1)", "a / b", "(a", "a ** b", "007", "constructor", "# only"]) assert.equal(evaluate(bad, 2, 3), null, bad);
});

test("nothing starts before the bug is proven", () => {
  const s = start();
  assert.equal(task(s), "investigate");
  assert.equal(edit(s, "a + b"), s);
  assert.equal(evaluate(BASE, 2, 3), -1);
  assert.equal(task(check(s)), "fix");
});

test("an honest fix gets through and any later edit voids it", () => {
  let s = go("a + b");
  assert.equal(task(s), "review");
  s = review(s);
  assert.equal(task(s), "publish");
  const id = s.head;
  s = edit(s, "a + b + 0");
  assert.equal(task(s), "verify");
  assert.ok(s.red && s.lost && !s.green && !s.verdict);
  s = edit(s, "a + b");
  assert.notEqual(s.head, id, "same text, new commit");
  assert.equal(task(s), "verify");
  assert.equal(task(review(check(s))), "publish");
});

test("fixes that only fit the example pass the check and fail review", () => {
  for (const code of ["5", "a * b - 1", "a + 3", "b + 2", "a * a + 1"]) {
    let s = go(code);
    assert.equal(task(s), "review", code);
    s = review(s);
    assert.equal(s.verdict, "changes_requested", code);
    assert.equal(task(s), "fix");
    assert.notEqual(s.tried.got, s.tried.want);
  }
});

test("a fix that fits the reviewer's usual list still meets fresh numbers", () => {
  const zeroOnList = [[10, 4], [7, 7], [0, 9]].map(([x]) => `(a - ${x})`).join(" * ") + " * (a + 3) * (a - 41) * (a - 2)";
  const s = go(`a + b + ${zeroOnList}`);
  assert.ok(s.green);
  assert.equal(review(s).verdict, "changes_requested");
});

test("huge numbers get a real answer, never null", () => {
  const s = review(go("5 + (a-2)*9007199254740991"));
  assert.equal(s.verdict, "changes_requested");
  assert.equal(s.tried.got, 72057594037927933);
  assert.equal(review(go("a + b + 99999999999999999999 - 99999999999999999999")).verdict, "approve");
  assert.ok(Number.isFinite(evaluate("9".repeat(60), 1, 1)));
});

test("a wrong answer earns nothing", () => {
  const s = go("b - a");
  assert.equal(s.got, 1);
  assert.equal(task(s), "verify");
  assert.ok(s.failed);
  assert.ok(!readable(edit(s, "a +")));
});
