"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { compareTexts } = require("../src/diff");

const show = (parts) => parts && parts.map(({ text, changed }) => changed ? `[${text}]` : text).join("");
const compare = (left, right) => compareTexts(left, right).map((section) =>
  section.same ? section.lines : section.rows.map((row) => [show(row.left), show(row.right)]));

test("changed, added and removed lines are paired", () => {
  assert.deepEqual(compare("host\nport: 8080\ndebug", "host\nport: 9090\ndebug\ntimeout"),
    [["host"], [["port: [8080]", "port: [9090]"]], ["debug"], [[null, "timeout"]]]);
  assert.deepEqual(compare("a\nb\nc", "a\nc"), [["a"], [["b", null]], ["c"]]);
  assert.deepEqual(compare("東京へ行く", "大阪へ行く"), [[["[東京]へ行く", "[大阪]へ行く"]]]);
  // Lines with little in common are not cut into pieces.
  assert.deepEqual(compare("apple pie", "xyz"), [[["apple pie", "xyz"]]]);
});

test("line endings do not count as differences", () => {
  assert.deepEqual(compare("a\r\nb\r\n", "a\nb"), [["a", "b"]]);
  assert.deepEqual(compare("", ""), [[""]]);
});

test("every line is kept, and large texts are compared quickly", () => {
  const started = Date.now();
  const left = Array.from({ length: 50_000 }, (_, index) => `左${index * 2}`).join("\n");
  const right = Array.from({ length: 50_000 }, (_, index) => `右${index * 3}`).join("\n");
  const rows = compareTexts(left, right).flatMap((section) => section.rows);
  assert.equal(rows.map((row) => row.left.map(({ text }) => text).join("")).join("\n"), left);
  compareTexts("あ い ".repeat(50_000), "い う ".repeat(50_000));
  assert.ok(Date.now() - started < 5_000, String(Date.now() - started));
});
