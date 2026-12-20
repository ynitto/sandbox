"use strict";

(() => {
  const clamp = (v, min, max) => Math.max(min, Math.min(max, v));

  function labelLayout({ x, y, target }, width, height, fontSize, measuredWidth) {
    const margin = Math.min(fontSize * .16, width / 8, height / 8);
    const padding = fontSize * (target ? .35 : .10);
    const w = Math.min(width - margin * 2, measuredWidth + padding * 2);
    const h = fontSize * 1.37;
    const left = (v) => clamp(v, margin, width - margin - w);
    const top = (v) => clamp(v, margin, height - margin - h);
    let box = { x: left(x), y: top(y), w, h };
    if (target) {
      const contains = ({ x, y }) => target.x >= x && target.x <= x + w && target.y >= y && target.y <= y + h;
      if (contains(box)) {
        const gap = fontSize * .5;
        const options = [
          { ...box, x: left(target.x + gap) },
          { ...box, x: left(target.x - gap - w) },
          { ...box, y: top(target.y + gap) },
          { ...box, y: top(target.y - gap - h) },
        ].filter((b) => !contains(b));
        options.sort((a, b) => Math.hypot(a.x - x, a.y - y) - Math.hypot(b.x - x, b.y - y));
        if (options.length) box = options[0];
      }
    }
    return {
      ...box, padding, textWidth: Math.max(1, w - padding * 2),
      arrow: target && {
        x: clamp(target.x, box.x, box.x + w),
        y: clamp(target.y, box.y, box.y + h),
      },
    };
  }

  // The HTML input is wider than the drawn label. Keep its own rectangle
  // clear of the tip without moving the annotation that will be copied.
  function labelInputPosition(anchor, target, image, stage, form) {
    const { width: w, height: h } = form;
    const minX = Math.max(8, Math.min(image.left, stage.width - w - 8));
    const minY = Math.max(8, Math.min(image.top, stage.height - h - 8));
    const maxX = Math.max(minX, Math.min(image.right - w, stage.width - w - 8));
    const maxY = Math.max(minY, Math.min(image.bottom - h, stage.height - h - 8));
    const x = clamp(anchor.x, minX, maxX);
    const y = clamp(anchor.y, minY, maxY);
    const initial = { x, y };
    if (!target) return initial;

    const clear = (p, gap) => target.x < p.x - gap || target.x > p.x + w + gap ||
      target.y < p.y - gap || target.y > p.y + h + gap;
    if (clear(initial, 12)) return initial;
    function nearest(left, top, right, bottom, offset) {
      const options = [
        { x: target.x - w - offset, y }, { x: target.x + offset, y },
        { x, y: target.y - h - offset }, { x, y: target.y + offset },
      ].filter(p => p.x >= left && p.x <= right && p.y >= top && p.y <= bottom && clear(p, 0));
      options.sort((a, b) => Math.hypot(a.x - x, a.y - y) - Math.hypot(b.x - x, b.y - y));
      return options[0];
    }
    return nearest(minX, minY, maxX, maxY, 12) ??
      nearest(8, 8, stage.width - w - 8, stage.height - h - 8, 12) ??
      nearest(8, 8, stage.width - w - 8, stage.height - h - 8, 1) ?? initial;
  }

  function paintArrow(ctx, from, target, size) {
    const { x: tx, y: ty } = target;
    const dx = tx - from.x;
    const dy = ty - from.y;
    const length = Math.hypot(dx, dy);
    if (!length) return;
    ctx.save();
    const a = Math.atan2(dy, dx);
    const tip = Math.min(size * .48, length);
    ctx.beginPath();
    ctx.moveTo(from.x, from.y);
    ctx.lineTo(tx, ty);
    ctx.moveTo(tx - tip * Math.cos(a - .52), ty - tip * Math.sin(a - .52));
    ctx.lineTo(tx, ty);
    ctx.lineTo(tx - tip * Math.cos(a + .52), ty - tip * Math.sin(a + .52));
    ctx.lineJoin = ctx.lineCap = "round";
    ctx.lineWidth = size * .2;
    ctx.strokeStyle = "#fff";
    ctx.stroke();
    ctx.lineWidth = size * .1;
    ctx.strokeStyle = "#101820";
    ctx.stroke();
    ctx.restore();
  }

  function measureLabel(ctx, mark, width, height) {
    const shortSide = Math.min(width, height);
    const fontSize = Math.min(shortSide * .35, clamp(Math.max(width, height) * .025, 14, 96));
    ctx.save();
    const font = `600 ${fontSize}px system-ui, sans-serif`;
    ctx.font = font;
    const box = labelLayout(mark, width, height, fontSize, ctx.measureText(mark.text).width);
    ctx.restore();
    return { ...box, font, fontSize };
  }

  function hitLabel(ctx, marks, point, width, height, radius, selected) {
    const nearTarget = (mark) => mark?.target &&
      Math.hypot(point.x - mark.target.x, point.y - mark.target.y) <= radius;
    if (nearTarget(marks[selected])) return { index: selected, part: "target" };
    for (let index = marks.length - 1; index >= 0; index--) {
      const mark = marks[index];
      if (mark.kind !== "text" && mark.kind !== "callout") continue;
      const box = measureLabel(ctx, mark, width, height);
      if (point.x >= box.x && point.x <= box.x + box.w &&
          point.y >= box.y && point.y <= box.y + box.h) {
        return { index, part: "body", box };
      }
      if (nearTarget(mark)) return { index, part: "target" };
    }
    return null;
  }

  function moveLabel(mark, hit, start, point, width, height) {
    const origin = hit.part === "target" ? mark.target : hit.box;
    const x = clamp(origin.x + (point.x - start.x), 0, width);
    const y = clamp(origin.y + (point.y - start.y), 0, height);
    if (x === origin.x && y === origin.y) return mark;
    return hit.part === "target" ? { ...mark, target: { x, y } } : { ...mark, x, y };
  }

  function paintLabel(ctx, mark, width, height) {
    const box = measureLabel(ctx, mark, width, height);
    const { fontSize } = box;
    ctx.save();
    ctx.font = box.font;
    ctx.textBaseline = "middle";
    const ink = "#101820";
    const paper = "#fff";
    if (box.arrow) {
      paintArrow(ctx, box.arrow, mark.target, fontSize);
      ctx.beginPath();
      ctx.roundRect(box.x, box.y, box.w, box.h, fontSize * .23);
      ctx.fillStyle = ink;
      ctx.fill();
      ctx.lineWidth = fontSize * .08;
      ctx.strokeStyle = paper;
      ctx.stroke();
    } else {
      ctx.lineJoin = "round";
      ctx.lineWidth = fontSize * .14;
      ctx.strokeStyle = ink;
      ctx.strokeText(mark.text, box.x + box.padding, box.y + box.h / 2, box.textWidth);
    }
    ctx.fillStyle = paper;
    ctx.fillText(mark.text, box.x + box.padding, box.y + box.h / 2, box.textWidth);
    ctx.restore();
  }

  const api = { labelLayout, labelInputPosition, measureLabel, hitLabel, moveLabel, paintLabel, paintArrow };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else globalThis.annotationLabel = api;
})();
