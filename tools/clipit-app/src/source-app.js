"use strict";

// Executable names that people would not recognise or search for.
const NAMES = {
  winword: "Word", excel: "Excel", powerpnt: "PowerPoint", onenote: "OneNote", outlook: "Outlook", olk: "Outlook",
  "ms-teams": "Teams", teams: "Teams", msedge: "Edge", chrome: "Chrome", firefox: "Firefox", slack: "Slack",
  code: "VS Code", windowsterminal: "ターミナル", explorer: "エクスプローラー", notepad: "メモ帳", acrobat: "Acrobat",
};

function sourceName(executable) {
  if (typeof executable !== "string") return null;
  const name = executable.replace(/^.*[\\/]/, "").replace(/\.exe$/i, "").trim().slice(0, 40);
  const key = name.toLowerCase();
  return Object.hasOwn(NAMES, key) ? NAMES[key] : name || null;
}

module.exports = { sourceName };
