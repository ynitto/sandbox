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

test("a column of amounts with thousands separators stays text, not a comma table", () => {
  for (const text of ["1,200\n3,400", "¥1,200\n¥3,400", "1,200円\n800,000円", "-1,234.5\n2,000", "1,000,000\n2,500,000"]) {
    assert.equal(tableHtml(text), null, text);
  }
  assert.equal(tableHtml("1,200\n3,40"), "<table><tr><td>1</td><td>200</td></tr><tr><td>3</td><td>40</td></tr></table>");
});

test("a stored image pastes into a folder under the time it was copied", () => {
  assert.equal(imageFileName(new Date(2026, 11, 16, 9, 5, 7).toISOString()), "clipit-20261216-090507.png");
  assert.match(imageFileName("not a date"), /^clipit-\d{8}-\d{6}\.png$/);
});

test('lines that all start with "> " also paste as a quote, kept line by line', () => {
  const { quoteHtml } = require("../src/paste-forms");
  assert.equal(quoteHtml("> 一行目 <a>\r\n>   二行目\r\n>\r\n> 三行目\r\n"),
    "<blockquote><p>一行目 &lt;a&gt;<br>&nbsp;&nbsp;二行目</p><p>三行目</p></blockquote>");
  assert.equal(textHtml("> 引用"), "<blockquote><p>引用</p></blockquote>");
  for (const text of ["> a\nb", ">> a", ">a", "a > b", ">", ""]) assert.equal(quoteHtml(text), null, text);
});

test('"- " or "1. " items paste as a list, and one fenced block as code', () => {
  const { listHtml, codeHtml } = require("../src/paste-forms");
  assert.equal(listHtml("- a <b>\r\n* c\n"), "<ul><li>a &lt;b&gt;</li><li>c</li></ul>");
  assert.equal(listHtml("・項目\n• 次"), "<ul><li>項目</li><li>次</li></ul>");
  assert.equal(textHtml("1. one\n2) two"), "<ol><li>one</li><li>two</li></ol>");
  assert.equal(textHtml("3. one\n5) two\n6. three"), '<ol><li value="3">one</li><li value="5">two</li><li>three</li></ol>');
  for (const text of ["- a", "- a\nb", "-a\n-b", "*強調*\n*x*", "- a\n1. b", "  - a\n  - b"]) assert.equal(listHtml(text), null, text);
  assert.equal(codeHtml("```js\n  x < 1\n\ny\n```\n"), "<pre><code>  x &lt; 1\n\ny</code></pre>");
  for (const text of ["```\na\n```\n```\nb\n```", "```\na", "前置き\n```\na\n```", "```\n```"]) assert.equal(codeHtml(text), null, text);
  assert.equal(textHtml("```\na\tb\nc\td\n```"), "<pre><code>a\tb\nc\td</code></pre>");
});
