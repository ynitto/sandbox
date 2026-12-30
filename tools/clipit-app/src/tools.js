"use strict";

const { FORMATS, formatOutput, markedTable } = require("./formats");

// ponytail: rows run one by one in the main process (about 0.1 ms each); move to a worker if this must grow.
const MAX_ROWS = 5000;

const lastLine = (text) => text.replace(/\r?\n$/, "");
const linesOf = (text) => lastLine(text).split(/\r?\n/);
const pick = (key) => (stdout) => JSON.parse(stdout)[key];
const pattern = { id: "pattern", label: "パターン", placeholder: "例  [0-9]+", required: true };
const count = { id: "count", label: "件数", type: "number", value: 1, min: 1, max: 1000 };

// Excel writes 2026/1/5 9:00, while devkit accepts only zero-padded ISO dates.
const isoDate = (text) => text.trim().replace(
  /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:([ T])(\d{1,2})(?=:))?/,
  (_, year, month, day, separator, hour) => `${year}-${month.padStart(2, "0")}-${day.padStart(2, "0")}` +
    (separator ? separator + hour.padStart(2, "0") : ""),
);
const readable = (iso) => iso.slice(0, 19).replace("T", " ");
const timestamp = (read) => ({ command: "ts", argv: () => ["--json"], stdin: isoDate, read: (out) => String(read(JSON.parse(out))) });

