"use strict";

const { calcFunctions } = require("./calc-functions");

const CALC_ERROR = "計算できない式です。";
const TOKEN = /(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:e[+-]?\d+)?|[a-z][a-z0-9]*|[π+*/()%^\-]|\s+/y;

function tokenize(expression) {
  const tokens = [];
  let depth = 0;
  let position = 0;
  while (position < expression.length) {
    TOKEN.lastIndex = position;
    const match = TOKEN.exec(expression);
    if (!match) throw new Error("使用できない文字があります。");
    position = TOKEN.lastIndex;
    const [token] = match;
    if (!token.trim()) continue;

    if (/^[a-z]/.test(token) && token !== "pi" && !calcFunctions.has(token)) {
      throw new Error("使用できない文字があります。");
    }
    const previous = tokens.at(-1);
    if (token === "(") depth++;
    if (token === ")" && --depth < 0) throw new Error("括弧が対応していません。");
    if (token === "%" && !(previous === ")" || previous === "pi" || previous === "π" || /^[.0-9]/.test(previous ?? ""))) {
      throw new Error("% の前に数値または括弧が必要です。");
    }
    if ((token === "*" || token === "/") && previous === token) {
      throw new Error("使用できない演算子です。");
    }
    tokens.push(token);
  }
  if (depth) throw new Error("括弧が対応していません。");
  return tokens;
}

function evaluate(expression) {
  // "x" also means multiplication, so 0x10 would quietly become 0 * 10.
  if (/(?<![\d.])0x[\da-f]/i.test(expression)) throw new Error("16進数は計算できません。");
  // Accept what people paste or type by habit: 1,500  2 x 3  1+2=
  const input = expression.trim().replace(/=$/, "").replace(/(\d),(?=\d{3}(?!\d))/g, "$1")
    .replace(/[xX×]/g, "*").replaceAll("÷", "/").replaceAll("−", "-").trim().toLowerCase();
  if (!input || input.length > 500) throw new Error("1～500文字の式を入力してください。");
  const tokens = tokenize(input);
  let index = 0;

  function finite(value) {
    if (!Number.isFinite(value)) throw new Error(CALC_ERROR);
    return value;
  }

  function atom() {
    const token = tokens[index++];
    let value;
    if (token === "(") {
      value = sum();
      if (tokens[index++] !== ")") throw new Error(CALC_ERROR);
    } else if (token === "pi" || token === "π") {
      value = Math.PI;
    } else if (calcFunctions.has(token)) {
      if (tokens[index++] !== "(") throw new Error(CALC_ERROR);
      const argument = sum();
      if (tokens[index++] !== ")") throw new Error(CALC_ERROR);
      value = finite(calcFunctions.get(token)(argument));
    } else {
      if (token === undefined || !/^[.0-9]/.test(token) || /^0+[1-9][0-9]*$/.test(token)) {
        throw new Error(CALC_ERROR);
      }
      value = finite(Number(token));
    }
    if (tokens[index] === "%") {
      index++;
      value /= 100;
    }
    return value;
  }

  function operand() {
    if (tokens[index] === "+") { index++; return operand(); }
    if (tokens[index] === "-") { index++; return -operand(); }
    let value = atom();
    // Right-associative, and higher precedence than unary signs: -2^2 is -(2^2).
    if (tokens[index] === "^") {
      index++;
      value = finite(value ** operand());
    }
    return value;
  }

  function product() {
    let value = operand();
    while (tokens[index] === "*" || tokens[index] === "/") {
      const operator = tokens[index++];
      const right = operand();
      value = finite(operator === "*" ? value * right : value / right);
    }
    return value;
  }

  function sum() {
    let value = product();
    while (tokens[index] === "+" || tokens[index] === "-") {
      const operator = tokens[index++];
      const right = product();
      value = finite(operator === "+" ? value + right : value - right);
    }
    return value;
  }

  const result = sum();
  if (index !== tokens.length) throw new Error(CALC_ERROR);
  return result;
}

module.exports = { evaluate };
