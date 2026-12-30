"use strict";

const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { EventEmitter } = require("node:events");
const { PassThrough } = require("node:stream");
const { spawn, spawnSync } = require("node:child_process");
const {
  compareVersions, normalizeSource, installerEntry, newestInstaller, readSource, copyInstaller,
  installScript, installArgs, installCommand, installEnvironment, installability, Updater,
} = require("../src/update");
const { parseArgs, publish } = require("../scripts/publish-update");

function tempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "clipit-update-test-"));
}

const sha = (text) => crypto.createHash("sha256").update(text).digest("hex");

test("versions compare by number, and a release is newer than its pre-release", () => {
  assert.equal(compareVersions("0.22.0", "0.21.5"), 1);
  assert.equal(compareVersions("0.21.10", "0.21.9"), 1);
  assert.equal(compareVersions("v1.0.0", "1.0"), 0);
  assert.equal(compareVersions("1.0.0-beta.1", "1.0.0"), -1);
  assert.equal(compareVersions("1.0.0", "1.0.0-beta.1"), 1);
  assert.equal(compareVersions("0.21.5", "0.22.0"), -1);
});

test("a source path loses its quotes and spaces", () => {
  assert.equal(normalizeSource('  "\\\\server\\share\\clipit"  '), "\\\\server\\share\\clipit");
  assert.equal(normalizeSource(undefined), "");
});

test("a manifest entry must be a bare .exe name with a version", () => {
  assert.deepEqual(installerEntry({ version: "0.22.0", file: "ClipIt Setup 0.22.0.exe", sha256: "AB".repeat(32) }),
    { version: "0.22.0", file: "ClipIt Setup 0.22.0.exe", sha256: "ab".repeat(32) });
  assert.equal(installerEntry({ version: "0.22.0", file: "..\\evil.exe" }), null);
  assert.equal(installerEntry({ version: "0.22.0", file: "sub/ClipIt.exe" }), null);
  assert.equal(installerEntry({ version: "0.22.0", file: "notes.txt" }), null);
  assert.equal(installerEntry({ file: "ClipIt Setup 0.22.0.exe" }), null);
  assert.equal(installerEntry({ version: "0.22.0", file: "a.exe", sha256: "short" }).sha256, "");
});

test("without a manifest, the newest setup exe is picked by its name", () => {
  assert.deepEqual(newestInstaller([
    "ClipIt Setup 0.21.5.exe", "ClipIt Setup 0.22.0.exe", "ClipIt Setup 0.22.0.exe.blockmap",
    "ClipIt 0.23.0.exe", "readme.txt", "ClipIt-Setup-0.21.10.exe",
  ]), { version: "0.22.0", file: "ClipIt Setup 0.22.0.exe", sha256: "" });
  assert.equal(newestInstaller(["ClipIt 0.22.0.exe"]), null);
});

test("readSource prefers manifest.json and reports a broken one", async () => {
  const dir = tempDir();
  fs.writeFileSync(path.join(dir, "ClipIt Setup 0.30.0.exe"), "x");
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ app: { version: "0.22.0", file: "ClipIt Setup 0.22.0.exe" } }));
  assert.equal((await readSource(dir)).version, "0.22.0");
  fs.writeFileSync(path.join(dir, "manifest.json"), "{");
  await assert.rejects(readSource(dir), /壊れています/);
  fs.rmSync(path.join(dir, "manifest.json"));
  assert.equal((await readSource(dir)).version, "0.30.0");
  await assert.rejects(readSource(path.join(dir, "missing")), /更新元を読めません/);
  await assert.rejects(readSource(""), /設定されていません/);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("copyInstaller checks sha256 and leaves nothing behind on a mismatch", async () => {
  const source = tempDir();
  const dest = tempDir();
  fs.writeFileSync(path.join(source, "ClipIt Setup 0.22.0.exe"), "installer");
  const target = path.join(dest, "ClipIt Setup 0.22.0.exe");
  await copyInstaller(source, { file: "ClipIt Setup 0.22.0.exe", sha256: sha("installer") }, target);
  assert.equal(fs.readFileSync(target, "utf8"), "installer");
  fs.rmSync(target);
  await assert.rejects(copyInstaller(source, { file: "ClipIt Setup 0.22.0.exe", sha256: sha("other") }, target), /一致しません/);
  assert.deepEqual(fs.readdirSync(dest), []);
  fs.rmSync(source, { recursive: true, force: true });
  fs.rmSync(dest, { recursive: true, force: true });
});

