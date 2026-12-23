"use strict";

const fs = require("node:fs");
const path = require("node:path");
const { createHash, randomUUID } = require("node:crypto");
const { DEFAULT_PROMPTS, isPrompt } = require("./clean-text");
const { normalizeShortcuts } = require("./shortcuts");

const HISTORY_LIMIT = 200;
const DAY = 24 * 60 * 60 * 1000;
// 0 keeps copies until the user deletes them.
const EXPIRE_DAYS = Object.freeze([1, 7, 30, 90, 0]);
const DEFAULT_EXPIRE_DAYS = 30;
// What happens when something is copied in another app: nothing, the panel comes to the front, or the
// panel opens the copy's edit screen.
const AUTO_HIDE_SECONDS = Object.freeze([0, 3, 5, 10, 15, 30, 60]);
const ON_COPY = Object.freeze(["none", "show", "edit"]);

// Older builds could persist an unresolved clipboard Promise as an empty object.
function isBrokenClipboardText(clip) {
  const { text } = clip;
  return clip.kind === "text" && text !== null && typeof text === "object" &&
    !Array.isArray(text) && Object.keys(text).length === 0;
}

const validPanelPosition = (position) => position && [position.x, position.y, position.displayId].every(Number.isSafeInteger);

class Store {
  #now;

  constructor(dir, now = Date.now) {
    this.#now = now;
    this.directory = dir;
    this.images = path.join(dir, "images");
    this.path = path.join(dir, "clips.json");
    fs.mkdirSync(this.images, { recursive: true });
    let data = {};
    if (fs.existsSync(this.path)) {
      try {
        data = JSON.parse(fs.readFileSync(this.path, "utf8"));
        const clips = data?.clips ?? [];
        const notes = data?.notes ?? [];
        const prompts = data?.prompts ?? [];
        if (data === null || typeof data !== "object" || Array.isArray(data) ||
            !Array.isArray(clips) || !clips.every((clip) =>
              typeof clip?.id === "string" &&
              (clip.kind === "image" || (clip.kind === "text" &&
                (typeof clip.text === "string" || isBrokenClipboardText(clip))) ||
                (clip.kind === "file" && typeof clip.path === "string" && typeof clip.fileType === "string")) &&
              Array.isArray(clip.tags) && clip.tags.every((tag) => typeof tag === "string")) ||
            !Array.isArray(notes) || !notes.every((note) =>
              typeof note?.text === "string" && typeof note.checked === "boolean") ||
            !Array.isArray(prompts) || !prompts.every(isPrompt)) {
          throw new Error("保存データの形式が不正です");
        }
      } catch {
        // 壊れた保存ファイルは退避して空から始める（元ファイルは残す）。
        const backup = `${this.path}.corrupt-${new Date().toISOString().replaceAll(":", "-")}`;
        try {
          fs.renameSync(this.path, backup);
        } catch {
          // 退避できなくても起動は続ける。
        }
        data = {};
      }
    }
    this.clips = (data.clips ?? []).filter((clip) => !isBrokenClipboardText(clip));
    this.notes = data.notes ?? [];
    // An empty list means the user removed every prompt, so only a missing one gets the defaults.
    this.prompts = data.prompts ?? [...DEFAULT_PROMPTS];
    // Never delete copies because of a setting that cannot be read.
    this.expireDays = data.expireDays === undefined ? DEFAULT_EXPIRE_DAYS :
      EXPIRE_DAYS.includes(data.expireDays) ? data.expireDays : 0;
    // A setting that cannot be read leaves things as they were before these settings existed.
    this.onCopy = ON_COPY.includes(data.onCopy) ? data.onCopy : "none";
    this.autoHideSeconds = AUTO_HIDE_SECONDS.includes(data.autoHideSeconds) ? data.autoHideSeconds : 0;
    this.shortcuts = normalizeShortcuts(data.shortcuts);
    // UI preference, independent of the clipboard data and its recovery.
    this.historyMode = "normal";
    try {
      if (fs.readFileSync(path.join(this.directory, "history-mode"), "utf8") === "minimal") {
        this.historyMode = "minimal";
      }
    } catch {
      // Missing or unreadable preferences keep the existing normal layout.
    }
    // The shared folder that updates come from (src/update.js). Empty means no checks.
    this.updateSource = "";
    try {
      const update = JSON.parse(fs.readFileSync(path.join(this.directory, "update.json"), "utf8"));
      if (typeof update?.source === "string") this.updateSource = update.source;
    } catch {
      // Until a folder is entered, nothing is checked.
    }
    this.panelPosition = null;
    try {
      const position = JSON.parse(fs.readFileSync(path.join(this.directory, "panel-position.json"), "utf8"));
      if (validPanelPosition(position)) {
        const { x, y, displayId } = position;
        this.panelPosition = { x, y, displayId };
      }
    } catch {
      // Until the panel is moved, place it at the bottom of the current screen.
    }
  }

