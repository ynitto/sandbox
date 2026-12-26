"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const { EventEmitter } = require("node:events");
const { createRequire } = require("node:module");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { pathToFileURL, fileURLToPath } = require("node:url");
const { Store } = require("../src/store");

// The helper runs only on Windows and macOS. Pin a platform without it so that the
// expected helper calls are the same on every machine; single tests switch to win32.
Object.defineProperty(process, "platform", { value: "linux" });

function loadWithMocks(file, mocks, globals = {}) {
  const filename = require.resolve(`../src/${file}`);
  const localRequire = createRequire(filename);
  const module = { exports: {} };
  const run = vm.runInThisContext(
    `(function(require, module, __dirname, setInterval, setTimeout, clearTimeout) {\n${fs.readFileSync(filename, "utf8")}\n})`,
    { filename },
  );
  run((name) => mocks[name] ?? localRequire(name), module, path.dirname(filename), globals.setInterval, globals.setTimeout ?? setTimeout, globals.clearTimeout ?? clearTimeout);
}

for (const available of [true, false]) {
  const label = available ? "Ctrl+F7" : null;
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
    let panel;
    let editor;
    let poll;
    let api;
    let text = "";
    let png;
    let files = [];
    let written;
    const openedFiles = [];
    let visible = false;
    let committedText;
    let bounds;
    let tooltip;
    let menu;
    let hotkey;
    let cleanPaste;
    // Keys assigned in the settings, and keys another app holds.
    const actionKeys = new Map();
    const takenKeys = new Set();
    let inactiveShows = 0;
    const autoTimers = new Map();
    let helperError;
    let helperAvailable = false;
    let foreground = "42";
    const helperCalls = [];
    const opened = [];
    const attempted = [];
    const display = { id: 1, workArea: { x: 0, y: 0, width: 1200, height: 900 } };
    const secondary = { id: 2, workArea: { x: -1600, y: 40, width: 1600, height: 900 } };
    let secondaryConnected = false;
    const register = (channel, fn) => handlers.set(channel, fn);
    const invokeFrom = async (sender, channel, arg, senderFrame = sender.mainFrame) => {
      const response = await handlers.get(channel)({ sender, senderFrame }, arg);
      return structuredClone(response);
    };
    const invoke = (channel, arg) => invokeFrom(sender, channel, arg);
    class TestStore extends Store {
      addText(value) {
        const clip = super.addText(value);
        if (!available) clip.internal = { callback: () => {} };
        return clip;
      }
    }
    const ready = Promise.resolve();
    loadWithMocks("main.js", {
      "./helper": {
        // The helper exists only for the shortcut test, which switches it on.
        resolveHelperCommand: () => available ? {} : null,
        createHelperClient: () => ({ run: async (command, request) => {
          if (!helperAvailable) throw new Error("no helper");
          helperCalls.push([command, request]);
          if (helperError) throw helperError;
          return { "get-foreground": { window: foreground }, "clipboard-source": { app: "ms-teams.exe" } }[command] ?? {};
        } }),
      },
      "./devkitClient": { loadDevkit: () => ({ listCommands: () => [] }) },
      "./store": { Store: TestStore },
      electron: {
        app: {
          setName() {}, on() {}, quit() {}, getPath: () => dir, getVersion: () => "0.0.0",
          getAppPath: () => dir, whenReady: () => ready, requestSingleInstanceLock: () => true,
        },
        BrowserWindow: class extends EventEmitter {
          constructor(options) {
            super();
            if (options.frame === false) {
              panel = this;
              this.webContents = sender;
            } else {
              editor = this;
              this.webContents = { mainFrame: {}, on() {}, setWindowOpenHandler() {} };
            }
          }
          async loadFile() {}
          isFocused() { return false; }
          isVisible() { return panel === this ? visible : this.shown; }
          setBounds(next) { bounds = next; }
          getBounds() { return bounds ?? display.workArea; }
          show() {
            if (panel === this) visible = true;
            else this.shown = true;
          }
          showInactive() {
            inactiveShows++;
            visible = true;
          }
          hide() {
            if (panel === this) {
              if (!editor || editor.isDestroyed()) assert.equal(committedText, text);
              visible = false;
              this.emit("hide");
            } else this.shown = false;
          }
          isDestroyed() { return Boolean(this.destroyed); }
          close() { this.destroyed = true; this.shown = false; this.emit("closed"); }
        },
        screen: {
          on() {},
          getAllDisplays: () => secondaryConnected ? [display, secondary] : [display],
          getCursorScreenPoint: () => ({ x: 0, y: 0 }),
          getDisplayNearestPoint: ({ x }) => secondaryConnected && x < 0 ? secondary : display,
          getDisplayMatching: ({ x }) => secondaryConnected && x < 0 ? secondary : display,
        },
        clipboard: {
          has: async (type) => type === "text/uri-list" && files.length > 0,
          readText: async () => text,
          read: async () => files.length ? [{
            types: ["text/uri-list"],
            getType: async () => new Blob([files.map((file) => pathToFileURL(file).href).join("\r\n")]),
          }] : png ? [{
            types: ["image/png"],
            getType: async () => new Blob([png], { type: "image/png" }),
          }] : [],
          write: async (items) => {
            written = items;
            const plain = await items[0].getType("text/plain");
            committedText = plain ? await plain.text() : null;
          },
          writeText: async (value) => {
            await new Promise(setImmediate);
            assert.equal(typeof value, "string");
            committedText = value;
          },
        },
        ClipboardItem: class {
          constructor(items) { this.items = items; this.types = Object.keys(items); }
          async getType(type) { return this.items[type]; }
        },
        ipcMain: { handle: register },
        nativeImage: {
          createFromPath: (file) => ({
            isEmpty: () => false, toPNG: () => fs.existsSync(file) ? fs.readFileSync(file) : Buffer.alloc(0),
          }),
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
        globalShortcut: {
          register: (key, callback) => {
            assert.equal(typeof callback, "function");
            attempted.push(key);
            if (!available || takenKeys.has(key)) return false;
            if (key === "Control+F7") hotkey = callback;
            else if (key === "Control+F8") cleanPaste = callback;
            else actionKeys.set(key, callback);
            return true;
          },
          unregister: (key) => { actionKeys.delete(key); },
        },
        shell: {
          openExternal: async (url) => { opened.push(url); },
          openPath: async (file) => { openedFiles.push(["open", file]); return ""; },
          showItemInFolder: (file) => { openedFiles.push(["show", file]); },
        },
        dialog: { showErrorBox: (_, message) => assert.fail(message) },
      },
    }, {
      setInterval: (fn) => { poll = fn; },
      setTimeout: (fn, ms, ...args) => {
        if (ms !== 3000) return setTimeout(fn, ms, ...args);
        const id = Symbol("auto-hide");
        autoTimers.set(id, fn);
        return id;
      },
      clearTimeout: (id) => {
        if (typeof id === "symbol") autoTimers.delete(id);
        else clearTimeout(id);
      },
    });
    loadWithMocks("preload.js", {
      electron: {
        ipcRenderer: { invoke },
        contextBridge: { exposeInMainWorld: (_, value) => { api = value; } },
      },
    });
    await new Promise(setImmediate);
    const initial = await api.getState();
    assert.deepEqual(initial.clips, []);
    // Run from source on an OS without login items: the toggle is shown disabled and cannot be saved.
    assert.deepEqual(await api.getAutoLaunch(), { available: false, enabled: false, reason: "この OS では使えません" });
    assert.match((await api.saveAutoLaunch(true)).error, /この OS では使えません/);
    assert.deepEqual(attempted, ["Control+F7", "Control+F8"]);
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
    assert.deepEqual(Object.keys(image).sort(), ["copiedAt", "id", "kind", "pinned", "tags"]);
    assert.equal(await api.getImage(image.id), png.toString("base64"));
    assert.deepEqual(previousText, textState.clips[0]);
    assert.deepEqual(imageState.latestCapture, { id: image.id, version: textState.latestCapture.version + 1 });

    if (available) await t.test("annotation returns safely to history or paints its own original", async () => {
      await api.annotate(image.id);
      assert.equal(editor.isVisible(), true);
      assert.equal(visible, false);
      const first = editor.webContents;
      assert.deepEqual(await invokeFrom(first, "annotation:load"), { png: png.toString("base64") });
      assert.equal((await invoke("annotation:paint", { id: image.id })).ok, false);
      assert.equal((await invokeFrom(first, "annotation:paint", {}, {})).ok, false);
      await invokeFrom(first, "annotation:paint", { id: previousText.id });
      await new Promise(setImmediate);
      assert.equal(visible, true);
      assert.deepEqual(events.at(-2), ["panel:paint", image.id]);

      await api.annotate(image.id);
      const next = editor.webContents;
      assert.notEqual(next, first);
      assert.equal((await invokeFrom(first, "annotation:paint")).ok, false);
      await invokeFrom(next, "annotation:cancel");
      await new Promise(setImmediate);
      assert.equal(visible, true);
      assert.deepEqual(events.at(-2), ["panel:shown", false]);
      assert.deepEqual((await api.getState()).clips, imageState.clips);
    });

    if (available) await t.test("copying two image cards writes PNG only and does not affect clips or the panel", async () => {
      // nativeImage is mocked; a PNG header with matching dimensions is enough for the IPC test.
      const composed = Buffer.alloc(33);
      Buffer.from("89504e470d0a1a0a0000000d49484452", "hex").copy(composed);
      composed.writeUInt32BE(4, 16);
      composed.writeUInt32BE(4, 20);
      const original = png;
      const secondSource = Buffer.from(composed);
      secondSource[32] = 1;
      const second = await api.addImage(secondSource.toString("base64"));
      const before = (await api.getState()).clips;
      const ids = [second.id, image.id];
      const payload = composed.toString("base64");
      for (const badIds of [[image.id], [image.id, image.id], [image.id, previousText.id], [image.id, "missing"]]) {
        assert.equal((await api.copyImagePair(badIds, payload)).ok, false);
      }
      assert.equal((await api.copyImagePair(ids, "AAAA")).ok, false);
      const tooWide = Buffer.from(composed);
      tooWide.writeUInt32BE(4097, 16);
      assert.equal((await api.copyImagePair(ids, tooWide.toString("base64"))).ok, false);
      assert.equal((await invokeFrom({ mainFrame: {} }, "clips:copy-image-pair", { ids, pngBase64: payload })).ok, false);
      assert.equal(await api.copyImagePair(ids, payload), undefined);
      assert.deepEqual(written[0].types, ["image/png"]);
      png = Buffer.from(await (await written[0].getType("image/png")).arrayBuffer());
      assert.deepEqual(png, composed);
      poll();
      await new Promise(setImmediate);
      assert.deepEqual((await api.getState()).clips, before);
      assert.equal(await api.getImage(image.id), original.toString("base64"));
      assert.equal(await api.getImage(second.id), secondSource.toString("base64"));
      assert.equal(visible, true);
    });

    if (available) await t.test("cleaning and prompts add their result and keep the original", async () => {
      const prompt = { text: "以下を調べて", position: "before" };
      for (const [options, expected] of [
        [{ cleaner: "auto" }, "売上\t金額\r\nA\t42"],
        [{ cleaner: "checklist" }, "- [ ] 売上\t金額\r\n- [ ] A\t42 🎉"],
        [{ prompt }, "以下を調べて\r\n\r\n売上\t金額\r\nA\t42 🎉"],
      ]) {
        visible = true;
        text = expected; // hide() checks that this reached the clipboard.
        const { id } = await api.paste(previousText.id, options);
        assert.equal(committedText, expected);
        assert.equal(visible, true); // There is no window to paste into, so show the result.
        const [newest, ...others] = (await api.getState()).clips;
        assert.deepEqual([newest.id, newest.text], [id, expected]);
        assert.ok(others.some(({ text: kept }) => kept === previousText.text));
        assert.equal(await api.editText(previousText.text, options), expected);
      }
      await api.savePrompts([prompt]);
      const state = await api.getState();
      assert.deepEqual(state.prompts, [prompt]);
      assert.equal((await api.savePrompts([{ text: "", position: "before" }])).ok, false);
      visible = true;
      text = "";
    });

    if (available) await t.test("several texts are pasted together in the given order", async () => {
      const first = await api.addText("## **一**");
      const second = await api.addText("二");
      const prompt = { text: "比べて", position: "before" };
      for (const [options, expected] of [
        [{}, "二\n\n## **一**"],
        [{ cleaner: "auto", prompt }, "比べて\n\n二\n\n## 一"],
      ]) {
        visible = true;
        text = expected;
        const { id } = await api.paste(first.id, { ...options, ids: [second.id, first.id] });
        assert.equal(committedText, expected);
        assert.equal((await api.getState()).clips[0].id, id);
      }
      assert.match((await api.paste(first.id, { ids: [first.id, image.id] })).error, /テキストだけ/);
    });

    if (available) await t.test("the clipboard mode is saved and used at automatic and manual show", async () => {
      const originalOnCopy = (await api.getState()).onCopy;
      const settle = () => new Promise((resolve) => setTimeout(resolve, 25));
      assert.equal(await api.getHistoryMode(), "normal");
      assert.equal(await api.saveHistoryMode("minimal"), "minimal");
      assert.equal(new Store(path.join(dir, "data")).historyMode, "minimal");
      assert.equal((await api.saveHistoryMode("other")).ok, false);

      const originalInactiveShows = inactiveShows;
      await api.saveOnCopy("show");
      visible = false;
      text = "最小で自動表示";
      poll();
      await settle();
      assert.equal(visible, true);
      assert.deepEqual([bounds.width, bounds.height], [520, 188]);
      await api.setExpanded("expanded");
      assert.deepEqual([bounds.width, bounds.height], [1100, 408]);
      assert.equal(await api.getHistoryMode(), "minimal");

      visible = false;
      hotkey();
      await settle();
      assert.deepEqual([bounds.width, bounds.height], [520, 188]);
      assert.equal(await api.saveHistoryMode("normal"), "normal");
      await api.saveOnCopy(originalOnCopy);
      visible = false;
      hotkey();
      await settle();
      assert.deepEqual([bounds.width, bounds.height], [1100, 224]);
      inactiveShows = originalInactiveShows;
    });

    if (available) await t.test("only web links are opened", async () => {
      const link = await api.addText(" https://example.com/a?b=1 ");
      await api.openLink(link.id);
      assert.deepEqual(opened, ["https://example.com/a?b=1"]);
      for (const value of ["file:///etc/passwd", "javascript:alert(1)", "ただの文"]) {
        const clip = await api.addText(value);
        assert.equal((await api.openLink(clip.id)).ok, false);
      }
      assert.equal(opened.length, 1);
    });

    if (available) await t.test("copied files are listed, pasted in the form the target takes and never run", async () => {
      const report = path.join(dir, "報告.json");
      const program = path.join(dir, "setup.exe");
      fs.writeFileSync(report, "{\"件数\":3}\n");
      fs.writeFileSync(program, "MZ");
      files = [report];
      poll();
      await new Promise(setImmediate);
      const [copied] = (await api.getState()).clips;
      assert.deepEqual([copied.kind, copied.path, copied.fileType], ["file", report, "text"]);

      const originalIds = (await api.getState()).clips.map((clip) => clip.id);
      visible = true;
      await api.copyFileName(copied.id);
      assert.equal(committedText, "報告.json");
      assert.equal(visible, true);
      assert.deepEqual(openedFiles, []);
      files = [];
      text = committedText;
      poll();
      await new Promise(setImmediate);
      assert.deepEqual((await api.getState()).clips.map((clip) => clip.id), originalIds);

      const contents = await api.readFile(copied.id);
      assert.match((await api.copyFileName(contents.id)).error, /ファイルのコピーが見つかりません/);
      assert.equal(committedText, "報告.json");
      assert.equal(contents.text, "{\"件数\":3}\n");
      await api.openFile(copied.id);
      assert.equal(await api.getImagePath(copied.id), report.includes(" ") ? `"${report}"` : report);

      // A folder takes the file and a text field its contents.
      visible = true;
      text = "{\"件数\":3}\n"; // hide() checks that this reached the clipboard.
      await api.paste(copied.id);
      assert.deepEqual(written[0].types, ["text/uri-list", "text/plain"]);
      assert.equal(await (await written[0].getType("text/uri-list")).text(), pathToFileURL(report).href + "\r\n");
      poll();
      await new Promise(setImmediate);
      assert.equal((await api.getState()).clips[0].id, contents.id);

      files = [program];
      poll();
      await new Promise(setImmediate);
      const [exe] = (await api.getState()).clips;
      assert.equal(exe.fileType, "program");
      assert.match((await api.openFile(exe.id)).error, /プログラムは開きません/);
      await api.showFile(exe.id);
      assert.deepEqual(openedFiles, [["open", report], ["show", program]]);
      assert.match((await api.readFile(exe.id)).error, /テキストファイルだけ/);

      files = [report, program];
      poll();
      await new Promise(setImmediate);
      const [list] = (await api.getState()).clips;
      assert.deepEqual([list.kind, list.text], ["text", `${report}\n${program}`]);
      // The list pastes as the same text, or as the files themselves into a folder.
      files = [];
      visible = true;
      text = list.text;
      await api.paste(list.id);
      assert.equal(await (await written[0].getType("text/uri-list")).text(),
        [report, program].map((file) => pathToFileURL(file).href).join("\r\n") + "\r\n");
      const missing = await api.addText(`${report}\n${path.join(dir, "消えた.txt")}`);
      written = undefined;
      visible = true;
      text = missing.text;
      await api.paste(missing.id);
      assert.equal(written, undefined);
      assert.equal(committedText, missing.text);
      visible = true;
      text = "";
    });

    if (available) await t.test("the folder action opens a directory but not a replaced path or an app bundle", async () => {
      const folder = path.join(dir, "資料 フォルダ");
      const bundle = path.join(dir, "Sample.app");
      fs.mkdirSync(folder);
      fs.mkdirSync(bundle);
      const captureFile = async (file) => {
        files = [file];
        poll();
        await new Promise(setImmediate);
        return (await api.getState()).clips[0];
      };
      try {
        const folderClip = await captureFile(folder);
        assert.equal(folderClip.fileType, "folder");
        const originalCount = openedFiles.length;
        assert.equal(await api.openFolder(folderClip.id), undefined);
        assert.deepEqual(openedFiles.slice(originalCount), [["open", fs.realpathSync(folder)]]);

        fs.rmdirSync(folder);
        assert.match((await api.openFolder(folderClip.id)).error, /フォルダが見つかりません/);
        fs.writeFileSync(folder, "普通のテキスト");
        assert.match((await api.openFolder(folderClip.id)).error, /フォルダではなくなりました/);
        const bundleClip = await captureFile(bundle);
        assert.match((await api.openFolder(bundleClip.id)).error, /プログラムは開きません/);
        const textFile = (await api.getState()).clips.find(({ kind, fileType }) => kind === "file" && fileType === "text");
        assert.ok(textFile);
        assert.match((await api.openFolder(textFile.id)).error, /フォルダのコピーを選んでください/);
        assert.equal(openedFiles.length, originalCount + 1);
      } finally {
        files = [];
        text = "";
      }
    });

    if (available) await t.test("images, links and tables also go on the clipboard in the form documents read", async () => {
      const form = async (type) => written[0].types.includes(type) ? (await written[0].getType(type)).text() : null;
      // An image pastes as the image, or into a folder as a PNG file named for when it was copied.
      visible = true;
      text = null;
      await api.paste(image.id);
      assert.deepEqual(written[0].types, ["text/uri-list", "image/png"]);
      const [file] = (await form("text/uri-list")).trim().split("\r\n").map((uri) => fileURLToPath(uri));
      assert.match(path.basename(file), /^clipit-\d{8}-\d{6}\.png$/);
      assert.equal(fs.readFileSync(file).toString(), "image content");

      const link = await api.addText("https://example.com/a?b=1&c=2");
      visible = true;
      text = link.text;
      await api.paste(link.id);
      assert.equal(await form("text/html"), '<a href="https://example.com/a?b=1&amp;c=2">https://example.com/a?b=1&amp;c=2</a>');

      const csv = await api.addText("名前,点\n山田,90\n");
      visible = true;
      text = csv.text;
      await api.paste(csv.id);
      assert.equal(await form("text/html"), "<table><tr><td>名前</td><td>点</td></tr><tr><td>山田</td><td>90</td></tr></table>");
      assert.equal(committedText, csv.text);

      // Ordinary prose stays plain text.
      const prose = await api.addText("はい, そうです\nまた, 明日");
      written = undefined;
      visible = true;
      text = prose.text;
      await api.paste(prose.id);
      assert.equal(written, undefined);
      visible = true;
      text = "";
    });

    if (available) await t.test("Ctrl+F8 cleans and pastes the current copy without opening the panel", async () => {
      visible = false;
      helperAvailable = true;
      text = "## **概要**";
      await cleanPaste();
      assert.equal(committedText, "## 概要");
      assert.deepEqual(helperCalls, [["get-foreground", {}], ["paste", { window: "42" }]]);
      assert.equal(visible, false);
      assert.deepEqual((await api.getState()).clips.slice(0, 2).map((clip) => clip.text), ["## 概要", "## **概要**"]);

      // Text that needs no cleaning is pasted without being written again.
      text = "そのまま";
      await cleanPaste();
      assert.equal(committedText, "## 概要");
      assert.equal(helperCalls.length, 4);

      helperError = new Error("失敗");
      await cleanPaste();
      assert.equal(visible, true);
      assert.match((await api.getState()).notice, /Ctrl\+V .*失敗/);
      helperAvailable = false;
    });

    if (available) await t.test("Ctrl+F8 pastes queued texts one at a time, then stops", async () => {
      const press = async () => { await cleanPaste(); await new Promise(setImmediate); };
      helperAvailable = true;
      helperError = undefined;
      const row = await api.addText("山田\t東京\r\n090");
      visible = false;
      await api.pasteInOrder([row.id]);
      assert.equal(committedText, "山田");
      text = committedText; // The fake clipboard does not read back what was written.
      await press();
      assert.equal(committedText, "東京");
      text = committedText;
      await press();
      assert.equal(committedText, "090");
      text = committedText;
      const calls = helperCalls.length;
      await press();
      assert.equal(helperCalls.length, calls);
      assert.equal(visible, true);
      assert.match((await api.getState()).notice, /終わっています/);

      // Copying something else cancels the queue.
      visible = false;
      await api.pasteInOrder([row.id]);
      text = "別の**内容**";
      await press();
      assert.equal(committedText, "別の内容");
      const single = await api.addText("一つ");
      assert.match((await api.pasteInOrder([single.id])).error, /2件以上/);
      helperAvailable = false;
    });

    if (available) await t.test("the source application is recorded, and a short name pins its copy", async () => {
      const platform = Object.getOwnPropertyDescriptor(process, "platform");
      helperAvailable = true;
      foreground = null; // Leave the paste target of the other tests alone.
      Object.defineProperty(process, "platform", { ...platform, value: "win32" });
      try {
        text = "Teams でコピー";
        poll();
        await new Promise((resolve) => setTimeout(resolve, 20));
      } finally {
        Object.defineProperty(process, "platform", platform);
        foreground = "42";
        helperAvailable = false;
      }
      const [clip] = (await api.getState()).clips;
      assert.equal(clip.text, text);
      assert.equal(clip.source, "Teams");
      const updated = async (changes) => {
        await api.updateClip(clip.id, changes);
        return (await api.getState()).clips.find(({ id }) => id === clip.id);
      };
      assert.equal((await updated({ tags: ["仕事"] })).pinned, false);
      const named = await updated({ tags: ["仕事", " ；addr"] });
      assert.deepEqual([named.tags, named.pinned], [["仕事", ";addr"], true]);
      assert.equal((await updated({ pinned: false })).pinned, false);
      assert.equal((await updated({ tags: [";addr"] })).pinned, false);
      assert.equal("source" in await api.addText(clip.text), false);
    });

    if (available) await t.test("masked text is shown, not pasted at once", async () => {
      visible = true;
      const a = await api.addText("a@example.com");
      const b = await api.addText("b@example.com と a@example.com");
      const { id } = await api.paste(a.id, { ids: [a.id, b.id], cleaner: "mask" });
      assert.equal((await api.getState()).clips.find((clip) => clip.id === id).text, "[メール1]\n\n[メール2] と [メール1]");
      assert.equal(visible, true);
      const before = committedText;
      const plain = await api.addText("何もない");
      assert.match((await api.paste(plain.id, { cleaner: "mask" })).error, /見つかりません/);
      assert.equal(committedText, before);
      text = await api.getImagePath(image.id);
      assert.equal((await api.paste(image.id, { converted: text })).ok, undefined);
      assert.ok(committedText.includes(image.id + ".png"));
    });

    if (available) await t.test("Markdown code passes through format and clipboard IPC and joins the history", async () => {
      const fence = "`".repeat(3);
      const source = "  <sample>\n" + fence + "\n";
      const expected = "~~~\n" + source + "~~~";
      const { formats } = await api.listTools();
      assert.ok(formats.some(({ id }) => id === "markdown-code"));
      const formatted = await api.formatOutput(source, "markdown-code");
      assert.equal(formatted, expected);
      await api.copyOutput(formatted);
      assert.equal(committedText, expected);
      assert.equal((await api.getState()).clips[0].text, expected);

      // Clip card conversion uses the same public format and copy entry points.
      const format = "markdown-collapsible-code";
      assert.ok(formats.some(({ id }) => id === format));
      const folded = await api.formatOutput(source, format);
      const expectedFolded = "<details>\n\n<summary>ログ・コード</summary>\n\n" + expected + "\n\n</details>";
      assert.equal(folded, expectedFolded);
      await api.copyOutput(folded);
      assert.equal(committedText, expectedFolded);
      assert.ok((await api.getState()).clips.some((clip) => clip.text === expected));
    });

    if (available) await t.test("JSON string conversion copies only on request and keeps original clip", async () => {
      const original = '  "引用"\r\nC:\\work\n';
      const selected = await api.addText(original);
      const { formats } = await api.listTools();
      assert.ok(formats.some(({ id }) => id === "json-string"));
      const before = committedText;
      const output = await api.formatOutput(selected.text, "json-string");
      assert.equal(JSON.parse(output), original);
      assert.equal(committedText, before);
      await api.copyOutput(output);
      assert.equal(committedText, output);
      const { clips } = await api.getState();
      assert.equal(clips.find(({ id }) => id === selected.id).text, original);
    });

    if (available) await t.test("selected table transpose uses the format and clipboard IPC", async () => {
      const original = "id\tname\r\n00123\t山田";
      const selected = await api.addText(original);
      const { formats } = await api.listTools();
      assert.ok(formats.some(({ id }) => id === "transpose-tsv"));
      const expected = "id\t00123\r\nname\t山田";
      const output = await api.formatOutput(selected.text, "transpose-tsv");
      assert.equal(output, expected);
      await api.copyOutput(output);
      assert.equal(committedText, expected);
      const { clips } = await api.getState();
      assert.equal(clips[0].text, expected);
      assert.equal(clips.find(({ id }) => id === selected.id).text, original);
    });

    if (available) await t.test("selected table copies unique data rows without changing the original", async () => {
      const original = 'id\tname\r\n00123\t山田\r\n00123\t山田\r\n123\t山田';
      const selected = await api.addText(original);
      const { formats } = await api.listTools();
      assert.ok(formats.some(({ id }) => id === "unique-tsv"));
      const expected = "id\tname\r\n00123\t山田\r\n123\t山田";
      const output = await api.formatOutput(selected.text, "unique-tsv");
      assert.equal(output, expected);
      await api.copyOutput(output);
      assert.equal(committedText, expected);
      const { clips } = await api.getState();
      assert.equal(clips[0].text, expected);
      assert.equal(clips.find(({ id }) => id === selected.id).text, original);
    });

    if (available) await t.test("selected JSON Lines logs convert to TSV through clipboard IPC", async () => {
      const original = '{"id":9007199254740993,"ms":12.30}\n{"id":2,"ms":15}';
      const selected = await api.addText(original);
      const expected = "id\tms\r\n9007199254740993\t12.30\r\n2\t15";
      const output = await api.formatOutput(selected.text, "tsv");
      assert.equal(output, expected);
      await api.copyOutput(output);
      assert.equal(committedText, expected);
      const { clips } = await api.getState();
      assert.equal(clips.find(({ id }) => id === selected.id).text, original);
    });

    if (available) await t.test("selected table header copies just the first row without changing the original", async () => {
      const original = "id\tname\r\n00123\t山田";
      const selected = await api.addText(original);
      const { formats } = await api.listTools();
      assert.ok(formats.some(({ id }) => id === "header-tsv"));
      const output = await api.formatOutput(selected.text, "header-tsv");
      assert.equal(output, "id\tname");
      await api.copyOutput(output);
      assert.equal(committedText, "id\tname");
      assert.equal((await api.getState()).clips.find(({ id }) => id === selected.id).text, original);
    });

    if (available) await t.test("a copy can bring the panel forward or open its edit screen", async () => {
      const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
      const before = await api.getState();
      assert.equal(before.onCopy, "none");
      assert.deepEqual(before.shortcuts, {});
      visible = false;
      text = "そのまま";
      poll();
      await settle();
      assert.equal(visible, false);

      await api.saveOnCopy("show");
      text = "前面に";
      poll();
      await settle();
      assert.equal(visible, true);
      assert.equal(inactiveShows, 1);
      // A copy made while the panel is out lists it without showing it again.
      text = "もう一つ";
      poll();
      await settle();
      assert.equal(inactiveShows, 1);

      await api.saveOnCopy("edit");
      visible = false;
      text = "編集する";
      poll();
      await settle();
      assert.equal(visible, true);
      assert.deepEqual(events.at(-1), ["panel:action", { action: "edit", fromCopy: true }]);
      assert.equal((await api.getState()).onCopy, "edit");
      assert.match((await api.saveOnCopy("always")).error, /無効/);
      // ClipIt's own copies never count as copies made in another app.
      const actions = events.filter(([channel]) => channel === "panel:action").length;
      await api.copyOutput("ClipIt の結果");
      text = "ClipIt の結果";
      poll();
      await settle();
      assert.equal(events.filter(([channel]) => channel === "panel:action").length, actions);
      await api.saveOnCopy("none");
    });

    if (available) await t.test("only an untouched automatically opened list times out", async () => {
      const settle = () => new Promise(setImmediate);
      const copied = async (value) => { committedText = text = value; poll(); await settle(); };
      assert.equal((await api.getState()).autoHideSeconds, 0);
      assert.equal((await api.saveAutoHideSeconds(-1)).ok, false);
      await api.saveAutoHideSeconds(3);
      assert.equal(new Store(path.join(dir, "data")).autoHideSeconds, 3);
      await api.saveOnCopy("show");
      visible = false;
      await copied("自動表示");
      assert.equal(visible, true);
      const [timer] = autoTimers.keys();
      await copied("追加コピー");
      assert.deepEqual([...autoTimers.keys()], [timer]);
      const expire = autoTimers.get(timer);
      autoTimers.delete(timer);
      expire();
      assert.equal(visible, false);

      await copied("一覧を操作");
      assert.equal(autoTimers.size, 1);
      await api.cancelAutoHide();
      assert.equal(autoTimers.size, 0);
      assert.equal(visible, true);
      visible = false;

      hotkey();
      await settle();
      await copied("手動ウィンドウ");
      assert.equal(autoTimers.size, 0);
      assert.equal(visible, true);
      visible = false;

      await api.saveOnCopy("edit");
      await copied("自動編集");
      assert.equal(visible, true);
      assert.equal(autoTimers.size, 0);
      assert.deepEqual(events.at(-1), ["panel:action", { action: "edit", fromCopy: true }]);
      await api.saveOnCopy("show");
      await api.saveAutoHideSeconds(0);
      visible = false;
      await copied("自動非表示なし");
      assert.equal(visible, true);
      assert.equal(autoTimers.size, 0);
      await api.saveOnCopy("none");
    });

    if (available) await t.test("keys assigned to convert, generate and edit work from any app", async () => {
      await api.saveShortcut("edit", "Control+Shift+E");
      assert.deepEqual((await api.getState()).shortcuts, { edit: "Control+Shift+E" });
      visible = false;
      actionKeys.get("Control+Shift+E")();
      await new Promise((resolve) => setTimeout(resolve, 20));
      assert.equal(visible, true);
      assert.deepEqual(events.at(-1), ["panel:action", { action: "edit", fromCopy: false }]);

      assert.match((await api.saveShortcut("convert", "Control+Shift+E")).error, /割り当て済み/);
      assert.match((await api.saveShortcut("convert", "Control+F7")).error, /使えません/);
      assert.match((await api.saveShortcut("print", "F9")).error, /操作/);
      takenKeys.add("Alt+G");
      assert.match((await api.saveShortcut("generate", "Alt+G")).error, /ほかのアプリ/);
      assert.deepEqual((await api.getState()).shortcuts, { edit: "Control+Shift+E" });
      assert.deepEqual([...actionKeys.keys()], ["Control+Shift+E"]);

      // While a key is being recorded, the assigned keys reach the settings screen instead.
      await api.pauseShortcuts(true);
      assert.equal(actionKeys.size, 0);
      await api.saveShortcut("generate", "F9");
      assert.equal(actionKeys.size, 0);
      await api.pauseShortcuts(false);
      assert.deepEqual([...actionKeys.keys()].sort(), ["Control+Shift+E", "F9"]);

      await api.saveShortcut("edit", null);
      assert.deepEqual((await api.getState()).shortcuts, { generate: "F9" });
      assert.deepEqual([...actionKeys.keys()], ["F9"]);
    });

    if (available) await t.test("blank-line cleanup is offered for manual use and works through auto paste", async () => {
      helperAvailable = true;
      helperError = undefined;
      const original = "先頭\r\n\r\n  末尾";
      const clip = await api.addText(original);
      const { cleaners } = await api.listTools();
      assert.ok(cleaners.some(({ id, label }) => id === "blank-lines" && label === "空行を取り除く"));
      assert.equal(await api.editText(original, { cleaner: "blank-lines" }), "先頭\r\n  末尾");
      await api.paste(clip.id, { cleaner: "blank-lines" });
      assert.equal(committedText, "先頭\r\n  末尾");
      assert.ok((await api.getState()).clips.some(({ id, text }) => id === clip.id && text === original));

      visible = false;
      text = "行A\n \n\n行B";
      await cleanPaste();
      assert.equal(committedText, "行A\n行B");
      assert.equal(visible, false);
      helperAvailable = false;
    });

    if (available) await t.test("dragged shelf position returns after hiding, resizing and unplugging a display", async () => {
      const settle = () => new Promise((resolve) => setTimeout(resolve, 25));
      const normal = { x: -1540, y: 135, width: 1100, height: 224 };
      const disk = () => new Store(path.join(dir, "data")).panelPosition;
      assert.equal(disk(), null);
      secondaryConnected = true;
      visible = true;
      // The native drag emits will-move. Simulate slightly different final OS bounds.
      panel.emit("will-move", {}, { ...normal, x: -1538 });
      panel.setBounds(normal);
      text = committedText;
      await api.hide();
      assert.deepEqual(disk(), { x: -1540, y: 135, displayId: 2 });

      hotkey(); // The pointer is on the other screen, but the stored position wins.
      await settle();
      assert.equal(visible, true);
      assert.deepEqual(bounds, normal);
      await api.saveHistoryMode("minimal");
      await api.setExpanded("minimal");
      assert.deepEqual(bounds, { ...normal, width: 520, height: 188 });
      await api.hide();
      await api.saveOnCopy("show");
      text = "ドラッグ位置に自動表示";
      poll();
      await settle();
      assert.equal(visible, true);
      assert.deepEqual(bounds, { ...normal, width: 520, height: 188 });
      text = committedText;
      await api.hide();
      secondaryConnected = false;
      hotkey();
      await settle();
      assert.equal(visible, true);
      assert.deepEqual(bounds, { x: 0, y: 135, width: 520, height: 188 });
      assert.deepEqual(disk(), { x: -1540, y: 135, displayId: 2 });
    });
  });
}
