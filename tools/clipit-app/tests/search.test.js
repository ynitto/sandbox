"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { searchClips } = require("../src/search");
const { sourceName } = require("../src/source-app");

test("a short name finds only its copies, the exact one first", () => {
  const clips = [
    { id: "a", kind: "text", text: ";ad を含む文", tags: [] },
    { id: "b", kind: "text", text: "住所", tags: [";addr"] },
    { id: "c", kind: "text", text: "広告", tags: ["x", ";ad"] },
  ];
  for (const [query, expected] of [[";ad", "cb"], ["；ＡＤ", "cb"], [";addr", "b"], [";z", ""], ["住所", "b"]]) {
    assert.equal(searchClips(clips, query).map(({ id }) => id).join(""), expected, query);
  }
});

test("copies are found by the application they came from", () => {
  assert.equal(sourceName("C:\\x\\WINWORD.EXE"), "Word");
  assert.equal(sourceName("MyTool.exe"), "MyTool");
  for (const value of [null, undefined, "", 1]) assert.equal(sourceName(value), null);
  const clips = [{ id: "a", kind: "text", text: "x", tags: [], source: "Teams" }];
  assert.equal(searchClips(clips, "teams").length, 1);
});

test("executable names matching inherited properties remain text", () => {
  assert.equal(sourceName("constructor.exe"), "constructor");
  assert.equal(sourceName("__proto__.exe"), "__proto__");
});

test("copies are found by every word, loose spelling, kind and day", () => {
  const now = new Date(2026, 2, 1, 0, 30).getTime();
  const clips = [
    { id: "a", kind: "text", text: "サーバー設定 ＡＰＩ v2", tags: ["仕事"], copiedAt: now },
    { id: "b", kind: "text", text: "https://example.com/api", tags: [], copiedAt: new Date(2026, 1, 28, 23).getTime() },
    { id: "c", kind: "image", tags: ["仕事"], copiedAt: new Date(2026, 1, 27, 23).getTime() },
    { id: "d", kind: "text", text: "画像の置き場所", tags: [] },
  ];
  for (const [query, expected] of [
    ["", "abcd"], ["  ", "abcd"], ["api", "ab"], ["API　さーばー", "a"], ["v2 設定", "a"], ["設定 無い", ""],
    ["画像", "cd"], ["画像 仕事", "c"], ["リンク", "b"], ["今日", "a"], ["昨日", "b"], ["昨日 りんく", "b"],
  ]) assert.equal(searchClips(clips, query, now).map(({ id }) => id).join(""), expected, query);
});
