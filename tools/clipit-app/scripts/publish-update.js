"use strict";

// Puts a new version in the shared folder that ClipIt checks for updates (src/update.js reads it).
//
//   npm run dist
//   npm run publish:update -- \\server\share\clipit [--installer <path>]
//
// Writes two files: the NSIS installer ("ClipIt Setup <version>.exe", the version is package.json's)
// and manifest.json (version, file name, sha256, size). Raise the version before building:
// ClipIt compares it with its own, so the same version is never offered.

const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

const ROOT = path.join(__dirname, "..");

function parseArgs(argv) {
  const options = { dest: "", installer: "" };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--installer") options.installer = String(argv[++i] ?? "");
    else if (arg.startsWith("-")) throw new Error(`不明な引数: ${arg}`);
    else if (!options.dest) options.dest = arg;
    else throw new Error(`引数が多すぎます: ${arg}`);
  }
  if (!options.dest) throw new Error("使い方: npm run publish:update -- <共有フォルダ> [--installer <path>]");
  return options;
}

function publish({ dest, installer = "" }, { root = ROOT, now = () => new Date() } = {}) {
  const pkg = JSON.parse(fs.readFileSync(path.join(root, "package.json"), "utf8"));
  const productName = pkg.build?.productName ?? pkg.name;
  const source = installer || path.join(root, "dist", `${productName} Setup ${pkg.version}.exe`);
  if (!fs.existsSync(source)) throw new Error(`インストーラーがありません: ${source}（先に npm run dist）`);
  const folder = path.resolve(dest);
  fs.mkdirSync(folder, { recursive: true });
  const file = `${productName} Setup ${pkg.version}.exe`;
  const target = path.join(folder, file);
  fs.copyFileSync(source, `${target}.part`, fs.constants.COPYFILE_EXCL);
  fs.renameSync(`${target}.part`, target);
  const manifest = {
    schema: 1,
    publishedAt: now().toISOString(),
    app: {
      version: pkg.version,
      file,
      sha256: crypto.createHash("sha256").update(fs.readFileSync(target)).digest("hex"),
      size: fs.statSync(target).size,
    },
  };
  // The manifest is replaced last, so ClipIt never sees a version whose installer is still being copied.
  const manifestPath = path.join(folder, "manifest.json");
  const temporary = `${manifestPath}.tmp-${process.pid}`;
  fs.writeFileSync(temporary, `${JSON.stringify(manifest, null, 2)}\n`, { flag: "wx" });
  fs.renameSync(temporary, manifestPath);
  return manifest;
}

if (require.main === module) {
  try {
    const options = parseArgs(process.argv.slice(2));
    const manifest = publish(options);
    console.log(`${manifest.app.file} (${manifest.app.size} bytes) と manifest.json を置きました: ${path.resolve(options.dest)}`);
  } catch (error) {
    console.error(`publish-update: ${error.message}`);
    process.exit(1);
  }
}

module.exports = { parseArgs, publish };
