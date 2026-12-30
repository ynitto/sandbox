"use strict";

const api = window.clipit;
const inTextWindow = api.editor === true;
const byId = (id) => document.getElementById(id);
const VIEW_NAMES = {
  history: "クリップボード", paint: "ペイント", notes: "メモ",
  calc: "電卓・集計", tools: "データ生成・変換", "edit-text": "テキストを編集", settings: "設定", compare: "2件を比べる",
  "bug-report": "不具合報告の下書き",
};
const POPOVERS = ["history-status-full", "workspaces", "minimal-actions", "filters", "clean-menu", "prompt-menu", "quick-formats", "clip-more"];
const historyList = byId("clips");
const details = byId("details");
const preview = byId("preview");
const tags = byId("tags");
const tagForm = byId("tag-form");
const canvas = byId("canvas");
const paint = canvas.getContext("2d");
POPOVERS.push("calc-functions", "text-editor-more");
let clips = [];
let notes = [];
let prompts = [];
let visibleClips = [];
let selectedId = null;
// Texts to paste together, in the order they were chosen. Empty unless there are at least two.
let picked = [];
let lastEdit = JSON.parse(localStorage.getItem("last-edit") ?? "null");
let editingId = null;
let savingNotes = false;
let activeView = "history";
let historyMode = "normal";
let savingHistoryMode = false;
let backView = "history";
let tools = [];
let tool = null;
let toolClip;
let toolView = null;
let toolStale = false;
let toolVersion = 0;
let toolTimer;
let toolDone = Promise.resolve();
let toolSource = 0;
let inputFirst = false;
// Each entry is the whole table after one "add column", so undo simply drops the last one.
let tableSteps = [];
let pointer = null;
let refreshing = false;
let refreshPending = false;
let lastError;
let mathVersion = 0;
let lastMathClip;
let mathContext;
let pendingMathContext;
let mathEdited = false;
let calcRun = 0;
let lastAnswer = null;
const mathTape = [];
const running = new Set();
// A card picked with a click or the arrow keys goes on the clipboard, so that Ctrl+V pastes it in any app.
const selectionCopy = createSelectionCopy(async (id) => {
  // Only the card still selected, and not while several are picked.
  if (id !== selectedId || picked.length) return;
  try {
    if ((await request(api.copyClip(id)))?.copied) status(`コピーしました。${/Mac/.test(navigator.platform) ? "⌘V" : "Ctrl+V"} で貼り付けられます。`);
  } catch (error) {
    status(error.message);
  }
});
// Switching to another app right after the arrow keys still takes the card along.
window.addEventListener("blur", () => { void selectionCopy.flush(); });

function status(message) {
  byId("status").textContent = message;
  const button = byId("history-status-button");
  button.textContent = byId("history-status-full").textContent = message;
  button.title = message;
  button.hidden = !message;
  if (!message) closePopover("history-status-full");
}

async function request(response) {
  const result = await response;
  if (result?.ok === false) throw new Error(result.error);
  return result;
}

function perform(action) {
  return async (event) => {
    event?.preventDefault();
    // A paste or an edit puts its own result on the clipboard; a card copied later would replace it.
    selectionCopy.cancel();
    try {
      await action(event);
    } catch (error) {
      status(error.message);
    }
  };
}

function closePopover(id) {
  const popover = byId(id);
  if (popover.matches(":popover-open")) popover.hidePopover();
}

for (const id of POPOVERS) {
  byId(id).addEventListener("click", (event) => {
    // Removing a prompt leaves the menu open; every other button finishes the job.
    const button = event.target.closest("button:not(.remove-prompt)");
    if (button && !(id === "minimal-actions" && button.hasAttribute("popovertarget"))) closePopover(id);
  }, { capture: true });
}

function cancelAutoHide() {
  if (inTextWindow) return;
  // A request can be interrupted by window teardown; this is not a user-facing operation.
  void api.cancelAutoHide().catch(() => {});
}
for (const event of ["pointerdown", "keydown", "wheel", "click"]) {
  window.addEventListener(event, cancelAutoHide, { capture: true, passive: true });
}

function selectView(id, back = "history", focus = true) {
  if (id !== "history") cancelAutoHide();
  for (const popover of POPOVERS) closePopover(popover);
  if (activeView === "bug-report" && id !== "bug-report") byId("report-body").value = "";
  activeView = id;
  backView = back;
  const history = id === "history";
  if (history && (typeof lastMathClip === "symbol" || typeof mathContext?.clip.id === "symbol")) {
    ++mathVersion;
    lastMathClip = undefined;
    mathContext = pendingMathContext = undefined;
    showExpression();
    byId("expression").value = "";
    showAnswer(null);
    byId("calc-context").hidden = true;
    updateActions();
    void offerMath(selectedClip(), "選択したコピー");
  }
  const editing = id === "edit-text";
  const panel = editing ? "tools" : id;
  for (const section of document.querySelectorAll("main > section")) section.hidden = section.id !== panel;
  byId("view-title").textContent = VIEW_NAMES[id];
  byId("back").hidden = history;
  byId("workspaces-button").hidden = byId("history-mode").hidden = !history;
  byId("back").title = VIEW_NAMES[back] + "に戻る（Esc）";
  byId("tools").classList.toggle("text-editor", editing);
  byId("tool-picker").hidden = byId("tool-list").hidden = editing;
  byId("text-editor-actions").hidden = !editing;
  document.body.dataset.view = id;
  placePanelControls();
  if (panel === "tools") scheduleTool(0);
  if (id === "settings") {
    void loadAutoLaunch();
    void loadUpdate();
  }
  byId("main").scrollTop = 0;
  updatePanelSize();
  if (focus) {
    const target = { history: "search", notes: "note-input", tools: "tool-search", "edit-text": "stdin", settings: "expire-days", compare: "compare-body", "bug-report": "report-body" }[id] ?? "back";
    byId(target).focus({ preventScroll: true });
  }
}

function updatePanelSize() {
  if (inTextWindow) return;
  // The calculator needs less room than the table statistics and the other tools.
  const size = activeView === "history" ? (details.hidden ? (historyMode === "minimal" ? "minimal" : "compact") : "expanded") :
    activeView === "settings" ? "compact" : activeView === "calc" && byId("table-stats").hidden ? "medium" : "expanded";
  void perform(() => request(api.setExpanded(size)))();
}

// Move the same buttons, not copies, so the available actions and handlers stay in sync.
const minimalActions = byId("minimal-actions");
const actionAnchors = [
  ...byId("quick-actions").querySelectorAll(":scope > button:not(#paste-clip, #edit-clip, #clip-more-button, #minimal-actions-button)"),
  ...byId("clip-more").querySelectorAll(":scope > button"),
].map((button) => {
  const anchor = document.createComment("action position");
  button.before(anchor);
  return { anchor, button };
});

// Keep one set of controls and their event handlers across both layouts.
const minimalPanelControls = byId("minimal-panel-controls");
const panelControlAnchors = ["panel-drag", "workspaces-button", "workspaces", "history-mode", "keep-open", "hide"].map((id) => {
  const control = byId(id);
  const anchor = document.createComment("panel control position");
  control.before(anchor);
  return { control, anchor };
});

function placePanelControls() {
  const minimal = activeView === "history" && historyMode === "minimal";
  if (minimal === !minimalPanelControls.hidden) return;
  const focused = document.activeElement;
  minimalPanelControls.hidden = !minimal;
  for (const { control, anchor } of panelControlAnchors) {
    if (minimal) minimalPanelControls.append(control);
    else anchor.after(control);
    if (control === focused) control.focus({ preventScroll: true });
  }
}

function showHistoryMode(mode) {
  historyMode = mode;
  const minimal = mode === "minimal";
  document.body.dataset.historyMode = mode;
  byId("history-mode").ariaPressed = String(minimal);
  byId("history-mode").textContent = minimal ? "通常" : "最小";
  byId("history-mode").setAttribute("aria-label", minimal ? "通常表示に戻す" : "最小表示");
  byId("history-mode").title = minimal ? "クリップボード一覧を通常の大きさに戻す" : "クリップボード一覧だけを小さく表示";
  for (const id of ["history-status-full", "workspaces", "minimal-actions", "clip-more", "quick-formats", "clean-menu", "prompt-menu"]) closePopover(id);
  placePanelControls();
  for (const { anchor, button } of actionAnchors) {
    if (minimal) minimalActions.append(button);
    else anchor.after(button);
  }
  updateActions();
  if (activeView === "history") updatePanelSize();
}

byId("history-mode").onclick = perform(async () => {
  if (savingHistoryMode) return;
  savingHistoryMode = true;
  try {
    const mode = await request(api.saveHistoryMode(historyMode === "minimal" ? "normal" : "minimal"));
    showHistoryMode(mode);
  } finally {
    savingHistoryMode = false;
  }
});

function goBack() {
  if (inTextWindow && activeView === "edit-text") return perform(() => request(api.hide()))();
  selectView(backView);
}
byId("back").onclick = goBack;
for (const button of byId("workspaces").querySelectorAll("button[data-view]")) {
  button.onclick = () => button.dataset.view === "tools" ? openTools() : selectView(button.dataset.view);
}

// Closing the panel right after the arrow keys still copies the card they reached.
const hidePanel = (event) => {
  const copied = selectionCopy.flush();
  return perform(async () => {
    await copied;
    await request(api.hide());
  })(event);
};
byId("hide").onclick = hidePanel;
byId("expire-days").onchange = perform(async () => {
  const days = Number(byId("expire-days").value);
  await request(api.saveExpireDays(days));
  status(days ? `コピーから${days}日で自動削除します。` : "コピーを自動削除しません。");
});
byId("on-copy").onchange = perform(async () => {
  const value = byId("on-copy").value;
  await request(api.saveOnCopy(value));
  status({
    none: "コピーしてもパネルは開きません。",
    show: "コピーするとパネルを前面に表示します。",
    edit: "コピーすると編集画面まで開きます。",
  }[value]);
});

byId("auto-hide").onchange = perform(async () => {
  const seconds = Number(byId("auto-hide").value);
  await request(api.saveAutoHideSeconds(seconds));
  status(seconds ? `自動で開いた一覧は、操作しなければ${seconds}秒で隠れます。` : "自動で開いた一覧を時間では隠しません。");
});

