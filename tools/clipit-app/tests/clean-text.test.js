"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { CLEANERS, DEFAULT_PROMPTS, cleanText, joinTexts, addPrompt, isPrompt } = require("../src/clean-text");

const check = (id, cases) => {
  for (const [input, expected] of cases) assert.equal(cleanText(input, id), expected, JSON.stringify(input));
};

test("every kind of emphasis is removed, not only bold", () => {
  check("emphasis", [
    ["これは**重要**です。", "これは重要です。"],
    ["***強い*** **a *b* c** *斜体* __two words__ _it_", "強い a b c 斜体 two words it"],
    ["==目立つ== <strong>x</strong> <em class=\"a\">y</em> <mark>z</mark>", "目立つ x y z"],
    ["## 🚀 **特徴**\n- ✅ 速い\n- 💡 **簡単**: 使える ✨", "## 特徴\n- 速い\n- 簡単: 使える"],
    ["1️⃣ 準備\n2️⃣ 実行", "1. 準備\n2. 実行"],
    ["**https://example.com/a_b_c**", "https://example.com/a_b_c"],
    ["⚠️ 注意", "注意"],
  ]);
});

test("symbols that carry meaning are kept", () => {
  for (const text of [
    "2**3**4", "a*b*c", "a * b * c", "f(*args, **kwargs)", "__init__ と __name__", "*.js,*.ts", "src/**/*.js **/a/**",
    "count(*) + sum(*)", "/** doc */ /* x */ /*y*/", "snake_case_name", "a == b == c", "a==b==c", "\\*literal\\*",
    "`**code**` と ``a ` **b**``", "```js\nconst a = '**x**'; // 🚀\n```", "~~旧~~ 新", "ありがとう😊", "了解👍",
    "✅ 合格\n❌ 不合格", "─ 「引用」 — ダッシュ", "char *a, *b;", "Claude™", "* 項目\n* 項目", "😊", "🚀",
    "https://example.com/**a**/?x=_y_",
  ]) assert.equal(cleanText(text, "emphasis"), text);
});

test("the default clean-up fixes spacing and leftovers but keeps the structure", () => {
  check("auto", [
    ["\n    def f():\n        return 1  \n\n\n\n    f()\n", "def f():\n    return 1\nf()"],
    ["a​b c﻿", "ab c"],
    ["# 見出し\n\n- **項目**\n  - 子", "# 見出し\n- 項目\n  - 子"],
    ["結論です。:contentReference[oaicite:1]{index=1} 次【12†source】 citeturn0search0", "結論です。 次"],
    ["https://a.com/?utm_source=chatgpt.com https://a.com/?utm_source=chatgpt.com&b=1 https://a.com/?b=1&utm_source=openai",
      "https://a.com/ https://a.com/?b=1 https://a.com/?b=1"],
    // Tracking cleanup now deliberately removes UTM keys, independently of their values.
    ["https://a.com/?utm_source=openai-blog&b=1 https://a.com/?utm_source=openai_news https://a.com/?utm_source=chatgpt.com.au",
      "https://a.com/?b=1 https://a.com/ https://a.com/"],
    ["参照: https://a.com/?utm_source=chatgpt.com. 次", "参照: https://a.com/. 次"],
    ["\ta\tb\t\n\tc\td\t", "\ta\tb\t\n\tc\td\t"],
    ["  a  \r\n  b", "a\r\nb"],
    ["　全角の字下げ", "全角の字下げ"],
  ]);
});

test("plain text drops Markdown without losing addresses, code or order", () => {
  check("plain", [
    ["## **概要** ##\n\n> 引用\n> > 深い\n\n---\n\n- a\n  * b\n- [x] c\n1. d", "概要\n\n引用\n深い\n\na\n  b\nc\n1. d"],
    ["[資料](https://a.com/x_y_z) と [https://a.com](https://a.com) ![図](a.png)", "資料 (https://a.com/x_y_z) と https://a.com 図"],
    ["詳細は[資料](https://a.com/x)。次は（https://a.com/y）。", "詳細は資料 (https://a.com/x)。次は（https://a.com/y）。"],
    ["`npm test` を実行\n```sh\n# comment\na **b**\n```\n終わり", "npm test を実行\n# comment\na **b**\n終わり"],
    ["| a | b |\n|---|:-:|\n| 1 | **2** |", "a\tb\n1\t2"],
    ["    ## 概要\n\n    - 速い", "概要\n\n速い"],
    ["\\*そのまま\\* 1\\. x<br>y", "*そのまま* 1. x\ny"],
  ]);
});

