"use strict";

const { evaluate } = require("./calc");
const { readTable } = require("./formats");

const missing = /^(?:N\/?A|NULL|[—–−-])$/i;
const decimalPattern = /^([+-]?)(\d+(?:\.\d*)?|\.\d+)(?:e([+-]?\d+))?$/i;
const pow10 = (exponent) => 10n ** BigInt(exponent);

// NFKC alone would read "10²" as 102 and "①100" as 1100. A superscript is a power; other such symbols are refused.
const SUPERSCRIPT = /[⁰¹²³⁴-⁹⁺⁻]+/g;
const NUMBER_SYMBOL = /[\p{No}⁺⁻⁼⁽⁾₊₋₌₍₎]/u;
function normalizeExpression(expression) {
  const text = expression.trim().replace(SUPERSCRIPT, (power) => {
    if (!/^[⁺⁻]?[⁰¹²³⁴-⁹]+$/.test(power)) throw new Error("使用できない文字があります。");
    return `^(${power.normalize("NFKC")})`;
  });
  if (NUMBER_SYMBOL.test(text)) throw new Error("使用できない文字があります。");
  return text.normalize("NFKC");
}

function decimal(text) {
  if (NUMBER_SYMBOL.test(text)) return null;
  let s = text.trim().normalize("NFKC").replaceAll("−", "-");
  if (/^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$/.test(s)) s = s.replaceAll(",", "");
  const m = decimalPattern.exec(s);
  if (!m || m[2].length > 128 || Math.abs(Number(m[3] ?? 0)) > 100) return null;
  const [whole, fraction = ""] = m[2].split(".");
  let scale = fraction.length - Number(m[3] ?? 0);
  let integer = BigInt((whole || "0") + fraction) * (m[1] === "-" ? -1n : 1n);
  if (scale < 0) { integer *= pow10(-scale); scale = 0; }
  return { integer, scale };
}

function stringify(integer, scale = 0) {
  const negative = integer < 0n;
  const digits = String(negative ? -integer : integer).padStart(scale + 1, "0");
  const whole = scale ? digits.slice(0, -scale) : digits;
  const fraction = scale ? digits.slice(-scale).replace(/0+$/, "") : "";
  return (negative ? "-" : "") + whole + (fraction ? "." + fraction : "");
}

function evaluateForDisplay(expression) {
  const normalized = normalizeExpression(expression).replaceAll("−", "-");
  if (/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(normalized) && !/^[+-]?0\d/.test(normalized)) {
    const literal = decimal(normalized);
    if (literal) return stringify(literal.integer, literal.scale);
  }
  return String(Number(evaluate(normalized).toPrecision(15)));
}

function divide(num, den, sourceScale, targetScale) {
  const n = (num < 0n ? -num : num) * pow10(targetScale - sourceScale);
  const approximate = n % den !== 0n;
  const rounded = (n + den / 2n) / den;
  return { value: stringify(num < 0n ? -rounded : rounded, targetScale), approximate };
}

function floorSqrt(n) {
  if (n <= 1n) return n;
  let x = 1n << BigInt(Math.ceil(n.toString(2).length / 2));
  for (;;) {
    const next = (x + n / x) / 2n;
    if (next >= x) return x;
    x = next;
  }
}

function stddev(num, den, scale) {
  const digits = Math.max(scale, 12);
  const n = num * pow10((digits - scale) * 2);
  const floor = floorSqrt(n / den);
  const rounded = n * 4n >= den * (2n * floor + 1n) ** 2n ? floor + 1n : floor;
  return { value: stringify(rounded, digits), approximate: rounded * rounded * den !== n };
}

function summarize(values) {
  const scale = values.reduce((max, v) => Math.max(max, v.scale), 0);
  const list = values.map(({ integer, scale: s }) => integer * pow10(scale - s))
    .sort((a, b) => a < b ? -1 : a > b ? 1 : 0);
  const n = BigInt(list.length);
  const sum = list.reduce((out, item) => out + item, 0n);
  const sq = list.reduce((out, item) => out + item * item, 0n);
  const varianceNum = sq * n - sum * sum;
  const min = list[0], max = list.at(-1), range = max - min;
  const quantile = (quarter) => {
    const offset = (list.length - 1) * quarter;
    const i = Math.floor(offset / 4), weight = BigInt(offset % 4);
    return divide(list[i] * (4n - weight) + (list[i + 1] ?? list[i]) * weight, 4n, scale, scale + 2).value;
  };
  const binCount = range === 0n ? 1 : Math.min(12, Math.max(3, Math.ceil(Math.sqrt(list.length))));
  const bins = Array(binCount).fill(0);
  for (const value of list) {
    const index = range === 0n ? 0 : Math.min(binCount - 1, Number((value - min) * BigInt(binCount) / range));
    bins[index]++;
  }
  return {
    count: list.length, sum: stringify(sum, scale), min: stringify(min, scale), max: stringify(max, scale),
    range: stringify(range, scale), median: quantile(2), q1: quantile(1), q3: quantile(3),
    mean: divide(sum, n, scale, Math.max(scale, 12)),
    populationVariance: divide(varianceNum, n * n, scale * 2, Math.max(scale * 2, 12)),
    populationStd: stddev(varianceNum, n * n, scale),
    sampleVariance: n === 1n ? null : divide(varianceNum, n * (n - 1n), scale * 2, Math.max(scale * 2, 12)),
    sampleStd: n === 1n ? null : stddev(varianceNum, n * (n - 1n), scale),
    bins,
  };
}