function showAutoLaunch({ available, enabled, reason }) {
  byId("auto-launch").checked = enabled;
  byId("auto-launch").disabled = !available;
  byId("auto-launch-note").textContent = reason;
  byId("auto-launch-note").hidden = !reason;
}
async function loadAutoLaunch() {
  try {
    showAutoLaunch(await request(api.getAutoLaunch()));
  } catch (error) {
    showAutoLaunch({ available: false, enabled: false, reason: "状態を読み取れません" });
    status(error.message);
  }
}
byId("auto-launch").onchange = perform(async () => {
  const checkbox = byId("auto-launch");
  const enabled = checkbox.checked;
  checkbox.disabled = true;
  try {
    showAutoLaunch(await request(api.saveAutoLaunch(enabled)));
    status(enabled ? "PC起動時に ClipIt を起動します。" : "PC起動時に ClipIt を起動しません。");
  } catch (error) {
    // The box goes back to the registered state; perform shows the reason.
    await loadAutoLaunch();
    throw error;
  }
});

// Updates from a shared folder. The check runs in the main process; installing waits for the button.
function updateNote(update) {
  if (update.installing) return "インストーラーを準備しています…";
  if (update.checking) return "確認しています…";
  if (update.error) return update.error;
  if (!update.source) return `ClipIt ${update.version}`;
  if (update.available) {
    return `ClipIt ${update.version} → ${update.available}` + (update.canInstall ? "（ClipIt は一度終了して再起動します）" : `（${update.reason}）`);
  }
  if (!update.lastCheckAt) return `ClipIt ${update.version}`;
  const at = new Date(update.lastCheckAt).toLocaleString("ja-JP", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
  return `ClipIt ${update.version} は最新です（${at} に確認）`;
}
function showUpdate(update) {
  const field = byId("update-source");
  if (document.activeElement !== field) field.value = update.source;
  byId("update-check").disabled = update.checking || update.installing;
  const install = byId("update-install");
  install.hidden = !(update.available && update.canInstall);
  install.disabled = update.installing;
  install.textContent = `${update.available} に更新して再起動`;
  byId("update-note").textContent = updateNote(update);
  if (update.available || update.error) byId("update-settings").open = true;
}
async function loadUpdate() {
  try {
    showUpdate(await request(api.getUpdate()));
  } catch (error) {
    byId("update-note").textContent = error.message;
  }
}
if (!inTextWindow) api.onUpdateChanged((update) => {
  if (activeView === "settings") showUpdate(update);
});
byId("update-source").onchange = perform(async () => {
  const update = await request(api.saveUpdateSource(byId("update-source").value));
  showUpdate(update);
  status(update.source ? "更新元を保存しました。" : "更新の確認をやめました。");
});
byId("update-check").onclick = perform(async () => {
  const update = await request(api.checkUpdate());
  showUpdate(update);
  status(update.available ? `新しい版 ${update.available} があります。` : "最新です。");
});
byId("update-install").onclick = perform(async () => {
  byId("update-install").disabled = true;
  try {
    const version = await request(api.installUpdate());
    status(`${version} に更新します。ClipIt は一度終了して再起動します。`);
  } catch (error) {
    byId("update-install").disabled = false;
    throw error;
  }
});

const MAC = /Mac/.test(navigator.platform);
const shortcutFields = [...document.querySelectorAll("#shortcut-keys .shortcut")];
let shortcuts = {};
function showShortcuts() {
  for (const field of shortcutFields) field.value = shortcutLabel(shortcuts[field.dataset.action], MAC);
  for (const button of document.querySelectorAll("#shortcut-keys .clear-shortcut")) {
    button.hidden = !shortcuts[button.dataset.action];
  }
  // Folded away until a key is assigned.
  if (Object.keys(shortcuts).length) byId("shortcut-settings").open = true;
}
for (const field of shortcutFields) {
  // The assigned keys would otherwise run their actions instead of reaching this field.
  field.onfocus = () => { void perform(() => request(api.pauseShortcuts(true)))(); };
  field.onblur = () => { void perform(() => request(api.pauseShortcuts(false)))(); };
  field.onkeydown = (event) => {
    if (event.key === "Tab" || event.isComposing) return;
    if (event.key === "Escape") {
      // Stops waiting for a key and stays on the settings, instead of leaving them.
      event.preventDefault();
      event.stopPropagation();
      field.blur();
      return;
    }
    event.preventDefault();
    if (["Control", "Alt", "Shift", "Meta"].includes(event.key)) return;
    const clearing = ["Backspace", "Delete"].includes(event.key) &&
      !event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey;
    const accelerator = clearing ? null : keyToAccelerator(event);
    if (!clearing && !accelerator) {
      status("Ctrl か Alt と一緒に押してください（F1〜F12 は単独でも使えます）。");
      return;
    }
    void saveShortcut(field.dataset.action, accelerator);
  };
}
for (const button of document.querySelectorAll("#shortcut-keys .clear-shortcut")) {
  button.onclick = () => void saveShortcut(button.dataset.action, null);
}
function saveShortcut(action, accelerator) {
  return perform(async () => {
    await request(api.saveShortcut(action, accelerator));
    shortcuts = { ...shortcuts, [action]: accelerator ?? undefined };
    if (!accelerator) delete shortcuts[action];
    showShortcuts();
    status(accelerator ? `${shortcutLabel(accelerator, MAC)} を登録しました。` : "キーを解除しました。");
  })();
}

// A key assigned in the settings, or a copy when the settings say to open its edit screen.
async function runPanelAction({ action, fromCopy }) {
  await refreshed();
  // A copy never takes over a screen in use, such as text being edited.
  if (fromCopy && activeView !== "history") return;
  if (action === "generate") return openTools();
  if (activeView !== "history") selectView("history");
  const clip = selectedClip();
  if (action === "edit") {
    if (clip?.kind === "text" || clip?.kind === "image" || clip?.fileType === "image") return editClip(clip);
    if (!fromCopy) status("編集できるのはテキストと画像のコピーです。");
    return;
  }
  if (action === "convert") {
    const button = byId("formats-button");
    if (clip?.kind !== "text" || button.hidden || button.disabled) return status("変換できるのはテキストのコピーです。");
    button.click();
  }
}

const keepOpen = byId("keep-open");
function showKeepOpen(value) {
  keepOpen.setAttribute("aria-pressed", value === true);
  keepOpen.title = value === true ? "表示の固定を解除" : "表示を固定";
}
keepOpen.onclick = perform(async () => {
  const value = await request(api.setKeepOpen(keepOpen.getAttribute("aria-pressed") !== "true"));
  showKeepOpen(value);
});
function showDetails(show) {
  details.hidden = !show;
  byId("toggle-details").setAttribute("aria-expanded", show);
  byId("toggle-details").textContent = show ? "詳細を閉じる" : "詳細を表示";
  if (show) selectClip(selectedId);
  else closeTags();
  updatePanelSize();
}

byId("toggle-details").onclick = () => showDetails(details.hidden);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !event.isComposing && event.keyCode !== 229 &&
      !document.querySelector(":popover-open")) {
    event.preventDefault();
    if (activeView !== "history") void goBack();
    else if (picked.length) {
      picked = [];
      selectClip(selectedId);
    } else void hidePanel();
  }
});

async function imageSource(id) {
  const png = await request(api.getImage(id));
  return "data:image/png;base64," + png;
}

const thumbnails = new IntersectionObserver((entries) => {
  for (const { target, isIntersecting } of entries) {
    if (!isIntersecting) continue;
    thumbnails.unobserve(target);
    request(api.getThumbnail(target.dataset.clipId)).then((png) => {
      target.src = "data:image/png;base64," + png;
    }).catch(() => {
      if (target.isConnected) target.replaceWith("画像を読み込めません。");
    });
  }
}, { root: historyList });

function selectedClip() {
  return visibleClips.find((clip) => clip.id === selectedId);
}

function pickedImages() {
  return picked.length === 2 && pickKind(clips.find((clip) => clip.id === picked[0])) === "image";
}

function pickedTexts() {
  return picked.map((id) => clips.find((clip) => clip.id === id).text);
}

function isLink(text) {
  return /^https?:\/\/\S+$/i.test(text.trim()) && URL.canParse(text.trim());
}

