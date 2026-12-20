"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { panelBounds, annotationBounds } = require("../src/panel-layout");

test("compact shelf aligns to the work-area bottom with a limited width and height", () => {
  assert.deepEqual(panelBounds({ x: 0, y: 0, width: 1920, height: 1040 }, false),
    { x: 410, y: 804, width: 1100, height: 224 });
});

test("expanded shelf grows upwards on the same monitor", () => {
  const workArea = { x: -1600, y: 120, width: 1600, height: 860 };
  const compact = panelBounds(workArea, false);
  const expanded = panelBounds(workArea, true);
  assert.deepEqual(expanded, { x: -1350, y: 560, width: 1100, height: 408 });
  assert.equal(expanded.x, compact.x);
  assert.equal(expanded.y + expanded.height, compact.y + compact.height);
});

test("calculator height sits between the shelf and the tools", () => {
  const workArea = { x: 0, y: 0, width: 1920, height: 1040 };
  assert.deepEqual(panelBounds(workArea, "medium"), { x: 410, y: 732, width: 1100, height: 296 });
  assert.deepEqual(panelBounds(workArea, "expanded"), panelBounds(workArea, true));
  assert.deepEqual(panelBounds(workArea, "compact"), panelBounds(workArea, false));
  assert.equal(panelBounds({ x: 0, y: 0, width: 800, height: 400 }, "medium").height, 200);
});

test("both modes stay inside a small offset work area", () => {
  const workArea = { x: -300, y: -440, width: 300, height: 440 };
  for (const expanded of [false, true, "medium"]) {
    const { x, y, width, height } = panelBounds(workArea, expanded);
    assert(x >= workArea.x);
    assert(y >= workArea.y);
    assert(x + width <= workArea.x + workArea.width);
    assert(y + height <= workArea.y + workArea.height);
  }
});

test("annotation window fits and centers on a secondary screen", () => {
  assert.deepEqual(annotationBounds({ x: -1600, y: 120, width: 1600, height: 860 }),
    { x: -1390, y: 172, width: 1180, height: 756, minWidth: 440, minHeight: 320 });
  const small = annotationBounds({ x: 100, y: 200, width: 320, height: 240 });
  assert(small.width === small.minWidth && small.height === small.minHeight);
  assert(small.x > 100 && small.y > 200);
});


test("minimal clipboard is shorter and narrower without moving its bottom edge", () => {
  const screen = { x: -1440, y: 50, width: 1440, height: 900 };
  const minimal = panelBounds(screen, "minimal");
  const normal = panelBounds(screen, "compact");
  assert.equal(minimal.width, 520);
  assert.equal(minimal.height, 188);
  assert.ok(normal.width > minimal.width && normal.height > minimal.height);
  assert.equal(minimal.y + minimal.height, normal.y + normal.height);
  assert.equal(minimal.x + minimal.width / 2, normal.x + normal.width / 2);
  assert.ok(panelBounds({ ...screen, width: 300, height: 250 }, "minimal").width <= 300);
});

test("a dragged origin stays fixed for either layout and is clamped when out of range", () => {
  const area = { x: -1600, y: -200, width: 1600, height: 860 };
  assert.deepEqual(panelBounds(area, "minimal", { x: -1480, y: 120 }), { x: -1480, y: 120, width: 520, height: 188 });
  assert.deepEqual(panelBounds(area, "compact", { x: -1480, y: 120 }), { x: -1480, y: 120, width: 1100, height: 224 });
  assert.deepEqual(panelBounds(area, "expanded", { x: 300, y: 760 }), { x: -1100, y: 252, width: 1100, height: 408 });
});