test("the install script waits on the process handle, runs NSIS as an update, and restarts on failure", () => {
  const script = installScript({ pid: 4321 });
  assert.match(script, /Get-Process -Id 4321/);
  assert.match(script, /WaitForExit\(60000\)/);
  assert.match(script, /Start-Process -FilePath \$env:CLIPIT_UPDATE_INSTALLER -ArgumentList @\('\/S', '--updated', '--force-run'\)/);
  assert.match(script, /\$setup\.WaitForExit\(\)/);
  assert.match(script, /\$code -ne 0 -and \$appExited/);
  assert.doesNotMatch(script, /tasklist|\bfind\b|timeout \/t/i);
  assert.throws(() => installScript({ pid: "1; exit" }), /Invalid update PID/);
  assert.equal(Buffer.from(installArgs(4321).at(-1), "base64").toString("utf16le"), script);
});

test("paths reach PowerShell through the environment, preserving Unicode and spaces", () => {
  const paths = { installer: "C:\\Users\\山田\\ClipIt Setup 0.22.0.exe", log: "C:\\Users\\山田\\clipit-update.log", appExe: "C:\\Users\\山田\\ClipIt.exe" };
  const script = installScript({ pid: 4321 });
  assert.deepEqual(Object.values(installEnvironment(paths)), [paths.installer, paths.log, paths.appExe]);
  for (const name of ["INSTALLER", "LOG", "APP"]) assert.ok(script.includes(`$env:CLIPIT_UPDATE_${name}`));
  for (const value of Object.values(paths)) assert.ok(!script.includes(value));
});

test("cmd starts PowerShell with a console and within its command line limit", () => {
  const { command, args, options } = installCommand({ pid: 4294967295, systemRoot: "C:\\Windows" });
  assert.equal(command, "C:\\Windows\\System32\\cmd.exe");
  // A detached PowerShell has no console and exits before it reads the script.
  assert.ok(!options.detached);
  assert.equal(options.windowsVerbatimArguments, true);
  assert.match(args.at(-1), /^"start "" \/b "C:\\Windows\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe" [\w\s+/=-]+"$/);
  assert.ok([command, ...args].join(" ").length < 8191);
});

test("only the installed Windows build can install", () => {
  assert.equal(installability({ platform: "win32", isPackaged: true, portable: false }).canInstall, true);
  assert.match(installability({ platform: "win32", isPackaged: true, portable: true }).reason, /ポータブル/);
  assert.match(installability({ platform: "win32", isPackaged: false, portable: false }).reason, /開発中/);
  assert.match(installability({ platform: "darwin", isPackaged: true, portable: false }).reason, /Windows/);
});

function updater(dir, overrides = {}) {
  const calls = { spawn: [], quit: 0, changes: [] };
  const instance = new Updater({
    version: "0.21.5",
    loadSource: () => dir,
    platform: "win32",
    isPackaged: true,
    portable: false,
    execPath: "C:\\P\\ClipIt.exe",
    tmpdir: overrides.tmpdir ?? tempDir(),
    pid: 99,
    quit: () => { calls.quit += 1; },
    onChange: (status) => calls.changes.push(status),
    spawnFn: (command, args, options) => {
      calls.spawn.push({ command, args, options });
      const child = new EventEmitter();
      child.stdout = new PassThrough();
      child.unref = () => {};
      child.kill = () => {};
      process.nextTick(() => child.stdout.write("CLIPIT_UPDATE_READY\r\n"));
      return child;
    },
    ...overrides,
  });
  return { instance, calls };
}

