"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { createClipboardCapture } = require("../src/clipboard-capture");

function bitmap(data) {
  return { isEmpty: () => false, getSize: () => ({ width: 512, height: 512 }),
    toBitmap: () => data, toPNG: () => data };
}

class ClipboardItem {
  constructor(items) { this.items = items; this.types = Object.keys(items); }
  async getType(type) { return this.items[type]; }
}

function imageItem(data, type = "image/png") {
  return new ClipboardItem({ [type]: new Blob([data], { type }) });
}

function fixture() {
  const clips = [];
  const store = {
    addText: (data, html) => { const clip = { kind: "text", data, ...(html && { html }) }; clips.unshift(clip); return clip; },
    addImage: (data) => { const clip = { kind: "image", data }; clips.unshift(clip); return clip; },
  };
  const clipboard = { readText: async () => "", read: async () => [], has: async () => false };
  const nativeImage = { createFromBuffer: bitmap };
  return { clipboard, clips, capture: createClipboardCapture(clipboard, store, { nativeImage, ClipboardItem }), store };
}

test("awaits external text and does not read mixed clipboard image data when text exists", async () => {
  const { capture, clipboard, clips } = fixture();
  clipboard.readText = async () => "外部アプリからコピー";
  clipboard.read = async () => { assert.fail("image data should not be read"); };
  assert.equal((await capture.capture()).data, "外部アプリからコピー");
  assert.equal(await capture.capture(), null);
  assert.equal(clips.length, 1);
});

test("image-only clipboard data is captured even if reading text fails", async () => {
  const { capture, clipboard } = fixture();
  clipboard.readText = async () => { throw new Error("no text handle"); };
  clipboard.read = async () => [imageItem("image", "image/jpeg")];
  assert.deepEqual(await capture.capture(), { kind: "image", data: Buffer.from("image") });
});

test("changes outside the old fingerprint sample ranges still create a new image entry", async () => {
  const { capture, clipboard } = fixture();
  const before = Buffer.alloc(512 * 512 * 4);
  const after = Buffer.from(before);
  after[64 * 1024] = 255;
  let data = before;
  clipboard.read = async () => [imageItem(data)];
  assert.equal((await capture.capture()).kind, "image");
  assert.equal(await capture.capture(), null);
  data = after;
  assert.equal((await capture.capture()).kind, "image");
});

test("pending async writes and normalized CRLF results do not enter history again", async () => {
  const { capture, clipboard, clips } = fixture();
  clipboard.writeText = async (text) => {
    clipboard.readText = async () => text.replaceAll("\n", "\r\n");
    await new Promise(setImmediate);
  };
  const textWrite = capture.write("result\n");
  assert.equal(await capture.capture(), null);
  await textWrite;

  clipboard.write = async (items) => {
    assert.equal(items.length, 1);
    assert.deepEqual(items[0].types, ["image/png"]);
    const blob = await items[0].getType("image/png");
    assert.equal(blob.type, "image/png");
    assert.equal(await blob.text(), "annotated");
    clipboard.readText = async () => "";
    clipboard.read = async () => items;
    await new Promise(setImmediate);
  };
  const imageWrite = capture.write(null, bitmap(Buffer.from("annotated")));
  assert.equal(await capture.capture(), null);
  await imageWrite;
  assert.deepEqual(clips, []);
});

test("copies marked as private are never saved, and the next ordinary copy is", async () => {
  for (const format of ["ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory",
    "Clipboard Viewer Ignore", "org.nspasteboard.ConcealedType"]) {
    const { capture, clipboard, clips } = fixture();
    let secret = true;
    clipboard.has = async (type) => secret && type.includes(`"${format}"`);
    clipboard.readText = async () => "password";
    assert.equal(await capture.capture(), null);
    assert.equal(await capture.readText(), "");
    clipboard.readText = async () => "";
    clipboard.read = async () => [imageItem("secret image")];
    assert.equal(await capture.capture(), null);
    assert.deepEqual(clips, []);
    secret = false;
    clipboard.readText = async () => "password";
    assert.equal((await capture.capture()).data, "password");
    assert.equal(await capture.readText(), "password");
  }
});

test("formatting is kept only when it carries structure, and is written with its plain text", async () => {
  const { capture, clipboard, clips } = fixture();
  let page = "<style>b{}</style><!--StartFragment--><h1>題</h1><img src=\"data:image/png;base64,AAAA\" onerror=\"x()\">";
  clipboard.has = async (type) => type === "text/html";
  clipboard.read = async () => [imageItem(page, "text/html")];
  clipboard.readText = async () => "題";
  assert.equal((await capture.capture()).html, "<h1>題</h1><img>");
  page = "<span style=\"color:red\">色</span>";
  clipboard.readText = async () => "色";
  assert.equal("html" in await capture.capture(), false);
  clipboard.read = async () => { throw new Error("busy"); };
  clipboard.readText = async () => "読めない書式";
  assert.equal((await capture.capture()).data, "読めない書式");

  clipboard.write = async ([item]) => {
    assert.equal(await (await item.getType("text/html")).text(), "<b>太</b>");
    const plain = await (await item.getType("text/plain")).text();
    clipboard.readText = async () => plain;
  };
  await capture.write("太", null, "<b>太</b>");
  assert.equal(await capture.capture(), null);
  assert.equal(clips.length, 3);
});

