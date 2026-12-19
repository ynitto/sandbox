"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { labelLayout, labelInputPosition, paintLabel, hitLabel, moveLabel } = require("../src/annotation-label");

test("labels stay inside the image even on the lower-right edge", () => {
  const box = labelLayout({ x: 490, y: 290 }, 500, 300, 24, 600);
  assert.ok(box.x >= 0 && box.y >= 0);
  assert.ok(box.x + box.w <= 500 && box.y + box.h <= 300);
  assert.ok(box.textWidth < 600);
  assert.equal(box.arrow, undefined);
});

test("a clamped callout moves away if it would cover the indicated point", () => {
  const target = { x: 485, y: 285 };
  const box = labelLayout({ x: 495, y: 294, target }, 500, 300, 24, 82);
  assert.ok(Math.hypot(box.arrow.x - target.x, box.arrow.y - target.y) > 0);
  assert.ok(box.x >= 0 && box.y >= 0 && box.x + box.w <= 500 && box.y + box.h <= 300);
});

test("rendering draws plain text without a box and points a callout at the exact target", () => {
  const calls = [];
  const ctx = new Proxy({ measureText: () => ({ width: 95 }) }, {
    get: (obj, key) => obj[key] ?? ((...args) => calls.push([key, ...args])),
  });
  paintLabel(ctx, { text: "要確認", x: 200, y: 90 }, 640, 480);
  assert.ok(calls.some(([name, value]) => name === "strokeText" && value === "要確認"));
  assert.ok(!calls.some(([name]) => name === "roundRect" || name === "lineTo"));
  calls.length = 0;
  paintLabel(ctx, { text: "ここ", x: 200, y: 90, target: { x: 78, y: 65 } }, 640, 480);
  assert.ok(calls.some(([name, x, y]) => name === "lineTo" && x === 78 && y === 65));
  assert.ok(calls.some(([name]) => name === "roundRect"));
  assert.ok(calls.some(([name, value]) => name === "fillText" && value === "ここ"));
});

test("the editor places words and callouts, exports a resized PNG, and undoes just the last label", async () => {
  const vm = require("node:vm");
  const fs = require("node:fs");
  const handlers = {};
  const copies = [];
  let cancellations = 0;
  let input;
  let focused;
  let frame;
  const preview = [];
  const element = () => ({
    style: {}, options: [{}, {}, {}, {}], value: "auto",
    clientWidth: 650, clientHeight: 500, offsetWidth: 190, offsetHeight: 34,
    focus() { focused = this; },
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 640, bottom: 480, width: 640, height: 480 }),
    setPointerCapture() {}, setAttribute() {}, matches: () => false,
    setCustomValidity() {},
    reset() { if (input) input.value = ""; },
  });
  const elements = new Map();
  const byId = (id) => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  input = byId("label-text");
  const getContext = (calls = []) => new Proxy({
    measureText: () => ({ width: 85 }),
    getImageData: () => ({ data: new Uint8ClampedArray(640 * 480 * 4), width: 640, height: 480 }),
  }, {
    get: (obj, key) => obj[key] ?? ((...args) => calls.push([key, ...args])),
  });
  const canvas = byId("image");
  canvas.getContext = () => getContext(preview);
  const modes = ["auto", "text", "callout"].map(mode => ({ ...element(), dataset: { mode } }));
  const form = byId("label-form");
  form.hidden = true;
  const encoded = [];
  const context = {
    window: {
      annotationLabel: require("../src/annotation-label"),
      annotationGeometry: require("../src/annotation-geometry"),
      annotationOptions: require("../src/annotation-options"),
      clipitAnnotation: {
        load: async () => ({ png: "original" }),
        copy: async (...args) => copies.push(args),
        cancel: async () => { cancellations++; },
      },
    },
    document: {
      getElementById: byId, querySelectorAll: () => modes, querySelector: () => false,
      addEventListener: (name, fn) => { handlers[name] = fn; },
      createElement: () => {
        const commands = [];
        return {
          getContext: () => getContext(commands),
          toDataURL() { encoded.push({ width: this.width, height: this.height, commands }); return "data:image/png;base64,rendered"; },
        };
      },
    },
    Image: class { naturalWidth = 1920; naturalHeight = 1440; async decode() {} },
    ResizeObserver: class { observe() {} },
    requestAnimationFrame: (fn) => { frame = fn; },
  };
  vm.runInNewContext(fs.readFileSync(require.resolve("../src/renderer/annotation.js"), "utf8"), context);
  await new Promise(resolve => setImmediate(resolve));
  const point = (clientX, clientY) => ({ clientX, clientY, pointerId: 1, button: 0 });
  const key = (key, extra = {}) => handlers.keydown({ key, target: input, preventDefault() {}, ...extra });
  modes[1].onclick();
  canvas.onpointerdown(point(100, 80));
  canvas.onpointerup(point(102, 81)); // A small hand movement still places plain text.
  assert.equal(form.hidden, false);
  assert.equal(focused, input);
  assert.equal(form.style.left, "100px");
  assert.equal(form.style.top, "80px");
  input.value = "通常の文字";
  input.oncompositionstart();
  key("Enter");
  key("Escape");
  assert.equal(form.hidden, false, "composition keys leave the inline input open");
  input.oncompositionend();
  key("Enter", { keyCode: 229 });
  assert.equal(form.hidden, false, "legacy IME event does not add a mark");
  key("Enter");
  assert.equal(form.hidden, true);
  assert.equal(focused, modes[1]);

  // Escape only cancels the draft, then the same mode is ready again.
  canvas.onpointerdown(point(150, 80));
  canvas.onpointerup(point(150, 80));
  input.value = "取り消す文字";
  key("Escape");
  assert.equal(cancellations, 0);
  assert.equal(form.hidden, true);

  // Dragging in the same Text mode makes a callout without switching tools.
  assert.equal(focused, modes[1]);
  canvas.onpointerdown(point(60, 50));
  canvas.onpointermove(point(200, 250));
  frame();
  assert.ok(preview.some(([name, x, y]) => name === "lineTo" && x === 180 && y === 150));
  canvas.onpointerup(point(200, 250));
  assert.equal(form.hidden, false);
  input.value = "指示印付き";
  byId("label-add").onclick();
  byId("output-size").value = "small";
  await byId("copy").onclick();
  assert.deepEqual(copies, [["rendered", "small"]]);
  const { width, height, commands } = encoded[0];
  assert.deepEqual([width, height], [800, 600]);
  assert.deepEqual(commands.filter(([name]) => name === "fillText").map(([, word]) => word), ["通常の文字", "指示印付き"]);
  assert.ok(commands.some(([name, x, y]) => name === "lineTo" && x === 180 && y === 150));
  byId("undo").onclick();
  await byId("copy").onclick();
  assert.deepEqual(encoded[1].commands.filter(([name]) => name === "fillText").map(([, word]) => word), ["通常の文字"]);

  modes[2].onclick(); // The explicit callout button is still available.
  canvas.onpointerdown(point(90, 100));
  canvas.onpointerup(point(92, 101));
  assert.equal(form.hidden, true, "clicking in the dedicated mode does not accidentally add plain text");
  canvas.onpointerdown(point(90, 100));
  canvas.onpointerup(point(200, 250));
  assert.equal(form.hidden, false);
  input.value = "専用ボタン";
  key("Enter");
  await byId("copy").onclick();
  assert.ok(encoded[2].commands.some(([name, x, y]) => name === "lineTo" && x === 270 && y === 300));

  const drag = (from, to) => {
    canvas.onpointerdown(from);
    canvas.onpointermove(to);
    canvas.onpointerup(to);
  };
  drag(point(205, 255), point(235, 275));
  frame();
  assert.ok(preview.some(([name, x, y]) => name === "arc" && x === 270 && y === 300));
  drag(point(90, 100), point(70, 60));
  const body = point(235, 275);
  drag(body, body);
  canvas.ondblclick(body);
  assert.equal(input.value, "専用ボタン");
  input.value = " 修正後 ";
  key("Enter");
  await byId("copy").onclick();
  const edited = encoded.at(-1).commands;
  assert.ok(edited.some(([name, x, y]) => name === "roundRect" && x === 690 && y === 810));
  assert.ok(edited.some(([name, x, y]) => name === "lineTo" && x === 210 && y === 180));
  assert.ok(edited.some(([name, word]) => name === "fillText" && word === "修正後"));
  assert.ok(!edited.some(([name]) => name === "arc" || name === "rect"));
  key("z", { ctrlKey: true });
  key("z", { ctrlKey: true });
  key("z", { ctrlKey: true });
  await byId("copy").onclick();
  assert.deepEqual(encoded.at(-1), encoded[2]);

  const plain = point(105, 85);
  drag(plain, plain);
  canvas.ondblclick(plain);
  assert.equal(input.value, "通常の文字");
  input.value = "  ";
  key("Enter");
  assert.equal(form.hidden, true);
  await byId("copy").onclick();
  assert.deepEqual(encoded.at(-1), encoded[2]);
});

