"use strict";

const { createHash } = require("node:crypto");
const { FILE_LIST_TYPE, parseUriList, toUriList, fileType: typeOfFile } = require("./file-clip");
const { decodeDib } = require("./dib-image");

function textKey(text) {
  // Windows can normalize LF to CRLF when the clipboard is written.
  return "text:" + text.replaceAll("\r\n", "\n");
}

function filesKey(paths) {
  return "files:" + paths.join("\n");
}

function imageKey(image) {
  const { width, height } = image.getSize();
  // Sampling can miss an edit in an unsampled part of a screenshot.
  return createHash("sha256").update(`image:${width}x${height}:`).update(image.toBitmap()).digest("hex");
}

const osFormat = (name) => `electron application/osclipboard;format="${name}"`;
const OS_FORMAT = /^electron application\/osclipboard;format="(.*)"$/;

// Password managers and browsers add these to copies that must not be recorded.
const PRIVATE_FORMATS = [
  "ExcludeClipboardContentFromMonitorProcessing", "Clipboard Viewer Ignore",
  "org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType",
].map(osFormat);
// Windows apps that copy through the system's own clipboard API (Snipping Tool among them) add
// this one, with 1 for a copy that may be kept and 0 for one that may not.
const HISTORY_FORMAT = osFormat("CanIncludeInClipboardHistory");

async function allowedInHistory(clipboard) {
  try {
    for (const item of await clipboard.read()) {
      if (!item.types.includes(HISTORY_FORMAT)) continue;
      const value = Buffer.from(await (await item.getType(HISTORY_FORMAT)).arrayBuffer());
      return value.length >= 4 && value.readUInt32LE(0) !== 0;
    }
  } catch {
    // An unreadable mark is treated as a "no".
  }
  return false;
}