// One entry is one action in the user's words. "words" holds extra search terms only.
const TOOLS = [
  { id: "uuid", kind: "generate", label: "UUID", words: "guid 一意 識別子 生成", command: "uuid", fields: [count] },
  { id: "password", kind: "generate", label: "パスワード", words: "password pw 乱数 ランダム 生成", command: "pw",
    fields: [count, { id: "length", label: "文字数", type: "number", value: 16, min: 4, max: 256 }],
    argv: ({ length }) => ["--length", String(length)] },
  { id: "password-plain", kind: "generate", label: "パスワード（記号なし）", words: "password pw 英数字 ランダム 生成", command: "pw",
    fields: [count, { id: "length", label: "文字数", type: "number", value: 16, min: 4, max: 256 }],
    argv: ({ length }) => ["--length", String(length), "--no-symbols"] },
  { id: "ulid", kind: "generate", label: "ULID", words: "一意 識別子 時刻順 生成", command: "ulid", fields: [count] },
  { id: "sequence", kind: "generate", label: "連番", words: "番号 数字 no sequence 生成",
    fields: [{ ...count, value: 10 }, { id: "start", label: "開始", type: "number", value: 1, min: 0, max: 1e9 }],
    make: ({ count: size, start }) => Array.from({ length: size }, (_, index) => String(start + index)) },
  { id: "now", kind: "generate", label: "現在日時", words: "今 時刻 日付 now 生成", fields: [],
    command: "ts", argv: () => ["--now", "--json"], read: (out) => readable(pick("local")(out)) },

  { id: "to-date", kind: "each", label: "日時に変換", words: "unix タイムスタンプ timestamp epoch 時刻 日付", ...timestamp(({ local }) => readable(local)) },
  { id: "to-utc", kind: "each", label: "UTC日時に変換", words: "unix タイムスタンプ timestamp epoch iso 8601 時刻", ...timestamp(({ utc }) => utc) },
  { id: "to-epoch", kind: "each", label: "UNIX時刻に変換（秒）", words: "タイムスタンプ timestamp epoch 日時", ...timestamp(({ epoch_s: value }) => value) },
  { id: "to-epoch-ms", kind: "each", label: "UNIX時刻に変換（ミリ秒）", words: "タイムスタンプ timestamp epoch 日時", ...timestamp(({ epoch_ms: value }) => value) },

  { id: "base64", kind: "each", label: "Base64エンコード", words: "b64 encode 変換", command: "b64" },
  { id: "base64-decode", kind: "each", label: "Base64デコード", words: "b64 decode 戻す 復号", command: "b64", argv: () => ["--decode"] },
  { id: "url-encode", kind: "each", label: "URLエンコード", words: "encode パーセント %", command: "url", argv: (_, input) => ["--encode=" + input] },
  { id: "url-decode", kind: "each", label: "URLデコード", words: "decode パーセント % 戻す", command: "url", argv: (_, input) => ["--decode=" + input],
    // devkit returns malformed input unchanged with only a warning.
    valid: ({ stderr }) => !stderr },
  { id: "hex", kind: "each", label: "16進数エンコード", words: "hex encode", command: "b32", argv: () => ["--format", "hex"] },
  { id: "hex-decode", kind: "each", label: "16進数デコード", words: "hex decode 戻す", command: "b32", argv: () => ["--format", "hex", "--decode"] },

  ...[["sha256", "SHA-256"], ["sha1", "SHA-1"], ["sha512", "SHA-512"], ["md5", "MD5"]].map(([id, name]) => ({
    id, kind: "each", label: name + "ハッシュ", words: id + " hash checksum チェックサム", command: "hash", argv: () => ["--algo", id],
  })),

  ...[["camel", "camelCase"], ["pascal", "PascalCase"], ["snake", "snake_case"], ["kebab", "kebab-case"],
    ["upper-snake", "UPPER_SNAKE_CASE"], ["upper", "大文字"], ["lower", "小文字"]].map(([id, name]) => ({
    id: "case-" + id, kind: "each", label: name + "に変換", words: id + " case ケース 命名 変数名 表記", command: "case", argv: () => ["--to", id],
  })),

  { id: "lines-unique", kind: "whole", label: "重複行を除く", words: "uniq unique distinct 行", command: "lines", argv: () => ["--uniq"] },
  { id: "lines-sort", kind: "whole", label: "行を並べ替える", words: "sort ソート 昇順", command: "lines", argv: () => ["--sort"] },
  { id: "lines-sort-number", kind: "whole", label: "行を数値順に並べ替える", words: "sort ソート 昇順 数字", command: "lines", argv: () => ["--sort", "--numeric"] },
  { id: "lines-count", kind: "whole", label: "同じ行を数える", words: "uniq count 重複 集計 件数", command: "lines", argv: () => ["--uniq", "--count"] },
  { id: "lines-reverse", kind: "whole", label: "行を逆順にする", words: "reverse 反転", command: "lines", argv: () => ["--reverse"] },
  { id: "lines-shuffle", kind: "whole", label: "行をシャッフル", words: "shuffle ランダム 並べ替え", command: "lines", argv: () => ["--shuffle"] },

  { id: "yaml-json", kind: "whole", label: "YAMLをJSONに変換", words: "yml", command: "yaml", argv: () => ["--to", "json"] },
  { id: "json-yaml", kind: "whole", label: "JSONをYAMLに変換", words: "yml", command: "yaml", argv: () => ["--to", "yaml"] },
  { id: "jwt", kind: "whole", label: "JWTの中身を見る", words: "token トークン デコード decode", command: "jwt", stdin: (text) => text.trim() },
  { id: "url-parts", kind: "whole", label: "URLを分解", words: "クエリ パラメーター query host", command: "url", argv: (_, input) => [input.trim()] },
  { id: "subnet", kind: "whole", label: "サブネットを計算", words: "ip cidr ネットワーク アドレス network", command: "ip", argv: (_, input) => ["info", input.trim()] },
  { id: "qr", kind: "whole", label: "QRコード（SVG）", words: "qr 二次元 バーコード", command: "qr", stdin: lastLine },
  { id: "markdown-toc", kind: "whole", label: "Markdownの目次を作成・更新", words: "toc 見出し アウトライン もくじ",
    command: "toc", argv: () => ["--create", "--stdout", "-"], read: (out) => out },

  ...["hex", "rgb", "hsl"].map((id) => ({
    id: "color-" + id, kind: "each", label: `色を${id.toUpperCase()}に変換`, column: id.toUpperCase(), words: "color カラー カラーコード",
    command: "color", argv: (_, input) => ["--json", input.trim()], read: pick(id),
  })),
  { id: "cron", kind: "each", label: "cronの次回実行", column: "次回実行", words: "スケジュール 定期 時刻", command: "cron",
    fields: [{ id: "times", label: "回数", type: "number", value: 1, min: 1, max: 50 }],
    argv: ({ times }, input) => ["--count", String(times), input.trim()] },
  { id: "regex-find", kind: "each", label: "正規表現で取り出す", column: "抽出", words: "regex 抽出 検索 マッチ", live: false, command: "regex", fields: [pattern],
    argv: (values) => ["--json", "--", values.pattern],
    read: (out) => JSON.parse(out).matches.map(({ match, groups }) => groups[0] ?? match).join(", ") },
  { id: "regex-replace", kind: "each", label: "正規表現で置換", column: "置換後", words: "regex replace 置き換え", live: false, command: "regex",
    fields: [pattern, { id: "replacement", label: "置換後" }],
    argv: (values) => ["--replace=" + values.replacement, "--", values.pattern] },
  { id: "input", kind: "each", label: "入力をそのまま列にする", words: "表 列 追加 コピー", column: "入力", same: true },

  ...FORMATS.filter(({ id }) => id !== "raw").map(({ id, label }) => ({
    id: "format-" + id, kind: "format", format: id, label: label + "に変換", words: "形式 整形 表 " + id.replaceAll("-", " "),
  })),
];

