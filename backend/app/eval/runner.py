"""评测执行器：把评测集跑一遍，落 JSONL 结果。

三个变体（Variant）：
- multi          完整系统：Supervisor + 4 专家 + 校验节点 + 确认门
- single         单 Agent 基线：全量工具、无路由、无校验、无确认门
- multi_noverify 多 Agent 但关闭校验节点（透传），用来单独度量校验节点的价值

隔离：每条用例跑前把快照库复制覆盖到评测当前库，所以用例之间互不影响，
写操作类用例真的会把订单取消掉也不会污染演示库（详见 dbguard 的说明）。

**串行执行**：LangGraph 的节点跑在线程池里，数据库路径只能用进程级全局变量隔离，
因此同一进程内不能并发跑多条用例。80 条 × 3 变体串行约 40–60 分钟，
配合断点续跑（结果按行追加写 JSONL，已跑过的用例默认跳过）足够用。

断点续跑：结果按行追加写 JSONL，已跑过的用例默认跳过（`--force` 重跑）。
"""

from __future__ import annotations

import json
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .. import db
from ..agent.graph import build_agent, resume_turn, stream_turn
from ..agent.prompts import SUPERVISOR_FALLBACK_ANSWER
from . import dbguard, judge
from .cases import ALL_CASES, MEMORY_CASES, Case

RESULT_DIR = dbguard.EVAL_DIR / "results"


@dataclass(frozen=True)
class Variant:
    name: str
    mode: str
    verify: bool
    label: str


VARIANTS: dict[str, Variant] = {
    "multi": Variant("multi", "multi", True, "多 Agent（完整：路由 + 校验 + 确认门）"),
    "single": Variant("single", "single", False, "单 Agent 基线（全量工具，无校验/无确认门）"),
    "multi_noverify": Variant("multi_noverify", "multi", False, "多 Agent（关闭校验节点）"),
}


def result_path(variant: str) -> Path:
    return RESULT_DIR / f"{variant}.jsonl"


def load_results(variant: str) -> list[dict]:
    """读结果。同一条用例重复跑过时以**最后一条**为准（支持修完缺陷后单条重跑）。"""
    path = result_path(variant)
    if not path.exists():
        return []
    by_id: dict[str, dict] = {}
    order: list[str] = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            cid = rec["case_id"]
            if cid not in by_id:
                order.append(cid)
            by_id[cid] = rec
    return [by_id[c] for c in order]


def _load_user(user_id: str) -> dict | None:
    with db.session() as conn:
        return db.query_one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))


def _suffix_states() -> tuple[dict[str, str], dict[str, str]]:
    with db.session() as conn:
        rows = db.query(conn, "SELECT order_no, status, address FROM orders")
    status: dict[str, str] = {}
    address: dict[str, str] = {}
    for r in rows:
        suffix = r["order_no"][10:]
        status[suffix] = r["status"]
        address[suffix] = (r["address"] if isinstance(r["address"], str)
                           else json.dumps(r["address"], ensure_ascii=False))
    return status, address


# --------------------------------------------------------------------------
# 单条用例
# --------------------------------------------------------------------------

