"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { pathToFileURL } = require("node:url");
const { parseUriList, toUriList, fileType, existingPaths, readTextFile } = require("../src/file-clip");
const { encodePanelState } = require("../src/panel-state");
const { searchClips } = require("../src/search");

const local = (name) => path.join(os.tmpdir(), name);

test("a copied-files list gives the local paths and skips comments and other URIs", () => {
  const files = [local("報告 書.txt"), local("a#b.png")];
  const list = "# copied\r\n" + toUriList(files) + "https://example.com/x\r\nfile:bad%\r\n";
  assert.deepEqual(parseUriList(list), files);
  assert.deepEqual(parseUriList(""), []);
});

test("files are typed by folder and extension, programs included", () => {
  const notFound = () => { throw Object.assign(new Error("gone"), { code: "ENOENT" }); };
  assert.equal(fileType(os.tmpdir()), "folder");
  for (const [name, type] of [
    ["shot.PNG", "image"], ["photo.jpeg", "image"], ["data.json", "text"], ["表.csv", "text"], ["README.md", "text"],
    ["setup.exe", "program"], ["run.bat", "program"], ["script.ps1", "program"], ["report.pdf", "other"], ["noext", "other"],
  ]) assert.equal(fileType(local(name), notFound), type, name);
});

test("a copied text is a list of files only when every line names one that exists", () => {
  const a = local("a b.txt");
  const b = local("c.png");
  const exists = (file) => [a, b].includes(file);
  assert.deepEqual(existingPaths(`${a}\r\n"${b}"\n`, exists), [a, b]);
  assert.deepEqual(existingPaths(a, exists), [a]);
  assert.equal(existingPaths(`${a}\n${local("gone.txt")}`, exists), null);
  assert.equal(existingPaths(`${a}\n\n${b}`, exists), null);
  assert.equal(existingPaths("a b.txt", () => true), null);
  assert.equal(existingPaths("ただの文", () => true), null);
});

test("a text file's contents are read without its BOM, and other files are refused", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "clipit-file-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const write = (name, data) => { const file = path.join(dir, name); fs.writeFileSync(file, data); return file; };
  assert.equal(readTextFile(write("a.json", "﻿{\"a\":1}\n")), "{\"a\":1}\n");
  assert.throws(() => readTextFile(write("b.txt", Buffer.from([0x50, 0x4b, 0, 3]))), /テキストとして読めない/);
  assert.throws(() => readTextFile(write("c.txt", Buffer.from([0x82, 0xa0]))), /UTF-8/);
  assert.throws(() => readTextFile(write("d.txt", " \n")), /空/);
  assert.throws(() => readTextFile(write("e.txt", "x"), { stat: () => ({ size: 2 * 1024 * 1024 }) }), /1MB/);
});

test("a copied file reaches the panel with its path and type and is found by name or kind", () => {
  const file = local("見積.pdf");
  const clip = { id: "f", kind: "file", path: file, fileType: "other", tags: [], copiedAt: 1 };
  const [state] = JSON.parse(encodePanelState({ clips: [clip], notes: [], prompts: [] })).clips;
  assert.equal(state.path, file);
  assert.equal(state.fileType, "other");
  assert.equal("text" in state, false);
  const image = { id: "g", kind: "file", path: local("shot.png"), fileType: "image", tags: [] };
  const clips = [clip, image, { id: "t", kind: "text", text: "メモ", tags: [] }];
  assert.deepEqual(searchClips(clips, "見積").map(({ id }) => id), ["f"]);
  assert.deepEqual(searchClips(clips, "ファイル").map(({ id }) => id), ["f", "g"]);
  assert.deepEqual(searchClips(clips, "画像").map(({ id }) => id), ["g"]);
  assert.equal(pathToFileURL(file).protocol, "file:");
});

test("macOS application bundles are programs even though they are directories", () => {
  assert.equal(fileType(local("Example.app"), () => ({ isDirectory: () => true })), "program");
});

test("a NUL in a file URI does not spoil the remaining files", () => {
  const file = local("ok.txt");
  assert.deepEqual(parseUriList(pathToFileURL(file).href + "%00bad\n" + toUriList([file])), [file]);
});
