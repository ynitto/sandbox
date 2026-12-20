"use strict";

const { delimitedRows, markedTable } = require("./formats");
const { analyzeClipboardMath } = require("./clip-math");

// Leave recognized structured data on its existing panel path. HTML on an
// ordinary copy from a browser does not, by itself, make the text a table.
function usesTextWindow(clip) {
  if (clip?.kind !== "text" || typeof clip.text !== "string") return false;
  const source = clip.text.replace(/^\uFEFF/, "");
  const text = source.trim();
  if (!text || /<table(?:\s|>)/i.test(clip.html ?? "")) return false;
  if (/^[{\[]/.test(text)) {
    try { JSON.parse(text); return false; } catch { /* Not a JSON object or array. */ }
  }
  // Trimming a TSV can remove the delimiter of an empty first or last cell.
  if (source !== text && source.includes("\t") && delimitedRows(source, "\t")) return false;
  const hasLines = /[\r\n]/.test(text);
  if (markedTable(text) || (hasLines && delimitedRows(text, ",")?.length > 1)) return false;
  const math = analyzeClipboardMath(text);
  return math?.kind === "expression" ? /^[-+]?\d+(?:\.\d+)?$/.test(text) : math?.kind !== "table";
}

module.exports = { usesTextWindow };
