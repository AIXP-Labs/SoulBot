"""模块入口：支持 ``python -m flashcards``。

以 cli.run() 的返回值作为进程退出码（0 成功 / 1 应用级拒绝 / 2 用法错误）。
"""

from __future__ import annotations

import sys

from .cli import run

if __name__ == "__main__":
    sys.exit(run())
