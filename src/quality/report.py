"""
基础看板：命令行摘要与静态 HTML 报告。

对应基线 Phase 1 交付物 7："先用命令行摘要或生成静态 HTML 报告，不搭 Grafana。"
"""

from __future__ import annotations

import html as html_lib
from datetime import datetime, timezone

from quality.checks import QualitySummary


def print_cli_summary(summary: QualitySummary) -> None:
    """把质量检查摘要打印为命令行可读的文本报告。"""
    print(f"=== 数据质量摘要：{summary.symbol} ===")
    print(f"总记录数：{summary.total_records}")
    print(f"问题总数：{summary.issue_count}")

    report = summary.to_report_dict()
    if report["issue_counts_by_type"]:
        print("按问题类型统计：")
        for issue_type, count in sorted(report["issue_counts_by_type"].items()):
            print(f"  - {issue_type}: {count}")
    else:
        print("未发现数据质量问题。")


def render_html_report(summaries: list[QualitySummary]) -> str:
    """把多个 symbol 的质量摘要渲染为一份静态 HTML 报告（无外部依赖，纯字符串拼接）。

    Args:
        summaries: 多个 symbol 的质量检查摘要。

    Returns:
        完整的 HTML 文档字符串，可直接写入文件后用浏览器打开查看。
    """
    generated_at = datetime.now(timezone.utc).isoformat()

    rows = []
    for summary in summaries:
        report = summary.to_report_dict()
        type_breakdown = ", ".join(
            f"{k}: {v}" for k, v in sorted(report["issue_counts_by_type"].items())
        ) or "无"
        rows.append(
            f"""
            <tr>
              <td>{html_lib.escape(summary.symbol)}</td>
              <td>{summary.total_records}</td>
              <td>{summary.issue_count}</td>
              <td>{html_lib.escape(type_breakdown)}</td>
            </tr>
            """
        )

    table_rows = "".join(rows)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>Forest Clock 数据质量报告</title>
<style>
  body {{ font-family: -apple-system, "Microsoft YaHei", sans-serif; margin: 2rem; color: #1a1a1a; }}
  h1 {{ font-size: 1.4rem; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: 1rem; }}
  th, td {{ border: 1px solid #ddd; padding: 0.5rem 0.75rem; text-align: left; }}
  th {{ background-color: #f5f5f5; }}
  .meta {{ color: #666; font-size: 0.85rem; }}
</style>
</head>
<body>
  <h1>Forest Clock 数据质量报告</h1>
  <p class="meta">生成时间（UTC）：{generated_at}</p>
  <table>
    <thead>
      <tr><th>Symbol</th><th>总记录数</th><th>问题总数</th><th>按类型分布</th></tr>
    </thead>
    <tbody>
      {table_rows}
    </tbody>
  </table>
</body>
</html>"""
