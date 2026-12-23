"use strict";

const fs = require("node:fs");
const path = require("node:path");
const {
  app, BrowserWindow, clipboard, ClipboardItem, dialog, globalShortcut, ipcMain, Menu, nativeImage, screen, shell, Tray,
} = require("electron");
const { Store } = require("./store");
const { analyzeClipboardMath, evaluateForDisplay } = require("./clip-math");
const { translate } = require("./translate");
const { resolveHelperCommand, createHelperClient } = require("./helper");
const { loadDevkit } = require("./devkitClient");
const { FORMATS, formatOutput } = require("./formats");
const { listTools, runTool, formatTable } = require("./tools");
const { createClipboardCapture } = require("./clipboard-capture");
const { panelBounds, annotationBounds, PANEL_SIZES } = require("./panel-layout");
const { usesTextWindow } = require("./text-editor");
const { outputSize } = require("./annotation-options");
const { sourceName } = require("./source-app");
const { encodePanelState } = require("./panel-state");
const { CLEANERS, cleanText, joinTexts, addPrompt, isPrompt, promptText } = require("./clean-text");
const { markdownToHtml } = require("./markdown-html");
const { makeBugReport, prepareBugReportCopy } = require("./bug-report");
const { existingPaths, readTextFile, isProgramPath } = require("./file-clip");
const { hasSecret } = require("./mask");
const { generateCommandValue } = require("./one-step-text");
const { MAX_IMAGE_PAIR_SIDE, MAX_IMAGE_PAIR_BASE64, pickKind } = require("./image-pair");
const { processImage } = require("./one-step-image");
const { textHtml, quoteHtml, imageFileName } = require("./paste-forms");
const { SHORTCUT_ACTIONS, isValidAccelerator, shortcutLabel } = require("./shortcuts");
const { isPortable, loginItemQuery, loginItemSettings, autoLaunchStatus } = require("./auto-launch");
const { Updater } = require("./update");

// Leave the common paste-as-plain-text key to the foreground application.
const PANEL_SHORTCUT = "Control+F7";
// Ctrl is the only modifier: the helper sends Ctrl+V while the user may still hold the key.
const CLEAN_PASTE_SHORTCUT = "Control+F8";
const EXPIRE_INTERVAL = 60 * 60 * 1000;

app.setName("ClipIt");

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  start();
}

