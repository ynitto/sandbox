"use strict";

const { contextBridge, ipcRenderer } = require("electron");

// This window cannot use clipboard history, devkit, OCR or filesystem IPC.
contextBridge.exposeInMainWorld("clipitAnnotation", {
  load: () => ipcRenderer.invoke("annotation:load"),
  copy: (png) => ipcRenderer.invoke("annotation:copy", png),
  cancel: () => ipcRenderer.invoke("annotation:cancel"),
});
