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

// Prose with one comma per line would read as CSV, so a comma table takes no space beside a comma.
function commaRows(text) {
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

// Lines that all start with "> " (or are a lone ">") paste as a quote where formatting is read, as in
// Teams or Outlook, which show the ">" of pasted text as it is. Text fields still get the ">" lines.
function quoteHtml(text) {
  const lines = text.replace(/^(?:[ \t]*\r?\n)+|\s+$/g, "").split(/\r?\n/);
  if (!lines[0] || text.length > MAX_TABLE_TEXT || !lines.every((line) => /^>(?: |$)/.test(line))) return null;
  const paragraphs = [];
  let current = [];
  for (const line of lines.map((item) => item.slice(2))) {
    if (line.trim()) {
      current.push(escapeHtml(line).replace(/^ +/, (spaces) => "&nbsp;".repeat(spaces.length)));
      continue;
    }
    if (current.length) paragraphs.push(current);
    current = [];
  }
  if (current.length) paragraphs.push(current);
  if (!paragraphs.length) return null;
  return `<blockquote>${paragraphs.map((paragraph) => `<p>${paragraph.join("<br>")}</p>`).join("")}</blockquote>`;
}

function textHtml(text) {
  return linkHtml(text) ?? tableHtml(text) ?? quoteHtml(text);
}

// The name a stored image takes when pasted into a folder: when it was copied, not its id.
function imageFileName(copiedAt) {
  const date = new Date(copiedAt);
  const at = Number.isNaN(date.getTime()) ? new Date() : date;
  const pad = (value) => String(value).padStart(2, "0");
  return `clipit-${at.getFullYear()}${pad(at.getMonth() + 1)}${pad(at.getDate())}-` +
    `${pad(at.getHours())}${pad(at.getMinutes())}${pad(at.getSeconds())}.png`;
}

module.exports = { linkHtml, tableHtml, quoteHtml, textHtml, imageFileName };