function isCompactJson(text) {
  // ponytail: one-line JSON only; compare with the formatted text if other layouts need the button.
  const body = text.trim();
  if (!/^[[{]/.test(body) || body.includes("\n") || body.length > 1024 * 1024) return false;
  try {
    JSON.parse(body);
    return true;
  } catch {
    return false;
  }
}

const FILE_LABELS = { folder: "フォルダ", image: "画像ファイル", text: "テキストファイル", program: "プログラム", other: "ファイル" };

function fileName(path) {
  return path.replace(/[\\/]+$/, "").split(/[\\/]/).at(-1) || path;
}

const STEP_DONE = { link: "追跡用のパラメーターを外しました。", links: "リンクを抜き出しました。", errors: "エラー行を抜き出しました。" };
let lastStep = { text: null, step: null };

// Looking through a long log on every redraw would slow the list, so the last answer is kept.
function extractedStep(text) {
  if (lastStep.text !== text) lastStep = { text, step: extractOneStep(text) };
  return lastStep.step;
}

function updateActions() {
  const clip = selectedClip();
  const several = picked.length > 0;
  const pair = pickedImages();
  byId("quick-actions").hidden = !clip && !several;
  const isText = clip?.kind === "text" && !several;
  const isFile = clip?.kind === "file" && !several;
  // A copied image file offers what a copied image does.
  const isImage = (clip?.kind === "image" || (isFile && clip.fileType === "image")) && !several;
  const primary = byId("paste-clip");
  primary.textContent = pair ? "並べてコピー" : several ? `${picked.length}件を貼り付け` : "貼り付け";
  primary.title = pair ? "1枚目を左（前）、2枚目を右（後）に並べてコピー（Enter）" :
    "選択中のコピーを貼り付け（Enter）。Ctrl/⌘+クリックで複数選択";
  primary.disabled = pair && running.has("image-pair");
  byId("edit-clip").hidden = several || (isFile && !isImage);
  byId("clip-more-button").hidden = several;
  for (const id of ["clean-button", "prompt-button"]) byId(id).hidden = !isText && (!several || pair);
  for (const id of ["translate", "quick-note", "formats-button"]) byId(id).hidden = !isText;
  byId("forget").hidden = !isText || !clip.secret;
  for (const id of ["forget", "qr", "trim"]) byId(id).disabled = running.has(id);
  for (const id of ["qr", "trim", "ocr", "open-paint"]) byId(id).hidden = !isImage;
  byId("paste-path").hidden = !isImage && !isFile;
  byId("open-file").hidden = !isFile || clip.fileType === "program";
  byId("read-file").hidden = !isFile || clip.fileType !== "text";
  byId("show-file").hidden = byId("copy-file-name").hidden = !isFile;
  byId("quick-note").disabled = byId("editor-note").disabled = savingNotes;
  byId("formats-button").disabled = !byId("output-format").options.length;
  byId("paste-in-order").hidden = !several || pair;
  byId("compare-clips").hidden = picked.length !== 2 || pair;
  byId("report-selected").hidden = !several || pair;
  byId("report-clip").hidden = !isText;
  byId("paste-items").hidden = !isText || !/\S[ ]*[\t\r\n]+[ ]*\S/.test(clip.text);
  const link = isText && cleanLink(clip.text);
  const compactJson = isText && isCompactJson(clip.text);
  // A JSON object also reads as a one-row table, whose statistics are of no use.
  const data = !link && mathContext?.clip.id === clip?.id && !(compactJson && clip.text.trim().startsWith("{")) ?
    mathContext?.data : null;
  const quickCalc = byId("quick-calc");
  quickCalc.hidden = !isText || !data;
  quickCalc.textContent = data?.kind === "table" ? "表を集計" : "計算を見る";
  byId("manual-clip-calc").hidden = !isText || Boolean(data);
  const quickMath = byId("quick-math-copy");
  const value = data?.kind === "expression" ? data.value : data?.columns?.length === 1 ? data.columns[0].sum : null;
  quickMath.hidden = !isText || value == null;
  quickMath.textContent = (data?.kind === "table" ? "合計" : "答え") + "をコピー";
  quickMath.title = value == null ? "" : String(value);
  // At most one of calculation, path, link, JSON and Markdown is offered.
  const pathInput = isText && !data && !link ? clip.text : isFile ? clip.path : null;
  const path = pathInput === null ? null : convertPaths(pathInput);
  byId("copy-slash-path").hidden = several || !convertWindowsSlashPaths(pathInput);
  // Lines picked out of a log or a page come only where none of the actions above fits, so a table
  // with a status column keeps its statistics and a JSON or formatted copy keeps its own button.
  const step = link ? { kind: "link", text: link, label: "きれいなリンクを貼る" } :
    isText && !data && !path && !compactJson && !clip.hasHtml ? extractedStep(clip.text) : null;
  const quick = byId("quick-text");
  quick.hidden = !step;
  quick.textContent = step ? step.label : "";
  quick.onclick = step ? perform(() => editOrPaste({ converted: step.text }, STEP_DONE[step.kind])) : null;
  byId("convert-path").hidden = !path;
  byId("convert-path").textContent = path ? path.target + "のパスにする" : "";
  byId("open-link").hidden = !isText || Boolean(step) || Boolean(data) || !isLink(clip.text);
  byId("open-link").title = byId("open-link").hidden ? "" : clip.text.trim();
  byId("format-json").hidden = !isText || Boolean(step) || Boolean(data) || !compactJson;
  byId("to-markdown").hidden = !isText || Boolean(step) || !clip.hasHtml || Boolean(data) || Boolean(path) || !byId("open-link").hidden || !byId("format-json").hidden;
  byId("edit-tags").disabled = byId("pin").disabled = byId("delete-clip").disabled = !clip;
  byId("pin").textContent = clip?.pinned ? "ピン解除" : "ピン留め";
  byId("translate").disabled = clip?.kind !== "text" || running.has("translate");
  byId("ocr").disabled = !isImage || running.has("ocr");
  byId("open-paint").disabled = !isImage;
  byId("minimal-actions-button").hidden = historyMode !== "minimal" ||
    !actionAnchors.some(({ button, anchor }) => !button.hidden && !(several && anchor.parentElement === byId("clip-more")));
  for (const { button, anchor } of actionAnchors) {
    button.toggleAttribute("data-minimal-unavailable", historyMode === "minimal" &&
      several && anchor.parentElement === byId("clip-more"));
  }
}

function closeTags() {
  editingId = null;
  tagForm.hidden = true;
}

function selectClip(id, scroll = false, explicit = false) {
  const changed = id !== selectedId;
  if (changed) {
    for (const popover of ["clean-menu", "prompt-menu", "quick-formats", "clip-more"]) closePopover(popover);
  }
  selectedId = id;
  if (editingId && editingId !== id) closeTags();
  for (const row of historyList.children) {
    const order = picked.indexOf(row.dataset.id) + 1;
    const selected = picked.length ? order > 0 : row.dataset.id === id;
    const heading = row.firstElementChild;
    if (order) heading.dataset.pick = pickedImages() ? (order === 1 ? "1 前" : "2 後") : order;
    else delete heading.dataset.pick;
    row.setAttribute("aria-selected", selected);
    if (row.dataset.id === id && scroll) row.scrollIntoView({ block: "nearest", inline: "nearest" });
  }
  if (id) historyList.setAttribute("aria-activedescendant", "clip-" + id);
  else historyList.removeAttribute("aria-activedescendant");

  const clip = selectedClip();
  const previewKey = (clip?.kind === "image" || clip?.fileType === "image") && !picked.length ? clip.id : null;
  if (!details.hidden && (previewKey !== preview.dataset.image || !previewKey)) {
    preview.textContent = picked.length ? (pickedImages() ? "1 前（左）・2 後（右）" : pickedTexts().join("\n\n")) : clip?.kind === "text" ? clip.text :
      clip?.kind === "file" && !previewKey ? clip.path : "";
    preview.dataset.image = previewKey ?? "";
    details.classList.toggle("image-details", Boolean(previewKey));
    if (previewKey) {
      const image = new Image();
      image.alt = "コピーした画像";
      preview.append(image);
      imageSource(id).then((source) => { image.src = source; }).catch(() => {
        if (image.isConnected) preview.textContent = "画像ファイルを読み込めません。";
      });
    }
  }
  updateActions();
  if (clip && (changed || explicit)) void offerMath(clip, "選択したコピー", explicit);
}

// Ctrl/⌘+click starts from the selected card of the same kind.
function togglePick(clip, scroll = false) {
  const kind = pickKind(clip);
  if (!kind) return status("複数選べるのはテキストか画像です。");
  const current = selectedClip();
  if (picked.length && pickKind(clips.find(({ id }) => id === picked[0])) !== kind) {
    return status("テキストと画像は別々に選んでください。");
  }
  const ids = picked.length ? picked : pickKind(current) === kind ? [current.id] : [];
  if (kind === "image" && ids.length === 2 && !ids.includes(clip.id)) {
    return status("並べる画像は2枚までです。入れ替えるには1枚を選択解除してください。");
  }
  selectionCopy.cancel();
  const next = ids.includes(clip.id) && ids.length > 1 ? ids.filter((id) => id !== clip.id) : [...new Set([...ids, clip.id])];
  picked = next.length > 1 ? next : [];
  selectClip(next.includes(clip.id) ? clip.id : next.at(-1), scroll);
  if (kind === "image" && picked.length) status("1枚目が左（前）、2枚目が右（後）です。");
}

function renderHistory(preferredId = selectedId) {
  picked = picked.filter((id) => clips.some((clip) => clip.id === id));
  if (picked.length < 2) picked = [];
  const tag = tags.value;
  const labels = [...new Set(clips.flatMap((clip) => clip.tags))].sort((a, b) => a.localeCompare(b, "ja"));
  tags.replaceChildren(new Option("すべてのタグ", ""), ...labels.map((label) => new Option(label, label)));
  tags.value = labels.includes(tag) ? tag : "";
  const isFiltered = tags.value !== "" || byId("order").value !== "newest";
  byId("filters-button").classList.toggle("filter-active", isFiltered);
  byId("filters-button").textContent = isFiltered ? "絞り込み中" : "絞り込み";
  const ordered = byId("order").value === "oldest" ? [...clips].reverse() : [...clips];
  visibleClips = searchClips(ordered, byId("search").value).filter((clip) =>
    !tags.value || clip.tags.includes(tags.value),
  ).sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)));

  // Both images must remain visible so the before/after badges match what will be copied.
  if (pickedImages() && !picked.every((id) => visibleClips.some((clip) => clip.id === id))) picked = [];

  thumbnails.disconnect();
  historyList.replaceChildren();
  const empty = byId("empty-history");
  empty.textContent = clips.length ? "条件に一致するコピーがありません。「絞り込み」の「最新へ」で条件を解除できます。" :
    "他のアプリでコピーしたテキストや画像、ファイルがここに並びます。";
  empty.hidden = Boolean(visibleClips.length);
  for (const clip of visibleClips) {
    const row = document.createElement("div");
    row.className = "clip";
    row.id = "clip-" + clip.id;
    row.dataset.id = clip.id;
    row.dataset.kind = clip.fileType === "image" ? "image" : clip.kind;
    row.setAttribute("role", "option");
    const heading = document.createElement("span");
    heading.className = "clip-heading";
    heading.textContent = (clip.source ?? (clip.kind === "image" ? "画像" : clip.kind === "file" ?
      FILE_LABELS[clip.fileType] ?? "ファイル" : "テキスト")) + (clip.pinned ? " • ピン留め" : "");
    if (clip.secret) {
      const mark = document.createElement("span");
      mark.className = "clip-secret";
      mark.textContent = "機密かも";
      mark.title = "キーやパスワードらしい文字があります。「整える」の「機密を伏せる」で置き換えられます。";
      heading.append(" • ", mark);
    }
    const body = document.createElement("span");
    body.className = "clip-body";
    if (clip.kind === "image" || clip.fileType === "image") {
      const thumbnail = new Image();
      thumbnail.alt = clip.kind === "file" ? fileName(clip.path) : "コピーした画像";
      thumbnail.dataset.clipId = clip.id;
      body.append(thumbnail);
      thumbnails.observe(thumbnail);
    } else if (clip.kind === "file") {
      body.textContent = fileName(clip.path);
    } else {
      body.textContent = clip.text.length > 220 ? clip.text.slice(0, 220) + "…" : clip.text;
    }
    const labels = document.createElement("span");
    labels.className = "clip-tags";
    labels.textContent = clip.tags.map((tag) => tag.startsWith(";") ? tag : "#" + tag).join(" ");
    row.append(heading, body, labels);
    row.onclick = (event) => {
      if (event.ctrlKey || event.metaKey) togglePick(clip);
      else {
        picked = [];
        selectClip(clip.id, false, true);
        void selectionCopy.now(clip.id);
      }
      historyList.focus({ preventScroll: true });
    };
    const folder = clip.kind === "file" && clip.fileType === "folder";
    row.title = folder ? clip.path + "\nダブルクリックでフォルダを開く" :
      clip.kind === "file" ? clip.path : "ダブルクリックで編集";
    row.ondblclick = perform((event) => {
      if (event.ctrlKey || event.metaKey) return;
      if (folder) return request(api.openFolder(clip.id));
      return editClip(clip);
    });
    historyList.append(row);
  }
  const id = visibleClips.find((clip) => clip.id === preferredId)?.id ?? visibleClips[0]?.id ?? null;
  selectClip(id, Boolean(id && activeView === "history"));
}

