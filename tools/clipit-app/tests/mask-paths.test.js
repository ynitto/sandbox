"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { maskSecrets, hasSecret } = require("../src/mask");
const { convertPaths, convertWindowsSlashPaths } = require("../src/paths");

// Joined here so that no scanner mistakes a sample for a real key.
const key = (prefix, size) => prefix + "aB3".repeat(size).slice(0, size);

test("known kinds of secrets are hidden and equal values share a name", () => {
  for (const [source, expected] of [
    ["a.b+c@example.co.jp と x@y.com、a.b+c@example.co.jp", "[メール1] と [メール2]、[メール1]"],
    ["電話 03-1234-5678 / 090-1234-5678 / 09012345678 / +81-90-1234-5678 / (03) 1234-5678", "電話 [電話1] / [電話2] / [電話3] / [電話4] / [電話5]"],
    ["4111 1111 1111 1111", "[カード1]"],
    [`${key("sk-", 30)} ${key("ghp_", 36)}`, "[キー1] [キー2]"],
    ["DB_PASSWORD=hunter22 \"api_key\": \"abcdef12\" パスワード：ひみつです1", "DB_PASSWORD=[キー1] \"api_key\": \"[キー2]\" パスワード：[キー3]"],
    [`Authorization: Bearer ${key("", 24)}`, "Authorization: Bearer [キー1]"],
    ["postgres://app:s3cret@db.example.com/x", "postgres://app:[キー1]@db.example.com/x"],
    ["-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----\n後", "[キー1]\n後"],
  ]) assert.equal(maskSecrets(source), expected, source);
});

test("a quoted secret is hidden up to its closing quote", () => {
  for (const [source, expected] of [
    ['"password": "abcd,efgh ij;kl"', '"password": "[キー1]"'],
    ["password='abcd efgh', user='x'", "password='[キー1]', user='x'"],
    [String.raw`{"secret":"ab\"cd efgh","n":1}`, '{"secret":"[キー1]","n":1}'],
    ['password="abcd efgh', 'password="[キー1] efgh'],
    ['password="" note="abcdef"', 'password="" note="abcdef"'],
    ['password="[a1] bcde"', 'password="[キー1]"'],
    [`"token": "${key("ghp_", 36)}"`, '"token": "[キー1]"'],
  ]) {
    assert.equal(maskSecrets(source), expected, source);
    assert.equal(maskSecrets(expected.replace(" efgh", "")), expected.replace(" efgh", ""), "masking twice changes nothing");
  }
  assert.equal(hasSecret('password: "enter at least 8 letters"'), false);
  assert.equal(hasSecret('password: "hunter22 abc"'), true);
});

test("Basic credentials are hidden, but words after Basic are not", () => {
  const header = "Authorization: Basic " + Buffer.from("user:pass").toString("base64");
  assert.equal(maskSecrets(`curl -H "${header}"`), 'curl -H "Authorization: Basic [キー1]"');
  assert.equal(hasSecret(header), true);
  assert.equal(maskSecrets("Authorization: Basic authentication"), "Authorization: Basic authentication");
});

test("ordinary numbers, dates and code are not hidden", () => {
  for (const text of ["2026-12-14 10:20:30", "注文 1234567890123456", "v1.2.3", "03-12-2026", "0.12345", "token を渡す", "@types/node",
    "550e8400-e29b-41d4-a716-446655440000", "password: "]) assert.equal(maskSecrets(text), text);
});

test("only text that likely holds a key, password or card number is marked", () => {
  for (const text of [key("sk-", 30), "DB_PASSWORD=hunter22", "4111 1111 1111 1111", "postgres://app:s3cret@db/x"]) assert.equal(hasSecret(text), true, text);
  for (const text of ["", "a@example.com", "03-1234-5678", "password: string", "token = getToken2()", "password=[キー1]", "secret=${KEY1}"]) {
    assert.equal(hasSecret(text), false, text);
  }
});

test("camelCase credential names are hidden like snake_case ones", () => {
  for (const [source, expected] of [
    ['{"accessToken":"abcd1234","n":1}', '{"accessToken":"[キー1]","n":1}'],
    ["clientSecret: abcd1234", "clientSecret: [キー1]"],
    ["dbPassWord=abcd1234", "dbPassWord=[キー1]"],
    ["serviceApi-Key=abcd1234", "serviceApi-Key=[キー1]"],
    ["dbPassword=abcd1234", "dbPassword=[キー1]"],
    ["awsSecretAccessKey=abcd1234", "awsSecretAccessKey=[キー1]"],
    ["myApiKey=abcd1234 oauth2Token=efgh5678", "myApiKey=[キー1] oauth2Token=[キー2]"],
    ["AWSSecretKey=abcd1234", "AWSSecretKey=[キー1]"],
    ["PassWord=abcd1234", "PassWord=[キー1]"],
  ]) {
    assert.equal(maskSecrets(source), expected, source);
    assert.equal(hasSecret(source), true, source);
  }
  for (const text of ["maxTokens: 4096", "mytoken=abcd1234", "MYTOKEN=abcd1234", "accessToken = getToken2()"]) {
    assert.equal(hasSecret(text), false, text);
  }
  assert.equal(maskSecrets("maxTokens: 4096"), "maxTokens: 4096");
});

