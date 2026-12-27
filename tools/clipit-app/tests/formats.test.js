"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { FORMATS, formatOutput } = require("../src/formats");

test("raw text is unchanged and JSON formatting is strict", () => {
  assert.equal(formatOutput("  alpha\n", "raw"), "  alpha\n");
  assert.equal(formatOutput("{\"a\": [1,2]}", "json-one-line"), '{"a":[1,2]}');
  assert.equal(formatOutput("\uFEFF{\"a\":1}", "json"), '{\n  "a": 1\n}');
  assert.throws(() => formatOutput("not json", "json"), /JSON/);
  assert.throws(() => formatOutput("binary\0", "raw"), /テキスト/);
  assert.throws(() => formatOutput("a", "unknown"), /不明/);
});

test("an unknown entity in a Markdown table stays as written", () => {
  assert.equal(formatOutput("| a | b |\n|---|---|\n| &constructor; | &amp; |", "tsv"), "a\tb\r\n&constructor;\t&");
});

test("CSV with quoted commas, quotes and newlines converts to TSV", () => {
  const source = 'name,note\r\n"山田, A","a""b\nc"\r\n';
  assert.equal(formatOutput(source, "tsv"), 'name\tnote\r\n山田, A\t"a""b\nc"');
});

test("a quote inside a TSV cell is an ordinary character, as a spreadsheet copies it", () => {
  const source = '品名\tサイズ\r\nモニター\t27" ワイド\r\n';
  assert.equal(formatOutput(source, "csv"), '品名,サイズ\r\nモニター,"27"" ワイド"');
  assert.equal(formatOutput(source, "jsonl"), '{"品名":"モニター","サイズ":"27\\" ワイド"}\n');
  assert.equal(formatOutput('a\tb\n"x\ty"\t5"', "csv"), 'a,b\r\nx\ty,"5"""');
  // CSV stays strict: a stray quote there means the text is not a table.
  assert.throws(() => formatOutput('a,b\n1,5" x', "tsv"), /列数/);
});

test("JSON records, jagged tables and Markdown escaping", () => {
  assert.equal(formatOutput('[{"a":1},{"b":[2,3]}]', "csv"), 'a,b\r\n1,\r\n,"[2,3]"');
  assert.equal(formatOutput('a\tb\r\nx|y\t<z>', "markdown-table"), '| a | b |\n| --- | --- |\n| x\\|y | &lt;z&gt; |');
  assert.throws(() => formatOutput("a,b\n1,2,3", "tsv"), /列数/);
  assert.throws(() => formatOutput('[["a"],["b","c"]]', "csv"), /列数/);
  assert.throws(() => formatOutput('a,"unfinished', "markdown-table"), /列数/);
});

test("Markdown statistics preserve literal column names and display markers", () => {
  assert.equal(
    formatOutput("統計量\t**売上** [円]\t`原価`\r\n平均\t≈ 12\t—", "markdown-table"),
    "| 統計量 | &#42;&#42;売上&#42;&#42; &#91;円&#93; | &#96;原価&#96; |\n| --- | --- | --- |\n| 平均 | ≈ 12 | — |",
  );
});

test("line-oriented generators provide clean values directly in structured formats", () => {
  const uuid = "04bd1679-d483-4d59-9fc4-9f226abc8c2c";
  assert.equal(formatOutput(uuid + "\n", "raw", "uuid"), uuid);
  assert.equal(formatOutput(uuid + "\n", "json-one-line", "uuid"), JSON.stringify([uuid]));
  assert.equal(formatOutput(uuid + "\n", "tsv", "uuid"), "値\r\n" + uuid);
  assert.equal(formatOutput("Asia/Tokyo\n", "raw", "ts"), "Asia/Tokyo\n");
  assert.equal(new Set(FORMATS.map(({ id }) => id)).size, FORMATS.length);
});

