"""模块入口：支持 ``python -m expense_tracker ...`` 直接运行 CLI。"""

from .cli import run

if __name__ == "__main__":
    run()