test("long input is masked quickly", () => {
  const started = Date.now();
  for (const text of ["a".repeat(300_000), "0".repeat(300_000), "a.".repeat(100_000), "1-".repeat(100_000), "a:".repeat(100_000),
    "-----BEGIN PRIVATE KEY-----".repeat(3_000), "a://b:".repeat(50_000)]) { maskSecrets(text); hasSecret(text); }
  assert.ok(Date.now() - started < 5_000, String(Date.now() - started));
});

test("paths are converted in both directions, and other text is left alone", () => {
  for (const [source, target, expected] of [
    ["C:\\work\\a b.txt", "WSL", "/mnt/c/work/a b.txt"],
    ['"C:\\a\\b"\r\n"D:\\c"', "WSL", '"/mnt/c/a/b"\n"/mnt/d/c"'],
    ["\\\\wsl.localhost\\Ubuntu\\home\\me", "WSL", "/home/me"],
    ["\\\\wsl$\\Ubuntu\\tmp", "WSL", "/tmp"],
    ["/mnt/c/work/a.txt", "Windows", "C:\\work\\a.txt"],
    ["/mnt/d", "Windows", "D:\\"],
  ]) assert.deepEqual(convertPaths(source), { target, text: expected });
  for (const text of ["", "/home/me", "C:\\a\nただの文", "https://a.com/b", "比率 C:/D", "\\\\server\\share"]) assert.equal(convertPaths(text), null);
});

test("text with an embedded line separator is not converted as a single path", () => {
  assert.equal(convertPaths("C:\\a\u2028説明"), null);
});


test("Windows slash paths are explicit alternatives to the existing WSL conversion", () => {
  for (const [input, expected] of [
    ["C:\\work\\sync\\inbox", "C:/work/sync/inbox"],
    ["d:\\", "d:/"],
    ["C:/work\\月次 レポート", "C:/work/月次 レポート"],
    ['"C:\\a b\\report.md"\r\n"/mnt/d/資料"', '"C:/a b/report.md"\n"D:/資料"'],
    ["/mnt/c", "C:/"],
    ["/mnt/d/work/a b.txt", "D:/work/a b.txt"],
    ["C:/already\nD:\\change", "C:/already\nD:/change"],
    ["C:\\foo¥bar", "C:/foo¥bar"],
  ]) assert.equal(convertWindowsSlashPaths(input), expected, input);
  assert.deepEqual(convertPaths("C:\\work\\sync\\inbox"), {target: "WSL", text: "/mnt/c/work/sync/inbox"});
});

test("Windows slash copy leaves unclear input alone and is not offered when unchanged", () => {
  for (const input of [null, undefined, "", "C:/already", "C:relative", "C:¥work", "/home/me",
    "\\\\server\\share", "\\\\?\\C:\\x", "https://a.example/x", "/mnt/c/a\\b",
    "C:\\a\u2028説明", "C:\\a\tb", "C:\\a\n説明", "C:\\a\n\nD:\\b", "C:\\a\"b",
    "/mnt/c/a?b", "c:\\x".repeat(20001)]) assert.equal(convertWindowsSlashPaths(input), null, String(input).slice(0, 60));
});

test("Windows slash copy is contextual, uses copyResult and does not auto-paste", () => {
  const fs = require("node:fs");
  const html = fs.readFileSync(require.resolve("../src/renderer/index.html"), "utf8");
  const renderer = fs.readFileSync(require.resolve("../src/renderer/renderer.js"), "utf8");
  assert.match(html, /id="copy-slash-path"[^>]*hidden/);
  assert.match(renderer, /byId\("copy-slash-path"\)\.hidden = several \|\| !convertWindowsSlashPaths\(pathInput\)/);
  const handler = renderer.split('byId("copy-slash-path").onclick =')[1].split('byId("paste-path").onclick')[0];
  assert.match(handler, /await copyResult\(text\)/);
  assert.doesNotMatch(handler, /editOrPaste|pasteSelected|api\.paste/);
});
