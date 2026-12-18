"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { labelLayout, paintLabel } = require("../src/annotation-label");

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
  let dialog;
  let input;
  const element = () => ({
    style: {}, options: [{}, {}, {}, {}], value: "auto",
    clientWidth: 650, clientHeight: 500,
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 640, height: 480 }),
    setPointerCapture() {}, setAttribute() {}, matches: () => false,
    setCustomValidity() {},
    reset() { if (input) input.value = ""; },
    showModal() { this.open = true; },
    close() { this.open = false; this.onclose?.(); },
  });
  const elements = new Map();
  const byId = (id) => {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  };
  dialog = byId("label-dialog");
  input = byId("label-text");
  const getContext = (calls = []) => new Proxy({
    measureText: () => ({ width: 85 }),
    getImageData: () => ({ data: new Uint8ClampedArray(640 * 480 * 4), width: 640, height: 480 }),
  }, {
    get: (obj, key) => obj[key] ?? ((...args) => calls.push([key, ...args])),
  });
  const canvas = byId("image");
  canvas.getContext = () => getContext();
  const modes = ["auto", "text", "callout"].map(mode => ({ ...element(), dataset: { mode } }));
  const form = byId("label-form");
  const encoded = [];
  const context = {
    window: {
      annotationLabel: { paintLabel },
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
    requestAnimationFrame: () => {},
  };
  vm.runInNewContext(fs.readFileSync(require.resolve("../src/renderer/annotation.js"), "utf8"), context);
  await new Promise(resolve => setImmediate(resolve));
  const point = (clientX, clientY) => ({ clientX, clientY, pointerId: 1, button: 0 });
  const submit = (text) => {
    input.value = text;
    form.onsubmit({ preventDefault() {} });
  };
  modes[1].onclick();
  canvas.onpointerdown(point(100, 80));
  canvas.onpointerup(point(100, 80));
  assert.equal(dialog.open, true);
  submit("通常の文字");
  modes[2].onclick();
  canvas.onpointerdown(point(60, 50));
  canvas.onpointerup(point(200, 250));
  assert.equal(dialog.open, true);
  handlers.keydown({ key: "Escape" }); // Native dialog handles Esc, not the editor.
  assert.equal(cancellations, 0);
  submit("指示印付き");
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
});
