"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const {
  SHORTCUT_ACTIONS, keyToAccelerator, isValidAccelerator, normalizeShortcuts, shortcutLabel,
} = require("../src/shortcuts");

const press = (code, modifiers = {}) => ({ code, ctrlKey: false, altKey: false, shiftKey: false, metaKey: false, ...modifiers });

test("a key with Ctrl or Alt is recorded by its physical key", () => {
  assert.equal(keyToAccelerator(press("KeyE", { ctrlKey: true, shiftKey: true })), "Control+Shift+E");
  assert.equal(keyToAccelerator(press("Digit3", { altKey: true })), "Alt+3");
  assert.equal(keyToAccelerator(press("KeyG", { metaKey: true })), "Super+G");
});

test("a function key works alone or with Shift", () => {
  assert.equal(keyToAccelerator(press("F9")), "F9");
  assert.equal(keyToAccelerator(press("F10", { shiftKey: true })), "Shift+F10");
});

test("a key that would be ordinary typing is refused", () => {
  assert.equal(keyToAccelerator(press("KeyA")), null);
  assert.equal(keyToAccelerator(press("KeyA", { shiftKey: true })), null);
  assert.equal(keyToAccelerator(press("Enter", { ctrlKey: true })), null);
  assert.equal(keyToAccelerator(press("ControlLeft", { ctrlKey: true })), null);
});

test("ClipIt's own keys cannot be assigned again", () => {
  assert.equal(keyToAccelerator(press("F7", { ctrlKey: true })), null);
  assert.equal(isValidAccelerator("Control+F8"), false);
});

test("only well-formed accelerators are valid", () => {
  assert.equal(isValidAccelerator("Control+Alt+K"), true);
  assert.equal(isValidAccelerator("Alt+Control+K"), false);
  assert.equal(isValidAccelerator("Control+Control+K"), false);
  assert.equal(isValidAccelerator("Hyper+K"), false);
  assert.equal(isValidAccelerator("Control+"), false);
  assert.equal(isValidAccelerator(42), false);
});

test("saved keys keep one key per action and drop anything unreadable", () => {
  assert.deepEqual(SHORTCUT_ACTIONS, ["convert", "generate", "edit"]);
  assert.deepEqual(normalizeShortcuts({ convert: "Control+Shift+C", generate: "Control+Shift+C", edit: "nope", other: "F9" }),
    { convert: "Control+Shift+C" });
  assert.deepEqual(normalizeShortcuts(null), {});
  assert.deepEqual(normalizeShortcuts(["F9"]), {});
});

test("keys are shown with the names on the keyboard", () => {
  assert.equal(shortcutLabel("Control+Shift+E"), "Ctrl+Shift+E");
  assert.equal(shortcutLabel("Super+Alt+G", true), "⌘+Option+G");
  assert.equal(shortcutLabel(undefined), "");
});

test("each shortcut field has its own clear button, hidden until a key is set", () => {
  const html = require("node:fs").readFileSync(require("node:path").join(__dirname, "../src/renderer/index.html"), "utf8");
  const fields = [...html.matchAll(/class="shortcut" data-action="(\w+)"/g)].map((m) => m[1]);
  const buttons = [...html.matchAll(/class="clear-shortcut" data-action="(\w+)" hidden/g)].map((m) => m[1]);
  assert.deepEqual(fields, ["convert", "generate", "edit"]);
  assert.deepEqual(buttons, fields);
});
