"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const source = path.join(__dirname, "..", "src");

// Every property and call of this stand-in yields another one, so only the
// preload's real, limited API can make the page script fail.
function element() {
  const values = new Map([
    [Symbol.iterator, function* () {}],
    [Symbol.toPrimitive, () => ""],
    ["length", 0],
    ["matches", () => false],
    ["querySelectorAll", () => []],
  ]);
  return new Proxy(function () {}, {
    get(_target, key) {
      if (!values.has(key)) values.set(key, element());
      return values.get(key);
    },
    set(_target, key, value) { values.set(key, value); return true; },
    apply: () => element(),
    construct: () => element(),
  });
}

test("the page loads the copied text with only the editor preload's API", async () => {
  let api;
  vm.runInNewContext(fs.readFileSync(path.join(source, "text-editor-preload.js"), "utf8"), {
    require: () => ({
      contextBridge: { exposeInMainWorld: (_name, exposed) => { api = exposed; } },
      ipcRenderer: {
        invoke: async (channel) => channel === "text-editor:load" ?
          { text: "こんにちは、世界\n二行目", prompts: [], formats: [], cleaners: [] } : undefined,
      },
    }),
  });

  const elements = new Map();
  const byId = (id) => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  const document = element();
  document.getElementById = byId;
  const context = vm.createContext({
    document, navigator: { platform: "Win32" },
    localStorage: { getItem: () => null, setItem() {} },
    addEventListener() {}, setTimeout, clearTimeout,
    Option: element(), ResizeObserver: element(), IntersectionObserver: element(), MutationObserver: element(),
    clipit: api,
  });
  context.window = context;
  const page = fs.readFileSync(path.join(source, "renderer", "index.html"), "utf8");
  for (const [, file] of page.matchAll(/<script[^>]* src="([^"]+)"/g)) {
    const script = path.join(source, "renderer", file);
    vm.runInContext(fs.readFileSync(script, "utf8"), context, { filename: script });
  }
  await new Promise((resolve) => setTimeout(resolve, 20));

  assert.equal(byId("stdin").value, "こんにちは、世界\n二行目");
  assert.equal(document.body.dataset.view, "edit-text");
});