test("JSON and tabular formats never round copied IDs, decimals, or exponents", () => {
  const input = '[{"id":9007199254740993,"price":0.1234567890123456789,"exp":1e400,"nested":[-0,9007199254740993]}]';
  assert.equal(formatOutput(input, "raw"), input);
  assert.equal(formatOutput(input, "json-one-line"), input);
  assert.match(formatOutput(input, "json"), /"id": 9007199254740993,\s+"price": 0\.1234567890123456789,\s+"exp": 1e400/);
  assert.equal(formatOutput(input, "tsv"), "id\tprice\texp\tnested\r\n9007199254740993\t0.1234567890123456789\t1e400\t[-0,9007199254740993]");
  assert.equal(formatOutput(input, "csv"), 'id,price,exp,nested\r\n9007199254740993,0.1234567890123456789,1e400,"[-0,9007199254740993]"');
  assert.match(formatOutput(input, "markdown-table"), /9007199254740993 \| 0\.1234567890123456789 \| 1e400 \| \[-0,9007199254740993\]/);
  assert.equal(formatOutput("[9007199254740993,-0,1.2000]", "tsv"), "値\r\n9007199254740993\r\n-0\r\n1.2000");
  assert.equal(formatOutput("9007199254740993", "json"), "9007199254740993");
  assert.throws(() => formatOutput("9007199254740993", "tsv"), /列数/);
});

test("JSON Lines keeps each record on one physical line without rounding numbers", () => {
  const source = '[{"id":9007199254740993,"body":"a\\nb","nested":{"price":12.300}},{"id":2e-9}]';
  const records = formatOutput(source, "jsonl");
  assert.equal(records, '{"id":9007199254740993,"body":"a\\nb","nested":{"price":12.300}}\n{"id":2e-9}\n');
  assert.equal(formatOutput('{"x":false}', "jsonl"), '{"x":false}\n');
  assert.equal(formatOutput('[null,["x",2],false]', "jsonl"), 'null\n["x",2]\nfalse\n');
});

test("JSON Lines gives copied CSV and TSV headers names and preserves original cell strings", () => {
  const tsv = '\uFEFF ID \tメモ\t空欄\r\n00123\t"改行\r\nつき"\t\r\n';
  assert.equal(formatOutput(tsv, "jsonl"), '{"ID":"00123","メモ":"改行\\r\\nつき","空欄":""}\n');
  assert.equal(formatOutput('id,subject\n001,"A,B"\n002,B', "jsonl"),
    '{"id":"001","subject":"A,B"}\n{"id":"002","subject":"B"}\n');
  assert.equal(formatOutput('__proto__,a\ncell,x', "jsonl"), '{"__proto__":"cell","a":"x"}\n');
});

test("JSON Lines supports generated values and rejects ambiguous headers or empty input", () => {
  const a = "b302bead-1e03-4c08-9297-1b99725ee853";
  const b = "5dc87ff6-0d20-466a-8eae-4d34f6f4043b";
  assert.equal(formatOutput(a + "\r\n" + b + "\r\n", "jsonl", "uuid"), `"${a}"\n"${b}"\n`);
  assert.throws(() => formatOutput('a, a\nx,y', "jsonl"), /列名/);
  assert.throws(() => formatOutput('a,\nx,y', "jsonl"), /列名/);
  assert.throws(() => formatOutput('a,b', "jsonl"), /データがありません/);
  assert.throws(() => formatOutput('[]', "jsonl"), /データがありません/);
  assert.throws(() => formatOutput('a,b\nx,y,z', "jsonl"), /ヘッダー付き/);
});

test("Markdown code wraps the original text without parsing or changing indentation", () => {
  const fence = "`".repeat(3);
  const source = "\n  日本語 <tag>\r\n\t001 # comment  \r\n\r\n";
  assert.ok(FORMATS.some(({ id }) => id === "markdown-code"));
  assert.equal(formatOutput(source, "markdown-code"), fence + "\n" + source + fence);
  assert.equal(formatOutput("  echo hi  ", "markdown-code"), fence + "\n  echo hi  \n" + fence);
  const uuid = "04bd1679-d483-4d59-9fc4-9f226abc8c2c";
  assert.equal(formatOutput(uuid + "\r\n", "markdown-code", "uuid"), fence + "\n" + uuid + "\r\n" + fence);
});

