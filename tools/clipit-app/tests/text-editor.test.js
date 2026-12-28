"use strict";

const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const { createRequire } = require("node:module");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const { usesTextWindow } = require("../src/text-editor");
const { annotationBounds } = require("../src/panel-layout");

test("only ordinary text moves to the dedicated editor", () => {
  const text = (text, html) => usesTextWindow({ kind: "text", text, html });
  for (const input of ["こんにちは、世界", "hello, world", "first line\nsecond line", "# Heading\n\nBody", "123", "https://example.com/a", "[link](https://example.com)"]) {
    assert.equal(text(input), true, input);
  }
  assert.equal(text("copied paragraph", "<p>copied paragraph</p>"), true);
  for (const input of ["A\tB\r\n1\t2", 'A,B\n"1,2",3', "| A | B |\n| --- | --- |", "2^3", "1\n2", "[1,2]", '{"a":1}', ""]) {
    assert.equal(text(input), false, input);
  }
  assert.equal(text("table cells", "<TABLE class='x'><tr><td>table cells</td></tr></TABLE>"), false);
  assert.equal(usesTextWindow({ kind: "image" }), false);
});

test("TSV with an empty first or last cell stays on the panel", () => {
  for (const text of ["\tName\nA\tB", "A\tB\nC\t", "\uFEFF\tName\r\nA\tB\r\n"]) {
    assert.equal(usesTextWindow({ kind: "text", text }), false, JSON.stringify(text));
  }
});