test("indentation is aligned and nested code keeps its steps", () => {
  check("indent", [
    ["\t\ta\n\t\t\tb", "a\n    b"],
    ["\ta\n        b", "a\n    b"],
    ["const a = 1;\n        const b = 2;\n          c();", "const a = 1;\nconst b = 2;\n  c();"],
    ["def f():\n    return 1", "def f():\n    return 1"],
    ["- a\n  - b", "- a\n  - b"],
    ["one", "one"],
  ]);
});

test("wrapped lines join into paragraphs and lists stay separate", () => {
  check("join", [
    ["これは長い\n文章です。\n\n次の段落", "これは長い文章です。\n\n次の段落"],
    ["The quick\nbrown exam-\nple.", "The quick brown example."],
    ["手順\n- 一つ目の\n  続き\n- 二つ目\n1. 番号", "手順\n- 一つ目の続き\n- 二つ目\n1. 番号"],
    ["値は\n3.5 です", "値は3.5 です"],
  ]);
});

test("long input with unmatched marks finishes quickly", () => {
  const started = Date.now();
  for (const text of ["**a ".repeat(50_000), "*".repeat(100_000), "`".repeat(50_000), "_a ".repeat(50_000), "🚀".repeat(20_000),
    "==a".repeat(50_000), "```\n".repeat(20_001), "[".repeat(50_000), "`a ".repeat(30_000), "- ".repeat(50_000) + "x"]) {
    for (const { id } of CLEANERS) cleanText(text, id);
  }
  assert.ok(Date.now() - started < 10_000, String(Date.now() - started));
});

test("a long run of one mark is not rescanned from every position", () => {
  for (const text of ["`".repeat(50_000), "[".repeat(50_000)]) {
    const started = Date.now();
    assert.equal(cleanText(text, "plain"), text);
    assert.ok(Date.now() - started < 1_000, String(Date.now() - started));
  }
  assert.equal(cleanText("[メモ [手順](https://example.com)", "plain"), "[メモ 手順 (https://example.com)");
});

test("several texts are joined with blank lines and one text is left alone", () => {
  assert.equal(joinTexts(["  a \n"]), "  a \n");
  assert.equal(joinTexts(["\n  a\n    b\n\n", " ", "c"]), "  a\n    b\n\nc");
  assert.equal(joinTexts(["a\r\nb", "c\nd"]), "a\r\nb\r\n\r\nc\r\nd");
});

test("lists become one line and replies are quoted", () => {
  assert.equal(cleanText("a\r\n b \r\n\r\nc\td\r\n", "comma"), "a, b, c, d");
  assert.equal(cleanText("\na\n\n  b\n", "quote"), "> a\n>\n>   b");
});

test("JSON is indented without changing its numbers", () => {
  assert.equal(cleanText('{"id":12345678901234567890,"a":[1.0,"1.0",null]}', "json"),
    '{\n  "id": 12345678901234567890,\n  "a": [\n    1.0,\n    "1.0",\n    null\n  ]\n}');
  assert.throws(() => cleanText("{a:1}", "json"), /JSON/);
});

test("a prompt goes before or after the untouched text", () => {
  const body = "  **a**\n    b";
  assert.equal(addPrompt("\n" + body + "\n\n", { text: "以下を調べて", position: "before" }), "以下を調べて\n\n" + body);
  assert.equal(addPrompt(body, { text: " 以上は？ ", position: "after" }), body + "\n\n以上は？");
  assert.equal(addPrompt("a\r\nb", { text: "x", position: "before" }), "x\r\n\r\na\r\nb");
  assert.ok(DEFAULT_PROMPTS.every(isPrompt));
  assert.throws(() => addPrompt("a", { text: " ", position: "before" }), /指示/);
  assert.throws(() => cleanText("a", "toString"), /不明/);
});

test("a line start goes before every line and keeps its spaces", () => {
  const { promptText } = require("../src/clean-text");
  assert.equal(addPrompt("\nconst a = 1;\n\n  b();\n\n", { text: "// ", position: "lines" }), "// const a = 1;\n//\n//   b();");
  assert.equal(addPrompt("a\r\nb", { text: "- ", position: "lines" }), "- a\r\n- b");
  assert.equal(promptText({ text: "> ", position: "lines" }), "> ");
  assert.equal(promptText({ text: " 以上は？ ", position: "after" }), "以上は？");
  assert.equal(isPrompt({ text: "a\nb", position: "lines" }), false);
  assert.equal(isPrompt({ text: "  ", position: "lines" }), false);
});

