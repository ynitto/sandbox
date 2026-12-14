"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { makeBugReport, validateBugReport, prepareBugReportCopy } = require("../src/bug-report");

test("bug report groups chosen logs in order and deduplicates URL-only copies", () => {
  const url = "https://example.invalid/issue/13?a=1&b=2";
  const other = "http://example.invalid/(local)";
  const log = "TypeError: failed\r\n\r\n    at example.js:12\r\n";
  const draft = makeBugReport([url, log, "  " + url + "\r\n" + other, "See " + url, " \n"]);
  assert.equal(draft, [
    "## 期待した結果\n\n（ここに記入）",
    "## 実際の結果\n\n（ここに記入）",
    "## エラー・ログ\n\n```\n" + log.replaceAll("\r\n", "\n") + "```\n\n```\nSee " + url + "\n```",
    "## 参照リンク\n\n- <" + url + ">\n- <" + other + ">",
  ].join("\n\n"));
});

test("bug report picks a safe fence after normalizing pasted line endings", () => {
  const draft = makeBugReport(["  ```\r~~~\r\n![sample](https://example.invalid/logo.png)"]);
  assert.match(draft, /\n````\n  ```\n~~~\n!\[sample\].+\n````$/);
});

test("bug report omits empty evidence sections and does not promote non-reference text", () => {
  assert.doesNotMatch(makeBugReport(["https://example.invalid"]), /エラー・ログ/);
  for (const value of ["<https://example.invalid>", "file:///private", "https://name:pass@example.invalid/", "https://example.invalid/<a>"]) {
    const draft = makeBugReport([value]);
    assert.ok(draft.includes("\n" + value + "\n"));
    assert.doesNotMatch(draft, /参照リンク/);
  }
});

test("bug report rejects invalid or oversize input; copy preserves the reviewed text exactly", () => {
  for (const input of [null, [], [" "], [null], ["a\0b"], ["a".repeat(1024 * 1024), "b"]]) {
    assert.throws(() => makeBugReport(input));
  }
  for (const input of [null, " ", "a\0b", "a".repeat(2 * 1024 * 1024 + 1)]) {
    assert.throws(() => validateBugReport(input));
  }
  assert.equal(validateBugReport("  確認済み\n"), "  確認済み\n");
});

test("report copy keeps Markdown as the fallback and only adds HTML on request", () => {
  const draft = makeBugReport(["    Error: <script>sample</script>\n    at test"]);
  assert.deepEqual(prepareBugReportCopy(draft), { text: draft, html: undefined });
  const result = prepareBugReportCopy(draft, true);
  assert.equal(result.text, draft);
  assert.match(result.html, /<h2>期待した結果<\/h2>/);
  assert.match(result.html, /<pre[^>]*>    Error: &lt;script&gt;sample&lt;\/script&gt;\n    at test/);
  assert.doesNotMatch(result.html, /<script>/);
  assert.throws(() => prepareBugReportCopy("bad\0text", true));
});
