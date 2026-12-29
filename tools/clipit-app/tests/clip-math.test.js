"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const { analyzeClipboardMath, evaluateForDisplay } = require("../src/clip-math");
const cols = (input, header) => analyzeClipboardMath(input, header).columns;

test("copied formulas and numbers are recognized but dates, phones and prose are ignored", () => {
  assert.deepEqual(analyzeClipboardMath("（12+8）×2"), { kind: "expression", expression: "(12+8)×2", value: "40" });
  assert.equal(analyzeClipboardMath("18.5").value, "18.5");
  assert.equal(analyzeClipboardMath("9007199254740993").value, "9007199254740993");
  assert.equal(analyzeClipboardMath("2026-12-04"), null);
  assert.equal(analyzeClipboardMath("090-1111-2222"), null);
  assert.equal(analyzeClipboardMath("report title"), null);
  for (const text of ["1/5/2024", "5-1-2024", "+81-90-1111-2222", "+1-202-555-0123", "0x10", "0x10+1"]) {
    assert.equal(analyzeClipboardMath(text), null, text);
  }
  for (const text of ["2026-12", "2026-01", "123-4567", "〒123-4567", "１２３－４５６７"]) assert.equal(analyzeClipboardMath(text), null, text);
  for (const [text, value] of [["2026-13", "2013"], ["2026/12", "168.833333333333"], ["1234-567", "667"], ["123 - 4567", "-4444"]]) {
    assert.equal(analyzeClipboardMath(text).value, value, text);
  }
  for (const [text, value] of [["100/50*2", "4"], ["+5-3-1", "1"], ["10x10", "100"], ["0 x 10", "0"]]) {
    assert.equal(analyzeClipboardMath(text).value, value, text);
  }
});
test("table metrics distinguish sample and population and exclude nonnumeric cells", () => {
  const [col] = cols("担当\t金額\nA\t1\nB\t2\nC\t3\nD\t4\nE\tN/A");
  assert.deepEqual([col.label, col.count, col.ignored, col.sum, col.mean.value, col.median], ["金額", 4, 1, "10", "2.5", "2.5"]);
  assert.deepEqual([col.q1, col.q3, col.populationVariance.value], ["1.75", "3.25", "1.25"]);
  assert.deepEqual(col.sampleStd, { value: "1.290994448736", approximate: true });
  assert.equal(col.bins.reduce((a, b) => a + b, 0), 4);
});
test("one-column clipboard data keeps numeric rows around missing values", () => {
  const [col] = cols("金額\n5\nN/A\n\n10");
  assert.deepEqual([col.label, col.count, col.ignored, col.sum], ["金額", 2, 2, "15"]);
});
test("headers can be overridden and one-value samples cannot have a sample stddev", () => {
  assert.equal(cols("2\t10\n3\t20", false)[0].sum, "5");
  assert.equal(cols("2\t10\n3\t20", true)[0].sum, "3");
  const [one] = cols('{"2019":6}');
  assert.equal(one.label, "2019");
  assert.equal(one.sampleStd, null);
  assert.equal(one.populationStd.value, "0");
});
test("decimal sums and variance between large numbers stay exact", () => {
  assert.equal(cols("値\n0.1\n0.2")[0].sum, "0.3");
  const [col] = cols("[9007199254740993,9007199254740994]");
  assert.equal(col.sum, "18014398509481987");
  assert.equal(col.mean.value, "9007199254740993.5");
  assert.equal(col.populationStd.value, "0.5");
  assert.equal(cols('項目,金額\nA,"1,234.56"\nB,0.44')[0].sum, "1235");
});
test("recommends date, categorical, paired numeric and single-column graph types", () => {
  const [dated] = cols("日付,売上\n2026-12-03,1\n2026-12-01,2\n2026-12-02,3");
  assert.equal(dated.chart.defaultKind, "line");
  assert.deepEqual(dated.chart.line.map((p) => p.label), ["2026-12-01", "2026-12-02", "2026-12-03"]);
  assert.equal(dated.chart.line[1].x, 0.5);
  const [category] = cols("区分,数値\nA,-2\nB,3");
  assert.equal(category.chart.defaultKind, "bar");
  assert.equal(category.chart.barBaseline, 0.4);
  assert.equal(cols("横,縦\n-1,4\n2,3")[0].chart.defaultKind, "scatter");
  assert.equal(cols("値\n-1\n0\n1")[0].chart.defaultKind, "histogram");
});

test("long chronological line charts keep short spikes and dips within the point limit", () => {
  const dates = Array.from({ length: 61 }, (_, i) =>
    new Date(Date.UTC(2026, 0, i + 1)).toISOString().slice(0, 10));
  // Feed newest first and verify sampling follows the chronological order.
  const chartFor = (spike) => cols("日付\t金額\n" + dates.map((date, i) =>
    date + "\t" + (i === 30 ? spike : 0)).reverse().join("\n"))[0].chart;

  for (const [spike, expectedY] of [[100, 1], [-100, 0]]) {
    const chart = chartFor(spike);
    const [first, last] = [chart.line[0], chart.line.at(-1)];
    assert.equal(chart.defaultKind, "line");
    assert.ok(chart.line.length <= 60);
    assert.deepEqual([first.label, first.x, last.label, last.x], [dates[0], 0, dates.at(-1), 1]);
    const peak = chart.line.find(({ label }) => label === "2026-01-31");
    assert.deepEqual(peak && [peak.x, peak.y], [0.5, expectedY]);
    assert.ok(chart.line.every(({ x }, i) => !i || x > chart.line[i - 1].x));
  }
});