test("a check finds a newer installer and an older or equal one is not offered", async () => {
  const dir = tempDir();
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ app: { version: "0.22.0", file: "ClipIt Setup 0.22.0.exe" } }));
  const { instance, calls } = updater(dir);
  const status = await instance.check();
  assert.equal(status.available, "0.22.0");
  assert.equal(status.canInstall, true);
  assert.ok(calls.changes.some((change) => change.checking));
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ app: { version: "0.21.5", file: "ClipIt Setup 0.21.5.exe" } }));
  assert.equal((await instance.check()).available, "");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("an automatic check keeps the error for the settings screen, a manual one throws it", async () => {
  const { instance } = updater(path.join(os.tmpdir(), "clipit-no-such-folder"));
  const status = await instance.check();
  assert.match(status.error, /更新元を読めません/);
  await assert.rejects(instance.check({ manual: true }), /更新元を読めません/);
  const empty = updater("").instance;
  assert.equal((await empty.check()).error, "");
  await assert.rejects(empty.check({ manual: true }), /入力してください/);
});

test("install copies the installer, starts the detached script and quits", async () => {
  const dir = tempDir();
  const tmp = tempDir();
  fs.writeFileSync(path.join(dir, "ClipIt Setup 0.22.0.exe"), "installer");
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ app: { version: "0.22.0", file: "ClipIt Setup 0.22.0.exe", sha256: sha("installer") } }));
  const { instance, calls } = updater(dir, { tmpdir: tmp });
  await assert.rejects(instance.install(), /新しい版はありません/);
  await instance.check();
  assert.equal(await instance.install(), "0.22.0");
  assert.equal(fs.readFileSync(path.join(tmp, "clipit-update", "ClipIt Setup 0.22.0.exe"), "utf8"), "installer");
  const expected = installCommand({ pid: 99 });
  assert.equal(calls.spawn[0].command, expected.command);
  assert.deepEqual(calls.spawn[0].args, expected.args);
  assert.equal(calls.spawn[0].options.windowsHide, true);
  assert.ok(Object.values(calls.spawn[0].options.env).includes(path.join(tmp, "clipit-update", "ClipIt Setup 0.22.0.exe")));
  await new Promise((resolve) => setTimeout(resolve, 350));
  assert.equal(calls.quit, 1);
  fs.rmSync(dir, { recursive: true, force: true });
  fs.rmSync(tmp, { recursive: true, force: true });
});

test("the app stays open if the updater fails before confirming readiness", async (t) => {
  const dir = tempDir();
  const tmp = tempDir();
  t.after(() => { fs.rmSync(dir, { recursive: true, force: true }); fs.rmSync(tmp, { recursive: true, force: true }); });
  fs.writeFileSync(path.join(dir, "ClipIt Setup 0.22.0.exe"), "installer");
  for (const event of ["error", "close"]) {
    const { instance, calls } = updater(dir, { tmpdir: tmp, spawnFn: () => {
      const child = new EventEmitter();
      child.stdout = new PassThrough();
      child.kill = () => {};
      process.nextTick(() => child.emit(event, event === "error" ? new Error("blocked") : 1));
      return child;
    }});
    await instance.check();
    await assert.rejects(instance.install(), /blocked|開始前に終了/);
    assert.equal(instance.status().installing, false);
    await new Promise((resolve) => setTimeout(resolve, 350));
    assert.equal(calls.quit, 0);
  }
});

