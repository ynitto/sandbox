"use strict";

const { markdownRows, asciidocRows } = require("./markup-tables");

const FORMATS = Object.freeze([
  { id: "raw", label: "そのまま" },
  { id: "json", label: "JSON（整形）" },
  { id: "json-one-line", label: "JSON（1行）" },
  { id: "jsonl", label: "JSON Lines（1件／行）" },
  { id: "tsv", label: "TSV（表計算向け）" },
  { id: "transpose-tsv", label: "行と列を入れ替え（TSV）" },
  { id: "header-tsv", label: "表の先頭行だけ（TSV）" },
  { id: "csv", label: "CSV" },
  { id: "sql-in-list", label: "SQL IN リスト（1行1値）" },
  { id: "markdown-table", label: "Markdown表" },
  { id: "asciidoc-table", label: "AsciiDoc表" },
  { id: "markdown-code", label: "Markdownコードブロック" },
  { id: "markdown-collapsible-code", label: "折りたたみログ（GitHub）" },
]);

const dataError = "表にするには、JSONの配列・オブジェクト、Markdown／AsciiDocの表、または列数がそろったCSV／TSVが必要です。";
const isRawNumber = (item) => JSON.isRawJSON?.(item) === true;
const isRecord = (item) => item !== null && typeof item === "object" && !Array.isArray(item) && !isRawNumber(item);
const cell = (value) => value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);

function parseJson(text) {
  return JSON.parse(text.replace(/^\uFEFF/, ""), (_key, value, context) => {
    if (typeof value !== "number") return value;
    // Keep the original token, not the rounded double. IDs and decimals must
    // survive formatting unchanged, including exponent notation and -0.
    if (!context?.source || typeof JSON.rawJSON !== "function") {
      throw new Error("この実行環境ではJSONの数値を正確に変換できません。「そのまま」を選択してください。");
    }
    return JSON.rawJSON(context.source);
  });
}

function jsonRows(value) {
  const array = isRecord(value) ? [value] : value;
  if (!Array.isArray(array) || !array.length) throw new Error(dataError);
  if (array.every(isRecord)) {
    const keys = [...new Set(array.flatMap(Object.keys))];
    if (!keys.length) throw new Error(dataError);
    if (keys.length * (array.length + 1) > 250_000) throw new Error("表のセル数が多すぎます。");
    return [keys, ...array.map((row) => keys.map((key) => Object.hasOwn(row, key) ? cell(row[key]) : ""))];
  }
  if (array.every(Array.isArray) && array[0].length && array.every((row) => row.length === array[0].length)) {
    return array.map((row) => row.map(cell));
  }
  if (array.every((value) => !isRecord(value) && !Array.isArray(value))) {
    return [["値"], ...array.map((value) => [cell(value)])];
  }
  throw new Error(dataError);
}

// Delimiter detection is based on a valid, rectangular parse, not commas inside quoted cells.
function delimitedRows(text, separator) {
  let row = [], value = "", quoted = false, afterQuote = false;
  const rows = [];
  function appendCell() {
    row.push(value);
    value = "";
    afterQuote = false;
  }
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"' && text[i + 1] === '"') { value += '"'; i++; }
      else if (ch === '"') { quoted = false; afterQuote = true; }
      else value += ch;
    } else if (ch === separator) {
      appendCell();
    } else if (ch === "\r" || ch === "\n") {
      appendCell();
      rows.push(row);
      row = [];
      if (ch === "\r" && text[i + 1] === "\n") i++;
    } else if (ch === '"' && !value && !afterQuote) {
      quoted = true;
    } else {
      if (afterQuote || ch === '"') return null;
      value += ch;
    }
  }
  if (quoted) return null;
  if (row.length || value || afterQuote) { appendCell(); rows.push(row); }
  if (!rows.length || rows[0].length < 2 || !rows.every((item) => item.length === rows[0].length)) return null;
  return rows;
}

// Markup tables have explicit structure, so try them before guessing a delimiter.
function markedTable(text) {
  return markdownRows(text) ?? asciidocRows(text) ?? delimitedRows(text, "\t");
}

const textRows = (text) => markedTable(text) ?? delimitedRows(text, ",");

function readTable(input) {
  const text = input.replace(/^\uFEFF/, "");
  let value;
  try { value = parseJson(text); }
  catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    const rows = textRows(text);
    if (rows) return rows;
    throw new Error(dataError);
  }
  return jsonRows(value);
}

function generatedLines(text, command) {
  if (!["uuid", "ulid", "pw"].includes(command)) return null;
  const lines = text.replace(/\r?\n$/, "").split(/\r?\n/);
  const pattern = {
    uuid: /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i,
    ulid: /^[0-9A-HJKMNP-TV-Z]{26}$/i,
    pw: /^\S+$/,
  }[command];
  return lines.every((line) => pattern.test(line)) ? lines : null;
}

function jsonLines(text) {
  let values;
  try {
    const parsed = parseJson(text);
    values = Array.isArray(parsed) ? parsed : [parsed];
  } catch (error) {
    if (!(error instanceof SyntaxError)) throw error;
    const table = text.replace(/^\uFEFF/, "");
    const rows = textRows(table);
    if (!rows) throw new Error("JSON Linesには、有効なJSONか、ヘッダー付きの表（CSV／TSV／Markdown／AsciiDoc）が必要です。");
    const [header, ...data] = rows;
    const names = header.map((name) => name.trim());
    if (names.some((name) => !name) || new Set(names).size !== names.length) {
      throw new Error("JSON Linesにするには、列名を空欄にせず、それぞれ異なる名前にしてください。");
    }
    if (rows.length * names.length > 250_000) throw new Error("表のセル数が多すぎます。");
    // CSV/TSV cells stay strings: preserve identifiers, leading zeros, and empty cells.
    values = data.map((row) => Object.fromEntries(names.map((name, i) => [name, row[i]])));
  }
  if (!values.length) throw new Error("JSON Linesにするデータがありません。");
  return values.map((value) => JSON.stringify(value)).join("\n") + "\n";
}

