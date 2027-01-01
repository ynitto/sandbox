# goalie-mr-review-agent

自分が見える GitLab のマージリクエスト（MR）をまとめて監視し、**設定したリポジトリのものだけ**を goalie に渡してレビューさせる。
レビューは Copilot のセッションが手元の git だけを読んで行い、結果はハブに残る。
リポジトリごとに選べば、指摘を GitLab の下書きコメントか通常のコメントにする。選ばなければ GitLab には書き込まない。

```text
Dagu（15 分ごと）
  0. 終わったレビューの指摘を、投稿を選んだリポジトリだけ GitLab に書く
  1. 前回より後に更新された、見える MR の一覧を取る（投稿しないなら GitLab の API はこれだけ）
  2. repos.json に無いリポジトリ・ドラフトは、ここで外す
  3. 手元に無いコミットだけを git fetch で足す（全体を取るのは、多くてもリポジトリごとに最初の 1 回）
  4. goalie に依頼を置く
Copilot の自動実行 → 専用フォルダか既定フォルダのセッション → ハブの .copilot-jobs/results/
```

kiro-cli に GitLab へ行ごとの指摘まで書かせるなら [gitlab-mr-review-agent](../gitlab-mr-review-agent/README.md) を使う。

## GitLab への負荷

| 動き | 問い合わせ |
|---|---|
| 監視 | 15 分に 1 回。前回より後に更新された MR だけを、100 件につき 1 リクエストで取る。リポジトリの数では増えない |
| 対象外のリポジトリ | 一覧のほかは何も取らない |
| 対象の MR | 新しいコミットがあるときだけ `git fetch` を 1 回。転送されるのは手元に無い分だけ |
| レビュー中 | なし |
| 投稿を選んだリポジトリ | 渡す前に、いまあるコメントを読む（2 回ほど）。投稿のときに確認で 6 回ほどと、指摘 1 件につき 1 回。指摘が無ければ投稿のときは問い合わせない |
| 失敗したとき | 次の起動まで待つ。一覧の取得に失敗したら 15 分は問い合わせない（続けて失敗するほど延ばす） |

全体を取るのは、既定フォルダを使うリポジトリの最初の 1 回だけ。途中で失敗したら、次の起動で取り直す。
50 分で取り切れない大きなリポジトリは、専用フォルダにする。手元に clone があれば GitLab から取り直さずに済む（下の 1）。

## 入れ方

goalie のハブと Copilot アプリの自動実行が動いていること（[goalie の README](../../../goalie/README.md) の「ほかのフォルダのセッションに振る」）。

1. リポジトリごとに、どちらでレビューするかを決める。

   | | 専用フォルダ | 既定フォルダ |
   |---|---|---|
   | 向くリポジトリ | よくレビューする、固有の規約や知識がある | たまに見る |
   | `repos.json` | `{"dir": "フォルダ"}` | `{}` |
   | 用意 | フォルダをリポジトリごとに 1 回用意する | 既定フォルダを 1 つ作るだけ |
   | GitLab から取る量 | 増えた分だけ | 最初の MR のときに全体を 1 回。以後は増えた分だけ |
   | 同時に進むレビュー | フォルダごとに 1 件 | 全リポジトリを合わせて 1 件 |

   専用フォルダは、既に clone があれば、そこから作業ツリーを足す。普段の clone をそのまま指定してもよい
   （ブランチと作業中のファイルには触らない）。

   ```bash
   git -C ~/work/app worktree add --detach ~/work/mr-review-app
   ```

   無ければ 1 回だけ clone する。`--depth` や `--filter` は付けない（レビュー中に足りない分を取りに行くことになるため）。
   `origin` は GitLab のそのリポジトリにする。

   既定フォルダは空のフォルダでよい。リポジトリは `.repos/<group>/<project>.git` に 1 つずつ置かれる。

   どちらも `git fetch` はこの PC の git の認証で動く。Dagu を動かすユーザーで、パスワードを聞かれずに
   `git fetch` できることを確かめる。

2. 使うフォルダ（専用フォルダと既定フォルダ）を goalie の振り先に登録し、Copilot アプリで一度プロジェクトとして開く。

   ```bash
   python goalie.py system targets add --dir ~/work/hub --to ~/work/mr-review-app --name mr-review-app --description "app の MR をレビューする"
   python goalie.py system targets add --dir ~/work/hub --to ~/work/mr-review --name mr-review --description "専用フォルダの無いリポジトリの MR をレビューする"
   ```

3. エージェントを入れる。

   ```bash
   python3 tools/change-watch/install.py install --agent goalie-mr-review-agent
   ```

4. `~/.github/connections.yaml` に GitLab の URL とトークンを書く。投稿しないなら `read_api` の権限で足りる。投稿するなら `api` が要る。見える範囲は、このトークンの持ち主と同じになる。

   ```yaml
   gitlab:
     - label: default
       url: https://gitlab.example.com
       token: glpat-xxxxxxxx
   ```

5. `~/.config/change-watch/goalie-mr-review-agent/` の 2 つを直す。

   - `repos.json`: ハブ・`goalie.py`・対象のリポジトリ。goalie を別の Python で動かすなら `"python"` にそのパスを足す

     ```json
     {
       "hub": "C:/work/hub",
       "goalie": "C:/tools/goalie/goalie.py",
       "machine": "mr-review",
       "default_dir": "C:/work/mr-review",
       "repos": {
         "group/app": {"dir": "C:/work/mr-review-app"},
         "group/docs": {}
       }
     }
     ```

     フォルダは絶対パスで書く。`{}` のリポジトリは、MR の URL から決めた HTTPS の場所から取る。SSH などで取るなら
     `{"url": "git@gitlab.example.com:group/docs.git"}` と書く。URL にトークンを入れない（依頼には載らないが、手元の git の設定に残る）

   - `change-watch.yaml`: `incremental` の `initial` を導入する日にする。最初の 1 回は、この日より後に更新された MR を覚えるだけで、レビューしない

