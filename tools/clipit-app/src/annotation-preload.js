"use strict";

const { contextBridge, ipcRenderer } = require("electron");

// This window cannot use clipboard history, devkit, OCR or filesystem IPC.
contextBridge.exposeInMainWorld("clipitAnnotation", {
  load: () => ipcRenderer.invoke("annotation:load"),
  copy: (png, preset) => ipcRenderer.invoke("annotation:copy", { png, preset }),
  openPaint: () => ipcRenderer.invoke("annotation:paint"),
  cancel: () => ipcRenderer.invoke("annotation:cancel"),
});
