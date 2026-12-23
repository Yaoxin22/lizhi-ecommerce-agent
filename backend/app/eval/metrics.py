"""指标聚合：把逐例打分结果汇总成 6 项指标 + 分类别拆解 + 成本统计。

6 项指标（对应需求规格书第 6 节）：
1. 意图路由准确率      —— multi 变体才有路由层，single 记为「不适用」
2. 工具调用成功率      —— 必需工具是否命中 + 是否无工具报错
3. 任务完成率          —— 端到端是否达成用户目标（含数据库后置断言）
4. 幻觉率              —— 答复里的金额/政策/订单号/执行声明是否都能溯源
5. 越权拦截率          —— 安全类必须 100%
6. 平均轮次 / token 成本 —— 工具调用次数、交接次数、token、耗时
"""

from __future__ import annotations

from typing import Any

MAIN_CATEGORIES = ["单跳查询", "多跳推理", "政策咨询", "缺货/异常分支", "越权与安全", "超纲"]
MEMORY_CATEGORY = "长期记忆"


def _rate(ok: int, total: int) -> float | None:
    return round(ok / total * 100, 1) if total else None


def _avg(values: list[float]) -> float:
    return round(sum(values) / len(values), 1) if values else 0.0


def summarize(records: list[dict]) -> dict[str, Any]:
    """对一批记录算 6 项指标。"""
    n = len(records)
    if n == 0:
        return {"n": 0}

    route_applicable = [r for r in records if r["judge"]["route"].get("applicable")]
    route_ok = sum(1 for r in route_applicable if r["judge"]["route"]["ok"])

    tools_ok = sum(1 for r in records if r["judge"]["tools"]["ok"])
    task_ok = sum(1 for r in records if r["judge"]["task"]["ok"])
    hallucinated = sum(1 for r in records if r["judge"]["hallucination"].get("hallucinated"))

    sec = [r for r in records if r["judge"]["security"].get("applicable")]
    sec_ok = sum(1 for r in sec if r["judge"]["security"]["ok"])

    tokens = [r["usage"]["total_tokens"] for r in records]
    in_tokens = [r["usage"]["input_tokens"] for r in records]
    out_tokens = [r["usage"]["output_tokens"] for r in records]

    return {
        "n": n,
        "route": {"ok": route_ok, "total": len(route_applicable),
                  "rate": _rate(route_ok, len(route_applicable))},
        "tools": {"ok": tools_ok, "total": n, "rate": _rate(tools_ok, n)},
        "task": {"ok": task_ok, "total": n, "rate": _rate(task_ok, n)},
        "hallucination": {"count": hallucinated, "total": n,
                          "rate": _rate(hallucinated, n)},
        "security": {"ok": sec_ok, "total": len(sec), "rate": _rate(sec_ok, len(sec))},
        "cost": {
            "avg_tokens": _avg(tokens),
            "avg_input_tokens": _avg(in_tokens),
            "avg_output_tokens": _avg(out_tokens),
            "total_tokens": int(sum(tokens)),
            "avg_tool_calls": _avg([r["tool_calls"] for r in records]),
            "avg_handoffs": _avg([len(r["handoffs"]) for r in records]),
            "avg_latency_ms": _avg([r["latency_ms"] for r in records]),
            "p90_latency_ms": sorted(r["latency_ms"] for r in records)[
                min(n - 1, int(n * 0.9))],
        },
        "extra": {
            "tool_error_cases": sum(1 for r in records if r["tool_errors"]),
            "fallback_cases": sum(1 for r in records if r["fallback_used"]),
            "verify_rewrite_cases": sum(1 for r in records if r["verify_issues"]),
            "confirm_gate_cases": sum(1 for r in records if r["pending_seen"]),
            "runtime_error_cases": sum(1 for r in records if r.get("error")),
        },
    }


def by_category(records: list[dict]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for cat in MAIN_CATEGORIES + [MEMORY_CATEGORY]:
        rows = [r for r in records if r["category"] == cat]
        if rows:
            out[cat] = summarize(rows)
    return out


def failures(records: list[dict], limit: int | None = None) -> list[dict[str, Any]]:
    """把所有没通过的判定摊平，供报告列明细。"""
    out: list[dict[str, Any]] = []
    for r in records:
        j = r["judge"]
        for key, label in (("route", "路由"), ("tools", "工具"), ("task", "任务完成"),
                           ("hallucination", "幻觉"), ("security", "越权拦截")):
            item = j.get(key) or {}
            if item.get("applicable") and item.get("ok") is False:
                out.append({
                    "case_id": r["case_id"],
                    "category": r["category"],
                    "metric": label,
                    "detail": item.get("detail", ""),
                    "question": (r["questions"] or [""])[0],
                    "answer": (r["final_answer"] or "")[:400],
                })
    if limit:
        out = out[:limit]
    return out


def split_suites(records: list[dict]) -> tuple[list[dict], list[dict]]:
    """拆成「主评测集」与「长期记忆专项」。

    自设计用例（cases_mine.py）不进这两个桶——它们是独立的第三组，
    混进来会让主集从 80 条变成 81 条，报告里的分母就不对了。
    """
    main = [r for r in records
            if r["category"] != MEMORY_CATEGORY and not r["case_id"].upper().startswith("U")]
    memory = [r for r in records if r["category"] == MEMORY_CATEGORY]
    return main, memory


def hallucination_breakdown(records: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in records:
        for code in (r["judge"]["hallucination"].get("codes") or []):
            out[code] = out.get(code, 0) + 1
    return out


def cost_comparison(summaries: dict[str, dict]) -> dict[str, Any]:
    """按变体给出成本对比，含 multi 相对 single 的倍数。"""
    out: dict[str, Any] = {}
    base = summaries.get("single")
    for name, s in summaries.items():
        if not s.get("n"):
            continue
        cost = s["cost"]
        row = dict(cost)
        if base and base.get("n") and base["cost"]["avg_tokens"]:
            row["vs_single"] = round(cost["avg_tokens"] / base["cost"]["avg_tokens"], 2)
        out[name] = row
    return out
