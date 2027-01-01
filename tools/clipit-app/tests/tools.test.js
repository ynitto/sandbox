"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const { loadDevkit } = require("../src/devkitClient");
const { listTools, runTool, formatTable, splitArguments } = require("../src/tools");

const devkit = loadDevkit({ env: {}, appDir: path.join(__dirname, "..") });
const run = (input) => runTool(devkit, input);

test("every tool is listed once, runs without arguments typed by hand, and serve is left out", () => {
  const tools = listTools(devkit);
  assert.equal(new Set(tools.map(({ id }) => id)).size, tools.length);
  assert.equal(new Set(tools.map(({ label }) => label)).size, tools.length);
  assert.ok(tools.some(({ id }) => id === "command-cert"));
  assert.ok(!tools.some(({ id }) => id === "command-serve"));
  // Network, file and Git commands must wait for Enter.
  assert.ok(tools.filter(({ kind }) => kind === "command").every(({ live }) => live === false));
  assert.doesNotThrow(() => structuredClone(tools));
});

test("tools that need no devkit still work without it", async () => {
  const tools = listTools(undefined);
  assert.ok(tools.some(({ id }) => id === "sequence"));
  assert.ok(!tools.some(({ id }) => id === "uuid"));
  assert.deepEqual((await runTool(undefined, { id: "sequence", values: { count: "3", start: "5" } })).cells, ["5", "6", "7"]);
});

test("converters accept the values people copy", async () => {
  const cases = [
    ["to-epoch", "2023-11-14T22:13:20Z", "1700000000"],
    ["to-epoch-ms", "2023-11-14T22:13:20Z", "1700000000000"],
    ["to-utc", "1700000000", "2023-11-14T22:13:20+00:00"],
    ["base64", "hello", "aGVsbG8="],
    ["base64-decode", "aGVsbG8=", "hello"],
    ["url-encode", "-a b", "-a%20b"],
    ["url-decode", "a%20b", "a b"],
    ["hex", "hé", "68c3a9"],
    ["hex-decode", "68c3a9", "hé"],
    ["md5", "a", "0cc175b9c0f1b6a831c399e269772661"],
    ["case-camel", "hello_world", "helloWorld"],
    ["color-rgb", "#3b82f6", "rgb(59, 130, 246)"],
    ["color-hex", "rgb(59, 130, 246)", "#3b82f6"],
  ];
  for (const [id, text, expected] of cases) assert.deepEqual((await run({ id, text })).cells, [expected], id);
  // Excel dates are not zero-padded. Both spellings mean the same local time.
  const [short] = (await run({ id: "to-epoch", text: "2026/1/5 9:00" })).cells;
  assert.deepEqual((await run({ id: "to-epoch", text: "2026-01-05 09:00" })).cells, [short]);
  assert.match((await run({ id: "to-date", text: "1700000000" })).cells[0], /^2023-11-1[45] \d\d:\d\d:20$/);
  assert.match((await run({ id: "cron", text: "0 9 * * 1-5", values: { times: "1" } })).cells[0], /09:00/);
});

test("rows stay aligned when some cannot be converted", async () => {
  const result = await run({ id: "to-epoch", text: "1970-01-01T00:00:01Z\n\nabc\n1970-01-01T00:00:02Z\n" });
  assert.deepEqual(result.cells, ["1", "", "", "2"]);
  assert.equal(result.failed, 1);
  assert.deepEqual(result.base, [{ label: "入力", cells: ["1970-01-01T00:00:01Z", "", "abc", "1970-01-01T00:00:02Z"] }]);
  await assert.rejects(run({ id: "to-epoch", text: "abc" }), /使えない入力/);
  await assert.rejects(run({ id: "base64-decode", text: "//79" }), /使えない入力/);
  await assert.rejects(run({ id: "url-decode", text: "%zz" }), /使えない入力/);
  assert.deepEqual(await run({ id: "base64", text: " \n" }), { empty: true });
});

test("several lines can be handled as one value", async () => {
  assert.deepEqual((await run({ id: "base64", text: "a\nb" })).cells, ["YQ==", "Yg=="]);
  assert.deepEqual((await run({ id: "base64", text: "a\nb", byLine: false })).cells, ["YQpi"]);
});

test("a copied table supplies the column to convert; commas do not make a table", async () => {
  const text = "id\tname\r\n001\tfoo_bar\r\n002\tbaz_qux\r\n";
  const result = await run({ id: "case-camel", text, source: 1 });
  assert.deepEqual(result.cells, ["fooBar", "bazQux"]);
  assert.deepEqual(result.base[0], { label: "id", cells: ["001", "002"] });
  assert.deepEqual((await run({ id: "color-hex", text: "rgb(1,2,3)\nrgb(4,5,6)" })).cells, ["#010203", "#040506"]);
});

test("generators follow the number of rows in the table", async () => {
  const table = [{ label: "名前", cells: ["a", "b", "c"] }];
  for (const id of ["uuid", "ulid", "password", "sequence", "now"]) {
    const values = { count: "1", length: "12", start: "1" };
    const result = await run({ id, table, values });
    assert.equal(result.cells.length, 3, id);
    assert.deepEqual(result.base, table);
  }
  assert.equal((await run({ id: "uuid", values: { count: "4" } })).cells.length, 4);
  await assert.rejects(run({ id: "uuid", values: { count: "0" } }), /件数は1〜1000/);
  await assert.rejects(run({ id: "uuid", values: { count: "" } }), /件数/);
});

