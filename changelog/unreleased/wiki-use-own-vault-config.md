### wiki-use / ltm-use / persona-use: 自分の設定だけで Obsidian に保存できるようにする

- wiki-use 1.11.0・ltm-use 5.8.0・persona-use 2.3.0: `skill_configs` の各スキルに `vault` と `wiki_dir` を書けるようにした。`vault` があればそれを使い、無ければこれまでどおり obsidian-use の設定を使う。
- 初期化と移行で Vault を直接指定できる（`wiki_init.py --backend obsidian --vault DIR`、`init_persona.py --backend obsidian --vault DIR`、`ltm_migrate.py --backend obsidian --vault DIR`）。obsidian-use の設定は変えない。
- obsidian-use 1.5.0: Vault の設定が無くても、Wiki の上位にある `.obsidian` から Vault を見つけて Obsidian の検索とリンクの点検を行う。設定を書かずに Wiki を作る `vault.py init --no-config` を追加した。
- obsidian-use: 種類を絞った検索で、SCHEMA.md や目録が先に当たると目的のノートが漏れることがあったのを直した。
- goalie: Wiki の移行で、各スキル自身の Vault 設定を移行元として読み、切り替え後は obsidian-use の設定にそろえる。