test("lines can be numbered, have their shared mark taken off, or take a text at their end", () => {
  assert.equal(cleanText("a\n\n- b\n・c\n3) d\n", "number"), "1. a\n\n2. b\n3. c\n4. d");
  assert.equal(cleanText("// a\r\n//   b\r\n//\r\n// c", "unprefix"), "a\r\n  b\r\n\r\nc");
  assert.equal(cleanText("> a\n>\n> b", "unprefix"), "a\n\nb");
  assert.equal(cleanText("1. a\n2. b\n10) c", "unprefix"), "a\nb\nc");
  assert.equal(cleanText("- a\n- b", "unprefix"), "a\nb");
  assert.equal(cleanText("- a\n  - b\n- c", "unprefix"), "a\n  b\nc");
  assert.equal(cleanText("  1. a\r\n    - b\r\n\r\n  2. c", "unprefix"), "a\r\n  b\r\n\r\nc");
  assert.equal(cleanText("・りんご\n・みかん", "unprefix"), "りんご\nみかん");
  for (const text of ["- a\n  continued", "1.5 kg\n2 kg"]) assert.equal(cleanText(text, "unprefix"), text, text);
  for (const text of ["**a**\n**b**", "plain\ntext", "| a |\n| b |"]) assert.equal(cleanText(text, "unprefix"), text, text);
  assert.equal(addPrompt("a\r\n\r\nb\r\n", { text: " \\", position: "line-ends" }), "a \\\r\n\r\nb \\");
  assert.equal(isPrompt({ text: ",", position: "line-ends" }), true);
});

test("removing an indented quote or comment turns bare markers into blank lines", () => {
  check("unprefix", [
    ["  > 始め\n  >\n  >   続き", "始め\n\n  続き"],
    ["\t// first\r\n\t//\r\n\t//   next", "first\r\n\r\n  next"],
  ]);
});

test("a single slash is not a line mark, so block comments keep their opening", () => {
  for (const text of ["/* a */\n/* b */", "/ a\n/ b"]) assert.equal(cleanText(text, "unprefix"), text, text);
  assert.equal(cleanText("/// a\n/// b", "unprefix"), "a\nb");
  assert.equal(cleanText(" * a\n * b", "unprefix"), "a\nb");
});

test("a text put at line ends follows the last visible character", () => {
  assert.equal(addPrompt("a  \n\nb\t\nc", { text: ",", position: "line-ends" }), "a,\n\nb,\nc,");
  assert.equal(addPrompt("  a  \r\n  b", { text: " \\", position: "line-ends" }), "  a \\\r\n  b \\");
});

test("full-width letters, digits, symbols and spaces become half-width, and kana stay", () => {
  check("halfwidth", [
    ["ＡＢＣ　ｘｙｚ　０１２３", "ABC xyz 0123"],
    ["（ｉｄ）＝＃４２！？＠～［］｛｝", "(id)=#42!?@~[]{}"],
    ["カタカナとひらがな。読点、そのまま", "カタカナとひらがな。読点、そのまま"],
    ["ﾊﾝｶｸ　ＯＫ\r\n２行目", "ﾊﾝｶｸ OK\r\n2行目"],
  ]);
  assert.ok(CLEANERS.some(({ id, label }) => id === "halfwidth" && label === "英数字を半角にする"));
});

test("auto unwraps isolated values and preserves prose, syntax and tables", () => {
  check("auto", [
    ['　\t " abc "　', "abc"], ["abc\t", "abc"], ["\tabc", "abc"],
    ['"Hello world"', "Hello world"], ['"abc', "abc"], ['abc"', "abc"],
    ['"\'abc\'"', "abc"], ["「『abc』」", "abc"], ["“a\nb”", "a\nb"],
    ["【abc】", "abc"], ["（abc）", "abc"], ["(abc", "abc"], ["abc]", "abc"], ["`abc`", "abc"],
  ]);
  for (const text of ["users'", "'tis", "`f(x)`", "`**code**`", "彼は「行く」と言った", 'He said "hello"', '"Hello," she said.',
    "(1+2)*3", "f(x)", "https://a.org/f(x)", '{"a":1}', '["a"]', "```js\nf(x)\n```",
    'const a = "abc"', "a\nb」", "\ta\tb\t\n\tc\td\t"]) assert.equal(cleanText(text, "auto"), text);
});

