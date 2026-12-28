"use strict";

const { maskSecrets } = require("./mask");
const { reflow, stripEmoji, normalizeBullets, normalizeSpaces, removeDecorativeRules,
  removeGutter, removeDuplicateProse, mapProseLinks, protectLiteralLines } = require("./agent-text");
const { cleanLink } = require("./one-step-text");

const CLEANERS = Object.freeze([
  { id: "auto", label: "おまかせ", key: "Shift+Enter" },
  { id: "outer", label: "前後を切る" },
  { id: "plain", label: "プレーンテキスト" },
  { id: "rich", label: "書式付きにする" },
  { id: "emphasis", label: "強調だけ外す" },
  { id: "indent", label: "インデントをそろえる" },
  { id: "blank-lines", label: "空行を取り除く" },
  { id: "reflow", label: "改行位置を整える" },
  { id: "emoji", label: "絵文字を取り除く" },
  { id: "bullets", label: "箇条書き記号をそろえる" },
  { id: "spaces", label: "余分なスペースを取り除く" },
  { id: "decorative-rules", label: "装飾罫線を取り除く" },
  { id: "gutter", label: "行番号を取り除く" },
  { id: "duplicate-prose", label: "重複する行・段落を取り除く" },
  { id: "tracking", label: "リンクの追跡情報を取り除く" },
  { id: "join", label: "改行をつなげる" },
  { id: "comma", label: "カンマでつなげる" },
  { id: "quote", label: "引用にする" },
  { id: "number", label: "番号を振る" },
  { id: "unprefix", label: "行頭の記号を外す" },
  { id: "checklist", label: "Markdownチェックリストにする" },
  { id: "halfwidth", label: "英数字を半角にする" },
  { id: "mask", label: "機密を伏せる" },
]);

const DEFAULT_PROMPTS = Object.freeze([
  { text: "以下を調べて", position: "before" },
  { text: "以下を要約して", position: "before" },
  { text: "以下をレビューして", position: "before" },
  { text: "以上はどういう意味？", position: "after" },
  { text: "以上の原因と直し方は？", position: "after" },
]);

// The lookahead stops a long run of marks on the last line from being retried at every length.
const FENCE = /^([ \t]*)(?=[^\n]*\n)(`{3,}|~{3,})[^\n]*\n(?:([\s\S]*?)\n)??[ \t]*\2[`~]*[ \t]*$/gm;
const INLINE_CODE = /(?<!`)(`+)(?!`)([^\n]*?[^`\n])\1(?!`)/g;
const URL = /https?:\/\/[^\s<>"'|[\]（）「」『』【】〔〕［］｛｝。、，．！？：；]+/gi;

// Where an address ends: before a ")" it did not open, and before Markdown closers and punctuation that follow it.
function addressEnd(url, highlighted = true) {
  let end = 0;
  for (let depth = 0; end < url.length; end++) {
    if (url[end] === "(") depth++;
    else if (url[end] === ")" && --depth < 0) break;
  }
  while (end) {
    if ("*_.,;:!?".includes(url[end - 1])) end--;
    else if (highlighted && url.endsWith("==", end)) end -= 2;
    else break;
  }
  return end;
}

// Symbols inside code and URLs are data, not decoration. NUL cannot occur in a clip that can be pasted.
function outsideCode(text, action, restoreCode = (code) => code, transformUrl = (url) => url) {
  const kept = [];
  const indexes = new Map();
  // Equal values share a number, so a link whose label is its own address can be recognised.
  const hide = (value) => {
    if (!indexes.has(value)) indexes.set(value, kept.push(value) - 1);
    return `\0${indexes.get(value)}\0`;
  };
  let result = text
    .replace(FENCE, (code, _indent, _fence, body = "") => hide(restoreCode(code, body)))
    .replace(/^[ \t]*(?:`{3,}|~{3,})[^\n]*(?:\n[\s\S]*)?$/m, hide)
    .replace(INLINE_CODE, (code, _ticks, body) => hide(restoreCode(code, body)))
    .replace(URL, (url, offset, input) => {
      const end = addressEnd(url);
      const value = url.slice(0, end);
      // A raw bracket may be part of a query key; do not change a partial URL.
      const transformed = /[\[|]/.test(input[offset + url.length] ?? "") ? value : transformUrl(value);
      return hide(transformed) + url.slice(end);
    });
  result = action(result);
  while (/\0\d+\0/.test(result)) result = result.replace(/\0(\d+)\0/g, (_, index) => kept[index]);
  return result;
}

