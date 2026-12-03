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

test("line-oriented generators provide clean values directly in structured formats", () => {
  const uuid = "04bd1679-d483-4d59-9fc4-9f226abc8c2c";
  assert.equal(formatOutput(uuid + "\n", "raw", "uuid"), uuid);
  assert.equal(formatOutput(uuid + "\n", "json-one-line", "uuid"), JSON.stringify([uuid]));
  assert.equal(formatOutput(uuid + "\n", "tsv", "uuid"), "値\r\n" + uuid);
  assert.equal(formatOutput("Asia/Tokyo\n", "raw", "ts"), "Asia/Tokyo\n");
  assert.equal(new Set(FORMATS.map(({ id }) => id)).size, FORMATS.length);
});