test("auto keeps the relative indentation of the first of several lines", () => {
  check("auto", [
    ["        return a;\n    }\n", "    return a;\n}"],
    ["　段落1\n　段落2", "　段落1\n　段落2"],
    ["  a\tb\n1\t2", "  a\tb\n1\t2"],
  ]);
});

test("outer follows auto in the clean menu", () => {
  const auto = CLEANERS.findIndex(({ id }) => id === "auto");
  assert.ok(auto >= 0);
  assert.deepEqual(CLEANERS[auto + 1], { id: "outer", label: "前後を切る" });
});

test("outer removes only surrounding marks, spaces and blank lines", () => {
  check("outer", [
    ['"abc"', "abc"], ['"abc', "abc"], ['abc"', "abc"], ["(abc", "abc"], ["abc]", "abc"],
    ['　\t "  abc　"\t ', "abc"], ["「『（abc）』」", "abc"], ["【abc】", "abc"],
    ["\n \t　\nabc\n　\n", "abc"], ["\t\n　 ", ""],
    ['"**abc**"', "**abc**"], ['"🚀 a\u200bb【12†source】"', "🚀 a\u200bb【12†source】"],
    ["  a  \n  b  ", "  a  \n  b"], ["\n  a  \n\n\n    b\n ", "  a  \n\n\n    b"],
    ["\r\n\r\nabc\r\n\r\n", "abc"], ["“a\r\nb”", "a\r\nb"],
    ["\ta\tb\t", "a\tb"],
  ]);
});

test("outer removes blank lines exposed by wrappers and keeps internal blank lines", () => {
  check("outer", [
    ['"\nabc\n"', "abc"], ['" \nabc\n "', "abc"], ['"\n\'abc\'\n"', "abc"],
    ["「\nabc\n」", "abc"], ['"a\n\nb"', "a\n\nb"],
  ]);
});

test("outer preserves apostrophes, code, JSON, tables, URLs and prose", () => {
  for (const text of [
    "users'", "'tis", "```js\nf(x)\n```", '{"a":1}', '["a"]', "\ta\tb\t\n\tc\td\t",
    "https://a.org/f(x)", "彼は「行く」と言った", 'He said "hello"', "a\nb」",
  ]) assert.equal(cleanText(text, "outer"), text);
});

test("auto and outer keep tags, placeholders and arrows, and unwrap autolinks", () => {
  for (const action of ["auto", "outer"]) {
    for (const text of ["<div>", "</div>", "<br/>", "<T>", "<!-- x -->", "{id}", "{foo", "foo}", "->", "<-"]) {
      assert.equal(cleanText(text, action), text, `${action}: ${text}`);
    }
    assert.equal(cleanText("<https://example.com/a>", action), "https://example.com/a");
    assert.equal(cleanText("<user@example.com>", action), "user@example.com");
    assert.equal(cleanText('"<div>"', action), "<div>");
  }
});

test("blank-line button compresses runs but keeps content and exact line endings", () => {
  assert.ok(CLEANERS.some(({ id, label }) => id === "blank-lines" && label === "空行を取り除く"));
  check("blank-lines", [
    ["行1\n\n\n行2", "行1\n行2"],
    ["\r\n\r\n  行1  \r\n \t　\r\n行2\r\n\r\n", "\r\n  行1  \r\n行2\r\n"],
    ["x\r\ry\r", "x\ry\r"],
    ["x\r\n\ny\nz", "x\r\ny\nz"],
    ["x\r\ny\r\n", "x\r\ny\r\n"],
    ["alpha  \n  beta\n", "alpha  \n  beta\n"],
    ["左\t右\n\t\n\n1\t2", "左\t右\n\t\n1\t2"],
    ["", ""],
  ]);
});

test("manual and automatic blank-line removal keep fenced code and empty TSV rows", () => {
  for (const action of ["auto", "blank-lines"]) {
    check(action, [
      ["前\n\n````js\na();\n\n\n```\n\nb();\n````\n\n後", "前\n````js\na();\n\n\n```\n\nb();\n````\n後"],
      ["前\n\n~~~\na\n\nb", "前\n~~~\na\n\nb"],
      ["前\n\n```py\n````\n\n後", "前\n```py\n````\n後"],
      ["左\t右\r\n\t\r\n\r\n1\t2", "左\t右\r\n\t\r\n1\t2"],
    ]);
  }
});

