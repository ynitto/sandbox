"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { linkHtml, tableHtml, textHtml, imageFileName } = require("../src/paste-forms");

test("a lone http or https address also pastes as a link", () => {
  assert.equal(linkHtml("  https://example.com/<x>\n"), '<a href="https://example.com/%3Cx%3E">https://example.com/&lt;x&gt;</a>');
  for (const text of ["見て https://example.com", "ftp://example.com", "javascript:alert(1)", "https://", ""]) {
    assert.equal(linkHtml(text), null, text);
  }
});

test("tab, comma and Markdown tables of two rows or more also paste as a table", () => {
  const table = "<table><tr><td>a</td><td>b</td></tr><tr><td>1</td><td>&lt;2&gt;</td></tr></table>";
  assert.equal(tableHtml("a\tb\r\n1\t<2>\r\n"), table);
  assert.equal(tableHtml("a,b\n1,<2>"), table);
  assert.equal(tableHtml('a,b\n1,"<2>"'), table);
  assert.equal(tableHtml("| a | b |\n|---|---|\n| 1 | <2> |"), table);
  for (const text of ["a\tb", "a,b", "はい, そうです\nまた, 明日", "一行目\n二行目", "a\tb\n1"]) {
    assert.equal(tableHtml(text), null, text);
  }
  assert.equal(textHtml("ただの文"), null);
});

test("a stored image pastes into a folder under the time it was copied", () => {
  assert.equal(imageFileName(new Date(2026, 11, 16, 9, 5, 7).toISOString()), "clipit-20261216-090507.png");
  assert.match(imageFileName("not a date"), /^clipit-\d{8}-\d{6}\.png$/);
});
