"use strict";

// Windows screenshots and Paint put a copied image on the clipboard as a device-independent bitmap
// (CF_DIB / CF_DIBV5) and often nothing else. This turns one into the BGRA pixels that
// nativeImage.createFromBitmap takes (premultiplied, top row first).

const BI_RGB = 0;
const BI_BITFIELDS = 3;
const BI_ALPHABITFIELDS = 6;
const MAX_PIXELS = 100_000_000;

function channel(mask) {
  if (!mask) return null;
  let shift = 0;
  while (!((mask >>> shift) & 1)) shift++;
  const max = mask >>> shift;
  return { mask, shift, max };
}

const level = (value, part) => part ? Math.round((((value & part.mask) >>> part.shift) * 255) / part.max) : null;

// A DIB as stored on the clipboard, or a .bmp file (image/bmp) with its 14-byte file header.
function decodeDib(input) {
  let data = Buffer.from(input);
  if (data.length >= 14 && data[0] === 0x42 && data[1] === 0x4d) data = data.subarray(14);
  if (data.length < 40) return null;
  const headerSize = data.readUInt32LE(0);
  if (headerSize < 40 || headerSize > data.length) return null;
  const width = data.readInt32LE(4);
  const rawHeight = data.readInt32LE(8);
  const bits = data.readUInt16LE(14);
  const compression = data.readUInt32LE(16);
  const height = Math.abs(rawHeight);
  if (width <= 0 || height <= 0 || width * height > MAX_PIXELS) return null;
  if (![24, 32].includes(bits) || ![BI_RGB, BI_BITFIELDS, BI_ALPHABITFIELDS].includes(compression)) return null;

  let offset = headerSize;
  let masks = [0xff0000, 0xff00, 0xff, 0];
  if (compression !== BI_RGB) {
    if (bits !== 32) return null;
    if (headerSize >= 56) masks = [0, 1, 2, 3].map((index) => data.readUInt32LE(40 + index * 4));
    else if (headerSize >= 52) masks = [...[0, 1, 2].map((index) => data.readUInt32LE(40 + index * 4)), 0];
    else {
      const count = compression === BI_ALPHABITFIELDS ? 4 : 3;
      if (data.length < offset + count * 4) return null;
      masks = [0, 1, 2, 3].map((index) => index < count ? data.readUInt32LE(offset + index * 4) : 0);
      offset += count * 4;
    }
  }
  const colorsUsed = data.readUInt32LE(32);
  offset += colorsUsed * 4;
  const stride = Math.ceil((width * bits) / 32) * 4;
  const size = stride * height;
  // Some writers repeat the three masks after a V4/V5 header that already holds them.
  if (compression === BI_BITFIELDS && headerSize > 40 && data.length === offset + 12 + size) offset += 12;
  if (data.length < offset + size) return null;

  const [red, green, blue, alpha] = masks.map(channel);
  if (!red || !green || !blue) return null;
  const pixels = Buffer.alloc(width * height * 4);
  // 32-bit DIBs without an alpha mask often leave the fourth byte 0 for every pixel; that means opaque.
  let hasAlpha = Boolean(alpha);
  const bottomUp = rawHeight > 0;
  for (let y = 0; y < height; y++) {
    const row = offset + (bottomUp ? height - 1 - y : y) * stride;
    for (let x = 0; x < width; x++) {
      const at = (y * width + x) * 4;
      if (bits === 24) {
        const source = row + x * 3;
        pixels[at] = data[source];
        pixels[at + 1] = data[source + 1];
        pixels[at + 2] = data[source + 2];
        pixels[at + 3] = 255;
        continue;
      }
      const value = data.readUInt32LE(row + x * 4);
      pixels[at] = level(value, blue);
      pixels[at + 1] = level(value, green);
      pixels[at + 2] = level(value, red);
      const a = alpha ? level(value, alpha) : (value >>> 24) & 0xff;
      pixels[at + 3] = a;
      if (a) hasAlpha = true;
    }
  }
  for (let at = 0; at < pixels.length; at += 4) {
    if (!hasAlpha) pixels[at + 3] = 255;
    const a = pixels[at + 3];
    if (a === 255) continue;
    for (let index = 0; index < 3; index++) pixels[at + index] = Math.round((pixels[at + index] * a) / 255);
  }
  return { width, height, pixels };
}

module.exports = { decodeDib };
