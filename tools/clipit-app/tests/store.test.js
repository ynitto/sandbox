"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { test } = require("node:test");
const { Store, HISTORY_LIMIT, EXPIRE_DAYS } = require("../src/store");

const NOW = Date.UTC(2026, 0, 31);
const DAY = 24 * 60 * 60 * 1000;

function temporaryStore(t, now = () => NOW) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "clipit-store-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  return new Store(dir, now);
}

test("a corrupt clips.json is backed up and the store starts empty", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "clipit-store-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.writeFileSync(path.join(dir, "clips.json"), "{not json", "utf8");
  const store = new Store(dir);
  assert.deepEqual(store.clips, []);
  assert.deepEqual(store.notes, []);
  const backups = fs.readdirSync(dir).filter((name) => name.startsWith("clips.json.corrupt-"));
  assert.equal(backups.length, 1);
  assert.equal(fs.readFileSync(path.join(dir, backups[0]), "utf8"), "{not json");
  store.addText("復旧後のクリップ");
  assert.equal(new Store(dir).clips[0].text, "復旧後のクリップ");
});

test("updateClip cannot change id, kind or sha256", (t) => {
  const store = temporaryStore(t);
  const clip = store.addText("本文");
  store.updateClip(clip.id, { id: "0".repeat(32), kind: "image", sha256: "x", pinned: true });
  const updated = store.clips[0];
  assert.equal(updated.id, clip.id);
  assert.equal(updated.kind, "text");
  assert.equal(updated.sha256, undefined);
  assert.equal(updated.pinned, true);
});

test("invalid saved clip and note entries trigger corrupt-file recovery", async (t) => {
  for (const data of [
    { clips: [null] },
    { clips: [{ id: "legacy", kind: "text", text: "text", tags: [null] }] },
    { notes: [null] },
    { prompts: [{ text: "x", position: "middle" }] },
  ]) {
    await t.test(JSON.stringify(data), (t) => {
      const original = temporaryStore(t);
      const contents = JSON.stringify(data);
      fs.writeFileSync(original.path, contents, "utf8");
      const reopened = new Store(original.directory);
      assert.deepEqual(reopened.clips, []);
      assert.deepEqual(reopened.notes, []);
      const backup = fs.readdirSync(original.directory).find((name) => name.startsWith("clips.json.corrupt-"));
      assert.ok(backup);
      assert.equal(fs.readFileSync(path.join(original.directory, backup), "utf8"), contents);
    });
  }
});

test("text, metadata and notes persist, and exact duplicates move to the front", (t) => {
  const store = temporaryStore(t);
  assert.deepEqual(store.clips, []);
  const first = store.addText("日本語");
  assert.deepEqual(first, { id: first.id, kind: "text", text: "日本語", tags: [], pinned: false, copiedAt: NOW });
  const second = store.addText("日本語 ");
  store.updateClip(first.id, { tags: ["タグ"], pinned: true });
  const repeated = store.addText("日本語");
  assert.deepEqual(repeated, { ...first, tags: ["タグ"], pinned: true });
  assert.deepEqual(store.clips, [repeated, second]);

  const notes = [{ text: "メモ", checked: true }, { text: "次", checked: false }];
  store.saveNotes(notes);
  const reopened = new Store(store.directory);
  assert.deepEqual(reopened.clips, [repeated, second]);
  assert.deepEqual(reopened.notes, notes);
});

test("the formatted version follows the latest copy of the same text", (t) => {
  const store = temporaryStore(t);
  assert.equal(store.addText("a", "<b>a</b>").html, "<b>a</b>");
  assert.equal(new Store(store.directory).clips[0].html, "<b>a</b>");
  assert.equal("html" in store.addText("a"), false);
});

test("prompts start with defaults, persist, and stay empty once all are removed", (t) => {
  const store = temporaryStore(t);
  assert.ok(store.prompts.length > 0);
  store.savePrompts([{ text: "直して", position: "after" }]);
  store.addText("本文");
  store.saveNotes([]);
  assert.deepEqual(new Store(store.directory).prompts, [{ text: "直して", position: "after" }]);
  store.savePrompts([]);
  assert.deepEqual(new Store(store.directory).prompts, []);
});

