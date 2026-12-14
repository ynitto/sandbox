"use strict";

// Keep the IPC payload independent of persisted records and Electron objects.
// Image bytes are delivered only by the dedicated image/thumbnail endpoints.
function encodePanelState({ clips, notes, prompts, expireDays, latestCapture, notice, keepOpen, lastError }) {
  return JSON.stringify({
    clips: clips.map(({ id, kind, text, html, tags, pinned }) => ({
      id,
      kind,
      ...(kind === "text" ? { text } : {}),
      ...(html ? { hasHtml: true } : {}),
      tags: [...tags],
      pinned: Boolean(pinned),
    })),
    notes: notes.map(({ text, checked }) => ({ text, checked })),
    prompts: prompts.map(({ text, position }) => ({ text, position })),
    expireDays,
    latestCapture: latestCapture && { id: latestCapture.id, version: latestCapture.version },
    notice,
    keepOpen,
    lastError,
  });
}

module.exports = { encodePanelState };
