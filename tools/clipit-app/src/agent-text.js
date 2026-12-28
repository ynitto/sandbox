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
const END = /[。！？.!?：:；;][」』）)】”’"']*$/u;
const HEADING = /^\s*(?:#{1,6}(?:\s|$)|(?:[-*_][ \t]*){3,}$|[=\-]{2,}$|【[^】]+】\s*$)/u;
const DATA = /^(?:\s*(?:[>|{}\[\]<>]|\/\/|\/\*|\$\s|[A-Za-z_][\w.]*\s*[:=(]|(?:const|let|var|def|class|import|return|function|SELECT|INSERT|UPDATE|DELETE)\s|\d{4}[-/]\d{2}[-/]\d{2}|\d{1,2}:\d{2}(?::\d{2})?\b|(?:ERROR|WARN|INFO|DEBUG|TRACE|FATAL)\b))|\t|\||^\s*[-+]?\d+(?:[.,]\d+)?\s*$/u;
const FENCE = /^[ \t]*(`{3,}|~{3,})(.*)$/;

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
  return result;
}

function joinBoundary(left, right) {
  const a = left.trimEnd(), b = right.trimStart();
  if (a.endsWith("\u00ad")) return [a.slice(0, -1), b]; // discretionary hyphen
  if (/[A-Za-z]-$/.test(a) && /^[A-Za-z]/.test(b)) return [a, b]; // keep a real hyphen
  // CJK wraps are character-based; Latin wraps generally replace a space.
  // A space just before the original line break is meaningful in mixed prose.
  const gap = /[ \t]$/.test(left) ? " " : CJK.test(a.at(-1)) || CJK.test(b[0]) ? "" : " ";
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
    if (!hardBreak && safeIndent && (wrap || (listContinuation && (!automatic || japanese || latin)))) {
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
    if (row.fenced || (row.data && !HEADING.test(row.text)) || (!row.list && /^ {4,}\S/.test(row.text))) return row.text + row.ending;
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

module.exports = { reflow, stripEmoji };