test("auto detects blank spaces without requiring other cleanup", () => {
  check("auto", [
    ["一行目\r\n\r\n二行目", "一行目\r\n二行目"],
    ["A\n \t　\nB\nC", "A\nB\nC"],
    ["A\nB", "A\nB"],
  ]);
});

test("a link followed by punctuation, or with parentheses in its address, is still a link", () => {
  check("plain", [
    ["See [docs](https://a.com/x).", "See docs (https://a.com/x)."],
    ["[a](https://a.com), [b](https://b.com/y); ok", "a (https://a.com), b (https://b.com/y); ok"],
    ["[w](https://e.org/Foo_(bar)) です", "w (https://e.org/Foo_(bar)) です"],
    ["[w](https://e.org/Foo_(bar)).", "w (https://e.org/Foo_(bar))."],
    ["[https://a.com](https://a.com).", "https://a.com."],
    ["**[x](https://a.com)**: y", "x (https://a.com): y"],
    ["![図](https://a.com/i.png).", "図."],
    // Symbols inside an address stay as they are.
    ["https://a.com/a_b_c/*x*/d.", "https://a.com/a_b_c/*x*/d."],
    ["(https://e.org/Foo_(bar))", "(https://e.org/Foo_(bar))"],
  ]);
  check("auto", [
    ["**https://a.com/x**. *https://a.com/y*, z", "https://a.com/x. https://a.com/y, z"],
    ["See [docs](https://a.com/a_b_c).", "See [docs](https://a.com/a_b_c)."],
  ]);
});

test("a line break inside a table cell does not split the row in plain text", () => {
  check("plain", [["| a | b |\n|---|---|\n| x<br>y | z |", "a\tb\nx y\tz"], ["x<br>y", "x\ny"]]);
});

test("agent wrapping restores sentence and list boundaries, not every newline", () => {
  assert.ok(CLEANERS.some(({ id, label }) => id === "reflow" && label === "改行位置を整える"));
  check("reflow", [
    ["これは長い\n文章です。\n次の文です。\n\n次の段落です。", "これは長い文章です。\n次の文です。\n\n次の段落です。"],
    ["# 見出し\r\n- 項目の途中で\r\n  改行された。\n  - 子項目\r- 次の項目", "# 見出し\r\n- 項目の途中で改行された。\n  - 子項目\r- 次の項目"],
    ["  - 詳しい説明です。\n    次の説明も同じ項目です。\n  - 別の項目です。", "  - 詳しい説明です。\n    次の説明も同じ項目です。\n  - 別の項目です。"],
    ["A longer English sentence was wrapped\nacross two lines.\nNext sentence.", "A longer English sentence was wrapped across two lines.\nNext sentence."],
    ["a well-\nknown solution", "a well-known solution"],
    ["句点が次の行に折り返された\n。\n次の文", "句点が次の行に折り返された。\n次の文"],
    ["This is an exam\u00ad\nple.", "This is an example."],
    ["1️⃣ 準備\n2️⃣ 実行", "1️⃣ 準備\n2️⃣ 実行"],
  ]);
});

test("agent reflow leaves structured data, hard breaks and fenced or quoted blocks alone", () => {
  for (const text of [
    "前の説明です。\n\n```js\n// 長い日本語で説明して\n// 改行する\n```\n後の説明。",
    "~~~\n日本語の長いコメントの途中で\n改行しました。", "概要\n---\nこれは説明です。",
    "> これは長い文章の途中で\n> 改行された。", "| 項目 | 説明 |\n| --- | --- |\n| A | 内容 |",
    "項目,説明\n長い説明の途中で,補足の文です", "A\tB\r\n長い説明\t値",
    "2026-12-28 10:00:00 処理の途中で\n2026-12-28 10:01:00 再開した",
    "これは長い説明で  \n改行を残す。", "これは長い説明で\\\n改行を残す。",
    "これは長い説明で\n    const a = 1;", "これは長い説明で\nhttps://example.com/a",
    'const a = "長い文の説明"\nconst b = "続きの説明"',
  ]) assert.equal(cleanText(text, "reflow"), text, text);
});