test("panel IPC opens a private centered text window, leaves the source alone, and restores the shelf", async (t) => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), "clipit-text-editor-"));
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }));
  const handlers = new Map();
  const windows = [];
  const writes = [];
  const registeredKeys = new Map();
  const app = Object.assign(new EventEmitter(), {
    setName() {}, requestSingleInstanceLock: () => true, whenReady: () => Promise.resolve(),
    getPath: () => directory, getAppPath: () => directory, getVersion: () => "0.0.0", quit() {},
  });
  const workArea = { x: -800, y: 40, width: 1800, height: 980 };
  const screen = Object.assign(new EventEmitter(), {
    getAllDisplays: () => [{ id: 1, workArea }],
    getDisplayMatching: () => ({ id: 1, workArea }),
    getDisplayNearestPoint: () => ({ id: 1, workArea }),
    getCursorScreenPoint: () => ({}),
  });
  class Window extends EventEmitter {
    constructor(options) {
      super();
      this.options = options;
      this.webContents = Object.assign(new EventEmitter(), {
        mainFrame: {}, send() {}, setWindowOpenHandler: (handler) => { this.handleOpen = handler; },
      });
      windows.push(this);
    }
    loadFile(page, options) { this.page = page; this.loadOptions = options; }
    getBounds() { return this.bounds ?? {}; }
    setBounds(bounds) { this.bounds = bounds; }
    show() { this.visible = true; }
    hide() { this.visible = false; }
    isVisible() { return this.visible === true; }
    isDestroyed() { return this.destroyed === true; }
    isFocused() { return this.visible === true; }
    focus() { this.focused = true; }
    close() { this.destroyed = true; this.emit("closed"); }
  }
  class Tray extends EventEmitter {
    setToolTip() {}
    setContextMenu() {}
  }
  const electron = {
    app, screen, BrowserWindow: Window, Tray, Menu: { buildFromTemplate() {} },
    ipcMain: { handle: (name, handler) => handlers.set(name, handler) },
    nativeImage: { createFromPath() {} },
    dialog: { showErrorBox(_title, error) { assert.fail(error); } },
    globalShortcut: {
      register(key, handler) { registeredKeys.set(key, handler); return true; },
      unregister(key) { registeredKeys.delete(key); },
    },
  };
  const sourcePath = require.resolve("../src/main");
  const importModule = createRequire(sourcePath);
  vm.runInNewContext(fs.readFileSync(sourcePath, "utf8"), {
    require(name) {
      if (name === "electron") return electron;
      if (name === "./devkitClient") return { loadDevkit() {} };
      if (name === "./clipboard-capture") return {
        createClipboardCapture: () => ({
          async capture() {},
          async write(text) { writes.push(text); },
        }),
      };
      return importModule(name);
    },
    __dirname: path.dirname(sourcePath), process, Buffer, setImmediate, setTimeout, clearTimeout,
    setInterval() {},
  }, { filename: sourcePath });
  const tick = () => new Promise((resolve) => setImmediate(resolve));
  await tick();
  const [panel] = windows;
  const invoke = (name, window, input, senderFrame = window.webContents.mainFrame) =>
    handlers.get(name)({ sender: window.webContents, senderFrame }, input);
  await registeredKeys.get("Control+F7")();
  await tick();
  assert.equal(panel.isVisible(), true);
  await invoke("panel:expanded", panel, { value: "minimal" });
  const originalBounds = panel.getBounds();
  const original = await invoke("clips:add-text", panel, { text: "最初\n\n次の行" });
  const table = await invoke("clips:add-text", panel, { text: "Name\tValue\nA\t2" });
  assert.equal(await invoke("clips:edit-text", panel, { id: table.id }), false);
  assert.equal(windows.length, 1);
  assert.equal(await invoke("clips:edit-text", panel, { id: original.id }), true);
  const editor = windows[1];
  assert.equal(editor.options.webPreferences.sandbox, true);
  assert.equal(editor.options.webPreferences.nodeIntegration, false);
  assert.deepEqual(editor.getBounds(), {});
  for (const [field, expected] of Object.entries(annotationBounds(workArea))) {
    assert.equal(editor.options[field], expected, field);
  }
  assert.equal(editor.loadOptions.query.editor, "text");
  assert.equal(editor.isVisible(), true);
  assert.equal(panel.isVisible(), false);
  assert.equal(writes.length, 0);
  const loaded = await invoke("text-editor:load", editor);
  assert.equal(loaded.text, original.text);
  const menu = await invoke("tools:list", panel);
  for (const id of ["reflow", "emoji", "bullets", "spaces", "decorative-rules", "gutter", "duplicate-prose", "tracking", "auto"]) {
    assert.ok(loaded.cleaners.some((item) => item.id === id), id);
    assert.ok(menu.cleaners.some((item) => item.id === id), id);
  }
  const wrapped = "説明の途中で\n改行された。✨";
  assert.equal(await invoke("text:edit", editor, { text: wrapped, cleaner: "reflow" }), "説明の途中で改行された。✨");
  assert.equal(await invoke("text:edit", editor, { text: wrapped, cleaner: "emoji" }), "説明の途中で\n改行された。");
  assert.equal(await invoke("text:edit", editor, { text: wrapped, cleaner: "auto" }), "説明の途中で改行された。");
  assert.equal(await invoke("text:edit", editor, { text: "• 一つ\n・次", cleaner: "bullets" }), "- 一つ\n- 次");
  assert.equal(await invoke("text:edit", editor, { text: "日 本 語  文", cleaner: "spaces" }), "日本語文");
  assert.equal(await invoke("text:edit", editor, { text: "前\n──────\n後", cleaner: "decorative-rules" }), "前\n後");
  assert.equal(await invoke("text:edit", editor, { text: "12 | const x=1;\n13 | return x;", cleaner: "gutter" }), "const x=1;\nreturn x;");
  assert.equal(await invoke("text:edit", editor, { text: "説明\n説明", cleaner: "duplicate-prose" }), "説明");
  assert.equal(await invoke("text:edit", editor, { text: "資料 https://example.com/?utm_source=x", cleaner: "tracking" }), "資料 https://example.com/");
  assert.equal(writes.length, 0);
  assert.equal((await invoke("text-editor:load", panel)).ok, false);
  assert.equal((await invoke("text-editor:load", editor, undefined, {})).ok, false);
  for (const channel of ["state:get", "clips:delete", "clips:paste", "tools:run", "settings:on-copy"]) {
    assert.equal((await invoke(channel, editor)).ok, false, channel);
  }
  const draft = "編集後\n次の行";
  await invoke("tools:copy", editor, { text: draft });
  await invoke("text-editor:add-note", editor, { text: draft });
  assert.deepEqual(writes, [draft]);
  assert.equal(editor.isVisible(), true);
  await invoke("text-editor:close", editor);
  await tick();
  assert.equal(panel.isVisible(), true);
  assert.deepEqual(panel.getBounds(), originalBounds);
  const state = JSON.parse(await invoke("state:get", panel));
  assert.equal(state.clips[0].text, draft);
  assert.equal(state.clips.find(({ id }) => id === original.id).text, original.text);
  assert.equal(state.notes.at(-1).text, draft);
});
