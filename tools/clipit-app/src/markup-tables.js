"use strict";

// Markdown (GFM) and AsciiDoc tables copied as source text. Both return rows of
// plain cell strings, or null when the whole text is not one such table.

const MAX_COLUMNS = 1000;
const MAX_CELLS = 250_000;

function contentLines(text) {
  const lines = text.split(/\r\n|\r|\n/);
  while (lines.length && !lines[0].trim()) lines.shift();
  while (lines.length && !lines.at(-1).trim()) lines.pop();
  return lines;
}

// Split one line on pipes that are not escaped with a backslash.
function splitPipes(line) {
  const cells = [];
  let value = "", endsWithPipe = false;
  for (let i = 0; i < line.length; i++) {
    const ch = line[i];
    endsWithPipe = false;
    if (ch === "\\" && i + 1 < line.length) { value += ch + line[++i]; continue; }
    if (ch === "|") { cells.push(value); value = ""; endsWithPipe = true; continue; }
    value += ch;
  }
  cells.push(value);
  return { cells, endsWithPipe };
}

function markdownCells(line) {
  const text = line.trim();
  if (!text.includes("|")) return null;
  const { cells, endsWithPipe } = splitPipes(text);
  if (text.startsWith("|")) cells.shift();
  if (endsWithPipe && cells.length > 1) cells.pop();
  return cells.map((cell) => cell.trim());
}

const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };

function decodeEntities(value) {
  return value.replace(/&(#\d+|#x[\da-f]+|[a-z]+);/gi, (entity, name) => {
    if (name[0] !== "#") {
      const key = name.toLowerCase();
      return Object.hasOwn(ENTITIES, key) ? ENTITIES[key] : entity;
    }
    const code = name[1] === "x" || name[1] === "X" ? parseInt(name.slice(2), 16) : Number(name.slice(1));
    return code > 0 && code <= 0x10ffff ? String.fromCodePoint(code) : entity;
  });
}

