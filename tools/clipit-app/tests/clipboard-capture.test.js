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
  clipboard.has = async () => { text = "ordinary"; return false; };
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
