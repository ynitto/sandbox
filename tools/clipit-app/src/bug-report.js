"use strict";

const { formatOutput } = require("./formats");
const { markdownToHtml } = require("./markdown-html");

const MAX_SOURCE_LENGTH = 1024 * 1024;
const MAX_REPORT_LENGTH = 2 * MAX_SOURCE_LENGTH;

function referenceUrl(line) {
  if (!/^https?:\/\/[^\s<>]+$/i.test(line)) return false;
  const url = URL.parse(line);
  return Boolean(url && !url.username && !url.password);
}

function makeBugReport(texts) {
  if (!Array.isArray(texts) || !texts.length) throw new Error("ログやリンクを選んでください。");
  let length = 0;
  const logs = [];
  const links = new Set();
  for (const text of texts) {
    if (typeof text !== "string" || text.includes("\0")) throw new Error("報告に使えるテキストではありません。");
    length += text.length;
    if (length > MAX_SOURCE_LENGTH) throw new Error("報告の素材が大きすぎます。選択する件数を減らしてください。");
    if (!text.trim()) continue;
    const body = text.replace(/\r\n?/g, "\n");
    const lines = body.split("\n").map((line) => line.trim()).filter(Boolean);
    if (lines.every(referenceUrl)) {
      for (const line of lines) links.add(line);
    } else {
      // Don't extract URLs from within logs, or change indentation/blank lines.
      logs.push(formatOutput(body, "markdown-code"));
    }
  }
  if (!logs.length && !links.size) throw new Error("報告に使えるテキストがありません。");
  const sections = ["## 期待した結果\n\n（ここに記入）", "## 実際の結果\n\n（ここに記入）"];
  if (logs.length) sections.push("## エラー・ログ\n\n" + logs.join("\n\n"));
  if (links.size) sections.push("## 参照リンク\n\n" + [...links].map((link) => "- <" + link + ">").join("\n"));
  return sections.join("\n\n");
}

function validateBugReport(text) {
  if (typeof text !== "string" || !text.trim() || text.includes("\0") || text.length > MAX_REPORT_LENGTH) {
    throw new Error("報告本文が空か、大きすぎるか、コピーできない文字を含んでいます。");
  }
  return text;
}

function prepareBugReportCopy(input, formatted = false) {
  const text = validateBugReport(input);
  return { text, html: formatted === true ? markdownToHtml(text) : undefined };
}

module.exports = { makeBugReport, validateBugReport, prepareBugReportCopy };