test("Markdown code chooses a fence that cannot be closed by pasted text", () => {
  const backticks = "`".repeat(3);
  const tildes = "~".repeat(4);
  const source = "  " + backticks + " \r\n\tconsole.log(1);\r\n";
  assert.equal(formatOutput(source, "markdown-code"), "~~~\n" + source + "~~~");
  const both = source + tildes + "\r" + "# stays inside";
  assert.equal(formatOutput(both, "markdown-code"), backticks + "`\n" + both + "\n" + backticks + "`");
  assert.throws(() => formatOutput(" \n\t", "markdown-code"), /テキストがありません/);
  assert.throws(() => formatOutput("binary\0", "markdown-code"), /テキスト/);
});

test("Markdown tables become TSV for Excel, decoding escapes ClipIt writes", () => {
  const source = "\n| 品名 | 説明 |  数量 |\n|:---|---|--:|\n| A\\|B | 1行目<br>2行目 | 1,500 |\n| &lt;x&gt; &amp; \\*y\\* | | 3 |\n\n";
  assert.equal(formatOutput(source, "tsv"), '品名\t説明\t数量\r\nA|B\t"1行目\n2行目"\t1,500\r\n<x> & *y*\t\t3');
  const written = formatOutput('a\tb\r\nx|y\t"p\nq"', "markdown-table");
  assert.equal(formatOutput(written, "tsv"), 'a\tb\r\nx|y\t"p\nq"');
  // GFM: optional outer pipes, missing cells are empty and extra cells are dropped.
  assert.equal(formatOutput("a | b\n--- | ---\n1 |\n2 | 3 | 4", "csv"), "a,b\r\n1,\r\n2,3");
  assert.equal(formatOutput("| 1列 |\n|---|\n| x |", "tsv"), "1列\r\nx");
  assert.throws(() => formatOutput("見出し\n---\n本文", "tsv"), /Markdown/);
  assert.throws(() => formatOutput("| a | b |\n| --- |\n| 1 | 2 |", "tsv"), /列数/);
});

test("Markdown tables keep commas inside cells instead of being read as CSV", () => {
  assert.equal(formatOutput("| 住所 | 金額 |\n|---|---|\n| 東京, 港区 | 1,000 |", "tsv"), "住所\t金額\r\n東京, 港区\t1,000");
});

test("AsciiDoc tables become TSV, including specs, spans and multi-line cells", () => {
  const source = [
    ".売上",
    '[cols="1,2,1",options="header"]',
    "|===",
    "|地域 |担当 |金額",
    "",
    "|東 |山田 +",
    "佐藤",
    "|100",
    "2+^|小計 |300",
    "|西 a|`a\\|b`",
    "|200",
    "|===",
  ].join("\n");
  assert.equal(formatOutput(source, "tsv"),
    '地域\t担当\t金額\r\n東\t"山田\n佐藤"\t100\r\n小計\t\t300\r\n西\t`a|b`\t200');
  // Without cols, the first line sets the width; one cell per line still works.
  assert.equal(formatOutput("|===\n| a | b\n\n| 1\n| 2\n| 3 | 4\n|===", "tsv"), "a\tb\r\n1\t2\r\n3\t4");
  assert.equal(formatOutput("|===\n| a | b\n.2+| x | y\n| z\n|===", "tsv"), "a\tb\r\nx\ty\r\n\tz");
  assert.equal(formatOutput("|===\n| a | b | c\n3*| -\n|===", "csv"), "a,b,c\r\n-,-,-");
  assert.equal(formatOutput('[%header,format=csv]\n,===\n名前,"メモ"\nA,B\n,===', "tsv"), "名前\tメモ\r\nA\tB");
  assert.equal(formatOutput(":===\na:b\nc:d\n:===", "tsv"), "a\tb\r\nc\td");
  assert.throws(() => formatOutput("|===\n| a | b\n", "tsv"), /AsciiDoc/);
});

