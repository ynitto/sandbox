"use strict";

const assert = require("node:assert/strict");
const { test } = require("node:test");
const { evaluate } = require("../src/calc");

test("arithmetic precedence, percentages, decimals and unary signs", () => {
  const cases = [
    ["1+2*3", 7],
    ["(12 + 8) × 50%", 10],
    ["50%", 0.5],
    ["16 ÷ 4 / 2", 2],
    [".25 + 1.5", 1.75],
    ["−(2 + 3) + +1", -4],
    ["1 - -2", 3],
    ["1,500 x 1.1", 1650.0000000000002],
    ["1,234,567 + 1", 1234568],
    ["2X3 =", 6],
  ];
  for (const [input, expected] of cases) assert.equal(evaluate(input), expected, input);
});

test("invalid expressions report the reason", () => {
  const cases = [
    ["1+a", /使用できない文字/],
    ["0x10", /16進数/],
    ["(1+2", /括弧が対応/],
    ["1+2)", /括弧が対応/],
    ["1/0", /計算できない式/],
    ["1+ ", /計算できない式/],
    ["1 2", /計算できない式/],
    ["2**3", /使用できない演算子/],
    ["1,50 + 1", /使用できない文字/],
    ["=", /1～500文字/],
    ["50%%", /% の前/],
    ["9".repeat(309), /計算できない式/],
    ["", /1～500文字/],
    ["1".repeat(501), /1～500文字/],
  ];
  for (const [input, expected] of cases) assert.throws(() => evaluate(input), expected, input);
});

test("powers are right-associative and bind before unary minus and multiplication", () => {
  for (const [input, expected] of [
    ["2^3^2", 512], ["-2^2", -4], ["(-2)^2", 4], ["2^-3", 0.125],
    ["2*3^2+1", 19], ["2^50%", Math.SQRT2], ["1.2e-4 * 1e4", 1.2],
  ]) assert.ok(Math.abs(evaluate(input) - expected) < 1e-12, input);
});

test("all displayed function examples and constants are evaluated", () => {
  const { calcExamples } = require("../src/calc-functions");
  const expected = [8, 9, 3, 12, 3, 0, 1, -1, 1, Math.PI];
  assert.equal(calcExamples.length, expected.length);
  calcExamples.forEach(({ before, argument, after }, index) => {
    const example = before + argument + after;
    assert.ok(Math.abs(evaluate(example) - expected[index]) < 1e-12, example);
  });
  assert.equal(evaluate("SQRT(abs(-1,600)) + sin(π/2)"), 41);
  assert.equal(evaluate("sqrt(81)% + cos(0)"), 1.09);
});

test("functions reject invalid domains, overflow and unknown syntax", () => {
  for (const expression of [
    "sqrt(-1)", "ln(0)", "log10(-1)", "tan(pi/2)", "10^1000", "0^-2",
    "sqrt()", "sqrt 9", "sqrt(2,3)", "cos(1)2", "pi()", "Math.sqrt(9)", "constructor(1)",
  ]) assert.throws(() => evaluate(expression), /計算できない|使用できない/, expression);
});

test("examples select a sample number, wrap a selection or edit the power", () => {
  const { calcExamples, applyCalcExample } = require("../src/calc-functions");
  const [power, root] = calcExamples;
  assert.deepEqual(applyCalcExample(root, "", 0, 0), { expression: "sqrt(81)", start: 5, end: 7 });
  const wrapped = applyCalcExample(root, "1+9*4", 2, 3);
  assert.equal(wrapped.expression, "1+sqrt(9)*4");
  assert.equal(evaluate(wrapped.expression), 13);
  assert.equal(applyCalcExample(root, "9 + 7=", 6, 6).expression, "sqrt(9 + 7)");
  const squared = applyCalcExample(power, "2+3", 3, 3);
  assert.equal(squared.expression, "(2+3)^3");
  assert.equal(squared.expression.slice(squared.start, squared.end), "3");
  assert.equal(applyCalcExample(calcExamples.at(-1), "2*", 2, 2).expression, "2*pi");
});

test("tangent rejects odd multiples of π/2 but accepts nearby angles", () => {
  for (const expression of ["tan(11*pi/2)", "tan(-13*π/2)"]) {
    assert.throws(() => evaluate(expression), /計算できない/, expression);
  }
  assert.equal(evaluate("tan(11*pi/2 + 1e-12)"), Math.tan(11 * Math.PI / 2 + 1e-12));
});

test("sine, cosine and tangent are exact at multiples of π/2", () => {
  for (const [input, expected] of [
    ["sin(pi)", 0], ["sin(2*pi)", 0], ["sin(-pi)", 0], ["sin(3*pi/2)", -1], ["sin(5*pi/2)", 1],
    ["cos(pi/2)", 0], ["cos(3*pi/2)", 0], ["cos(-pi/2)", 0], ["cos(2*pi)", 1], ["cos(pi)", -1],
    ["tan(pi)", 0], ["tan(-2*pi)", 0], ["sin(pi)+1", 1],
  ]) assert.equal(evaluate(input), expected, input);
  // Angles that are not exact multiples keep the ordinary result.
  assert.equal(evaluate("sin(pi + 1e-9)"), Math.sin(Math.PI + 1e-9));
  assert.equal(evaluate("cos(1)"), Math.cos(1));
});
