"use strict";

const { removeMarks, addressEnd } = require("./clean-text");
const { markdownRows, decodeEntities } = require("./markup-tables");

const LIST_ITEM = /^([ ]*)([-*+•・]|\d+[.)])[ ]+(.*)$/;
const HEADING = /^ {0,3}(#{1,6})[ ]+(.*?)(?:[ ]+#+)?[ ]*$/;
const RULE = /^ {0,3}(?:(?:-[ ]*){3,}|(?:\*[ ]*){3,}|(?:_[ ]*){3,})$/;
const FENCE = /^ *(`{3,}|~{3,})([^`]*)$/;
const TABLE_RULE = /^ *\|?[ ]*:?-+:?[ ]*(?:\|[ ]*:?-+:?[ ]*)*\|?[ ]*$/;
const MARKS = { 3: ["<strong><em>", "</em></strong>"], 2: ["<strong>", "</strong>"], 1: ["<em>", "</em>"], "=": ["<mark>", "</mark>"] };
// Word and Outlook ignore style sheets, so tables and code carry their own look.
const CODE_FONT = "font-family:Consolas,Menlo,monospace";
const CELL = 'style="border:1px solid #999;padding:4px 8px"';

const escapeHtml = (text) => text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
const indentOf = (line) => /^ */.exec(line)[0].length;

