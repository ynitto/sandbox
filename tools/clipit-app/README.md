# ClipIt（Electron 版）

クリップボード履歴、ペイント、メモ、電卓、翻訳、OCR、devkit コマンドをまとめたデスクトップアプリです。起動時はトレイに常駐し、コピーのたびに画面を開いたり、作業中のウィンドウからフォーカスを奪ったりしません。

- 他のアプリでコピーしたテキスト・画像は「クリップボード」に並びます。トレイまたは `Ctrl+Shift+V` で開く直前にも取り込みを行い、検索・タグの絞り込みを解除して最新のコピーを選びます。同じコピーにテキストと画像が含まれる場合は、貼り付けや加工に使いやすいテキストを優先します。
- パネルはポインターがある画面の下端に表示します。通常は横並びのカードだけを表示し、「詳細」や各ツールを開いたときだけ上方向に広がります。開いたままの場合は「最新へ」で絞り込みを解除できます。
- カードのダブルクリック、または左右キーでカードを選んで Enter を押すと貼り戻します。貼り付け先を取得できない環境ではクリップボードへのコピーになります。
- 通常は別のウィンドウを操作すると隠れます。「表示を固定」を有効にすると他のアプリと併用できます。固定中でも Esc または「隠す」で閉じられ、トレイの「終了」でアプリを終了できます。
- コピーした内容は履歴からすぐ処理できます。テキストの「電卓で計算」は選んだ式の答えを表示し、「メモに追加」はその場で保存します。翻訳は選んだテキストだけを翻訳サービスへ送ります。
- 「貼り付け用に変換」からは、選択したクリップがツールの入力に入ります。出力形式を選んで「変換してコピー」（Ctrl+Enter）を実行すると、そのまま他のアプリに貼り付けられます。UUID などはツールで選んで「実行してコピー」。JSON（整形／1行）、TSV、CSV、Markdown表に対応し、結果を見てから形式を切り替えてコピーすることもできます。コピーに成功したら、固定していないパネルは隠れます。エラーはコピーされず、履歴にも残す場合は「履歴にも追加」を選びます。
- 画像の「注目点をつける」は画面中央の別ウィンドウで開きます。「自動」で線を引くかラフに一周囲むと、直線・四角に整います。形を指定してドラッグすることもできます。Ctrl+Z で取り消せ、「注釈付き画像をコピー」で元画像とは別に履歴へ追加し、貼り付けられる状態にします。

```text
Electron renderer（履歴・ペイント・メモ・電卓・ツール）
        │ contextBridge / IPC
Electron main（トレイ・ホットキー・クリップボード監視・保存）
        ├─ devkit API（JavaScript モジュール）
        └─ Python ヘルパー（子プロセス、標準入出力で JSON）
                 └─ Windows の前面ウィンドウ取得・貼り戻し・OCR
```

Electron が UI とデータ保存を担当します。ツールタブでは devkit の `listCommands()` と `runCommand()` を使います。Windows のウィンドウ操作と OCR は Python ヘルパーが担当します。翻訳にはネットワーク接続が必要です。

## 開発

Node.js 22 以上を用意し、リポジトリのルートから実行します。

```sh
cd tools/clipit-app
npm install
npm start
npm test
```

データは Electron の `app.getPath("userData")/data` に保存されます。履歴とメモは `clips.json`、画像は `images/` に入ります。従来の Python 版は `tools/clipit` に残り、Windows 上の保存先も従来どおり `%LOCALAPPDATA%\ClipIt` です。両版はデータを個別に管理します。

### ヘルパーの探索順

1. `CLIPIT_HELPER_PATH` が設定されている場合はそのパスを使用します。`.py` なら Python で起動し、それ以外は実行ファイルとして起動します。
2. パッケージ版では `resources/helper/clipit-helper.exe` を使用します。
3. 開発時はアプリディレクトリ内の `helper/clipit_helper.py` を Python で直接起動します。

Python コマンドは `CLIPIT_HELPER_PYTHON` で指定できます。既定は Windows では `python`、その他では `python3` です。貼り付け先の追跡は Windows で行います。ヘルパーとのやり取りは標準入出力の JSON で、ウィンドウハンドル（HWND）は桁落ちを避けるため10進文字列で受け渡します。OCR を使う場合は Windows の日本語または英語の OCR 対応言語パックと、Python の `helper/requirements-ocr.txt` に記載された依存関係が必要です。

### devkit の探索順

1. `CLIPIT_DEVKIT_PATH` が指すディレクトリ
2. パッケージ版の `resources/devkit`
3. アプリディレクトリからの相対パス `../../devkit`、`../devkit` の順。リポジトリでは後者の `tools/devkit` が該当します。

最初に `index.js` が見つかったディレクトリを使用します。

## Windows 向けビルド

`tools/clipit-app` をカレントディレクトリにして、Windows のコマンドプロンプトで実行します。OCR を同梱する場合は、先にビルドに使う Python へ OCR の依存関係をインストールします。

```bat
npm install
python -m pip install -r helper\requirements-ocr.txt
helper\build_helper.bat
copy /Y helper\dist\clipit-helper.exe helper\clipit-helper.exe
npm run dist
```

`build_helper.bat` は PyInstaller で `helper/dist/clipit-helper.exe` を作成します。Electron のビルドは `helper/clipit-helper.exe` を同梱するため、先に上記のコピーを実行してください。`npm run dist` は `dist/` に NSIS インストーラーとポータブル版を生成します。NSIS インストーラーはウィザード形式で、ユーザー単位のインストールが既定です。

## 未検証事項

この開発環境では Windows 実機での GUI、グローバルホットキー、貼り戻し、OCR、ヘルパーと Electron アプリの exe 化は未検証です。