const decodeMarkdown = (value) => decodeEntities(value
  .replace(/\\([!-/:-@[-`{-~])/g, "$1")
  .replace(/<br\s*\/?>/gi, "\n"));

// decode turns the Markdown source of each cell into the string returned for it.
function markdownRows(text, decode = decodeMarkdown) {
  const lines = contentLines(text);
  if (lines.length < 2 || !lines[1].includes("|")) return null;
  const header = markdownCells(lines[0]);
  const delimiter = markdownCells(lines[1]);
  if (!header || !delimiter || header.length !== delimiter.length || header.length > MAX_COLUMNS) return null;
  if (!delimiter.every((cell) => /^:?-+:?$/.test(cell))) return null;
  const rows = [header];
  for (const line of lines.slice(2)) {
    const cells = markdownCells(line);
    if (!cells) return null;
    // GFM: extra cells are ignored and missing cells are empty.
    rows.push(header.map((_, i) => cells[i] ?? ""));
  }
  return rows.map((row) => row.map((cell) => decode(cell)));
}

// [duplicate*] or [colspan][.rowspan]+, then alignment and style, written right before "|".
const CELL_SPEC = /(^|\s)((?:(\d+)\*|(\d+)?(?:\.(\d+))?\+)?[<^>]?(?:\.[<^>])?[adehlmsv]?)$/;

function asciidocColumns(attributes) {
  const match = /\bcols\s*=\s*(?:"([^"]*)"|'([^']*)'|([^,\]\s]+))/.exec(attributes);
  if (!match) return 0;
  const value = (match[1] ?? match[2] ?? match[3]).trim();
  if (/^\d+$/.test(value)) return Number(value);
  return value.split(/[,;]/).reduce((sum, entry) => {
    const repeat = /^\s*(\d+)\*/.exec(entry);
    return sum + (repeat ? Number(repeat[1]) : 1);
  }, 0);
}

function asciidocCells(content) {
  const { cells: parts } = splitPipes(content);
  const cells = [];
  for (let i = 1; i < parts.length; i++) {
    const before = CELL_SPEC.exec(parts[i - 1]);
    const spec = before?.[2] ? before : null;
    if (spec) parts[i - 1] = parts[i - 1].slice(0, spec.index + spec[1].length);
    cells.push({
      repeat: Number(spec?.[3] ?? 1),
      colspan: Number(spec?.[4] ?? 1),
      rowspan: Number(spec?.[5] ?? 1),
      index: i,
    });
  }
  if (parts[0].trim()) return null;
  for (const cell of cells) {
    cell.text = parts[cell.index]
      .split("\n").map((line) => line.trim().replace(/(^|\s)\+$/, "").trimEnd()).join("\n")
      .trim().replace(/\\\|/g, "|");
  }
  return cells;
}

// CSV records of a ",===" table. A cell wrapped in quotes may hold commas and line breaks.
function csvRecords(text) {
  const field = /[ \t]*("[^"]*(?:""[^"]*)*"[ \t]*|[^,\n]*)(,|\n|$)/y;
  const records = [];
  let record = [];
  for (;;) {
    const [, value, end] = field.exec(text);
    record.push(value.trim().replace(/^"([\s\S]*)"$/, "$1").replace(/""/g, '"'));
    if (end === ",") continue;
    // A blank line between records is not a record.
    if (record.length > 1 || value.trim()) records.push(record);
    if (!end) return records;
    record = [];
  }
}

function asciidocRows(text) {
  const lines = contentLines(text);
  let start = 0, attributes = "";
  while (start < lines.length && /^\s*(\[.*\]|\.\S.*)\s*$/.test(lines[start])) {
    if (lines[start].trim().startsWith("[")) attributes += lines[start];
    start++;
  }
  const open = /^([|,:])(={3,})\s*$/.exec(lines[start] ?? "");
  if (!open || lines.length - start < 3 || lines.at(-1).trim() !== open[1] + open[2]) return null;
  const body = lines.slice(start + 1, -1);
  if (body.some((line) => /^[|,:!]={3,}\s*$/.test(line))) return null;

  if (open[1] !== "|") {
    // CSV (,===) and DSV (:===) tables: one row per record.
    const rows = open[1] === "," ? csvRecords(body.join("\n")) : body.filter((line) => line.trim())
      .map((line) => line.split(/(?<!\\):/).map((cell) => cell.trim().replace(/\\:/g, ":")));
    const width = asciidocColumns(attributes) || rows[0]?.length;
    if (!rows.length || !width || width > MAX_COLUMNS) return null;
    return rows.map((row) => Array.from({ length: width }, (_, i) => row[i] ?? ""));
  }

  const cells = asciidocCells(body.join("\n"));
  if (!cells?.length) return null;
  let width = asciidocColumns(attributes);
  if (!width) {
    // Without cols, the first non-blank line sets the column count.
    const first = asciidocCells(body.find((line) => line.trim()));
    width = first?.reduce((sum, cell) => sum + cell.repeat * cell.colspan, 0) ?? 0;
  }
  if (!width || width > MAX_COLUMNS || cells.length * width > MAX_CELLS) return null;

  const grid = [];
  const taken = new Set();
  let row = 0, column = 0;
  for (const cell of cells) {
    if (!cell.repeat || !cell.colspan || !cell.rowspan) return null;
    for (let copy = 0; copy < cell.repeat; copy++) {
      while (column >= width || taken.has(row + ":" + column)) {
        if (column >= width) { row++; column = 0; } else column++;
      }
      const span = Math.min(cell.colspan, width - column);
      if ((row + cell.rowspan) * width > MAX_CELLS) return null;
      for (let r = row; r < row + cell.rowspan; r++) {
        grid[r] ??= Array(width).fill("");
        for (let c = column; c < column + span; c++) taken.add(r + ":" + c);
      }
      grid[row][column] = cell.text;
      column += span;
    }
  }
  return Array.from(grid, (cellsInRow) => cellsInRow ?? Array(width).fill(""));
}

module.exports = { markdownRows, asciidocRows, decodeEntities };