test("AsciiDoc CSV tables keep commas, quotes and line breaks inside quoted cells", () => {
  const read = (body) => formatOutput(`,===\n${body}\n,===`, "tsv");
  assert.equal(read('名前,住所\n"Doe, Jane","1, A St"'), "名前\t住所\r\nDoe, Jane\t1, A St");
  assert.equal(read('a,b\n"x ""y"", z" , 2'), 'a\tb\r\n"x ""y"", z"\t2');
  assert.equal(read('a,b\n"1行目\n\n2行目",2\n\n3,'), 'a\tb\r\n"1行目\n\n2行目"\t2\r\n3\t');
  // A quote that does not wrap the whole cell is ordinary text.
  assert.equal(read('a,b\n5" pipe,"x" y'), 'a\tb\r\n"5"" pipe"\t"""x"" y"');
});

test("Excel tables copy as AsciiDoc tables that read back unchanged", () => {
  const excel = '品名\t数量\r\nA|B\t1\r\n"1行目\n2行目"\t\r\n';
  const written = formatOutput(excel, "asciidoc-table");
  assert.equal(written, '[cols="2*",options="header"]\n|===\n| 品名 | 数量\n| A\\|B | 1\n| 1行目 +\n2行目 |\n|===');
  assert.equal(formatOutput(written, "tsv"), '品名\t数量\r\nA|B\t1\r\n"1行目\n2行目"\t');
  assert.equal(formatOutput(written, "jsonl"), '{"品名":"A|B","数量":"1"}\n{"品名":"1行目\\n2行目","数量":""}\n');
});

test("AsciiDoc cell repetitions cannot expand a table beyond its size limit", () => {
  assert.throws(() => formatOutput('[cols="1"]\n|===\n250001*| x\n|===', "tsv"), /AsciiDoc/);
});

test("AsciiDoc row spans cannot expand a table beyond its size limit", () => {
  assert.throws(() => formatOutput('[cols="1"]\n|===\n.250001+| x\n|===', "tsv"), /AsciiDoc/);
});

test("AsciiDoc rejects zero-length cell spans", () => {
  assert.throws(() => formatOutput('[cols="1"]\n|===\n.0+| x\n|===', "tsv"), /AsciiDoc/);
});

test("collapsible Markdown keeps logs literal even with closing tags and fences", () => {
  const ticks = "`".repeat(3);
  const source = "  日本語ログ  \r\n" + ticks + "\r\n</details>\r\n~~~";
  const fence = ticks + "`";
  const expected = "<details>\n\n<summary>ログ・コード</summary>\n\n" +
    fence + "\n" + source + "\n" + fence + "\n\n</details>";
  assert.ok(FORMATS.some(({ id }) => id === "markdown-collapsible-code"));
  assert.equal(formatOutput(source, "markdown-collapsible-code"), expected);
  assert.throws(() => formatOutput(" \n", "markdown-collapsible-code"), /テキストがありません/);
});

test("header TSV copies only the first row without changing its cells", () => {
  assert.ok(FORMATS.some(({ id }) => id === "header-tsv"));
  assert.equal(formatOutput('\uFEFF,00123,"顧客,部署","注記\n見出し",\r\nignored,22,X,Y,Z', "header-tsv"),
    '\t00123\t顧客,部署\t"注記\n見出し"\t');
  assert.equal(formatOutput('name\t"name"\t"tab\tin cell"\r\nAlice\tBob\tC', "header-tsv"), 'name\tname\t"tab\tin cell"');
  assert.equal(formatOutput("| 顧客 | 金額 |\n| --- | --- |\n| A | 010 |", "header-tsv"), "顧客\t金額");
  assert.throws(() => formatOutput("plain text", "header-tsv"), /表/);
  assert.throws(() => formatOutput("hello, world", "header-tsv"), /2行以上/);
  assert.throws(() => formatOutput("\t\r\nA\tB", "header-tsv"), /先頭行/);
  assert.throws(() => formatOutput("a,b\nc,d,e", "header-tsv"), /表/);
  assert.throws(() => formatOutput('[{"name":"Alice","id":1}]', "header-tsv"), /表/);
});