tags.onchange = byId("order").onchange = () => renderHistory();
// A short name always selects its best match, so that Enter pastes it.
byId("search").oninput = () => renderHistory(/^\s*[;；]/.test(byId("search").value) ? null : selectedId);
historyList.onkeydown = byId("search").onkeydown = performHistoryKey;
historyList.addEventListener("wheel", (event) => {
  if (event.ctrlKey || event.shiftKey || Math.abs(event.deltaX) >= Math.abs(event.deltaY) ||
      historyList.scrollWidth <= historyList.clientWidth) return;
  if ((event.deltaY < 0 && historyList.scrollLeft <= 0) ||
      (event.deltaY > 0 && historyList.scrollLeft + historyList.clientWidth >= historyList.scrollWidth - 1)) return;
  event.preventDefault();
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? historyList.clientWidth : 1;
  historyList.scrollLeft += event.deltaY * unit;
}, { passive: false });

function performHistoryKey(event) {
  if (event.isComposing || event.keyCode === 229 || event.altKey) return;
  const hasText = !pickedImages() && (picked.length > 0 || selectedClip()?.kind === "text");
  if (event.ctrlKey || event.metaKey) {
    if (event.key === "Enter" && !event.shiftKey && hasText) void perform(repeatEdit)(event);
    return;
  }
  if (event.shiftKey) {
    if (event.key === "Enter" && hasText) void perform(() => editOrPaste({ cleaner: "auto" }))(event);
    const step = { ArrowUp: -1, ArrowDown: 1 }[event.key];
    const next = visibleClips[visibleClips.findIndex((clip) => clip.id === selectedId) + step];
    if (step) event.preventDefault();
    if (step && next) togglePick(next, true);
    return;
  }
  if (event.key === "Enter" && event.currentTarget === byId("search")) {
    const command = parseGenerateCommand(event.currentTarget.value);
    if (command) {
      void perform(() => pasteOnce("generate", command))(event);
      return;
    }
  }
  if (event.key === "F2" && selectedId && !picked.length) {
    void perform(() => editClip(selectedClip()))(event);
    return;
  }
  if (event.key === "Enter" && (selectedId || picked.length)) {
    void perform(pasteSelected)(event);
    return;
  }
  const steps = { ArrowUp: -1, ArrowDown: 1 };
  if (event.currentTarget !== byId("search")) Object.assign(steps, { ArrowLeft: -1, ArrowRight: 1 });
  const step = steps[event.key];
  if (!step || !visibleClips.length) return;
  event.preventDefault();
  picked = [];
  const current = visibleClips.findIndex((clip) => clip.id === selectedId);
  const index = Math.max(0, Math.min(visibleClips.length - 1, current + step));
  selectClip(visibleClips[index].id, true, true);
  selectionCopy.later(selectedId);
}

byId("edit-tags").onclick = () => {
  const clip = selectedClip();
  if (!clip) return;
  if (details.hidden) showDetails(true);
  editingId = clip.id;
  byId("tag-input").value = clip.tags.join(", ");
  tagForm.hidden = false;
  byId("tag-input").focus();
};
byId("cancel-tags").onclick = closeTags;
tagForm.onsubmit = perform(async () => {
  const id = editingId;
  await request(api.updateClip(id, { tags: byId("tag-input").value.split(",") }));
  if (editingId === id) closeTags();
});
byId("pin").onclick = perform(() => {
  const clip = selectedClip();
  if (!clip) return;
  return request(api.updateClip(clip.id, { pinned: !clip.pinned }));
});
byId("delete-clip").onclick = perform(() => request(api.deleteClip(selectedId)));
byId("paste-clip").onclick = perform(pasteSelected);
byId("convert-path").onclick = perform(() => {
  const clip = selectedClip();
  const { target, text } = convertPaths(clip.kind === "file" ? clip.path : clip.text);
  return editOrPaste({ converted: text }, target + "のパスにしました。");
});
byId("copy-slash-path").onclick = perform(async () => {
  const clip = selectedClip();
  if (!clip || picked.length) return;
  const text = convertWindowsSlashPaths(clip.kind === "file" ? clip.path : clip.kind === "text" ? clip.text : null);
  if (text === null) return;
  await copyResult(text);
  closePopover("clip-more");
  closePopover("minimal-actions");
  status("Windowsパス（/）をコピーしました。");
});
byId("paste-path").onclick = perform(async () =>
  editOrPaste({ converted: await request(api.getImagePath(selectedId)) }, "パスにしました。"));
byId("open-file").onclick = perform(() => request(api.openFile(selectedId)));
byId("copy-file-name").onclick = perform(async () => {
  const clip = selectedClip();
  if (!clip || clip.kind !== "file" || picked.length) return;
  await request(api.copyFileName(clip.id));
  closePopover("clip-more");
  status("名前をコピーしました。");
});
byId("show-file").onclick = perform(() => request(api.showFile(selectedId)));
byId("read-file").onclick = perform(async () => {
  const clip = await request(api.readFile(selectedId));
  await refresh(clip.id);
  status("ファイルの中身を一覧に追加しました。");
});
byId("paste-in-order").onclick = perform(async () => {
  const ids = picked;
  picked = [];
  selectClip(selectedId);
  await request(api.pasteInOrder(ids));
});
byId("compare-clips").onclick = perform(compareClips);
const reportBody = byId("report-body");
const copyReport = byId("copy-report");
const copyReportFormatted = byId("copy-report-formatted");
byId("report-selected").onclick = byId("report-clip").onclick = perform(async () => {
  const ids = picked.length ? picked.slice() : [selectedClip()?.id];
  const draft = await request(api.makeBugReport(ids));
  if (activeView !== "history") return;
  reportBody.value = draft;
  selectView("bug-report");
  const placeholder = "（ここに記入）";
  const start = draft.indexOf(placeholder);
  reportBody.setSelectionRange(start, start + placeholder.length);
  reportBody.scrollTop = 0;
  status("");
});
function copyReportBody(formatted) {
  return perform(async () => {
    if (copyReport.disabled) return;
    copyReport.disabled = copyReportFormatted.disabled = true;
    try {
      await request(api.copyBugReport(reportBody.value, formatted));
      status("報告本文をコピーしました。貼り付け先で Ctrl+V を押してください。");
      if (activeView === "bug-report" && keepOpen.getAttribute("aria-pressed") !== "true") {
        await request(api.hide());
      }
    } finally {
      copyReport.disabled = copyReportFormatted.disabled = false;
    }
  });
}
copyReport.onclick = copyReportBody(false);
copyReportFormatted.onclick = copyReportBody(true);
byId("paste-items").onclick = perform(() => request(api.pasteInOrder([selectedId])));
byId("open-link").onclick = perform(() => request(api.openLink(selectedId)));
byId("to-markdown").onclick = perform(async () => {
  const html = await request(api.getHtml(selectedId));
  // A document made by DOMParser runs no scripts and loads nothing.
  await editOrPaste({ converted: htmlToMarkdown(new DOMParser().parseFromString(html, "text/html").body) }, "Markdownにしました。");
});
byId("format-json").onclick = perform(() => editOrPaste({ cleaner: "json" }));
byId("edit-clip").onclick = perform(() => editClip(selectedClip()));

const CONTEXT_LINES = 3;
const MAX_COMPARED_ROWS = 2000;

function comparedRow(left, right, changed) {
  const row = document.createElement("tr");
  for (const [parts, mark, className] of [[left, "del", "removed"], [right, "ins", "added"]]) {
    const cell = row.insertCell();
    if (!parts) continue;
    if (changed) cell.className = className;
    cell.append(...parts.map((part) => {
      if (!part.changed) return part.text;
      const element = document.createElement(mark);
      element.textContent = part.text;
      return element;
    }));
  }
  return row;
}

function sameRows(lines) {
  return lines.map((line) => comparedRow([{ text: line }], [{ text: line }], false));
}

function foldedRow(lines) {
  const row = document.createElement("tr");
  const cell = row.insertCell();
  cell.colSpan = 2;
  const button = document.createElement("button");
  button.textContent = `同じ ${lines.length} 行を表示`;
  button.onclick = () => {
    row.replaceWith(...sameRows(lines));
    byId("compare-body").focus({ preventScroll: true });
  };
  cell.append(button);
  return row;
}

function compareClips() {
  // The list is in the order of copying, newest first.
  const [newer, older] = clips.filter((clip) => picked.includes(clip.id));
  const sections = compareTexts(older.text, newer.text);
  const changes = sections.filter((section) => !section.same).length;
  const rows = sections.flatMap((section, index) => {
    if (!section.same) return section.rows.map(({ left, right }) => comparedRow(left, right, true));
    const { lines } = section;
    const before = index === 0 ? 0 : CONTEXT_LINES;
    const after = index === sections.length - 1 ? 0 : CONTEXT_LINES;
    // Folding one or two lines would not save any room.
    if (!changes || lines.length - before - after < 3) return sameRows(lines);
    const end = lines.length - after;
    return [...sameRows(lines.slice(0, before)), foldedRow(lines.slice(before, end)), ...sameRows(lines.slice(end))];
  });
  byId("compare-rows").replaceChildren(...rows.slice(0, MAX_COMPARED_ROWS));
  byId("compare-summary").textContent = (changes ? `違い ${changes}か所` : "違いはありません") +
    (rows.length > MAX_COMPARED_ROWS ? `（先頭の ${MAX_COMPARED_ROWS} 行だけ表示）` : "");
  byId("compare-body").scrollTop = 0;
  status("");
  selectView("compare");
}

async function pasteSelected() {
  if (pickedImages()) {
    if (running.has("image-pair")) return;
    const ids = picked.slice();
    running.add("image-pair");
    updateActions();
    try {
      const images = await Promise.all(ids.map(async (id) => {
        const image = new Image();
        image.src = await imageSource(id);
        try { await image.decode(); }
        catch { throw new Error("画像を読み込めませんでした。"); }
        return image;
      }));
      // Do not copy a stale pair if the selection changed while the images were loading.
      if (!ids.every((id, index) => picked[index] === id)) return;
      const output = document.createElement("canvas");
      drawImagePair(output, images);
      await request(api.copyImagePair(ids, output.toDataURL("image/png").split(",")[1]));
      status(`画像を並べてコピーしました。${/Mac/.test(navigator.platform) ? "⌘V" : "Ctrl+V"} で貼り付けられます。`);
    } finally {
      running.delete("image-pair");
      updateActions();
    }
    return;
  }
  if (picked.length) return editOrPaste({});
  const result = await request(api.paste(selectedId));
  if (result?.copiedOnly) status(result.message);
}