const PICTURE = String.raw`(?:\p{Extended_Pictographic}|\p{Regional_Indicator})(?:️|‍\p{Extended_Pictographic}|\p{Emoji_Modifier})*`;
const LINE_PREFIX = String.raw`^((?:[ \t]*>)*[ \t]*(?:#{1,6}[ \t]+|[-*+•・][ \t]+|\d+[.)][ \t]+)?)`;
const LEADING_PICTURES = new RegExp(`${LINE_PREFIX}((?:${PICTURE}[ \\t]*)+)(?=\\S)`, "gmu");
const TRAILING_PICTURES = new RegExp(`(?<=\\S)[ \\t]*((?:${PICTURE}[ \\t]*)+)$`, "gmu");
const KEYCAP = new RegExp(`${LINE_PREFIX}(\\d)\\uFE0F?\\u20E3[ \\t]*`, "gmu");
// Faces and hands carry the writer's tone; crosses and circles carry a verdict; ©, ® and ™ are text.
const MEANINGFUL = /[\u{1F600}-\u{1F64F}\u{1F446}-\u{1F450}\u{1F923}-\u{1F92F}\u{1F970}-\u{1F97A}\u{2764}❌✖⭕❎©®™]/u;

function removePictures(text) {
  // A check mark is decoration on its own, but a result when crosses appear too.
  const verdicts = /[❌✖✗✘❎⭕]/u.test(text);
  const decorative = (pictures) => !MEANINGFUL.test(pictures) && !(verdicts && /[✅✔☑]/u.test(pictures));
  return text
    .replace(KEYCAP, "$1$2. ")
    .replace(LEADING_PICTURES, (all, prefix, pictures) => decorative(pictures) ? prefix : all)
    .replace(TRAILING_PICTURES, (all, pictures) => decorative(pictures) ? "" : all);
}

// The guards keep 2**3**4, __init__, *.js, count(*) and /** comments */ as they are.
// wrap receives 1-3 for the number of * or _, or "=" for a highlight.
function removeMarks(text, wrap = (_size, body) => body) {
  const inner = String.raw`(?![\s.,/)\]])((?:(?!\1)[^\n])*?[^\s\\/(\[])`;
  const before = String.raw`(?<![A-Za-z0-9*/\\)\]])`;
  let result = text.replace(/<\/?(?:b|strong|i|em|u|mark)(?:\s[^<>\n]*)?>/gi, "");
  for (const size of [3, 2, 1]) {
    result = result.replace(new RegExp(`${before}(\\*{${size}})(?!\\*)${inner}\\1(?![A-Za-z0-9*])`, "g"), (_, _mark, body) => wrap(size, body));
  }
  for (const size of [3, 2, 1]) {
    result = result.replace(new RegExp(`(?<![\\p{L}\\p{N}_\\\\/])(_{${size}})(?!_)${inner}\\1(?![\\p{L}\\p{N}_])`, "gu"),
      (all, _mark, body) => size > 1 && /^\w+$/.test(body) ? all : wrap(size, body));
  }
  return result.replace(/(?<![A-Za-z0-9=!<>])(==)(?!=)(?!\s)([^=\n]*[^\s=])==(?![A-Za-z0-9=])/g, (_, _mark, body) => wrap("=", body));
}

const removeEmphasis = (text) => outsideCode(text, (body) => removePictures(removeMarks(body)));

// Citation tokens and tracking parameters that chat tools leave in copied answers.
const removeCitations = (text) => text
  .replace(/[ \t]?:?contentReference\[oaicite:\d+\](?:\{index=\d+\})?/g, "")
  .replace(/[^\n]*/g, "")
  .replace(/【\d+(?::\d+)?†[^】\n]*】/g, "");
const removeLeftovers = (text) => removeCitations(text)
  .replace(/([?&])utm_source=(?:chatgpt\.com|openai|copilot\.com)(?![\w%-]|\.\w)(&?)/g, (_, start, more) => more ? start : "");

const removeInvisible = (text) => text.replace(/[​⁠﻿­]/g, "").replace(/[   ]/g, " ");