// serve keeps listening after it returns and the panel has no way to stop it.
const commandTools = (devkit) => (devkit?.listCommands() ?? []).filter(({ name }) => name !== "serve")
  .map(({ name, help, usage, example }) => ({
    id: "command-" + name, kind: "command", command: name, live: false, label: name + "（詳細指定）", words: help, title: help + "\n" + usage,
    fields: [{ id: "argv", label: "引数", wide: true, placeholder: example.replace(`devkit ${name}`, "").trim() }],
  }));

function listTools(devkit) {
  const usable = devkit ? TOOLS : TOOLS.filter(({ command }) => !command);
  return [...usable, ...commandTools(devkit)]
    .map(({ id, kind, label, words, title, live = true, fields = [], format, column }) =>
      ({ id, kind, label, words, title, live, fields, format, column: column ?? label.replace(/に変換/, "") }));
}

function splitArguments(text) {
  const args = [];
  let token = "";
  let quote = "";
  let started = false;
  for (let i = 0; i < text.length; i++) {
    const char = text[i];
    const next = text[i + 1];
    if (char === "\\" && quote !== "'" && next &&
        (next === quote || (!quote && (/\s/.test(next) || next === '"' || next === "'")))) {
      token += next;
      i++;
      started = true;
    } else if (quote) {
      if (char === quote) quote = "";
      else token += char;
    } else if (char === '"' || char === "'") {
      quote = char;
      started = true;
    } else if (/\s/.test(char)) {
      if (started) args.push(token);
      token = "";
      started = false;
    } else {
      token += char;
      started = true;
    }
  }
  if (quote) throw new Error("引数のクォートが閉じていません。");
  if (started) args.push(token);
  return args;
}

function fieldValues(fields = [], values = {}) {
  return Object.fromEntries(fields.map(({ id, label, type, min, max, required }) => {
    const value = values[id] ?? "";
    if (type === "number") {
      const number = Number(value);
      if (value === "" || !Number.isInteger(number) || number < min || number > max) {
        throw new Error(`${label}は${min}〜${max}の整数で入力してください。`);
      }
      return [id, number];
    }
    if (typeof value !== "string") throw new Error(`${label}が無効です。`);
    if (required && !value) throw new Error(`${label}を入力してください。`);
    return [id, value];
  }));
}

async function execute(devkit, name, argv, stdin) {
  if (!devkit) throw new Error("devkit の index.js が見つかりません。");
  const result = await devkit.runCommand(name, argv, { stdin });
  if (result.stdoutBuffer) {
    try { new TextDecoder("utf-8", { fatal: true }).decode(result.stdoutBuffer); }
    catch { throw new Error("結果がUTF-8テキストではないため、クリップボード用に変換できません。"); }
  }
  return result;
}

// Duplicate or empty headings would collapse columns when the table becomes JSON.
function uniqueLabel(label, used, index) {
  const base = label.trim() || `${index + 1}列目`;
  let name = base;
  for (let i = 2; used.has(name); i++) name = `${base} ${i}`;
  used.add(name);
  return name;
}

function tableFromText(text) {
  const rows = markedTable(text);
  if (!rows || rows.length < 2) return null;
  const used = new Set();
  return rows[0].map((label, index) => ({ label: uniqueLabel(label, used, index), cells: rows.slice(1).map((row) => row[index]) }));
}

function checkTable(table) {
  if (!Array.isArray(table) || !table.length || !table.every((column) => typeof column?.label === "string" &&
      Array.isArray(column.cells) && column.cells.length === table[0].cells.length &&
      column.cells.every((cell) => typeof cell === "string"))) throw new Error("表の形式が無効です。");
  return table;
}

/**
 * Run one tool. The result is either a column ({ cells, base }) or plain text ({ text }).
 * base holds the columns the new one lines up with: the table being built, or the input.
 */
