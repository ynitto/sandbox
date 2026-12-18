"use strict";

function valid(data, width, height) {
  return ArrayBuffer.isView(data) && data.BYTES_PER_ELEMENT === 1 &&
    Number.isInteger(width) && width > 0 && Number.isInteger(height) && height > 0 &&
    data.length === width * height * 4;
}

function trimBounds(bitmap, width, height) {
  if (!valid(bitmap, width, height)) return null;
  // Scan every pixel on small images to preserve thin strokes and punctuation.
  const step = Math.min(8, Math.ceil(Math.sqrt(width * height / 4_000_000)));
  function blank(offset, stride, count) {
    for (let i = offset * 4; count > 0; count -= step, i += stride * step * 4) {
      // In premultiplied BGRA, white has each channel equal to alpha.
      const threshold = bitmap[i + 3] - 12;
      if (bitmap[i] < threshold || bitmap[i + 1] < threshold || bitmap[i + 2] < threshold) return false;
    }
    return true;
  }
  // Align both ends to the same sampling grid so every scan sees the same ink.
  let x = 0, y = 0;
  let right = width - 1 - (width - 1) % step;
  let bottom = height - 1 - (height - 1) % step;
  while (y <= bottom && blank(y * width, 1, width)) y += step;
  if (y > bottom) return null;
  while (blank(bottom * width, 1, width)) bottom -= step;
  while (blank(y * width + x, width, bottom - y + 1)) x += step;
  while (blank(y * width + right, width, bottom - y + 1)) right -= step;
  const padding = step === 1 ? 0 : step;
  x = Math.max(0, x - padding);
  y = Math.max(0, y - padding);
  right = Math.min(width, right + 1 + padding);
  bottom = Math.min(height, bottom + 1 + padding);
  if (!x && !y && right === width && bottom === height) return null;
  return { x, y, width: right - x, height: bottom - y };
}

function decodeQr(rgba, width, height) {
  if (!valid(rgba, width, height)) return null;
  const jsQR = require("jsqr");
  return jsQR(rgba, width, height)?.data || null;
}

function readBitmap(image) {
  const size = image.getSize();
  const pixels = image.toBitmap();
  const scale = Math.sqrt(pixels.length / 4 / (size.width * size.height));
  const width = Math.round(size.width * scale);
  const height = Math.round(size.height * scale);
  return valid(pixels, width, height) ? { pixels, width, height, size } : null;
}

function processImage(image, action) {
  let bitmap = readBitmap(image);
  if (action === "trim") {
    if (!bitmap) return { image };
    const { pixels, width, height, size } = bitmap;
    const bounds = trimBounds(pixels, width, height);
    if (!bounds) return { image };
    // Crop uses DIP. Round outwards so a partial DIP never loses a stroke.
    const x = Math.floor(bounds.x * size.width / width);
    const y = Math.floor(bounds.y * size.height / height);
    return { image: image.crop({
      x, y,
      width: Math.ceil((bounds.x + bounds.width) * size.width / width) - x,
      height: Math.ceil((bounds.y + bounds.height) * size.height / height) - y,
    }) };
  }
  if (!bitmap) return { text: null };
  if (Math.max(bitmap.width, bitmap.height) > 1600) {
    const axis = bitmap.width >= bitmap.height ? "width" : "height";
    const target = Math.max(1, Math.round(1600 * bitmap.size[axis] / bitmap[axis]));
    bitmap = readBitmap(image.resize({ [axis]: target }));
    if (!bitmap) return { text: null };
  }
  const { pixels, width, height } = bitmap;
  // Native pixels are premultiplied BGRA. Composite onto white for transparent QR margins.
  // A Buffer wraps instead of clamping, so the sum is capped in case a pixel is not premultiplied.
  for (let i = 0; i < pixels.length; i += 4) {
    const white = 255 - pixels[i + 3];
    const blue = pixels[i];
    pixels[i] = Math.min(255, pixels[i + 2] + white);
    pixels[i + 1] = Math.min(255, pixels[i + 1] + white);
    pixels[i + 2] = Math.min(255, blue + white);
    pixels[i + 3] = 255;
  }
  return { text: decodeQr(new Uint8ClampedArray(pixels.buffer, pixels.byteOffset, pixels.length), width, height) };
}

module.exports = { trimBounds, decodeQr, processImage };