function dedent(lines) {
  let common = null;
  for (const line of lines) {
    if (!line.trim()) continue;
    const indent = /^[ \t]*/.exec(line)[0];
    if (common === null) common = indent;
    while (!indent.startsWith(common)) common = common.slice(0, -1);
  }
  return common ? lines.map((line) => line.startsWith(common) ? line.slice(common.length) : line.trimStart()) : lines;
}

// A regular expression anchored at the end rescans long runs of spaces inside a line.
function trimRight(line, spaces) {
  let end = line.length;
  while (end && spaces.includes(line[end - 1])) end--;
  return line.slice(0, end);
}

const OPEN = "\"'`“‘「『([{<（【";
const CLOSE = "\"'`”’」』)]}>）】";
// "<https://…>" and "<name@host>" as in Markdown and mail headers.
const AUTOLINK = /^(?:[a-z][\w+.-]*:[^\s<>]+|[^\s@<>]+@[^\s@<>]+)$/i;

function trimOuter(text, table) {
  const spaces = table ? " 　" : " \t　";
  // After dedenting, what is left at the start of several lines is their relative indentation.
  const multiline = text.includes("\n");
  let start = 0, end = text.length;
  for (;;) {
    while (!multiline && start < end && spaces.includes(text[start])) start++;
    while (end > start && spaces.includes(text[end - 1])) end--;
    // Bound checks for a matching mark in the body, even on huge pasted logs.
    if (end - start < 2 || end - start > 4096) break;
    const first = text[start], last = text[end - 1];
    const left = OPEN.indexOf(first), right = CLOSE.indexOf(last);
    if (left < 0 && right < 0) break;
    const value = text.slice(start, end);
    if (value.startsWith("```") || value.endsWith("```")) break;
    const paired = left >= 0 && left === right;
    if (value.includes("\n") && (!paired || "([{<（`".includes(first))) break;
    // Braces and angle brackets are code, a template or a tag rather than quoting, except around an autolink.
    if ("{}<>".includes(first) || "{}<>".includes(last)) {
      if (!paired || first === "{" || !AUTOLINK.test(value.slice(1, -1))) break;
    }
    if (paired) {
      if (first === "[") {
        try {
          JSON.parse(value);
          break;
        } catch { /* A non-JSON wrapper can still be removed. */ }
      }
      const inner = value.slice(1, -1);
      if (first === "`" && /[(){}=;*\\]/.test(inner)) break;
      if (inner.includes(first) || inner.includes(last)) break;
      start++;
      end--;
    } else {
      // A stray mark is only plausible on a single token.
      if ((left >= 0 && right >= 0) || /\s|:\/\/|[=;\\]/.test(value)) break;
      if (/^['‘’](?:tis|twas|twere|twill|em|cause|til|round|bout)\b|s['’]$/i.test(value)) break;
      if (left >= 0) {
        if (value.slice(1).includes(CLOSE[left])) break;
        start++;
      } else {
        if (value.slice(0, -1).includes(OPEN[right])) break;
        end--;
      }
    }
  }
  return text.slice(start, end);
}

function trimOuterOnly(text) {
  const table = text.includes("\n") && /\S[ ]*\t/.test(text);
  for (;;) {
    const lines = text.split("\n");
    let start = 0, end = lines.length;
    while (start < end && /^[ \t　]*$/.test(lines[start])) start++;
    while (end > start && /^[ \t　]*$/.test(lines[end - 1])) end--;
    const body = start === 0 && end === lines.length ? text : lines.slice(start, end).join("\n");
    const trimmed = trimOuter(body, table);
    // Only removing a wrapper can expose more blank lines.
    if (trimmed.length === body.length) return trimmed;
    text = trimmed;
  }
}

