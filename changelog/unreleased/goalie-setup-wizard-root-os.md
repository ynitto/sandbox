### goalie 設定ウィザードで OS 別の初期設定に対応

- ルートフォルダを基準に、ツールのインストール・再利用、change-watch 設定、Dagu YAML を設定できるようにしました。
- 生成物の差分は別ファイルに保存し、レポートに同期パスと Power Automate の設定手順を記録します。
- ハブがワークスペースまたは目標の場合は、毎朝 8 時にハブを収集する `goalie-harvest.yaml` を生成します。
- Copilot と Kiro に `gitlab-idd` を含む 5 つのスキルをインストールします。ルートにナレッジ用フォルダを作り、レジストリに persona の保存先と ltm・wiki のフォルダ backend 設定の不足分を補います。
- Windows CI での runner パスの比較と JSON の UTF-8 読み込みを修正しました。