function inline(text) {
  const kept = [];
  const hide = (html) => `\0${kept.push(html) - 1}\0`;
  const link = (url) => hide(`<a href="${escapeHtml(decodeEntities(url))}">`);
  let result = text
    .replace(/(?<!`)(`+)(?!`)([^\n]*?[^`\n])\1(?!`)/g, (_, _ticks, code) => {
      const body = code.startsWith(" ") && code.endsWith(" ") && /[^ ]/.test(code) ? code.slice(1, -1) : code;
      return hide(`<code style="${CODE_FONT}">${escapeHtml(body)}</code>`);
    })
    .replace(/\\([\\`*_{}[\]()#+.!|~>=-])/g, (_, character) => hide(escapeHtml(character)))
    .replace(/<br\s*\/?>/gi, () => hide("<br>"))
    .replace(/!\[([^[\]\n]*)\]\([^()\s]*\)/g, "$1")
    .replace(/\[([^[\]\n]+)\]\(((?:https?:\/\/|mailto:)(?:[^()\s]|\([^()\s]*\))+)(?:[ ]+"[^"\n]*")?\)/gi, (_, label, url) =>
      // A label that is itself an address must not become a second link.
      link(url) + (/^https?:/i.test(label) ? hide(escapeHtml(decodeEntities(label))) : label) + hide("</a>"))
    // An address in "&lt;…&gt;" ends before the entity.
    .replace(/https?:\/\/(?:(?!&(?:lt|gt|quot);)[^\s<>"'|[\]（）「」『』【】。、！？\0])+/g, (match, offset, source) => {
      const end = addressEnd(match, source.endsWith("==", offset));
      if (end <= match.indexOf("://") + 3) return match;
      const url = match.slice(0, end);
      return link(url) + hide(escapeHtml(decodeEntities(url)) + "</a>") + match.slice(end);
    });
  result = escapeHtml(removeMarks(result, (size, body) => hide(MARKS[size][0]) + body + hide(MARKS[size][1])))
    // Entities written in the source, such as &amp;, are already HTML.
    .replace(/&amp;(#\d+|#x[\da-f]+|[a-z]\w*);/gi, "&$1;")
    .replace(/~~(?=\S)([^~\n]*\S)~~/g, "<s>$1</s>")
    .replaceAll("\n", "<br>");
  while (/\0\d+\0/.test(result)) result = result.replace(/\0(\d+)\0/g, (_, index) => kept[index]);
  return result;
}

function table(rows) {
  const line = (row, tag) => "<tr>" + row.map((cell) => `<${tag} ${CELL}>${inline(cell)}</${tag}>`).join("") + "</tr>";
  const [header, ...body] = rows;
  return `<table style="border-collapse:collapse">${line(header, "th")}${body.map((row) => line(row, "td")).join("")}</table>`;
}

// Collect one list, including the indented lines that belong to its items.
function list(lines, start) {
  const [, indent, marker] = LIST_ITEM.exec(lines[start]);
  const ordered = /\d/.test(marker);
  const isItem = (line) => {
    const match = LIST_ITEM.exec(line);
    return match && match[1].length <= indent.length && /\d/.test(match[2]) === ordered ? match : null;
  };
  const items = [];
  let index = start;
  while (index < lines.length) {
    let next = index;
    while (next < lines.length && !lines[next].trim()) next++;
    if (next === lines.length) break;
    const item = isItem(lines[next]);
    if (item) items.push([item[3]]);
    else if (indentOf(lines[next]) > indent.length) items.at(-1).push(...lines.slice(index, next + 1));
    else break;
    index = next + 1;
  }
  const html = items.map(([first, ...rest]) => {
    const depth = Math.min(...rest.filter((line) => line.trim()).map(indentOf));
    const text = first.replace(/^\[([ xX])\][ ]+/, (_, checked) => checked === " " ? "☐ " : "☑ ");
    // The text of an item is not a paragraph of its own, or Word would add space around it.
    const content = blocks([text, ...rest.map((line) => line.slice(depth))]);
    return `<li>${content.replace(/^<p>([\s\S]*?)<\/p>/, "$1")}</li>`;
  }).join("");
  const from = ordered && parseInt(marker, 10) !== 1 ? ` start="${parseInt(marker, 10)}"` : "";
  return { html: ordered ? `<ol${from}>${html}</ol>` : `<ul>${html}</ul>`, next: index };
}

function blocks(lines) {
  const html = [];
  const startsTable = (index) => lines[index].includes("|") && TABLE_RULE.test(lines[index + 1] ?? "") &&
    lines[index + 1].includes("-") && lines[index + 1].includes("|");
  const startsBlock = (index) => HEADING.test(lines[index]) || RULE.test(lines[index]) || FENCE.test(lines[index]) ||
    /^ {0,3}>/.test(lines[index]) || LIST_ITEM.test(lines[index]) || startsTable(index);
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    const start = index;
    let match;
    if (!line.trim()) index++;
    else if ((match = FENCE.exec(line))) {
      const closing = new RegExp(`^ *${match[1][0]}{${match[1].length},} *$`);
      const depth = indentOf(line);
      const code = [];
      for (index++; index < lines.length && !closing.test(lines[index]); index++) {
        code.push(lines[index].slice(Math.min(depth, indentOf(lines[index]))));
      }
      index++;
      html.push(`<pre style="${CODE_FONT}">${escapeHtml(code.join("\n"))}</pre>`);
    } else if (RULE.test(line)) {
      html.push("<hr>");
      index++;
    } else if ((match = HEADING.exec(line))) {
      html.push(`<h${match[1].length}>${inline(match[2])}</h${match[1].length}>`);
      index++;
    } else if (/^ {0,3}>/.test(line)) {
      while (index < lines.length && /^ {0,3}>/.test(lines[index])) index++;
      const quoted = lines.slice(start, index).map((item) => item.replace(/^ {0,3}> ?/, ""));
      html.push(`<blockquote>${blocks(quoted)}</blockquote>`);
    } else if (LIST_ITEM.test(line)) {
      const result = list(lines, index);
      html.push(result.html);
      index = result.next;
    } else {
      if (startsTable(index)) {
        while (index < lines.length && lines[index].includes("|")) index++;
        // inline() reads the cells, so decoding them first would turn escaped symbols into formatting.
        const rows = markdownRows(lines.slice(start, index).join("\n"), (cell) => cell.replaceAll("\\|", "|"));
        if (rows) {
          html.push(table(rows));
          continue;
        }
        index = start;
      }
      for (index++; index < lines.length && lines[index].trim() && !startsBlock(index);) index++;
      // A line break in a chat answer is meant as one.
      html.push(`<p>${inline(lines.slice(start, index).map((item) => item.trim()).join("\n"))}</p>`);
    }
  }
  return html.join("");
}

function markdownToHtml(text) {
  return blocks(text.replaceAll("\r\n", "\n").split("\n").map((line) =>
    line.replace(/^[ \t]+/, (indent) => indent.replaceAll("\t", "    ")).trimEnd()));
}

module.exports = { markdownToHtml };