function repeatEdit() {
  if (!lastEdit) return status("先に「整える」か「指示を付ける」を使ってください。");
  return editOrPaste(lastEdit);
}

// Show in the menus what Ctrl+Enter repeats.
function markRepeat() {
  for (const hint of document.querySelectorAll("kbd.repeat")) hint.remove();
  const button = lastEdit?.cleaner ? byId("clean-menu").querySelector(`[data-cleaner="${lastEdit.cleaner}"]`) :
    byId("prompt-list").children[prompts.findIndex(({ text, position }) =>
      text === lastEdit?.prompt.text && position === lastEdit.prompt.position)]?.firstElementChild;
  if (!button) return;
  const hint = document.createElement("kbd");
  hint.className = "repeat";
  hint.textContent = "Ctrl+Enter";
  button.append(hint);
}

function rememberEdit(options) {
  // JSON formatting fits only the copy it was offered for, and joining alone changes no text.
  if (!options.prompt && (!options.cleaner || options.cleaner === "json")) return;
  lastEdit = options;
  localStorage.setItem("last-edit", JSON.stringify(options));
  markRepeat();
}

function maskedMessage(text) {
  const count = text.match(/\[(?:キー|メール|カード|電話)\d+\]/g)?.length ?? 0;
  return `${count}か所を伏せました。残りがないか確認してください。`;
}

// In the editor the text changes in place. In the list the result is pasted and becomes a new clip.
async function editOrPaste(options, message) {
  const done = message ? message : options.prompt ? "指示を付けました。" : options.cleaner === "rich" ? "書式を付けました。" : options.cleaner ? "整えました。" : "まとめました。";
  if (activeView === "edit-text") {
    const input = byId("stdin");
    const text = await request(api.editText(input.value, options));
    rememberEdit(options);
    input.focus();
    if (text === input.value) return status(options.cleaner === "mask" ? "伏せる対象は見つかりませんでした。" : "整えるところはありませんでした。");
    if (options.cleaner === "mask") message = maskedMessage(text);
    // Unlike assigning value, this keeps the change in the undo history.
    input.select();
    document.execCommand("insertText", false, text);
    input.setSelectionRange(0, 0);
    input.scrollTop = 0;
    if (toolStale) startTool();
    await toolDone;
    return status((message ?? done) + "Ctrl+Z で元に戻せます。");
  }
  const result = await request(api.paste(selectedId, picked.length ? { ...options, ids: picked } : options));
  rememberEdit(options);
  picked = [];
  selectClip(selectedId);
  if (!result) return;
  if (result.copiedOnly) return status(result.message);
  byId("search").value = "";
  tags.value = "";
  await refresh(result.id);
  if (details.hidden) showDetails(true);
  if (options.cleaner === "mask") {
    historyList.focus({ preventScroll: true });
    return status(maskedMessage(result.text) + "Enter で貼り付けます。");
  }
  status(done + "コピー済みです。Ctrl+V で貼り付けてください。");
}

// Every copied result also appears at the front of the list.
async function copyResult(text) {
  const clip = await request(api.copyOutput(text));
  // A value copied in the calculator must not replace what the calculator shows.
  if (activeView === "calc") lastMathClip = clip.id;
  if (!inTextWindow) await refresh(clip.id);
}

function renderPrompts() {
  byId("prompt-list").replaceChildren(...prompts.map((prompt) => {
    const row = document.createElement("div");
    row.className = "prompt-row";
    const use = document.createElement("button");
    use.type = "button";
    use.title = prompt.text;
    const position = document.createElement("span");
    position.className = "prompt-position";
    position.textContent = { before: "前", after: "後", lines: "行", "line-ends": "末" }[prompt.position];
    use.append(position, prompt.text);
    use.onclick = perform(() => editOrPaste({ prompt }));
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "remove-prompt";
    remove.textContent = "×";
    remove.title = "定型文から削除";
    remove.setAttribute("aria-label", `「${prompt.text}」を定型文から削除`);
    remove.onclick = perform(() => savePrompts(prompts.filter((item) => item !== prompt)));
    row.append(use, remove);
    return row;
  }));
  markRepeat();
}

async function savePrompts(next) {
  const saved = await request(api.savePrompts(next));
  if (inTextWindow) {
    prompts = saved;
    renderPrompts();
  }
}

// A new prompt is used at once and stays in the list for next time.
byId("prompt-form").onsubmit = perform(async (event) => {
  const input = byId("prompt-input");
  const position = event.submitter?.value ?? "before";
  // A line start such as "> " or an end such as " \\" keeps its space.
  const prompt = { text: ["lines", "line-ends"].includes(position) ? input.value : input.value.trim(), position };
  if (!prompt.text.trim()) return input.focus();
  if (!prompts.some(({ text, position }) => text === prompt.text && position === prompt.position)) {
    await savePrompts([...prompts, prompt]);
  }
  input.value = "";
  closePopover("prompt-menu");
  await editOrPaste({ prompt });
});

async function editClip(clip) {
  if (clip?.kind === "image" || clip?.fileType === "image") return request(api.annotate(clip.id));
  if (clip?.kind !== "text") return;
  if (await request(api.openTextEditor(clip.id))) return;
  showTextDraft(clip.text);
}

function showTextDraft(text) {
  byId("stdin").value = text;
  byId("output-format").value = "raw";
  toolClip = undefined;
  selectView("edit-text");
}
async function openClipMath(clip, source, back = "history") {
  if (clip?.kind !== "text" || !clip.text.trim()) return;
  selectView("calc", back);
  const version = mathVersion + 1;
  const data = await offerMath(clip, source, true);
  if (data || version !== mathVersion || activeView !== "calc") return;
  showExpression();
  const field = byId("expression");
  field.value = clip.text.trim().replace(/\s+/g, " ");
  showAnswer(null);
  field.focus();
  field.select();
  await calculate(false);
}

byId("quick-calc").onclick = byId("manual-clip-calc").onclick = perform(() =>
  openClipMath(selectedClip(), "選択したコピー"));
byId("editor-calc").onclick = perform(() => openClipMath(
  { id: Symbol("draft"), kind: "text", text: byId("stdin").value }, "編集中のテキスト", "edit-text"));
byId("quick-math-copy").onclick = perform(async () => {
  if (!mathContext || mathContext.clip.id !== selectedId) return;
  const { data } = mathContext;
  const value = data.kind === "expression" ? data.value : data.columns.length === 1 ? data.columns[0].sum : undefined;
  if (value != null) await copyMathValue(value, true);
});
async function addToNotes(text, message) {
  const value = text?.trim();
  if (!value || savingNotes) return;
  if (inTextWindow) await request(api.addNote(value));
  else await saveNotes([...notes, { text: value, checked: false }]);
  status(message);
}

byId("quick-note").onclick = perform(() =>
  addToNotes(selectedClip()?.text, "選択したテキストをメモに追加しました。"));
byId("editor-note").onclick = perform(() =>
  addToNotes(byId("stdin").value, "編集中のテキストをメモに追加しました。"));

byId("quick-tools").onclick = () => openTools(true);

async function saveText(text, message, reveal = false) {
  const clip = await request(api.addText(text));
  if (reveal) {
    byId("search").value = "";
    tags.value = "";
    selectView("history");
  }
  if (!inTextWindow) await refresh(clip.id);
  status(message);
}

async function pasteOnce(action, command) {
  if (running.has(action)) return;
  running.add(action);
  updateActions();
  try {
    const result = await request(api.pasteOnce(action, selectedId, command));
    if (result?.message) status(result.message);
  } finally {
    running.delete(action);
    updateActions();
  }
}

for (const action of ["forget", "qr", "trim"]) {
  byId(action).onclick = perform(() => pasteOnce(action));
}

for (const [id, label] of [["translate", "翻訳"], ["ocr", "文字読み取り"]]) {
  byId(id).onclick = perform(async () => {
    const clip = selectedClip();
    running.add(id);
    updateActions();
    status(label + "を実行しています…");
    try {
      const text = await request(id === "translate" ? api.translate(clip.text) : api.ocr(clip.id));
      await saveText(text, label + "の結果をクリップボードに追加しました。", true);
      historyList.focus();
    } finally {
      running.delete(id);
      updateActions();
    }
  });
}

function clearPaint() {
  paint.fillStyle = "#fff";
  paint.fillRect(0, 0, canvas.width, canvas.height);
}

function point(event) {
  const bounds = canvas.getBoundingClientRect();
  const scale = Math.min(bounds.width / canvas.width, bounds.height / canvas.height);
  return {
    x: (event.clientX - bounds.left - (bounds.width - canvas.width * scale) / 2) / scale,
    y: (event.clientY - bounds.top - (bounds.height - canvas.height * scale) / 2) / scale,
  };
}

function stroke(from, to) {
  paint.strokeStyle = paint.fillStyle = byId("color").value;
  paint.lineWidth = Number(byId("width").value);
  paint.lineCap = "round";
  paint.beginPath();
  if (from.x === to.x && from.y === to.y) {
    paint.arc(to.x, to.y, paint.lineWidth / 2, 0, Math.PI * 2);
    paint.fill();
  } else {
    paint.moveTo(from.x, from.y);
    paint.lineTo(to.x, to.y);
    paint.stroke();
  }
}

canvas.onpointerdown = (event) => {
  if (pointer || event.button !== 0) return;
  const start = point(event);
  if (start.x < 0 || start.y < 0 || start.x >= canvas.width || start.y >= canvas.height) return;
  canvas.setPointerCapture(event.pointerId);
  pointer = { id: event.pointerId, point: start };
  stroke(start, start);
};
canvas.onpointermove = (event) => {
  if (pointer?.id !== event.pointerId) return;
  const next = point(event);
  stroke(pointer.point, next);
  pointer.point = next;
};
canvas.onpointerup = canvas.onpointercancel = canvas.onlostpointercapture = (event) => {
  if (pointer?.id === event.pointerId) pointer = null;
};
byId("clear-paint").onclick = clearPaint;
byId("save-paint").onclick = perform(async () => {
  const png = canvas.toDataURL("image/png").split(",")[1];
  const clip = await request(api.addImage(png));
  await refresh(clip.id);
  status("画像をクリップボードに追加しました。");
});
async function openImageInPaint(id) {
  const source = await imageSource(id);
  const image = new Image();
  image.src = source;
  await image.decode();
  canvas.width = image.naturalWidth;
  canvas.height = image.naturalHeight;
  clearPaint();
  paint.drawImage(image, 0, 0);
  selectView("paint");
}