test("transposed TSV retains the first row as a column, blank cells, and quoted text", () => {
  assert.ok(FORMATS.some(({ id }) => id === "transpose-tsv"));
  const csv = 'id,note,blank\r\n00123,"a""b\nc",\r\n00002,"x\ty",';
  assert.equal(formatOutput(csv, "transpose-tsv"), 'id\t00123\t00002\r\nnote\t"a""b\nc"\t"x\ty"\r\nblank\t\t');
  assert.equal(formatOutput("| 顧客 | 金額 |\n| --- | --- |\n| A | 010 |", "transpose-tsv"), "顧客\tA\r\n金額\t010");
  assert.throws(() => formatOutput("a,b\nc,d,e", "transpose-tsv"), /表/);
  assert.throws(() => formatOutput(Array(125_001).fill("a,b").join("\n"), "transpose-tsv"), /セル数/);
});

test("blank lines around a CSV or TSV table are not rows", () => {
  for (const separator of [",", "\t"]) {
    const table = `a${separator}b\r\n1${separator}`;
    for (const text of [table + "\r\n\r\n", "\n" + table + "\n\n\n"]) {
      assert.equal(formatOutput(text, "tsv"), "a\tb\r\n1\t");
      assert.equal(formatOutput(text, "jsonl"), '{"a":"1","b":""}\n');
    }
  }
  assert.throws(() => formatOutput("a,b\n\n1,2", "tsv"), /列数/);
  // A lone sentence with a comma is still not a table.
  assert.throws(() => formatOutput("a,b\n\n", "header-tsv"), /2行以上/);
});

test("JSON Lines object logs convert to existing table and JSON formats without rounding", () => {
  const text = '\uFEFF{"id":9007199254740993,"message":"a\\nb","nested":{"value":1.200}}\r\n\r\n{"id":2e9,"extra":"00123"}\r\n';
  assert.equal(formatOutput(text, "tsv"), 'id\tmessage\tnested\textra\r\n9007199254740993\t"a\nb"\t"{""value"":1.200}"\t\r\n2e9\t\t\t00123');
  assert.equal(formatOutput(text, "json-one-line"), '[{"id":9007199254740993,"message":"a\\nb","nested":{"value":1.200}},{"id":2e9,"extra":"00123"}]');
  assert.equal(formatOutput(text, "jsonl"), '{"id":9007199254740993,"message":"a\\nb","nested":{"value":1.200}}\n{"id":2e9,"extra":"00123"}\n');
  assert.equal(formatOutput(text, "raw"), text);
});

test("JSON Lines never silently drops a bad or non-object record", () => {
  for (const output of ["tsv", "csv", "markdown-table", "json", "json-one-line", "jsonl"]) {
    assert.throws(() => formatOutput('{"id":1}\n{"id":2}\nnot json', output), /3 行目/);
    assert.throws(() => formatOutput('{"id":1}\n[2,3]', output), /2 行目/);
    assert.throws(() => formatOutput('{broken}\n{"id":2}', output), /1 行目/);
  }
  assert.equal(formatOutput('a,b\n1,2', "tsv"), 'a\tb\r\n1\t2');
  assert.equal(formatOutput('{"id":1}', "tsv"), 'id\r\n1');
  assert.throws(() => require("../src/formats").readTable('{"id":1}\n{"id":2}'), /列数/);
});