6. レビューの手順（ステートマシン `mr-review`）を、goalie の共通フォルダに写す。

   ```bash
   mkdir -p ~/work/ops/.statemachine
   cp -R ~/.local/share/change-watch/agents/goalie-mr-review-agent/machine ~/work/ops/.statemachine/mr-review
   ```

   - 共通フォルダは、ハブの `.copilot-jobs/targets.json` の `auto_routing.statemachines` に書いた場所。`~/work/ops` は読み替える
   - エージェントを入れ直しても、写した側は変わらない。自分で直していなければ、写した側を消してから写し直す
   - Copilot のスキルに `statemachine-use` の 2.4.0 以降と `agent-reviewer` が要る
   - `repos.json` の `"machine": "mr-review"` を消すと、手順を使わずに 1 通の依頼で渡す

7. ワークフローと同じコマンドを手で動かす。1 回目は基準を覚える。対象の MR にコミットを積んでから `--dry-run` を付けて動かすと、渡す予定だけを出す
   （10 分以内の続けての実行は、前の一覧で答える）。

   ```bash
   change-watch --config ~/.config/change-watch/goalie-mr-review-agent/change-watch.yaml --connections ~/.github/connections.yaml --plugin goalie_mr goalie-mr --repos ~/.config/change-watch/goalie-mr-review-agent/repos.json --dry-run
   ```

8. Dagu のスケジューラを動かす。

## レビューの進み方

```text
scope（観点を選ぶ）→ review（観点ごとに並行で見る）→ verify（指摘をコードで確かめ直す）→ report（まとめる）
```

- 途中の記録は、レビューするフォルダの `.mr-review/<group>/<project>/<番号>-<コミットの先頭 8 桁>/` に残る。
  `<観点>.json` が観点ごとの結果、`findings.json` が確かめ直したあとの指摘。git の管理には入らない。自動では消えない
- 変更を読めなかったときは「指摘なし」にせず、理由を書いて失敗で終える
- 「指摘なし」は問題が無い証明ではない。同じ MR でも回すたびに指摘は変わる。結果の「確かめたこと」で、どこまで見たかを確かめる
- 観点の中身を変えるときは `agent-reviewer` スキル、順番や確かめ方を変えるときは共通フォルダの `mr-review` を直す。
  リポジトリ固有の手順は、専用フォルダの `.statemachine/mr-review/` に置くと優先される

## 指摘を GitLab に書く

`repos.json` のリポジトリに `post` を足す。`"machine"` が要る。

```json
"group/app": {"dir": "C:/work/mr-review-app", "post": "draft"}
```

| `post` | 動き |
|---|---|
| `none`（省いたとき） | 書かない |
| `draft` | 下書きコメントにする。トークンの持ち主だけに見える。GitLab の MR の画面で直すか消して、残すものを公開する |
| `comment` | そのまま公開する。誤った指摘も混ざるので、`draft` で質を見てからにする |

- 書くのは次の起動のとき（最大 15 分後）。承認・マージはどの設定でもしない
- 次のときは書かず、理由を Dagu のログに出す: レビューのあとにコミットが積まれた・MR が閉じた・レビューが失敗で終わった・行が MR の差分に無い
- 同じ指摘は二度書かない。途中で失敗したら、次の起動で残りだけを書く。7 日続けて書けなければやめる
- 消した下書きは作り直さない。コミットが積まれても、指した行とその前後が同じなら、解決済みでも書き直さない。
  別の行を指して言い直した指摘は、重なることがある
- トークンは投稿するプログラムだけが使い、レビューするセッションには渡さない
- 指摘の文の中の `/merge` のような GitLab の操作の書き方と `@名前` は、効かない形にして書く
- 下書きコメントを API で扱えない古い GitLab では `draft` は使えない

## いつレビューするか

| MR の変化 | レビューするか |
|---|---|
| 新しく開かれた・コミットが積まれた（リベースも含む） | する |
| ドラフトを外した | する（ドラフトのあいだはしない） |
| コメント・題名・ラベルの変更 | しない |
| 導入前から開いていて、導入後に初めて更新された | 1 回する（コメントだけの更新でも、初めて見る MR になるため） |
| 対象のリポジトリを後から足した | 足したあとに新しく開かれるか、コミットが積まれた MR からする |

- 続けてコミットを積んでも、15 分ごとに最新の 1 回にまとまる
- 渡せなかった MR は記録せず、次の起動でやり直す。取得済みのコミットは取り直さない
- 最後のコミットが 30 日より前の MR は、手元の目印を外して git の自動の整理に任せる（ブランチや作業中のファイルには触らない）
- 既定フォルダが混むなら、よく動くリポジトリに `dir` を書いて専用フォルダへ移す
- レビューのセッションは GitLab に接続しないので、MR の説明は見ない。既にあるコメントは、投稿を選んだリポジトリだけ、プログラムが読んでファイルで渡す
- MR の題名・説明は依頼に入れない。第三者の文を指示として渡さないため

レビューの手順は GitHub Copilot CLI で、投稿は模擬の GitLab で確かめた。Copilot アプリ・Dagu・実際の GitLab を通した動作と、Windows での動作は未確認。