byId("open-paint").onclick = perform(() => openImageInPaint(selectedId));
if (!inTextWindow) api.onPaintRequested((id) => { void perform(() => openImageInPaint(id))(); });
clearPaint();

function renderNotes() {
  const list = byId("note-list");
  list.replaceChildren();
  for (const [index, note] of notes.entries()) {
    const row = document.createElement("div");
    row.className = "row note-row";
    const label = document.createElement("label");
    const check = document.createElement("input");
    check.type = "checkbox";
    check.checked = note.checked;
    check.disabled = savingNotes;
    check.onchange = perform(() => saveNotes(notes.map((item, position) =>
      position === index ? { ...item, checked: check.checked } : item,
    )));
    const text = document.createElement("span");
    text.className = "note-text";
    text.textContent = note.text;
    label.append(check, text);
    const copy = document.createElement("button");
    copy.textContent = "コピー";
    copy.onclick = perform(async () => {
      const clip = await request(api.copyNote(note.text));
      await refresh(clip.id);
      status("クリップボードにコピーしました。");
    });
    const remove = document.createElement("button");
    remove.textContent = "削除";
    remove.disabled = savingNotes;
    remove.onclick = perform(() => saveNotes(notes.filter((_, position) => position !== index)));
    row.append(label, copy, remove);
    list.append(row);
  }
}

async function saveNotes(next) {
  if (savingNotes) return;
  savingNotes = true;
  byId("note-form").querySelector("button").disabled = true;
  updateActions();
  renderNotes();
  try {
    await request(api.saveNotes(next));
    notes = next;
  } finally {
    savingNotes = false;
    byId("note-form").querySelector("button").disabled = false;
    updateActions();
    renderNotes();
  }
}

byId("note-form").onsubmit = perform(async () => {
  const input = byId("note-input");
  const text = input.value.trim();
  if (!text || savingNotes) return;
  const value = input.value;
  await saveNotes([...notes, { text, checked: false }]);
  if (input.value === value) input.value = "";
});

const METRICS = [
  ["count", "件数"], ["sum", "合計"], ["mean", "平均"], ["median", "中央値"],
  ["min", "最小"], ["max", "最大"], ["range", "範囲"], ["q1", "第1四分位"], ["q3", "第3四分位"],
  ["sampleStd", "標本標準偏差"], ["populationStd", "母標準偏差"],
  ["sampleVariance", "標本分散"], ["populationVariance", "母分散"],
];
const metricValue = (value) => typeof value === "object" ? value?.value : value;

async function copyMathValue(value, collapse = false) {
  await copyResult(String(value));
  status("計算・集計結果をコピーしました。");
  if (collapse && keepOpen.getAttribute("aria-pressed") !== "true") await request(api.hide());
}

function showExpression() {
  byId("calc-form").hidden = false;
  byId("calc-body").hidden = false;
  byId("table-stats").hidden = true;
  byId("manual-math").hidden = true;
  updatePanelSize();
}

function renderTableStats() {
  const data = mathContext?.data;
  const col = data?.columns?.find(({ id }) => id === byId("stat-column").value);
  if (!col) return;
  byId("stat-row-count").textContent = data.rows + "行中 " + col.count + "件の数値を集計" +
    (col.ignored ? "（空欄・非数値 " + col.ignored + "件を除外）" : "");
  const metrics = METRICS.map(([key, name]) => {
    const value = metricValue(col[key]);
    const approximate = col[key]?.approximate === true;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "stat-cell";
    button.setAttribute("aria-label", value == null ? name + "：算出不可" : name + "をコピー");
    button.title = value == null ? "2件以上必要です" : name + "をコピー：" + value;
    button.disabled = value == null;
    const label = document.createElement("span");
    const number = document.createElement("strong");
    label.textContent = name;
    number.textContent = value == null ? "—" : (approximate ? "≈ " : "") + value;
    button.append(label, number);
    if (value != null) button.onclick = perform(() => copyMathValue(value));
    return button;
  });
  byId("stat-values").replaceChildren(...metrics);
  byId("chart-kind").options[0].textContent = "自動（" + clipitStatsChart.labels[col.chart.defaultKind] + "）";
  if (byId("stat-chart").open) renderStatsChart();
}

function renderStatsChart() {
  const col = mathContext?.data.columns?.find(({ id }) => id === byId("stat-column").value);
  if (!col) return;
  const selected = byId("chart-kind").value;
  clipitStatsChart.drawChart(byId("stat-plot"), col, selected === "auto" ? col.chart.defaultKind : selected);
}

function applyMath(context) {
  const newClip = mathContext?.clip.id !== context.clip.id;
  // Keep a typed expression reachable from the list before replacing it.
  if (mathEdited && lastAnswer != null) remember(byId("expression").value.trim(), lastAnswer);
  mathContext = context;
  pendingMathContext = null;
  mathEdited = false;
  byId("calc-context").hidden = false;
  byId("calc-source").textContent = context.source;
  byId("use-new-math").hidden = true;
  const { data } = context;
  if (data.kind === "expression") {
    showExpression();
    byId("expression").value = data.expression;
    ++calcRun;
    showAnswer(data.value);
  } else {
    byId("calc-form").hidden = byId("calc-body").hidden = true;
    byId("manual-math").hidden = byId("table-stats").hidden = false;
    updatePanelSize();
    const picker = byId("stat-column");
    const previous = newClip ? null : picker.value;
    picker.replaceChildren(...data.columns.map(({ id, label }) => new Option(label, id)));
    if (data.columns.some(({ id }) => id === previous)) picker.value = previous;
    byId("stat-header-option").hidden = data.forceHeader;
    byId("stat-header").checked = data.hasHeader;
    if (newClip) byId("chart-kind").value = "auto";
    renderTableStats();
  }
  updateActions();
}

async function offerMath(clip, source, explicit = false, hasHeader) {
  if (clip?.kind !== "text" || (!explicit && (lastMathClip === clip.id ||
      (activeView === "calc" && backView !== "history")))) return;
  lastMathClip = clip.id;
  const version = ++mathVersion;
  try {
    const data = await request(api.analyzeMath(clip.text, hasHeader));
    if (version !== mathVersion || !data) return;
    const context = { clip, source, data };
    // Only opening the calculator on a clip may replace an expression the user typed.
    // Otherwise keep it, still offer the clip's quick actions, and let the user switch.
    if (mathEdited && !(explicit && activeView === "calc")) {
      mathContext = pendingMathContext = context;
      byId("calc-context").hidden = byId("use-new-math").hidden = false;
      updateActions();
    } else applyMath(context);
    return data;
  } catch (error) {
    if (explicit && version === mathVersion) status(error.message);
  }
}

byId("use-new-math").onclick = () => { if (pendingMathContext) applyMath(pendingMathContext); };
byId("manual-math").onclick = () => {
  showExpression();
  byId("calc-source").textContent = "手入力";
  byId("expression").focus();
  byId("expression").select();
};
byId("stat-column").onchange = renderTableStats;
byId("chart-kind").onchange = renderStatsChart;
byId("stat-chart").ontoggle = () => {
  if (byId("stat-chart").open) renderStatsChart();
};
byId("copy-chart").onclick = perform(async () => {
  const plot = byId("stat-plot");
  renderStatsChart();
  const encoded = plot.toDataURL("image/png").split(",")[1];
  if (!encoded) throw new Error("グラフを画像にできませんでした。");
  await request(api.copyChart(encoded));
  status("グラフ画像をコピーしました。");
});
byId("stat-header").onchange = perform(async () => {
  if (!mathContext) return;
  const { clip, source, data } = mathContext;
  if (!await offerMath(clip, source, true, byId("stat-header").checked)) byId("stat-header").checked = data.hasHeader;
});
async function copyTableStats(markdown = false) {
  if (mathContext?.data.kind !== "table") return;
  const { columns } = mathContext.data;
  const field = (value) => {
    const text = String(value ?? "");
    return /[\t\r\n"]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
  };
  let table;
  if (markdown) {
    const shown = (stat) => {
      const value = metricValue(stat);
      return value == null ? "—" : (stat?.approximate === true ? "≈ " : "") + value;
    };
    table = [
      ["統計量", ...columns.map((col) => col.label)],
      ...METRICS.map(([key, label]) => [label, ...columns.map((col) => shown(col[key]))]),
    ];
  } else {
    table = [
      ["列", ...METRICS.map(([, label]) => label)],
      ...columns.map((col) => [col.label, ...METRICS.map(([key]) => metricValue(col[key]))]),
    ];
  }
  const tsv = table.map((row) => row.map(field).join("\t")).join("\r\n");
  await copyMathValue(markdown ? await request(api.formatOutput(tsv, "markdown-table")) : tsv);
}
byId("copy-stats").onclick = perform(() => copyTableStats());
byId("copy-stats-markdown").onclick = perform(() => copyTableStats(true));

function showAnswer(value, message = "") {
  const answer = byId("answer");
  lastAnswer = value;
  answer.classList.toggle("pending", value == null && Boolean(message));
  answer.classList.toggle("empty", value == null && !message);
  answer.textContent = value == null ? message || "0" : "= " + value;
}

function remember(expression, answer) {
  if (!expression) return;
  const index = mathTape.findIndex((entry) => entry.expression === expression);
  if (index >= 0) mathTape.splice(index, 1);
  mathTape.unshift({ expression, answer });
  mathTape.length = Math.min(mathTape.length, 30);
  byId("calc-tape").replaceChildren(...mathTape.map((entry) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "tape-entry";
    button.title = "式を入力欄に戻す";
    const text = document.createElement("span");
    const value = document.createElement("strong");
    text.textContent = entry.expression;
    value.textContent = "= " + entry.answer;
    button.append(text, value);
    button.onclick = perform(() => {
      const field = byId("expression");
      field.value = entry.expression;
      mathEdited = true;
      field.focus();
      return calculate(false);
    });
    return button;
  }));
  byId("calc-tape").hidden = false;
}

