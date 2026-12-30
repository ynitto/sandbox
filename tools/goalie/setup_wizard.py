"""廃止した入口。新しいコマンドを案内するだけで、何もしない。

配置済みの古い自動更新が、clone にこのファイルがあることを確かめてから更新するため、次の版まで残す。
"""

import sys

if __name__ == "__main__":
    print("setup_wizard.py は廃止しました。導入・更新は python tools/goalie/install.py、"
          "設定の変更は goalie system setup を実行してください。", file=sys.stderr)
    sys.exit(2)