test("text replaced while its marks are checked is not saved", async () => {
  const { capture, clipboard, clips } = fixture();
  let text = "password";
  clipboard.readText = async () => text;
  // The check for copied files comes before the text is read.
  clipboard.has = async (type) => {
    if (type !== "text/uri-list") text = "ordinary";
    return false;
  };
  assert.equal(await capture.capture(), null);
  assert.deepEqual(clips, []);
  assert.equal((await capture.capture()).data, "ordinary");
  clipboard.has = async () => { throw new Error("busy"); };
  text = "unknown";
  await assert.rejects(capture.capture(), /busy/);
  assert.equal(clips.length, 1);
});

test("temporary async read, save and write failures can be retried", async () => {
  const { capture, clipboard, store } = fixture();
  clipboard.read = async () => { throw new Error("busy"); };
  await assert.rejects(capture.capture(), /busy/);
  clipboard.readText = async () => "recovered";
  const add = store.addText;
  store.addText = () => { throw new Error("save failed"); };
  await assert.rejects(capture.capture(), /save failed/);
  store.addText = add;
  assert.equal((await capture.capture()).data, "recovered");
  clipboard.writeText = async () => { throw new Error("write failed"); };
  await assert.rejects(capture.write("try again"), /write failed/);
  clipboard.readText = async () => "try again";
  assert.equal((await capture.capture()).data, "try again");
});

test("an unexpected object does not become a text clip or a clipboard write", async () => {
  const { capture, clipboard, clips } = fixture();
  clipboard.readText = async () => ({ unexpected: true });
  await assert.rejects(capture.capture(), /形式が不正/);
  await assert.rejects(capture.write({}), /文字列が無効/);
  assert.deepEqual(clips, []);
});

function filesItem(paths) {
  const list = paths.map((file) => require("node:url").pathToFileURL(file).href).join("\r\n") + "\r\n";
  return new ClipboardItem({ "text/uri-list": new Blob([list], { type: "text/uri-list" }) });
}

function withFiles(fixtureResult) {
  fixtureResult.store.addFile = (data, fileType) => {
    const clip = { kind: "file", path: data, fileType };
    fixtureResult.clips.unshift(clip);
    return clip;
  };
  return fixtureResult;
}

test("one copied file becomes a file entry even when the file name is also offered as text", async () => {
  const { capture, clipboard, clips } = withFiles(fixture());
  const file = require("node:path").join(require("node:os").tmpdir(), "報告.json");
  clipboard.has = async (type) => type === "text/uri-list";
  clipboard.read = async () => [filesItem([file])];
  clipboard.readText = async () => "報告.json";
  const clip = await capture.capture();
  assert.equal(clip.kind, "file");
  assert.equal(clip.path, file);
  assert.equal(clip.fileType, "text");
  assert.equal(await capture.capture(), null);
  assert.equal(clips.length, 1);
});

test("several copied files become the list of their paths", async () => {
  const { capture, clipboard, clips } = withFiles(fixture());
  const { join } = require("node:path");
  const files = [join(require("node:os").tmpdir(), "a.txt"), join(require("node:os").tmpdir(), "b c.png")];
  clipboard.has = async (type) => type === "text/uri-list";
  clipboard.read = async () => [filesItem(files)];
  assert.deepEqual(await capture.capture(), { kind: "text", data: files.join("\n") });
  assert.equal(await capture.capture(), null);
  assert.equal(clips.length, 1);
});

test("copied files marked private are not recorded", async () => {
  const { capture, clipboard, clips } = withFiles(fixture());
  clipboard.has = async () => true;
  clipboard.read = async () => [filesItem([require("node:os").tmpdir() + "/secret.txt"])];
  assert.equal(await capture.capture(), null);
  assert.equal(clips.length, 0);
});

test("a file pasted back is written as files and its path, and is not recorded again", async () => {
  const { capture, clipboard, clips } = withFiles(fixture());
  const file = require("node:path").join(require("node:os").tmpdir(), "見積 1.pdf");
  clipboard.write = async (items) => {
    assert.deepEqual(items[0].types, ["text/uri-list", "text/plain"]);
    assert.equal(await (await items[0].getType("text/plain")).text(), file);
    clipboard.has = async (type) => type === "text/uri-list";
    clipboard.read = async () => items;
  };
  await capture.writeFiles([file]);
  assert.equal(await capture.capture(), null);
  assert.equal(clips.length, 0);
  await assert.rejects(capture.writeFiles([]), /ファイルが無効/);
});

