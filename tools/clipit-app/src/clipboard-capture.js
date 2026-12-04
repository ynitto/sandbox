"use strict";

const { createHash } = require("node:crypto");

function textKey(text) {
  // Windows can normalize LF to CRLF when the clipboard is written.
  return "text:" + text.replaceAll("\r\n", "\n");
}

function imageKey(image) {
  const { width, height } = image.getSize();
  // Sampling can miss an edit in an unsampled part of a screenshot.
  return createHash("sha256").update(`image:${width}x${height}:`).update(image.toBitmap()).digest("hex");
}

async function readImage(clipboard, nativeImage) {
  let failure;
  const items = await clipboard.read();
  for (const type of ["image/png", "image/jpeg"]) {
    for (const item of items) {
      if (!item.types.includes(type)) continue;
      try {
        const blob = await item.getType(type);
        const image = nativeImage.createFromBuffer(Buffer.from(await blob.arrayBuffer()));
        if (!image.isEmpty()) return image;
      } catch (error) {
        failure = error;
      }
    }
  }
  if (failure) throw failure;
  return null;
}

function createClipboardCapture(clipboard, store, { nativeImage, ClipboardItem }) {
  let key = null;
  let tail = Promise.resolve();

  // An async poll must not capture a ClipIt write before its fingerprint is set.
  function enqueue(action) {
    const result = tail.then(action);
    tail = result.catch(() => {});
    return result;
  }

  return {
    capture: () => enqueue(async () => {
      let text;
      let textError;
      try {
        text = await clipboard.readText();
        if (typeof text !== "string") throw new TypeError("クリップボードのテキスト形式が不正です。");
      } catch (error) {
        textError = error;
      }
      // A spreadsheet/browser may advertise an image as well as copied text.
      if (!textError && text) {
        const next = textKey(text);
        if (next === key) return null;
        const clip = store.addText(text);
        key = next;
        return clip;
      }
      const image = await readImage(clipboard, nativeImage);
      if (!image) {
        if (textError) throw textError;
        return null;
      }
      const next = imageKey(image);
      if (next === key) return null;
      const clip = store.addImage(image.toPNG());
      key = next;
      return clip;
    }),
    write: (text, image) => enqueue(async () => {
      if (image) {
        const next = imageKey(image);
        const png = new Blob([image.toPNG()], { type: "image/png" });
        await clipboard.write([new ClipboardItem({ "image/png": png })]);
        key = next;
      } else {
        if (typeof text !== "string") throw new TypeError("コピーする文字列が無効です。");
        await clipboard.writeText(text);
        key = textKey(text);
      }
    }),
  };
}

module.exports = { createClipboardCapture };
