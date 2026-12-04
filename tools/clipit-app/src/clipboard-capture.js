"use strict";

const { createHash } = require("node:crypto");

function imageKey(image) {
  const { width, height } = image.getSize();
  // Sampling can miss an edit in an unsampled part of a screenshot.
  return createHash("sha256").update('image:' + width + 'x' + height + ':').update(image.toBitmap()).digest("hex");
}

function createClipboardCapture(clipboard, store) {
  let key = null;
  return {
    capture() {
      let text;
      let textError;
      try { text = clipboard.readText(); }
      catch (error) { textError = error; }
      // A spreadsheet/browser may advertise an image as well as the copied
      // text. Prefer usable text, and never let image decoding block it.
      if (text) {
        const next = "text:" + text;
        if (next === key) return null;
        const clip = store.addText(text);
        key = next;
        return clip;
      }
      const image = clipboard.readImage();
      if (image.isEmpty()) {
        if (textError) throw textError;
        return null;
      }
      const next = imageKey(image);
      if (next === key) return null;
      const clip = store.addImage(image.toPNG());
      key = next;
      return clip;
    },
    write(text, image) {
      if (image) {
        clipboard.writeImage(image);
        let written;
        try { written = clipboard.readImage(); } catch {}
        key = imageKey(written && !written.isEmpty() ? written : image);
      } else {
        clipboard.writeText(text);
        // Platforms can normalize line endings when text is written.
        let written;
        try { written = clipboard.readText(); } catch {}
        key = "text:" + (written || text);
      }
    },
  };
}

module.exports = { createClipboardCapture };