test("emoji button removes whole emoji sequences without stripping text syntax", () => {
  assert.ok(CLEANERS.some(({ id, label }) => id === "emoji" && label === "絵文字を取り除く"));
  check("emoji", [
    ["## 🚀 **特徴**\r\n- ✅ 速い\n- 💡 **簡単**: 使える ✨", "## **特徴**\r\n- 速い\n- **簡単**: 使える"],
    ["絵文字👩🏽‍💻付き 🇯🇵 文。👨‍👩‍👧‍👦", "絵文字付き 文。"],
    ["a🚀b", "a b"], ["1️⃣ 準備\n2️⃣ 実行", "1. 準備\n2. 実行"],
    ["✅ 合格\n❌ 不合格", "合格\n不合格"],
    ["本文 🚀 `👩🏽‍💻` と https://example.com/🚀", "本文 `👩🏽‍💻` と https://example.com/🚀"],
    ["© ® ™ ← → 了解👍", "© ® ™ ← → 了解"],
    ["  🚀 本文  \r", "  本文  \r"],
    ["```\n# 🚀\n🚀", "```\n# 🚀\n🚀"],
  ]);
});

test("automatic cleanup restores clear wraps and removes decorative emoji, not verdicts or ambiguous line splits", () => {
  check("auto", [
    ["今回の目的はエージェントが出力した文章を読み\nやすく整形することです。\n次の文です。✨", "今回の目的はエージェントが出力した文章を読みやすく整形することです。\n次の文です。"],
    ["説明の途中で\n改行された。", "説明の途中で改行された。"],
    ["- 長い項目の説明。\n  さらに説明します。\n- 次", "- 長い項目の説明。\n  さらに説明します。\n- 次"],
    ["新機能🚀を追加しました。", "新機能を追加しました。"],
    ["✅ 合格\n❌ 不合格\n了解👍", "✅ 合格\n❌ 不合格\n了解👍"],
    ["項目1\n項目2\n項目3", "項目1\n項目2\n項目3"],
    ["```\n# 🚀\n🚀", "```\n# 🚀\n🚀"],
  ]);
});

test("bullet normalization keeps nested levels and other list syntax", () => {
  assert.ok(CLEANERS.some(({id}) => id === "bullets"));
  check("bullets", [
    ["• 親\r\n  ● 子\n    ◦ 孫\r    ・孫2\n  ・子2\n1. 番号\n- [x] 済", "- 親\r\n  - 子\n    - 孫\r    - 孫2\n  - 子2\n1. 番号\n- [x] 済"],
    ["・項目\n・次", "- 項目\n- 次"],
    ["・親\n ・子\n  ◦ 孫\n ・子2", "- 親\n  - 子\n    - 孫\n  - 子2"],
    ["• [x] 作業済み", "- [x] 作業済み"],
    ["中黒・を含む文\n```\n• value\n```", "中黒・を含む文\n```\n• value\n```"],
    ["    • インデントされたコード", "    • インデントされたコード"],
    ["A,B\n・値,C", "A,B\n・値,C"],
  ]);
  check("auto", [["• 最初\n  ● 次\n・最後", "- 最初\n  - 次\n- 最後"], ["・単独の見出し", "・単独の見出し"]]);
});

test("space normalization fixes copied prose while preserving formatting and data", () => {
  assert.ok(CLEANERS.some(({id}) => id === "spaces"));
  check("spaces", [
    ["これは  文章　　です。\r\n日 本 語 の 文", "これは文章です。\r\n日本語の文"],
    ["English  words   here.", "English words here."],
    ["  -  日 本 語 と  AI   agent  \n次", "  -  日本語と AI agent  \n次"],
    ["本文  `a  b`  続き https://example.com/a", "本文 `a  b` 続き https://example.com/a"],
    ["A  B\nC  D", "A  B\nC  D"],
    ["名前,値\nA  B,C", "名前,値\nA  B,C"],
    ["a\tb  c\n1\t2", "a\tb  c\n1\t2"],
    ["```\n日 本 語  \n```\n    code  value", "```\n日 本 語  \n```\n    code  value"],
    ["2026-12-28  INFO   done", "2026-12-28  INFO   done"],
  ]);
  check("auto", [
    ["日 本 語 の 文です。", "日本語の文です。"],
    ["説明  文章です。", "説明文章です。"],
    ["単 語", "単 語"],
    ["A  B\nC  D", "A  B\nC  D"],
  ]);
});

