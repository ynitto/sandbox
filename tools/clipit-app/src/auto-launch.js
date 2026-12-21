"use strict";

// Start at login.
// Windows: the installer and Electron both use the value "ClipIt" under
// HKCU\Software\Microsoft\Windows\CurrentVersion\Run, so the toggle shows what the installer set.
// macOS: Electron's login item.

const LOGIN_ITEM_NAME = "ClipIt";

// The portable exe runs from a temporary folder that is gone after it quits.
function isPortable(env = {}) {
  return Boolean(env.PORTABLE_EXECUTABLE_DIR || env.PORTABLE_EXECUTABLE_FILE);
}

// What to pass to app.getLoginItemSettings.
function loginItemQuery(platform, execPath) {
  return platform === "win32" ? { path: execPath, args: [] } : undefined;
}

// What to pass to app.setLoginItemSettings.
function loginItemSettings(platform, execPath, openAtLogin) {
  if (platform !== "win32") return { openAtLogin };
  // enabled clears a "disabled" left by the Task Manager's startup list.
  return { openAtLogin, path: execPath, args: [], name: LOGIN_ITEM_NAME, ...(openAtLogin ? { enabled: true } : {}) };
}

// Returns { available, enabled, reason } for the settings screen. reason is a short line, or "".
function autoLaunchStatus({ platform, isPackaged, portable, execPath, loginItem }) {
  if (platform !== "win32" && platform !== "darwin") {
    return { available: false, enabled: false, reason: "この OS では使えません" };
  }
  if (!isPackaged) return { available: false, enabled: false, reason: "開発中の起動では使えません" };
  if (platform === "win32" && portable) {
    return { available: false, enabled: false, reason: "ポータブル版では使えません" };
  }
  const item = loginItem ?? {};
  if (platform === "win32") {
    // launchItems lists every Run entry for this exe whatever its value name, so the
    // installer's "ClipIt" entry is seen even if Electron's own default name differs.
    const entries = Array.isArray(item.launchItems) && execPath
      ? item.launchItems.filter((entry) => entry && typeof entry.path === "string"
        && entry.path.toLowerCase() === execPath.toLowerCase())
      : null;
    if (entries) {
      const enabled = entries.some((entry) => entry.enabled);
      const disabled = !enabled && entries.length > 0;
      return { available: true, enabled, reason: disabled ? "タスクマネージャーで無効になっています" : "" };
    }
    // openAtLogin stays true when the Task Manager disables the entry; this reflects that.
    const enabled = Boolean(item.executableWillLaunchAtLogin);
    const disabled = !enabled && Boolean(item.openAtLogin);
    return { available: true, enabled, reason: disabled ? "タスクマネージャーで無効になっています" : "" };
  }
  if (item.status === "requires-approval") {
    return { available: true, enabled: true, reason: "システム設定の「ログイン項目」で許可してください" };
  }
  return { available: true, enabled: Boolean(item.openAtLogin) || item.status === "enabled", reason: "" };
}

module.exports = { LOGIN_ITEM_NAME, isPortable, loginItemQuery, loginItemSettings, autoLaunchStatus };
