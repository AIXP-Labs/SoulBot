"""expense_tracker 的标准库 unittest 测试包。

每个源模块对应一个测试模块：
    test_model    校验领域模型与金额精度红线（整数分/Decimal，禁 float）
    test_storage  校验 JSON 持久化与原子写（用 tempfile 隔离真实磁盘）
    test_stats    校验按月份/分类聚合与净额（纯函数）
    test_cli      校验 main(argv) 三条退出路径（0/1/2）
"""