test("copies expire after the chosen number of days, except pinned ones", (t) => {
  let now = NOW;
  const store = temporaryStore(t, () => now);
  assert.equal(store.expireDays, 30);
  const image = store.addImage(Buffer.from("old"));
  const pinned = store.addText("pinned");
  store.updateClip(pinned.id, { pinned: true });
  store.addText("copied again");
  now += 30 * DAY - 1;
  assert.equal(store.expire(), false);
  store.addText("copied again");
  now += 1;
  assert.equal(store.expire(), true);
  assert.deepEqual(store.clips.map(({ text }) => text), ["copied again", "pinned"]);
  assert.equal(fs.existsSync(store.imagePath(image)), false);

  store.updateClip(pinned.id, { pinned: false });
  assert.equal(store.expire(), false);
  store.saveExpireDays(0);
  now += 1000 * DAY;
  assert.equal(store.expire(), false);
  assert.equal(new Store(store.directory).expireDays, 0);
  store.saveExpireDays(1);
  assert.equal(store.expire(), true);
  assert.deepEqual(new Store(store.directory).clips, []);
  assert.throws(() => store.saveExpireDays(2), /有効期限/);
});

test("copies saved without a date count from the first check, and a bad setting deletes nothing", (t) => {
  const original = temporaryStore(t);
  const legacy = { id: "legacy", kind: "text", text: "old", tags: [], pinned: false };
  fs.writeFileSync(original.path, JSON.stringify({ clips: [legacy] }));
  assert.equal(new Store(original.directory, () => NOW).expire(), false);
  assert.equal(new Store(original.directory, () => NOW + 29 * DAY).expire(), false);
  assert.equal(new Store(original.directory, () => NOW + 30 * DAY).expire(), true);
  fs.writeFileSync(original.path, JSON.stringify({ clips: [{ ...legacy, copiedAt: 0 }], expireDays: "30" }));
  assert.equal(new Store(original.directory).expire(), false);
});

test("what a copy does and the assigned keys are kept, and unreadable ones change nothing", (t) => {
  const store = temporaryStore(t);
  assert.equal(store.onCopy, "none");
  assert.deepEqual(store.shortcuts, {});
  store.saveOnCopy("edit");
  store.saveShortcuts({ convert: "Control+Shift+C", edit: "F9" });
  const reopened = new Store(store.directory);
  assert.equal(reopened.onCopy, "edit");
  assert.deepEqual(reopened.shortcuts, { convert: "Control+Shift+C", edit: "F9" });
  assert.throws(() => store.saveOnCopy("always"), /無効/);
  assert.throws(() => store.saveShortcuts({ convert: "F9", edit: "F9" }), /使えません/);
  assert.throws(() => store.saveShortcuts({ edit: "Control+F7" }), /使えません/);
  assert.equal(new Store(store.directory).onCopy, "edit");

  fs.writeFileSync(store.path, JSON.stringify({ clips: [], onCopy: "always", shortcuts: { edit: "A" } }));
  const unreadable = new Store(store.directory);
  assert.equal(unreadable.onCopy, "none");
  assert.deepEqual(unreadable.shortcuts, {});
});

test("the panel offers exactly the supported expiry choices", () => {
  const html = fs.readFileSync(path.join(__dirname, "../src/renderer/index.html"), "utf8");
  const select = /<select id="expire-days"[\s\S]*?<\/select>/.exec(html)[0];
  assert.deepEqual([...select.matchAll(/value="(\d+)"/g)].map(([, days]) => Number(days)), [...EXPIRE_DAYS]);
});

test("history keeps the newest clip and prefers pinned entries when trimming", (t) => {
  const store = temporaryStore(t);
  const pinned = store.addText("pinned");
  store.updateClip(pinned.id, { pinned: true });
  const image = store.addImage(Buffer.from("old image"));
  for (let i = 0; i < HISTORY_LIMIT - 1; i++) store.addText(String(i));
  assert.equal(store.clips.length, 200);
  assert.equal(store.clips[0].text, String(HISTORY_LIMIT - 2));
  assert.equal(store.clips.at(-1).id, pinned.id);
  assert.equal(store.clips.some((clip) => clip.id === image.id), false);
  assert.equal(fs.existsSync(store.imagePath(image)), false);
});

test("image deduplication checks the file bytes and deletion removes the file", (t) => {
  const store = temporaryStore(t);
  const bytes = Buffer.from([0, 128, 255]);
  const first = store.addImage(bytes);
  const text = store.addText("間");
  assert.deepEqual(store.addImage(bytes), first);
  assert.deepEqual(store.clips, [first, text]);
  const imagePath = store.imagePath(first);
  assert.deepEqual(fs.readFileSync(imagePath), bytes);

  fs.writeFileSync(imagePath, Buffer.from("different bytes"));
  const other = store.addImage(bytes);
  assert.equal(first.sha256, other.sha256);
  assert.notEqual(first.id, other.id);
  store.deleteClip(first.id);
  assert.equal(fs.existsSync(imagePath), false);
  assert.deepEqual(new Store(store.directory).clips, [other, text]);
});

