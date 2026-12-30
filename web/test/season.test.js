import test from "node:test";
import assert from "node:assert/strict";
import { summary, about } from "../src/season.js";

const eps = [1, 2, 3, 4].map((id) => ({ id, duration: 1200 }));

test("a season is counted by state, with the time left from the one running", () => {
  const r = summary(eps, { 1: { state: "ready" }, 2: { state: "running", progress: 0.5, left: 150, mine: true }, 3: { state: "waiting", progress: 0, mine: true } });
  assert.deepEqual([r.total, r.ready, r.queued, r.mine, r.missing, r.failed], [4, 1, 2, 2, 1, 0]);
  assert.equal(r.now.ep.id, 2);
  assert.equal(r.left, 150 + 300); // 600 s of video in 150 s, so the next 1200 s in 300 s
});

test("no guess without a running one, or with an unknown length", () => {
  assert.equal(summary(eps, { 1: { state: "waiting" } }).left, null);
  const r = summary([{ id: 1, duration: 1200 }, { id: 2, duration: null }], { 1: { state: "running", progress: 0.5, left: 9 }, 2: { state: "waiting" } });
  assert.equal(r.left, null);
});

test("the first failure's reason is kept", () => {
  const r = summary(eps, { 1: { state: "failed", error: "full" }, 2: { state: "failed", error: "other" } });
  assert.deepEqual([r.failed, r.error, r.missing], [2, "full", 2]);
});

test("times are rough", () => {
  assert.deepEqual([30, 600, 5400, 9300].map(about), ["about a minute", "about 10 minutes", "about 1.5 hours", "about 2.5 hours"]);
});