  #save(clips, notes = this.notes, prompts = this.prompts, expireDays = this.expireDays,
    { onCopy = this.onCopy, autoHideSeconds = this.autoHideSeconds, shortcuts = this.shortcuts } = {}) {
    const temporary = path.join(this.directory, `.${randomUUID()}.tmp`);
    try {
      fs.writeFileSync(temporary, JSON.stringify({ clips, notes, prompts, expireDays, onCopy, autoHideSeconds, shortcuts }, null, 2), "utf8");
      this.#renameWithRetry(temporary, this.path);
    } finally {
      fs.rmSync(temporary, { force: true });
    }
    this.clips = clips;
    this.notes = notes;
    this.prompts = prompts;
    this.expireDays = expireDays;
    this.onCopy = onCopy;
    this.autoHideSeconds = autoHideSeconds;
    this.shortcuts = shortcuts;
  }

  // Windows ではウイルス対策等のロックで置換が一時的に EPERM/EBUSY になることがある。
  #renameWithRetry(from, to) {
    for (let attempt = 0; ; attempt++) {
      try {
        fs.renameSync(from, to);
        return;
      } catch (error) {
        if (!["EPERM", "EEXIST", "EBUSY"].includes(error.code) || attempt >= 4) throw error;
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 25);
      }
    }
  }

  imagePath(clip) {
    return path.join(this.images, `${clip.id}.png`);
  }

  // html is the formatted version of the same copy, if there is one.
  addText(text, html) {
    if (typeof text !== "string") throw new TypeError("保存するコピーの文字列が無効です。");
    return this.#add("text", html ? { text, html } : { text }, (clip) => clip.text === text);
  }

  // fileType is what file-clip.js#fileType made of it when it was copied.
  addFile(filePath, fileType) {
    if (typeof filePath !== "string" || !filePath) throw new TypeError("保存するファイルのパスが無効です。");
    return this.#add("file", { path: filePath, fileType }, (clip) => clip.path === filePath);
  }

  addImage(pngBuffer) {
    const sha256 = createHash("sha256").update(pngBuffer).digest("hex");
    return this.#add("image", { sha256 }, (clip) => {
      if (clip.sha256 != null && clip.sha256 !== sha256) return false;
      try {
        return fs.readFileSync(this.imagePath(clip)).equals(pngBuffer);
      } catch (error) {
        if (error.code === "ENOENT") return false;
        throw error;
      }
    }, pngBuffer);
  }

  #add(kind, fields, matches, pngBuffer) {
    const existing = this.clips.find((clip) => clip.kind === kind && matches(clip));
    const clip = {
      ...(existing ?? { id: randomUUID().replaceAll("-", ""), kind, tags: [], pinned: false }),
      ...fields,
      copiedAt: this.#now(),
    };
    if (!fields.html) delete clip.html;
    // Looked up after each copy.
    delete clip.source;
    const newImage = !existing && kind === "image";
    const remaining = this.clips.filter((item) => item !== existing);
    const ranked = [...remaining].sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)));
    const kept = new Set(ranked.slice(0, HISTORY_LIMIT - 1));
    try {
      if (newImage) fs.writeFileSync(this.imagePath(clip), pngBuffer);
      this.#save([clip, ...remaining.filter((item) => kept.has(item))], this.notes);
    } catch (error) {
      if (newImage) this.#removeImage(clip);
      throw error;
    }
    for (const item of remaining) {
      if (!kept.has(item)) this.#removeImage(item);
    }
    return clip;
  }

  #removeImage(clip) {
    if (clip.kind === "image") {
      try {
        fs.rmSync(this.imagePath(clip), { force: true });
      } catch {
        // Image cleanup is best effort after the history has been saved.
      }
    }
  }

  updateClip(id, changes) {
    // id / kind / sha256 / path は画像ファイルや重複判定と結びつくため変更させない。
    const { id: _id, kind: _kind, sha256: _sha256, path: _path, fileType: _fileType, ...safe } = changes;
    // An old copy must not expire the moment it is unpinned.
    if (safe.pinned === false) safe.copiedAt = this.#now();
    this.#save(this.clips.map((clip) => clip.id === id ? { ...clip, ...safe } : clip), this.notes);
  }

  deleteClip(id) {
    const removed = this.clips.find((clip) => clip.id === id);
    if (removed) {
      this.#save(this.clips.filter((clip) => clip !== removed), this.notes);
      this.#removeImage(removed);
    }
  }

  saveExpireDays(days) {
    if (!EXPIRE_DAYS.includes(days)) throw new Error("有効期限が無効です。");
    this.#save(this.clips, this.notes, this.prompts, days);
  }

  saveOnCopy(onCopy) {
    if (!ON_COPY.includes(onCopy)) throw new Error("コピーしたときの動きが無効です。");
    this.#save(this.clips, this.notes, this.prompts, this.expireDays, { onCopy });
  }

  saveAutoHideSeconds(autoHideSeconds) {
    if (!AUTO_HIDE_SECONDS.includes(autoHideSeconds)) throw new Error("自動で隠す時間が無効です。");
    this.#save(this.clips, this.notes, this.prompts, this.expireDays, { autoHideSeconds });
  }

  // shortcuts maps an action to its key; an action left out has none.
  saveShortcuts(shortcuts) {
    const normalized = normalizeShortcuts(shortcuts);
    if (Object.keys(normalized).length !== Object.values(shortcuts ?? {}).filter(Boolean).length) {
      throw new Error("このキーは使えません。");
    }
    this.#save(this.clips, this.notes, this.prompts, this.expireDays, { shortcuts: normalized });
  }

  saveHistoryMode(historyMode) {
    if (historyMode !== "normal" && historyMode !== "minimal") throw new Error("一覧の表示形式が無効です。");
    if (historyMode === this.historyMode) return;
    const temporary = path.join(this.directory, `.${randomUUID()}.tmp`);
    try {
      fs.writeFileSync(temporary, historyMode, "utf8");
      this.#renameWithRetry(temporary, path.join(this.directory, "history-mode"));
    } finally {
      fs.rmSync(temporary, { force: true });
    }
    this.historyMode = historyMode;
  }

  savePanelPosition(position) {
    if (!validPanelPosition(position)) throw new Error("パネルの位置が無効です。");
    const { x, y, displayId } = position;
    if (x === this.panelPosition?.x && y === this.panelPosition.y && displayId === this.panelPosition.displayId) return;
    const next = { x, y, displayId };
    const temporary = path.join(this.directory, `.${randomUUID()}.tmp`);
    try {
      fs.writeFileSync(temporary, JSON.stringify(next), "utf8");
      this.#renameWithRetry(temporary, path.join(this.directory, "panel-position.json"));
    } finally {
      fs.rmSync(temporary, { force: true });
    }
    this.panelPosition = next;
  }

  saveUpdateSource(source) {
    if (typeof source !== "string" || source.length > 500) throw new Error("更新元のフォルダが無効です。");
    const next = source.trim();
    if (next === this.updateSource) return;
    const temporary = path.join(this.directory, `.${randomUUID()}.tmp`);
    try {
      fs.writeFileSync(temporary, JSON.stringify({ source: next }), "utf8");
      this.#renameWithRetry(temporary, path.join(this.directory, "update.json"));
    } finally {
      fs.rmSync(temporary, { force: true });
    }
    this.updateSource = next;
  }

  // Returns whether anything was deleted. Pinned copies never expire.
  expire() {
    const now = this.#now();
    const undated = this.clips.some(({ copiedAt }) => !Number.isFinite(copiedAt));
    // Copies saved before dates were recorded start counting from now.
    const dated = this.clips.map((clip) => Number.isFinite(clip.copiedAt) ? clip : { ...clip, copiedAt: now });
    const expired = new Set(this.expireDays === 0 ? [] :
      dated.filter((clip) => !clip.pinned && now - clip.copiedAt >= this.expireDays * DAY));
    if (!undated && !expired.size) return false;
    this.#save(dated.filter((clip) => !expired.has(clip)));
    for (const clip of expired) this.#removeImage(clip);
    return expired.size > 0;
  }

  saveNotes(notes) {
    this.#save(this.clips, notes);
  }

  savePrompts(prompts) {
    this.#save(this.clips, this.notes, prompts);
  }
}

module.exports = { Store, HISTORY_LIMIT, EXPIRE_DAYS, ON_COPY };
