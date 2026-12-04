"use strict";

const api = window.clipitAnnotation;
const { fitMark } = window.annotationGeometry;
const stage = document.getElementById("stage");
const canvas = document.getElementById("image");
const undo = document.getElementById("undo");
const copy = document.getElementById("copy");
const status = document.getElementById("status");
const modes = [...document.querySelectorAll("[data-mode]")];
const marks = [];
let source;
let mode = "auto";
let stroke;
let saving = false;
let pendingFrame = false;

function paint(ctx, width, height, preview = false) {
  const { naturalWidth: w, naturalHeight: h } = source;
  ctx.setTransform(width / w, 0, 0, height / h, 0, 0);
  ctx.clearRect(0, 0, w, h);
  ctx.drawImage(source, 0, 0);
  ctx.lineCap = ctx.lineJoin = "round";
  const fitted = preview && stroke?.mode !== "auto" && stroke && fitMark(stroke.points, stroke.mode, stroke.minimum);
  for (const mark of fitted ? [...marks, fitted] : marks) {
    ctx.beginPath();
    if (mark.kind === "box") ctx.rect(mark.x, mark.y, mark.width, mark.height);
    else {
      ctx.moveTo(mark.x, mark.y);
      ctx.lineTo(mark.toX, mark.toY);
    }
    ctx.lineWidth = mark.widthOnImage ?? stroke?.widthOnImage ?? 4;
    ctx.strokeStyle = "#fff";
    ctx.stroke();
    ctx.lineWidth *= 0.66;
    ctx.strokeStyle = "#ef3825";
    ctx.stroke();
  }
  if (preview && stroke?.mode === "auto" && stroke.points.length > 1) {
    ctx.beginPath();
    ctx.moveTo(stroke.points[0].x, stroke.points[0].y);
    for (const p of stroke.points.slice(1)) ctx.lineTo(p.x, p.y);
    ctx.lineWidth = stroke.widthOnImage * 0.66;
    ctx.strokeStyle = "#ef3825";
    ctx.stroke();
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
  const w = Math.max(1, stage.clientWidth - 24);
  const h = Math.max(1, stage.clientHeight - 24);
  const scale = Math.min(w / source.naturalWidth, h / source.naturalHeight, 2);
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
  copy.disabled = saving || !marks.length;
  for (const button of modes) button.disabled = saving;
}

canvas.onpointerdown = (event) => {
  if (!source || stroke || saving || event.button !== 0) return;
  canvas.setPointerCapture(event.pointerId);
  const scale = source.naturalWidth / canvas.getBoundingClientRect().width;
  stroke = { pointer: event.pointerId, mode, points: [position(event)], minimum: 7 * scale, widthOnImage: 6 * scale };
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
  if (fitted) marks.push({ ...fitted, widthOnImage: stroke.widthOnImage });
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
copy.onclick = async () => {
  if (!source || saving || !marks.length) return;
  saving = true;
  buttons();
  status.textContent = "画像をコピーしています…";
  try {
    const out = document.createElement("canvas");
    out.width = source.naturalWidth;
    out.height = source.naturalHeight;
    paint(out.getContext("2d"), out.width, out.height);
    const content = out.toDataURL("image/png").split(",")[1];
    if (!content) throw new Error("注釈画像を生成できませんでした。");
    const result = await api.copy(content);
    if (result?.ok === false) throw new Error(result.error);
    status.textContent = "注釈付き画像をコピーしました。";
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
    sizePreview();
  } catch (error) {
    status.textContent = error.message || "画像を読み込めませんでした。";
  }
})();
