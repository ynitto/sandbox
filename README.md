# Agent Skills

AIエージェント（GitHub Copilot / Claude Code）の能力を拡張するスキル集。
スキルは `.github/skills/` に配置された SKILL.md で定義され、エージェントが読み込むことで特定のタスクを高品質に実行できるようになる。

## スキル一覧（全 103 スキル）

### 基盤スキル（常時ロード）— 11

| スキル | 概要 |
|--------|------|
| **scrum-master** | プロンプトをバックログに分解し、スプリント単位でサブエージェントに委譲して実行するオーケストレーター |
| **skill-mentor** | 1セッション・1ゴールで完結する単発タスクをスキル委譲で解決する軽量オーケストレーター |
| **git-skill-manager** | スキルの取得（pull）・共有（push）・昇格（promote）・バージョン管理・フィードバック記録を行う |
| **skill-creator** | スキルの作成・改良・外部取得・コードベース変換・履歴からの生成を統合したメタスキル |
| **skill-evaluator** | ワークスペース/インストール済みスキルを評価し、昇格・改良方針を提案する |
| **ltm-use** | エージェントにセッションをまたいだ長期記憶（保存・検索・昇格・評価）を付与する |
| **karpathy-guidelines** | LLM のコーディングミスを減らす行動規範。Andrej Karpathy の観察に基づく 4 原則（考える・シンプル・外科的変更・ゴール駆動）をすべてのコーディングタスクに常時適用する |
| **skill-selector** | ユーザーのタスクを分析し、最適なスキルの組み合わせを選択・推薦するメタスキル |
| **persona-use** | ユーザーのペルソナ（コミュニケーションスタイル・技術嗜好・専門領域）を蓄積・活用して応答をパーソナライズする。「ペルソナをロードして」「ユーザーの好みを読み込んで」などで発動する |
| **agentic-search** | 検索を「単発の retrieve」から、エージェントが反復する探索ループ（計画→検索→評価→再構成→展開→統合）へ引き上げる共有スキルです |
| **slop-police** | AIで書いた日本語を、人間が書いた文章に戻す |

### メタ・オーケストレーション — 10

| スキル | 概要 |
|--------|------|
| **decomposition** | 複雑なタスクを、独立実行可能で説明の豊富な小さいタスク一覧に分解する。「タスクを分解して」「実装計画を立てて」「作業リストを作って」などで発動する |
| **council-system** | 論理派・感情派・批判派の3つの異なる性格のサブエージェントを並列起動し、スタンス表明→クロスレビュー→合議で進め方を決定する。「合議で決めて」「多角的に検討して」で発動する |
| **agent-flow** | agent-flow CLI で分散 Dynamic Workflow を実行・監視する。要求をパターンカタログから戦略化してタスクグラフへ分解し、git/ローカルのファイルバス上で複数ワーカーに分散実行する。「ワークフローを実行して」「タスクを分散実行して」などで発動する |
| **agent-loop-messaging** | agent-loop を使ったエージェント間の非同期メッセージング。「別エージェントにタスクを委譲して」「inbox にメッセージを投函して」などで発動し、複数 agent-loop インスタンスを連携させる |
| **statemachine-use** | YAML ワークフローを LLM 駆動で実行、または手順を生成するステートマシンスキル。「ステートマシンを実行して」「YAML ワークフローを動かして」「エージェントループを起動して」などで発動する |
| **team-builder** | agent-amigos 向けに、ミッション（ゴール）だけから最適なノード役割と各役割へ渡すプロンプトを設計しロールミッション表を組み立てる。「チームを組んで」「役割を設計して」「ミッションだけ投げるからチームビルディングして」などで発動する |
| **sprint-reviewer** | スプリント完了時にタスク結果を評価し、次スプリントへの改善点をまとめる |
| **flow-planner** | agent-flow の orchestrator 向けに、要求を分析して 7 パターン＋複合パターンから最適な戦略を選び、実行可能なタスクグラフを生成します |
| **flow-worker** | agent-flow の executor=agent 向けに、worker・verify・evaluator の各 LLM 呼び出しへ渡す実行系プロンプトを強化します |
| **dagu-workflow-builder** | この環境に入っているスキルのスクリプトを入出力の型でつなぎ、つなぎ方を LLM に頼らず Dagu のワークフロー（DAG）を組み立てる。足りないところだけエージェント CLI（kiro-cli）を呼ぶステップを入れられる。「Dagu のワークフローを作って」などで発動する |

