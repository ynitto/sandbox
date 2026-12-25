"use strict";

// Runs in the panel, where DOMParser reads copied HTML without loading or executing anything.
(() => {
  const SKIPPED = new Set(["STYLE", "SCRIPT", "HEAD", "TITLE", "NOSCRIPT", "TEMPLATE", "SVG", "BUTTON"]);
  const BLOCKS = new Set(["P", "DIV", "SECTION", "ARTICLE", "MAIN", "HEADER", "FOOTER", "ASIDE", "NAV", "FIGURE", "FIGCAPTION",
    "H1", "H2", "H3", "H4", "H5", "H6", "UL", "OL", "LI", "PRE", "BLOCKQUOTE", "TABLE", "HR", "DL", "DT", "DD", "DETAILS", "SUMMARY", "BODY", "HTML"]);
  const NO_EMPHASIS = new Set(["BR", "IMG", "INPUT", "CODE", "KBD", "SAMP"]);
  const tagOf = (node) => node.nodeType === 1 ? node.tagName.toUpperCase() : "";
  const styleOf = (node) => (node.getAttribute("style") ?? "").toLowerCase();
  const children = (node) => [...node.childNodes];

  // Put the marks inside the surrounding spaces, where Markdown recognises them.
  function wrap(text, mark) {
    const [, before, body, after] = /^(\s*)([\s\S]*?)(\s*)$/.exec(text);
    return body ? before + mark + body + mark + after : text;
  }

  function emphasis(node, tag) {
    const style = styleOf(node);
    const weight = /font-weight:\s*(\w+)/.exec(style)?.[1];
    return {
      // Google Docs wraps everything in <b style="font-weight:normal">.
      bold: weight ? weight === "bold" || weight === "bolder" || Number(weight) >= 600 : tag === "B" || tag === "STRONG",
      italic: /font-style:\s*(?:italic|oblique)/.test(style) || ((tag === "I" || tag === "EM") && !/font-style:\s*normal/.test(style)),
      strike: ["S", "DEL", "STRIKE"].includes(tag) || /text-decoration[^;]*line-through/.test(style),
    };
  }

  // The emphasis an element adds to what is around it: "bold,italic", or "" for none.
  function addedMarks(node, active) {
    const tag = tagOf(node);
    if (!tag || SKIPPED.has(tag) || NO_EMPHASIS.has(tag)) return "";
    const own = emphasis(node, tag);
    return ["bold", "italic", "strike"].filter((name) => own[name] && !active[name]).join();
  }

  // Word and Teams split one bold phrase over several elements. Marked one by one they would read
  // "**a****b**", which is not Markdown, so neighbours with the same emphasis share one mark.
  function inlineAll(siblings, active) {
    const nodes = siblings.filter((node) => node.nodeType === 1 || node.nodeType === 3); // not comments
    let result = "";
    for (let index = 0; index < nodes.length;) {
      const marks = addedMarks(nodes[index], active);
      let text = inline(nodes[index++], active);
      while (marks && index < nodes.length && addedMarks(nodes[index], active) === marks) text += inline(nodes[index++], active);
      if (marks.includes("bold")) text = wrap(text, "**");
      if (marks.includes("italic")) text = wrap(text, "*");
      if (marks.includes("strike")) text = wrap(text, "~~");
      result += text;
    }
    return result;
  }

  // The text without the marks of the element itself, which inlineAll adds.
  // ponytail: symbols in ordinary text are not escaped; readable text matters more here than an exact round trip.
  function inline(node, active) {
    if (node.nodeType === 3) return node.textContent.replace(/[\s ]+/g, " ");
    const tag = tagOf(node);
    if (!tag || SKIPPED.has(tag) || /mso-list:\s*ignore|display:\s*none/.test(styleOf(node))) return "";
    if (tag === "BR") return "\n";
    if (tag === "IMG") return node.getAttribute("alt") ?? "";
    if (tag === "INPUT") return node.getAttribute("type") === "checkbox" ? (node.getAttribute("checked") === null ? "[ ] " : "[x] ") : "";
    if (tag === "CODE" || tag === "KBD" || tag === "SAMP") {
      const code = node.textContent;
      const ticks = "`".repeat(Math.max(0, ...[...code.matchAll(/`+/g)].map(([run]) => run.length)) + 1);
      const space = ticks.length > 1 ? " " : "";
      return code.trim() ? ticks + space + code + space + ticks : code;
    }
    const own = emphasis(node, tag);
    const next = { bold: active.bold || own.bold, italic: active.italic || own.italic, strike: active.strike || own.strike };
    let text = inlineAll(children(node), next);
    if (tag === "A") {
      const url = node.getAttribute("href") ?? "";
      const label = text.trim();
      if (label && /^(?:https?:|mailto:)/i.test(url)) {
        const address = url.replaceAll("(", "%28").replaceAll(")", "%29").replace(/\s/g, "%20");
        text = label === url ? url : text.replace(label, () => `[${label.replace(/\n+/g, " ")}](${address})`);
      }
    }
    return text;
  }

  const tidy = (text) => text.replace(/ *\n */g, "\n").replace(/ {2,}/g, " ").trim();
  const heading = (node, level) => {
    const text = tidy(inlineAll([node], { bold: true })).replace(/\n+/g, " ");
    return text && "#".repeat(level) + " " + text;
  };
  const indent = (text, size) => text.replace(/\n(?=[^\n])/g, "\n" + " ".repeat(size));

  function pre(node) {
    const code = node.textContent.replace(/\n$/, "");
    const inner = children(node).find((child) => tagOf(child) === "CODE") ?? node;
    const language = /(?:language|lang)-([\w+#-]+)/.exec(inner.getAttribute("class") ?? "")?.[1] ?? "";
    const longest = Math.max(2, ...[...code.matchAll(/`+/g)].map(([run]) => run.length));
    const fence = "`".repeat(longest + 1);
    return code.trim() && `${fence}${language}\n${code}\n${fence}`;
  }

  // Markdown has no negative list numbers, so those count as not given.
  function listNumber(node, attribute) {
    const value = Number.parseInt(node.getAttribute(attribute), 10);
    return value >= 0 ? value : null;
  }

  function list(node) {
    let width = 2; // of the marker above, which a nested list has to clear
    let number = listNumber(node, "start") ?? 1;
    const items = [];
    for (const child of children(node)) {
      const tag = tagOf(child);
      // Word and Google Docs put a nested list beside its item instead of inside it.
      if ((tag === "UL" || tag === "OL") && items.length) items.push(" ".repeat(width) + indent(list(child), width));
      else if (tag) {
        number = listNumber(child, "value") ?? number;
        const marker = tagOf(node) === "OL" ? `${number++}. ` : "- ";
        const text = blocks(child).join("\n");
        if (text) {
          width = marker.length;
          items.push(marker + indent(text, width));
        }
      }
    }
    return items.join("\n");
  }

  // Each row with the number of rows from it to the end of its group, where a rowspan stops.
  function rowsOf(node) {
    let left = children(node).filter((child) => tagOf(child) === "TR").length;
    return children(node).flatMap((child) => {
      const tag = tagOf(child);
      return tag === "TR" ? [{ row: child, left: left-- }] : ["THEAD", "TBODY", "TFOOT"].includes(tag) ? rowsOf(child) : [];
    });
  }

  function tableCell(cell) {
    const text = blocks(cell, { bold: tagOf(cell) === "TH" }).join("\n").replaceAll("|", "\\|").replace(/\n+/g, "<br>");
    const span = Math.min(100, Math.max(1, Number.parseInt(cell.getAttribute("colspan"), 10) || 1));
    // 0 means "to the end of the row group"; anything unreadable is one row.
    const rowspan = Number.parseInt(cell.getAttribute("rowspan"), 10);
    return { text, span, rowspan: rowspan >= 0 ? rowspan : 1 };
  }

  function table(node) {
    const cells = rowsOf(node).map(({ row, left }) =>
      ({ left, row: children(row).filter((cell) => ["TD", "TH"].includes(tagOf(cell))) }));
    const width = Math.max(0, ...cells.map(({ row }) => row.length));
    // A single column is page layout, not data.
    if (width < 2) return cells.flatMap(({ row }) => row).flatMap(blocks).join("\n\n");
    // Rows that a cell above still covers, by column. A covered place is left empty, as with colspan.
    let covered = [];
    const rows = cells.map(({ row, left }) => {
      const line = [];
      const below = covered.map((count) => count - 1);
      const skipCovered = () => { while (covered[line.length] > 0) line.push(""); };
      for (const cell of row) {
        skipCovered();
        const { text, span, rowspan } = tableCell(cell);
        for (let index = 0; index < span; index++) {
          below[line.length] = Math.min(left, rowspan || left) - 1;
          line.push(index ? "" : text);
        }
      }
      skipCovered(); // A row can be entirely covered by cells from above.
      covered = below;
      return line;
    }).filter((row) => row.length);
    const columns = Math.max(...rows.map((row) => row.length));
    const line = (row) => "| " + Array.from({ length: columns }, (_, index) => row[index] ?? "").join(" | ") + " |";
    return [line(rows[0]), line(Array(columns).fill("---")), ...rows.slice(1).map(line)].join("\n");
  }

  // Word writes list items as paragraphs whose bullet is ordinary, specially marked text.
  function wordItem(node) {
    const level = Number(/mso-list:\s*l\d+\s+level(\d+)/.exec(styleOf(node))?.[1]);
    if (!level) return null;
    const number = /^\s*(\d+)[.)]/.exec(node.textContent)?.[1];
    return { level, marker: number ? `${number}. ` : "- ", text: tidy(inlineAll([node], {})) };
  }

  // A sub-item has to clear the markers of the items above it, whose width depends on the number.
  function wordList(items) {
    let above = [];
    return items.map(({ level, marker, text }) => {
      above = above.filter((item) => item.level < level);
      const width = above.reduce((sum, item) => sum + item.marker.length, 0);
      above.push({ level, marker });
      return " ".repeat(width) + marker + indent(text, width + marker.length);
    }).join("\n");
  }

  function block(node, active) {
    const tag = tagOf(node);
    if (/^H[1-6]$/.test(tag)) return [heading(node, Number(tag[1]))];
    if (tag === "PRE") return [pre(node)];
    if (tag === "UL" || tag === "OL") return [list(node)];
    if (tag === "TABLE") return [table(node)];
    if (tag === "HR") return ["---"];
    if (tag === "BLOCKQUOTE") return [blocks(node, active).join("\n\n").replace(/^/gm, "> ").replace(/^> $/gm, ">")];
    const item = tag === "P" && wordItem(node);
    return item ? [{ item }] : blocks(node, active);
  }

  const hasBlock = (node) => children(node).some((child) => BLOCKS.has(tagOf(child)) || (tagOf(child) && hasBlock(child)));

  function blocks(node, active = {}) {
    const result = [];
    let pending = [];
    const flush = () => {
      const text = tidy(inlineAll(pending, active));
      if (text) result.push(text);
      pending = [];
    };
    for (const child of children(node)) {
      const tag = tagOf(child);
      if (SKIPPED.has(tag)) continue;
      // Page fragments often wrap whole blocks in a <span>, <b> or <a>.
      if (BLOCKS.has(tag) || (tag && hasBlock(child))) {
        flush();
        result.push(...block(child, active));
      } else pending.push(child);
    }
    flush();
    const joined = [];
    for (const part of result.filter(Boolean)) {
      if (typeof part === "string") joined.push(part);
      else if (Array.isArray(joined.at(-1))) joined.at(-1).push(part.item);
      else joined.push([part.item]);
    }
    return joined.map((part) => Array.isArray(part) ? wordList(part) : part);
  }

  const htmlToMarkdown = (root) => blocks(root).join("\n\n");
  if (typeof module === "undefined") globalThis.htmlToMarkdown = htmlToMarkdown;
  else module.exports = { htmlToMarkdown };
})();