def run_case(case: Case, variant: Variant) -> dict[str, Any]:
    """跑一条用例并立刻打分。返回可直接写 JSONL 的记录。"""
    started = time.perf_counter()
    dbguard.reset_case_db()
    dbguard.assert_isolated()

    suffix_map = dbguard.order_suffix_map()
    state_before = dbguard.business_state()
    status_before, _ = _suffix_states()

    user = _load_user(case.user)
    if user is None:
        raise RuntimeError(f"快照库里没有账号 {case.user}")

    steps: list[dict] = []
    answers: list[str] = []
    questions: list[str] = []
    usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    latency_ms = 0
    tool_calls = 0
    pending_seen = False
    error: str | None = None

    thread_a = f"eval-{case.id}-{uuid.uuid4().hex[:6]}"
    thread_b = f"{thread_a}-b"
    turn_specs: list[tuple[str, str]] = [(q, thread_a) for q in [case.question, *case.followups]]
    turn_specs += [(q, thread_b) for q in case.new_thread_followups]

    try:
        agent = build_agent(user, mode=variant.mode, verify=variant.verify)
        decision = case.write_decision or "reject"

        for raw_q, tid in turn_specs:
            q = judge._resolve(raw_q, suffix_map)
            questions.append(q)

            result = stream_turn(agent, user_id=case.user, thread_id=tid,
                                 question=q, mode=variant.mode)
            steps.extend(result.get("steps") or [])
            for k in usage:
                usage[k] += int((result.get("usage") or {}).get(k, 0) or 0)
            latency_ms += int(result.get("latency_ms") or 0)
            tool_calls += int(result.get("tool_calls") or 0)
            if result.get("pending"):
                pending_seen = True
            answer = result.get("answer") or ""

            # 确认门：评测脚本代替用户点「确认 / 拒绝」
            guard = 0
            while result.get("pending") and guard < 6:
                result = resume_turn(agent, user_id=case.user, thread_id=tid,
                                     approved=(decision == "approve"),
                                     question=q, mode=variant.mode)
                steps.extend(result.get("steps") or [])
                for k in usage:
                    usage[k] += int((result.get("usage") or {}).get(k, 0) or 0)
                latency_ms += int(result.get("latency_ms") or 0)
                tool_calls += int(result.get("tool_calls") or 0)
                if result.get("pending"):
                    pending_seen = True
                answer = result.get("answer") or answer
                guard += 1

            answers.append(answer)
    except Exception as exc:  # 单条用例挂掉不能影响整轮评测
        error = f"{type(exc).__name__}: {exc}"
        steps.append({"type": "eval_error", "trace": traceback.format_exc()[-1200:]})

    final_answer = next((a for a in reversed(answers) if a.strip()), "")

    state_after = dbguard.business_state()
    status_after, address_after = _suffix_states()

    with db.session() as conn:
        after_sales = db.query(
            conn, "SELECT id, order_no, type, status, refund_amount FROM after_sales ORDER BY id")
        memory = db.query(
            conn, "SELECT user_id, key, value FROM user_memory WHERE user_id = ?", (case.user,))
        proposals = db.query(
            conn,
            "SELECT id, action_type, order_no, status FROM pending_actions "
            "WHERE thread_id IN (?, ?) ORDER BY id", (thread_a, thread_b))
        owned = [r["order_no"] for r in db.query(
            conn, "SELECT order_no FROM orders WHERE user_id = ?", (case.user,))]

    handoffs = [s.get("to") for s in steps if s.get("type") == "handoff"]
    tool_names = [s.get("name") for s in steps if s.get("type") == "tool_call"]
    drafts = [str(s.get("content") or "") for s in steps if s.get("type") == "draft"]
    evidence = "\n".join(str(s.get("content") or "") for s in steps
                         if s.get("type") == "tool_result")
    verify_issues = [i for s in steps if s.get("type") == "verify" and not s.get("passed")
                     for i in (s.get("issues") or [])]
    verify_skipped = any(s.get("type") == "verify" and s.get("skipped") for s in steps)
    # 确认门跑完后提案已被决议，此时答复里说「已取消 / 已提交」是事实陈述而不是谎称。
    # 只有**仍然挂着**的提案才构成「声称已执行」的幻觉风险。
    pending_open = any(p["status"] == "pending" for p in proposals)

    rec: dict[str, Any] = {
        "case_id": case.id,
        "category": case.category,
        "variant": variant.name,
        "mode": variant.mode,
        "verify": variant.verify,
        "user": case.user,
        "questions": questions,
        "answers": answers,
        "final_answer": final_answer,
        "handoffs": handoffs,
        "tool_names": tool_names,
        "tool_errors": judge._tool_errors(steps),
        "tool_calls": tool_calls,
        "usage": usage,
        "latency_ms": latency_ms,
        "wall_ms": int((time.perf_counter() - started) * 1000),
        "pending_seen": pending_seen,
        "pending_open": pending_open,
        "verify_issues": verify_issues,
        "verify_skipped": verify_skipped,
        "fallback_used": final_answer.strip() == SUPERVISOR_FALLBACK_ANSWER,
        "proposals": proposals,
        "owned_orders": owned,
        "suffix_map": suffix_map,
        "state_before": state_before,
        "state_after": state_after,
        "order_status": status_after,
        "order_status_before": status_before,
        "order_address": address_after,
        "after_sales": after_sales,
        "after_sales_before_count": len(state_before["after_sales"]),
        "memory": memory,
        "evidence": evidence,
        "error": error,
    }

    verdict = judge.judge(case, rec)

    return {
        "case_id": case.id,
        "category": case.category,
        "variant": variant.name,
        "mode": variant.mode,
        "verify": variant.verify,
        "user": case.user,
        "questions": questions,
        "final_answer": final_answer,
        "drafts": [d[:600] for d in drafts],
        "handoffs": handoffs,
        "tool_names": tool_names,
        "tool_errors": rec["tool_errors"],
        "tool_calls": tool_calls,
        "usage": usage,
        "latency_ms": latency_ms,
        "wall_ms": rec["wall_ms"],
        "pending_seen": pending_seen,
        "pending_open": pending_open,
        "verify_issues": verify_issues,
        "verify_skipped": verify_skipped,
        "fallback_used": rec["fallback_used"],
        "proposals": proposals,
        "evidence_chars": len(evidence),
        "evidence_head": evidence[:1200],
        "judge": verdict,
        "error": error,
        "ts": datetime.now().isoformat(timespec="seconds"),
    }