test("input can be kept as the first column of a new table", async () => {
  assert.deepEqual(await run({ id: "input", text: "a\nb" }), { base: [], cells: ["a", "b"], label: "入力", failed: 0 });
});

test("regular expressions extract, replace and explain a broken pattern", async () => {
  const text = "ID: 12\nnone\n-7";
  assert.deepEqual((await run({ id: "regex-find", text, values: { pattern: "[0-9]+" } })).cells, ["12", "", "7"]);
  assert.deepEqual((await run({ id: "regex-find", text: "a=1", values: { pattern: "a=(\\d)" } })).cells, ["1"]);
  assert.deepEqual((await run({ id: "regex-find", text: "x-1", values: { pattern: "-1" } })).cells, ["-1"]);
  assert.deepEqual((await run({ id: "regex-replace", text: "a1", values: { pattern: "\\d", replacement: "-" } })).cells, ["a-"]);
  await assert.rejects(run({ id: "regex-find", text, values: { pattern: "(" } }), /正規表現/);
  await assert.rejects(run({ id: "regex-find", text, values: { pattern: "" } }), /パターンを入力/);
});

test("whole-text tools and devkit commands return text", async () => {
  assert.deepEqual(await run({ id: "lines-unique", text: "b\na\nb" }), { text: "b\na" });
  assert.deepEqual(JSON.parse((await run({ id: "yaml-json", text: "a: 1" })).text), { a: 1 });
  assert.match((await run({ id: "url-parts", text: " https://example.com/?q=1\n" })).text, /host: example\.com/);
  assert.match((await run({ id: "subnet", text: "10.0.0.1/24" })).text, /10\.0\.0\.255/);
  assert.match((await run({ id: "qr", text: "hi\n" })).text, /^<svg/);
  assert.equal((await run({ id: "format-csv", text: '[{"a":1}]' })).text, "a\r\n1");
  assert.equal((await run({ id: "command-semver", values: { argv: "check 1.2.3" } })).code, undefined);
  const failed = await run({ id: "command-cert", values: { argv: "" } });
  assert.equal(failed.code, 2);
  assert.match(failed.text, /usage: devkit cert/);
});

test("Markdown TOC is available without typing a command and preserves the document", async () => {
  const tool = listTools(devkit).find(({ id }) => id === "markdown-toc");
  assert.equal(tool.kind, "whole");
  assert.deepEqual(tool.fields, []);
  assert.equal(tool.live, true);
  const text = "# 設計\r\n\r\n## 手順\r\n本文\r\n\r\n```md\r\n## コード例\r\n```\r\n\r\n## 手順\r\n### 補足\r\n";
  const expected = "# 設計\r\n\r\n<!-- toc -->\r\n- [手順](#手順)\r\n- [手順](#手順-1)\r\n  - [補足](#補足)\r\n<!-- /toc -->\r\n" + text.slice("# 設計\r\n".length);
  const result = await run({ id: tool.id, text });
  assert.equal(result.text, expected);
  assert.equal((await run({ id: tool.id, text: result.text })).text, expected);
  const updated = (await run({ id: tool.id, text: result.text.replace("### 補足", "### 確認") })).text;
  assert.ok(updated.includes("  - [確認](#確認)"));
  assert.ok(!updated.includes("[補足](#補足)"));
  assert.equal(updated.match(/<!-- toc -->/g).length, 1);
  await assert.rejects(run({ id: tool.id, text: "普通の文章" }), /使えない入力/);
  await assert.rejects(run({ id: tool.id, text: "# title\n<!-- toc -->\n## heading" }), /使えない入力/);
  assert.equal((await run({ id: tool.id, text: "# title\n## section" })).text.endsWith("## section"), true);
});

test("Markdown TOC links a linked heading by its visible text", async () => {
  const text = "# 設計\n\n## [手順](https://example.com/guide) の確認\n";
  const result = await run({ id: "markdown-toc", text });
  assert.ok(result.text.includes("- [手順 の確認](#手順-の確認)\n"), result.text);
});

test("a finished table is copied in every format without losing columns", () => {
  const table = [{ label: "id", cells: ["001", "002"] }, { label: "id", cells: ["a\tb", "c"] }];
  assert.equal(formatTable(table, "raw"), 'id\tid\r\n001\t"a\tb"\r\n002\tc');
  assert.equal(formatTable(table, "csv"), "id,id\r\n001,a\tb\r\n002,c");
  assert.deepEqual(JSON.parse(formatTable(table, "json")), [{ id: "001", "id 2": "a\tb" }, { id: "002", "id 2": "c" }]);
  assert.match(formatTable(table, "markdown-table"), /^\| id \| id \|\n/);
  assert.equal(formatTable(table, "markdown-collapsible-code"),
    '<details>\n\n<summary>ログ・コード</summary>\n\n```\nid\tid\r\n001\t"a\tb"\r\n002\tc\n```\n\n</details>');
  const list = [{ label: "UUID", cells: ["x", "y"] }];
  assert.equal(formatTable(list, "raw"), "x\ny");
  assert.deepEqual(JSON.parse(formatTable(list, "json")), ["x", "y"]);
  assert.equal(formatTable(list, "jsonl"), '"x"\n"y"\n');
  assert.throws(() => formatTable([{ label: "a", cells: ["1"] }, { label: "b", cells: [] }], "raw"), /表の形式/);
});

test("arguments keep quoted text together", () => {
  assert.deepEqual(splitArguments(`--a "b c" 'd e' f\\ g ""`), ["--a", "b c", "d e", "f g", ""]);
  assert.throws(() => splitArguments('"a'), /クォート/);
});
