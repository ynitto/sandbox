"use strict";

const api = window.clipitAnnotation;
const { paintLabel, paintArrow, measureLabel, hitLabel, moveLabel } = window.annotationLabel;
const { fitMark } = window.annotationGeometry;
const { outputSize, chooseColor, strokeStyle } = window.annotationOptions;
const stage = document.getElementById("stage");
const canvas = document.getElementById("image");
const undo = document.getElementById("undo");
const openPaint = document.getElementById("open-paint");
const copy = document.getElementById("copy");
const status = document.getElementById("status");
const hint = document.getElementById("hint");
const defaultHint = hint.textContent;
const maskHint = "黒塗りはコピー画像だけに適用され、元画像はクリップボードに残ります。";
const color = document.getElementById("stroke-color");
const weight = document.getElementById("stroke-width");
const size = document.getElementById("output-size");
const sizeLabel = document.getElementById("output-dimensions");
const modes = [...document.querySelectorAll("[data-mode]")];
const marks = [];
const changes = [];
let selected = -1;
let drag;
let editing = false;
const handleRadius = 7;

function setMark(mark, index = marks.length) {
  changes.push({ index, previous: marks[index] });
  marks[index] = mark;
}
const labelForm = document.getElementById("label-form");
const labelText = document.getElementById("label-text");
const isLabel = (mode) => mode === "text" || mode === "callout";
let pendingLabel;
let composingLabel = false;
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
  const style = strokeStyle(
    color.value === "auto" ? autoColor : color.value, weight.value, w, h, sizeForCopy().scale, previewScale,
  );
  ctx.lineWidth = style.outerWidth;
  ctx.strokeStyle = style.outline;
  ctx.stroke();
  ctx.lineWidth *= 0.68;
  ctx.strokeStyle = style.color;
  ctx.stroke();
}

function fillMasks(ctx, drawn, width, height, sourceWidth, sourceHeight) {
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = "#000";
  for (const mark of drawn) {
    if (mark.kind !== "mask") continue;
    const left = Math.floor(mark.x * width / sourceWidth);
    const top = Math.floor(mark.y * height / sourceHeight);
    const right = Math.ceil((mark.x + mark.width) * width / sourceWidth);
    const bottom = Math.ceil((mark.y + mark.height) * height / sourceHeight);
    ctx.fillRect(left, top, right - left, bottom - top);
  }
}

function calloutDraft(gesture) {
  if (!gesture || !isLabel(gesture.mode)) return null;
  const target = gesture.points[0];
  const last = gesture.points.at(-1);
  if (Math.hypot(target.x - last.x, target.y - last.y) < gesture.minimum) return null;
  return { kind: "callout", ...last, target };
}

