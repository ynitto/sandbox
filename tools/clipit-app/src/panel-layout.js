"use strict";

// Electron's workArea uses device-independent coordinates and excludes the taskbar.
function panelBounds(workArea, expanded) {
  const { x, y, width, height } = workArea;
  const side = Math.min(24, Math.floor(width / 28));
  const bottom = Math.min(12, Math.floor(height / 40));
  const panelWidth = Math.min(1100, width - side * 2);
  const panelHeight = Math.min(expanded ? 408 : 224, Math.max(1, Math.floor(height * (expanded ? 0.65 : 0.38))));
  return {
    x: x + Math.floor((width - panelWidth) / 2),
    y: y + height - bottom - panelHeight,
    width: panelWidth,
    height: panelHeight,
  };
}

module.exports = { panelBounds };