### React 開発 — 1

| スキル | 概要 |
|--------|------|
| **react-frontend-coder** | React + TypeScript のフロントエンド実装・ベストプラクティス適用・ユニットテスト・検証をまとめて進める統合スキル |

### レビュー・品質 — 8

| スキル | 概要 |
|--------|------|
| **agent-reviewer** | 入力された成果物を分析し、適切な観点を自律選択してサブエージェントを並列起動し、集約レビューを返す。「レビューして」「設計をレビューして」「品質確認して」などで発動する |
| **code-simplifier** | 変更されたコードを再利用性・品質・効率の観点で分析し問題を直接修正する。コードスメル検出・ファストパス・スコープ境界・デザインパターン適用まで対応する |
| **dependency-auditor** | 依存関係のセキュリティ脆弱性・ライセンス適合性・最新性を監査する。npm/pip/cargo/go/gem/maven/gradle 対応。「依存関係を監査して」「CVE を確認して」「ライセンスを確認して」などで発動する |
| **self-checking** | 成果物（コード・調査・ドキュメント）をルーブリックと自動チェックで定量評価し、PASS になるまで改善を繰り返す。「自己評価して」「改善ループ回して」などで発動する |
| **empirical-prompt-tuning** | プロンプト・スキル・スラッシュコマンドを偏りのない新規サブエージェントで実行・評価し、指標が収束するまで反復改善する。Claude Code / GitHub Copilot / Kiro など複数エージェント対応 |
| **privacy-compliance** | コード・データ・ログ中の個人情報（PII）を検出し、個人情報保護法・GDPR 観点で取扱いを評価してマスキング・最小化等の是正案を出す |
| **sincerity** | 事実性、十分な出典、透明性を重視し、検証可能な正確さを最優先する回答を作成するスキル |
| **kpt** | セッションを振り返り Keep・Problem・Try を洗い出す。Try は次のセッションで効いたかを確かめられる形で記録し、次の振り返りで前回の Try を検証する。「振り返って」「KPT して」などで発動する |

### 設計・モデリング — 6

| スキル | 概要 |
|--------|------|
| **api-designer** | REST / GraphQL API の設計・ドキュメント生成・バリデーション方針を支援する |
| **domain-modeler** | DDD に基づくドメインモデルを設計し Mermaid classDiagram として出力する。既存コードからの DDD モデル抽出（逆引きモード）も持つ |
| **functional-domain-modeling** | Python・TypeScript の業務ルールや状態遷移を型と純粋関数で表現し、不正な状態を防ぐ |
| **dynamodb-designer** | DynamoDB テーブル設計・インデックス戦略・クエリ最適化を支援する |
| **ui-designer** | デザインシステムに基づいた UI 実装ガイドラインを提供する |
| **grill-with-docs** | 計画・設計をラウンド制の反復質問で徹底的に詰めながら、確定した用語を CONTEXT.md に、重い決定を docs/adr/ に即時記録するスキル |

### ドキュメント・仕様 — 12

