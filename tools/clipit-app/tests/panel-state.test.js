"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const { createRequire } = require("node:module");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { Store } = require("../src/store");

function loadWithMocks(file, mocks, globals = {}) {
  const filename = require.resolve(`../src/${file}`);
  const localRequire = createRequire(filename);
  const module = { exports: {} };
  const run = vm.runInThisContext(
    `(function(require, module, __dirname, setInterval) {\n${fs.readFileSync(filename, "utf8")}\n})`,
    { filename },
  );
  run((name) => mocks[name] ?? localRequire(name), module, path.dirname(filename), globals.setInterval);
}

const primary = "Control+Shift+F11";
const fallback = "Control+Alt+Shift+F11";
for (const { label, registrations, available, withInternalMetadata } of [
  { label: "Ctrl+Shift+F11", registrations: [primary], available: primary },
  { label: "Ctrl+Alt+Shift+F11", registrations: [primary, fallback], available: fallback, withInternalMetadata: true },
  { label: null, registrations: [primary, fallback], available: null },
]) {
  test(`panel starts with ${label ?? "tray only"}; external text and image reach state:get`, async (t) => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "clipit-state-"));
    t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
    const handlers = new Map();
    const events = [];
    const sender = {
      mainFrame: {},
      on() {},
      setWindowOpenHandler() {},
      send: (...args) => events.push(args),
    };
    let poll;
    let api;
    let text = "";
    let png;
    let visible = false;
    let committedText;
    let tooltip;
    let menu;
    let hotkey;
    const attempted = [];
    const display = { id: 1, workArea: { x: 0, y: 0, width: 1200, height: 900 } };
    const register = (channel, fn) => handlers.set(channel, fn);
    const invoke = async (channel, arg) => {
      const response = await handlers.get(channel)({ sender, senderFrame: sender.mainFrame }, arg);
      return structuredClone(response);
    };
    class TestStore extends Store {
      addText(value) {
        const clip = super.addText(value);
        if (withInternalMetadata) clip.internal = { callback: () => {} };
        return clip;
      }
    }
    const ready = Promise.resolve();
    loadWithMocks("main.js", {
      "./helper": { resolveHelperCommand: () => null },
      "./devkitClient": { loadDevkit: () => ({}) },
      "./store": { Store: TestStore },
      electron: {
        app: {
          setName() {}, on() {}, quit() {}, getPath: () => dir,
          getAppPath: () => dir, whenReady: () => ready, requestSingleInstanceLock: () => true,
        },
        BrowserWindow: class {
          webContents = sender;
          on() {}
          async loadFile() {}
          isVisible() { return visible; }
          setBounds() {}
          show() { visible = true; }
          hide() { assert.equal(committedText, text); visible = false; }
          isDestroyed() { return false; }
        },
        screen: {
          on() {},
          getAllDisplays: () => [display],
          getCursorScreenPoint: () => ({ x: 0, y: 0 }),
          getDisplayNearestPoint: () => display,
        },
        clipboard: {
          readText: async () => text,
          read: async () => png ? [{
            types: ["image/png"],
            getType: async () => new Blob([png], { type: "image/png" }),
          }] : [],
          writeText: async (value) => {
            await new Promise(setImmediate);
            assert.equal(typeof value, "string");
            committedText = value;
          },
        },
        ipcMain: { handle: register },
        nativeImage: {
          createFromBitmap: () => ({}),
          createFromBuffer: (bytes) => ({
            isEmpty: () => false, getSize: () => ({ width: 4, height: 4 }),
            toBitmap: () => bytes, toPNG: () => bytes,
          }),
        },
        Tray: class {
          setToolTip(value) { tooltip = value; }
          setContextMenu(items) { menu = items; }
          on() {}
        },
        Menu: { buildFromTemplate: (items) => items },
        globalShortcut: { register: (key, callback) => {
          assert.equal(typeof callback, "function");
          attempted.push(key);
          if (key !== available) return false;
          hotkey = callback;
          return true;
        } },
        dialog: { showErrorBox: (_, message) => assert.fail(message) },
      },
    }, { setInterval: (fn) => { poll = fn; } });
    loadWithMocks("preload.js", {
      electron: {
        ipcRenderer: { invoke },
        contextBridge: { exposeInMainWorld: (_, value) => { api = value; } },
      },
    });
    await new Promise(setImmediate);
    const initial = await api.getState();
    assert.deepEqual(initial.clips, []);
    assert.deepEqual(attempted, registrations);
    assert.equal(tooltip, label ? `ClipIt (${label})` : "ClipIt");
    assert.equal(menu[0].label, label ? `表示 (${label})` : "表示");
    if (label) assert.equal(initial.lastError, null);
    else {
      assert.match(initial.lastError, /トレイの「表示」/);
      assert.equal(visible, true);
    }

    text = "売上\t金額\r\nA\t42 🎉";
    poll();
    await new Promise(setImmediate);
    const textState = await api.getState();
    assert.equal(textState.clips[0].text, text);
    assert.equal(textState.clips[0].kind, "text");
    assert.equal(textState.latestCapture.id, textState.clips[0].id);
    assert.equal("internal" in textState.clips[0], false);
    assert.deepEqual(events.at(-1), ["clips:changed"]);

    if (hotkey) {
      hotkey();
      await new Promise(setImmediate);
      assert.equal(visible, true);
    }
    await api.paste(textState.clips[0].id);
    assert.equal(committedText, text);
    assert.equal(visible, false);

    png = Buffer.from("image content");
    text = "";
    poll();
    await new Promise(setImmediate);
    const imageState = await api.getState();
    const [image, previousText] = imageState.clips;
    assert.equal(image.kind, "image");
    assert.deepEqual(Object.keys(image).sort(), ["id", "kind", "pinned", "tags"]);
    assert.equal(await api.getImage(image.id), png.toString("base64"));
    assert.deepEqual(previousText, textState.clips[0]);
    assert.deepEqual(imageState.latestCapture, { id: image.id, version: textState.latestCapture.version + 1 });
  });
}