test("hit testing uses visible bounds, stacking order and a separate target handle", () => {
  const ctx = { save() {}, restore() {}, measureText: () => ({ width: 80 }) };
  const text = { kind: "text", text: "abc", x: 499, y: 100 };
  const callout = { ...text, kind: "callout", target: { x: 20, y: 30 } };
  const at = (x, y) => hitLabel(ctx, [text, callout, { kind: "box" }], { x, y }, 500, 300, 7);
  assert.equal(at(200, 70), null);
  assert.equal(at(28, 30), null);
  const handle = at(25, 30);
  assert.equal(handle.part, "target");
  const moved = moveLabel(callout, handle, { x: 25, y: 30 }, { x: 35, y: 50 }, 500, 300);
  assert.deepEqual(moved, { ...callout, target: { x: 30, y: 50 } });
  assert.equal(at(450, 105).index, 1);
  const start = { x: 450, y: 105 };
  const hit = hitLabel(ctx, [text], start, 500, 300, 7);
  assert.deepEqual(moveLabel(text, hit, start, { x: 430, y: 115 }, 500, 300),
    { ...text, x: hit.box.x - 20, y: 110 });
});

test("the callout editor leaves the arrow tip visible after clamping to the lower-right edge", () => {
  const image = { left: 8, top: 8, right: 648, bottom: 388 };
  const stage = { width: 656, height: 396 };
  const form = { width: 272, height: 38 };
  const anchor = { x: 618, y: 368 };
  const tip = { x: 598, y: 353 };
  assert.deepEqual(labelInputPosition(anchor, null, image, stage, form), { x: 376, y: 350 });
  assert.deepEqual(labelInputPosition(anchor, { x: 330, y: 260 }, image, stage, form), { x: 376, y: 350 });
  assert.deepEqual(labelInputPosition(anchor, tip, image, stage, form), { x: 376, y: 303 });
  assert.deepEqual(tip, { x: 598, y: 353 });
});

test("the input can move outside a short image without leaving the stage", () => {
  const image = { left: 8, top: 90, right: 288, bottom: 135 };
  const stage = { width: 296, height: 225 };
  const form = { width: 272, height: 38 };
  assert.deepEqual(labelInputPosition({ x: 115, y: 100 }, { x: 145, y: 115 }, image, stage, form),
    { x: 16, y: 127 });
});
