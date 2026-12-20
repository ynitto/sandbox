"use strict";

const { hasSecret } = require("./mask");

const secrets = new WeakMap();
function isSecret(clip) {
  if (!secrets.has(clip)) secrets.set(clip, hasSecret(clip.text));
  return secrets.get(clip);
}

// Keep the IPC payload independent of persisted records and Electron objects.
// Image bytes are delivered only by the dedicated image/thumbnail endpoints.
function encodePanelState({
  clips, notes, prompts, expireDays, onCopy = "none", autoHideSeconds = 0, shortcuts = {}, latestCapture, notice, keepOpen, lastError,
}) {
  return JSON.stringify({
    clips: clips.map((clip) => ({
      id: clip.id,
      kind: clip.kind,
      ...(clip.kind === "text" ? { text: clip.text } : {}),
      ...(clip.kind === "file" ? { path: clip.path, fileType: clip.fileType } : {}),
      ...(clip.html ? { hasHtml: true } : {}),
      ...(clip.kind === "text" && isSecret(clip) ? { secret: true } : {}),
      ...(clip.source ? { source: clip.source } : {}),
      copiedAt: clip.copiedAt,
      tags: [...clip.tags],
      pinned: Boolean(clip.pinned),
    })),
    notes: notes.map(({ text, checked }) => ({ text, checked })),
    prompts: prompts.map(({ text, position }) => ({ text, position })),
    expireDays,
    onCopy,
    autoHideSeconds,
    shortcuts: { ...shortcuts },
    latestCapture: latestCapture && { id: latestCapture.id, version: latestCapture.version },
    notice,
    keepOpen,
    lastError,
  });
}

module.exports = { encodePanelState };