test("decorative rule removal keeps Markdown rules, table borders and code", () => {
  assert.ok(CLEANERS.some(({id}) => id === "decorative-rules"));
  check("decorative-rules", [
    ["前\r\n──────\r\n後\n━━━━━\n最後", "前\r\n後\n最後"],
    ["前\n---\n後\n***\n___", "前\n---\n後\n***\n___"],
    ["┌────┐\n│ 名前 │\n──────\n│ 値 │\n└────┘", "┌────┐\n│ 名前 │\n──────\n│ 値 │\n└────┘"],
    ["```text\n──────\n```\n    ━━━", "```text\n──────\n```\n    ━━━"],
    ["A ━ B", "A ━ B"],
  ]);
  check("auto", [["先です。\n──────\n後です。", "先です。\n後です。"]]);
});

test("auto combines the agent-copy cleaners without changing the original list structure", () => {
  check("auto", [
    ["## 🚀 **概要**\n──────\n• 日 本 語 の説明  です。\n  ● 項目の途中で\n    改行された。✨\n• 次の項目", "## 概要\n- 日本語の説明です。\n  - 項目の途中で改行された。\n- 次の項目"],
  ]);
});

test("gutter removal requires sequential numbers and leaves ordinary numbered lists", () => {
  assert.ok(CLEANERS.some(({id}) => id === "gutter"));
  check("gutter", [
    ["  12 | const x = 1;\r\n  13 |   next();\n  14 |", "const x = 1;\r\n  next();\n"],
    ["1│ alpha\n2│ beta", "alpha\nbeta"],
    ["1. 一つ\n2. 二つ", "1. 一つ\n2. 二つ"],
    ["1 | A\n3 | B", "1 | A\n3 | B"],
    ["1 | A\n2 | B\n5 | C\n6 | D", "1 | A\n2 | B\n5 | C\n6 | D"],
    ["| 1 | A |\n| 2 | B |", "| 1 | A |\n| 2 | B |"],
    ["番号 | 説明\n--- | ---\n1 | const x=1;\n2 | return x;\n3 | let y=2;", "番号 | 説明\n--- | ---\n1 | const x=1;\n2 | return x;\n3 | let y=2;"],
  ]);
  check("auto", [
    ["12 | const x = 1;\n13 |   next();\n14 | return x;", "const x = 1;\n  next();\nreturn x;"],
    ["1 | A\n2 | B\n3 | C", "1 | A\n2 | B\n3 | C"],
    ["番号 | 説明\n--- | ---\n1 | const x=1;\n2 | return x;\n3 | let y=2;", "番号 | 説明\n--- | ---\n1 | const x=1;\n2 | return x;\n3 | let y=2;"],
    ["1 | INFO received\n2 | WARN pending\n3 | INFO done", "INFO received\nWARN pending\nINFO done"],
  ]);
});

test("duplicate prose removes adjacent exact repeats, never global duplicates or structured rows", () => {
  assert.ok(CLEANERS.some(({id}) => id === "duplicate-prose"));
  check("duplicate-prose", [
    ["同じ説明\r\n同じ説明\n別の説明\r同じ説明", "同じ説明\n別の説明\r同じ説明"],
    ["最初の文。\n二番目の文。\n\n最初の文。\n二番目の文。\n\n最後", "最初の文。\n二番目の文。\n\n最後"],
    ["same\n\nsame", "same"],
    ["- same\n- same", "- same\n- same"],
    ["INFO retry\nINFO retry", "INFO retry\nINFO retry"],
    ["```\n同じ説明\n同じ説明\n```", "```\n同じ説明\n同じ説明\n```"],
    ["A\tB\nA\tB", "A\tB\nA\tB"],
  ]);
  check("auto", [
    ["これは十分に長い説明の文章です。\nこれは十分に長い説明の文章です。", "これは十分に長い説明の文章です。"],
    ["はい。\nはい。", "はい。\nはい。"],
    ["- これは十分に長い説明の文章です。\n- これは十分に長い説明の文章です。", "- これは十分に長い説明の文章です。\n- これは十分に長い説明の文章です。"],
  ]);
});

