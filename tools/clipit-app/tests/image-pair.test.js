"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { MAX_IMAGE_PAIR_SIDE, pickKind, imagePairLayout, drawImagePair } = require("../src/image-pair");

const image = (naturalWidth, naturalHeight) => ({ naturalWidth, naturalHeight });

test("only text and image cards support grouping; copied image files count as images", () => {
  assert.equal(pickKind({ kind: "image" }), "image");
  assert.equal(pickKind({ kind: "file", fileType: "image" }), "image");
  assert.equal(pickKind({ kind: "text" }), "text");
  assert.equal(pickKind({ kind: "file", fileType: "text" }), null);
  assert.equal(pickKind(undefined), null);
});

test("landscape and portrait keep their full aspect ratios without upscaling", () => {
  const { width, height, parts: [left, right] } = imagePairLayout([image(720, 400), image(280, 800)]);
  assert.equal(width, 1048);
  assert.equal(height, 856);
  assert.deepEqual(left, { x: 16, y: 40, width: 720, height: 400, center: 376 });
  assert.deepEqual(right, { x: 752, y: 40, width: 280, height: 800, center: 892 });
});

test("large and tiny images fit the bounds; large pairs use a common scale", () => {
  for (const sizes of [[image(10000, 8000), image(20000, 16000)], [image(1, 1), image(1, 32000)]]) {
    const { width, height, parts } = imagePairLayout(sizes);
    assert.ok(width <= MAX_IMAGE_PAIR_SIDE && height <= MAX_IMAGE_PAIR_SIDE);
    assert.ok(parts[0].x + parts[0].width < parts[1].x);
    parts.forEach((part, i) => {
      const source = sizes[i];
      assert.ok(part.width > 0 && part.height > 0);
      assert.ok(part.width <= source.naturalWidth && part.height <= source.naturalHeight);
      assert.ok(part.x + part.width <= width && part.y + part.height <= height);
    });
  }
  const [a, b] = imagePairLayout([image(10000, 8000), image(20000, 16000)]).parts;
  assert.ok(Math.abs(a.width * 2 - b.width) <= 1);
  assert.ok(Math.abs(a.height * 2 - b.height) <= 1);
});

test("the chosen order is the drawing order, with matching before/after labels", () => {
  const a = image(140, 240), b = image(100, 300);
  for (const ordered of [[a, b], [b, a]]) {
    const labels = [], drawn = [];
    const canvas = { getContext: () => ({
      fillRect() {}, fillText: (...args) => labels.push(args), drawImage: (...args) => drawn.push(args),
    }) };
    drawImagePair(canvas, ordered);
    assert.deepEqual(labels.map(([label]) => label), ["前", "後"]);
    assert.deepEqual(drawn.map(([source]) => source), ordered);
    assert.ok(drawn[0][1] < drawn[1][1]);
    assert.deepEqual(drawn.map((args) => args.slice(3)), ordered.map((i) => [i.naturalWidth, i.naturalHeight]));
  }
});
