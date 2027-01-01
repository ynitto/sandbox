"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { runCli } = require("./helpers");

test("json formats stdin and extracts values by array index", () => {
  const formatted = runCli(["json", "--indent", "4"], { input: '{"id":1}' });
  assert.equal(formatted.status, 0, formatted.stderr);
  assert.equal(formatted.stdout, '{\n    "id": 1\n}\n');
  const extracted = runCli(["json", "--path", "items.0.name", '{"items":[{"name":"sample"}]}']);
  assert.equal(extracted.status, 0, extracted.stderr);
  assert.equal(extracted.stdout, "sample\n");
});

test("json distinguishes missing paths from invalid JSON", () => {
  const missing = runCli(["json", "--path", "missing", "{}"]);
  assert.equal(missing.status, 1);
  assert.match(missing.stderr, /見つかりません/);
  const invalid = runCli(["json", "--check", "{"]);
  assert.equal(invalid.status, 2);
  assert.match(invalid.stderr, /不正な JSON/);
});


test("json --jsonl reads log records, including CRLF, BOM and blank lines", () => {
  const input = '\ufeff{"status":"ok","meta":{"id":"001"}}\r\n\r\n{"status":"held","meta":{"id":"002"}}\r\n';
  const formatted = runCli(["json", "--jsonl", "--minify"], { input });
  assert.equal(formatted.status, 0, formatted.stderr);
  assert.deepEqual(JSON.parse(formatted.stdout), [{status:"ok", meta:{id:"001"}}, {status:"held", meta:{id:"002"}}]);
  const extracted = runCli(["json", "--jsonl", "--path", "meta.id", "--minify"], { input });
  assert.equal(extracted.status, 0, extracted.stderr);
  assert.equal(extracted.stdout, '["001","002"]\n');
  assert.equal(runCli(["json", "--jsonl", "--check"], { input }).stdout, "valid\n");
});

test("json --jsonl reports physical line numbers without partial output", () => {
  const malformed = runCli(["json", "--jsonl", "--check"], { input: '{"a":1}\n\n{synthetic-secret-marker}\n' });
  assert.equal(malformed.status, 2);
  assert.match(malformed.stderr, /3 行目/);
  assert.equal(malformed.stdout, "");
  assert.doesNotMatch(malformed.stderr, /synthetic-secret-marker/);
  const missing = runCli(["json", "--jsonl", "--path", "a"], { input: '{"a":1}\n\n{}\n' });
  assert.equal(missing.status, 1);
  assert.match(missing.stderr, /3 行目/);
  assert.equal(missing.stdout, "");
});

test("json --jsonl accepts every JSON value and an empty input", () => {
  const mixed = runCli(["json", "--jsonl", "--minify"], { input: 'null\n0\n"a"\nfalse\n[1]\n' });
  assert.equal(mixed.status, 0, mixed.stderr);
  assert.equal(mixed.stdout, '[null,0,"a",false,[1]]\n');
  assert.equal(runCli(["json", "--jsonl", "--minify"], { input: "\n" }).stdout, "[]\n");
});


test("json --jsonl reads a local file without changing it", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "devkit-jsonl-"));
  try {
    const file = path.join(dir, "events.jsonl");
    const input = '{"status":"ok"}\n{"status":"held"}\n';
    fs.writeFileSync(file, input, "utf8");
    const result = runCli(["json", "--jsonl", "--path", "status", "--file", file, "--minify"]);
    assert.equal(result.status, 0, result.stderr);
    assert.equal(result.stdout, '["ok","held"]\n');
    assert.equal(fs.readFileSync(file, "utf8"), input);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