// Keep the first line ending in a run; never join adjacent lines of actual content.
function removeBlankLines(text, table = /\S[ ]*\t/.test(text)) {
  const parts = text.split(/(\r\n|\n|\r)/);
  const blank = table ? /^[ \u3000]*$/ : /^[ \t\u3000]*$/;
  const result = [];
  let fence = null;
  for (let i = 0; i < parts.length; i += 2) {
    const line = parts[i], ending = parts[i + 1];
    const mark = /^[ \t]*(`{3,}|~{3,})(.*)$/.exec(line);
    if (fence) {
      if (mark && mark[1][0] === fence[0] && mark[1].length >= fence.length && !mark[2].trim()) fence = null;
    } else if (mark && !(mark[1][0] === "`" && mark[2].includes("`"))) {
      fence = mark[1];
    } else if (i && ending && blank.test(line)) {
      continue;
    }
    result.push(line, ending ?? "");
  }
  return result.join("");
}

function tidySpace(text, auto = false) {
  // Tabs between cells make a table, where leading and trailing tabs are empty cells.
  const table = /\S[ ]*\t/.test(text);
  const lines = text.split("\n").map((line) => trimRight(line, table ? " " : " \t"));
  const joined = (table ? lines : dedent(lines)).join("\n");
  const result = (auto ? removeBlankLines(joined, table) : joined.replace(/\n{3,}/g, "\n\n"))
    .replace(/^\n+|\n+$/g, "");
  return auto ? trimOuter(result, table && lines.length > 1) : result;
}

function alignIndent(text) {
  const lines = text.split("\n").map((line) => line.replace(/^[ \t]+/, (indent) => indent.replaceAll("\t", "    ")).trimEnd());
  // A selection often starts after the indentation of its first line.
  const [first, ...rest] = lines;
  const opensBlock = /[:{([>,]$/.test(first) || /^(?:[-*+•・]|\d+[.)])\s/.test(first);
  return (/^\S/.test(first) && !opensBlock ? [first, ...dedent(rest)] : dedent(lines)).join("\n");
}

function removeMarkdown(text) {
  const cells = (line) => line.trim().slice(1, -1).split(/(?<!\\)\|/).map((cell) => cell.replace(/<br\s*\/?>/gi, " ").trim());
  return outsideCode(text, (body) => removePictures(removeMarks(body))
    .replace(/^[ \t]*\|[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|[ \t]*(?:\n|$)/gm, "")
    .replace(/^[ \t]*\|.*\|[ \t]*$/gm, (line) => cells(line).join("\t"))
    .replace(/^[ \t]*(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,}|[─━]{3,})$/gm, "")
    .replace(/^[ \t]*(?:>[ \t]?)+/gm, "")
    .replace(/^[ \t]*#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$/gm, "$1")
    .replace(/^([ \t]*)[-*+•][ \t]+(?:\[[ xX]\][ \t]+)?/gm, "$1")
    .replace(/!\[([^\]\n]*)\]\([^)\n]*\)/g, "$1")
    .replace(/\[([^[\]\n]+)\]\(([^)\s]+)(?:[ \t]+"[^"\n]*")?\)/g, (_, label, url) => label === url ? url : `${label} (${url})`)
    .replace(/<br\s*\/?>/gi, "\n")
    .replace(/\\([\\`*_{}[\]()#+.!|~>-])/g, "$1"),
  (_code, body) => body);
}

function joinLines(text) {
  const wide = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}　-〿＀-￯]/u;
  const result = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const previous = result.at(-1);
    if (!line || !previous || /^(?:[-*+•・●○■]|\d+[.)]|[(（]\d+[)）]|#{1,6})\s*\S/.test(line) && !/^\d+\.\d/.test(line)) result.push(line);
    else if (/[a-z]-$/.test(previous) && /^[a-z]/.test(line)) result[result.length - 1] = previous.slice(0, -1) + line;
    else result[result.length - 1] = previous + (wide.test(previous.at(-1)) || wide.test(line[0]) ? "" : " ") + line;
  }
  return result.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}

// Numbers keep their written form; JSON.parse alone would round long ones.
function formatJson(text) {
  const keepNumber = (_key, value, { source }) => typeof value === "number" ? JSON.rawJSON(source) : value;
  try {
    return JSON.stringify(JSON.parse(text, keepNumber), null, 2);
  } catch {
    throw new Error("JSON として読み取れません。");
  }
}

const LIST_MARK = /^[ \t]*(?:[-*+][ \t]+|[•・●][ \t]*|\d{1,3}[.)][ \t]+)/;
// The same mark followed by text, keeping the indentation before it.
const LIST_ITEM = /^([ \t]*)(?:[-*+][ \t]+|[•・●][ \t]*|\d{1,3}[.)][ \t]+)(?=\S)/;

