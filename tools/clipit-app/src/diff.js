"use strict";

(() => {
  // ponytail: quadratic table; a larger changed part is shown as replaced. Use Myers' algorithm if that shows up in practice.
  const MAX_CELLS = 4_000_000;

  // Longest common subsequence as runs of { same, left, right }.
  function runs(left, right) {
    let start = 0;
    while (start < left.length && start < right.length && left[start] === right[start]) start++;
    let end = 0;
    while (end < left.length - start && end < right.length - start && left.at(-1 - end) === right.at(-1 - end)) end++;
    const a = left.slice(start, left.length - end);
    const b = right.slice(start, right.length - end);
    const result = [];
    const add = (same, removed, added) => {
      const last = result.at(-1);
      if (last?.same === same) {
        last.left.push(...removed);
        last.right.push(...added);
      } else result.push({ same, left: [...removed], right: [...added] });
    };
    for (const item of left.slice(0, start)) add(true, [item], [item]);
    if (a.length * b.length > MAX_CELLS) {
      result.push({ same: false, left: a, right: b });
    } else {
      const width = b.length + 1;
      const common = new Uint32Array((a.length + 1) * width);
      for (let i = a.length - 1; i >= 0; i--) {
        for (let j = b.length - 1; j >= 0; j--) {
          common[i * width + j] = a[i] === b[j] ? common[(i + 1) * width + j + 1] + 1 :
            Math.max(common[(i + 1) * width + j], common[i * width + j + 1]);
        }
      }
      let i = 0;
      let j = 0;
      while (i < a.length || j < b.length) {
        if (i < a.length && j < b.length && a[i] === b[j]) add(true, [a[i++]], [b[j++]]);
        else if (j === b.length || (i < a.length && common[(i + 1) * width + j] >= common[i * width + j + 1])) add(false, [a[i++]], []);
        else add(false, [], [b[j++]]);
      }
    }
    for (const item of left.slice(left.length - end)) add(true, [item], [item]);
    return result;
  }

  const segmenter = new Intl.Segmenter("ja", { granularity: "word" });
  const words = (line) => Array.from(segmenter.segment(line), ({ segment }) => segment);
  const whole = (line) => line === undefined ? null : [{ text: line, changed: false }];

  // Mark the words that differ, unless the two lines have little in common.
  function comparePair(left, right) {
    if (left === undefined || right === undefined || left.length + right.length > 10_000) return [whole(left), whole(right)];
    const parts = runs(words(left), words(right));
    const kept = parts.filter(({ same }) => same).flatMap((part) => part.left).join("").trim().length;
    if (kept * 3 < Math.max(left.trim().length, right.trim().length)) return [whole(left), whole(right)];
    const side = (key) => parts.filter((part) => part[key].length).map((part) => ({ text: part[key].join(""), changed: !part.same }));
    return [side("left"), side("right")];
  }

  // Sections of equal lines, and of changed rows whose left or right is null where only the other side has a line.
  function compareTexts(left, right) {
    const lines = (text) => text.replace(/\r\n?/g, "\n").replace(/\n$/, "").split("\n");
    return runs(lines(left), lines(right)).map((run) => run.same ? { same: true, lines: run.left } : {
      same: false,
      rows: Array.from({ length: Math.max(run.left.length, run.right.length) }, (_, index) => {
        const [before, after] = comparePair(run.left[index], run.right[index]);
        return { left: before, right: after };
      }),
    });
  }

  if (typeof module === "undefined") globalThis.compareTexts = compareTexts;
  else module.exports = { compareTexts };
})();