function axes(values, includeZero = false) {
  const scale = values.reduce((max, v) => Math.max(max, v.scale), 0);
  const numbers = values.map(({ integer, scale: s }) => integer * pow10(scale - s));
  let min = includeZero ? 0n : numbers[0], max = min;
  for (const number of numbers) {
    if (number < min) min = number;
    if (number > max) max = number;
  }
  const place = (number) => max === min ? 0.5 : Number((number - min) * 10_000n / (max - min)) / 10_000;
  return { numbers, positions: numbers.map(place), bounds: [stringify(min, scale), stringify(max, scale)],
    baseline: includeZero ? place(0n) : undefined };
}

function dateValue(text) {
  const s = text.trim();
  const parts = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:$|[T ])/i.exec(s);
  if (!parts) return null;
  // Date.parse rolls some impossible days into the next month. Validate the
  // calendar prefix independently so time-of-day and offset parsing stay unchanged.
  const [, year, month, day] = parts;
  const prefix = `${year}-${month.padStart(2, "0")}-${day.padStart(2, "0")}`;
  const midnight = new Date(prefix + "T00:00:00Z");
  if (!Number.isFinite(midnight.valueOf()) || !midnight.toISOString().startsWith(prefix)) return null;
  const number = Date.parse(s);
  return Number.isFinite(number) ? number : null;
}

function sample(items) {
  const limit = 60;
  if (items.length <= limit) return items;
  return Array.from({ length: limit }, (_, i) => items[Math.round(i * (items.length - 1) / (limit - 1))]);
}

// Uniform sampling can erase a short spike or dip in a line chart. Retain
// both extrema of each interior bucket, in series order, plus both endpoints.
function sampleLine(items, numbers) {
  if (items.length <= 60) return items;
  const buckets = 29; // 2 endpoints + up to 2 points per bucket
  const interior = items.length - 2;
  const points = [items[0]];
  for (let i = 0; i < buckets; i++) {
    const start = 1 + Math.floor(i * interior / buckets);
    const end = 1 + Math.floor((i + 1) * interior / buckets);
    let low = start, high = start;
    for (let j = start + 1; j < end; j++) {
      if (numbers[items[j].j] < numbers[items[low].j]) low = j;
      if (numbers[items[j].j] > numbers[items[high].j]) high = j;
    }
    points.push(items[Math.min(low, high)]);
    if (low !== high) points.push(items[Math.max(low, high)]);
  }
  points.push(items.at(-1));
  return points;
}

function describeChart(data, parsed, index, headings, column, findDates, findCategory) {
  const rowIndices = data.flatMap((_, i) => parsed[index][i] === null ? [] : [i]);
  const y = axes(rowIndices.map((i) => parsed[index][i]));
  const bar = axes(rowIndices.map((i) => parsed[index][i]), true);
  const dates = findDates.find(({ id, dates: values }) => id !== index &&
    rowIndices.length >= 2 && rowIndices.every((i) => values[i] !== null));
  const category = findCategory.find((id) => id !== index);
  const xColumn = parsed.findIndex((cells, id) => id !== index && rowIndices.filter((i) => cells[i] !== null).length >= 2);
  const numericPairs = xColumn === -1 ? [] : rowIndices.filter((i) => parsed[xColumn][i] !== null);
  const numeric = numericPairs.length ? axes(numericPairs.map((i) => parsed[xColumn][i])) : null;
  const rows = rowIndices.map((i, j) => ({ i, j,
    label: category === undefined ? String(i + 1) : data[i][category].trim() || String(i + 1),
    y: y.positions[j], barY: bar.positions[j] }));
  const ordered = dates ? [...rows].sort((a, b) => dates.dates[a.i] - dates.dates[b.i]) : rows;
  const first = ordered[0].i, last = ordered.at(-1).i;
  const span = dates ? dates.dates[last] - dates.dates[first] : 0;
  const line = ordered.map((row, i) => ({ ...row,
    x: span ? (dates.dates[row.i] - dates.dates[first]) / span : i / Math.max(1, ordered.length - 1),
    label: dates ? data[row.i][dates.id] : row.label }));
  const scatterRows = numeric ? new Map(numericPairs.map((i, j) => [i, numeric.positions[j]])) : null;
  const scatter = scatterRows ? rows.filter(({ i }) => scatterRows.has(i)).map((row) => ({ ...row, x: scatterRows.get(row.i) })) :
    rows.map((row, i) => ({ ...row, x: i / Math.max(1, rows.length - 1) }));
  return {
    defaultKind: dates && span ? "line" : category !== undefined && rows.length <= 24 ? "bar" :
      numeric ? "scatter" : "histogram",
    bars: sample(rows), line: sampleLine(line, y.numbers), scatter: sample(scatter),
    lineBounds: [line[0].label, line.at(-1).label],
    scatterBounds: numeric?.bounds ?? [String(rowIndices[0] + 1), String(rowIndices.at(-1) + 1)],
    scatterLabel: numeric ? headings[xColumn] : "行",
    lineLabel: dates ? headings[dates.id] : category !== undefined ? headings[category] : "行",
    barBounds: bar.bounds, barBaseline: bar.baseline, rows: rows.length, label: column.label,
  };
}