// The answer follows the input; Enter copies it, Shift+Enter copies the equation.
async function calculate(action) {
  const expression = byId("expression").value.trim();
  const run = ++calcRun;
  let answer;
  try {
    if (!expression) throw new Error(action ? "式を入力してください。" : "");
    answer = String(await request(api.evaluate(expression)));
  } catch (error) {
    // A half-typed expression is not an error until the user asks for the answer.
    if (run === calcRun) showAnswer(null, action ? error.message : "");
    return;
  }
  if (run !== calcRun) return;
  showAnswer(answer);
  if (!action) return;
  remember(expression, answer);
  // The calculator's own results must not come back as a new expression.
  const text = action === "equation" ? expression + " = " + answer : answer;
  const clip = await request(inTextWindow ? api.copyOutput(text) : api.copyNote(text));
  lastMathClip = clip.id;
  await refresh(clip.id);
  status((action === "equation" ? "式と答え" : "答え") + "をコピーしました。");
  if (!inTextWindow && keepOpen.getAttribute("aria-pressed") !== "true") await request(api.hide());
}
// The same catalog supplies the examples and the evaluator.
for (const example of calcExamples) {
  const button = document.createElement("button");
  button.type = "button";
  const code = document.createElement("code");
  code.textContent = example.before + example.argument + example.after;
  button.append(example.label + " ", code);
  button.title = example.constant ? "式に挿入" : "選択部分（選択がなければ式全体）に適用。空欄なら例を入力";
  button.onclick = perform(() => {
    const field = byId("expression");
    const result = applyCalcExample(example, field.value, field.selectionStart, field.selectionEnd);
    if (result.expression.length > 500) return status("式は500文字以内にしてください。");
    field.value = result.expression;
    field.focus();
    field.setSelectionRange(result.start, result.end);
    field.dispatchEvent(new Event("input", { bubbles: true }));
  });
  byId("calc-function-list").append(button);
}

byId("expression").oninput = perform(() => {
  mathEdited = true;
  return calculate(false);
});
byId("expression").onkeydown = (event) => {
  if (event.key !== "Enter" || !event.shiftKey || event.isComposing) return;
  void perform(() => calculate("equation"))(event);
};
byId("calc-form").onsubmit = perform(() => calculate("copy"));
byId("copy-equation").onclick = perform(() => calculate("equation"));

const SHOWN_ROWS = 200;
const builtTable = () => tableSteps.at(-1) ?? null;
const usage = JSON.parse(localStorage.getItem("tool-usage") ?? "{}");

function foundTools() {
  const terms = searchKey(byId("tool-search").value).split(/\s+/).filter(Boolean);
  const rank = (item) => {
    const label = searchKey(item.label);
    return [
      terms.length && item.kind === "command" ? 1 : 0,
      terms.length && label.startsWith(terms[0]) ? 0 : terms.every((term) => label.includes(term)) ? 1 : 2,
      !terms.length && inputFirst && item.kind === "generate" ? 1 : 0,
      -(usage[item.id] ?? 0),
    ];
  };
  return tools.filter((item) => {
    const text = searchKey(item.label + " " + item.words);
    return terms.every((term) => text.includes(term));
  }).map((item) => ({ item, rank: rank(item) })).sort((a, b) => {
    const index = a.rank.findIndex((value, i) => value !== b.rank[i]);
    return index < 0 ? 0 : a.rank[index] - b.rank[index];
  }).map(({ item }) => item);
}

function renderToolList(next) {
  const found = foundTools();
  const rows = found.map((item) => {
    const row = document.createElement("div");
    row.className = "tool-item";
    row.id = "tool-" + item.id;
    row.setAttribute("role", "option");
    row.textContent = item.label;
    row.title = item.title ?? item.label;
    row.onclick = () => {
      selectTool(item);
      (byId("tool-fields").querySelector("input") ?? byId("tool-search")).focus();
    };
    return row;
  });
  if (!rows.length) {
    const empty = document.createElement("p");
    empty.textContent = "一致するツールがありません。";
    rows.push(empty);
  }
  byId("tool-list").replaceChildren(...rows);
  byId("tool-list").scrollTop = 0;
  selectTool(next === undefined ? found[0] ?? null : next);
}

function selectTool(next) {
  const changed = tool?.id !== next?.id;
  tool = next;
  for (const row of byId("tool-list").children) {
    const selected = Boolean(tool) && row.id === "tool-" + tool.id;
    row.setAttribute("aria-selected", selected);
    if (selected) row.scrollIntoView({ block: "nearest" });
  }
  for (const id of ["tool-search", "tool-list"]) {
    if (tool) byId(id).setAttribute("aria-activedescendant", "tool-" + tool.id);
    else byId(id).removeAttribute("aria-activedescendant");
  }
  if (changed) renderToolFields();
  scheduleTool(0);
}

function renderToolFields() {
  byId("tool-fields").replaceChildren(...(tool?.fields ?? []).map((field) => {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.name = field.id;
    input.type = field.type ?? "text";
    if (field.type === "number") Object.assign(input, { min: field.min, max: field.max, step: 1 });
    input.value = field.value ?? "";
    input.placeholder = field.placeholder ?? "";
    input.autocomplete = "off";
    input.classList.toggle("wide", Boolean(field.wide));
    input.oninput = () => scheduleTool();
    label.append(field.label, input);
    return label;
  }));
}

function toolFormat() {
  return activeView === "tools" && tool?.kind === "format" ? "raw" : byId("output-format").value;
}

// What the copy button hands over: the table being built, the new column, or plain text.
function toolResultTable() {
  const table = activeView === "tools" ? builtTable() : null;
  if (!toolView?.cells) return toolView ? null : table;
  return [...(table ?? []), toolView];
}

function updateTools() {
  const editing = activeView === "edit-text";
  const table = editing ? null : builtTable();
  const takesText = editing || !tool || tool.kind !== "generate";
  const result = toolResultTable();
  const lines = !editing && !table && toolView?.cells && toolView.base.length && toolView.cells.length > 1;
  const typing = document.activeElement === byId("stdin");
  byId("stdin").hidden = Boolean(table) || !takesText || Boolean(lines && !typing);
  byId("stdin").placeholder = tool?.kind === "command" && !editing ? "標準入力（必要な場合）" : "変換するデータを入力";
  byId("format-option").hidden = !editing && tool?.kind === "format";
  byId("by-line-option").hidden = editing || Boolean(table) || tool?.kind !== "each" || tool.id === "input" ||
    !byId("stdin").value.trim().includes("\n") || toolView?.base?.length > 1;
  const countField = byId("tool-fields").querySelector('input[name="count"]');
  if (countField) countField.parentElement.hidden = Boolean(table);
  byId("add-column").hidden = editing;
  byId("add-column").disabled = !toolView?.cells;
  byId("undo-column").hidden = byId("tool-stats").hidden = !table;
  const waiting = !editing && tool?.live === false && toolStale;
  const copyable = result || (toolView?.text?.trim() && !toolView.code);
  byId("save-tool").disabled = !copyable || waiting;
  byId("run-tool").disabled = !copyable && !waiting;
  byId("run-tool").textContent = waiting ? "実行" : editing ? toolFormat() === "raw" ? "コピー" : "変換してコピー" :
    table && result ? "表をコピー" : "結果をコピー";

  const output = byId("tool-output");
  if (editing && toolFormat() === "raw") output.hidden = true;
  else if (result && (table || result.length > 1 || lines || result[0].cells.length > 1)) {
    const base = table ?? (lines ? toolView.base : []);
    output.replaceChildren(resultTable(base, toolView?.cells ? toolView : null, Boolean(lines) && base.length === 1));
    output.hidden = false;
  } else {
    const text = document.createElement("pre");
    // A devkit command is the one case where the user has to know the arguments.
    const help = !toolView && !editing && tool?.kind === "command" ? tool.title : "";
    text.textContent = result ? result[0].cells[0] : toolView?.text ?? help;
    output.replaceChildren(text);
    output.hidden = !toolView && !result && !help;
  }
}

function resultTable(base, added, editable) {
  const columns = added ? [...base, added] : base;
  const size = columns[0].cells.length;
  const table = document.createElement("table");
  const head = table.createTHead().insertRow();
  for (const [index, { label }] of columns.entries()) {
    const cell = document.createElement("th");
    cell.scope = "col";
    if (index < base.length) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = label;
      if (editable) {
        button.title = "入力を編集";
        button.onclick = editInput;
      } else {
        button.title = "この列を次の入力にする";
        button.setAttribute("aria-pressed", index === toolSource);
        button.onclick = () => { toolSource = index; scheduleTool(0); };
      }
      cell.append(button);
    } else {
      cell.className = "result";
      cell.textContent = label;
    }
    head.append(cell);
  }
  const body = table.createTBody();
  for (let i = 0; i < Math.min(size, SHOWN_ROWS); i++) {
    const row = body.insertRow();
    for (const [index, { cells }] of columns.entries()) {
      const cell = row.insertCell();
      cell.textContent = cells[i];
      if (index >= base.length) cell.className = "result";
      else if (editable) cell.onclick = editInput;
    }
  }
  if (size > SHOWN_ROWS) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = columns.length;
    cell.textContent = `ほか ${size - SHOWN_ROWS}行`;
  }
  return table;
}

function editInput() {
  byId("stdin").hidden = false;
  byId("stdin").focus();
  updateTools();
}

// Local tools answer while the user types. The others wait for Enter.
function scheduleTool(delay = 120) {
  clearTimeout(toolTimer);
  toolVersion++;
  toolStale = true;
  if (activeView === "tools" && (!tool || tool.live === false)) {
    toolView = null;
    status("");
    updateTools();
  } else if (delay) toolTimer = setTimeout(startTool, delay);
  else startTool();
}

function startTool() {
  clearTimeout(toolTimer);
  toolStale = false;
  toolDone = runTool();
}

async function runTool() {
  const version = ++toolVersion;
  const editing = activeView === "edit-text";
  const table = editing ? null : builtTable();
  const current = tool;
  const text = table && current?.kind !== "each" && current?.kind !== "format" ?
    (table[toolSource] ?? table[0]).cells.join("\n") : byId("stdin").value;
  let view = null;
  let message = "";
  if (!editing && current?.live === false) status("実行しています…");
  try {
    if (editing) view = text.trim() ? { text } : null;
    else if (current) {
      const values = Object.fromEntries([...byId("tool-fields").querySelectorAll("input")].map(({ name, value }) => [name, value]));
      const input = { id: current.id, text, table, source: toolSource, byLine: byId("by-line").checked, values };
      view = await request(api.runTool(input));
      if (view.empty) view = null;
      else if (view.cells) {
        view.label ??= current.column;
        if (view.failed) message = `${view.cells.length}行中 ${view.failed}行は変換できませんでした。`;
      } else if (view.code) message = `終了コード ${view.code} で終わりました。`;
      else if (view.note) message = view.note.trim();
    }
    if (view?.text !== undefined && !view.code && toolFormat() !== "raw") {
      view = { text: await request(api.formatOutput(view.text, toolFormat(), view.command)) };
    }
  } catch (error) {
    view = null;
    message = error.message;
  }
  if (version !== toolVersion) return;
  toolView = view;
  // Enter tries a failed command again instead of copying its error.
  if (!editing && current?.live === false && (!view || view.code)) toolStale = true;
  status(message);
  updateTools();
}

