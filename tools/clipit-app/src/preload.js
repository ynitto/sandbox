"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("clipit", {
  getState: async () => {
    const payload = await ipcRenderer.invoke("state:get");
    return typeof payload === "string" ? JSON.parse(payload) : payload;
  },
  addText: (text) => ipcRenderer.invoke("clips:add-text", { text }),
  addImage: (pngBase64) => ipcRenderer.invoke("clips:add-image", { pngBase64 }),
  copyImagePair: (ids, pngBase64) => ipcRenderer.invoke("clips:copy-image-pair", { ids, pngBase64 }),
  getImage: (id) => ipcRenderer.invoke("clips:image", { id }),
  getThumbnail: (id) => ipcRenderer.invoke("clips:thumbnail", { id }),
  openTextEditor: (id) => ipcRenderer.invoke("clips:edit-text", { id }),
  annotate: (id) => ipcRenderer.invoke("clips:annotate", { id }),
  updateClip: (id, changes) => ipcRenderer.invoke("clips:update", { id, changes }),
  deleteClip: (id) => ipcRenderer.invoke("clips:delete", { id }),
  saveNotes: (notes) => ipcRenderer.invoke("notes:save", { notes }),
  copyNote: (text) => ipcRenderer.invoke("notes:copy", { text }),
  makeBugReport: (ids) => ipcRenderer.invoke("report:draft", { ids }),
  copyBugReport: (text, formatted) => ipcRenderer.invoke("report:copy", { text, formatted }),
  getHtml: (id) => ipcRenderer.invoke("clips:html", { id }),
  getImagePath: (id) => ipcRenderer.invoke("clips:image-path", { id }),
  pasteInOrder: (ids) => ipcRenderer.invoke("clips:paste-in-order", { ids }),
  openLink: (id) => ipcRenderer.invoke("clips:open-link", { id }),
  openFile: (id) => ipcRenderer.invoke("clips:open-file", { id }),
  openFolder: (id) => ipcRenderer.invoke("clips:open-file", { id, folderOnly: true }),
  copyFileName: (id) => ipcRenderer.invoke("clips:copy-file-name", { id }),
  showFile: (id) => ipcRenderer.invoke("clips:show-file", { id }),
  readFile: (id) => ipcRenderer.invoke("clips:read-file", { id }),
  saveExpireDays: (days) => ipcRenderer.invoke("clips:expire-days", { days }),
  cancelAutoHide: () => ipcRenderer.invoke("panel:cancel-auto-hide"),
  saveAutoHideSeconds: (seconds) => ipcRenderer.invoke("settings:auto-hide", { seconds }),
  saveOnCopy: (value) => ipcRenderer.invoke("settings:on-copy", { value }),
  getAutoLaunch: () => ipcRenderer.invoke("settings:get-auto-launch"),
  saveAutoLaunch: (enabled) => ipcRenderer.invoke("settings:auto-launch", { enabled }),
  saveShortcut: (action, accelerator) => ipcRenderer.invoke("settings:shortcut", { action, accelerator }),
  pauseShortcuts: (paused) => ipcRenderer.invoke("settings:pause-shortcuts", { paused }),
  savePrompts: (prompts) => ipcRenderer.invoke("prompts:save", { prompts }),
  editText: (text, options) => ipcRenderer.invoke("text:edit", { text, ...options }),
  copyClip: (id) => ipcRenderer.invoke("clips:copy", { id }),
  pasteOnce: (action, id, command) => ipcRenderer.invoke("clips:paste-once", { action, id, command }),
  paste: (id, options) => ipcRenderer.invoke("clips:paste", { id, ...options }),
  translate: (text) => ipcRenderer.invoke("text:translate", { text }),
  ocr: (id) => ipcRenderer.invoke("clips:ocr", { id }),
  evaluate: (expression) => ipcRenderer.invoke("calc:evaluate", { expression }),
  analyzeMath: (text, hasHeader) => ipcRenderer.invoke("calc:clipboard", { text, hasHeader }),
  copyChart: (pngBase64) => ipcRenderer.invoke("calc:copy-chart", { pngBase64 }),
  listTools: () => ipcRenderer.invoke("tools:list"),
  runTool: (input) => ipcRenderer.invoke("tools:run", input),
  formatTable: (table, format) => ipcRenderer.invoke("tools:format-table", { table, format }),
  formatOutput: (text, format, command) => ipcRenderer.invoke("tools:format", { text, format, command }),
  copyOutput: (text) => ipcRenderer.invoke("tools:copy", { text }),
  hide: () => ipcRenderer.invoke("panel:hide"),
  getHistoryMode: () => ipcRenderer.invoke("panel:get-history-mode"),
  saveHistoryMode: (mode) => ipcRenderer.invoke("panel:history-mode", { mode }),
  setExpanded: (value) => ipcRenderer.invoke("panel:expanded", { value }),
  setKeepOpen: (value) => ipcRenderer.invoke("panel:keep-open", { value }),
  onClipsChanged: (callback) => {
    const listener = () => callback();
    ipcRenderer.on("clips:changed", listener);
    return () => ipcRenderer.removeListener("clips:changed", listener);
  },
  onPaintRequested: (callback) => ipcRenderer.on("panel:paint", (_event, id) => callback(id)),
  onPanelShown: (callback) => ipcRenderer.on("panel:shown", (_event, reopening) => callback(reopening)),
  onAction: (callback) => ipcRenderer.on("panel:action", (_event, request) => callback(request)),
});
