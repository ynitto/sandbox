"use strict";

const api = window.clipitAnnotation;
const { fitMark } = window.annotationGeometry;
const { outputSize, chooseColor, strokeStyle } = window.annotationOptions;
const stage = document.getElementById("stage");
const canvas = document.getElementById("image");
const undo = document.getElementById("undo");
const copy = document.getElementById("copy");
const status = document.getElementById("status");
const color = document.getElementById("stroke-color");
const weight = document.getElementById("stroke-width");
const size = document.getElementById("output-size");
const sizeLabel = document.getElementById("output-dimensions");
const modes = [...document.querySelectorAll("[data-mode]")];
const marks = [];
let source;
let sourcePng;
let background;
let mode = "auto";
let stroke;
let saving = false;
let pendingFrame = false;

function sizeForCopy(preset = size.value) {
  return outputSize(source.naturalWidth, source.naturalHeight, preset);
}

function localColor(mark) {
  if (!background) return chooseColor([]);
  const { data, width, height } = background;
  const points = [];
  const sampleLine = (x, y, toX, toY) => {
    for (let i = 0; i <= 8; i++) points.push([x + (toX - x) * i / 8, y + (toY - y) * i / 8]);
  };
  if (mark.kind === "box") {
    const { x, y, width: w, height: h } = mark;
    sampleLine(x, y, x + w, y);
    sampleLine(x + w, y, x + w, y + h);
    sampleLine(x + w, y + h, x, y + h);
    sampleLine(x, y + h, x, y);
  } else sampleLine(mark.x, mark.y, mark.toX, mark.toY);
  const pixels = points.map(([x, y]) => {
    const cx = Math.max(0, Math.min(width - 1, Math.floor(x * width / source.naturalWidth)));
    const cy = Math.max(0, Math.min(height - 1, Math.floor(y * height / source.naturalHeight)));
    const index = (cy * width + cx) * 4;
    const alpha = data[index + 3] / 255;
    return [0, 1, 2].map((i) => Math.round(data[index + i] * alpha + 255 * (1 - alpha)));
  });
  return chooseColor(pixels);
}

function strokePath(ctx, autoColor, previewScale) {
  const { naturalWidth: w, naturalHeight: h } = source;
  const style = strokeStyle(color.value === "auto" ? autoColor : color.value, weight.value, w, h, sizeForCopy().scale);
  // Keep outlines visible at reduced on-screen zoom without changing export pixels.
  ctx.lineWidth = previewScale ? Math.max(style.outerWidth, 2.5 / previewScale) : style.outerWidth;
  ctx.strokeStyle = style.outline;
  ctx.stroke();
  ctx.lineWidth *= 0.68;
  ctx.strokeStyle = style.color;
  ctx.stroke();
}