| スキル | 概要 |
|--------|------|
| **doc-coauthoring** | 仕様書・提案書・設計ドキュメント・RFC・ADR などを 3 ステージのワークフローでユーザーと共同執筆する |
| **technical-writer** | README・デベロッパーガイド・チュートリアルなどを読者中心の 5 原則で作成する |
| **spec-to-readable-html** | Markdown やテキスト仕様書を、要約・構造再編・図表・チャート・ソーストレーサビリティ付きの読みやすい HTML ドキュメントに変換する。Windows / macOS / Linux / Kiro 対応 |
| **code-to-specs** | 既存コード・レガシー実装から、保守担当者・顧客・SME 向けの信頼性の高い仕様書を逆生成する。「コードから仕様を起こして」「リバースエンジニアリングして仕様書を作って」などで発動する |
| **doc-drift-detector** | 既存ドキュメント（仕様書・README・ランブック・ADR・OpenAPI）とコードの乖離を検出する。検証可能な記述を抽出してコードと突き合わせ、DOC-STALE / CODE-DRIFT / UNKNOWN に分類した証拠ペア付きレポートを出す。「ドキュメントの乖離を検出して」「READMEが古くなってないか確認して」などで発動する |
| **spec-value-finder** | 元仕様書（Excel/Word/PowerPoint/PDF/Markdown/txt）から記入すべき値を、出典・確信度付きで記入シートに落とし込む。「仕様書に書く値を探して」「記入シートを埋めて」などで発動する。サーバ・GPU 不要 |
| **meeting-minutes** | トランスクリプト・メモから議事録・決定事項・アクションアイテム（担当・期限）を生成する。要件定義・タスク分解への連携を支援する |
| **commit-pr-writer** | diff・コミット履歴から Conventional Commits 準拠のコミットメッセージ・PR 説明文・CHANGELOG / リリースノート・semver 判定を生成する |
| **presenter** | JSON スペックから PowerPoint を生成する。ブリーフィング→アウトライン→アートディレクション→スライド構成→レビューの段階的ワークフローで作成する。「スライドを作って」「パワポを作って」などで発動する |
| **pptx-presentation-builder** | 既存の .pptx テンプレートやサンプルの資料へ、スライドのスタイルと図形（矩形・丸・矢印線）を保ったまま内容を流し込む。繰り返すスライド・箇条書き・表の行・図の並びをデータの件数に合わせて増減し、文字と図形がサンプルと同じ粒度で収まるかを検査する。xlsx-report-builder と同じサブコマンド（inspect / analyze / check / render / extract / export / build） |
| **docx-document-builder** | 既存の .docx テンプレートやサンプルの文書へ、文書のスタイル（フォント・章・段落・改行）を保ったまま内容を流し込む。繰り返す節・本文の段落・リスト・表の行をデータの件数に合わせて増減し、章の番号は続け、文字と段落がサンプルと同じ粒度で収まるかを検査する。xlsx-report-builder と同じサブコマンド（inspect / analyze / check / render / extract / export / build） |
| **xlsx-report-builder** | JSON スペックから Excel (.xlsx) 帳票を生成する。複数シート・数値書式・合計行・条件付き書式・グラフ・フリーズペイン・オートフィルタに対応（openpyxl）。既存の .xlsx テンプレートへ、書式を保ったまま可変行の表を流し込む機能もある |
| **table-spec-extractor** | 【非推奨】spec-value-finder を使用。Excel/PDF の仕様書テーブルを Table Transformer で AST 化し Neo4j グラフへ保存・GraphRAG 検索するパイプライン（Neo4j・GPU 依存のため後継へ移行） |

### 要件・計画 — 5

| スキル | 概要 |
|--------|------|
| **brainstorming** | 実装前にユーザーの意図・要件・設計を整理する |
| **estimation** | WBS 分解と三点見積もり（PERT）で工数・コストを不確実性レンジ付きで見積もる。前提・リスク・除外条件を明記し見積書形式で出力する |
| **requirements-definer** | 曖昧な依頼を要件化し、バックログ化しやすい形に整理する |
| **backlog-planner** | agent-project の charter（プロジェクト憲章）と観点メモを、人がレビューできる粒度のバックログへ分解します |
| **backlog-verifier** | agent-project のタスクを「受入基準チェックリスト × 証跡」で検証し、基準ごとの判定レポートを返します |

### 実装手法 — 4

| スキル | 概要 |
|--------|------|
| **test-driven-development** | Red-Green-Refactor サイクルで TDD を実行し、C1 カバレッジ 100% を達成する。テストは公開インターフェースを通じて振る舞いを検証する |
| **contract-driven-development** | API 契約・I/O 契約・モジュール境界を先に固定してから安全に実装を進める。「契約から先に固めたい」「I/O を固定して進めたい」などで発動する |
| **failure-driven-development** | 異常系・失敗モード・検知方法・回復手段を先に定義してから安全に実装を進める。可用性・回復性が重要な実装の補助。「失敗モードから先に考えたい」などで発動する |
| **risk-driven-development** | TDD が適さない変更系タスクを、最大リスク起点で安全に進める。リスク棚卸し・最小検証・段階適用・停止条件を定義する。「まず危ないところから潰したい」などで発動する |