test("a file goes on the clipboard with its image and text forms for the target to choose", async () => {
  const { capture, clipboard, clips } = withFiles(fixture());
  const file = require("node:path").join(require("node:os").tmpdir(), "shot.png");
  let written;
  clipboard.write = async (items) => {
    written = items[0];
    clipboard.has = async (type) => type === "text/uri-list";
    clipboard.read = async () => items;
  };
  await capture.writeFiles([file], { image: bitmap(Buffer.from("png")), text: "中身" });
  assert.deepEqual(written.types, ["text/uri-list", "text/plain", "image/png"]);
  assert.equal(await (await written.getType("text/plain")).text(), "中身");
  assert.equal(await (await written.getType("image/png")).text(), "png");
  assert.equal(await capture.capture(), null);
  assert.equal(clips.length, 0);
  // A stored image gives text fields nothing, not the path of ClipIt's own copy.
  await capture.writeFiles([file], { image: bitmap(Buffer.from("png")), text: null });
  assert.deepEqual(written.types, ["text/uri-list", "image/png"]);
});

const os = (name) => `electron application/osclipboard;format="${name}"`;

// A 2x1 bottom-up 24-bit DIB: blue then red.
function dib() {
  const header = Buffer.alloc(40);
  header.writeUInt32LE(40, 0);
  header.writeInt32LE(2, 4);
  header.writeInt32LE(1, 8);
  header.writeUInt16LE(1, 12);
  header.writeUInt16LE(24, 14);
  return Buffer.concat([header, Buffer.from([255, 0, 0, 0, 0, 255, 0, 0])]);
}

function historyMark(value) {
  const mark = Buffer.alloc(4);
  mark.writeUInt32LE(value);
  return new Blob([mark]);
}

test("a Windows screenshot offered only as a bitmap is captured, and its history mark of 1 allows it", async () => {
  for (const name of ["CF_DIB", "CF_DIBV5", "image/bmp"]) {
    const { clipboard, store } = fixture();
    const type = name.startsWith("image/") ? name : os(name);
    const item = new ClipboardItem({
      [os("CanIncludeInClipboardHistory")]: historyMark(1), [os("CanUploadToCloudClipboard")]: historyMark(1),
      [type]: new Blob([dib()]),
    });
    clipboard.read = async () => [item];
    clipboard.has = async (format) => item.types.includes(format);
    let made;
    const nativeImage = {
      createFromBuffer: () => assert.fail("a bitmap is not an encoded image"),
      createFromBitmap: (pixels, size) => { made = { pixels: [...pixels], size }; return bitmap(pixels); },
    };
    const windows = createClipboardCapture(clipboard, store, { nativeImage, ClipboardItem });
    assert.equal((await windows.capture()).kind, "image", name);
    assert.deepEqual(made, { pixels: [255, 0, 0, 255, 0, 0, 255, 255], size: { width: 2, height: 1 } });
    assert.equal(await windows.capture(), null);
  }
});

test("a copy whose history mark is 0, or cannot be read, is not recorded", async () => {
  for (const mark of [historyMark(0), new Blob([])]) {
    const { capture, clipboard, clips } = fixture();
    const item = new ClipboardItem({ [os("CanIncludeInClipboardHistory")]: mark, "image/png": new Blob(["png"]) });
    clipboard.read = async () => [item];
    clipboard.has = async (format) => item.types.includes(format);
    assert.equal(await capture.capture(), null);
    clipboard.readText = async () => "secret";
    assert.equal(await capture.readText(), "");
    assert.deepEqual(clips, []);
  }
});

test("an encoded image is preferred to the bitmap beside it", async () => {
  const { capture, clipboard } = fixture();
  clipboard.read = async () => [new ClipboardItem({ [os("CF_DIB")]: new Blob([dib()]), [os("PNG")]: new Blob(["png"]) })];
  assert.deepEqual(await capture.capture(), { kind: "image", data: Buffer.from("png") });
});

test("a picture copied with only blank text beside it is kept as the picture", async () => {
  const { capture, clipboard } = fixture();
  clipboard.readText = async () => "\r\n";
  clipboard.read = async () => [imageItem("picture")];
  assert.deepEqual(await capture.capture(), { kind: "image", data: Buffer.from("picture") });
  clipboard.read = async () => [];
  clipboard.readText = async () => " ";
  assert.equal((await capture.capture()).data, " ");
});

