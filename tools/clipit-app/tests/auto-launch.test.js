"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {
  LOGIN_ITEM_NAME, isPortable, loginItemQuery, loginItemSettings, autoLaunchStatus,
} = require("../src/auto-launch");

const EXE = "C:\\Users\\me\\AppData\\Local\\Programs\\ClipIt\\ClipIt.exe";
const installed = { platform: "win32", isPackaged: true, portable: false };

test("Windows: registered and allowed shows on", () => {
  assert.deepEqual(
    autoLaunchStatus({ ...installed, loginItem: { openAtLogin: true, executableWillLaunchAtLogin: true } }),
    { available: true, enabled: true, reason: "" },
  );
});

test("Windows: not registered shows off", () => {
  assert.deepEqual(
    autoLaunchStatus({ ...installed, loginItem: { openAtLogin: false, executableWillLaunchAtLogin: false } }),
    { available: true, enabled: false, reason: "" },
  );
});

test("Windows: disabled in the Task Manager (StartupApproved) shows off with the reason", () => {
  const status = autoLaunchStatus({ ...installed, loginItem: { openAtLogin: true, executableWillLaunchAtLogin: false } });
  assert.equal(status.available, true);
  assert.equal(status.enabled, false);
  assert.match(status.reason, /タスクマネージャー/);
});

test("Windows: the installer's Run entry is read from launchItems whatever its value name", () => {
  const entry = { name: "ClipIt", path: EXE.toLowerCase(), args: [], scope: "user", enabled: true };
  // Even if openAtLogin (which follows Electron's default value name) is false.
  assert.deepEqual(
    autoLaunchStatus({ ...installed, execPath: EXE, loginItem: { openAtLogin: false, executableWillLaunchAtLogin: false, launchItems: [entry] } }),
    { available: true, enabled: true, reason: "" },
  );
  const disabled = autoLaunchStatus({ ...installed, execPath: EXE, loginItem: { launchItems: [{ ...entry, enabled: false }] } });
  assert.equal(disabled.enabled, false);
  assert.match(disabled.reason, /タスクマネージャー/);
  const other = autoLaunchStatus({ ...installed, execPath: EXE, loginItem: { launchItems: [{ ...entry, path: "C:\\other\\app.exe" }] } });
  assert.deepEqual(other, { available: true, enabled: false, reason: "" });
});

test("macOS: enabled, not registered, and waiting for approval", () => {
  const mac = { platform: "darwin", isPackaged: true, portable: false };
  assert.deepEqual(autoLaunchStatus({ ...mac, loginItem: { openAtLogin: true, status: "enabled" } }),
    { available: true, enabled: true, reason: "" });
  assert.deepEqual(autoLaunchStatus({ ...mac, loginItem: { openAtLogin: false, status: "not-registered" } }),
    { available: true, enabled: false, reason: "" });
  const pending = autoLaunchStatus({ ...mac, loginItem: { openAtLogin: false, status: "requires-approval" } });
  assert.equal(pending.available, true);
  assert.equal(pending.enabled, true);
  assert.match(pending.reason, /ログイン項目/);
  // Older macOS reports no status.
  assert.equal(autoLaunchStatus({ ...mac, loginItem: { openAtLogin: true } }).enabled, true);
});

test("unavailable when run from source, as the portable exe, or on another OS", () => {
  for (const input of [
    { platform: "win32", isPackaged: false, portable: false },
    { platform: "darwin", isPackaged: false, portable: false },
    { platform: "win32", isPackaged: true, portable: true },
    { platform: "linux", isPackaged: true, portable: false },
  ]) {
    const status = autoLaunchStatus({ ...input, loginItem: { openAtLogin: true, executableWillLaunchAtLogin: true } });
    assert.equal(status.available, false, JSON.stringify(input));
    assert.equal(status.enabled, false);
    assert.ok(status.reason);
  }
  assert.match(autoLaunchStatus({ platform: "win32", isPackaged: false }).reason, /開発/);
  assert.match(autoLaunchStatus({ platform: "win32", isPackaged: true, portable: true }).reason, /ポータブル/);
  assert.match(autoLaunchStatus({ platform: "linux", isPackaged: true }).reason, /OS/);
});

test("portable is detected from either environment variable", () => {
  assert.equal(isPortable({}), false);
  assert.equal(isPortable({ PORTABLE_EXECUTABLE_DIR: "D:\\tools" }), true);
  assert.equal(isPortable({ PORTABLE_EXECUTABLE_FILE: "D:\\tools\\ClipIt.exe" }), true);
});

test("Windows reads and writes the Run value the installer uses", () => {
  assert.equal(LOGIN_ITEM_NAME, "ClipIt");
  assert.deepEqual(loginItemQuery("win32", EXE), { path: EXE, args: [] });
  assert.deepEqual(loginItemSettings("win32", EXE, true),
    { openAtLogin: true, path: EXE, args: [], name: "ClipIt", enabled: true });
  assert.deepEqual(loginItemSettings("win32", EXE, false),
    { openAtLogin: false, path: EXE, args: [], name: "ClipIt" });
});

test("macOS uses the standard login item", () => {
  assert.equal(loginItemQuery("darwin", "/Applications/ClipIt.app/Contents/MacOS/ClipIt"), undefined);
  assert.deepEqual(loginItemSettings("darwin", "/x", true), { openAtLogin: true });
  assert.deepEqual(loginItemSettings("darwin", "/x", false), { openAtLogin: false });
});

test("the installer registers the same value and keeps it across updates", () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const root = path.join(__dirname, "..");
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"));
  assert.equal(pkg.build.nsis.include, "build/installer.nsh");
  assert.equal(pkg.build.nsis.perMachine, false);
  const script = fs.readFileSync(path.join(root, pkg.build.nsis.include), "utf8");
  const macro = (name) => script.match(new RegExp(`!macro ${name}\\n([\\s\\S]*?)!macroend`))?.[1] ?? "";
  const install = macro("customInstall");
  const uninstall = macro("customUnInstall");
  const run = '"Software\\Microsoft\\Windows\\CurrentVersion\\Run" "ClipIt"';
  const approved = '"Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\StartupApproved\\Run" "ClipIt"';
  assert.match(install, /\$\{if\} \$\{isUpdated\}/);
  assert.ok(install.includes(`ReadRegStr $0 HKCU ${run}`));
  assert.ok(install.includes(`WriteRegStr HKCU ${run} '"$INSTDIR\\\${APP_EXECUTABLE_FILENAME}"'`));
  assert.ok(install.includes(`DeleteRegValue HKCU ${approved}`));
  assert.match(uninstall, /\$\{ifNot\} \$\{isUpdated\}/);
  assert.ok(uninstall.includes(`DeleteRegValue HKCU ${run}`));
  assert.ok(uninstall.includes(`DeleteRegValue HKCU ${approved}`));
});