function analyzeClipboardMath(text, requestedHeader) {
  if (typeof text !== "string" || text.length > 1024 * 1024 || !text.trim()) return null;
  const trimmed = text.trim();
  // Preserve dates, months, postal codes and phone numbers as ordinary clips rather than minus expressions.
  if (!/[\r\n\t]/.test(trimmed) && trimmed.length <= 500) {
    try {
      const expression = normalizeExpression(trimmed);
      if (!/^pi$/i.test(expression) && !/^\d{2,4}[-/]\d{1,2}[-/]\d{1,4}$/.test(expression) &&
          !/^\d{1,2}([-/])\d{1,2}\1\d{4}$/.test(expression) && !/^\+\d{1,3}(?:-\d{1,4}){1,3}-\d{4}$/.test(expression) &&
          !/^0\d{1,3}-\d{1,4}-\d{3,4}$/.test(expression) &&
          !/^(?:19|20)\d{2}-(?:0[1-9]|1[0-2])$/.test(expression) && !/^\d{3}-\d{4}$/.test(expression)) {
        return { kind: "expression", expression, value: evaluateForDisplay(expression) };
      }
    } catch {}
  }

  let rows;
  // One copied column arrives as newline-delimited plain text. Read it first: a table would split "1,200" in two.
  const lines = trimmed.split(/\r\n|\r|\n/);
  if (lines.length >= 2 && lines.every((line, i) => {
    const value = line.trim();
    return !value || missing.test(value) || decimal(value) || (i === 0 && !/[,\t{[\]]/.test(value));
  })) {
    rows = lines.map((line) => [line]);
  } else {
    try { rows = readTable(text); }
    catch { return null; }
  }
  if (!rows.length || rows[0].length > 128 || rows.length * rows[0].length > 100_000) return null;
  const first = rows[0];
  const forceHeader = /^\s*(?:\{|\[\s*\{)/.test(trimmed);
  const autoHeader = first.some((entry, column) => {
    const heading = entry.trim();
    return heading && !missing.test(heading) && !decimal(heading) && rows.slice(1).some((row) => decimal(row[column]));
  });
  const hasHeader = forceHeader || (typeof requestedHeader === "boolean" ? requestedHeader : autoHeader);
  const data = hasHeader ? rows.slice(1) : rows;
  const headings = first.map((entry, i) => (hasHeader && entry.trim()) || (i + 1) + "列目");
  const parsed = headings.map((_, i) => data.map((row) => decimal(row[i])));
  const dates = [];
  const categories = [];
  for (let i = 0; i < first.length; i++) {
    if (parsed[i].some(Boolean)) continue;
    const labels = data.map((row) => row[i].trim());
    const dateColumn = labels.map(dateValue);
    if (dateColumn.filter((value) => value !== null).length >= 2) dates.push({ id: i, dates: dateColumn });
    else if (new Set(labels.filter(Boolean)).size >= 2 && labels.filter(Boolean).length >= Math.ceil(data.length * 0.8)) {
      categories.push(i);
    }
  }
  const columns = [];
  for (let i = 0; i < first.length; i++) {
    const numbers = parsed[i].filter(Boolean);
    if (numbers.length) {
      const column = {
        id: String(i), label: headings[i],
        ignored: data.length - numbers.length, ...summarize(numbers),
      };
      column.chart = describeChart(data, parsed, i, headings, column, dates, categories);
      columns.push(column);
    }
  }
  return columns.length ? { kind: "table", hasHeader, forceHeader, rows: data.length, columns } : null;
}

module.exports = { analyzeClipboardMath, evaluateForDisplay };
