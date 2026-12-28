"use strict";

(() => {

// Values typed in the search box as ";today", ";now", ";uuid" or ";pw".
const GENERATE_COMMANDS = Object.freeze(["today", "now", "uuid", "pw"]);

function parseGenerateCommand(input) {
  if (typeof input !== "string") return null;
  const match = /^[;；]([a-z]+)$/i.exec(input.trim());
  const name = match?.[1].toLowerCase();
  return GENERATE_COMMANDS.includes(name) ? name : null;
}

const pad = (value) => String(value).padStart(2, "0");
const localDate = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;

// The same symbols as devkit pw, so a password made here passes the same rules.
const PASSWORD_SETS = Object.freeze([
  "abcdefghijklmnopqrstuvwxyz",
  "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
  "0123456789",
  "!@#$%^&*()-_=+[]{}:,.?",
]);
const PASSWORD_LENGTH = 16;

function password(randomInt) {
  const all = PASSWORD_SETS.join("");
  const pick = (set) => set[randomInt(set.length)];
  // One of each kind first, then any, shuffled so the kinds are not in a fixed place.
  const chars = PASSWORD_SETS.map(pick);
  while (chars.length < PASSWORD_LENGTH) chars.push(pick(all));
  for (let index = chars.length - 1; index > 0; index--) {
    const other = randomInt(index + 1);
    [chars[index], chars[other]] = [chars[other], chars[index]];
  }
  return chars.join("");
}

function generateCommandValue(name, options = {}) {
  const crypto = require("node:crypto");
  const now = options.now ?? new Date();
  switch (name) {
    case "today": return localDate(now);
    case "now": return `${localDate(now)} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
    case "uuid": return (options.randomUUID ?? crypto.randomUUID)();
    case "pw": return password(options.randomInt ?? crypto.randomInt);
    default: throw new Error("生成できない値です。");
  }
}

const TRACKING_KEYS = new Set(["fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "yclid", "_hsenc", "_hsmi", "vero_id", "wickedid"]);
const isTracking = (pair) => {
  const key = pair.split("=", 1)[0].toLowerCase();
  return key.startsWith("utm_") || TRACKING_KEYS.has(key);
};

// The query is cut by hand: rebuilding through URL would re-encode what the address was written with.
function cleanLink(text) {
  if (typeof text !== "string") return null;
  const url = text.trim();
  if (!/^https?:\/\/\S+$/i.test(url) || /&amp;/i.test(url)) return null;
  try {
    const parsed = new URL(url);
    // Signed/authenticated links may depend on the exact original query.
    // Do not try to clean them even if a tracking key also appears.
    if (parsed.username || parsed.password || [...parsed.searchParams.keys()].some((key) =>
      /^(?:x-amz-|x-goog-|sig(?:nature)?$|token$|access_token$|auth(?:orization)?$|hmac$|expires$|policy$|key-pair-id$|se$|sv$)/i.test(key))) return null;
  } catch {
    return null;
  }
  const hashAt = url.indexOf("#");
  const beforeHash = hashAt < 0 ? url : url.slice(0, hashAt);
  const hash = hashAt < 0 ? "" : url.slice(hashAt);
  const queryAt = beforeHash.indexOf("?");
  if (queryAt < 0) return null;
  const pairs = beforeHash.slice(queryAt + 1).split("&");
  const kept = pairs.filter((pair) => !isTracking(pair));
  if (kept.length === pairs.length) return null;
  const query = kept.join("&");
  return beforeHash.slice(0, queryAt) + (query ? `?${query}` : "") + hash;
}

const LEVEL = String.raw`(?:error|warning|warn|fatal|エラー|警告)`;
const TIMESTAMP = String.raw`(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?)?|\d{1,2}:\d{2}:\d{2}(?:[.,]\d+)?)(?:Z|[+-]\d{2}:?\d{2})?`;
// What a log writes before the level: a time, "[main]", "(pid 3)", "app.c:3:5:".
const PREFIX = String.raw`(?:${TIMESTAMP}|\[[^\]\n]*\]|\([^)\n]*\)|<[^>\n]*>|[^\s:()[\]<>]+:)`;
const LEVEL_END = String.raw`(?=[\s:：\]】）)>|!-]|$)`;
// A level counts only where a log puts it, so a sentence about "error handling" or 「エラーが出た」 is not one.
const LEVEL_LINES = [
  // Upper case on its own, as in "12:00:01 [main] ERROR Foo - failed" or "npm WARN deprecated".
  /(?<![\w-])(?:ERROR|WARNING|WARN|FATAL)(?![\w-])/,
  // In brackets anywhere: "[error]", "(Warn)", "【警告】".
  new RegExp(String.raw`[[(<【［（]\s*${LEVEL}\s*[\])>】］）]`, "i"),
  // Structured logs: level=error, "level":"warn", severity: fatal.
  new RegExp(String.raw`\b(?:level|severity|lvl)["']?\s*[=:]\s*["']?${LEVEL}(?![\p{L}\p{N}_])`, "iu"),
  // At the start, after what a log writes first, and followed by a colon: "Error: x", "a.c:3: warning: x", "エラー：x".
  new RegExp(String.raw`^\s*(?:${PREFIX}\s*)*${LEVEL}\s*[:：!]`, "i"),
  // Right after a time, with at most one name between: "2024-05-01 10:00:00 app error failed".
  new RegExp(String.raw`^\s*[[(]?${TIMESTAMP}[\])]?(?:\s*${PREFIX})*(?:\s+[\w.$-]+)?\s+${LEVEL}${LEVEL_END}`, "i"),
];
const isLevelLine = (line) => LEVEL_LINES.some((pattern) => pattern.test(line));

