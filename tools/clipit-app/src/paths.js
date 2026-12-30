"use strict";

(() => {
  function toWsl(path) {
    const drive = /^([A-Za-z]):[\\/](.*)$/.exec(path);
    if (drive) return `/mnt/${drive[1].toLowerCase()}/${drive[2].replaceAll("\\", "/")}`;
    const share = /^\\\\wsl(?:\$|\.localhost)\\[^\\]+(\\.*)?$/i.exec(path);
    return share ? (share[1] ?? "\\").replaceAll("\\", "/") : null;
  }

  // Other Linux paths depend on the distribution's name, which the text does not tell.
  function toWindows(path) {
    const drive = /^\/mnt\/([a-z])(?:\/(.*))?$/.exec(path);
    return drive ? `${drive[1].toUpperCase()}:\\${(drive[2] ?? "").replaceAll("/", "\\")}` : null;
  }

  // One path per line, optionally quoted as Windows Explorer does. Anything else is not a list of paths.
  function convertPaths(text) {
    if (text.length > 100_000) return null;
    const lines = text.trim().split(/\r?\n/);
    for (const [target, convert] of [["WSL", toWsl], ["Windows", toWindows]]) {
      const converted = lines.map((line) => {
        const match = /^(["']?)(.*?)\1$/.exec(line.trim());
        if (!match) return null;
        const [, quote, path] = match;
        const result = convert(path);
        return result && quote + result + quote;
      });
      if (converted.every(Boolean)) return { target, text: converted.join("\n") };
    }
    return null;
  }

  // Explicit copy format for YAML/JSON/configuration: Windows drive paths with forward slashes.
  // Do not guess a distro, mount point, network share, relative path or literal yen separator.
  function convertWindowsSlashPaths(text) {
    if (typeof text !== "string" || text.length > 100_000) return null;
    const lines = text.trim().split(/\r?\n/);
    let changed = false;
    const converted = lines.map((line) => {
      const match = /^(["']?)(.*?)\1$/.exec(line.trim());
      if (!match) return null;
      const [, quote, path] = match;
      const windows = /^([A-Za-z]):[\\/](.*)$/.exec(path);
      const wsl = /^\/mnt\/([a-z])(?:\/(.*))?$/.exec(path);
      if (!windows && !wsl) return null;
      const tail = windows ? windows[2] : (wsl[2] ?? "");
      // A backslash within a Linux name is not a Windows path separator.
      if ((!windows && tail.includes("\\")) || /[<>:"|?*\x00-\x1f\x7f]/.test(tail)) return null;
      const result = windows ? windows[1] + ":/" + tail.replaceAll("\\", "/") :
        wsl[1].toUpperCase() + ":/" + tail;
      changed ||= result !== path;
      return quote + result + quote;
    });
    return changed && converted.every(Boolean) ? converted.join("\n") : null;
  }

  if (typeof module === "undefined") {
    globalThis.convertPaths = convertPaths;
    globalThis.convertWindowsSlashPaths = convertWindowsSlashPaths;
  } else module.exports = { convertPaths, convertWindowsSlashPaths };
})();
