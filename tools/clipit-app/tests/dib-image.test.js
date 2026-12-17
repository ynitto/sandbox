"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { decodeDib } = require("../src/dib-image");

function header({ size = 40, width = 2, height = 1, bits = 32, compression = 0 } = {}) {
  const data = Buffer.alloc(size);
  data.writeUInt32LE(size, 0);
  data.writeInt32LE(width, 4);
  data.writeInt32LE(height, 8);
  data.writeUInt16LE(1, 12);
  data.writeUInt16LE(bits, 14);
  data.writeUInt32LE(compression, 16);
  return data;
}

test("bottom-up 24-bit rows are padded to four bytes and come out top row first and opaque", () => {
  const rows = Buffer.from([1, 2, 3, 0, 4, 5, 6, 0]);
  const { width, height, pixels } = decodeDib(Buffer.concat([header({ width: 1, height: -2, bits: 24 }), rows]));
  assert.deepEqual([width, height, [...pixels]], [1, 2, [1, 2, 3, 255, 4, 5, 6, 255]]);
  const flipped = decodeDib(Buffer.concat([header({ width: 1, height: 2, bits: 24 }), rows]));
  assert.deepEqual([...flipped.pixels], [4, 5, 6, 255, 1, 2, 3, 255]);
});

test("a 32-bit bitmap whose fourth byte is always 0 is opaque, and a real alpha is premultiplied", () => {
  assert.deepEqual([...decodeDib(Buffer.concat([header(), Buffer.from([10, 20, 30, 0, 40, 50, 60, 0])])).pixels],
    [10, 20, 30, 255, 40, 50, 60, 255]);
  const v5 = header({ size: 124, width: 1, compression: 3 });
  [0xff0000, 0xff00, 0xff, 0xff000000].forEach((mask, index) => v5.writeUInt32LE(mask >>> 0, 40 + index * 4));
  assert.deepEqual([...decodeDib(Buffer.concat([v5, Buffer.from([200, 100, 50, 128])])).pixels], [100, 50, 25, 128]);
  assert.deepEqual([...decodeDib(Buffer.concat([v5, Buffer.from([200, 100, 50, 0])])).pixels], [0, 0, 0, 0]);
});

test("a .bmp file decodes after its file header, and what cannot be read gives null", () => {
  const file = Buffer.concat([Buffer.from("BM"), Buffer.alloc(12), header({ width: 1, bits: 24 }), Buffer.from([7, 8, 9, 0])]);
  assert.deepEqual([...decodeDib(file).pixels], [7, 8, 9, 255]);
  assert.equal(decodeDib(Buffer.alloc(10)), null);
  assert.equal(decodeDib(header({ bits: 8 })), null);
  assert.equal(decodeDib(header()), null);
});
