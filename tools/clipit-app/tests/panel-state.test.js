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

for (const withInternalMetadata of [false, true]) {
  test(`external text and image reach state:get${withInternalMetadata ? " even with uncloneable internal metadata" : ""}`, async (t) => {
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
          hide() { assert.equal(committedText, text); visible = false; }
          isDestroyed() { return false; }
        },
        screen: { on() {} },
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
        Tray: class { setToolTip() {} setContextMenu() {} on() {} },
        Menu: { buildFromTemplate: () => ({}) },
        globalShortcut: { register: () => true },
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
    assert.deepEqual((await api.getState()).clips, []);

    text = "売上\t金額\r\nA\t42 🎉";
    poll();
    await new Promise(setImmediate);
    const textState = await api.getState();
    assert.equal(textState.clips[0].text, text);
    assert.equal(textState.clips[0].kind, "text");
    assert.equal(textState.latestCapture.id, textState.clips[0].id);
    assert.equal("internal" in textState.clips[0], false);
    assert.deepEqual(events.at(-1), ["clips:changed"]);

    visible = true;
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
