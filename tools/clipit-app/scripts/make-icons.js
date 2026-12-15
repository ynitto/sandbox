"use strict";

// assets/icon.svg から配布物と実行時に使うアイコン画像を作る。
// SVG を直したら `npx electron scripts/make-icons.js` で作り直し、生成物もコミットする。
//   assets/icon.png      Windows の exe・インストーラ用（electron-builder が .ico に変換）
//   assets/icon-mac.png  macOS の .app・dmg 用（Apple の余白に合わせて縮める。.icns に変換）
//   src/icon.png        ウィンドウのアイコン
//   src/tray.png, src/tray@2x.png  トレイのアイコン

const { app, BrowserWindow } = require("electron");
const fs = require("node:fs");
const path = require("node:path");

const root = path.join(__dirname, "..");
const svg = fs.readFileSync(path.join(root, "assets", "icon.svg"), "utf8");
// アイコン本体は 512 の座標で (24,24)〜(488,488)。mac は 1024 の中の 824 四方に置く。
const macSvg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024">`
  + svg.replace("<svg ", `<svg x="100" y="100" width="824" height="824" `).replace(`viewBox="0 0 512 512"`, `viewBox="24 24 464 464"`)
  + "</svg>";

const outputs = [
  ["assets/icon.png", svg, 1024],
  ["assets/icon-mac.png", macSvg, 1024],
  ["src/icon.png", svg, 256],
  ["src/tray.png", svg, 16],
  ["src/tray@2x.png", svg, 32],
];

app.whenReady().then(async () => {
  const win = new BrowserWindow({ show: false, width: 1024, height: 1024, transparent: true, frame: false, webPreferences: { offscreen: true } });
  for (const [file, source, size] of outputs) {
    const url = `data:image/svg+xml;base64,${Buffer.from(source).toString("base64")}`;
    await win.loadURL("data:text/html," + encodeURIComponent(
      `<body style="margin:0;background:transparent"><img src="${url}" width="${size}" height="${size}" style="display:block"></body>`));
    await new Promise((resolve) => setTimeout(resolve, 200));
    const image = await win.webContents.capturePage({ x: 0, y: 0, width: size, height: size });
    fs.writeFileSync(path.join(root, file), image.resize({ width: size, height: size }).toPNG());
    console.log(file, size);
  }
  app.quit();
});
