"use strict";

(() => {
  const sizes = Object.freeze({ auto: 1600, original: Infinity, medium: 1200, small: 800 });
  const colors = Object.freeze({
    red: [201, 33, 59], yellow: [255, 215, 61], cyan: [61, 221, 255], blue: [22, 87, 198],
  });
  const widths = Object.freeze({ auto: 1, thin: 0.65, thick: 1.65 });
  const toLinear = Array.from({ length: 256 }, (_, n) => {
    const s = n / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });

  function outputSize(width, height, preset) {
    if (typeof preset !== "string" || !Object.hasOwn(sizes, preset)) return null;
    const scale = Math.min(1, sizes[preset] / Math.max(width, height));
    return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)), scale };
  }

  function luminance([r, g, b]) {
    return 0.2126 * toLinear[r] + 0.7152 * toLinear[g] + 0.0722 * toLinear[b];
  }

  function chooseColor(samples) {
    const background = samples.length ? samples.map(luminance) : [1];
    let winner = "red", best = -Infinity;
    for (const [name, color] of Object.entries(colors)) {
      const light = luminance(color);
      const contrasts = background.map((bg) => (Math.max(bg, light) + 0.05) / (Math.min(bg, light) + 0.05));
      // Reward contrast on the full stroke, not just its brightest patch.
      const score = contrasts.reduce((sum, ratio) => sum + Math.log(ratio), 0) / contrasts.length;
      if (score > best) {
        best = score;
        winner = name;
      }
    }
    return winner;
  }

  function strokeStyle(color, weight, width, height, outputScale, previewScale = 0) {
    const rgb = Object.hasOwn(colors, color) ? colors[color] : colors.red;
    const base = Math.max(2.5, Math.min(14, Math.min(width, height) * outputScale / 145));
    const sourceWidth = base / outputScale;
    // Keep the automatic width visible in the preview and preserve the relative weight of each option.
    const visibleWidth = previewScale > 0 ? Math.max(sourceWidth, 2.5 / previewScale) : sourceWidth;
    const outerWidth = visibleWidth * (Object.hasOwn(widths, weight) ? widths[weight] : 1);
    return {
      color: `rgb(${rgb.join(",")})`,
      outline: luminance(rgb) > 0.28 ? "#101820" : "#fff",
      outerWidth,
    };
  }

  const api = { outputSize, chooseColor, strokeStyle };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else globalThis.annotationOptions = api;
})();