function paint(ctx, width, height, preview = false) {
  const { naturalWidth: w, naturalHeight: h } = source;
  ctx.setTransform(width / w, 0, 0, height / h, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.imageSmoothingQuality = "high";
  if (!preview && (width < w || height < h) && marks.some(({ kind }) => kind === "mask")) {
    // Remove the covered source pixels before the resize filter can mix
    // their colors into pixels just outside the selected rectangle.
    const masked = document.createElement("canvas");
    masked.width = w;
    masked.height = h;
    const maskCtx = masked.getContext("2d");
    if (!maskCtx) throw new Error("黒塗り画像を作成できませんでした。");
    maskCtx.drawImage(source, 0, 0);
    fillMasks(maskCtx, marks, w, h, w, h);
    ctx.drawImage(masked, 0, 0);
  } else ctx.drawImage(source, 0, 0);
  const previewScale = preview ? canvas.getBoundingClientRect().width / w : 0;
  ctx.lineCap = ctx.lineJoin = "round";
  const fitted = preview && stroke && stroke.mode !== "auto" && !isLabel(stroke.mode) && fitMark(stroke.points, stroke.mode, stroke.minimum);
  const drawn = fitted ? [...marks, fitted] : marks;
  for (const mark of drawn) {
    if (mark.kind === "mask") continue;
    if (isLabel(mark.kind)) {
      paintLabel(ctx, mark, w, h);
      continue;
    }
    ctx.beginPath();
    if (mark.kind === "box") ctx.rect(mark.x, mark.y, mark.width, mark.height);
    else {
      ctx.moveTo(mark.x, mark.y);
      ctx.lineTo(mark.toX, mark.toY);
    }
    strokePath(ctx, mark.color ?? localColor(mark), previewScale);
  }
  if (preview && previewScale > 0) {
    const callout = calloutDraft(stroke) ?? (!editing && pendingLabel?.target ? pendingLabel : null);
    if (callout) paintArrow(ctx, callout, callout.target, 22 / previewScale);
  }
  if (preview && stroke?.mode === "auto" && stroke.points.length > 1) {
    ctx.beginPath();
    ctx.moveTo(stroke.points[0].x, stroke.points[0].y);
    for (const p of stroke.points.slice(1)) ctx.lineTo(p.x, p.y);
    const first = stroke.points[0], last = stroke.points.at(-1);
    strokePath(ctx, localColor({ ...first, toX: last.x, toY: last.y }), previewScale);
  }
  if (preview && previewScale > 0 && selected >= 0 && !editing) {
    const mark = marks[selected];
    const box = measureLabel(ctx, mark, w, h);
    ctx.save();
    ctx.beginPath();
    ctx.rect(box.x, box.y, box.w, box.h);
    if (mark.target) {
      const { x, y } = mark.target;
      const radius = handleRadius / previewScale;
      ctx.moveTo(x + radius, y);
      ctx.arc(x, y, radius, 0, Math.PI * 2);
    }
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 4 / previewScale;
    ctx.stroke();
    ctx.strokeStyle = "#0066cc";
    ctx.lineWidth = 2 / previewScale;
    ctx.stroke();
    ctx.restore();
  }
  // Cover the resized image and all annotation strokes. Paint on whole output
  // pixels so resampling or an antialiased edge cannot show through the mask.
  fillMasks(ctx, drawn, width, height, w, h);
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
  placeLabelInput();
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
  undo.disabled = saving || !!drag || !!stroke || !!pendingLabel || !marks.length;
  openPaint.disabled = saving || !source || Boolean(stroke) || !!pendingLabel || marks.length > 0;
  const masked = marks.some(({ kind }) => kind === "mask");
  copy.disabled = saving || !source || !!drag || !!stroke || !!pendingLabel || (mode === "mask" && !masked);
  copy.textContent = masked ? "黒塗り画像をコピー" : marks.length ? "注釈付き画像をコピー" : "画像をコピー";
  const instruction = {
    mask: "隠したい範囲をドラッグ。",
    text: "クリックで文字。指したい点から文字の位置へドラッグで吹き出し。",
    callout: "指したい点から、文字を置く場所までドラッグ。",
  }[mode] ?? defaultHint;
  const editHint = mode !== "mask" && marks.some(mark => isLabel(mark.kind))
    ? " 文字・吹き出しはドラッグで移動、ダブルクリックで編集。" : "";
  const inputHint = editing ? "Enterで更新、Escで取り消し。" : "Enterで追加、Escで入力を取り消し。";
  hint.textContent = (pendingLabel ? inputHint : instruction + editHint) + (mode === "mask" || masked ? " " + maskHint : "");
  size.disabled = saving || !source || !!pendingLabel;
  const settings = document.getElementById("stroke-settings");
  const disabled = saving || !source || mode === "mask" || isLabel(mode);
  if (disabled && settings.matches(":popover-open")) settings.hidePopover();
  document.getElementById("stroke-settings-button").disabled = color.disabled = weight.disabled = disabled;
  for (const button of modes) button.disabled = saving || !!pendingLabel;
}

function labelAt(point, scale) {
  if (mode === "mask") return null;
  if (marks.some(m => m.kind === "mask" && point.x >= m.x && point.x <= m.x + m.width &&
      point.y >= m.y && point.y <= m.y + m.height)) return null;
  return hitLabel(canvas.getContext("2d"), marks, point, source.naturalWidth, source.naturalHeight,
    handleRadius * scale, selected);
}

function updateDrag(event) {
  const { original, hit, start } = drag;
  marks[hit.index] = moveLabel(original, hit, start, position(event), source.naturalWidth, source.naturalHeight);
  drawSoon();
}

canvas.onpointerdown = (event) => {
  if (!source || stroke || drag || saving || pendingLabel || event.button !== 0) return;
  canvas.setPointerCapture(event.pointerId);
  const scale = source.naturalWidth / canvas.getBoundingClientRect().width;
  const start = position(event);
  const hit = labelAt(start, scale);
  selected = hit?.index ?? -1;
  if (hit) drag = { pointer: event.pointerId, original: marks[selected], hit, start };
  else stroke = { pointer: event.pointerId, mode, points: [start], minimum: 7 * scale };
  drawSoon();
  buttons();
};
canvas.onpointermove = (event) => {
  if (drag?.pointer === event.pointerId) return updateDrag(event);
  if (stroke?.pointer !== event.pointerId) return;
  const p = position(event);
  if (stroke.points.length < 2048) stroke.points.push(p);
  else stroke.points[stroke.points.length - 1] = p;
  drawSoon();
};
canvas.onpointerup = (event) => {
  if (drag?.pointer === event.pointerId) {
    updateDrag(event);
    if (marks[selected] !== drag.original) changes.push({ index: selected, previous: drag.original });
    drag = null;
    buttons();
    return;
  }
  if (stroke?.pointer !== event.pointerId) return;
  stroke.points.push(position(event));
  if (isLabel(stroke.mode)) {
    const callout = calloutDraft(stroke);
    const textDraft = stroke.mode === "text" ? { kind: "text", ...stroke.points[0] } : null;
    stroke = null;
    pendingLabel = callout ?? textDraft;
    buttons();
    drawSoon();
    if (!pendingLabel) {
      status.textContent = "指したい点から文字の位置までドラッグしてください。";
      return;
    }
    showLabelInput();
    return;
  }
  const fitted = fitMark(stroke.points, stroke.mode, stroke.minimum);
  if (fitted) setMark(fitted.kind === "mask" ? fitted : { ...fitted, color: localColor(fitted) });
  status.textContent = stroke.mode === "mask" ?
    (fitted ? "黒塗りを追加しました。" : "黒塗りなし。範囲を広めにドラッグしてください。") :
    fitted ? (fitted.kind === "box" ? "四角を追加しました。" : "直線を追加しました。") : "";
  stroke = null;
  buttons();
  drawSoon();
};
canvas.onpointercancel = canvas.onlostpointercapture = (event) => {
  if (drag?.pointer === event.pointerId) {
    marks[selected] = drag.original;
    drag = null;
    buttons();
    drawSoon();
    return;
  }
  if (stroke?.pointer !== event.pointerId) return;
  if (stroke.mode === "mask") status.textContent = "黒塗りを追加しませんでした。";
  stroke = null;
  buttons();
  drawSoon();
};

canvas.ondblclick = (event) => {
  if (selected < 0 || saving || stroke || drag || pendingLabel) return;
  const hit = labelAt(position(event), source.naturalWidth / canvas.getBoundingClientRect().width);
  if (hit?.index !== selected) return;
  pendingLabel = marks[selected];
  editing = true;
  showLabelInput();
};

function showLabelInput() {
  labelForm.reset();
  labelText.value = pendingLabel.text ?? "";
  labelText.setCustomValidity("");
  const action = editing ? "更新" : "追加";
  const confirm = document.getElementById("label-add");
  confirm.setAttribute("aria-label", action);
  confirm.title = action + " (Enter)";
  composingLabel = false;
  labelForm.hidden = false;
  placeLabelInput();
  labelText.focus({ preventScroll: true });
  buttons();
  drawSoon();
}

function placeLabelInput() {
  if (!pendingLabel || !source) return;
  const rect = canvas.getBoundingClientRect();
  const bounds = stage.getBoundingClientRect();
  const w = labelForm.offsetWidth, h = labelForm.offsetHeight;
  const x = rect.left - bounds.left + pendingLabel.x * rect.width / source.naturalWidth;
  const y = rect.top - bounds.top + pendingLabel.y * rect.height / source.naturalHeight;
  const minX = Math.min(rect.left - bounds.left, bounds.width - w - 8);
  const minY = Math.min(rect.top - bounds.top, bounds.height - h - 8);
  const maxX = Math.min(rect.right - bounds.left - w, bounds.width - w - 8);
  const maxY = Math.min(rect.bottom - bounds.top - h, bounds.height - h - 8);
  labelForm.style.left = Math.max(8, minX, Math.min(x, maxX)) + "px";
  labelForm.style.top = Math.max(8, minY, Math.min(y, maxY)) + "px";
}

function dismissLabel() {
  editing = false;
  pendingLabel = null;
  composingLabel = false;
  labelForm.hidden = true;
  buttons();
  modes.find((button) => button.dataset.mode === mode)?.focus({ preventScroll: true });
  drawSoon();
}

function addLabel() {
  if (!pendingLabel || composingLabel) return;
  const text = labelText.value.trim();
  if (editing) {
    if (text && text !== pendingLabel.text) {
      setMark({ ...pendingLabel, text }, selected);
      status.textContent = "文字を更新しました。";
    }
    dismissLabel();
    return;
  }
  if (!text) {
    labelText.setCustomValidity("文字を入力してください。");
    labelText.reportValidity();
    return;
  }
  setMark({ ...pendingLabel, text });
  status.textContent = pendingLabel.kind === "callout" ? "吹き出しを追加しました。" : "文字を追加しました。";
  dismissLabel();
}

labelForm.onsubmit = (event) => event.preventDefault();
document.getElementById("label-add").onclick = addLabel;
labelText.oninput = () => labelText.setCustomValidity("");
labelText.oncompositionstart = () => { composingLabel = true; };
labelText.oncompositionend = () => { composingLabel = false; };

for (const button of modes) button.onclick = () => {
  if (drag || stroke) return;
  selected = -1;
  drawSoon();
  mode = button.dataset.mode;
  for (const item of modes) item.setAttribute("aria-pressed", item === button);
  buttons();
};
undo.onclick = () => {
  if (undo.disabled) return;
  selected = -1;
  const { index, previous } = changes.pop();
  if (previous) marks[index] = previous;
  else marks.pop();
  status.textContent = "直前の注釈を取り消しました。";
  buttons();
  drawSoon();
};
openPaint.onclick = async () => {
  if (openPaint.disabled) return;
  saving = true;
  buttons();
  try {
    const result = await api.openPaint();
    if (result?.ok === false) throw new Error(result.error);
  } catch (error) {
    status.textContent = error.message || "ペイントを開けませんでした。";
    saving = false;
    buttons();
  }
};

function cancel() {
  if (!saving) void api.cancel();
}
document.getElementById("cancel").onclick = cancel;
document.addEventListener("keydown", (event) => {
  if (event.isComposing || event.keyCode === 229 || composingLabel) return;
  if (pendingLabel) {
    if (event.key === "Escape" || (event.key === "Enter" && event.target === labelText)) {
      event.preventDefault();
      if (event.key === "Escape") dismissLabel();
      else addLabel();
    }
    return; // Text undo belongs to the input, not the canvas.
  }
  if (event.key === "Escape" && !document.querySelector(":popover-open")) {
    event.preventDefault();
    cancel();
  }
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
  if (copy.disabled || !source || saving || stroke) return;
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
