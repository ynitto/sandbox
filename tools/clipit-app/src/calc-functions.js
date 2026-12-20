"use strict";

(() => {
  // pi itself is rounded, so sin(pi) would show 1.2e-16 instead of 0. An angle written as an exact
  // multiple of π/2 takes its value from the table, indexed by the multiple modulo 4.
  function quarterTurn(x, values) {
    const multiple = Math.round(x / (Math.PI / 2));
    return x === multiple * (Math.PI / 2) ? values[((multiple % 4) + 4) % 4] : undefined;
  }
  const functions = new Map([
    ["sqrt", ["平方根", "81", Math.sqrt]],
    ["cbrt", ["立方根", "27", Math.cbrt]],
    ["abs", ["絶対値", "-12", Math.abs]],
    ["log10", ["常用対数", "1000", Math.log10]],
    ["ln", ["自然対数", "1", Math.log]],
    ["sin", ["サイン", "pi/2", (x) => quarterTurn(x, [0, 1, 0, -1]) ?? Math.sin(x)]],
    ["cos", ["コサイン", "pi", (x) => quarterTurn(x, [1, 0, -1, 0]) ?? Math.cos(x)]],
    // Reconstruct the pole because x % Math.PI can lose precision at 11π/2 and beyond.
    ["tan", ["タンジェント", "pi/4", (x) => quarterTurn(x, [0, NaN, 0, NaN]) ?? Math.tan(x)]],
  ]);
  // Shared so the help menu lists only syntax the calculator actually evaluates.
  const calcExamples = [
    { label: "累乗", before: "", argument: "2", after: "^3", selectionBefore: "(", selectionAfter: ")^3", selectExponent: true },
    ...Array.from(functions, ([name, [label, argument]]) =>
      ({ label, before: name + "(", argument, after: ")" })),
    { label: "円周率", before: "", argument: "pi", after: "", constant: true },
  ];

  function applyCalcExample(example, value, start, end) {
    if (example.constant) {
      const expression = value.slice(0, start) + example.argument + value.slice(end);
      const caret = start + example.argument.length;
      return { expression, start: caret, end: caret };
    }
    if (!value.trim()) {
      return { expression: example.before + example.argument + example.after,
        start: example.before.length, end: example.before.length + example.argument.length };
    }
    // Use the selected part or the whole expression. Reuse complete pasted expressions ending in "=".
    if (start === end) { start = 0; end = value.length; }
    const input = value.slice(start, end).trim().replace(/=$/, "");
    const before = example.selectionBefore ?? example.before;
    const after = example.selectionAfter ?? example.after;
    const prefix = value.slice(0, start) + before;
    const expression = prefix + input + after + value.slice(end);
    const caret = prefix.length + input.length + after.length;
    return { expression, start: caret - Number(Boolean(example.selectExponent)), end: caret };
  }

  if (typeof module === "undefined") Object.assign(globalThis, { calcExamples, applyCalcExample });
  else module.exports = { calcExamples, applyCalcExample, calcFunctions: new Map([...functions].map(([id, entry]) => [id, entry[2]])) };
})();
