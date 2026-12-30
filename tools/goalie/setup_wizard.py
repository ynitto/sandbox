"""以前の入口。`goalie system setup` を呼ぶだけで、次の版で削除する。

配置済みの古い自動更新は、clone にこのファイルがあることを確かめてから更新する。
"""

import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    import goalie

    sys.exit(goalie.main(["system", "setup", *sys.argv[1:]]))
