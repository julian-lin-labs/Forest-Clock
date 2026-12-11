"""
分层存储层（Raw → Clean）。

Phase 1 实现：见 layered_storage.StorageLayer。
- Raw 层：原始采集结果按 symbol + 日期分区落盘（允许多次写入留痕）。
- Clean 层：以 event_time 为主键去重物化后的唯一文件，幂等保证。
- DuckDB 作为统一查询入口，不另起其他数据库引擎。
"""