function start() {
  const page = path.join(__dirname, "renderer", "index.html");
  let panel;
  let annotation;
  let textEditor;
  let textSource;
  const activeEditor = () => annotation ?? textEditor;
  let tray;
  let trayShortcutLabel;
  let updater;
  // The new version already announced in the panel, so a daily check does not repeat it.
  let announcedVersion = "";
  let store;
  let helper;
  let devkit;
  let devkitError;
  let timer;
  let quitting = false;
  let pasting = false;
  let foregroundPending = false;
  let visibilityVersion = 0;
  let autoHideTimer = null;

  function cancelAutoHide() {
    if (autoHideTimer !== null) clearTimeout(autoHideTimer);
    autoHideTimer = null;
  }
  let target = null;
  let panelHandle;
  let clipboardCapture;
  let capturePending;
  let clipboardError = null;
  let latestCapture = null;
  let captureVersion = 0;
  let lastError = null;
  let notice = null;
  let pendingShow = false;
  let suppressBlurUntil = 0;
  let panelReady = false;
  let expanded = false;
  let keepOpen = false;
  let panelDisplayId;
  let panelPosition;
  let movedByUser = false;
  let nextExpiry = 0;
  let cleanPasteReady = false;
  // Copies made before the first poll were not made just now, so they do not open the panel.
  let watchingCopies = false;
  // The keys registered for the panel's actions, by action.
  let actionKeys = {};
  let shortcutsPaused = false;
  // Texts still to be pasted one at a time. It stays, empty, after the last one so that a further press pastes nothing.
  let queue = null;

  function notify(capturedId = null) {
    if (capturedId) latestCapture = { id: capturedId, version: ++captureVersion };
    if (panel && !panel.isDestroyed()) panel.webContents.send("clips:changed");
  }

  function rememberPanelPosition(bounds) {
    const { x, y } = bounds;
    panelPosition = { x, y, displayId: screen.getDisplayMatching(bounds).id };
  }

  function persistPanelPosition() {
    if (!panel || panel.isDestroyed()) return;
    // Snap-to-edge and similar OS adjustments are reflected in the final bounds.
    if (movedByUser) rememberPanelPosition(panel.getBounds());
    movedByUser = false;
    if (!panelPosition) return;
    try {
      store.savePanelPosition(panelPosition);
    } catch (error) {
      console.warn("ClipIt: パネルの位置を保存できませんでした。", error.message);
    }
  }

  function resizePanel() {
    if (!panel || panel.isDestroyed()) return;
    const displayId = panelPosition?.displayId ?? panelDisplayId;
    const display = screen.getAllDisplays().find(({ id }) => id === displayId) ??
      screen.getDisplayNearestPoint(panelPosition ? { x: panelPosition.x, y: panelPosition.y } : screen.getCursorScreenPoint());
    panelDisplayId = display.id;
    movedByUser = false;
    panel.setBounds(panelBounds(display.workArea, expanded, panelPosition));
  }

  // The tray offers "更新" only when a newer installer was found and this build can run it.
  function refreshTray() {
    // before-quit destroys the tray; a check that ends after that has nothing to show.
    if (!tray || quitting) return;
    const update = updater?.status();
    const ready = update?.available && update.canInstall && !update.installing;
    tray.setToolTip([trayShortcutLabel ? `ClipIt (${trayShortcutLabel})` : "ClipIt",
      update?.available ? `新しい版 ${update.available} があります` : ""].filter(Boolean).join("\n"));
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: trayShortcutLabel ? `表示 (${trayShortcutLabel})` : "表示", click: showPanel },
      ...(ready ? [{ label: `${update.available} に更新して再起動`, click: installUpdate }] : []),
      { label: "終了", click: () => app.quit() },
    ]));
  }

  async function installUpdate() {
    try {
      await updater.install();
    } catch (error) {
      notice = `更新できませんでした。（${error.message}）`;
      notify();
      showPanel();
    }
  }

  function updateChanged(update) {
    refreshTray();
    if (update.available && update.available !== announcedVersion && !update.checking && !update.installing) {
      announcedVersion = update.available;
      notice = update.canInstall
        ? `ClipIt ${update.available} があります。トレイの「${update.available} に更新して再起動」か「設定」から更新できます。`
        : `ClipIt ${update.available} があります。（${update.reason}）`;
      notify();
    }
    if (panel && !panel.isDestroyed()) panel.webContents.send("update:changed", update);
  }

  function queueNotice() {
    return `順に貼り付け中です。次は ${queue.total - queue.texts.length + 1}/${queue.total}件目（Ctrl+F8）。別の内容をコピーすると中止します。`;
  }

  // focus false brings the panel to the front without taking the keyboard from the app in use.
  async function showPanel({ focus = true } = {}) {
    if (activeEditor()) {
      activeEditor().focus();
      return;
    }
    if (!panelReady || !panel || panel.isDestroyed()) {
      pendingShow = true;
      return;
    }
    if (pasting) return;
    if (focus) cancelAutoHide();
    const version = ++visibilityVersion;
    const reopening = !panel.isVisible();
    if (reopening) {
      expanded = store.historyMode === "minimal" ? "minimal" : "compact";
      panelDisplayId = screen.getDisplayNearestPoint(screen.getCursorScreenPoint()).id;
    }
    // Pick up a just-copied item even when the global shortcut beats the poll.
    await captureClipboard();
    if (quitting || pasting || panel.isDestroyed() || version !== visibilityVersion ||
        (!reopening && !panel.isVisible())) return;
    if (queue?.texts.length) notice ??= queueNotice();
    resizePanel();
    if (focus) panel.show();
    else {
      panel.showInactive();
      // One timer per automatic reveal. Later copies while visible do not extend it.
      if (reopening && store.autoHideSeconds) {
        cancelAutoHide();
        autoHideTimer = setTimeout(() => {
          autoHideTimer = null;
          if (!quitting && !pasting && version === visibilityVersion && !panel.isDestroyed() &&
              panel.isVisible() && !panel.isFocused() && !activeEditor()) panel.hide();
        }, store.autoHideSeconds * 1000);
      }
    }
    panel.webContents.send("panel:shown", reopening);
    notify();
  }

  // A key assigned in the settings works from any app: it opens the panel on the latest copy, or on the
  // selected one when the panel is already in use, and asks the panel to run the action.
  async function runAction(action, fromCopy = false) {
    if (pasting || quitting || activeEditor()) return;
    const version = visibilityVersion + 1;
    await showPanel();
    if (version !== visibilityVersion || !panel.isVisible()) return;
    panel.webContents.send("panel:action", { action, fromCopy });
  }

  // Called after a copy made in another app has been listed.
  function reactToCopy(clip) {
    if (!watchingCopies || pasting || quitting || !panelReady || activeEditor()) return;
    if (store.onCopy === "show") {
      if (!panel.isVisible()) void showPanel({ focus: false });
    } else if (store.onCopy === "edit") {
      const editable = clip.kind === "text" || clip.kind === "image" || clip.fileType === "image";
      if (editable) void runAction("edit", true);
      else if (!panel.isVisible()) void showPanel({ focus: false });
    }
  }

  function unregisterActionKeys() {
    for (const accelerator of Object.values(actionKeys)) globalShortcut.unregister(accelerator);
    actionKeys = {};
  }

  // Returns the actions whose key another app already uses.
  function registerActionKeys(shortcuts) {
    unregisterActionKeys();
    const failed = [];
    for (const action of SHORTCUT_ACTIONS) {
      const accelerator = shortcuts[action];
      if (!accelerator) continue;
      let registered = false;
      try {
        registered = globalShortcut.register(accelerator, () => { void runAction(action); });
      } catch {
        // An accelerator Electron does not take counts as unavailable.
      }
      if (registered) actionKeys[action] = accelerator;
      else failed.push(action);
    }
    return failed;
  }

  function togglePanel() {
    if (!panel || panel.isDestroyed() || pasting) return;
    cancelAutoHide();
    if (panel.isVisible() && (!keepOpen || panel.isFocused())) panel.hide();
    else showPanel();
  }

  function writeClipboard(text, image, html) {
    return clipboardCapture.write(text, image, html);
  }

  // A copy of a stored image under a readable name, for pasting into a folder; the stored file keeps its id.
  function imageCopyFile(clip) {
    const folder = path.join(app.getPath("temp"), "clipit-images");
    fs.mkdirSync(folder, { recursive: true });
    const name = imageFileName(clip.copiedAt);
    // Only the latest copy is on the clipboard, so earlier ones are no longer needed.
    for (const old of fs.readdirSync(folder)) {
      if (old !== name) fs.rmSync(path.join(folder, old), { force: true });
    }
    const file = path.join(folder, name);
    fs.copyFileSync(imagePath(clip.id), file);
    return file;
  }

  // What a copied file is pasted as besides the file itself: an image file also as its image,
  // a text file's text field paste as its contents. Anything unreadable leaves only the file and its path.
  function fileForms(clip) {
    if (clip.fileType === "image") {
      const image = nativeImage.createFromPath(clip.path);
      return image.isEmpty() ? {} : { image };
    }
    if (clip.fileType === "text") {
      try {
        return { text: readTextFile(clip.path) };
      } catch {
        return {};
      }
    }
    return {};
  }

  // Puts a copy on the clipboard as it was copied, in every form the application pasted into may take.
  async function putClip(clip) {
    if (clip.kind === "file") {
      if (!fs.existsSync(clip.path)) throw new Error("ファイルが見つかりません。移動か削除されています。");
      return clipboardCapture.writeFiles([clip.path], { ...fileForms(clip), id: clip.id });
    }
    if (clip.kind === "image") {
      const image = nativeImage.createFromPath(imagePath(clip.id));
      if (image.isEmpty()) throw new Error("画像ファイルを読み込めません。");
      // A folder takes the image as a PNG file named for when it was copied, anything else the image.
      return clipboardCapture.writeFiles([imageCopyFile(clip)], { image, text: null, id: clip.id });
    }
    // A list of paths pastes as the files into a folder, and as the same text anywhere else.
    const listed = existingPaths(clip.text);
    if (listed) return clipboardCapture.writeFiles(listed, { text: clip.text, id: clip.id });
    // A lone address pastes as a link, a table's text as a table and "> " lines as a quote
    // wherever formatting is read.
    return clipboardCapture.write(clip.text, null, textHtml(clip.text) ?? undefined, clip.id);
  }

  // fromPoll marks the regular check for new copies, the only one that may react to a copy;
  // the others run while ClipIt is already in use.
  function captureClipboard(fromPoll = false) {
    if (capturePending) return capturePending;
    capturePending = (async () => {
      try {
        const clip = await clipboardCapture.capture();
        const recovered = clipboardError !== null;
        clipboardError = null;
        if (clip && queue) {
          if (queue.texts.length) notice = "別の内容がコピーされたため、順に貼り付けを中止しました。";
          queue = null;
        }
        if (clip || recovered) notify(clip?.id);
        if (clip) void rememberSource(clip.id);
        if (clip && fromPoll) reactToCopy(clip);
      } catch {
        const message = "クリップボードを取り込めませんでした。開き直すか、元のアプリでコピーし直してください。";
        if (clipboardError !== message) {
          clipboardError = message;
          notify();
        }
      } finally {
        capturePending = undefined;
      }
    })();
    return capturePending;
  }

  // ponytail: a second copy within the helper's start-up time can be credited to the first.
  async function rememberSource(id) {
    if (!["win32", "darwin"].includes(process.platform) || !helper) return;
    try {
      const source = sourceName((await helper.run("clipboard-source", {}, { timeoutMs: 3000 })).app);
      if (!source || latestCapture?.id !== id) return;
      store.updateClip(id, { source });
      notify();
    } catch {
      // The copy is complete without it, and an older helper does not know the command.
    }
  }

  function expireClips() {
    // The image editor still refers to its source copy.
    if (activeEditor() || pasting || Date.now() < nextExpiry) return;
    nextExpiry = Date.now() + EXPIRE_INTERVAL;
    try {
      if (store.expire()) notify();
    } catch (error) {
      notice = `期限を過ぎたコピーを削除できませんでした。（${error.message}）`;
      notify();
    }
  }

  async function rememberTarget() {
    if (!["win32", "darwin"].includes(process.platform) || !helper || activeEditor() || panel.isFocused() || pasting || foregroundPending) return;
    foregroundPending = true;
    const version = visibilityVersion;
    try {
      // HWND は10進文字列で受け取る（数値では桁落ちしうるため）。
      const { window } = await helper.run("get-foreground", {}, { timeoutMs: 3000 });
      if (version === visibilityVersion && !pasting && typeof window === "string" &&
          /^[1-9][0-9]*$/.test(window) && window !== panelHandle) target = window;
    } catch {
      if (version === visibilityVersion) target = null;
    } finally {
      foregroundPending = false;
    }
  }

  // Without opening the panel, paste the next queued text or else a cleaned version of what Ctrl+V would paste.
  async function pasteByKey() {
    if (pasting || quitting || activeEditor()) return;
    pasting = true;
    let failure;
    let finished = false;
    try {
      // The original must be in the list before the clipboard is overwritten.
      await captureClipboard();
      if (clipboardError) throw new Error(clipboardError);
      if (queue && !queue.texts.length) {
        queue = null;
        finished = true;
        return;
      }
      if (queue) {
        await writeClipboard(queue.texts[0]);
        queue.texts.shift();
      } else {
        const text = await clipboardCapture.readText();
        const cleaned = text && cleanText(text, "auto");
        if (cleaned.trim() && cleaned !== text) {
          await writeClipboard(cleaned);
          addText(cleaned);
        }
      }
      if (!helper) throw new Error("この環境では自動で貼り付けられません。");
      let window = target;
      if (panel.isFocused()) panel.hide();
      else ({ window } = await helper.run("get-foreground", {}, { timeoutMs: 3000 }));
      if (!window) throw new Error("貼り付け先を確認できません。");
      await helper.run("paste", { window });
    } catch (error) {
      failure = error;
    } finally {
      pasting = false;
      suppressBlurUntil = Date.now() + 500;
      if (finished) notice = "順に貼り付けは終わっています。次の Ctrl+F8 からは整えて貼り付けます。";
      if (failure) {
        notice = `貼り付けできませんでした。Ctrl+V で貼り付けてください。（${failure.message}）`;
        if (queue?.texts.length) notice += queueNotice();
      }
      if (finished || failure) await showPanel();
    }
  }

  function clipById(id) {
    const clip = store.clips.find((item) => item.id === id);
    if (!clip) throw new Error("コピーが見つかりません。");
    return clip;
  }

  // A copied image file is read where it is; it is not copied into ClipIt.
  function imagePath(id) {
    const clip = clipById(id);
    if (clip.kind === "file" && clip.fileType === "image") return clip.path;
    if (clip.kind !== "image" || !/^[a-f0-9]{32}$/i.test(clip.id)) {
      throw new Error("画像のコピーが見つかりません。");
    }
    return store.imagePath(clip);
  }

  function addText(text) {
    if (typeof text !== "string" || !text) throw new Error("テキストを入力してください。");
    const clip = store.addText(text);
    notify();
    return clip;
  }

  let annotationSource;
  async function openAnnotation(id) {
    cancelAutoHide();
    // Validate the selected clip before opening or focusing the window.
    const sourcePath = imagePath(id);
    if (activeEditor()) {
      activeEditor().focus();
      return;
    }
    // A copied image file can be a JPEG or another format; the editor works on PNG.
    let png = clipById(id).kind === "file" ? null : fs.readFileSync(sourcePath);
    const image = png ? nativeImage.createFromBuffer(png) : nativeImage.createFromPath(sourcePath);
    if (image.isEmpty()) throw new Error("画像ファイルを読み込めません。");
    png ??= image.toPNG();
    const dimensions = image.getSize();
    if (dimensions.width * dimensions.height > 32_000_000) {
      throw new Error("注釈を付けられる画像は3200万画素までです。");
    }
    const display = screen.getDisplayMatching(panel.getBounds());
    const editor = new BrowserWindow({
      title: "ClipIt | 画像を編集",
      icon: path.join(__dirname, "icon.png"),
      ...annotationBounds(display.workArea),
      show: false, autoHideMenuBar: true,
      webPreferences: {
        preload: path.join(__dirname, "annotation-preload.js"), contextIsolation: true,
        nodeIntegration: false, sandbox: true,
      },
    });
    annotation = editor;
    annotationSource = { id, png, dimensions };
    editor.on("closed", () => {
      annotation = undefined;
      annotationSource = undefined;
    });
    editor.webContents.on("will-navigate", (event) => event.preventDefault());
    editor.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    try {
      await editor.loadFile(path.join(__dirname, "renderer", "annotation.html"));
    } catch (error) {
      if (!editor.isDestroyed()) editor.destroy();
      throw error;
    }
    if (!editor.isDestroyed()) {
      editor.show();
      panel.hide();
    }
  }

  async function openTextEditor(id) {
    const clip = clipById(id);
    if (!usesTextWindow(clip)) return false;
    if (activeEditor()) {
      activeEditor().focus();
      return true;
    }
    cancelAutoHide();
    ++visibilityVersion;
    const display = screen.getDisplayMatching(panel.getBounds());
    const editor = new BrowserWindow({
      title: "ClipIt | テキストを編集",
      icon: path.join(__dirname, "icon.png"),
      ...annotationBounds(display.workArea),
      show: false, autoHideMenuBar: true,
      webPreferences: {
        preload: path.join(__dirname, "text-editor-preload.js"), contextIsolation: true,
        nodeIntegration: false, sandbox: true,
      },
    });
    textEditor = editor;
    textSource = clip.text;
    let opened = false;
    editor.once("closed", () => {
      textEditor = undefined;
      textSource = undefined;
      if (!opened || quitting || panel.isDestroyed()) return;
      ++visibilityVersion;
      resizePanel();
      panel.show();
      panel.webContents.send("panel:shown", false);
      notify();
    });
    editor.webContents.on("will-navigate", (event) => event.preventDefault());
    editor.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    try {
      await editor.loadFile(page, { query: { editor: "text" } });
      if (!editor.isDestroyed()) {
        opened = true;
        editor.show();
        panel.hide();
      }
    } catch (error) {
      if (!editor.isDestroyed()) editor.destroy();
      throw error;
    }
    return true;
  }

  function closeEditorToPanel(paintId = null) {
    const editor = annotation;
    // Let the IPC reply settle before destroying its sender.
    setImmediate(() => {
      if (editor.isDestroyed()) return;
      editor.once("closed", () => {
        if (quitting || panel.isDestroyed() || annotation) return;
        ++visibilityVersion;
        if (paintId) expanded = true;
        resizePanel();
        panel.show();
        if (paintId) panel.webContents.send("panel:paint", paintId);
        else panel.webContents.send("panel:shown", false);
        notify();
      });
      editor.close();
    });
  }

  function handle(channel, action, { editor = false } = {}) {
    ipcMain.handle(channel, async (event, input) => {
      // 呼び出し元は自前のパネルのメインフレームだけに限る。
      // URL 比較は Windows のパス正規化で一致しないことがあるため使わない。
      const contents = editor && textEditor && !textEditor.isDestroyed() && event.sender === textEditor.webContents
        ? textEditor.webContents : panel.webContents;
      if (event.sender !== contents || event.senderFrame !== contents.mainFrame) {
        return { ok: false, error: "IPC の呼び出し元が無効です。" };
      }
      try {
        return await action(input);
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });
  }

  function handleTextEditor(channel, action) {
    ipcMain.handle(channel, async (event, input) => {
      if (!textEditor || textEditor.isDestroyed() || event.sender !== textEditor.webContents ||
          event.senderFrame !== textEditor.webContents.mainFrame) {
        return { ok: false, error: "IPC の呼び出し元が無効です。" };
      }
      try {
        return await action(input);
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });
  }

  function handleAnnotation(channel, action) {
    ipcMain.handle(channel, async (event, input) => {
      if (!annotation || annotation.isDestroyed() || event.sender !== annotation.webContents ||
          event.senderFrame !== annotation.webContents.mainFrame) {
        return { ok: false, error: "IPC の呼び出し元が無効です。" };
      }
      try {
        return await action(input);
      } catch (error) {
        return { ok: false, error: error.message };
      }
    });
  }

  // Returns null once pasted, or the reason it was not.
  async function pasteToTarget() {
    if (!helper || target === null) return "";
    panel.hide();
    try {
      await helper.run("paste", { window: target });
      return null;
    } catch (error) {
      return error.message;
    }
  }

  function readImageAction(id, action) {
    const image = nativeImage.createFromPath(imagePath(id));
    if (image.isEmpty()) throw new Error("画像を読み込めませんでした。");
    return processImage(image, action);
  }

  async function pasteOnce({ action, id, command }) {
    if (pasting || !panel.isVisible()) return;
    let text, image;
    if (action === "generate") text = generateCommandValue(command);
    else if (action === "forget") {
      const clip = clipById(id);
      if (clip.kind !== "text" || !hasSecret(clip.text)) throw new Error("対象のコピーがありません。");
      text = clip.text;
    } else if (action === "trim" || action === "qr") {
      ({ text, image } = readImageAction(id, action));
      if (!image && !text) return { message: "QRコードが見つかりませんでした。" };
    } else throw new Error("操作が無効です。");
    if (text?.includes("\0")) throw new Error("貼り付けられない文字が含まれています。");
    pasting = true;
    try {
      const isPrivate = action === "forget" || (action === "generate" && command === "pw");
      try {
        await clipboardCapture.write(text, image, undefined, null, { private: isPrivate });
      } catch (error) {
        if (!isPrivate) throw error;
        return { pasted: false, message: "履歴に残さない形でコピーできなかったため中止しました。" };
      }
      queue = null;
      const failure = await pasteToTarget();
      if (failure !== null) {
        const message = (action === "forget" ? "コピーのみ。履歴とクリップボードに残しました。" :
          "コピーのみ。Ctrl+V で貼り付けてください。") + (failure ? `（${failure}）` : "");
        if (!panel.isVisible()) notice = message;
        return { pasted: false, message };
      }
      if (action === "forget") {
        // The helper sends keystrokes. Give the receiving app one second to read the clipboard.
        await new Promise((resolve) => setTimeout(resolve, 1000));
        try {
          await clipboardCapture.clearIfText(text);
        } catch {
          notice = "クリップボードを消去できませんでした。";
        }
        try {
          store.deleteClip(id);
          notify();
        } catch {
          notice = "履歴から削除できませんでした。";
        }
      }
      return { pasted: true };
    } finally {
      pasting = false;
      suppressBlurUntil = Date.now() + 500;
    }
  }

  function registerHandlers() {
    const editor = { editor: true };
    handle("clips:paste-once", pasteOnce);
    handle("clips:edit-text", ({ id }) => openTextEditor(id));
    handleTextEditor("text-editor:load", () => ({ text: textSource, prompts: store.prompts, formats: FORMATS, cleaners: CLEANERS }));
    handleTextEditor("text-editor:close", () => {
      const window = textEditor;
      // Let the IPC invocation return before the renderer disappears.
      setImmediate(() => { if (!window.isDestroyed()) window.close(); });
    });
    handleTextEditor("text-editor:add-note", ({ text }) => {
      if (typeof text !== "string" || !text.trim()) throw new Error("メモが空です。");
      store.saveNotes([...store.notes, { text: text.trim(), checked: false }]);
      notify();
    });
    handle("state:get", () => {
      const state = encodePanelState({
        clips: store.clips, notes: store.notes, prompts: store.prompts, expireDays: store.expireDays,
        onCopy: store.onCopy, autoHideSeconds: store.autoHideSeconds, shortcuts: store.shortcuts, latestCapture, notice, keepOpen,
        lastError: [lastError, clipboardError].filter(Boolean).join(" ") || null,
      });
      if (panel.isVisible()) notice = null;
      return state;
    });
    handle("clips:add-text", ({ text }) => addText(text), editor);
    handle("clips:add-image", ({ pngBase64 }) => {
      const png = Buffer.from(pngBase64, "base64");
      const pngSignature = Buffer.from("89504e470d0a1a0a", "hex");
      if (!png.subarray(0, 8).equals(pngSignature) || nativeImage.createFromBuffer(png).isEmpty()) {
        throw new Error("PNG 画像を読み込めません。");
      }
      const clip = store.addImage(png);
      notify();
      return clip;
    });
    handle("clips:image", ({ id }) => {
      const file = imagePath(id);
      if (clipById(id).kind !== "file") return fs.readFileSync(file).toString("base64");
      const image = nativeImage.createFromPath(file);
      if (image.isEmpty()) throw new Error("画像ファイルを読み込めません。");
      return image.toPNG().toString("base64");
    });
    handle("clips:copy-image-pair", async ({ ids, pngBase64 }) => {
      if (!Array.isArray(ids) || ids.length !== 2 || ids[0] === ids[1] ||
          !ids.every((id) => typeof id === "string" && pickKind(clipById(id)) === "image")) {
        throw new Error("画像を2枚選んでください。");
      }
      if (typeof pngBase64 !== "string" || pngBase64.length > MAX_IMAGE_PAIR_BASE64) {
        throw new Error("合成した画像が大きすぎます。");
      }
      const png = Buffer.from(pngBase64, "base64");
      const header = Buffer.from("89504e470d0a1a0a0000000d49484452", "hex");
      if (png.length < 33 || !png.subarray(0, 16).equals(header)) throw new Error("PNG 画像を読み込めません。");
      const width = png.readUInt32BE(16), height = png.readUInt32BE(20);
      if (!width || !height || width > MAX_IMAGE_PAIR_SIDE || height > MAX_IMAGE_PAIR_SIDE) {
        throw new Error("合成した画像のサイズが無効です。");
      }
      const image = nativeImage.createFromBuffer(png);
      const size = image.getSize();
      if (image.isEmpty() || size.width !== width || size.height !== height) throw new Error("PNG 画像を読み込めません。");
      // Copy only. The monitor recognizes this write; neither source nor history is modified.
      await writeClipboard(null, image);
    });
    handle("clips:annotate", ({ id }) => openAnnotation(id));
    handle("clips:thumbnail", ({ id }) => {
      const image = nativeImage.createFromPath(imagePath(id));
      if (image.isEmpty()) throw new Error("画像ファイルを読み込めません。");
      const { width, height } = image.getSize();
      const scale = Math.min(1, 360 / width, 180 / height);
      const thumbnail = scale === 1 ? image : image.resize({
        width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)),
      });
      return thumbnail.toPNG().toString("base64");
    });
    handle("clips:update", ({ id, changes }) => {
      const clip = clipById(id);
      const update = {};
      if (typeof changes.pinned === "boolean") update.pinned = changes.pinned;
      if (Array.isArray(changes.tags) && changes.tags.every((tag) => typeof tag === "string")) {
        update.tags = [...new Set(changes.tags.map((tag) => tag.trim().replace(/^；/, ";")).filter(Boolean))];
        // A copy with a short name is meant to be kept.
        if (update.tags.some((tag) => tag.startsWith(";") && !clip.tags.includes(tag))) update.pinned = true;
      }
      store.updateClip(id, update);
      notify();
    });
    handle("clips:delete", ({ id }) => {
      store.deleteClip(id);
      notify();
    });
    handle("notes:save", ({ notes }) => {
      if (!Array.isArray(notes) || !notes.every((note) =>
        typeof note?.text === "string" && typeof note.checked === "boolean")) {
        throw new Error("メモの形式が無効です。");
      }
      store.saveNotes(notes.map(({ text, checked }) => ({ text, checked })));
      notify();
    });
    handle("clips:expire-days", ({ days }) => {
      store.saveExpireDays(days);
      // Leave time to correct a mistaken choice before anything is deleted.
      nextExpiry = Date.now() + EXPIRE_INTERVAL;
      notify();
    });
    handle("settings:on-copy", ({ value }) => {
      store.saveOnCopy(value);
      notify();
    });
    handle("settings:auto-hide", ({ seconds }) => {
      store.saveAutoHideSeconds(seconds);
      cancelAutoHide();
      notify();
    });
    handle("panel:cancel-auto-hide", () => cancelAutoHide());
    // Read each time the settings open: the Task Manager or System Settings can change it meanwhile.
    const readAutoLaunch = () => {
      const base = { platform: process.platform, isPackaged: app.isPackaged, portable: isPortable(process.env), execPath: process.execPath };
      const unread = autoLaunchStatus(base);
      if (!unread.available) return unread;
      return autoLaunchStatus({ ...base, loginItem: app.getLoginItemSettings(loginItemQuery(process.platform, process.execPath)) });
    };
    handle("settings:get-auto-launch", () => readAutoLaunch());
    handle("settings:auto-launch", ({ enabled }) => {
      if (typeof enabled !== "boolean") throw new Error("設定値が無効です。");
      const current = readAutoLaunch();
      if (!current.available) throw new Error(`PC起動時の起動は${current.reason}。`);
      app.setLoginItemSettings(loginItemSettings(process.platform, process.execPath, enabled));
      const next = readAutoLaunch();
      if (next.enabled !== enabled) {
        throw new Error(enabled ? "PC起動時に起動するよう登録できませんでした。" : "PC起動時の起動を解除できませんでした。");
      }
      return next;
    });
    // Updates from a shared folder (src/update.js). Installing runs only when the user chooses it.
    handle("update:status", () => updater.status());
    handle("update:source", ({ source }) => {
      store.saveUpdateSource(source);
      return updater.check();
    });
    handle("update:check", () => updater.check({ manual: true }));
    handle("update:install", () => updater.install());
    // Saves one action's key, or removes it when accelerator is null. A key another app holds is not saved.
    handle("settings:shortcut", ({ action, accelerator }) => {
      if (!SHORTCUT_ACTIONS.includes(action)) throw new Error("操作が無効です。");
      if (accelerator !== null && !isValidAccelerator(accelerator)) {
        throw new Error("このキーは使えません。Ctrl か Alt と一緒に押してください（F1〜F12 は単独でも使えます）。");
      }
      const shortcuts = { ...store.shortcuts, [action]: accelerator ?? undefined };
      const other = SHORTCUT_ACTIONS.find((name) => name !== action && shortcuts[name] === accelerator);
      if (accelerator && other) throw new Error(`${shortcutLabel(accelerator)} はほかの操作に割り当て済みです。`);
      for (const name of SHORTCUT_ACTIONS) if (!shortcuts[name]) delete shortcuts[name];
      try {
        if (registerActionKeys(shortcuts).includes(action)) {
          registerActionKeys(store.shortcuts);
          throw new Error(`${shortcutLabel(accelerator)} はほかのアプリが使っているため登録できません。`);
        }
        try {
          store.saveShortcuts(shortcuts);
        } catch (error) {
          registerActionKeys(store.shortcuts);
          throw error;
        }
      } finally {
        if (shortcutsPaused) unregisterActionKeys();
      }
      notify();
    });
    // While a key is being recorded, the assigned keys are let through to the settings screen.
    handle("settings:pause-shortcuts", ({ paused }) => {
      shortcutsPaused = paused === true;
      if (shortcutsPaused) unregisterActionKeys();
      else registerActionKeys(store.shortcuts);
    });
    handle("prompts:save", ({ prompts }) => {
      if (!Array.isArray(prompts) || !prompts.every(isPrompt)) throw new Error("定型文の形式が無効です。");
      store.savePrompts(prompts.map((prompt) => ({ text: promptText(prompt), position: prompt.position })));
      notify();
      return store.prompts;
    }, editor);
    handle("report:draft", ({ ids }) => {
      if (!Array.isArray(ids) || !ids.length || ids.length > 200 || !ids.every((id) => typeof id === "string")) {
        throw new Error("ログやリンクを選んでください。");
      }
      return makeBugReport([...new Set(ids)].map((id) => {
        const clip = clipById(id);
        if (clip.kind === "file") return clip.path;
        if (clip.kind !== "text") throw new Error("画像は準備した報告に別途貼り付けてください。");
        return clip.text;
      }));
    });
    handle("report:copy", ({ text: input, formatted }) => {
      const { text, html } = prepareBugReportCopy(input, formatted);
      return writeClipboard(text, undefined, html);
    });
    handle("notes:copy", async ({ text }) => {
      if (typeof text !== "string" || !text.trim()) throw new Error("メモが空です。");
      await writeClipboard(text);
      return addText(text);
    });
    const editText = (texts, { cleaner, prompt }) => {
      // Clean each text on its own: one without indentation would hide that of the others.
      // Names given to hidden values must be unique across all of them, though.
      if (cleaner === "mask") texts = [joinTexts(texts)];
      let result = joinTexts(cleaner ? texts.map((text) => cleanText(text, cleaner)) : texts);
      if (prompt) result = addPrompt(result, prompt);
      if (!result.trim() && texts.some((text) => text.trim())) throw new Error("整えると空になるため、変更していません。");
      return result;
    };
    handle("text:edit", ({ text, cleaner, prompt }) => {
      if (typeof text !== "string" || !text.trim()) throw new Error("テキストを入力してください。");
      return editText([text], { cleaner, prompt });
    }, editor);
    handle("clips:image-path", ({ id }) => {
      const clip = clipById(id);
      const file = clip.kind === "file" ? clip.path : imagePath(id);
      return /\s/.test(file) ? `"${file}"` : file;
    });
    handle("clips:paste-in-order", ({ ids }) => {
      if (!cleanPasteReady) throw new Error("Ctrl+F8 を登録できていないため、順に貼り付けられません。");
      const sources = ids.map(clipById);
      if (sources.some(({ kind }) => kind !== "text")) throw new Error("順に貼り付けられるのはテキストだけです。");
      // One copy is a table or a list: paste its cells or lines.
      const texts = sources.length > 1 ? sources.map(({ text }) => text) :
        sources[0].text.split(/[\t\r\n]+/).map((item) => item.trim()).filter(Boolean);
      if (texts.length < 2) throw new Error("順に貼り付けるには2件以上必要です。");
      queue = { texts, total: texts.length };
      return pasteByKey();
    });
    handle("clips:html", ({ id }) => clipById(id).html ?? "");
    const fileClip = (id) => {
      const clip = clipById(id);
      if (clip.kind !== "file") throw new Error("ファイルのコピーが見つかりません。");
      return clip;
    };
    handle("clips:copy-file-name", ({ id }) => {
      const name = path.basename(fileClip(id).path);
      if (!name) throw new Error("名前をコピーできるファイルかフォルダを選んでください。");
      return writeClipboard(name);
    });
    handle("clips:open-file", async ({ id, folderOnly }) => {
      const clip = fileClip(id);
      // Opening a program runs it, which a click in a clipboard list should never do.
      const cannotOpenProgram = "プログラムは開きません。「フォルダで表示」から開いてください。";
      if (clip.fileType === "program" || isProgramPath(clip.path)) throw new Error(cannotOpenProgram);
      if (folderOnly && clip.fileType !== "folder") throw new Error("フォルダのコピーを選んでください。");
      let target = clip.path;
      if (clip.fileType === "folder") {
        if (!fs.existsSync(target)) throw new Error("フォルダが見つかりません。移動か削除されています。");
        // Recheck the selected path; it may have been moved or replaced since the copy.
        target = fs.realpathSync(target);
        if (!fs.statSync(target).isDirectory()) throw new Error("コピーした場所はフォルダではなくなりました。");
        if (isProgramPath(clip.path) || isProgramPath(target)) throw new Error(cannotOpenProgram);
      } else if (!fs.existsSync(target)) throw new Error("ファイルが見つかりません。移動か削除されています。");
      const failure = await shell.openPath(target);
      if (failure) throw new Error(failure);
    });
    handle("clips:show-file", ({ id }) => {
      const clip = fileClip(id);
      if (!fs.existsSync(clip.path)) throw new Error("ファイルが見つかりません。移動か削除されています。");
      shell.showItemInFolder(clip.path);
    });
    // The contents become a text copy of their own, which offers what any copied text does.
    handle("clips:read-file", ({ id }) => {
      const clip = fileClip(id);
      if (clip.fileType !== "text") throw new Error("中身を取り込めるのはテキストファイルだけです。");
      return addText(readTextFile(clip.path));
    });
    handle("clips:open-link", ({ id }) => {
      const link = new URL(clipById(id).text.trim());
      if (!["http:", "https:"].includes(link.protocol)) throw new Error("開けるのは http と https のリンクだけです。");
      return shell.openExternal(link.href);
    });
    // A card picked in the list goes on the clipboard, so that Ctrl+V pastes it anywhere.
    // The list order stays as it is, and the copy is not recorded again.
    handle("clips:copy", async ({ id }) => {
      const clip = clipById(id);
      if (pasting) return { copied: false };
      // A copy made in another app since the last poll is listed before it is replaced.
      await captureClipboard();
      if (pasting) return { copied: false };
      // The newest copy is left alone, so that it keeps the formats its app put on it (Excel's cells and the like).
      if (!await clipboardCapture.holds(clip.id)) await putClip(clip);
      if (queue?.texts.length) {
        notice = "別の内容をコピーしたため、順に貼り付けを中止しました。";
        notify();
      }
      queue = null;
      return { copied: true };
    });
    // Joining, cleaning and prompts add their result as a new clip; the originals stay as copied.
    handle("clips:paste", async ({ id, ids = [id], cleaner, prompt, converted }) => {
      if (pasting || !panel.isVisible()) return;
      const sources = ids.map(clipById);
      const [clip] = sources;
      if (sources.length > 1 && sources.some(({ kind }) => kind !== "text")) {
        throw new Error("まとめて貼り付けられるのはテキストだけです。");
      }
      if (converted !== undefined && (typeof converted !== "string" || !converted.trim())) {
        throw new Error("変換できる内容がありません。");
      }
      const edited = Boolean(converted) || (clip.kind === "text" && Boolean(cleaner || prompt || sources.length > 1));
      let text = edited ?
        editText(converted ? [converted] : sources.map((source) => source.text), { cleaner, prompt }) : clip.text;
      if (cleaner === "mask" && text === joinTexts(sources.map((source) => source.text))) {
        throw new Error("伏せる対象は見つかりませんでした。貼り付けていません。");
      }
      let html;
      if (edited && cleaner === "rich") {
        html = markdownToHtml(text);
        // Applications without formatting get the text without Markdown marks.
        text = cleanText(text, "plain");
      }
      queue = null;
      pasting = true;
      try {
        if (!edited) await putClip(clip);
        else {
          // Marks put at every line's start ("> ", "- ", "1. ") read as a quote or a list where formatting is read.
          const formatted = cleaner === "quote" ? quoteHtml(text) :
            cleaner === "number" || prompt?.position === "lines" ? textHtml(text) : undefined;
          await writeClipboard(text, null, html ?? formatted ?? undefined);
        }
        // A list entry could not show the formatting, so the source stays selected instead.
        const result = html ? clip : edited ? addText(text) : null;
        // Without a window to paste into, stay open so that the result can be seen.
        // Masking can miss something, so the result is shown before it is pasted.
        if (result && (cleaner === "mask" || !(helper && target !== null))) return { id: result.id, text };
        if (!helper || target === null) panel.hide();
        const failure = await pasteToTarget();
        if (failure === null) return;
        notice = "クリップボードにコピーしました。Ctrl+V で貼り付けてください。" + (failure ? `（${failure}）` : "");
        return { copiedOnly: true, message: notice };
      } finally {
        pasting = false;
        // 貼り戻し直後に遅れて届く blur で、開き直したパネルが消えるのを防ぐ。
        suppressBlurUntil = Date.now() + 500;
      }
    });
    handle("text:translate", ({ text }) => translate(text));
    handle("clips:ocr", async ({ id }) => {
      if (!helper) throw new Error("ClipIt ヘルパーが見つかりません。");
      const result = await helper.run("ocr", { path: imagePath(id) });
      return result.text;
    });
    handle("calc:evaluate", ({ expression }) => evaluateForDisplay(expression), editor);
    handle("calc:clipboard", ({ text, hasHeader }) => analyzeClipboardMath(text, hasHeader), editor);
    handle("tools:list", () => ({ tools: listTools(devkit), reason: devkitError, formats: FORMATS, cleaners: CLEANERS }));
    handle("tools:run", (input) => runTool(devkit, input));
    handle("tools:format-table", ({ table, format }) => formatTable(table, format));
    handle("tools:format", ({ text, format, command }) => formatOutput(text, format, command), editor);
    handle("tools:copy", async ({ text }) => {
      if (typeof text !== "string" || !text.trim() || text.includes("\0") || text.length > 8 * 1024 * 1024) {
        throw new Error("コピーできるテキストの結果がありません。");
      }
      await writeClipboard(text);
      return addText(text);
    }, editor);
    handle("calc:copy-chart", async ({ pngBase64 }) => {
      if (typeof pngBase64 !== "string" || pngBase64.length > 4 * 1024 * 1024) {
        throw new Error("グラフ画像が大きすぎます。");
      }
      const png = Buffer.from(pngBase64, "base64");
      const image = nativeImage.createFromBuffer(png);
      const { width, height } = image.getSize();
      if (!png.subarray(0, 8).equals(Buffer.from("89504e470d0a1a0a", "hex")) ||
          image.isEmpty() || width !== 960 || height !== 440) {
        throw new Error("グラフのPNG画像を読み込めません。");
      }
      await writeClipboard(null, image);
      store.addImage(png);
      notify();
    }, editor);
    handle("panel:hide", () => panel.hide());
    handle("panel:get-history-mode", () => store.historyMode);
    handle("panel:history-mode", ({ mode }) => {
      store.saveHistoryMode(mode);
      return store.historyMode;
    });
    handle("panel:expanded", ({ value }) => {
      if (typeof value !== "boolean" && !PANEL_SIZES.includes(value)) throw new Error("表示形式が無効です。");
      expanded = value;
      if (panel.isVisible()) resizePanel();
    });
    handle("panel:keep-open", ({ value }) => {
      if (typeof value !== "boolean") throw new Error("固定状態が無効です。");
      keepOpen = value;
      return keepOpen;
    });
    handleAnnotation("annotation:load", () => ({ png: annotationSource.png.toString("base64") }));
    handleAnnotation("annotation:cancel", () => closeEditorToPanel());
    handleAnnotation("annotation:paint", () => {
      // Only the image assigned to this editor may be handed back.
      const { id } = annotationSource;
      imagePath(id);
      closeEditorToPanel(id);
    });
    handleAnnotation("annotation:copy", async ({ png: encoded, preset }) => {
      // A separate clip is saved; never overwrite the source image.
      const { dimensions } = annotationSource;
      const expected = outputSize(dimensions.width, dimensions.height, preset);
      if (!expected) throw new Error("コピーサイズが無効です。");
      if (typeof encoded !== "string" || encoded.length > 96 * 1024 * 1024) {
        throw new Error("注釈画像が大きすぎます。");
      }
      const png = Buffer.from(encoded, "base64");
      if (!png.subarray(0, 8).equals(Buffer.from("89504e470d0a1a0a", "hex"))) {
        throw new Error("注釈画像の形式が無効です。");
      }
      const image = nativeImage.createFromBuffer(png);
      const { width, height } = image.getSize();
      if (image.isEmpty() || width !== expected.width || height !== expected.height) {
        throw new Error("コピー画像のサイズが指定と一致しません。");
      }
      await writeClipboard(null, image);
      const clip = store.addImage(png);
      notice = "画像をクリップボードにコピーしました。";
      notify(clip.id);
      const editor = annotation;
      setImmediate(() => { if (!editor.isDestroyed()) editor.close(); });
    });
  }

  app.on("window-all-closed", () => {});
  app.on("second-instance", showPanel);
  app.on("activate", showPanel);
  app.on("before-quit", () => {
    quitting = true;
    cancelAutoHide();
    persistPanelPosition();
    clearInterval(timer);
    updater?.unschedule();
    globalShortcut.unregisterAll();
    if (tray && !tray.isDestroyed()) tray.destroy();
  });

  app.whenReady().then(async () => {
    store = new Store(path.join(app.getPath("userData"), "data"));
    updater = new Updater({
      version: app.getVersion(),
      loadSource: () => store.updateSource,
      platform: process.platform,
      isPackaged: app.isPackaged,
      portable: isPortable(process.env),
      quit: () => app.quit(),
      onChange: updateChanged,
    });
    panelPosition = store.panelPosition;
    clipboardCapture = createClipboardCapture(clipboard, store, { nativeImage, ClipboardItem });
    const locations = { resourcesPath: app.isPackaged ? process.resourcesPath : undefined, appDir: app.getAppPath() };
    const resolved = resolveHelperCommand(locations);
    if (resolved) helper = createHelperClient(resolved);
    try {
      devkit = loadDevkit(locations);
    } catch (error) {
      devkitError = error.message;
    }

    panel = new BrowserWindow({
      title: "ClipIt",
      icon: path.join(__dirname, "icon.png"),
      show: false,
      frame: false,
      resizable: false,
      maximizable: false,
      minimizable: false,
      fullscreenable: false,
      alwaysOnTop: true,
      skipTaskbar: true,
      webPreferences: {
        preload: path.join(__dirname, "preload.js"),
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
      },
    });
    if (process.platform === "win32") {
      const handle = panel.getNativeWindowHandle();
      panelHandle = handle.length === 8
        ? handle.readBigUInt64LE().toString()
        : String(handle.readUInt32LE());
    } else if (process.platform === "darwin") {
      // The macOS helper names the paste target by process ID, so ClipIt itself is this one.
      panelHandle = String(process.pid);
    }
    // On Windows and macOS will-move is emitted for native user drags, not setBounds.
    panel.on("will-move", (_event, bounds) => {
      rememberPanelPosition(bounds);
      movedByUser = true;
      cancelAutoHide();
    });
    panel.on("hide", () => {
      cancelAutoHide();
      persistPanelPosition();
    });
    panel.on("focus", cancelAutoHide);
    panel.on("blur", () => {
      if (!keepOpen && !pasting && Date.now() >= suppressBlurUntil) panel.hide();
    });
    panel.on("close", (event) => {
      if (quitting) return;
      event.preventDefault();
      panel.hide();
    });
    panel.webContents.on("will-navigate", (event) => event.preventDefault());
    panel.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
    registerHandlers();
    await panel.loadFile(page);
    panelReady = true;
    for (const event of ["display-metrics-changed", "display-added", "display-removed"]) {
      screen.on(event, () => {
        if (panel.isVisible()) resizePanel();
      });
    }
    if (pendingShow) {
      pendingShow = false;
      showPanel();
    }

    let shortcutLabel;
    try {
      if (globalShortcut.register(PANEL_SHORTCUT, togglePanel)) {
        shortcutLabel = PANEL_SHORTCUT.replace(/^Control/, "Ctrl");
      }
    } catch {
      // The tray remains available if shortcut registration fails.
    }

    let trayError;
    try {
      trayShortcutLabel = shortcutLabel;
      tray = new Tray(nativeImage.createFromPath(path.join(__dirname, "tray.png")));
      refreshTray();
      tray.on("click", togglePanel);
    } catch (error) {
      trayError = `トレイを初期化できませんでした（${error.message}）`;
    }

    if (!shortcutLabel) {
      lastError = "表示ショートカットを登録できませんでした。";
      if (!trayError) lastError += "トレイの「表示」から開けます。";
    }
    try {
      cleanPasteReady = globalShortcut.register(CLEAN_PASTE_SHORTCUT, pasteByKey);
    } catch {
      // Cleaning remains available from the panel.
    }
    if (!cleanPasteReady) {
      lastError = [lastError, "整えて貼り付けるキー（Ctrl+F8）を登録できませんでした。"].filter(Boolean).join(" ");
    }
    const unavailable = registerActionKeys(store.shortcuts);
    if (unavailable.length) {
      lastError = [lastError, `設定したキー（${unavailable.map((action) => shortcutLabel(store.shortcuts[action])).join("、")}）をほかのアプリが使っているため登録できませんでした。`].filter(Boolean).join(" ");
    }
    if (trayError) lastError = [lastError, trayError].filter(Boolean).join(" ");
    if (!shortcutLabel || trayError) showPanel();

    const poll = () => {
      expireClips();
      captureClipboard(true);
      void rememberTarget();
    };
    poll();
    void capturePending?.finally(() => { watchingCopies = true; });
    if (!capturePending) watchingCopies = true;
    timer = setInterval(poll, 500);
    updater.schedule();
  }).catch((error) => {
    dialog.showErrorBox("ClipIt", `ClipIt を起動できませんでした。\n${error.message}`);
    app.quit();
  });
}
