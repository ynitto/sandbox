"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { fitMark } = require("../src/annotation-geometry");
const points = (...pairs) => pairs.map(([x, y]) => ({ x, y }));

test("nearly horizontal freehand strokes become clean horizontal lines", () => {
  const mark = fitMark(points([10, 30], [32, 28], [64, 34], [118, 31]));
  assert.equal(mark.kind, "line");
  assert.equal(mark.y, mark.toY);
  assert(mark.toX > mark.x);
});

test("normal diagonal strokes are straightened without snapping outside the angle threshold", () => {
  assert.deepEqual(fitMark(points([10, 10], [25, 18], [80, 41])),
    { kind: "line", x: 10, y: 10, toX: 80, toY: 41 });
});

test("a roughly closed freehand box becomes an axis-aligned rectangle", () => {
  assert.deepEqual(fitMark(points([10, 10], [102, 12], [96, 51], [12, 49], [13, 15])),
    { kind: "box", x: 10, y: 10, width: 92, height: 41 });
});

test("two-point box drag works in reverse; small gestures never produce marks", () => {
  assert.deepEqual(fitMark(points([90, 60], [20, 12]), "box"),
    { kind: "box", x: 20, y: 12, width: 70, height: 48 });
  assert.equal(fitMark(points([20, 20], [22, 23])), null);
  assert.equal(fitMark(points([20, 20], [22, 100]), "box"), null);
});

test("mask is a distinct rectangle defined by drag endpoints in either direction", () => {
  const corners = points([90, 60], [19, 2], [20, 12]);
  const expected = { kind: "mask", x: 20, y: 12, width: 70, height: 48 };
  assert.deepEqual(fitMark(corners, "mask"), expected);
  assert.deepEqual(fitMark(corners.reverse(), "mask"), expected);
  assert.equal(fitMark(points([20, 20], [22, 100]), "mask"), null);
});
