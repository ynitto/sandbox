"use strict";

const { contextBridge, ipcRenderer } = require("electron");

// The editor shares the view code, but not the clipboard shelf's access to
// history, files, external applications, arbitrary tools or settings.
contextBridge.exposeInMainWorld("clipit", {
  editor: true,
  loadEditor: () => ipcRenderer.invoke("text-editor:load"),
  hide: () => ipcRenderer.invoke("text-editor:close"),
  editText: (text, options) => ipcRenderer.invoke("text:edit", { text, ...options }),
  savePrompts: (prompts) => ipcRenderer.invoke("prompts:save", { prompts }),
  addNote: (text) => ipcRenderer.invoke("text-editor:add-note", { text }),
  addText: (text) => ipcRenderer.invoke("clips:add-text", { text }),
  copyOutput: (text) => ipcRenderer.invoke("tools:copy", { text }),
  formatOutput: (text, format) => ipcRenderer.invoke("tools:format", { text, format }),
  evaluate: (expression) => ipcRenderer.invoke("calc:evaluate", { expression }),
  analyzeMath: (text, hasHeader) => ipcRenderer.invoke("calc:clipboard", { text, hasHeader }),
  copyChart: (pngBase64) => ipcRenderer.invoke("calc:copy-chart", { pngBase64 }),
});
