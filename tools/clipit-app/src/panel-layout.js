"use strict";

// Heights for the clipboard shelf, the calculator and the other tools.
const HEIGHTS = { minimal: [188, 0.55], compact: [224, 0.38], medium: [296, 0.5], expanded: [408, 0.65] };

// Electron's workArea uses device-independent coordinates and excludes the taskbar.
// size is "minimal", "compact", "medium" or "expanded"; true/false mean expanded/compact.
function panelBounds(workArea, size, position) {
  const [maxHeight, ratio] = HEIGHTS[size === true ? "expanded" : size === false ? "compact" : size];
  const { x, y, width, height } = workArea;
  const side = Math.min(24, Math.floor(width / 28));
  const bottom = Math.min(12, Math.floor(height / 40));
  const panelWidth = Math.min(size === "minimal" ? 520 : 1100, width - side * 2);
  const panelHeight = Math.min(maxHeight, Math.max(1, Math.floor(height * ratio)));
  return {
    x: position ? Math.max(x, Math.min(position.x, x + width - panelWidth)) : x + Math.floor((width - panelWidth) / 2),
    y: position ? Math.max(y, Math.min(position.y, y + height - panelHeight)) : y + height - bottom - panelHeight,
    width: panelWidth,
    height: panelHeight,
  };
}

function annotationBounds(workArea) {
  const { x, y, width, height } = workArea;
  const w = Math.min(1180, Math.max(1, Math.floor(width * 0.92)));
  const h = Math.min(820, Math.max(1, Math.floor(height * 0.88)));
  return {
    x: x + Math.floor((width - w) / 2), y: y + Math.floor((height - h) / 2),
    width: w, height: h, minWidth: Math.min(440, w), minHeight: Math.min(320, h),
  };
}

module.exports = { panelBounds, annotationBounds, PANEL_SIZES: Object.keys(HEIGHTS) };