test("impossible calendar dates fall back to row order without losing numeric values", () => {
  for (const [before, invalid, after] of [
    ["2026-02-27", "2026-02-30", "2026-03-01"],
    ["2026-02-27T09:00:00+09:00", "2026-02-30T09:00:00+09:00", "2026-03-01T09:00:00+09:00"],
    ["2100/2/28", "2100/2/29", "2100/3/1"],
  ]) {
    const [col] = cols(`日付\t金額\n${before}\t1\n${invalid}\t2\n${after}\t3`);
    assert.deepEqual([col.count, col.sum, col.chart.defaultKind], [3, "6", "histogram"]);
    assert.deepEqual(col.chart.line.map(({ label, x }) => [label, x]), [["1", 0], ["2", 0.5], ["3", 1]]);
  }
});

test("leap days, single-digit slash dates and timestamp offsets retain time-axis behavior", () => {
  const slash = ["2024/2/28", "2024/2/29", "2024/3/1"];
  const [leap] = cols("日付\t金額\n" + slash.map((date, i) => `${date}\t${i + 1}`).reverse().join("\n"));
  assert.equal(leap.chart.defaultKind, "line");
  assert.deepEqual(leap.chart.line.map(({ label }) => label), slash);

  const late = "2024-03-01T03:00:00Z";
  const early = "2024-03-01T04:00:00+09:00";
  const [offsets] = cols(`日付\t金額\n${late}\t1\n${early}\t2`);
  assert.equal(offsets.chart.defaultKind, "line");
  assert.deepEqual(offsets.chart.line.map(({ label }) => label), [early, late]);
});

test("line sampling retains bucket extrema when distinct values round to the same y", () => {
  const values = Array(61).fill(50000);
  values[0] = 0;
  values[60] = 100000;
  values[29] = 50001;
  values[30] = 50002;
  const { line } = cols("値\n" + values.join("\n"))[0].chart;
  assert.deepEqual(line.filter(({ i }) => i === 29 || i === 30).map(({ i, y }) => [i, y]),
    [[29, 0.5], [30, 0.5]]);
});

test("pasted scientific expressions go directly to the calculator", () => {
  assert.deepEqual(analyzeClipboardMath("ｓｑｒｔ（８１）＋２＾３"), {
    kind: "expression", expression: "sqrt(81)+2^3", value: "17",
  });
  assert.equal(analyzeClipboardMath("pi"), null);
  assert.equal(analyzeClipboardMath("sqrt(-9)"), null);
});

test("trigonometric expressions at multiples of π/2 display exact values", () => {
  const { evaluateForDisplay } = require("../src/clip-math");
  assert.equal(evaluateForDisplay("sin(pi)"), "0");
  assert.equal(evaluateForDisplay("cos(pi/2)"), "0");
  assert.equal(evaluateForDisplay("tan(pi)"), "0");
});
test("a column of amounts with thousands separators is one column", () => {
  for (const text of ["1,200\n3,400", "1,200\r\n3,400\r\n\r\n", "1,200\n800\n2,600"]) {
    const result = cols(text);
    assert.equal(result.length, 1, JSON.stringify(text));
    assert.equal(result[0].sum, "4600");
  }
  assert.equal(cols("10,20\n30,40").length, 2);
});
test("superscripts are powers, and other digit-like symbols are not silently joined to a number", () => {
  for (const [text, value] of [["10²", "100"], ["3×10²", "300"], ["10⁻³", "0.001"], ["2¹⁰", "1024"], ["(1+2)²", "9"], ["-5²", "-25"]]) {
    assert.equal(evaluateForDisplay(text), value, text);
    assert.equal(analyzeClipboardMath(text).value, value, text);
  }
  assert.equal(analyzeClipboardMath("10²").expression, "10^(2)");
  for (const text of ["2₊3", "2₋3", "2⁻⁻³", "2²⁺³", "10₂", "①100", "100①", "1½", "2⁺"]) {
    assert.throws(() => evaluateForDisplay(text), /使用できない|計算できない/, text);
    assert.equal(analyzeClipboardMath(text), null, text);
  }
  // A cell like this is ignored, as other text is, and a plain list holding one is not a list of numbers.
  assert.equal(analyzeClipboardMath("値\n5\n10²\n7"), null);
  const [col] = cols("項目\t値\nA\t5\nB\t10²\nC\t7");
  assert.deepEqual([col.count, col.ignored, col.sum], [2, 1, "12"]);
});
