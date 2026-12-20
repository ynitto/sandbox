"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { encodeQr } = require("../../devkit/core/qr");
const { trimBounds, decodeQr, processImage } = require("../src/one-step-image");

test("white, transparent and near-white margins preserve a one-pixel stroke touching the edge", () => {
  for (const color of [[255, 255, 255, 255], [0, 0, 0, 4], [245, 248, 250, 255], [128, 128, 128, 128]]) {
    const bitmap = Buffer.alloc(8 * 6 * 4, Buffer.from(color));
    for (let y = 2; y < 5; y++) bitmap.set([0, 0, 0, 255], (8 * y + 7) * 4);
    assert.deepEqual(trimBounds(bitmap, 8, 6), { x: 7, y: 2, width: 1, height: 3 });
    bitmap.set([0, 0, 0, 255], 0);
    bitmap.set([0, 0, 0, 255], 47 * 4);
    assert.equal(trimBounds(bitmap, 8, 6), null);
  }
});

test("large crops include the entire rectangle and remove margins", () => {
  const size = 2600;
  const bitmap = Buffer.alloc(size * size * 4);
  for (let y = 701; y < 1502; y++) {
    bitmap.fill(Buffer.from([0, 0, 0, 255]), (y * size + 501) * 4, (y * size + 1802) * 4);
  }
  const bounds = trimBounds(bitmap, size, size);
  assert.ok(bounds && bounds.width < size && bounds.height < size);
  assert.ok(bounds.x <= 501 && bounds.y <= 701);
  assert.ok(bounds.x + bounds.width >= 1802 && bounds.y + bounds.height >= 1502);
});

test("large crops retain strokes between sample points and alongside other content", () => {
  const size = 2048;
  const pixels = Buffer.alloc(size * size * 4);
  const ink = (x, y) => { pixels[(size * y + x) * 4 + 3] = 255; };
  for (let x = 101; x <= 501; x++) ink(x, 101);
  const image = { getSize: () => ({ width: size, height: size }), toBitmap: () => pixels, crop: (rect) => rect };
  assert.deepEqual(processImage(image, "trim").image, { x: 101, y: 101, width: 401, height: 1 });

  for (let y = 800; y <= 810; y++) ink(900, y);
  ink(1601, 401);
  assert.deepEqual(processImage(image, "trim").image, { x: 101, y: 101, width: 1501, height: 710 });
});

test("blank and invalid images do not crop", () => {
  for (const bitmap of [null, Buffer.alloc(1), Buffer.alloc(24), Buffer.alloc(24, 255)]) {
    assert.equal(trimBounds(bitmap, 3, 2), null);
  }
});

test("reads a local QR and rejects a blank image", () => {
  const text = "https://example.org/clipit";
  const { modules, size } = encodeQr(text);
  const side = (size + 8) * 6;
  const rgba = new Uint8ClampedArray(side * side * 4).fill(255);
  assert.equal(decodeQr(rgba, side, side), null);
  for (let y = 0; y < side; y++) {
    for (let x = 0; x < side; x++) {
      if (modules[Math.floor(y / 6) - 4]?.[Math.floor(x / 6) - 4]) {
        rgba.set([0, 0, 0, 255], (y * side + x) * 4);
      }
    }
  }
  assert.equal(decodeQr(rgba, side, side), text);
  const image = { getSize: () => ({ width: side / 2, height: side / 2 }), toBitmap: () => Buffer.from(rgba) };
  assert.equal(processImage(image, "qr").text, text);
});

test("2x crop rounds outwards in DIP and inconsistent bitmaps are ignored", () => {
  const pixels = Buffer.alloc(8 * 6 * 4);
  pixels.set([0, 0, 0, 255], (8 + 3) * 4);
  pixels.set([0, 0, 0, 255], (32 + 4) * 4);
  const image = { getSize: () => ({ width: 4, height: 3 }), toBitmap: () => pixels, crop: (rect) => rect };
  assert.deepEqual(processImage(image, "trim").image, { x: 1, y: 0, width: 2, height: 3 });
  image.toBitmap = () => pixels.subarray(4);
  assert.equal(processImage(image, "trim").image, image);
  assert.equal(processImage(image, "qr").text, null);
});