function errorLines(text) {
  const lines = text.split(/\r?\n/).filter((line) => line.trim());
  if (lines.length < 3) return null;
  const found = lines.filter(isLevelLine);
  if (!found.length || found.length === lines.length) return null;
  return found.join(text.includes("\r\n") ? "\r\n" : "\n");
}

const LINK = /https?:\/\/[^\s<>"'`（）「」『』【】〔〕［］｛｝。、，．！？：；]+/gi;

// Punctuation and a closer that only follow the address are not part of it; "(…)" inside it is.
function trimLink(url) {
  const open = { ")": url.split("(").length - 1, "]": url.split("[").length - 1 };
  const close = { ")": url.split(")").length - 1, "]": url.split("]").length - 1 };
  let end = url.length;
  for (;;) {
    const last = url[end - 1];
    if (/[.,;:!?*]/.test(last)) end--;
    else if (Object.hasOwn(open, last) && open[last] < close[last]) {
      close[last]--;
      end--;
    } else return url.slice(0, end);
  }
}

function linkLines(text) {
  const links = [...new Set(Array.from(text.matchAll(LINK), ([url]) => trimLink(url)).filter((url) => /^https?:\/\/[^/]/i.test(url)))];
  if (links.length < 2) return null;
  // A text that is only links already is what this would give.
  if (!/[\p{L}\p{N}]/u.test(text.replace(LINK, ""))) return null;
  return links.join(text.includes("\r\n") ? "\r\n" : "\n");
}

// The one step a copied text most likely wants: its error lines out of a log, or its links out of a page.
function extractOneStep(text) {
  if (typeof text !== "string") return null;
  const errors = errorLines(text);
  if (errors !== null) return { kind: "errors", label: "エラー行だけ貼る", text: errors };
  const links = linkLines(text);
  if (links !== null) return { kind: "links", label: "リンクだけ貼る", text: links };
  return null;
}

if (typeof module === "undefined") Object.assign(globalThis, { parseGenerateCommand, cleanLink, extractOneStep });
else module.exports = { GENERATE_COMMANDS, parseGenerateCommand, generateCommandValue, cleanLink, extractOneStep };
})();
