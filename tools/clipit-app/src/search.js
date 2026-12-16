"use strict";

(() => {
  // Hiragana, full-width and upper-case spellings all find the same text.
  const searchKey = (text) => text.normalize("NFKC").toLowerCase()
    .replace(/[ぁ-ゖ]/g, (char) => String.fromCharCode(char.charCodeAt(0) + 0x60));

  const isOnDay = (time, now, daysAgo) => {
    const day = new Date(now);
    day.setDate(day.getDate() - daysAgo);
    return Number.isFinite(time) && new Date(time).toDateString() === day.toDateString();
  };

  // These words also find copies by what they are, besides copies that contain the word.
  const KINDS = new Map([
    ["画像", (clip) => clip.kind === "image" || clip.fileType === "image"],
    ["ファイル", (clip) => clip.kind === "file"],
    ["リンク", (clip) => /https?:\/\//i.test(clip.text ?? "")],
    ["今日", (clip, now) => isOnDay(clip.copiedAt, now, 0)],
    ["昨日", (clip, now) => isOnDay(clip.copiedAt, now, 1)],
  ].map(([word, accepts]) => [searchKey(word), accepts]));

  const keys = new WeakMap();
  function keyOf(clip) {
    if (!keys.has(clip)) keys.set(clip, searchKey([clip.text ?? clip.path ?? "", clip.source ?? "", ...clip.tags].join(" ")));
    return keys.get(clip);
  }

  // Every word must match, in any order.
  function searchClips(clips, query, now = Date.now()) {
    const name = searchKey(query).trim();
    // ";addr" finds only copies whose tag starts that way, the exact one first.
    if (name.startsWith(";")) {
      const named = (clip, accepts) => clip.tags.some((tag) => accepts(searchKey(tag)));
      return clips.filter((clip) => named(clip, (tag) => tag.startsWith(name)))
        .sort((a, b) => named(b, (tag) => tag === name) - named(a, (tag) => tag === name));
    }
    const terms = searchKey(query).split(/\s+/).filter(Boolean);
    return clips.filter((clip) => terms.every((term) => keyOf(clip).includes(term) || KINDS.get(term)?.(clip, now)));
  }

  if (typeof module === "undefined") Object.assign(globalThis, { searchKey, searchClips });
  else module.exports = { searchKey, searchClips };
})();