// Plain-text single-column values only. Keep identifiers as strings and never
// infer numbers or NULL. Reject ambiguous tables and dialect-specific escapes.
function sqlInList(text) {
  const input = text.replace(/^\uFEFF/, "");
  const lines = input.replace(/(?:\r\n|\r|\n)$/, "").split(/\r\n|\r|\n/);
  if (!lines.some((line) => line.trim())) throw new Error("1行に1つの値をコピーしてください。");
  if (lines.length > 5000) throw new Error("値が多すぎます（最大5,000件）。");
  if (markedTable(input) || delimitedRows(input, ",")?.length > 1 ||
      lines.some((line) => /[\\\x00-\x1f\x7f]/.test(line))) {
    throw new Error("SQL IN リストには、タブ・制御文字・バックスラッシュを含まない1列のテキストが必要です。");
  }
  return "(" + lines.map((line) => "'" + line.replaceAll("'", "''") + "'").join(", ") + ")";
}

function markdownCode(text) {
  if (!text.trim()) throw new Error("コードブロックにするテキストがありません。");
  // Only a line that could be a closing fence matters. Use the shorter safe marker.
  let backticks = 3, tildes = 3;
  for (const [, marker] of text.matchAll(/^ {0,3}(`{3,}|~{3,})[ \t]*$/gm)) {
    if (marker[0] === "`") backticks = Math.max(backticks, marker.length + 1);
    else tildes = Math.max(tildes, marker.length + 1);
  }
  const fence = backticks <= tildes ? "`".repeat(backticks) : "~".repeat(tildes);
  const newline = /[\r\n]$/.test(text) ? "" : "\n";
  return `${fence}\n${text}${newline}${fence}`;
}

// cols and header are explicit, so a cell with line breaks cannot change the column count.
function asciidocTable(rows) {
  const escape = (value) => value.replaceAll("|", "\\|").replace(/[ \t]*(\r\n|\r|\n)/g, " +\n");
  const line = (row) => row.map((value) => value ? "| " + escape(value) : "|").join(" ");
  return [`[cols="${rows[0].length}*",options="header"]`, "|===", ...rows.map(line), "|==="].join("\n");
}

function formatOutput(text, format, command) {
  if (typeof text !== "string" || text.includes("\0")) throw new Error("コピーできるテキストではありません。");
  if (text.length > 4 * 1024 * 1024) throw new Error("変換するテキストが大きすぎます。");
  if (format === "sql-in-list") return sqlInList(text);
  if (format === "markdown-code") return markdownCode(text);
  if (format === "markdown-collapsible-code") {
    return `<details>\n\n<summary>ログ・コード</summary>\n\n${markdownCode(text)}\n\n</details>`;
  }
  const lines = generatedLines(text, command);
  if (format === "raw") return lines ? lines.join("\n") : text;
  if (lines) text = JSON.stringify(lines);
  if (format === "jsonl") return jsonLines(text);
  if (format === "json" || format === "json-one-line") {
    let parsed;
    try { parsed = parseJson(text); }
    catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      throw new Error("有効なJSONが必要です。コマンド出力なら、対応するコマンドで --json を指定してください。");
    }
    return JSON.stringify(parsed, null, format === "json" ? 2 : 0);
  }
  if (!["tsv", "transpose-tsv", "header-tsv", "csv", "markdown-table", "asciidoc-table"].includes(format)) throw new Error("出力形式が不明です。");
  let rows;
  if (format === "header-tsv") {
    const input = text.replace(/^\uFEFF/, "");
    const marked = markedTable(input);
    // A lone comma-separated sentence is ambiguous; require another CSV record.
    const csv = marked ? null : delimitedRows(input, ",");
    const table = marked ?? (csv?.length > 1 ? csv : null);
    if (!table || table[0].every((value) => !value.trim())) {
      throw new Error("先頭行に文字のある表が必要です。CSVは2行以上をコピーしてください。");
    }
    rows = [table[0]];
  } else {
    rows = readTable(text);
  }
  if (format === "transpose-tsv") {
    if (rows.length * rows[0].length > 250_000) throw new Error("表のセル数が多すぎます。");
    rows = rows[0].map((_, column) => rows.map((row) => row[column]));
  }
  if (format === "asciidoc-table") return asciidocTable(rows);
  if (format === "markdown-table") {
    const escape = (value) => value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;")
      .replaceAll("\\", "\\\\").replaceAll("|", "\\|").replace(/\r\n|\r|\n/g, "<br>");
    const header = rows[0].map((value) => escape(value)
      .replace(/[!*_~`\[\]]/g, (character) => `&#${character.charCodeAt(0)};`));
    const line = (row) => "| " + row.join(" | ") + " |";
    return [line(header), line(header.map(() => "---")), ...rows.slice(1).map((row) => line(row.map(escape)))].join("\n");
  }
  const separator = format === "csv" ? "," : "\t";
  const quote = (value) => value.includes(separator) || /["\r\n]/.test(value) ?
    '"' + value.replaceAll('"', '""') + '"' : value;
  return rows.map((row) => row.map(quote).join(separator)).join("\r\n");
}

module.exports = { FORMATS, formatOutput, readTable, markedTable, delimitedRows };