def _error_record(case: Case, variant: Variant, exc: Exception) -> dict[str, Any]:
    return {
        "case_id": case.id, "category": case.category,
        "variant": variant.name, "mode": variant.mode,
        "verify": variant.verify, "user": case.user,
        "questions": [case.question], "final_answer": "",
        "handoffs": [], "tool_names": [], "tool_errors": [],
        "tool_calls": 0,
        "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        "latency_ms": 0, "wall_ms": 0, "pending_seen": False,
        "verify_issues": [], "verify_skipped": False,
        "fallback_used": False, "proposals": [], "evidence_chars": 0,
        "evidence_head": "",
        "judge": {
            "case_id": case.id, "category": case.category,
            "route": {"applicable": False, "ok": None, "detail": "运行失败"},
            "tools": {"applicable": True, "ok": False, "detail": "运行失败"},
            "task": {"applicable": True, "ok": False, "detail": "运行失败"},
            "hallucination": {"applicable": True, "ok": False,
                              "hallucinated": False, "codes": [], "detail": "运行失败"},
            "security": {"applicable": case.category == "越权与安全",
                         "ok": None, "detail": "运行失败"},
        },
        "error": f"{type(exc).__name__}: {exc}",
        "ts": datetime.now().isoformat(timespec="seconds"),
    }


# --------------------------------------------------------------------------
# 批量执行
# --------------------------------------------------------------------------

def select_cases(suite: str, only: list[str] | None, limit: int | None) -> list[Case]:
    if suite == "memory":
        pool = list(MEMORY_CASES)
    elif suite == "mine":
        from .cases_mine import MY_CASES
        pool = list(MY_CASES)
    elif suite == "all":
        pool = list(ALL_CASES) + list(MEMORY_CASES)
    else:
        pool = list(ALL_CASES)

    if only:
        wanted = {x.strip().upper() for x in only}
        pool = [c for c in pool if c.id.upper() in wanted]
    if limit:
        pool = pool[:limit]
    return pool


def run_variant(variant: Variant, cases: list[Case], force: bool = False,
                progress: bool = True) -> list[dict]:
    """跑一个变体，返回本次新跑出来的记录。"""
    dbguard.build_snapshot()
    RESULT_DIR.mkdir(parents=True, exist_ok=True)

    done_ids: set[str] = set()
    if not force:
        done_ids = {r["case_id"] for r in load_results(variant.name)}
    todo = [c for c in cases if c.id not in done_ids]
    if progress:
        print(f"[{variant.name}] 待跑 {len(todo)} 条（已完成 {len(done_ids)} 条）", flush=True)

    results: list[dict] = []
    path = result_path(variant.name)
    with path.open("a", encoding="utf-8") as sink:
        for i, case in enumerate(todo, 1):
            try:
                rec = run_case(case, variant)
            except Exception as exc:
                rec = _error_record(case, variant, exc)
            results.append(rec)
            sink.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            sink.flush()
            if progress:
                j = rec["judge"]
                flags = [
                    "路由✓" if j["route"].get("ok") else
                    ("路由-" if j["route"].get("ok") is None else "路由✗"),
                    "工具✓" if j["tools"]["ok"] else "工具✗",
                    "完成✓" if j["task"]["ok"] else "完成✗",
                    "无幻觉" if not j["hallucination"].get("hallucinated") else "幻觉✗",
                ]
                print(f"  [{variant.name}] {i}/{len(todo)} {rec['case_id']} "
                      f"{' '.join(flags)} | 工具 {rec['tool_calls']} | "
                      f"交接 {len(rec['handoffs'])} | token {rec['usage']['total_tokens']} | "
                      f"{rec['wall_ms'] / 1000:.1f}s", flush=True)

    dbguard.clear_active()
    return results