test("images saved without a digest are deduplicated and get a digest", (t) => {
  const store = temporaryStore(t);
  const legacy = { id: "legacy", kind: "image", tags: [], pinned: true };
  const bytes = Buffer.from("legacy image");
  fs.writeFileSync(store.imagePath(legacy), bytes);
  fs.writeFileSync(store.path, JSON.stringify({ clips: [legacy] }), "utf8");

  const reopened = new Store(store.directory);
  const clip = reopened.addImage(bytes);
  assert.equal(clip.id, legacy.id);
  assert.equal(clip.pinned, true);
  assert.match(clip.sha256, /^[a-f0-9]{64}$/);
  assert.equal(reopened.clips.length, 1);
});

test("broken Promise placeholders do not discard valid saved clips or notes", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "clipit-store-"));
  try {
    const valid = { id: "good", kind: "text", text: "keep me", tags: ["saved"], pinned: true };
    const notes = [{ text: "keep this too", checked: false }];
    const broken = { id: "bad", kind: "text", text: {}, tags: [], pinned: false };
    fs.writeFileSync(path.join(dir, "clips.json"), JSON.stringify({ clips: [broken, valid], notes }));
    const store = new Store(dir);
    assert.deepEqual(store.clips, [valid]);
    assert.deepEqual(store.notes, notes);
    assert.throws(() => store.addText(Promise.resolve("not saved")), /文字列が無効/);
    store.addText("new");
    assert.deepEqual(new Store(dir).clips.map(({ text }) => text), ["new", "keep me"]);
    assert.deepEqual(new Store(dir).notes, notes);
  } finally {
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("a copied file persists with its path and type, and copying it again moves it to the front", (t) => {
  const store = temporaryStore(t);
  const file = path.join(os.tmpdir(), "見積.pdf");
  const first = store.addFile(file, "other");
  store.addText("間のコピー");
  const again = store.addFile(file, "other");
  assert.equal(again.id, first.id);
  assert.equal(store.clips.length, 2);
  store.updateClip(first.id, { path: "/elsewhere", fileType: "program", pinned: true });
  const [saved] = new Store(store.directory).clips;
  assert.equal(saved.kind, "file");
  assert.equal(saved.path, file);
  assert.equal(saved.fileType, "other");
  assert.equal(saved.pinned, true);
  assert.throws(() => store.addFile("", "other"), /パスが無効/);
});

test("the dragged position is independent of history and invalid positions fall back", (t) => {
  const store = temporaryStore(t);
  store.addText("元のコピー");
  const before = fs.readFileSync(store.path, "utf8");
  assert.equal(store.panelPosition, null);
  store.savePanelPosition({ x: -270, y: 30, displayId: 9 });
  assert.deepEqual(new Store(store.directory).panelPosition, { x: -270, y: 30, displayId: 9 });
  assert.equal(fs.readFileSync(store.path, "utf8"), before);
  assert.throws(() => store.savePanelPosition({ x: Infinity, y: 30, displayId: 9 }), /位置が無効/);
  fs.writeFileSync(path.join(store.directory, "panel-position.json"), '{"x":"invalid","y":30,"displayId":9}', "utf8");
  const recovered = new Store(store.directory);
  assert.equal(recovered.panelPosition, null);
  assert.equal(recovered.clips[0].text, "元のコピー");
});

test("the update folder is kept apart from the copies and survives a broken file", (t) => {
  const store = temporaryStore(t);
  store.addText("元のコピー");
  const before = fs.readFileSync(store.path, "utf8");
  assert.equal(store.updateSource, "");
  store.saveUpdateSource("  \\\\server\\share\\clipit  ");
  assert.equal(new Store(store.directory).updateSource, "\\\\server\\share\\clipit");
  assert.equal(fs.readFileSync(store.path, "utf8"), before);
  assert.throws(() => store.saveUpdateSource(42), /更新元のフォルダが無効/);
  fs.writeFileSync(path.join(store.directory, "update.json"), "{", "utf8");
  const recovered = new Store(store.directory);
  assert.equal(recovered.updateSource, "");
  assert.equal(recovered.clips[0].text, "元のコピー");
});
