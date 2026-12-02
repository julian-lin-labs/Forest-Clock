"""
数据质量检查层。

Phase 1 实现：见 checks.py（检测逻辑）与 report.py（命令行/HTML 报告）。
- 检测维度：缺失 K 线、重复记录、乱序、极端跳变、成交量异常。
- 每次运行输出质量摘要，问题记录对应标记 quality_flag
  （枚举定义见 docs/data_dictionary.md §1.3）。
"""
