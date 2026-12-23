#!/usr/bin/env python3
"""旧 hookpack の互換入口。実装・規則は Goalie に集約した。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "goalie"))
import discipline as _discipline
from discipline import *  # legacy imports
if __name__ == "__main__":
    sys.exit(_discipline.main())
else:
    sys.modules[__name__] = _discipline
