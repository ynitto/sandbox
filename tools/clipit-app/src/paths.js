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

  if (typeof module === "undefined") globalThis.convertPaths = convertPaths;
  else module.exports = { convertPaths };
})();