async function isPrivate(clipboard) {
  if ((await Promise.all(PRIVATE_FORMATS.map((format) => clipboard.has(format)))).includes(true)) return true;
  return await clipboard.has(HISTORY_FORMAT) && !await allowedInHistory(clipboard);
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

// The paths of copied files, or null when no file is on the clipboard.
async function readFiles(clipboard) {
  if (!await clipboard.has(FILE_LIST_TYPE)) return null;
  for (const item of await clipboard.read()) {
    if (!item.types.includes(FILE_LIST_TYPE)) continue;
    const paths = parseUriList(await (await item.getType(FILE_LIST_TYPE)).text());
    return paths.length ? paths : null;
  }
  return null;
}

// Encoded images first; then the bitmap that Windows screenshots and Paint copy, which the
// clipboard offers under its Windows format name rather than as image/png.
const ENCODED = ["image/png", "image/jpeg", osFormat("PNG"), osFormat("JFIF"), "image/gif", "image/webp"];
const BITMAP = /^(?:image\/(?:x-)?bmp|(?:CF_)?DIB(?:V5)?|DeviceIndependentBitmap|Format(?:8|17)|8|17)$/i;

function imageTypes(types) {
  const bitmaps = types.filter((type) => BITMAP.test(OS_FORMAT.exec(type)?.[1] ?? type))
    // CF_DIB is the simpler form; Windows makes either one from the other.
    .sort((a, b) => /V5|17/i.test(a) - /V5|17/i.test(b));
  return [...ENCODED.filter((type) => types.includes(type)).map((type) => ({ type, bitmap: false })),
    ...bitmaps.map((type) => ({ type, bitmap: true }))];
}

async function readImage(clipboard, nativeImage) {
  let failure;
  for (const item of await clipboard.read()) {
    for (const { type, bitmap } of imageTypes(item.types)) {
      try {
        const data = Buffer.from(await (await item.getType(type)).arrayBuffer());
        let image;
        if (bitmap) {
          const dib = decodeDib(data);
          if (!dib) continue;
          image = nativeImage.createFromBitmap(dib.pixels, { width: dib.width, height: dib.height });
        } else image = nativeImage.createFromBuffer(data);
        if (!image.isEmpty()) return image;
      } catch (error) {
        failure = error;
      }
    }
  }
  if (failure) throw failure;
  return null;
}

function createClipboardCapture(clipboard, store, { nativeImage, ClipboardItem, fileType = typeOfFile }) {
  let key = null;
  // The id of the clip whose content is on the clipboard now, when ClipIt knows it.
  let holding = null;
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
    clearIfText: (text) => enqueue(async () => {
      if (!text || typeof text !== "string") return false;
      const current = await clipboard.readText();
      if (typeof current !== "string" || textKey(current) !== textKey(text)) return false;
      await clipboard.clear();
      key = holding = null;
      return true;
    }),
    capture: () => enqueue(async () => {
      // Explorer and Finder also put the file names or icons on the clipboard, so files are read first.
      let paths = null;
      try {
        paths = await readFiles(clipboard);
      } catch {
        // The text or image below may still be readable.
      }
      if (paths) {
        const next = filesKey(paths);
        if (next === key) return null;
        if (await isPrivate(clipboard)) {
          key = holding = null;
          return null;
        }
        // Several files are kept as the list of their paths, like a copied list of paths.
        const clip = paths.length === 1 ? store.addFile(paths[0], fileType(paths[0])) : store.addText(paths.join("\n"));
        key = next;
        holding = clip.id;
        return clip;
      }
      let text;
      let textError;
      try {
        text = await clipboard.readText();
        if (typeof text !== "string") throw new TypeError("クリップボードのテキスト形式が不正です。");
      } catch (error) {
        textError = error;
      }
      // Some apps put only blank text beside a copied picture; then the picture is the copy.
      let image = !textError && text && !text.trim() ? await readImage(clipboard, nativeImage).catch(() => null) : undefined;
      // A spreadsheet/browser may advertise an image as well as copied text.
      if (!textError && text && !image) {
        const next = textKey(text);
        if (next === key) return null;
        if (await isPrivate(clipboard)) {
          key = holding = null;
          return null;
        }
        const html = await readHtml(clipboard);
        // The marks and HTML read above belong to this text only if it is still there.
        if (textKey(await clipboard.readText()) !== next) return null;
        const clip = html ? store.addText(text, html) : store.addText(text);
        key = next;
        holding = clip.id;
        return clip;
      }
      image ??= await readImage(clipboard, nativeImage);
      if (!image) {
        if (textError) throw textError;
        return null;
      }
      const next = imageKey(image);
      if (next === key) return null;
      if (await isPrivate(clipboard)) {
        key = holding = null;
        return null;
      }
      const clip = store.addImage(image.toPNG());
      key = next;
      holding = clip.id;
      return clip;
    }),
    // Whether the clipboard still holds what was copied as this clip, with every form the source app put on it.
    holds: (id) => enqueue(() => id != null && holding === id),
    // Every form goes on the clipboard at once, and the application pasted into takes the one it reads:
    // a folder the files, an image editor the image, a text field the text (the paths unless given or null).
    // id names the clip written, for holds().
    writeFiles: (paths, { text, image, id = null } = {}) => enqueue(async () => {
      if (!Array.isArray(paths) || !paths.length || !paths.every((file) => typeof file === "string" && file)) {
        throw new TypeError("コピーするファイルが無効です。");
      }
      holding = null;
      await clipboard.write([new ClipboardItem({
        [FILE_LIST_TYPE]: new Blob([toUriList(paths)], { type: FILE_LIST_TYPE }),
        // null leaves text fields nothing to paste, for a file that is only an image ClipIt stored.
        ...(text !== null && { "text/plain": new Blob([text ?? paths.join("\n")], { type: "text/plain" }) }),
        ...(image && { "image/png": new Blob([image.toPNG()], { type: "image/png" }) }),
      })]);
      key = filesKey(paths);
      holding = id;
    }),
    write: (text, image, html, id = null, { private: isPrivateText = false } = {}) => enqueue(async () => {
      holding = null;
      if (image) {
        const next = imageKey(image);
        const png = new Blob([image.toPNG()], { type: "image/png" });
        await clipboard.write([new ClipboardItem({ "image/png": png })]);
        key = next;
      } else {
        if (typeof text !== "string") throw new TypeError("コピーする文字列が無効です。");
        if (isPrivateText) {
          const formats = { "text/plain": new Blob([text], { type: "text/plain" }) };
          for (const format of PRIVATE_FORMATS) {
            const data = format === osFormat("ExcludeClipboardContentFromMonitorProcessing")
              ? [Uint8Array.of(1, 0, 0, 0)] : [];
            formats[format] = new Blob(data, { type: format });
          }
          formats[HISTORY_FORMAT] = new Blob([new Uint8Array(4)], { type: HISTORY_FORMAT });
          await clipboard.write([new ClipboardItem(formats)]);
        } else if (html) {
          await clipboard.write([new ClipboardItem({
            "text/plain": new Blob([text], { type: "text/plain" }), "text/html": new Blob([html], { type: "text/html" }),
          })]);
        } else await clipboard.writeText(text);
        key = textKey(text);
      }
      holding = id;
    }),
  };
}

module.exports = { createClipboardCapture };
