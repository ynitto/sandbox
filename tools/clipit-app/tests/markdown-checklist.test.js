"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { cleanText, CLEANERS } = require("../src/clean-text");

test("Markdown checklist converts plain lines and bullets while preserving checked tasks", () => {
  assert.ok(CLEANERS.some(({ id }) => id === "checklist"));
  const source = "準備\r\n\r\n  2) 設定\r\n* [X] 確認済み\r\n- [ ] 次の作業\r\n・報告";
  const expected = "- [ ] 準備\r\n\r\n  - [ ] 設定\r\n- [x] 確認済み\r\n- [ ] 次の作業\r\n- [ ] 報告";
  assert.equal(cleanText(source, "checklist"), expected);
  assert.equal(cleanText(expected, "checklist"), expected);
});

test("shared indentation is dropped without losing nesting or interpreting bare bracket text", () => {
  assert.equal(cleanText("    10. 親\n      + 子\n    [x] は元の文字列", "checklist"),
    "- [ ] 親\n  - [ ] 子\n- [ ] [x] は元の文字列");
});