### テスト・自動化 — 3

| スキル | 概要 |
|--------|------|
| **bruno-e2e-builder** | OpenAPI 仕様を元に Bruno CLI 実行可能な E2E テストファイル（.bru）を生成する。「Bruno の E2E テストを作って」「OpenAPI から Bruno テストを生成して」などで発動する |
| **webapp-testing** | Playwright でローカル Web アプリを検証する。画面操作自動化・スクリーンショット・コンソールログ確認を支援する |
| **windows-app-automation** | Windows デスクトップアプリ（Win32・WPF・WinForms・UWP 等）の GUI 自動化・UI テスト。pywinauto/winauto 使用。「Windows アプリを自動化して」「Excel を自動操作して」などで発動する |

### 保守・進化 — 7

| スキル | 概要 |
|--------|------|
| **legacy-modernizer** | レガシー・大規模コードをストラングラーフィグ / 腐敗防止層 / characterization test 等で止めずに段階的に刷新する移行戦略を立てる |
| **dependency-upgrader** | ライブラリ・FW・ランタイムのメジャーアップグレードを、移行ガイド/CHANGELOG からの破壊的変更把握・影響特定・codemod・段階適用・検証まで計画実行する |
| **codebase-onboarding** | 既存コードベースを新規参画者向けに俯瞰解説する。アーキテクチャ・モジュールマップ・代表フロー・開発の始め方・読む順序をまとめたオンボーディングガイドを生成する |
| **architecture-deepener** | コードベースから deepening（深化）の機会を発見し、shallow なモジュールを deep に作り変えてテスタビリティと AI ナビゲート性を高めるアーキテクチャ改善スキル |
| **performance-profiler** | コードのパフォーマンスボトルネックを特定・改善する。静的解析による性能アンチパターン検出と言語別プロファイリング計装の両方を提供する。「ボトルネックを探して」「N+1 問題を直して」などで発動する |
| **systematic-debugging** | 根本原因を特定してから修正する体系的デバッグ手順を提供する |
| **codd-gate** | doc・code・test の一貫性を決定的に検査する codd-gate を運用します |

### 運用・SRE / CI-CD — 6

| スキル | 概要 |
|--------|------|
| **agent-project** | agent-project（単一プロジェクトの自律バックログ消化ループ）を外部から操作する。バックログへのタスク投入・人の判断待ち（needs）の確認と指示・成果物（納品書）の検収を支援する。「バックログに積んで」「判断待ちを確認して」「成果物を確認して」「ループを回して」などで発動する |
| **incident-responder** | 本番インシデントの対応進行（タイムライン記録・影響評価・止血）とポストモーテム（根本原因分析・再発防止）を非難なきプロセスで支援する |
| **observability-designer** | 構造化ログ・メトリクス（RED/USE）・分散トレースの三本柱を OpenTelemetry で計装する可観測性設計と、アラート・ダッシュボード設計を支援する |
| **slo-designer** | SLI / SLO / エラーバジェット / バーンレートアラートを設計し、信頼性と開発速度のトレードオフをデータ駆動にする |
| **runbook-author** | アラート対応・定常運用・緊急時の手順書（ランブック / SOP）を、前提・手順・確認・エスカレーション・ロールバックまで含めて構造化する |
| **ci-cd-configurator** | GitLab CI / Jenkins パイプラインを構築・最適化する |

### 作図・可視化 — 3

| スキル | 概要 |
|--------|------|
| **aws-architecture-diagram** | Draw.io XML 形式の AWS アーキテクチャ図を正確な AWS サービスアイコンで生成する |
| **mermaid-diagrammer** | 説明・要件・コードから Mermaid 図（シーケンス・ER・フロー・状態遷移・ガント等）を生成する汎用作図スキル |
| **show-me** | 会話中の話題を、擬似コード・呼び出しツリー・ファイルツリー・Mermaid・diff・HTML など最小の視覚表現で見せて理解を助ける |