test("a card put back on the clipboard is held until something else is copied or written", async () => {
  const { capture, clipboard, clips, store } = fixture();
  let next = 0;
  for (const add of ["addText", "addImage"]) {
    const original = store[add];
    store[add] = (...args) => Object.assign(original(...args), { id: `clip-${++next}` });
  }
  clipboard.writeText = async (text) => { clipboard.readText = async () => text; };
  clipboard.write = async (items) => {
    clipboard.readText = async () => await (await items[0].getType("text/plain")).text();
  };

  clipboard.readText = async () => "外部アプリでコピー";
  const copied = await capture.capture();
  assert.equal(await capture.holds(copied.id), true, "the newest copy is still on the clipboard as copied");
  assert.equal(await capture.holds(undefined), false);

  // A card picked in the list goes on the clipboard and is not recorded again.
  await capture.write("前のコピー", null, "<b>前のコピー</b>", "clip-older");
  assert.equal(await capture.capture(), null);
  assert.equal(await capture.holds("clip-older"), true);
  assert.equal(await capture.holds(copied.id), false);

  // Any other write by ClipIt, and a new copy in another app, end the hold.
  await capture.write("ツールの結果");
  assert.equal(await capture.holds("clip-older"), false);
  await capture.write("前のコピー", null, undefined, "clip-older");
  clipboard.readText = async () => "別のアプリで新しくコピー";
  const newer = await capture.capture();
  assert.equal(await capture.holds("clip-older"), false);
  assert.equal(await capture.holds(newer.id), true);
  assert.equal(clips.length, 2);

  // A copy that must not be recorded leaves nothing held.
  clipboard.has = async (type) => type.includes("ExcludeClipboardContentFromMonitorProcessing");
  clipboard.readText = async () => "password";
  assert.equal(await capture.capture(), null);
  assert.equal(await capture.holds(newer.id), false);
});

test("a file card put back on the clipboard is held under its own id", async () => {
  const { capture, clipboard } = withFiles(fixture());
  const file = require("node:path").join(require("node:os").tmpdir(), "報告.pdf");
  clipboard.write = async (items) => {
    clipboard.has = async (type) => type === "text/uri-list";
    clipboard.read = async () => items;
  };
  await capture.writeFiles([file], { id: "clip-file" });
  assert.equal(await capture.capture(), null);
  assert.equal(await capture.holds("clip-file"), true);
  await capture.writeFiles([file]);
  assert.equal(await capture.holds("clip-file"), false);
});

test("clearIfText follows queued writes and forgets a cleared copy", async () => {
  const { capture, clipboard } = fixture();
  let value;
  clipboard.writeText = async (text) => { value = text.replaceAll("\n", "\r\n"); };
  clipboard.readText = async () => value;
  clipboard.clear = async () => { value = ""; };
  const write = capture.write("a\nb", null, null, "id");
  assert.equal(await capture.clearIfText("a\nb"), true);
  await write;
  assert.equal(value, "");
  assert.equal(await capture.holds("id"), false);
  value = "a\nb";
  assert.equal((await capture.capture()).data, value);
});

test("clearIfText leaves a later copy for the next poll", async () => {
  const { capture, clipboard } = fixture();
  clipboard.readText = async () => "new";
  clipboard.clear = () => assert.fail("cleared a later copy");
  assert.equal(await capture.clearIfText("old"), false);
  assert.equal((await capture.capture()).data, "new");
});

test("private text carries OS exclusion markers and is ignored by a fresh capture", async () => {
  const { capture, clipboard, store, clips } = fixture();
  let item;
  clipboard.write = async (items) => { [item] = items; };
  await capture.write("secret", null, undefined, null, { private: true });
  assert.equal(await (await item.getType("text/plain")).text(), "secret");
  for (const [name, bytes] of [
    ["ExcludeClipboardContentFromMonitorProcessing", [1, 0, 0, 0]],
    ["CanIncludeInClipboardHistory", [0, 0, 0, 0]],
    ["Clipboard Viewer Ignore", []], ["org.nspasteboard.ConcealedType", []],
    ["org.nspasteboard.TransientType", []],
  ]) {
    assert.deepEqual([...new Uint8Array(await (await item.getType(os(name))).arrayBuffer())], bytes);
  }
  clipboard.has = async (format) => item.types.includes(format);
  clipboard.readText = async () => "secret";
  clipboard.read = async () => [item];
  const reader = createClipboardCapture(clipboard, store, { ClipboardItem });
  assert.equal(await reader.capture(), null);
  assert.deepEqual(clips, []);
});

test("failed private writes reject without calling writeText or setting the capture key", async () => {
  const { capture, clipboard } = fixture();
  const calls = [];
  clipboard.write = async () => { calls.push("marked"); throw new Error("unsupported"); };
  clipboard.writeText = async (text) => calls.push(text);
  await assert.rejects(capture.write("secret", null, undefined, null, { private: true }), /unsupported/);
  assert.deepEqual(calls, ["marked"]);
  clipboard.readText = async () => "secret";
  assert.equal((await capture.capture()).data, "secret");
});
