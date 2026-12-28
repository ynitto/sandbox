"use strict";

// Split without normalising CRLF, LF, or CR. The trailing empty row is intentional.
function rows(text) {
  const parts = text.split(/(\r\n|\n|\r)/);
  return Array.from({ length: (parts.length + 1) / 2 }, (_, i) => ({
    text: parts[i * 2], ending: parts[i * 2 + 1] ?? "",
  }));
}

const { delimitedRows } = require("./formats");

const LIST = /^([ \t]*)(?:[-*+][ \t]+|[•・●○■□▪◦][ \t]*|\d{1,3}[.)][ \t]+|[（(]\d{1,3}[）)][ \t]*|[0-9]\uFE0F?\u20E3[ \t]*|(?:\p{Emoji_Presentation}|\p{Extended_Pictographic})\uFE0F?[ \t]+)(?:\[[ xX]\][ \t]+)?/u;
const JAPANESE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}ー]/u;
const CJK = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}ー、。！？「」『』（）]/u;
const CJK_END = new RegExp(CJK.source + "$", "u");
const CJK_START = new RegExp("^" + CJK.source, "u");
const END = /[。！？.!?：:；;][」』）)】］\]”’"']*$/u;
const HEADING = /^\s*(?:#{1,6}(?:\s|$)|(?:[-*_][ \t]*){3,}$|[=\-]{2,}$|【[^】]+】\s*$)/u;
const DATA = /^(?:\s*(?:[>|{}\[\]<>]|\/\/|\/\*|\$\s|[A-Za-z_][\w.]*\s*[:=(]|(?:const|let|var|def|class|import|return|function|SELECT|INSERT|UPDATE|DELETE)\s|\d{4}[-/]\d{2}[-/]\d{2}|\d{1,2}:\d{2}(?::\d{2})?\b|(?:ERROR|WARN|INFO|DEBUG|TRACE|FATAL)\b))|\t|[|│┃┌┐└┘├┤┬┴┼┏┓┗┛┣┫┳┻╋╔╗╚╝╠╣╦╩╬║]|^\s*[-+]?\d+(?:[.,]\d+)?\s*$/u;
const FENCE = /^[ \t]*(?:>[ \t]*)*(?:(?:[-*+]|\d+[.)])[ \t]+)?(`{3,}|~{3,})(.*)$/;

// Treat fences (including incomplete copies), setext headings and structured
// lines as boundaries. Never try to infer prose from their contents.
function markRows(text) {
  const result = rows(text);
  let fence = null;
  for (let i = 0; i < result.length; i++) {
    const row = result[i];
    const mark = FENCE.exec(row.text);
    if (fence) {
      row.protected = row.fenced = true;
      if (mark && mark[1][0] === fence[0] && mark[1].length >= fence.length && !mark[2].trim()) fence = null;
    } else if (mark && !(mark[1][0] === "`" && mark[2].includes("`"))) {
      row.protected = row.fenced = true;
      fence = mark[1];
    } else {
      row.list = LIST.exec(row.text);
      const body = row.list ? row.text.slice(row.list[0].length) : row.text;
      row.data = DATA.test(body);
      row.protected = !body.trim() || HEADING.test(body) || row.data || /https?:\/\//.test(body)
        || /^\s*(?:\d+(?:[.,]\d+)?\s*[,;])/.test(body)
        || /^\s*[-=]{2,}\s*$/.test(result[i + 1]?.text ?? "");
    }
  }
  if (text.includes("`")) markMultilineCodeSpans(result);
  return result;
}

// A matching, same-length backtick run can close an inline code span across
// physical lines. Match runs in linear time within each nonblank text block;
// don't interpret delimiters in code fences or across paragraph boundaries.
function markMultilineCodeSpans(lines) {
  let runs = [];
  const flush = () => {
    const following = new Map();
    for (let i = runs.length - 1; i >= 0; i--) {
      const run = runs[i];
      run.next = following.get(run.length);
      following.set(run.length, i);
    }
    for (let i = 0; i < runs.length; i++) {
      const first = runs[i];
      if (first.escaped || first.next === undefined) continue;
      const last = runs[first.next];
      if (first.row !== last.row) {
        for (let j = first.row; j <= last.row; j++) {
          lines[j].protected = lines[j].inlineSpan = true;
        }
      }
      i = first.next;
    }
    runs = [];
  };
  for (let i = 0; i < lines.length; i++) {
    const row = lines[i];
    if (row.fenced || !row.text.trim()) { flush(); continue; }
    for (const match of row.text.matchAll(/`+/g)) {
      let slashes = 0;
      for (let j = match.index - 1; j >= 0 && row.text[j] === "\\"; j--) slashes++;
      runs.push({ row: i, length: match[0].length, escaped: slashes % 2 === 1 });
    }
  }
  flush();
}

// Keep every literal line out of the entire automatic cleaning pipeline,
// including de-duplication, whitespace cleanup, citations and gutter removal.
// Numeric private-use markers cannot be mistaken for prose/emoji/URLs and
// are chosen not to collide with the user's text.
function protectLiteralLines(text) {
  if (!/[`~]/.test(text)) return { text, restore: (value) => value };
  const lines = markRows(text);
  if (!lines.some((row) => row.fenced || row.inlineSpan)) return { text, restore: (value) => value };
  const { randomUUID } = require("node:crypto");
  let prefix;
  do { prefix = "\uE000" + BigInt("0x" + randomUUID().replaceAll("-", "")).toString() + "\uE001"; }
  while (text.includes(prefix));
  const literals = [], result = [];
  for (let i = 0; i < lines.length;) {
    if (!lines[i].fenced && !lines[i].inlineSpan) {
      result.push(lines[i].text, lines[i].ending); i++; continue;
    }
    let end = i + 1;
    while (end < lines.length && (lines[end].fenced || lines[end].inlineSpan)) end++;
    const block = lines.slice(i, end);
    const literal = block.map((row, j) => row.text + (j === block.length - 1 ? "" : row.ending)).join("");
    result.push(prefix + literals.push(literal) + "\uE002", block.at(-1).ending);
    i = end;
  }
  return { text: result.join(""), restore: (value) =>
    value.replace(new RegExp(prefix + "(\\d+)\uE002", "g"), (_, index) => literals[Number(index) - 1]) };
}

function joinBoundary(left, right) {
  const a = left.trimEnd(), b = right.trimStart();
  if (a.endsWith("\u00ad")) return [a.slice(0, -1), b]; // discretionary hyphen
  if (/[A-Za-z]-$/.test(a) && /^[A-Za-z]/.test(b)) return [a, b]; // keep a real hyphen
  // CJK wraps are character-based; Latin wraps generally replace a space.
  // A space just before the original line break is meaningful in mixed prose.
  const gap = /[ \t]$/.test(left) ? " " : CJK_END.test(a) || CJK_START.test(b) ? "" : " ";
  return [a, gap + b];
}

function isDelimitedTable(text) {
  return /[\r\n]/.test(text) && text.includes(",") && (delimitedRows(text, ",")?.length ?? 0) > 1;
}

function reflow(text, automatic = false) {
  if (!/[\r\n]/.test(text) || isDelimitedTable(text)) return text;
  const lines = markRows(text);
  const output = [];
  let last = null;
  // Compare the original physical line, not the already joined paragraph.
  for (const row of lines) {
    const previous = last;
    last = row;
    const prior = output.at(-1);
    if (!previous || previous.protected || row.protected || row.list || !prior) {
      output.push({ ...row, parts: [row.text] });
      continue;
    }
    const a = previous.text.trim(), b = row.text.trim();
    const indent = /^ */.exec(row.text)[0].length;
    const oldIndent = /^ */.exec(previous.text)[0].length;
    const list = prior.list;
    const listContinuation = Boolean(list && indent >= list[0].length && indent <= list[0].length + 1);
    const japanese = JAPANESE.test(a) && JAPANESE.test(b);
    const latin = /[a-zA-Z]{2}/.test(a) && /^[a-z]/.test(b);
    const length = a.length;
    const hardBreak = /(?: {2,}|\\)$/.test(previous.text);
    // Unindented continuation of a list can be present in copied agent output.
    // For an automatic action require stronger evidence than for an explicit one.
    const obviousJapaneseWrap = length >= 5 && /[のをがにとでへもはてし、]$/u.test(a);
    const wrap = !END.test(a) && ((japanese && (length >= (automatic ? 20 : 5) || obviousJapaneseWrap) && (!automatic || b.length >= 5 || END.test(b)))
      || (latin && length >= (automatic ? 45 : 8))
      || (a.endsWith("\u00ad") && /^[A-Za-z]/.test(b))
      || (!automatic && /[A-Za-z]-$/.test(a) && /^[a-z]/.test(b))
      || (JAPANESE.test(a) && /^[、。！？）」』】]/u.test(b)));
    const safeIndent = listContinuation || (indent === oldIndent && indent < 4)
      || (list && indent === 0 && oldIndent < 4);
    if (!hardBreak && !END.test(a) && safeIndent && (wrap || (listContinuation && (!automatic || japanese || latin)))) {
      const [left, right] = joinBoundary(prior.parts.pop(), row.text);
      prior.parts.push(left, right);
      prior.ending = row.ending;
    } else {
      output.push({ ...row, parts: [row.text] });
    }
  }
  return output.map(({ parts, ending }) => parts.join("") + ending).join("");
}

// Whole emoji sequences: flags, skin tones, keycaps, variation selectors,
// joined families/professions, and subdivision flags. Bare © ® ™ are text.
const EMOJI = /((?:[0-9#*]\uFE0F?\u20E3|\p{Regional_Indicator}{1,2}|(?:\p{Extended_Pictographic}|\p{Emoji_Presentation})(?:[\uFE0E\uFE0F]|\p{Emoji_Modifier})*(?:[\u{E0020}-\u{E007E}]+\u{E007F})?(?:\u200D(?:\p{Extended_Pictographic}|\p{Emoji_Presentation})(?:[\uFE0E\uFE0F]|\p{Emoji_Modifier})*)*))([ \t]+(?=\S))?/gu;
const TEXT_SYMBOL = /^(?:[©®™]|[←→↔↑↓↕↖↗↘↙])$/u;
const VERDICT = /[✅✔☑❌✖⭕❎⚠]/u;
const TONE = /[\u{1F600}-\u{1F64F}\u{1F446}-\u{1F450}\u{1F923}-\u{1F92F}\u{1F970}-\u{1F97A}\u{2764}]/u;

function stripEmoji(text, automatic, outsideCode) {
  if (!/[\p{Extended_Pictographic}\p{Emoji_Presentation}\u20E3]/u.test(text) || isDelimitedTable(text)) return text;
  const verdicts = /[❌✖✗✘❎⭕]/u.test(text);
  return markRows(text).map((row) => {
    // Code, URLs and structured data may contain meaningful pictographs.
    // Blank rows and headings are fine; fences and their contents are not.
    if (row.fenced || row.inlineSpan || (row.data && !HEADING.test(row.text)) || (!row.list && /^ {4,}\S/.test(row.text))) return row.text + row.ending;
    const value = outsideCode(row.text, (body) => body.replace(EMOJI, (match, emoji, spaces = "", offset, input) => {
      if (TEXT_SYMBOL.test(emoji) || emoji.endsWith("\uFE0E")) return match;
      if (emoji.endsWith("\u20E3")) {
        const prefix = input.slice(0, offset);
        return /^\s*$/.test(prefix) && /[0-9]/.test(emoji[0]) && input[offset + match.length]
          ? emoji[0] + ". " : emoji[0] + spaces;
      } // retain the number/symbol
      if (automatic && (TONE.test(emoji) || (verdicts && VERDICT.test(emoji)))) return match;
      // Between words avoid joining them accidentally; any existing spacing stays.
      const before = input[offset - 1] ?? "";
      const after = input[offset + match.length] ?? "";
      if (spaces) return !before || /[ \t]/.test(before) ? "" : spaces;
      return /[A-Za-z0-9]/.test(before) && /[A-Za-z0-9]/.test(after) ? " " : "";
    }));
    // Only tidy the whitespace introduced around a removed emoji, not the
    // original indentation, Markdown hard breaks, or unrelated whitespace.
    if (value === row.text) return value + row.ending;
    const indent = /^[ \t]*/.exec(row.text)[0];
    const trailing = /[ \t]*$/.exec(row.text)[0];
    const cleaned = value.replace(/^[ \t]+|[ \t]+$/g, "");
    return (cleaned ? indent + cleaned + trailing : "") + row.ending;
  }).join("");
}

// Copied UI bullets have different glyphs. Keep the original indentation,
// existing numbered/task markers, and all text after the bullet.
const UI_BULLET = /^([ \t]*)([•●◦・])([ \t]*)(?=\S)/u;
function normalizeBullets(text, automatic = false) {
  if (!/[•●◦・]/u.test(text) || isDelimitedTable(text)) return text;
  const lines = markRows(text);
  // Use the enclosing nonblank block as evidence that ambiguous glyphs
  // (particularly Japanese middle dots) are list markers, not headings.
  let block = [];
  const flush = () => {
    const count = block.filter((row) => row.list && !row.fenced && !row.inlineSpan && !row.data).length;
    const levels = [];
    for (const row of block) {
      const mark = UI_BULLET.exec(row.text);
      const isList = row.list && !row.fenced && !row.inlineSpan && !row.data;
      // Unrelated indentation of four or more spaces can be code. A
      // consistently nested list, however, is still a list.
      if (!isList) continue;
      const indent = row.list[1].length;
      while (levels.length && levels.at(-1).indent > indent) levels.pop();
      const same = levels.at(-1)?.indent === indent ? levels.pop() : null;
      const parent = levels.at(-1);
      const nested = same || (parent && indent - parent.indent <= 4);
      if (indent >= 4 && !nested) continue;
      const convert = mark && (!automatic || /[•◦]/u.test(mark[2]) || count > 1);
      // A one-space child of a UI bullet needs two spaces in Markdown.
      // Leave already sufficient indentation and all tabs alone.
      const assigned = parent && parent.changed && !row.list[1].includes("\t")
        ? Math.max(indent, parent.assigned + parent.width) : indent;
      const prefix = assigned === indent ? row.list[1] : " ".repeat(assigned);
      const width = convert ? 2 : row.list[0].replace(/\[[ xX]\][ \t]+$/, "").length - indent;
      if (convert) row.text = prefix + "- " + row.text.slice(mark[0].length);
      else if (assigned !== indent) row.text = prefix + row.text.slice(indent);
      levels.push({ indent, assigned, width, changed: Boolean(convert || assigned !== indent) });
    }
    block = [];
  };
  for (const row of lines) {
    if (!row.text.trim() || row.fenced || row.inlineSpan || row.data) flush();
    else block.push(row);
  }
  flush();
  return lines.map(({ text, ending }) => text + ending).join("");
}

// Remove only spaces within prose, not indentation, list syntax, or trailing
// Markdown hard breaks. Auto requires evidence of prose rather than columns.
const JP_CHAR = String.raw`[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}ー]`;
const JP_SPACES = new RegExp(`(?<=${JP_CHAR})[ 　]+(?=${JP_CHAR})`, "gu");
const JP_WIDE_SPACES = new RegExp(`(?<=${JP_CHAR})[ 　]{2,}(?=${JP_CHAR})`, "gu");
const JP_LETTER_SPACING = new RegExp(`${JP_CHAR}(?:[ 　]+${JP_CHAR}){2,}`, "gu");

function normalizeSpaces(text, automatic, outsideCode) {
  if (!/[ 　]{2,}|　| \S/u.test(text) || isDelimitedTable(text)) return text;
  const lines = markRows(text);
  // Copied fixed-width tables may use spaces instead of tabs/pipes. Preserve
  // rows with a repeated aligned column layout, even in manual mode.
  const columns = new Map();
  for (const row of lines) {
    if (row.fenced || row.inlineSpan || row.list || row.data || END.test(row.text.trim())) continue;
    const gaps = [...row.text.trim().matchAll(/ {2,}(?=\S)/g)].map((match) => match.index + match[0].length);
    for (const index of gaps) columns.set(index, (columns.get(index) ?? 0) + 1);
    row.gaps = gaps;
  }
  return lines.map((row) => {
    const original = row.text;
    const keep = () => original + row.ending;
    if (row.fenced || row.inlineSpan || (row.data && !HEADING.test(original)) || (!row.list && /^ {4,}\S/.test(original))
      || row.gaps?.some((gap) => columns.get(gap) > 1)) return keep();
    const prefix = row.list?.[0] ?? /^[ 　]*/.exec(original)[0];
    const rest = original.slice(prefix.length);
    const trailing = /[ 　]*$/.exec(rest)[0];
    const body = rest.slice(0, rest.length - trailing.length);
    if (!body) return keep();
    const prose = JAPANESE.test(body) && body.length >= 5
      || /[A-Za-z]{2,}[ 　]+[A-Za-z]{2,}[ 　]+[A-Za-z]{2,}/.test(body);
    if (automatic && !prose) return keep();
    const cleaned = outsideCode(body, (value) => {
      let result = automatic
        ? value.replace(JP_LETTER_SPACING, (spaced) => spaced.replace(/[ 　]/g, "")).replace(JP_WIDE_SPACES, "")
        : value.replace(JP_SPACES, "");
      return result.replace(/[ 　]{2,}/g, " ");
    });
    return prefix + cleaned + trailing + row.ending;
  }).join("");
}

// Unicode horizontal rules are display artefacts. ASCII --- / *** / ___
// may be Markdown separators or YAML syntax; never remove them here.
const DECORATIVE_RULE = /^[ 　]*(?:[─━═╌╍┄┅┈┉][ 　]*){3,}$/u;
const BOX_EDGE = /[┌┐└┘├┤┬┴┼│┃┏┓┗┛┣┫┳┻╋╔╗╚╝╠╣╦╩╬║|]/u;
function removeDecorativeRules(text) {
  if (!/[─━═╌╍┄┅┈┉]/u.test(text) || isDelimitedTable(text)) return text;
  const lines = markRows(text);
  return lines.map((row, i) => {
    if (row.fenced || row.inlineSpan || /^ {4,}\S/.test(row.text) || !DECORATIVE_RULE.test(row.text)
      || BOX_EDGE.test(lines[i - 1]?.text ?? "") || BOX_EDGE.test(lines[i + 1]?.text ?? "")) return row.text + row.ending;
    // Drop the separator line itself. The preceding line ending is retained.
    return "";
  }).join("");
}

// Gutter numbers from copied source/log viewers are distinct from list
// numbering. Require a contiguous sequence; auto also requires code/log evidence.
const GUTTER = /^[ \t]*(\d{1,7})[ \t]*[|│](?: ?)(.*)$/u;
const CODE_LOG = /^(?:[ \t]*(?:const|let|var|def|class|import|return|function|if|for|while|SELECT|INSERT|UPDATE|DELETE|INFO|WARN|ERROR|DEBUG|TRACE|FATAL)\b|[ \t]*[A-Za-z_$][\w.$]*\s*\(|[ \t]*[{}]|[ \t]*\d{4}[-/]\d{2}[-/]\d{2})|[;{}]\s*$/u;
function removeGutter(text, automatic = false) {
  if (!/[|│]/u.test(text) || isDelimitedTable(text)) return text;
  const lines = markRows(text);
  let inTable = false, asciidoc = false;
  for (const row of lines) {
    if (/^\s*\|===\s*$/.test(row.text)) {
      asciidoc = !asciidoc; row.table = true; inTable = false; continue;
    }
    if (asciidoc) { row.table = true; continue; }
    if (/^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)+\|?\s*$/.test(row.text)) inTable = true;
    else if (!row.text.includes("|")) inTable = false;
    row.table = inTable;
  }
  for (let start = 0; start < lines.length;) {
    const first = !lines[start].table && !lines[start].inlineSpan && GUTTER.exec(lines[start].text);
    if (!first) { start++; continue; }
    let end = start + 1;
    const matches = [first];
    while (end < lines.length) {
      const next = !lines[end].table && !lines[end].inlineSpan && GUTTER.exec(lines[end].text);
      if (!next) break;
      matches.push(next); end++;
    }
    // A second pipe in the contents is ambiguous with a table. Favour
    // leaving it alone unless the run has recognisable code/log contents.
    const sequence = matches.every((m, i) => Number(m[1]) === Number(first[1]) + i);
    const code = matches.some((m) => CODE_LOG.test(m[2]));
    const table = (matches.some((m) => /[|│]/u.test(m[2])) && !code)
      || /[┌┐└┘├┤┬┴┼╔╗╚╝╠╣╦╩╬]/u.test((lines[start - 1]?.text ?? "") + (lines[end]?.text ?? ""));
    if (sequence && !table && matches.length >= (automatic ? 3 : 2) && (!automatic || code)) {
      for (let i = start; i < end; i++) lines[i].text = matches[i - start][2];
    }
    start = end;
  }
  return lines.map(({ text, ending }) => text + ending).join("");
}

function duplicateEligible(row, automatic) {
  const value = row.text.trim();
  if (row.protected || row.list || /^ {4,}\S/.test(row.text) || !value) return false;
  if (!automatic) return true;
  // Short repetitions can be intentional (e.g. yes, yes), so auto only
  // acts on complete, substantive sentences.
  return END.test(value) && value.length >= (JAPANESE.test(value) ? 10 : 20);
}

function removeDuplicateProse(text, automatic = false) {
  if (!/[\r\n]/.test(text) || isDelimitedTable(text)) return text;
  const source = markRows(text);
  const lines = [];
  for (const row of source) {
    const previous = lines.at(-1);
    if (previous && previous.text === row.text && duplicateEligible(row, automatic)
      && duplicateEligible(previous, automatic)) previous.ending = row.ending;
    else lines.push(row);
  }
  // Adjacent identical paragraphs, separated by one or more blank rows.
  // Retain the first instance and the last separator (including final EOL).
  const output = [];
  let prior = null;
  for (let i = 0; i < lines.length;) {
    if (!lines[i].text.trim()) { output.push(lines[i++]); prior = null; continue; }
    const start = i;
    while (i < lines.length && lines[i].text.trim()) i++;
    const body = lines.slice(start, i);
    const sepStart = i;
    while (i < lines.length && !lines[i].text.trim()) i++;
    const separators = lines.slice(sepStart, i);
    const eligible = body.every((row) => duplicateEligible(row, false))
      && (!automatic || duplicateEligible(body.at(-1), true));
    const key = eligible ? body.map((row) => row.text).join("\n") : null;
    if (key !== null && prior?.key === key) {
      output.length = prior.end;
      output.at(-1).ending = body.at(-1).ending;
    } else {
      for (const row of body) output.push(row);
      prior = key === null ? null : { key, end: output.length };
    }
    for (const row of separators) output.push(row);
  }
  return output.map(({ text, ending }) => text + ending).join("");
}

// Transform URLs only in prose; the callback protects inline code and
// understands URL punctuation. A bare URL or a Markdown link can open a line.
function mapProseLinks(text, transform) {
  if (!/https?:\/\//i.test(text) || isDelimitedTable(text)) return text;
  return markRows(text).map((row) => {
    const body = row.list ? row.text.slice(row.list[0].length) : row.text;
    const urlStart = /^\s*(?:https?:\/\/|!?\[[^\]\n]+\]\(https?:\/\/|<https?:\/\/|(?:link|url|reference|source|docs|see)\s*:\s*https?:\/\/)/i.test(body);
    if (row.fenced || row.inlineSpan || /[|│]/u.test(row.text) || (!row.list && /^ {4,}\S/.test(row.text)) || (row.data && !urlStart)) return row.text + row.ending;
    return transform(row.text) + row.ending;
  }).join("");
}

module.exports = { reflow, stripEmoji, normalizeBullets, normalizeSpaces, removeDecorativeRules, removeGutter, removeDuplicateProse, mapProseLinks, protectLiteralLines };
