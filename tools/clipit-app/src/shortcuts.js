"use strict";

// The keys a user assigns to the panel's actions, kept as Electron accelerators ("Control+Shift+E").
// Shared by the main process (validation, registration) and the settings screen (recording a key).
(() => {
  const SHORTCUT_ACTIONS = Object.freeze(["convert", "generate", "edit"]);
  // ClipIt's own keys: showing the panel and the clean paste.
  const RESERVED = Object.freeze(["Control+F7", "Control+F8"]);
  // Shift is allowed only beside another modifier or an F key: Shift and a letter is just typing.
  const MODIFIERS = Object.freeze(["Control", "Alt", "Shift", "Super"]);
  const NAMED = Object.freeze({ Space: "Space", Insert: "Insert", Home: "Home", End: "End", PageUp: "PageUp", PageDown: "PageDown" });

  function keyName(code) {
    if (typeof code !== "string") return null;
    const letter = /^Key([A-Z])$/.exec(code);
    if (letter) return letter[1];
    const digit = /^Digit([0-9])$/.exec(code);
    if (digit) return digit[1];
    if (/^F([1-9]|1[0-9]|2[0-4])$/.test(code)) return code;
    return NAMED[code] ?? null;
  }

  function isFunctionKey(key) {
    return /^F([1-9]|1[0-9]|2[0-4])$/.test(key);
  }

  // A key press made in the settings screen, as an accelerator, or null when it cannot be one.
  // event.code is used so that the same physical key is recorded whatever the keyboard layout or IME.
  function keyToAccelerator(event) {
    const key = keyName(event?.code);
    if (!key) return null;
    const modifiers = [
      event.ctrlKey && "Control", event.altKey && "Alt", event.shiftKey && "Shift", event.metaKey && "Super",
    ].filter(Boolean);
    const accelerator = [...modifiers, key].join("+");
    return isValidAccelerator(accelerator) ? accelerator : null;
  }

  function isValidAccelerator(accelerator) {
    if (typeof accelerator !== "string") return false;
    const parts = accelerator.split("+");
    const key = parts.pop();
    if (!/^[A-Z0-9]$/.test(key) && !isFunctionKey(key) && !Object.hasOwn(NAMED, key)) return false;
    // Modifiers in a fixed order, each once.
    if (parts.some((part, index) => MODIFIERS.indexOf(part) <= MODIFIERS.indexOf(parts[index - 1] ?? ""))) return false;
    if (!isFunctionKey(key) && !parts.some((part) => part !== "Shift")) return false;
    return !RESERVED.includes(accelerator);
  }

  // Keeps only valid keys, each assigned to one action; anything else counts as unassigned.
  function normalizeShortcuts(value) {
    const result = {};
    if (!value || typeof value !== "object" || Array.isArray(value)) return result;
    const used = new Set();
    for (const action of SHORTCUT_ACTIONS) {
      const accelerator = value[action];
      if (!isValidAccelerator(accelerator) || used.has(accelerator)) continue;
      used.add(accelerator);
      result[action] = accelerator;
    }
    return result;
  }

  function shortcutLabel(accelerator, mac = false) {
    if (!accelerator) return "";
    return accelerator.split("+").map((part) => ({
      Control: "Ctrl", Super: mac ? "⌘" : "Win", Alt: mac ? "Option" : "Alt",
    })[part] ?? part).join("+");
  }

  const api = { SHORTCUT_ACTIONS, RESERVED, keyToAccelerator, isValidAccelerator, normalizeShortcuts, shortcutLabel };
  if (typeof module === "undefined") Object.assign(globalThis, api);
  else module.exports = api;
})();
