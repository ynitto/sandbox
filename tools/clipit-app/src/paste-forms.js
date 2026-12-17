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

// Lines of the text without blank lines at its ends, or null when it is too large or a single line.
function blockLines(text) {
  if (text.length > MAX_TABLE_TEXT) return null;
  const lines = text.replace(/^(?:[ \t]*\r?\n)+|\s+$/g, "").split(/\r?\n/);
  return lines.length >= 2 ? lines : null;
}

const BULLET = /^(?:[-*+][ \t]+|[•・●][ \t]*)(\S.*)$/;
const NUMBERED = /^(\d{1,3})[.)][ \t]+(\S.*)$/;

// Two lines or more that are all "- " (or "・") items, or all "1. " items, paste as a list where
// formatting is read: Teams, Outlook and Word keep the ">", "-" and "1." of pasted text as plain characters.
function listHtml(text) {
  const lines = blockLines(text);
  if (!lines) return null;
  for (const [pattern, tag] of [[BULLET, "ul"], [NUMBERED, "ol"]]) {
    const matches = lines.map((line) => pattern.exec(line));
    if (!matches.every(Boolean)) continue;
    let expected = 1;
    const items = matches.map((match) => {
      const number = tag === "ol" ? Number(match[1]) : expected;
      const value = number === expected ? "" : ` value="${number}"`;
      expected = number + 1;
      return `<li${value}>${escapeHtml(match.at(-1).trim())}</li>`;
    });
    return `<${tag}>${items.join("")}</${tag}>`;
  }
  return null;
}

// One fenced code block (```) and nothing else pastes as code, keeping its spaces, where formatting is read.
function codeHtml(text) {
  const lines = blockLines(text);
  if (!lines || lines.length < 3) return null;
  const open = /^(`{3,}|~{3,})[^`]*$/.exec(lines[0]);
  if (!open || lines.at(-1).trim() !== open[1]) return null;
  const body = lines.slice(1, -1);
  if (body.some((line) => line.trim().startsWith(open[1]))) return null;
  return `<pre><code>${escapeHtml(body.join("\n"))}</code></pre>`;
}

function textHtml(text) {
  return linkHtml(text) ?? codeHtml(text) ?? tableHtml(text) ?? quoteHtml(text) ?? listHtml(text);
}

// The name a stored image takes when pasted into a folder: when it was copied, not its id.
function imageFileName(copiedAt) {
  const date = new Date(copiedAt);
  const at = Number.isNaN(date.getTime()) ? new Date() : date;
  const pad = (value) => String(value).padStart(2, "0");
  return `clipit-${at.getFullYear()}${pad(at.getMonth() + 1)}${pad(at.getDate())}-` +
    `${pad(at.getHours())}${pad(at.getMinutes())}${pad(at.getSeconds())}.png`;
}

module.exports = { linkHtml, tableHtml, quoteHtml, listHtml, codeHtml, textHtml, imageFileName };
