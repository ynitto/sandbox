"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { markdownToHtml } = require("../src/markdown-html");
const { htmlToMarkdown } = require("../src/html-markdown");

// Attributes that only carry the look are noise in these comparisons.
const html = (text) => markdownToHtml(text).replace(/ style="[^"]*"/g, "");

// Just enough of a DOM for well-formed HTML; the real app uses DOMParser.
function parse(source) {
  const element = (tagName, attributes = {}) => ({
    nodeType: 1, tagName, childNodes: [], getAttribute: (name) => attributes[name] ?? null,
    get textContent() { return this.childNodes.map((child) => child.textContent).join(""); },
  });
  const decode = (text) => text.replaceAll("&lt;", "<").replaceAll("&gt;", ">").replaceAll("&nbsp;", "\u00a0").replaceAll("&amp;", "&");
  const root = element("BODY");
  const stack = [root];
  for (const [, closing, tag, attributes, text] of source.matchAll(/<(\/?)(\w+)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*\/?>|([^<]+)/g)) {
    if (text !== undefined) stack.at(-1).childNodes.push({ nodeType: 3, textContent: decode(text) });
    else if (closing) stack.pop();
    else {
      const node = element(tag.toUpperCase(), Object.fromEntries(
        [...attributes.matchAll(/([\w-]+)(?:="([^"]*)")?/g)].map(([, name, value]) => [name, decode(value ?? "")])));
      stack.at(-1).childNodes.push(node);
      if (!["br", "hr", "img", "input"].includes(tag)) stack.push(node);
    }
  }
  return root;
}
const markdown = (source) => htmlToMarkdown(parse(source));

test("Markdown from a chat answer becomes formatted text", () => {
  for (const [source, expected] of [
    ["## 概要 ##\n\n**太字**と*斜体*と`a<b`\n次の行", "<h2>概要</h2><p><strong>太字</strong>と<em>斜体</em>と<code>a&lt;b</code><br>次の行</p>"],
    ["- a\n- b\n  - c\n\n  続き\n\n- d\n\n終わり", "<ul><li>a</li><li>b<ul><li>c</li></ul><p>続き</p></li><li>d</li></ul><p>終わり</p>"],
    ["3. x\n4. y\n- z", '<ol start="3"><li>x</li><li>y</li></ol><ul><li>z</li></ul>'],
    ["1. 手順\n   ```sh\n   npm test\n     x\n   ```", "<ol><li>手順<pre>npm test\n  x</pre></li></ol>"],
    ["| a | b |\n|---|:-:|\n| 1 | **2** |\n後", "<table><tr><th>a</th><th>b</th></tr><tr><td>1</td><td><strong>2</strong></td></tr></table><p>後</p>"],
    ["> 引用\n> - x\n\n---", "<blockquote><p>引用</p><ul><li>x</li></ul></blockquote><hr>"],
    ["- [x] 済\n- [ ] 未", "<ul><li>☑ 済</li><li>☐ 未</li></ul>"],
    ["~~旧~~ ***強*** \\*そのまま\\* 2*3*4 __init__", "<p><s>旧</s> <strong><em>強</em></strong> *そのまま* 2*3*4 __init__</p>"],
  ]) assert.equal(html(source), expected, source);
});

test("links work and nothing in the source can add its own HTML", () => {
  assert.equal(html("[資料](https://a.com/x_(y)?a=1&b=2) https://b.com/x_y_z. [https://c.com](https://c.com)"),
    '<p><a href="https://a.com/x_(y)?a=1&amp;b=2">資料</a> <a href="https://b.com/x_y_z">https://b.com/x_y_z</a>. ' +
    '<a href="https://c.com">https://c.com</a></p>');
  for (const source of ["<img src=x onerror=alert(1)>", "[x](javascript:alert(1))", "`<script>`", "```\n</pre><script>\n```",
    '[x](https://a.com/"onclick="y)', "| <script> | b |\n|--|--|\n| c | d |"]) {
    assert.doesNotMatch(markdownToHtml(source), /<(?:img|script)|href="javascript|"onclick=/i, source);
  }
});

test("copied web pages and documents become Markdown", () => {
  for (const [source, expected] of [
    ['<h2><b>見出し</b></h2><p>本文 <strong>太字 </strong>と<em>斜体</em>\n  <a href="https://a.com/x(1)">資料</a></p>',
      "## 見出し\n\n本文 **太字** と*斜体* [資料](https://a.com/x%281%29)"],
    ["<ul><li>a<ul><li>b</li></ul></li><li><p>c</p></li></ul><ol start=\"3\"><li>x</li></ol>", "- a\n  - b\n- c\n\n3. x"],
    ["<ol><li>a</li><ul><li>b</li></ul><li>c</li></ol>", "1. a\n   - b\n2. c"],
    ["<table><tr><th>名前</th><th>値</th></tr><tr><td>a|b</td><td><p>1</p><p>2</p></td></tr></table>",
      "| 名前 | 値 |\n| --- | --- |\n| a\\|b | 1<br>2 |"],
    ["<table><tr><td><h1>配置用</h1></td></tr></table>", "# 配置用"],
    ['<pre><code class="language-js">a *b*\n  c\n</code></pre><p><code>x`y</code></p>', "```js\na *b*\n  c\n```\n\n`` x`y ``"],
    ["<blockquote><p>a</p><p>b</p></blockquote><hr><p>x<br>y</p>", "> a\n>\n> b\n\n---\n\nx\ny"],
    ['<b style="font-weight:normal"><p><span style="font-weight:700">太</span>細</p></b>', "**太**細"],
    ['<p style="mso-list:l0 level1 lfo1"><span style="mso-list:Ignore">・&nbsp;</span>一</p>' +
      '<p style="mso-list:l0 level2 lfo1"><span style="mso-list:Ignore">1.&nbsp;</span>二</p><p>後</p>', "- 一\n  1. 二\n\n後"],
    ['<p><a href="javascript:x">押す</a><a href="https://a.com">https://a.com</a></p><style>p{}</style>', "押すhttps://a.com"],
  ]) assert.equal(markdown(source), expected, source);
});

test("a nested list keeps to the width of the marker above it", () => {
  const word = (level, mark, text) =>
    `<p style="mso-list:l0 level${level} lfo1"><span style="mso-list:Ignore">${mark}&nbsp;</span>${text}</p>`;
  for (const [source, expected] of [
    // A sub-list beside item 10 needs four spaces.
    ['<ol start="9"><li>a</li><ul><li>b</li></ul><li>c</li><ul><li>d</li></ul></ol>', "9. a\n   - b\n10. c\n    - d"],
    [word(1, "1.", "一") + word(2, "・", "二") + word(3, "・", "三") + word(1, "10.", "四") + word(2, "・", "五"),
      "1. 一\n   - 二\n     - 三\n10. 四\n    - 五"],
    // Only the sub-items were copied.
    [word(3, "・", "a") + word(4, "・", "b") + word(3, "・", "c"), "- a\n  - b\n- c"],
    [word(1, "1.", "x<br>y"), "1. x\n   y"],
  ]) assert.equal(markdown(source), expected, source);
});

test("formatted text made from Markdown can be turned back", () => {
  const source = "# 題\n\n- **a**\n  - b\n\n1. x\n2. y\n\n| a | b |\n| --- | --- |\n| 1 | 2 |\n\n[l](https://a.com/)";
  assert.equal(markdown(markdownToHtml(source)), source);
});

test("inline code retains spaces beyond the Markdown padding", () => {
  assert.equal(html("前 `  x  ` 後"), "<p>前 <code> x </code> 後</p>");
  assert.equal(html("前 ` x` 後"), "<p>前 <code> x</code> 後</p>");
  assert.equal(html("前 `   ` 後"), "<p>前 <code>   </code> 後</p>");
});

test("HTML table conversion accepts a fractional colspan as an integer", () => {
  assert.equal(markdown('<table><tr><td colspan="2.5">a</td><td>b</td></tr></table>'),
    "| a |  | b |\n| --- | --- | --- |");
});

test("HTML cells below a rowspan stay in their own columns", () => {
  for (const [source, expected] of [
    ['<tr><th>地域</th><th>担当</th><th>金額</th></tr><tr><td rowspan="2">東</td><td>山田</td><td>100</td></tr><tr><td>佐藤</td><td>200</td></tr><tr><td>西</td><td>鈴木</td><td>300</td></tr>',
      "| 地域 | 担当 | 金額 |\n| --- | --- | --- |\n| 東 | 山田 | 100 |\n|  | 佐藤 | 200 |\n| 西 | 鈴木 | 300 |"],
    // Together with colspan, in the middle and at the end of a row.
    ['<tr><td>a</td><td rowspan="2" colspan="2">b</td><td>c</td></tr><tr><td>d</td><td>e</td></tr>',
      "| a | b |  | c |\n| --- | --- | --- | --- |\n| d |  |  | e |"],
    ['<tr><td>a</td><td rowspan="3">b</td></tr><tr><td>c</td></tr><tr><td>d</td></tr>',
      "| a | b |\n| --- | --- |\n| c |  |\n| d |  |"],
    // A row fully occupied by cells from above still counts as a row.
    ['<tr><td rowspan="2">a</td><td rowspan="2">b</td></tr><tr></tr><tr><td>c</td><td>d</td></tr>',
      "| a | b |\n| --- | --- |\n|  |  |\n| c | d |"],
    // A span ends with its row group; 0 means "to the end of the group".
    ['<thead><tr><th rowspan="9">x</th><th>y</th></tr></thead><tbody><tr><td rowspan="0">1</td><td>2</td></tr><tr><td>3</td></tr></tbody><tbody><tr><td>4</td><td>5</td></tr></tbody>',
      "| x | y |\n| --- | --- |\n| 1 | 2 |\n|  | 3 |\n| 4 | 5 |"],
  ]) assert.equal(markdown(`<table>${source}</table>`), expected, source);
});

test("long unmatched input is converted quickly", () => {
  const started = Date.now();
  for (const text of ["**a ".repeat(20_000), "- a\n".repeat(20_000), "[".repeat(20_000), "|a".repeat(20_000), "a|b\n".repeat(20_000),
    "```\n".repeat(10_001), "![".repeat(20_000), "`a ".repeat(20_000)]) markdownToHtml(text);
  assert.ok(Date.now() - started < 10_000, String(Date.now() - started));
});

test("escaped symbols and tags in a table cell are text, not formatting", () => {
  const cell = (text) => /<td>([\s\S]*?)<\/td>/.exec(html(`| a | b |\n|---|---|\n| ${text} | z |`))[1];
  assert.equal(cell("\\*x\\*"), "*x*");
  assert.equal(cell("&lt;b&gt;x&lt;/b&gt;"), "&lt;b&gt;x&lt;/b&gt;");
  assert.equal(cell("`a\\|b`"), "<code>a|b</code>");
  assert.equal(cell("x<br>**y**"), "x<br><strong>y</strong>");
  assert.equal(cell("[l](https://a.com/?a=1&amp;b=2)"), '<a href="https://a.com/?a=1&amp;b=2">l</a>');
  assert.equal(cell("https://a.com/?a=1&amp;b=2"), '<a href="https://a.com/?a=1&amp;b=2">https://a.com/?a=1&amp;b=2</a>');
  assert.equal(cell("&lt;https://a.com/x&gt;"), '&lt;<a href="https://a.com/x">https://a.com/x</a>&gt;');
});

test("table links preserve balanced parentheses and decode URL labels once", () => {
  const cell = (source) => html("| link |\n| --- |\n| " + source + " |").match(/<td>(.*?)<\/td>/)[1];
  assert.equal(cell("https://)"), "https://)");
  assert.equal(cell("https://a.com/?q=YQ=="), '<a href="https://a.com/?q=YQ==">https://a.com/?q=YQ==</a>');
  assert.equal(cell("==https://a.com=="), '<mark><a href="https://a.com">https://a.com</a></mark>');
  assert.equal(cell("(https://a.com/x_(y))"), '(<a href="https://a.com/x_(y)">https://a.com/x_(y)</a>)');
  assert.equal(cell("[https://a.com/?a=1&amp;b=2](https://b.com)"),
    '<a href="https://b.com">https://a.com/?a=1&amp;b=2</a>');
});

test("emphasis split over neighbouring elements becomes one mark, and list numbers are kept", () => {
  for (const [source, expected] of [
    ['<p><span style="font-weight:700">重要</span><span style="font-weight:700">事項</span>です</p>', "**重要事項**です"],
    ["<p><s>a</s><s>b</s></p>", "~~ab~~"],
    ["<div><span><b>a</b><b><i>b</i></b></span></div>", "**a*b***"],
    ["<p><b>a </b><b>b</b> <b>c</b></p>", "**a b** **c**"],
    ["<p><b>a</b><code>x</code><b>b</b></p>", "**a**`x`**b**"],
    ['<h2 style="font-style:italic">a</h2>', "## *a*"],
    ['<p style="mso-list:l0 level1;font-weight:bold">a</p>', "- **a**"],
    ['<ol start="0"><li>x</li><li>y</li></ol>', "0. x\n1. y"],
    ['<ol><li>x</li><li value="5">y</li><li>z</li></ol>', "1. x\n5. y\n6. z"],
    ['<ol start="-1"><li>x</li></ol>', "1. x"],
  ]) assert.equal(markdown(source), expected, source);
});
