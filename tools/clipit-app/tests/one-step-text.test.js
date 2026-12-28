"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { parseGenerateCommand, generateCommandValue, cleanLink, extractOneStep } = require("../src/one-step-text");

test("a built-in generate command is recognised in any case, with a full-width semicolon and spaces", () => {
  for (const [input, expected] of [
    [";today", "today"], [" ；TODAY ", "today"], [";Now", "now"], [";uuid", "uuid"], ["；pw", "pw"], ["　;PW　", "pw"],
  ]) assert.equal(parseGenerateCommand(input), expected, input);
  for (const input of [";pw 20", ";today x", ";date", "today", ";", ";;pw", "pw;", "", " ", undefined, null]) {
    assert.equal(parseGenerateCommand(input), null, String(input));
  }
});

test("dates and times are local and zero-padded", () => {
  const now = new Date(2026, 0, 5, 7, 3, 9);
  assert.equal(generateCommandValue("today", { now }), "2026-01-05");
  assert.equal(generateCommandValue("now", { now }), "2026-01-05 07:03");
  assert.equal(generateCommandValue("now", { now: new Date(2026, 11, 31, 23, 59) }), "2026-12-31 23:59");
  assert.match(generateCommandValue("today"), /^\d{4}-\d{2}-\d{2}$/);
});