async function toolOutput() {
  const table = toolResultTable();
  if (table) return request(api.formatTable(table.map(({ label, cells }) => ({ label, cells })), toolFormat()));
  return toolView && !toolView.code ? toolView.text : "";
}

function countUsage() {
  if (!tool || activeView !== "tools") return;
  usage[tool.id] = (usage[tool.id] ?? 0) + 1;
  localStorage.setItem("tool-usage", JSON.stringify(usage));
}

byId("tool-form").onsubmit = perform(async () => {
  if (activeView === "tools") {
    const blank = tool?.live === false && [...byId("tool-fields").querySelectorAll("input")].find(({ name, value }) =>
      !value && (name === "argv" || name === "pattern"));
    if (blank && document.activeElement !== blank && toolStale) return blank.focus();
    if (tool && tool.kind !== "generate" && tool.kind !== "command" && !builtTable() && !byId("stdin").value.trim()) {
      return byId("stdin").focus();
    }
  }
  const showFirst = toolStale && activeView === "tools" && tool?.live === false;
  if (toolStale && (tool || activeView === "edit-text")) startTool();
  await toolDone;
  if (showFirst) return;
  const text = await toolOutput();
  if (!text?.trim()) return;
  await copyResult(text);
  countUsage();
  status("貼り付け用にコピーしました。");
  if (!inTextWindow && keepOpen.getAttribute("aria-pressed") !== "true") await request(api.hide());
});
byId("tool-form").onkeydown = (event) => {
  if (!event.isComposing && event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    byId("tool-form").requestSubmit();
  }
};
byId("tool-search").oninput = () => renderToolList(byId("tool-search").value.trim() ? undefined : null);
byId("tool-search").onkeydown = byId("tool-list").onkeydown = (event) => {
  if (event.isComposing || event.keyCode === 229 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
  if (event.key === "Enter" && event.currentTarget === byId("tool-list")) {
    event.preventDefault();
    byId("tool-form").requestSubmit();
    return;
  }
  const step = { ArrowUp: -1, ArrowDown: 1 }[event.key];
  if (!step) return;
  event.preventDefault();
  const found = foundTools();
  if (!found.length) return;
  const index = found.findIndex(({ id }) => id === tool?.id);
  selectTool(found[Math.max(0, Math.min(found.length - 1, index + step))]);
};
byId("stdin").oninput = () => scheduleTool();
byId("stdin").onblur = () => { if (activeView === "tools") updateTools(); };
byId("by-line").onchange = () => scheduleTool(0);
// A generator must not draw new values just because the format changed.
byId("output-format").onchange = () => { if (!toolView?.cells) scheduleTool(0); };

byId("add-column").onclick = perform(async () => {
  if (toolStale) startTool();
  await toolDone;
  if (!toolView?.cells) return;
  const { base, cells, label } = toolView;
  const used = new Set(base.map((column) => column.label));
  let name = label;
  for (let i = 2; used.has(name); i++) name = `${label} ${i}`;
  countUsage();
  tableSteps.push([...base, { label: name, cells }]);
  toolSource = Math.min(toolSource, tableSteps.at(-1).length - 1);
  nextTool();
});
byId("undo-column").onclick = () => {
  tableSteps.pop();
  toolSource = 0;
  nextTool();
};
function nextTool() {
  byId("tool-search").value = "";
  renderToolList(null);
  byId("tool-search").focus();
}
byId("tool-stats").onclick = perform(async () => {
  const text = await request(api.formatTable(toolResultTable().map(({ label, cells }) => ({ label, cells })), "raw"));
  const data = await request(api.analyzeMath(text));
  if (data?.kind !== "table") throw new Error("集計できる数値の列がありません。");
  await openClipMath({ id: Symbol("table"), kind: "text", text }, "作成した表", "tools");
});
byId("save-tool").onclick = perform(async () => {
  const text = await toolOutput();
  if (text?.trim()) await saveText(text, "結果をクリップボードに追加しました。");
});

// Opening from a copied item starts over with it. Opening from the menu keeps a table in progress.
function openTools(fromClip = false) {
  const clip = selectedClip();
  if (fromClip) tableSteps = [];
  if (clip?.kind === "text" && (fromClip || (clip.id !== toolClip && !builtTable()))) {
    byId("stdin").value = clip.text;
    toolClip = clip.id;
    toolSource = 0;
  }
  inputFirst = fromClip;
  byId("output-format").value = "raw";
  byId("by-line").checked = true;
  byId("tool-search").value = "";
  selectView("tools");
  // A generator can show its result at once; a converter might not suit the input.
  const [first] = foundTools();
  renderToolList(!builtTable() && first?.kind === "generate" ? first : null);
}

async function loadTools(editorOptions) {
  const result = editorOptions ?? await request(api.listTools());
  tools = result.tools ?? [];
  if (result.reason) status(result.reason);
  byId("output-format").replaceChildren(...result.formats.map(({ id, label }) => new Option(label, id)));
  byId("clean-menu").replaceChildren(...result.cleaners.map(({ id, label, key }) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    if (key) {
      const hint = document.createElement("kbd");
      hint.textContent = key;
      button.append(hint);
    }
    button.dataset.cleaner = id;
    button.onclick = perform(() => editOrPaste({ cleaner: id }));
    return button;
  }));
  markRepeat();
  byId("quick-format-options").replaceChildren(...result.formats.map(({ id, label }) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.onclick = perform(async () => {
      const text = await request(api.formatOutput(selectedClip().text, id));
      await copyResult(text);
      status("貼り付け用にコピーしました。");
      if (keepOpen.getAttribute("aria-pressed") !== "true") await request(api.hide());
    });
    return button;
  }));
  updateActions();
}

let preferredClip;
let revealLatestPending = false;
let seenCaptureVersion = 0;
let refreshRun = Promise.resolve();
// Settles once the list shows the latest state, including refreshes asked for meanwhile.
function refreshed() {
  return refreshRun;
}
function refresh(preferredId, revealLatest = false) {
  if (inTextWindow) return Promise.resolve();
  if (preferredId) preferredClip = preferredId;
  if (revealLatest) revealLatestPending = true;
  refreshPending = true;
  if (refreshing) return refreshRun;
  refreshing = true;
  refreshRun = runRefresh();
  return refreshRun;
}
async function runRefresh() {
  try {
    while (refreshPending) {
      refreshPending = false;
      const reveal = revealLatestPending;
      revealLatestPending = false;
      const state = await request(api.getState());
      showKeepOpen(state.keepOpen);
      byId("expire-days").value = state.expireDays;
      byId("on-copy").value = state.onCopy;
      byId("auto-hide").value = state.autoHideSeconds;
      byId("auto-hide-row").hidden = state.onCopy === "none";
      if (JSON.stringify(state.shortcuts) !== JSON.stringify(shortcuts)) {
        shortcuts = state.shortcuts;
        showShortcuts();
      }
      const capture = state.latestCapture;
      const isNewCapture = capture && capture.version > seenCaptureVersion;
      if (isNewCapture) seenCaptureVersion = capture.version;
      const nextCapture = activeView === "history" && details.hidden && isNewCapture ? capture.id : null;
      const revealId = reveal ? state.clips[0]?.id : null;
      if (reveal || preferredClip || nextCapture || JSON.stringify(state.clips) !== JSON.stringify(clips) || !tags.options.length) {
        clips = state.clips;
        renderHistory(revealId ?? preferredClip ?? nextCapture ?? selectedId);
        preferredClip = null;
      }
      if (isNewCapture && capture.id !== lastMathClip) {
        const copied = state.clips.find(({ id }) => id === capture.id);
        if (copied) void offerMath(copied, "新しいコピー");
      }
      if (!savingNotes && JSON.stringify(state.notes) !== JSON.stringify(notes)) {
        notes = state.notes;
        renderNotes();
      }
      if (JSON.stringify(state.prompts) !== JSON.stringify(prompts)) {
        prompts = state.prompts;
        renderPrompts();
      }
      if (state.notice) status(state.notice);
      else if (state.lastError && lastError !== state.lastError) status(state.lastError);
      else if (!state.lastError && lastError && byId("status").textContent === lastError) status("");
      lastError = state.lastError;
    }
  } catch (error) {
    status(error.message);
  } finally {
    refreshing = false;
  }
}

function revealLatestCopies() {
  byId("search").value = "";
  tags.value = "";
  byId("order").value = "newest";
  void refresh(undefined, true);
}

byId("latest-clips").onclick = revealLatestCopies;
if (inTextWindow) {
  document.body.classList.add("text-window");
  byId("text-editor-more").append(byId("editor-calc"), byId("editor-note"), byId("save-tool"));
  byId("text-editor-more-button").hidden = false;
  byId("text-editor-more-button").before(byId("format-option"));
  void perform(async () => {
    const data = await request(api.loadEditor());
    await loadTools(data);
    prompts = data.prompts;
    renderPrompts();
    showTextDraft(data.text);
  })();
} else {
  const modeButton = byId("history-mode");
  modeButton.disabled = true;
  void request(api.getHistoryMode()).then((mode) => {
    if (mode === "minimal") showHistoryMode(mode);
  }).catch((error) => status(error.message)).finally(() => { modeButton.disabled = false; });
  updateActions();
  api.onClipsChanged(() => { void refresh(); });
  api.onPanelShown((reopening) => {
    selectionCopy.cancel();
    if (reopening && activeView === "bug-report") {
      updatePanelSize();
      reportBody.focus({ preventScroll: true });
      return;
    }
    if (reopening) {
      picked = [];
      selectView("history", "history", false);
      if (!details.hidden) showDetails(false);
      revealLatestCopies();
    }
    if (activeView === "history" && tagForm.hidden) byId("search").focus({ preventScroll: true });
  });
  api.onAction((request) => { void perform(() => runPanelAction(request))(); });
  void refresh();
  void perform(loadTools)();
}