test("tracking cleanup works across prose links while keeping signed links and code", () => {
  assert.ok(CLEANERS.some(({id}) => id === "tracking"));
  const signed = "https://example.com/a?utm_source=chatgpt.com&X-Amz-Signature=abc";
  const source = "参考 https://example.com/a?utm_medium=x&keep=%E3%81%82#frag。\r\n[資料](https://example.org/Foo_(bar)?fbclid=123&x=2).\n" + signed;
  const expected = "参考 https://example.com/a?keep=%E3%81%82#frag。\r\n[資料](https://example.org/Foo_(bar)?x=2).\n" + signed;
  check("tracking", [[source, expected],
    ["Reference: https://example.net/?UTM_Campaign=ab&keep=1", "Reference: https://example.net/?keep=1"],
    ["`https://example.org/?utm_source=x` と https://example.org/?utm_id=x", "`https://example.org/?utm_source=x` と https://example.org/"],
    ["```\nhttps://example.org/?utm_source=x\n```", "```\nhttps://example.org/?utm_source=x\n```"],
    ["https://example.com/?utm_source=x&sig[0]=y", "https://example.com/?utm_source=x&sig[0]=y"],
    [signed, signed],
    ["https://example.com/?utm_source=x&amp;keep=y", "https://example.com/?utm_source=x&amp;keep=y"],
    ["https://example.com/?utm_x=ok&myutm_source=value#section", "https://example.com/?myutm_source=value#section"],
  ]);
  check("auto", [[source, expected.replace(/\r?\n/g, "\r\n")], [signed, signed]]);
  check("tracking", [["前 https://example.com/?utm_source=x，後", "前 https://example.com/，後"]]);
});

test("reflow and auto keep punctuation boundaries even within one list item", () => {
  const input = "- 最初の文はこれで終わります。\n  次の文は別の行です。";
  for (const action of ["reflow", "auto"]) {
    assert.equal(cleanText(input, action), input);
    assert.equal(cleanText("- 項目の途中で\n  改行された。", action), "- 項目の途中で改行された。");
  }
});

test("multiline inline code spans are literal, including same-length nested delimiters", () => {
  const first = "日本語の最初の文は説明のために置いた`ここまでが\nコードの内容で次の行にも続きます`。";
  const nested = "説明は **ここ** と ``a ` emoji 🚀  \n  b  c`` です。";
  for (const action of ["reflow", "auto", "emoji", "spaces", "tracking"]) {
    assert.equal(cleanText(first, action), first);
    assert.equal(cleanText(nested, action), nested);
  }
  assert.equal(cleanText(first + "\n**次の行**✨", "auto"), first + "\n次の行");
  const literalGutter = "説明 `a\n1 | first\n2 | second\nend`";
  assert.equal(cleanText(literalGutter, "gutter"), literalGutter);
});

test("auto keeps literal fenced content, but the explicit gutter action remains available", () => {
  const fence = "```text\n1 | INFO retained\n2 | WARN retained\n3 | ERROR retained\n```";
  assert.equal(cleanText(fence, "auto"), fence);
  assert.equal(cleanText(fence, "gutter"), "```text\nINFO retained\nWARN retained\nERROR retained\n```");
  assert.equal(cleanText("1 | INFO retained\n2 | WARN retained\n3 | ERROR retained", "auto"), "INFO retained\nWARN retained\nERROR retained");
  const mixed = "説明✨\n\n~~~text\n**literal**  🚀\n\n  https://example.com/?utm_source=x  \n~~~\n\n次の説明✨";
  assert.equal(cleanText(mixed, "auto"), "説明\n~~~text\n**literal**  🚀\n\n  https://example.com/?utm_source=x  \n~~~\n次の説明");
  for (const literal of ["> ```text\n> **literal** ⚠️\n> ```", "- ```js\n  **literal**  🚀\n  ```"]) {
    assert.equal(cleanText(literal, "auto"), literal);
  }
});

test("auto preserves mixed line endings inside literals", () => {
  const text = "説明\r\n~~~text\r\na\nb\r\n~~~\r\n次の行";
  assert.equal(cleanText(text, "auto"), text);
});

test("reflow handles supplementary Han characters at a wrap", () => {
  assert.equal(cleanText("日本語の説明𠮷\r\n𠮷野です。", "reflow"), "日本語の説明𠮷𠮷野です。");
});

test("a sentence ending inside square brackets keeps its line break", () => {
  const text = "- ［説明はここで終わります。］\r\n  次の文です。";
  for (const action of ["reflow", "auto"]) assert.equal(cleanText(text, action), text);
});
