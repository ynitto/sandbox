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

test("CSV with quoted commas, quotes and newlines converts to TSV", () => {
  const source = 'name,note\r\n"山田, A","a""b\nc"\r\n';
  assert.equal(formatOutput(source, "tsv"), 'name\tnote\r\n山田, A\t"a""b\nc"');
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
