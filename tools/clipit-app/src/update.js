"use strict";

// Updates from a shared folder (the same idea as agent-app's src/main/update.js).
//
//   <shared folder>/
//     manifest.json               … written by scripts/publish-update.js (version, file name, sha256)
//     ClipIt Setup <version>.exe  … the NSIS installer made by npm run dist
//
// Without manifest.json, the newest "… Setup <version>.exe" in the folder is used (no sha256 check).
//
// A check runs at startup, once a day, and when the user presses "今すぐ確認". Nothing is installed
// until the user chooses "更新する": the installer is copied next to the user's temp files, its sha256
// is checked, and a small detached cmd waits for ClipIt (and its helper) to exit, runs the installer
// silently as an update (/S --updated, which keeps the user's start-at-login choice), and starts ClipIt
// again (--force-run). Only the installed Windows build can do this: the portable exe and development
// runs only show that a new version exists.

const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const crypto = require("node:crypto");
const { spawn } = require("node:child_process");

const MANIFEST = "manifest.json";
const CHECK_INTERVAL = 24 * 60 * 60 * 1000;
const STARTUP_DELAY = 15 * 1000;
const MAX_SOURCE_CHARS = 500;

// 1.2.3 / v1.2.3 / 1.2.3-beta.1. a > b → 1, a < b → -1, equal → 0. Unknown shapes compare as text.
function compareVersions(a, b) {
  const parse = (value) => {
    const match = String(value ?? "").trim().match(/^v?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?$/);
    return match ? { numbers: match[1].split(".").map(Number), pre: match[2] ?? "" } : null;
  };
  const left = parse(a);
  const right = parse(b);
  if (!left || !right) return Math.sign(String(a ?? "").localeCompare(String(b ?? "")));
  for (let i = 0; i < Math.max(left.numbers.length, right.numbers.length); i++) {
    const x = left.numbers[i] ?? 0;
    const y = right.numbers[i] ?? 0;
    if (x !== y) return x > y ? 1 : -1;
  }
  if (left.pre === right.pre) return 0;
  if (!left.pre) return 1; // a release is newer than its pre-release
  if (!right.pre) return -1;
  const parts = left.pre.split(".");
  const other = right.pre.split(".");
  for (let i = 0; i < Math.min(parts.length, other.length); i++) {
    const x = parts[i], y = other[i];
    if (x === y) continue;
    const numericX = /^\d+$/.test(x), numericY = /^\d+$/.test(y);
    if (numericX !== numericY) return numericX ? -1 : 1;
    if (!numericX) return x > y ? 1 : -1;
    if (BigInt(x) !== BigInt(y)) return BigInt(x) > BigInt(y) ? 1 : -1;
  }
  return Math.sign(parts.length - other.length);
}

function normalizeSource(value) {
  return String(value ?? "").trim().replace(/^"(.*)"$/, "$1").trim().slice(0, MAX_SOURCE_CHARS);
}

// One installer entry. The file is a bare name, so the manifest cannot point outside the folder.
function installerEntry(raw) {
  if (!raw || typeof raw !== "object") return null;
  const version = String(raw.version ?? "").trim();
  const file = String(raw.file ?? "").trim();
  if (!version || !file || /[\\/]/.test(file) || file === "." || file === ".." || !/\.exe$/i.test(file)) return null;
  const sha256 = String(raw.sha256 ?? "").trim().toLowerCase();
  return { version, file, sha256: /^[0-9a-f]{64}$/.test(sha256) ? sha256 : "" };
}

// "ClipIt Setup 0.22.0.exe", "ClipIt-Setup-0.22.0.exe" and the like.
const INSTALLER_NAME = /setup[ _-]*v?(\d+(?:\.\d+)+(?:-[0-9A-Za-z.-]+)?)\.exe$/i;

function newestInstaller(names) {
  let best = null;
  for (const name of names) {
    const match = String(name).match(INSTALLER_NAME);
    if (!match || /\.(blockmap|part)$/i.test(name)) continue;
    if (!best || compareVersions(match[1], best.version) > 0) best = { version: match[1], file: name, sha256: "" };
  }
  return best;
}

