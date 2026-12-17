"use strict";

// Formatted forms put on the clipboard beside a copy's plain text, so the application pasted into
// takes the one it reads: a document or mail a link or a table, a text field the text as copied.

const { markedTable, delimitedRows } = require("./formats");

const MAX_TABLE_TEXT = 1_000_000;

const escapeHtml = (text) =>
  text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");

// One http or https address and nothing else.
function linkHtml(text) {
  const value = text.trim();
  if (!value || /\s/.test(value) || !/^https?:\/\//i.test(value)) return null;
  let url;
  try { url = new URL(value); } catch { return null; }
  if (!["http:", "https:"].includes(url.protocol)) return null;
  return `<a href="${escapeHtml(url.href)}">${escapeHtml(value)}</a>`;
}

// An amount written with thousands separators, with a currency sign or unit around it: "¥1,200", "800,000円".
const GROUPED_NUMBER = /^[^\d,]*[-+]?\d{1,3}(,\d{3})+(\.\d+)?[^\d,]*$/;

// Prose with one comma per line would read as CSV, so a comma table takes no space beside a comma,
// and a column of amounts like "1,200" stays text: a spreadsheet would otherwise split each into two cells.
function commaRows(text) {
  const lines = text.split(/\r\n|\r|\n/);
  if (lines.every((line) => GROUPED_NUMBER.test(line.trim()))) return null;
  const rows = delimitedRows(text, ",");
  if (!rows || rows.some((row) => row.some((cell) => /^[ \t]|[ \t]$/.test(cell)))) return null;
  return rows;
}

// Tab separated, comma separated or a Markdown or AsciiDoc table of two rows or more.
function tableHtml(text) {
  if (text.length > MAX_TABLE_TEXT || !/[\r\n]/.test(text.trim())) return null;
  const source = text.replace(/^﻿/, "").replace(/(\r\n|\r|\n)+$/, "");
  const rows = markedTable(source) ?? commaRows(source);
  if (!rows || rows.length < 2) return null;
  const body = rows.map((row) => `<tr>${row.map((cell) => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`).join("");
  return `<table>${body}</table>`;
}

function textHtml(text) {
  return linkHtml(text) ?? tableHtml(text);
}

// The name a stored image takes when pasted into a folder: when it was copied, not its id.
function imageFileName(copiedAt) {
  const date = new Date(copiedAt);
  const at = Number.isNaN(date.getTime()) ? new Date() : date;
  const pad = (value) => String(value).padStart(2, "0");
  return `clipit-${at.getFullYear()}${pad(at.getMonth() + 1)}${pad(at.getDate())}-` +
    `${pad(at.getHours())}${pad(at.getMinutes())}${pad(at.getSeconds())}.png`;
}

module.exports = { linkHtml, tableHtml, textHtml, imageFileName };