test("a uuid comes from the injected or built-in generator", () => {
  assert.equal(generateCommandValue("uuid", { randomUUID: () => "fixed" }), "fixed");
  assert.match(generateCommandValue("uuid"), /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
});

test("a password has 16 characters with every kind at least once", () => {
  const symbols = "!@#$%^&*()-_=+[]{}:,.?";
  for (let round = 0; round < 200; round++) {
    const value = generateCommandValue("pw");
    assert.equal(value.length, 16);
    assert.match(value, /[a-z]/);
    assert.match(value, /[A-Z]/);
    assert.match(value, /[0-9]/);
    assert.ok([...value].some((char) => symbols.includes(char)), value);
    assert.ok([...value].every((char) => /[A-Za-z0-9]/.test(char) || symbols.includes(char)), value);
  }
  // Always the first choice: one of each kind, then "a"s, shuffled by swapping every place with the first.
  assert.equal(generateCommandValue("pw", { randomInt: () => 0 }), "A0!aaaaaaaaaaaaa");
  assert.throws(() => generateCommandValue("date"), /生成できない/);
});

test("tracking parameters are removed and the rest of the address is kept as written", () => {
  for (const [input, expected] of [
    ["https://example.com/a?utm_source=x&utm_medium=y", "https://example.com/a"],
    ["  https://example.com/a?b=1&UTM_Campaign=z&c=%E3%81%82+d#frag  ", "https://example.com/a?b=1&c=%E3%81%82+d#frag"],
    ["https://example.com/?fbclid=1&gclid=2&dclid=3&msclkid=4&mc_cid=5&mc_eid=6&igshid=7&yclid=8&_hsenc=9&_hsmi=10&vero_id=11&wickedid=12&keep",
      "https://example.com/?keep"],
    ["http://例え.jp/パス?q=日本語&fbclid=abc#見出し", "http://例え.jp/パス?q=日本語#見出し"],
    ["https://example.com/a?z=1&a=2&utm_x=3&m", "https://example.com/a?z=1&a=2&m"],
    ["https://example.com/?gclid=1#top", "https://example.com/#top"],
  ]) assert.equal(cleanLink(input), expected, input);
  for (const input of [
    "https://example.com/a?b=1", "https://example.com/a", "https://example.com/#utm_source=x", "ftp://example.com/?utm_source=x",
    "見て https://example.com/?utm_source=x", "https://a.com/?utm_source=x\nhttps://b.com/?utm_source=y", "utm_source=x",
    "https://example.com/?myutm_source=1", "",
  ]) assert.equal(cleanLink(input), null, input);
});

const LOG = [
  "2024-05-01 10:00:00 INFO  Server started",
  "2024-05-01 10:00:01 DEBUG Loading config",
  "2024-05-01 10:00:02 ERROR Failed to connect: timeout",
  "2024-05-01 10:00:03 INFO  Retrying",
  "2024-05-01 10:00:04 WARN  Slow response",
];

test("only the error and warning lines of a log are kept, as they were and in order", () => {
  assert.deepEqual(extractOneStep(LOG.join("\n")), { kind: "errors", label: "エラー行だけ貼る", text: [LOG[2], LOG[4]].join("\n") });
  assert.equal(extractOneStep(LOG.join("\r\n")).text, [LOG[2], LOG[4]].join("\r\n"));
});

test("a level counts where a log puts it", () => {
  const counted = [
    '{"level":"警告","msg":"容量不足"}', "severity=エラー 接続失敗",
    "[error] disk full", "(Warn) low memory", "<FATAL> crash", "【警告】容量不足", "[エラー] 失敗しました",
    "Error: Cannot find module 'x'", "src/a.c:3:5: warning: unused variable", "エラー：ファイルがありません", "警告: 古い設定です",
    "12:00:01.234 [main] ERROR c.e.App - failed", "npm WARN deprecated foo@1", "time=10:00 level=error msg=x", "{\"level\":\"warn\",\"msg\":\"x\"}",
    "2024-05-01T10:00:00Z app error failed", "[2024-05-01 10:00:00] fatal: out of memory", "10:00:00 エラー 接続できません",
  ];
  const ignored = [
    "level=エラーなし", "severity=警告文", "Error handling is important.", "We fixed an error in the docs.", "エラーが出たので再起動しました", "警告されたけど無視した",
    "the errorCode field", "ERROR_CODE is 3", "warnings are shown later", "terror: 恐怖", "INFO done",
  ];
  for (const line of counted) {
    assert.equal(extractOneStep(["INFO a", line, "INFO b"].join("\n"))?.text, line, line);
  }
  for (const line of ignored) {
    assert.equal(extractOneStep(["INFO a", line, "INFO b"].join("\n")), null, line);
  }
});

test("error lines are not offered for short texts, all-error texts or prose", () => {
  assert.equal(extractOneStep("INFO ok\nERROR bad"), null);
  assert.equal(extractOneStep("\n\nINFO ok\n\n\nERROR bad\n\n"), null);
  assert.equal(extractOneStep("ERROR a\nERROR b\nWARN c"), null);
  assert.equal(extractOneStep([
    "昨日のリリースでエラーが出ました。",
    "原因は error handling の書き漏れでした。",
    "警告は出ていなかったので気づくのが遅れました。",
  ].join("\n")), null);
});

test("the links of a longer text are listed one per line, in order and once each", () => {
  const text = [
    "参考資料です。詳しくは https://example.com/a。",
    "公式（https://example.org/docs）と、https://en.wikipedia.org/wiki/Foo_(bar) を見てください。",
    "[リンク](https://example.net/x) もあります。再掲: https://example.com/a、以上。",
  ].join("\n");
  assert.deepEqual(extractOneStep(text), {
    kind: "links", label: "リンクだけ貼る",
    text: ["https://example.com/a", "https://example.org/docs", "https://en.wikipedia.org/wiki/Foo_(bar)", "https://example.net/x"].join("\n"),
  });
  assert.equal(extractOneStep("See https://a.com/x, and https://b.com/y.").text, "https://a.com/x\nhttps://b.com/y");
  assert.equal(extractOneStep("「https://a.com/」と「https://b.com/?q=1」").text, "https://a.com/\nhttps://b.com/?q=1");
});

test("links are not offered for one link or a text that is only links", () => {
  assert.equal(extractOneStep("詳しくは https://example.com/a を見てください。"), null);
  assert.equal(extractOneStep("https://a.com/ と https://a.com/ は同じ"), null);
  assert.equal(extractOneStep("https://a.com/\nhttps://b.com/"), null);
  assert.equal(extractOneStep("- https://a.com/\n- https://b.com/\n"), null);
  assert.equal(extractOneStep("https://a.com/ https://b.com/"), null);
  assert.equal(extractOneStep(""), null);
  assert.equal(extractOneStep("ただの文章です。"), null);
});

test("error lines win over links", () => {
  const text = ["INFO see https://a.com/", "ERROR failed https://b.com/", "INFO done"].join("\n");
  assert.equal(extractOneStep(text).kind, "errors");
});

test("long or odd lines are checked quickly", () => {
  const started = Date.now();
  for (const line of ["11:11:11:".repeat(5_000), "a:".repeat(20_000), "[".repeat(20_000), "2024-01-01 ".repeat(5_000) + "x",
    "(".repeat(20_000), "https://a.com/" + ")".repeat(20_000), "12:00:00 ".repeat(5_000) + "y"]) {
    extractOneStep(["INFO a", line, "INFO b", line].join("\n"));
    cleanLink(line);
  }
  assert.ok(Date.now() - started < 2_000, String(Date.now() - started));
});

test("the panel loads the same file as a script that leaves only its three functions behind", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const vm = require("node:vm");
  const html = fs.readFileSync(path.join(__dirname, "../src/renderer/index.html"), "utf8");
  const scripts = [...html.matchAll(/<script defer src="([^"]+)"/g)].map(([, src]) => src);
  assert.ok(scripts.includes("../one-step-text.js"));
  assert.ok(scripts.indexOf("../one-step-text.js") < scripts.indexOf("renderer.js"));
  const context = vm.createContext({ URL });
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../src/one-step-text.js"), "utf8"), context);
  assert.deepEqual(Object.keys(context).sort(), ["URL", "cleanLink", "extractOneStep", "parseGenerateCommand"]);
  assert.equal(context.parseGenerateCommand(";pw"), "pw");
  assert.equal(context.cleanLink("https://a.org/?utm_source=x&id=1#h"), "https://a.org/?id=1#h");
});

test("tracking cleanup never changes authenticated or signed URLs", () => {
  for (const input of [
    "https://example.com/a?utm_source=x&X-Amz-Signature=abc",
    "https://example.com/a?utm_source=x&%73ig=abc",
    "https://example.com/a?utm_source=x&access_token=abc",
    "https://user:pass@example.com/a?utm_source=x",
  ]) assert.equal(cleanLink(input), null, input);
});