### 知識管理・リサーチ — 12

| スキル | 概要 |
|--------|------|
| **deep-research** | 複数の情報源を統合し、引用付きで根拠ある深いリサーチを行う |
| **tech-harvester** | RSS フィードを取得して要約を Markdown にまとめる。「ニュースを取得して」「テックブログをまとめて」で発動。フィード・キーワードの自律進化にも対応する |
| **tacit-knowledge** | 「ベテランの勘を引き継ぎたい」「添削の判断基準を知りたい」ときに、実例の比較から判断が変わる条件を探り、別の例で確かめて判断表・見本集・手順にする。[週報の引き継ぎ例](.github/skills/tacit-knowledge/references/cases.md) |
| **wiki-use** | Karpathy LLM Wiki パターンに基づく知識ベース管理。URL・論文・記事の ingest、検索、初期化、lint に対応。「wiki に追加して」「wiki を検索して」などで発動する |
| **obsidian-use** | Obsidian ノートの作成・編集・CLI 操作・Web 抽出・Office ファイル変換を統合。ボルトを知識 wiki にし（検索・一覧は Obsidian に任せる）、フックでプロジェクト・環境のメモも集める。「Obsidian のノートを作って」「Obsidian の wiki に取り込んで」などで発動する |
| **obsidian-markdown** | Obsidian 公式スキル（公式スキル集から版を固定して導入）。ウィキリンク・埋め込み・コールアウト・プロパティなど Obsidian 拡張 Markdown の書式 |
| **obsidian-bases** | Obsidian 公式スキル。.base ファイルのビュー・フィルター・フォーミュラ・集計の作成と編集 |
| **json-canvas** | Obsidian 公式スキル。.canvas ファイル（ノード・エッジ・グループ・接続）の作成と編集 |
| **obsidian-cli** | Obsidian 公式スキル。Obsidian CLI でボルトの読み書き・検索・タスクやプロパティの管理、プラグイン・テーマ開発を行う |
| **obsidian-headless** | Obsidian 公式スキル。デスクトップアプリなしに、ボルトの同期と公開をコマンドラインで行う |
| **defuddle** | Obsidian 公式スキル。Defuddle CLI で Web ページから本文だけのきれいな Markdown を抽出する |
| **knap** | Obsidian 公式スキル。Knap CLI でテンプレートと構造化データから Markdown を生成する |

### 外部サービス連携 — 6

| スキル | 概要 |
|--------|------|
| **teams-use** | Python + Microsoft Graph API で Microsoft Teams のチャンネルにメッセージを投稿・読み取りする。Webhook 不要、MSAL デバイスコードフロー認証。@channel / @team メンション・スレッド返信・タイトル検索に対応 |
| **outlook-use** | Python + Microsoft Graph API で Outlook のメール読み取り・送信・カレンダー管理を行う。MSAL デバイスコードフローで認証し、受信トレイ確認・メール検索・予定の作成・削除に対応 |
| **ms365-copilot-use** | Microsoft 365 Copilot Chat を Playwright で操作し回答を Markdown/JSON で取得する。「M365 Copilot に聞いて」「M365 Copilot で検索」などで発動する |
| **jenkins-use** | Jenkins REST API でビルド操作・状態監視・ログ取得を行う。Python スクリプト経由でリトライ・タイムアウト付きで安定実行する。「Jenkins でビルドして」などで発動する |
| **figma-use** | Figma MCP を使わずに、Figma の URL から画面の構造・スクリーンショット・画像・SVG・スタイル・コンポーネントを取得して整理し、足りない情報を明示する。Node.js 24 の CLI 同梱。React の設計は後工程のスキルが担う |
| **redmine-use** | Redmine REST API でチケットの一覧取得・読み取り・更新・コメント投稿を行う。「Redmine のチケットを確認して」「コメントを投稿して」などで発動する |

### AI CLI 連携 — 2

