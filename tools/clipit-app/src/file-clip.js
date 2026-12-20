"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { fileURLToPath, pathToFileURL } = require("node:url");

// Electron reads and writes the OS's copied-files format (CF_HDROP, NSFilenamesPboardType) as this type.
const FILE_LIST_TYPE = "text/uri-list";

const IMAGE = new Set([".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".ico"]);
const TEXT = new Set([
  ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".log", ".yaml", ".yml", ".toml",
  ".ini", ".cfg", ".conf", ".xml", ".html", ".htm", ".css", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx",
  ".py", ".rb", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".hpp", ".cs", ".sql", ".adoc", ".rst", ".env",
]);
// Opening these runs them, so ClipIt only shows them in their folder.
const PROGRAM = new Set([
  ".exe", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".wsf", ".wsh", ".msi", ".msp", ".scr",
  ".lnk", ".url", ".hta", ".cpl", ".jar", ".reg", ".app", ".command", ".sh", ".pkg",
]);
// Larger text files are opened in their own application instead.
const MAX_TEXT_BYTES = 1024 * 1024;

// RFC 2483: one URI per line, "#" starts a comment. Only local files are kept.
function parseUriList(text) {
  const paths = [];
  for (const line of text.split(/\r?\n/)) {
    const uri = line.trim();
    if (!uri || uri.startsWith("#") || !/^file:/i.test(uri)) continue;
    try {
      const file = fileURLToPath(uri);
      if (!file.includes("\0")) paths.push(file);
    } catch {
      // A malformed entry is skipped; the others are still files.
    }
  }
  return paths;
}

function toUriList(paths) {
  return paths.map((file) => pathToFileURL(file).href).join("\r\n") + "\r\n";
}

// App bundles and installers can be directories but must not be opened as ordinary folders.
const isProgramPath = (file) => PROGRAM.has(path.extname(file).toLowerCase());

// "folder", "image", "text", "program" or "other". A file that cannot be read is typed by its name.
function fileType(file, stat = fs.statSync) {
  const extension = path.extname(file).toLowerCase();
  // macOS application bundles are directories that launch on open.
  if (extension === ".app") return "program";
  try {
    if (stat(file).isDirectory()) return "folder";
  } catch {
    // Gone or unreadable: the name still tells what it was.
  }
  if (isProgramPath(file)) return "program";
  if (IMAGE.has(extension)) return "image";
  if (TEXT.has(extension)) return "text";
  return "other";
}

// The files a copied text names, one per line (quoted as Explorer does), when every one of them exists.
function existingPaths(text, exists = fs.existsSync) {
  if (text.length > 100_000) return null;
  const lines = text.trim().split(/\r?\n/).map((line) => line.trim().replace(/^(["'])(.*)\1$/, "$2"));
  if (lines.length > 1000) return null;
  return lines.every((line) => line && path.isAbsolute(line) && exists(line)) ? lines : null;
}

function readTextFile(file, { readFile = fs.readFileSync, stat = fs.statSync } = {}) {
  if (stat(file).size > MAX_TEXT_BYTES) throw new Error("1MB を超えるファイルは取り込めません。「開く」で開いてください。");
  const data = readFile(file);
  if (data.includes(0)) throw new Error("テキストとして読めないファイルです。");
  const text = data.toString("utf8").replace(/^﻿/, "");
  if (text.includes("�")) throw new Error("UTF-8 のテキストとして読めないファイルです。");
  if (!text.trim()) throw new Error("ファイルが空です。");
  return text;
}

module.exports = { FILE_LIST_TYPE, MAX_TEXT_BYTES, parseUriList, toUriList, fileType, isProgramPath, existingPaths, readTextFile };
