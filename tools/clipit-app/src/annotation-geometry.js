"use strict";

// Also loaded directly by the sandboxed editor page. No Electron or DOM dependency.
(() => {
  function fitMark(points, mode = "auto", minimum = 7) {
    if (points.length < 2) return null;
    const start = points[0];
    const end = points[points.length - 1];
    const dx = end.x - start.x;
    const dy = end.y - start.y;
    const chord = Math.hypot(dx, dy);
    let left = start.x, right = start.x, top = start.y, bottom = start.y, length = 0;
    for (let i = 1; i < points.length; i++) {
      const { x, y } = points[i];
      left = Math.min(left, x); right = Math.max(right, x);
      top = Math.min(top, y); bottom = Math.max(bottom, y);
      length += Math.hypot(x - points[i - 1].x, y - points[i - 1].y);
    }
    const width = right - left, height = bottom - top;
    const diagonal = Math.hypot(width, height);
    if (mode === "box" || mode === "mask") {
      return Math.min(Math.abs(dx), Math.abs(dy)) < minimum ? null :
        { kind: mode, x: Math.min(start.x, end.x), y: Math.min(start.y, end.y), width: Math.abs(dx), height: Math.abs(dy) };
    }
    // A roughly closed outline with enough area/travel is treated as a box.
    if (mode === "auto" && Math.min(width, height) >= minimum * 1.2 &&
        Math.min(width, height) / diagonal >= 0.08 &&
        chord <= 0.3 * diagonal && length >= 1.45 * diagonal) {
      return { kind: "box", x: left, y: top, width, height };
    }
    if (chord < minimum) return null;
    const angle = Math.atan2(dy, dx);
    const step = Math.PI / 4;
    const snap = Math.round(angle / step) * step;
    if (Math.abs(angle - snap) <= Math.PI / 24) {
      // Snap around the middle to avoid visibly shifting one end.
      return {
        kind: "line", x: (start.x + end.x - Math.cos(snap) * chord) / 2,
        y: (start.y + end.y - Math.sin(snap) * chord) / 2,
        toX: (start.x + end.x + Math.cos(snap) * chord) / 2,
        toY: (start.y + end.y + Math.sin(snap) * chord) / 2,
      };
    }
    return { kind: "line", x: start.x, y: start.y, toX: end.x, toY: end.y };
  }

  if (typeof module !== "undefined" && module.exports) module.exports = { fitMark };
  else globalThis.annotationGeometry = { fitMark };
})();