// What the shared folder offers: { version, file, sha256 }. Throws a message for the user.
async function readSource(source, { fsp = fs.promises } = {}) {
  const dir = normalizeSource(source);
  if (!dir) throw new Error("更新元のフォルダが設定されていません。");
  let text = null;
  try {
    text = await fsp.readFile(path.join(dir, MANIFEST), "utf8");
  } catch (error) {
    if (error.code !== "ENOENT") throw new Error(`更新元を読めません（${error.message}）`);
  }
  if (text !== null) {
    let parsed;
    try {
      parsed = JSON.parse(text);
    } catch {
      throw new Error(`更新元の ${MANIFEST} が壊れています。`);
    }
    const entry = installerEntry(parsed?.app);
    if (!entry) throw new Error(`更新元の ${MANIFEST} にインストーラーの版とファイル名がありません。`);
    if (Object.hasOwn(parsed.app, "sha256") && !entry.sha256) {
      throw new Error(`更新元の ${MANIFEST} の sha256 が不正です。`);
    }
    return entry;
  }
  let names;
  try {
    names = await fsp.readdir(dir);
  } catch (error) {
    throw new Error(`更新元を読めません（${error.message}）`);
  }
  const entry = newestInstaller(names);
  if (!entry) throw new Error("更新元にインストーラーが見つかりません。");
  return entry;
}

function sha256Of(file) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash("sha256");
    fs.createReadStream(file).on("data", (chunk) => hash.update(chunk)).on("end", () => resolve(hash.digest("hex"))).on("error", reject);
  });
}

// Copies the installer out of the shared folder (a share can drop mid-install) and checks its sha256.
async function copyInstaller(source, entry, dest) {
  await fs.promises.mkdir(path.dirname(dest), { recursive: true });
  // A fresh name each time: a copy cut off by a shutdown leaves its .part, which must not block later updates.
  const temporary = `${dest}.${crypto.randomUUID()}.part`;
  await fs.promises.copyFile(path.join(normalizeSource(source), entry.file), temporary, fs.constants.COPYFILE_EXCL);
  try {
    if (entry.sha256 && await sha256Of(temporary) !== entry.sha256) {
      throw new Error(`${entry.file} の内容が ${MANIFEST} と一致しません。`);
    }
    await fs.promises.rm(dest, { force: true });
    await fs.promises.rename(temporary, dest);
  } finally {
    await fs.promises.rm(temporary, { force: true });
  }
  return dest;
}

// cmd reads a batch file in the console code page, so a user name such as 山田 written into the script
// would come out garbled. The environment is Unicode: the paths go there and the script stays ASCII.
function installEnvironment({ installer, log, appExe }) {
  return { CLIPIT_UPDATE_INSTALLER: installer, CLIPIT_UPDATE_LOG: log, CLIPIT_UPDATE_APP: appExe };
}

// Waits for ClipIt to exit, runs the installer silently as an update, and leaves a log in %TEMP%.
// --force-run starts ClipIt again after a silent install. If the installer fails, ClipIt is started anyway.
function installScript({ pid }) {
  return [
    "@echo off",
    "setlocal",
    'set "INSTALLER=%CLIPIT_UPDATE_INSTALLER%"',
    'set "LOG=%CLIPIT_UPDATE_LOG%"',
    'set "APP=%CLIPIT_UPDATE_APP%"',
    `echo [%date% %time%] waiting for pid ${pid} >> "%LOG%"`,
    ":wait",
    `tasklist /FI "PID eq ${pid}" 2>NUL | find " ${pid} " >NUL`,
    "if not errorlevel 1 ( timeout /t 1 /nobreak >NUL & goto wait )",
    "timeout /t 1 /nobreak >NUL",
    "echo [%date% %time%] running the installer >> \"%LOG%\"",
    "start \"\" /wait \"%INSTALLER%\" /S --updated --force-run",
    "set CODE=%errorlevel%",
    "echo [%date% %time%] installer exit code %CODE% >> \"%LOG%\"",
    "del /f /q \"%INSTALLER%\" >NUL 2>&1",
    "if not \"%CODE%\"==\"0\" if exist \"%APP%\" start \"\" \"%APP%\"",
    "del /f /q \"%~f0\" >NUL 2>&1",
    "exit /b %CODE%",
    "",
  ].join("\r\n");
}

// Whether this run can install an update, and if not, a short reason for the settings screen.
function installability({ platform, isPackaged, portable }) {
  if (platform !== "win32") return { canInstall: false, reason: "自動更新は Windows のインストーラー版だけです" };
  if (!isPackaged) return { canInstall: false, reason: "開発中の起動では更新できません" };
  if (portable) return { canInstall: false, reason: "ポータブル版は新しい版を手動で置き換えてください" };
  return { canInstall: true, reason: "" };
}