test("Windows: real hidden PowerShell waits for a process and logs installer failure", { skip: process.platform !== "win32", timeout: 30000 }, (t) => {
  const dir = tempDir();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  // Node cannot accept NSIS switches; use a local dummy executable to exercise
  // the actual wait and launch path, without installing anything on the runner.
  const installer = path.join(dir, "更新 dummy.exe");
  fs.copyFileSync(process.execPath, installer);
  const log = path.join(dir, "update.log");
  const started = Date.now();
  const target = spawn(process.execPath, ["-e", "setTimeout(() => {}, 3000)"], { windowsHide: true, stdio: "ignore" });
  t.after(() => target.kill());
  const result = spawnSync(path.win32.join(process.env.SystemRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe"),
    installArgs(target.pid), { env: { ...process.env, ...installEnvironment({ installer, log, appExe: path.join(dir, "missing.exe") }) },
      windowsHide: true, encoding: "utf8", timeout: 25000 });
  assert.match(result.stdout, /CLIPIT_UPDATE_READY/);
  assert.ok(Date.now() - started >= 2500, "installer must not start before the target has exited");
  assert.notEqual(result.status, 0);
  const text = fs.readFileSync(log, "utf8");
  assert.match(text, /waiting for pid/);
  assert.match(text, /running the installer/);
  assert.match(text, /installer exit code [1-9]/);
  assert.ok(fs.existsSync(installer));
});

// The updater must start from the real spawn options and outlive the app that started it. Running the
// script directly (above) misses both: a detached PowerShell has no console and exits before the script.
test("Windows: install() starts an updater that outlives the app and runs the installer", { skip: process.platform !== "win32", timeout: 60000 }, async (t) => {
  const dir = tempDir();
  const tmp = path.join(tempDir(), "山田 & 100%");
  fs.mkdirSync(tmp);
  t.after(() => { for (const target of [dir, path.dirname(tmp)]) fs.rmSync(target, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); });
  fs.copyFileSync(process.execPath, path.join(dir, "ClipIt Setup 0.22.0.exe"));
  const script = path.join(dir, "app.js");
  fs.writeFileSync(script, `
    const { Updater } = require(${JSON.stringify(require.resolve("../src/update"))});
    const [source, tmpdir] = process.argv.slice(2);
    const updater = new Updater({ version: "0.21.5", loadSource: () => source, isPackaged: true, tmpdir,
      execPath: tmpdir + "\\\\missing.exe", quit: () => process.exit(0) });
    updater.check({ manual: true }).then(() => updater.install()).catch((error) => { console.error(error); process.exit(3); });
  `);
  const app = spawn(process.execPath, [script, dir, tmp], { windowsHide: true, stdio: ["ignore", "ignore", "pipe"] });
  let stderr = "";
  app.stderr.on("data", (chunk) => { stderr += chunk; });
  const code = await new Promise((resolve) => app.once("exit", resolve));
  const log = path.join(tmp, "clipit-update.log");
  const read = () => { try { return fs.readFileSync(log, "utf8"); } catch { return ""; } };
  assert.equal(code, 0, `${stderr}\n${read()}`);
  for (let i = 0; i < 150 && !/installer exit code/.test(read()); i++) await new Promise((resolve) => setTimeout(resolve, 200));
  assert.match(read(), /running the installer[\s\S]*installer exit code [1-9]/);
});

test("the portable build finds the update but does not install it", async () => {
  const dir = tempDir();
  fs.writeFileSync(path.join(dir, "ClipIt Setup 0.22.0.exe"), "installer");
  const { instance, calls } = updater(dir, { portable: true });
  assert.equal((await instance.check()).available, "0.22.0");
  await assert.rejects(instance.install(), /ポータブル/);
  assert.equal(calls.spawn.length, 0);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("publish copies the installer and writes a manifest that readSource accepts", async () => {
  const root = tempDir();
  const dest = path.join(tempDir(), "share");
  fs.writeFileSync(path.join(root, "package.json"), JSON.stringify({ name: "clipit-app", version: "0.22.0", build: { productName: "ClipIt" } }));
  fs.mkdirSync(path.join(root, "dist"));
  fs.writeFileSync(path.join(root, "dist", "ClipIt Setup 0.22.0.exe"), "installer");
  const manifest = publish({ dest }, { root, now: () => new Date("2026-12-24T00:00:00Z") });
  assert.deepEqual(manifest.app, { version: "0.22.0", file: "ClipIt Setup 0.22.0.exe", sha256: sha("installer"), size: 9 });
  assert.deepEqual(await readSource(dest), { version: "0.22.0", file: "ClipIt Setup 0.22.0.exe", sha256: sha("installer") });
  assert.deepEqual(fs.readdirSync(dest).sort(), ["ClipIt Setup 0.22.0.exe", "manifest.json"]);
  assert.throws(() => publish({ dest }, { root: tempDir() }), /ENOENT|package\.json/);
  assert.deepEqual(parseArgs(["\\\\server\\share", "--installer", "a.exe"]), { dest: "\\\\server\\share", installer: "a.exe" });
  assert.throws(() => parseArgs([]), /使い方/);
});

test("numeric prerelease identifiers compare numerically", () => {
  assert.equal(compareVersions("1.0.0-beta.10", "1.0.0-beta.2"), 1);
});

test("a failed recheck clears the old installer", async (t) => {
  const dir = tempDir();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.writeFileSync(path.join(dir, "ClipIt Setup 1.0.0.exe"), "installer");
  const { instance } = updater(dir, { tmpdir: dir });
  assert.equal((await instance.check()).available, "1.0.0");
  fs.writeFileSync(path.join(dir, "manifest.json"), "{");
  assert.equal((await instance.check()).available, "");
});

test("a malformed manifest digest cannot disable verification", async (t) => {
  const dir = tempDir();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const app = { version: "1.0.0", file: "setup.exe", sha256: "bad" };
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify({ app }));
  await assert.rejects(readSource(dir), /sha256/i);
});

test("copy and publish leave existing temporary files intact", async (t) => {
  const dir = tempDir();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const file = "ClipIt Setup 1.0.0.exe";
  const target = path.join(dir, file);
  fs.writeFileSync(target, "installer");
  fs.writeFileSync(target + ".part", "other");
  fs.writeFileSync(path.join(dir, "package.json"), JSON.stringify({ name: "ClipIt", version: "1.0.0" }));
  assert.throws(() => publish({ dest: dir, installer: target }, { root: dir }), { code: "EEXIST" });
  // A copy cut off by a shutdown leaves its .part behind; it must not block every later update.
  const copied = path.join(dir, "copy", file);
  fs.mkdirSync(path.dirname(copied));
  fs.writeFileSync(copied + ".part", "other");
  await copyInstaller(dir, { file }, copied);
  assert.equal(fs.readFileSync(copied, "utf8"), "installer");
  assert.equal(fs.readFileSync(copied + ".part", "utf8"), "other");
  assert.equal(fs.readFileSync(target + ".part", "utf8"), "other");
  assert.equal(fs.readdirSync(path.dirname(copied)).length, 2);
});

test("publishing never overwrites an existing manifest temporary file", (t) => {
  const dir = tempDir();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const installer = path.join(dir, "build.exe");
  const temporary = path.join(dir, `manifest.json.tmp-${process.pid}`);
  fs.writeFileSync(temporary, "other");
  fs.writeFileSync(installer, "installer");
  fs.writeFileSync(path.join(dir, "package.json"), JSON.stringify({ name: "ClipIt", version: "1.0.0" }));
  assert.throws(() => publish({ dest: dir, installer }, { root: dir }), { code: "EEXIST" });
  assert.equal(fs.readFileSync(temporary, "utf8"), "other");
});

test("changing the source during a check discards the old offer", async (t) => {
  const dir = tempDir();
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.writeFileSync(path.join(dir, "ClipIt Setup 1.0.0.exe"), "installer");
  let source = dir;
  const { instance } = updater(dir, { tmpdir: dir, loadSource: () => source });
  const pending = instance.check();
  source = "";
  await instance.check();
  assert.equal((await pending).available, "");
});