test("unique TSV deduplicates whole data rows in first-seen order while retaining the header", () => {
  assert.ok(FORMATS.some(({ id }) => id === "unique-tsv"));
  const input = 'id,note,blank\r\n00123,"a""b\nc",\r\n2,"x\ty",\r\n00123,"a""b\nc",\r\n123,"a""b\nc",\r\n2,"x\ty",\r\nid,note,blank';
  assert.equal(formatOutput(input, "unique-tsv"), 'id\tnote\tblank\r\n00123\t"a""b\nc"\t\r\n2\t"x\ty"\t\r\n123\t"a""b\nc"\t\r\nid\tnote\tblank');
  assert.equal(formatOutput('x\ty\n"a\tb"\tc\na\t"b\tc"\n"a\tb"\tc', "unique-tsv"), 'x\ty\r\n"a\tb"\tc\r\na\t"b\tc"');
  assert.equal(formatOutput("| A | B |\n| --- | --- |\n| a | 01 |\n| a | 01 |\n| A | 01 |", "unique-tsv"), "A\tB\r\na\t01\r\nA\t01");
  assert.equal(formatOutput("a\tb\n\t\n\t", "unique-tsv"), "a\tb\r\n\t");
  assert.equal(formatOutput("a\tb", "unique-tsv"), "a\tb");
  assert.throws(() => formatOutput("a,b", "unique-tsv"), /表/);
  assert.throws(() => formatOutput("a,b\nc,d,e", "unique-tsv"), /表/);
  assert.throws(() => formatOutput('a,b\n"unfinished,c', "unique-tsv"), /表/);
  assert.throws(() => formatOutput(Array(125_001).fill("a,b").join("\n"), "unique-tsv"), /セル数/);
});

test("JSON string conversion preserves the whole copied text", () => {
  const source = '  日本語 "引用"\r\nC:\\work\t😀\n\u2028\u2029 ';
  const output = formatOutput(source, "json-string");
  assert.equal(output, '"  日本語 \\"引用\\"\\r\\nC:\\\\work\\t😀\\n\\u2028\\u2029 "');
  assert.equal(JSON.parse(output), source);
  for (const copy of ["00123", "false", '{"id":1}', '"already quoted"', "", "\uFEFFtext", "x\uD800"]) {
    assert.equal(JSON.parse(formatOutput(copy, "json-string")), copy);
    assert.equal(formatOutput(copy, "raw"), copy);
  }
  assert.throws(() => formatOutput("binary\0", "json-string"), /テキスト/);
  assert.throws(() => formatOutput("a".repeat(4 * 1024 * 1024 + 1), "json-string"), /大きすぎ/);
});


test("extract one complete Markdown code block without changing code bytes", () => {
  assert.ok(FORMATS.some(({ id }) => id === "extract-code"));
  const code = "  const x = 1;  \r\n\tconsole.log(x);\n\n  // 日本語";
  const source = "説明\r\n```js\r\n" + code + "\r\n```\n次の手順";
  assert.equal(formatOutput(source, "extract-code"), code);
  assert.equal(formatOutput("~~~sh\n  echo \"x\"\n\n~~~~", "extract-code"), '  echo "x"\n');
  assert.equal(formatOutput("````md\n```js\na\n```\n````", "extract-code"), "```js\na\n```");
  assert.equal(formatOutput("before\r```\rdata\r```\rafter", "extract-code"), "data");
  assert.equal(formatOutput(source, "raw"), source);
});

test("extract code rejects absent, multiple, empty, and incomplete fences", () => {
  for (const text of ["`inline`", "```js\nabc", "```\n\n```", "```\na\n~~~",
    "```\na\n```\n~~~\nb\n~~~", "```\na\n```\n```\nb", "```qq`\na\n```",
    "````\na\n```", "```\na\n```not-a-close"]) {
    assert.throws(() => formatOutput(text, "extract-code"), /コードブロック/, text);
  }
});