// deps: version, loadSource() → the shared folder, platform/isPackaged/portable, execPath, quit(),
// onChange(status). spawnFn / tmpdir / pid / now are replaced in tests.
class Updater {
  constructor({
    version, loadSource, platform = process.platform, isPackaged = false, portable = false,
    execPath = process.execPath, quit = () => {}, onChange = () => {},
    spawnFn = spawn, tmpdir = os.tmpdir(), pid = process.pid, now = Date.now,
  }) {
    Object.assign(this, { version, loadSource, platform, isPackaged, portable, execPath, quit, onChange, spawnFn, tmpdir, pid, now });
    this.checking = false;
    this.installing = false;
    this.available = null; // { version, file, sha256 } newer than this run
    this.lastCheckAt = 0;
    this.error = "";
    this.timer = null;
    this.startTimer = null;
  }

  status() {
    const { canInstall, reason } = installability(this);
    return {
      version: this.version,
      source: normalizeSource(this.loadSource()),
      checking: this.checking,
      installing: this.installing,
      available: this.available ? this.available.version : "",
      canInstall,
      reason,
      lastCheckAt: this.lastCheckAt,
      error: this.error,
    };
  }

  changed() {
    this.onChange(this.status());
  }

  // manual: a failure is thrown to the caller. Otherwise it is only remembered for the settings screen.
  async check({ manual = false } = {}) {
    const source = normalizeSource(this.loadSource());
    if (!source) {
      this.available = null;
      this.error = "";
      if (manual) throw new Error("更新元のフォルダを入力してください。");
      this.changed();
      return this.status();
    }
    if (this.checking || this.installing) return this.status();
    this.available = null;
    this.checking = true;
    this.changed();
    try {
      const entry = await readSource(source);
      this.available = source === normalizeSource(this.loadSource()) && compareVersions(entry.version, this.version) > 0 ? entry : null;
      this.error = "";
    } catch (error) {
      this.error = error.message;
      if (manual) throw error;
    } finally {
      this.lastCheckAt = this.now();
      this.checking = false;
      this.changed();
    }
    return this.status();
  }

  // Runs only when the user chooses it. ClipIt quits so that the installer can replace it.
  async install() {
    if (this.installing) throw new Error("更新しています。");
    const { canInstall, reason } = installability(this);
    if (!canInstall) throw new Error(`${reason}。`);
    if (!this.available) throw new Error("新しい版はありません。");
    const source = normalizeSource(this.loadSource());
    if (!source) throw new Error("更新元のフォルダを入力してください。");
    const entry = this.available;
    this.installing = true;
    this.changed();
    try {
      const dir = path.join(this.tmpdir, "clipit-update");
      const installer = await copyInstaller(source, entry, path.join(dir, entry.file));
      const script = path.join(dir, `install-${this.pid}.cmd`);
      fs.writeFileSync(script, installScript({ pid: this.pid }));
      const env = { ...process.env,
        ...installEnvironment({ installer, log: path.join(this.tmpdir, "clipit-update.log"), appExe: this.execPath }) };
      const child = this.spawnFn("cmd.exe", ["/c", script], { detached: true, stdio: "ignore", windowsHide: true, env });
      child?.unref?.();
      setTimeout(() => this.quit(), 300);
      return entry.version;
    } catch (error) {
      this.installing = false;
      this.changed();
      throw error;
    }
  }

  schedule({ startupDelay = STARTUP_DELAY, interval = CHECK_INTERVAL, tick = 10 * 60 * 1000 } = {}) {
    this.unschedule();
    this.startTimer = setTimeout(() => { void this.check(); }, startupDelay);
    this.startTimer.unref?.();
    this.timer = setInterval(() => {
      if (this.now() - this.lastCheckAt >= interval) void this.check();
    }, tick);
    this.timer.unref?.();
  }

  unschedule() {
    clearTimeout(this.startTimer);
    clearInterval(this.timer);
    this.startTimer = null;
    this.timer = null;
  }
}

module.exports = {
  MANIFEST, compareVersions, normalizeSource, installerEntry, newestInstaller, readSource,
  copyInstaller, sha256Of, installScript, installEnvironment, installability, Updater,
};