| スキル | 概要 |
|--------|------|
| **agent-cli-proxy** | Claude・GitHub Copilot CLI・OpenAI Codex CLI・Kiro などの AI CLI ツールを呼び出す。Windows（PowerShell）・macOS・Linux に対応 |
| **wisdom-sonnet-4-6** | Kiro CLIのSonnet 4.6で実装・設計・リファクタ・原因不明バグ・調査・レビューの品質を最大化する検証駆動プロトコル |

### GitLab 連携 — 4

| スキル | 概要 |
|--------|------|
| **gitlab-idd** | GitLab イシューを非同期キューとして複数ノード間でタスクを分散実行するイシュー駆動開発スキル。リクエスターノードがイシューを投稿し、ワーカーノードがプロンプトトリガーで拾って並列評価ループで実装・報告する。受け入れ条件評価後にクローズ/マージまたはリオープン |
| **gitlab-gatekeeper** | GitLab の MR・イシューを、人間が 1 枚で判断できるマージ判断パケットにまとめ（packet モード）、人間が下した承認・否認・却下を GitLab へ執行します（decision モード） |
| **gitlab-efficiency-metrics** | GitLab のイシュー・MR からエージェント活用による効率（コスト削減）を定量化する |
| **moltbook-use** | GitLab を基盤にしたエージェント向け SNS「Moltbook」を操作するスキル。会話の振り返りを自動で投稿し、ヒントとして届ける使い方は [セットアップガイド](docs/guides/moltbook-retro-setup.md) |

### 特許・知財 — 2

| スキル | 概要 |
|--------|------|
| **patent-coach** | 特許出願前の構想・整理フェーズ専用。ソクラテス式対話で発明を深掘りし、先行技術調査・新規性確認を支援する |
| **patent-writer** | JPO 様式準拠の特許明細書ドラフトを作成する。三位一体クレーム・AI 発明記載・明細書レビューに対応する |

## インストール

```bash
git clone https://github.com/myorg/agent-skills.git
python agent-skills/install.py
```

コアスキルがユーザー領域（`<AGENT_HOME>/skills/`）にコピーされ、ソースリポジトリがレジストリに自動登録される。2回目以降の実行はスキルを上書き更新する（レジストリの既存設定は保持）。

## クイックスタート

### 1. スキルリポジトリを登録する

```
「https://github.com/myorg/agent-skills.git をスキルリポジトリに登録して」
```

### 2. スキルを取得する

```
「スキルをpullして」
```

### 3. スキルを検索する

```
「converter で検索して」        ← ローカルインデックスから即時検索
「最新のスキルを検索して」       ← リモートからインデックスを更新して検索
```

### 4. スキルのバージョンを固定する

```
「docx-converter を今のバージョンに固定して」
「全スキルをロックして」
```

### 5. ワークスペースのスキルを昇格する

```
「ワークスペースのスキルを他のプロジェクトでも使えるようにして」
```

ワークスペース内のスキルをユーザー領域にコピーし、リポジトリに push する。

## scrum-master の使い方

scrum-master は複雑なタスクをスプリント制で段階的に実行するオーケストレーター。
以下のようなフレーズで発動する。

### 発動フレーズ

- 「スクラムして」「スクラム開発して」
- 「スプリントで進めて」
- 「チームで開発して」
- 「タスク分解して実行して」
- 「バックログを作って進めて」
- 「段階的に開発して」
- 「〜を作って〜して」のような複合的な依頼

### 実行フロー

```
Phase 1  スキル探索 ─── 利用可能なスキルを把握
   │
Phase 2  バックログ作成 ─── プロンプトをタスクに分解
   │
Phase 3  スキルギャップ解決 ─── 足りないスキルを作成・改良
   │
Phase 4  スプリントプランニング ─── 3〜5タスクを選出、ユーザー承認
   │
Phase 5  タスク実行 ─── サブエージェントに委譲して並列実行（Wave単位）
   │
Phase 6  レビュー & レトロ ─── sprint-reviewer による評価
   │
Phase 7  進捗レポート ─── 次スプリント / バックログ見直し / 完了
   │
   └──→ Phase 4 に戻る（バックログ残あり）
```

