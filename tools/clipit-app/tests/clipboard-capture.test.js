"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { createClipboardCapture } = require("../src/clipboard-capture");

function bitmap(data) {
  return { isEmpty: () => false, getSize: () => ({ width: 512, height: 512 }),
    toBitmap: () => data, toPNG: () => data };
}

function fixture() {
  const clips = [];
  const store = {
    addText: (data) => { const clip = { kind: "text", data }; clips.unshift(clip); return clip; },
    addImage: (data) => { const clip = { kind: "image", data }; clips.unshift(clip); return clip; },
  };
  const clipboard = { readText: () => "", readImage: () => ({ isEmpty: () => true }) };
  return { clipboard, clips, capture: createClipboardCapture(clipboard, store), store };
}

test("external text is captured even if the advertised image cannot be read", () => {
  const { capture, clipboard, clips } = fixture();
  clipboard.readText = () => "外部アプリからコピー";
  clipboard.readImage = () => { throw new Error("clipboard image unavailable"); };
  assert.equal(capture.capture().data, "外部アプリからコピー");
  assert.equal(capture.capture(), null);
  assert.equal(clips.length, 1);
});

test("image-only clipboard data is captured even if reading text fails", () => {
  const { capture, clipboard } = fixture();
  clipboard.readText = () => { throw new Error("no text handle"); };
  clipboard.readImage = () => bitmap(Buffer.from("image"));
  assert.deepEqual(capture.capture(), { kind: "image", data: Buffer.from("image") });
});

test("changes outside the old fingerprint sample ranges still create a new image entry", () => {
  const { capture, clipboard } = fixture();
  const before = Buffer.alloc(512 * 512 * 4);
  const after = Buffer.from(before);
  after[64 * 1024] = 255;
  let data = before;
  clipboard.readImage = () => bitmap(data);
  assert.equal(capture.capture().kind, "image");
  assert.equal(capture.capture(), null);
  data = after;
  assert.equal(capture.capture().kind, "image");
});

test("internal clipboard writes, including normalized CRLF results, do not enter history again", () => {
  const { capture, clipboard, clips } = fixture();
  clipboard.writeText = (text) => { clipboard.readText = () => text.replaceAll("\n", "\r\n"); };
  capture.write("result\n");
  assert.equal(capture.capture(), null);
  const image = bitmap(Buffer.from("annotated"));
  clipboard.writeImage = (value) => {
    clipboard.readText = () => "";
    clipboard.readImage = () => value;
  };
  capture.write(null, image);
  assert.equal(capture.capture(), null);
  assert.deepEqual(clips, []);
});

test("a temporary read or save error is retryable without losing an external copy", () => {
  const { capture, clipboard, store } = fixture();
  clipboard.readImage = () => { throw new Error("busy"); };
  assert.throws(() => capture.capture(), /busy/);
  clipboard.readText = () => "recovered";
  const add = store.addText;
  store.addText = () => { throw new Error("save failed"); };
  assert.throws(() => capture.capture(), /save failed/);
  store.addText = add;
  assert.equal(capture.capture().data, "recovered");
});
