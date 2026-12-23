"""评测包：80 条评测集 + 自动打分 + 6 项指标 + A/B 对比 + HTML 报告。

用法（在 backend 目录下）：
    python -m app.eval probe                      # 打印评测库里的关键真值，核对评测集
    python -m app.eval run --variant multi        # 跑单个变体
    python -m app.eval run --variant all          # 跑三个变体（single / multi / multi_noverify）
    python -m app.eval report                     # 用已有结果生成 HTML 报告
"""

__all__ = ["cases", "judge", "runner", "metrics", "report", "dbguard"]