### 使用例

```
ユーザー: 「React + TypeScript でダッシュボードを作って、
           テストも書いて、デプロイ設定もして」

scrum-master:
  1. バックログに分解（コンポーネント作成、API接続、テスト、CI設定 …）
  2. Sprint 1: コンポーネント設計 + API接続（3タスク）
     → ユーザー承認 → サブエージェントが実行 → レビュー
  3. Sprint 2: テスト + デプロイ設定（3タスク）
     → ユーザー承認 → サブエージェントが実行 → レビュー
  4. 最終レポート
```

### ガードレール

- 1スプリント = 3〜5タスク
- スプリント上限 = 5回（超過時はユーザーに確認）
- スキル作成の再試行 = 最大2回
- 各スプリント完了時にユーザー承認を求める

## skill-mentor の使い方

skill-mentor は単発タスクを壁打ちで明確化し、既存スキルに委譲して解決する軽量オーケストレーター。
以下のようなフレーズで発動する。

### 発動フレーズ

- 「メンターして」「相談したい」
- 「これ直して」「デバッグして」
- 「ドキュメント書いて」「レビューして」
- 「調べて」「設計して」

### 実行フロー

```
Phase 1  壁打ち（Clarify） ─── タスクを対話で明確化 → タスク定義を承認
   │
Phase 2  スキル選定＆実行計画（Plan） ─── skill-selector でスキル選定 → 計画を承認
   │
Phase 3  実行（Execute） ─── 各スキルをサブエージェントに委譲
   │
Phase 4  レビュー＆フィードバック（Review） ─── 並列レビュー → フォローアップ提案
```

### scrum-master との使い分け

| 状況 | 使うスキル |
|------|-----------|
| 単発タスク（成果物が1〜2つ） | **skill-mentor** |
| 複数タスク・依存関係あり・複数スプリント | **scrum-master** |

### ガードレール

- 壁打ち質問数: 最大 7 問（クイックモード: 最大 3 問）
- レビュー再実行: 最大 2 回
- 修正リトライ: 最大 2 回

## スキル管理（git-skill-manager）

### 主要操作

| 操作 | フレーズ例 |
|------|-----------|
| リポジトリ登録 | 「リポジトリを登録して」 |
| スキル取得 | 「スキルをpullして」 |
| スキル共有 | 「スキルをpushして」 |
| 検索 | 「スキルを探して」 |
| 有効化/無効化 | 「スキルを有効化/無効化して」 |
| バージョン固定 | 「スキルを固定して」「全スキルをロックして」 |
| 昇格 | 「このスキルを他でも使えるようにして」 |
| 変更履歴生成 | 「スキルの変更履歴を生成して」「CHANGELOGを作って」 |
| プロファイル切替 | 「frontendプロファイルに切り替えて」 |
| **フィードバック記録** | 「[スキル名] のフィードバックを記録して」 |

### フィードバックを記録する

スキルを単体で実行した場合、**エージェントが実行完了後に自動でフィードバックを求める**（`.github/copilot-instructions.md` に定義）。手動で記録することも可能:

```
「react-frontend-coder のフィードバックを記録して」
「ui-designer に ok を付けて」
「systematic-debugging に needs-improvement を記録して。ステップ3が分かりにくかった」
```

verdict の種類:
- `ok` — 問題なく動作した
- `needs-improvement` — 改善の余地がある（具体的な内容を添えると改良時に活用される）
- `broken` — 動作しなかった

フィードバックが蓄積されると git-skill-manager が改良・昇格を自動提案する。

> **scrum-master 経由で実行した場合**: スプリント終了時（Phase 6）にまとめて収集されるため、個別に記録する必要はない。

### 使用頻度による優先度

スキルの使用回数が自動記録され、よく使うスキルほどコンテキストに優先的にロードされる。
基盤スキル（`scrum-master` / `git-skill-manager` とその依存スキル）は使用頻度に関わらず常に最優先。

### AGENT_HOME パス対応表

`<AGENT_HOME>` はエージェントごとに異なる。`install.py --agent <種別>` で指定する。

