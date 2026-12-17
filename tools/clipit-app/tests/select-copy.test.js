"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { createSelectionCopy } = require("../src/select-copy");

function timers() {
  const pending = new Map();
  let next = 0;
  return {
    setTimer: (callback) => { pending.set(++next, callback); return next; },
    clearTimer: (id) => pending.delete(id),
    run: () => { for (const [id, callback] of [...pending]) { pending.delete(id); callback(); } },
    get size() { return pending.size; },
  };
}

test("a click copies the card at once", () => {
  const copied = [];
  const clock = timers();
  const selection = createSelectionCopy((id) => copied.push(id), clock);
  selection.now("a");
  assert.deepEqual(copied, ["a"]);
  assert.equal(clock.size, 0);
});

test("moving with the arrow keys copies only the card where they stop", () => {
  const copied = [];
  const clock = timers();
  const selection = createSelectionCopy((id) => copied.push(id), clock);
  selection.later("a");
  selection.later("b");
  selection.later("c");
  assert.deepEqual(copied, []);
  assert.equal(clock.size, 1);
  clock.run();
  assert.deepEqual(copied, ["c"]);
  assert.equal(selection.flush(), undefined, "nothing is left to copy");
});

test("leaving the panel copies a waiting card at once, and another action drops it", () => {
  const copied = [];
  const clock = timers();
  const selection = createSelectionCopy((id) => copied.push(id), clock);
  selection.later("a");
  selection.flush();
  assert.deepEqual(copied, ["a"]);
  assert.equal(clock.size, 0);
  selection.later("b");
  selection.cancel();
  clock.run();
  selection.flush();
  assert.deepEqual(copied, ["a"]);
});