function paint(ctx, width, height, preview = false) {
  const { naturalWidth: w, naturalHeight: h } = source;
  ctx.setTransform(width / w, 0, 0, height / h, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.imageSmoothingQuality = "high";
  ctx.drawImage(source, 0, 0);
  const previewScale = preview ? canvas.getBoundingClientRect().width / w : 0;
  ctx.lineCap = ctx.lineJoin = "round";
  const fitted = preview && stroke && stroke.mode !== "auto" && fitMark(stroke.points, stroke.mode, stroke.minimum);
  for (const mark of fitted ? [...marks, fitted] : marks) {
    ctx.beginPath();
    if (mark.kind === "box") ctx.rect(mark.x, mark.y, mark.width, mark.height);
    else {
      ctx.moveTo(mark.x, mark.y);
      ctx.lineTo(mark.toX, mark.toY);
    }
    strokePath(ctx, mark.color ?? localColor(mark), previewScale);
  }
  if (preview && stroke?.mode === "auto" && stroke.points.length > 1) {
    ctx.beginPath();
    ctx.moveTo(stroke.points[0].x, stroke.points[0].y);
    for (const p of stroke.points.slice(1)) ctx.lineTo(p.x, p.y);
    const first = stroke.points[0], last = stroke.points.at(-1);
    strokePath(ctx, localColor({ ...first, toX: last.x, toY: last.y }), previewScale);
  }
}

function drawSoon() {
  if (!source || pendingFrame) return;
  pendingFrame = true;
  requestAnimationFrame(() => {
    pendingFrame = false;
    paint(canvas.getContext("2d"), canvas.width, canvas.height, true);
  });
}

function sizePreview() {
  if (!source) return;
  const w = Math.max(1, stage.clientWidth - 16);
  const h = Math.max(1, stage.clientHeight - 16);
  const scale = Math.min(w / source.naturalWidth, h / source.naturalHeight, 3);
  const cssWidth = source.naturalWidth * scale;
  const cssHeight = source.naturalHeight * scale;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  canvas.style.width = cssWidth + "px";
  canvas.style.height = cssHeight + "px";
  canvas.width = Math.max(1, Math.round(cssWidth * dpr));
  canvas.height = Math.max(1, Math.round(cssHeight * dpr));
  drawSoon();
}

function position(event) {
  const r = canvas.getBoundingClientRect();
  return {
    x: Math.min(1, Math.max(0, (event.clientX - r.left) / r.width)) * source.naturalWidth,
    y: Math.min(1, Math.max(0, (event.clientY - r.top) / r.height)) * source.naturalHeight,
  };
}

function buttons() {
  undo.disabled = saving || !marks.length;
  copy.disabled = saving || !source;
  copy.textContent = marks.length ? "注釈付き画像をコピー" : "画像をコピー";
  for (const field of [color, weight, size]) field.disabled = saving || !source;
  for (const button of modes) button.disabled = saving;
}

canvas.onpointerdown = (event) => {
  if (!source || stroke || saving || event.button !== 0) return;
  canvas.setPointerCapture(event.pointerId);
  const scale = source.naturalWidth / canvas.getBoundingClientRect().width;
  stroke = { pointer: event.pointerId, mode, points: [position(event)], minimum: 7 * scale };
};
canvas.onpointermove = (event) => {
  if (stroke?.pointer !== event.pointerId) return;
  const p = position(event);
  if (stroke.points.length < 2048) stroke.points.push(p);
  else stroke.points[stroke.points.length - 1] = p;
  drawSoon();
};
canvas.onpointerup = (event) => {
  if (stroke?.pointer !== event.pointerId) return;
  stroke.points.push(position(event));
  const fitted = fitMark(stroke.points, stroke.mode, stroke.minimum);
  if (fitted) marks.push({ ...fitted, color: localColor(fitted) });
  status.textContent = fitted ? (fitted.kind === "box" ? "四角を追加しました。" : "直線を追加しました。") : "";
  stroke = null;
  buttons();
  drawSoon();
};
canvas.onpointercancel = canvas.onlostpointercapture = (event) => {
  if (stroke?.pointer !== event.pointerId) return;
  stroke = null;
  drawSoon();
};

for (const button of modes) button.onclick = () => {
  mode = button.dataset.mode;
  for (const item of modes) item.setAttribute("aria-pressed", item === button);
};
undo.onclick = () => {
  if (saving || !marks.length) return;
  marks.pop();
  status.textContent = "直前の注釈を取り消しました。";
  buttons();
  drawSoon();
};
function cancel() {
  if (!saving) void api.cancel();
}
document.getElementById("cancel").onclick = cancel;
document.addEventListener("keydown", (event) => {
  if (event.isComposing) return;
  if (event.key === "Escape") { event.preventDefault(); cancel(); }
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
    event.preventDefault();
    undo.onclick();
  }
});
function updateSizeLabel() {
  const output = sizeForCopy();
  sizeLabel.textContent = `${output.width} × ${output.height} px`;
  drawSoon();
}
for (const field of [color, weight]) field.onchange = drawSoon;
size.onchange = updateSizeLabel;

copy.onclick = async () => {
  if (!source || saving) return;
  saving = true;
  buttons();
  status.textContent = "画像をコピーしています…";
  try {
    const preset = size.value;
    const { width, height, scale } = sizeForCopy(preset);
    let content = sourcePng;
    if (scale < 1 || marks.length) {
      const out = document.createElement("canvas");
      out.width = width;
      out.height = height;
      paint(out.getContext("2d"), width, height);
      content = out.toDataURL("image/png").split(",")[1];
    }
    if (!content) throw new Error("コピーする画像を生成できませんでした。");
    const result = await api.copy(content, preset);
    if (result?.ok === false) throw new Error(result.error);
    status.textContent = "画像をコピーしました。";
  } catch (error) {
    status.textContent = error.message;
  } finally {
    saving = false;
    buttons();
  }
};

new ResizeObserver(sizePreview).observe(stage);
void (async () => {
  try {
    const clip = await api.load();
    if (clip?.ok === false) throw new Error(clip.error);
    const image = new Image();
    image.src = "data:image/png;base64," + clip.png;
    await image.decode();
    source = image;
    sourcePng = clip.png;
    // A tiny read-only snapshot is enough for estimating local contrast.
    const sample = document.createElement("canvas");
    const { naturalWidth: width, naturalHeight: height } = image;
    const scale = Math.min(1, 160 / Math.max(width, height));
    sample.width = Math.max(1, Math.round(width * scale));
    sample.height = Math.max(1, Math.round(height * scale));
    const ctx = sample.getContext("2d");
    ctx.drawImage(image, 0, 0, sample.width, sample.height);
    background = ctx.getImageData(0, 0, sample.width, sample.height);
    const longSide = Math.max(image.naturalWidth, image.naturalHeight);
    for (const option of size.options) {
      if ((option.value === "medium" && longSide <= 1200) || (option.value === "small" && longSide <= 800)) option.hidden = true;
    }
    size.options[0].textContent = longSide > 1600 ? "自動（長辺1600px）" : "自動（元サイズ）";
    updateSizeLabel();
    buttons();
    sizePreview();
  } catch (error) {
    status.textContent = error.message || "画像を読み込めませんでした。";
  }
})();
