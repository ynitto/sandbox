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

// Password managers and browsers add these to copies that must not be recorded.
// ponytail: "CanIncludeInClipboardHistory" may also hold 1 (allowed); read its value if an app turns out to do that.
const PRIVATE_FORMATS = [
  "ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory", "Clipboard Viewer Ignore",
  "org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType",
].map((format) => `electron application/osclipboard;format="${format}"`);

async function isPrivate(clipboard) {
  return (await Promise.all(PRIVATE_FORMATS.map((format) => clipboard.has(format)))).includes(true);
}

const MAX_HTML = 300_000;
const STRUCTURE = /<(?:a\s[^>]*href|h[1-6]|li|table|strong|b|em|i|s|del|pre|code|blockquote)\b|mso-list:/i;

// Keep HTML only when it says more than the plain text does. Colours and fonts alone do not.
async function readHtml(clipboard) {
  try {
    if (!await clipboard.has("text/html")) return null;
    for (const item of await clipboard.read()) {
      if (!item.types.includes("text/html")) continue;
      const html = await (await item.getType("text/html")).text();
      if (html.length > 10 * MAX_HTML) return null;
      const body = html.replace(/<!--[\s\S]*?-->|<(style|script|xml)\b[\s\S]*?<\/\1>/gi, "")
        // Embedded images are large, and event handlers have no use in a copy.
        .replace(/<[^>]*>/g, (tag) => tag.replace(/\s(?:src=(["'])data:[^"']*\1|on\w+=(?:"[^"]*"|'[^']*'|[^\s>]+))/gi, ""));
      return body.length <= MAX_HTML && STRUCTURE.test(body) ? body : null;
    }
  } catch {
    // The plain text is still worth keeping.
  }
  return null;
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
    // The text now on the clipboard, or "" for images and copies that must not be recorded.
    readText: () => enqueue(async () => {
      const text = await clipboard.readText();
      return typeof text === "string" && !await isPrivate(clipboard) ? text : "";
    }),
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
        if (await isPrivate(clipboard)) {
          key = null;
          return null;
        }
        const html = await readHtml(clipboard);
        // The marks and HTML read above belong to this text only if it is still there.
        if (textKey(await clipboard.readText()) !== next) return null;
        const clip = html ? store.addText(text, html) : store.addText(text);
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
      if (await isPrivate(clipboard)) {
        key = null;
        return null;
      }
      const clip = store.addImage(image.toPNG());
      key = next;
      return clip;
    }),
    write: (text, image, html) => enqueue(async () => {
      if (image) {
        const next = imageKey(image);
        const png = new Blob([image.toPNG()], { type: "image/png" });
        await clipboard.write([new ClipboardItem({ "image/png": png })]);
        key = next;
      } else {
        if (typeof text !== "string") throw new TypeError("コピーする文字列が無効です。");
        if (html) {
          await clipboard.write([new ClipboardItem({
            "text/plain": new Blob([text], { type: "text/plain" }), "text/html": new Blob([html], { type: "text/html" }),
          })]);
        } else await clipboard.writeText(text);
        key = textKey(text);
      }
    }),
  };
}

module.exports = { createClipboardCapture };
