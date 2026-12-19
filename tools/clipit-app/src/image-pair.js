"use strict";

(() => {
  const MAX_IMAGE_PAIR_SIDE = 4096;
  const MAX_IMAGE_PAIR_BASE64 = 96 * 1024 * 1024;

  function pickKind(clip) {
    if (clip?.kind === "text") return "text";
    if (clip?.kind === "image" || (clip?.kind === "file" && clip.fileType === "image")) return "image";
    return null;
  }

  function imagePairLayout(images) {
    const gutter = 16;
    const header = 40;
    const minWidth = 72;
    const scale = Math.min(1, (MAX_IMAGE_PAIR_SIDE - 3 * gutter - 2 * minWidth) /
      (images[0].naturalWidth + images[1].naturalWidth),
      (MAX_IMAGE_PAIR_SIDE - header - gutter) / Math.max(...images.map(({ naturalHeight }) => naturalHeight)));
    const sizes = images.map(({ naturalWidth, naturalHeight }) => {
      const width = Math.max(1, Math.floor(naturalWidth * scale));
      return { width, height: Math.max(1, Math.floor(naturalHeight * scale)), column: Math.max(width, minWidth) };
    });
    let x = gutter;
    const parts = sizes.map(({ width, height, column }) => {
      const center = x + column / 2;
      x += column + gutter;
      return { x: Math.floor(center - width / 2), y: header, width, height, center };
    });
    return { width: x, height: header + Math.max(...sizes.map(({ height }) => height)) + gutter, parts };
  }

  function drawImagePair(canvas, images) {
    const { width, height, parts } = imagePairLayout(images);
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d", { alpha: false });
    context.fillStyle = "#fff";
    context.fillRect(0, 0, width, height);
    context.fillStyle = "#222";
    context.font = "600 18px sans-serif";
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.imageSmoothingQuality = "high";
    parts.forEach(({ x, y, width, height, center }, index) => {
      context.fillText(index ? "後" : "前", center, 20);
      context.drawImage(images[index], x, y, width, height);
    });
  }

  const api = { MAX_IMAGE_PAIR_SIDE, MAX_IMAGE_PAIR_BASE64, pickKind, imagePairLayout, drawImagePair };
  if (typeof module === "undefined") Object.assign(globalThis, api);
  else module.exports = api;
})();