// "1. " before every line with text, replacing a list mark it already has.
function numberLines(text) {
  let count = 0;
  return text.replace(/^\n+|\s+$/g, "").split("\n")
    .map((line) => line.trim() ? `${++count}. ${line.replace(LIST_MARK, "")}` : "").join("\n");
}

// A slash marks a line only as "//"; one alone opens "/* … */" or a path.
const PREFIX_SYMBOLS = /^(?:[ \t>#;%*\-+•・●]|\/{2,})*/;

// The mark every line starts with ("> ", "// ", "- ", "# "), or a number on each line, taken off.
function removeLinePrefix(text) {
  const lines = text.replace(/^\n+|\s+$/g, "").split("\n");
  // A list, nested or not, with bullets or numbers: each item's mark comes off and its nesting stays.
  if (lines.filter((line) => line.trim()).every((line) => LIST_ITEM.test(line))) {
    return dedent(lines.map((line) => line.replace(LIST_ITEM, "$1"))).join("\n");
  }
  // A blank line inside a quote or comment keeps only the mark, as ">" or "//".
  const filled = lines.filter((line) => line.trim() && !/^[ \t]*(?:>+|\/{2,}|#+)[ \t]*$/.test(line));
  if (!filled.length) return text;
  let prefix = filled.reduce((common, line) => {
    let index = 0;
    while (index < common.length && common[index] === line[index]) index++;
    return common.slice(0, index);
  }).match(PREFIX_SYMBOLS)[0];
  // "**bold**" lines share "**", which is emphasis, not a mark; a mark ends with a space unless it is ">".
  if (!/[ \t]$/.test(prefix) && !/^>+$/.test(prefix)) prefix = prefix.replace(/[^ \t]+$/, "");
  if (!prefix) return text;
  const bare = prefix.trimEnd();
  return lines.map((line) => line.startsWith(prefix) ? line.slice(prefix.length) : line.trim() === bare.trimStart() ? "" : line).join("\n");
}

function markdownChecklist(text) {
  const lines = dedent(trimBlankEnds(text).split("\n"));
  return lines.map((line) => {
    if (!line.trim()) return "";
    const indent = /^[ \t]*/.exec(line)[0];
    const mark = LIST_MARK.exec(line);
    const body = mark ? line.slice(mark[0].length) : line.slice(indent.length);
    const task = mark && /^\[([ xX])\][ \t]+(?=\S)/.exec(body);
    return task ? `${indent}- [${task[1].toLowerCase()}] ${body.slice(task[0].length)}` : `${indent}- [ ] ${body}`;
  }).join("\n");
}

// Full-width letters, digits and ASCII symbols, and the ideographic space; kana and "。、" stay.
const toHalfwidth = (text) => text
  .replace(/[！-～]/g, (char) => String.fromCharCode(char.charCodeAt(0) - 0xFEE0))
  .replaceAll("　", " ");

function stripTracking(text) {
  return mapProseLinks(text, (line) => outsideCode(line, (body) => body, (code) => code,
    (url) => cleanLink(url) ?? url));
}

function autoClean(text) {
  // Restore wraps first, while paragraph breaks and Markdown hard breaks are visible.
  const literal = protectLiteralLines(text);
  const restored = reflow(removeDuplicateProse(literal.text.replaceAll("\r\n", "\n"), true), true);
  const bullets = normalizeBullets(restored, true);
  const cleaned = removeEmphasis(removeCitations(removeInvisible(stripTracking(bullets))));
  const noEmoji = stripEmoji(cleaned, true, outsideCode);
  const result = removeGutter(tidySpace(removeDecorativeRules(normalizeSpaces(noEmoji, true, outsideCode)), true), true);
  return literal.restore(text.includes("\r\n") ? result.replaceAll("\n", "\r\n") : result);
}

const ACTIONS = {
  auto: autoClean,
  outer: trimOuterOnly,
  // Dedent first: removing markers from an indented heading would hide the shared indentation.
  plain: (text) => tidySpace(removeMarkdown(tidySpace(removeLeftovers(removeInvisible(text))))),
  // Still Markdown: the caller turns it into formatted text.
  rich: (text) => tidySpace(removeLeftovers(removeInvisible(text))),
  emphasis: removeEmphasis,
  indent: alignIndent,
  "blank-lines": removeBlankLines,
  reflow,
  emoji: (text) => stripEmoji(text, false, outsideCode),
  bullets: normalizeBullets,
  spaces: (text) => normalizeSpaces(text, false, outsideCode),
  "decorative-rules": removeDecorativeRules,
  gutter: removeGutter,
  "duplicate-prose": removeDuplicateProse,
  tracking: stripTracking,
  join: joinLines,
  comma: (text) => text.split(/[\t\n]/).map((item) => item.trim()).filter(Boolean).join(", "),
  quote: (text) => text.replace(/^\n+|\s+$/g, "").split("\n").map((line) => line.trim() ? "> " + line : ">").join("\n"),
  number: numberLines,
  unprefix: removeLinePrefix,
  checklist: markdownChecklist,
  halfwidth: toHalfwidth,
  mask: maskSecrets,
  // Offered only for a copied JSON text, so it is not one of CLEANERS.
  json: formatJson,
};

function cleanText(text, id) {
  if (!Object.hasOwn(ACTIONS, id)) throw new Error("整え方が不明です。");
  if (text.includes("\0")) throw new Error("整えられるテキストではありません。");
  if (text.length > 4 * 1024 * 1024) throw new Error("テキストが大きすぎます。");
  // These actions preserve the line endings of untouched lines, including mixed endings.
  if (["blank-lines", "reflow", "emoji", "bullets", "spaces", "decorative-rules", "gutter", "duplicate-prose", "tracking"].includes(id)) return ACTIONS[id](text);
  if (id === "auto") return autoClean(text);
  const result = ACTIONS[id](text.replaceAll("\r\n", "\n"));
  return text.includes("\r\n") ? result.replaceAll("\n", "\r\n") : result;
}

const trimBlankEnds = (text) => text.replace(/^(?:[ \t]*\r?\n)+|\s+$/g, "");

// One text stays exactly as it is; several are separated by a blank line.
function joinTexts(texts) {
  if (texts.length === 1) return texts[0];
  const joined = texts.map(trimBlankEnds).filter(Boolean).join("\n\n").replaceAll("\r\n", "\n");
  return texts.some((text) => text.includes("\r\n")) ? joined.replaceAll("\n", "\r\n") : joined;
}

// "lines" puts the text at the start of every line, keeping its spaces, as in "> " or "// ";
// "line-ends" at the end of every line, as in "," or " \\".
const LINE_POSITIONS = ["lines", "line-ends"];
const isPrompt = (prompt) => typeof prompt?.text === "string" && Boolean(prompt.text.trim()) &&
  ["before", "after", ...LINE_POSITIONS].includes(prompt.position) &&
  !(LINE_POSITIONS.includes(prompt.position) && /[\r\n]/.test(prompt.text));

// The text a prompt is saved with: a line start or end keeps its spaces, an instruction does not.
const promptText = ({ text, position }) => LINE_POSITIONS.includes(position) ? text : text.trim();

function prefixLines(text, prefix) {
  const newline = text.includes("\r\n") ? "\r\n" : "\n";
  // A blank line inside takes the mark without its trailing spaces, as a quote's ">" does.
  return trimBlankEnds(text).split(/\r?\n/).map((line) => line.trim() ? prefix + line : prefix.trimEnd()).join(newline);
}

function addPrompt(text, prompt) {
  if (!isPrompt(prompt)) throw new Error("指示を入力してください。");
  if (prompt.position === "lines") return prefixLines(text, prompt.text);
  if (prompt.position === "line-ends") {
    const newline = text.includes("\r\n") ? "\r\n" : "\n";
    // Spaces left at a line's end would sit between it and the added text, as in "a  ,".
    return trimBlankEnds(text).split(/\r?\n/).map((line) => line.trim() ? line.trimEnd() + prompt.text : line).join(newline);
  }
  const body = trimBlankEnds(text);
  const newline = text.includes("\r\n") ? "\r\n\r\n" : "\n\n";
  return (prompt.position === "before" ? [prompt.text.trim(), body] : [body, prompt.text.trim()]).join(newline);
}

module.exports = { CLEANERS, DEFAULT_PROMPTS, cleanText, joinTexts, addPrompt, isPrompt, promptText, removeMarks, addressEnd };
