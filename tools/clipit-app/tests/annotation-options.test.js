"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { outputSize, chooseColor, strokeStyle } = require("../src/annotation-options");

test("auto caps the long edge at 1600px but preserves source aspect and original size for small images", () => {
  assert.deepEqual(outputSize(2400, 1500, "auto"), { width: 1600, height: 1000, scale: 2 / 3 });
  assert.deepEqual(outputSize(1500, 2400, "medium"), { width: 750, height: 1200, scale: 0.5 });
  assert.deepEqual(outputSize(500, 750, "small"), { width: 500, height: 750, scale: 1 });
  assert.deepEqual(outputSize(2400, 1500, "original"), { width: 2400, height: 1500, scale: 1 });
  assert.deepEqual(outputSize(2400, 1, "small"), { width: 800, height: 1, scale: 1 / 3 });
  assert.equal(outputSize(2400, 1500, "__proto__"), null);
  assert.equal(outputSize(2400, 1500, ["auto"]), null);
});

test("automatic color chooses contrasting colors with opposing outlines on light and dark backgrounds", () => {
  const light = chooseColor([[255, 255, 255], [240, 240, 240]]);
  const dark = chooseColor([[0, 0, 0], [20, 20, 20]]);
  assert.notEqual(light, dark);
  assert.equal(strokeStyle(light, "auto", 1600, 1000, 1).outline, "#fff");
  assert.equal(strokeStyle(dark, "auto", 1600, 1000, 1).outline, "#101820");
  assert.equal(strokeStyle("cyan", "auto", 1600, 1000, 1).color, "rgb(61,221,255)");
});

test("auto width scales with image size and explicit width overrides remain ordered", () => {
  const line = (weight, width, height, scale) => strokeStyle("red", weight, width, height, scale).outerWidth * scale;
  assert.ok(line("auto", 1600, 900, 1) > line("auto", 320, 180, 1));
  assert.ok(line("thin", 2400, 1600, 0.5) < line("auto", 2400, 1600, 0.5));
  assert.ok(line("auto", 2400, 1600, 0.5) < line("thick", 2400, 1600, 0.5));
  assert.equal(line("auto", 2400, 1600, 0.5), line("auto", 1200, 800, 1));
});

test("reduced previews keep thin, auto, and thick strokes distinct", () => {
  const previewScale = 0.1;
  const previewWidth = (weight) => strokeStyle("red", weight, 1600, 900, 1, previewScale).outerWidth;
  assert.equal(previewWidth("auto") * previewScale, 2.5);
  assert.ok(previewWidth("thin") < previewWidth("auto"));
  assert.ok(previewWidth("auto") < previewWidth("thick"));
  assert.ok(strokeStyle("red", "auto", 1600, 900, 1).outerWidth < previewWidth("auto"));
});