async function runTool(devkit, { id, text = "", table = null, source = 0, byLine = true, values = {} }) {
  const tool = [...TOOLS, ...commandTools(devkit)].find((item) => item.id === id);
  if (!tool) throw new Error("ツールが見つかりません。");
  if (typeof text !== "string" || text.length > 4 * 1024 * 1024) throw new Error("入力が大きすぎます。");
  if (table) checkTable(table);

  if (tool.kind === "generate") {
    // Next to a table, the number of rows decides the count.
    const options = fieldValues(tool.fields, table ? { ...values, count: 1 } : values);
    const size = table ? table[0].cells.length : options.count ?? 1;
    if (tool.make) return { base: table ?? [], cells: tool.make({ ...options, count: size }), failed: 0 };
    const result = await execute(devkit, tool.command,
      [...(options.count === undefined ? [] : ["--count", String(size)]), ...(tool.argv?.(options) ?? [])], "");
    if (result.code !== 0) throw new Error(lastLine(result.stderr) || "生成できませんでした。");
    const cells = tool.read ? Array(size).fill(tool.read(result.stdout)) : linesOf(result.stdout);
    return { base: table ?? [], cells, failed: 0 };
  }

  const options = fieldValues(tool.fields, values);
  if (tool.kind === "each") {
    if (!table && !text.trim()) return { empty: true };
    const base = table ?? (byLine ? tableFromText(text) : null) ??
      [{ label: "入力", cells: byLine ? linesOf(text) : [text] }];
    const input = base[source]?.cells;
    if (!input) throw new Error("入力にする列がありません。");
    if (input.length > MAX_ROWS) throw new Error(`一度に処理できるのは${MAX_ROWS.toLocaleString("en-US")}行までです。`);
    if (tool.same) return { base: base.length === 1 ? [] : base.slice(0, -1), cells: base.at(-1).cells, label: base.at(-1).label, failed: 0 };
    let failed = 0;
    const cells = [];
    for (const cell of input) {
      if (!cell.trim()) { cells.push(""); continue; }
      try {
        const result = await execute(devkit, tool.command, tool.argv?.(options, cell) ?? [], tool.stdin?.(cell) ?? cell);
        // "regex" reports "no match" with code 1: that is an empty cell, not a failure.
        if (tool.command === "regex" && result.code === 1) { cells.push(""); continue; }
        if (result.code !== 0 || (tool.valid && !tool.valid(result))) throw new Error(result.stderr);
        cells.push(tool.read ? tool.read(result.stdout) : lastLine(result.stdout));
      } catch (error) {
        // A broken pattern fails on every row, so tell the user why instead of counting rows.
        if (tool.command === "regex") throw new Error("正規表現が正しくありません。");
        cells.push("");
        failed++;
      }
    }
    if (failed && failed === input.filter((cell) => cell.trim()).length) {
      throw new Error(`「${tool.label}」に使えない入力です。`);
    }
    return { base, cells, failed };
  }

  if (tool.kind === "format") {
    if (table) return { text: formatTable(table, tool.format) };
    return text.trim() ? { text: formatOutput(text, tool.format) } : { empty: true };
  }

  if (tool.kind === "whole") {
    if (!text.trim()) return { empty: true };
    const result = await execute(devkit, tool.command, tool.argv?.(options, text) ?? [], tool.stdin?.(text) ?? text);
    if (result.code !== 0) throw new Error(`「${tool.label}」に使えない入力です。`);
    return { text: tool.read ? tool.read(result.stdout) : lastLine(result.stdout) };
  }

  const { code, stdout, stderr } = await execute(devkit, tool.command, splitArguments(options.argv), text);
  // Keep the output of a failed command readable, but never offer it for copying.
  return code === 0 ? { text: stdout, command: tool.command, note: stderr } : { text: stdout + stderr, code };
}

// A single column is a list: "raw" gives its values only. Several columns always keep their headings.
function formatTable(table, format) {
  checkTable(table);
  const rows = table[0].cells.map((_, row) => table.map(({ cells }) => cells[row]));
  if (table.length === 1 && format === "raw") return table[0].cells.join("\n");
  if (["json", "json-one-line", "jsonl"].includes(format)) {
    const used = new Set();
    const labels = table.map(({ label }, index) => uniqueLabel(label, used, index));
    const value = table.length === 1 ? table[0].cells :
      rows.map((row) => Object.fromEntries(row.map((cell, index) => [labels[index], cell])));
    return formatOutput(JSON.stringify(value), format);
  }
  const data = JSON.stringify([table.map(({ label }) => label), ...rows]);
  if (format === "markdown-code" || format === "markdown-collapsible-code") {
    return formatOutput(formatOutput(data, "tsv"), format);
  }
  return formatOutput(data, format === "raw" ? "tsv" : format);
}

module.exports = { listTools, runTool, formatTable, splitArguments };