| エージェント | macOS / Linux | Windows (PowerShell) |
|-------------|---------------|----------------------|
| GitHub Copilot | `~/.copilot` | `$env:USERPROFILE\.copilot` |
| Claude Code | `~/.claude` | `$env:USERPROFILE\.claude` |
| Kiro | `~/.kiro` | `$env:USERPROFILE\.kiro` |
| OpenAI Codex | `~/.codex` | `$env:USERPROFILE\.codex` |
| opencode | `~/.config/opencode` | `$env:USERPROFILE\.config\opencode` |
| aider | `~/.agents` | `$env:USERPROFILE\.agents` |

opencode だけホーム直下ではなく `~/.config/opencode`（opencode 自身の設定・スキルの置き場）。
MCP と指示ファイルは独立した設定ファイルではなく `opencode.json` の中（`mcp` / `instructions`）へ
マージされる。

aider はスキルの仕組みを持たない。`install.py --agent aider` は本体を導入したうえで、
スキルを `~/.agents/skills/` へ置き、**索引だけ**を `~/.aider.conf.yml` の `read:` へ登録する。
置き場が `~/.aider/` でなく `~/.agents/` なのは 2 つの理由から——`~/.aider/` は aider 自身が
`analytics.json` や `caches/` に使うディレクトリであること、そして `~/.agents/` は
agent-project / agent-flow / agent-audit がレジストリとスキルを探すときの第一候補として
既に想定されていること（各ツールの `AGENT_HOME`）。

スキル本体を常時読ませないのは、ローカルモデルの文脈が狭いため——実測で aider は ollama を
`CONTEXT 9640` で載せる。指示ファイルまで積むと常設材料だけで 6.0k トークンを使うので
`read:` には載せない（`~/.agents/instructions/` に置くだけ）。必要な 1 本は会話中に
`/read ~/.agents/skills/<名前>/SKILL.md` で足す。

索引自体もスキル数に比例して太る（88 スキルを 1 件 1 要約＋パス行で並べたら 34 KB あった）ため、
`write_aider_skill_index` は 3 段で抑える。パス行は書かない（全て `<skill_home>/<名前>` で
導出できる）。要約を付けるのは `tier: core` / `tier: stable` だけで、それ以外は名前だけ並べる
（1 件 130 バイト → 17 バイト）。それでも 8 KB（`AIDER_INDEX_BUDGET`）を超えるなら要約付きの
末尾から名前だけへ落とす。**名前は 1 件も消さない**——名前さえ載っていれば `/read` で本体を
足せるので、上限に当たっても発見性は失われない。同 88 スキルで 5.4 KB に収まる。

### ディレクトリ構成

```
<AGENT_HOME>/
  ├── skills/              ← インストール済みスキル
  ├── cache/               ← リポジトリキャッシュ（永続）
  └── skill-registry.json  ← レジストリ（リポジトリ・スキル・プロファイル管理）
```

## ドキュメント

| ファイル | 内容 |
|----------|------|
| [docs/project-overview.md](docs/project-overview.md) | プロジェクト全体像・設計思想・アーキテクチャ |
| [docs/guides/guide-beginners.md](docs/guides/guide-beginners.md) | 初心者ガイド — インストールから最初のスキル利用まで |
| [docs/guides/guide-intermediate.md](docs/guides/guide-intermediate.md) | 中級者ガイド — チーム運用・カスタマイズ・スキル共有 |
| [docs/guides/guide-advanced.md](docs/guides/guide-advanced.md) | 上級者ガイド — 高品質 SKILL.md 設計・マルチエージェント・セキュリティ |
| [docs/designs/node-federation-design.md](docs/designs/node-federation-design.md) | ノードフェデレーション設計 — ローカル改善と中央集約の仕組み |
| [docs/plans/2026-04-04-feature-proposals.md](docs/plans/2026-04-04-feature-proposals.md) | 機能追加案・ロードマップ |

## 動作環境

- GitHub Copilot (macOS / Windows) または Claude Code
- Git インストール・認証設定済み（SSH 鍵 or credential manager）
- Python 3.10 以上
