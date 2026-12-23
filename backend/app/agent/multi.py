"""P1/P2 多 Agent 编排：Supervisor + 四个专家 Agent + 校验节点 + 写操作确认门。

状态图结构：

    START → supervisor ──(FINISH)──→ verify ──(通过)──→ confirm_gate → END
                 │  ↑                    │
                 │  └────(重写一次)───────┘
                 └─────→ specialist（售前导购 / 售后处理 / 物流追踪 / 主动推荐）

- supervisor：结构化输出做分派 / 交接 / 汇总 / 兜底，自身不持有业务工具；
- specialist：本域 prompt + 本域工具子集 + 内部 ReAct 循环；
- verify：确定性规则校验（金额溯源 / 政策出处 / 越权泄露 / 写操作措辞），
  不通过就把原因回灌给 supervisor 重写一次；
- confirm_gate：写操作的人工确认门。存在待确认提案时用 LangGraph interrupt()
  挂起整张图，等用户确认 / 拒绝后再恢复执行——这是唯一能改业务数据的路径。

跨 Agent 只传「结论」不传工具原始轨迹；工具返回只作为校验用的证据留存。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Optional

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from langgraph.config import get_stream_writer
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import create_react_agent
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field
from typing_extensions import Annotated, Literal, TypedDict

from .. import actions, config, db
from ..tools import TOOLS_BY_DOMAIN
from ..tools.memory import load_memory_text
from .llm import build_llm
from .prompts import (
    SUPERVISOR_FALLBACK_ANSWER,
    build_specialist_prompt,
    build_supervisor_prompt,
    format_findings,
)
from .verify import format_issues, verify_answer

StepCallback = Callable[[dict[str, Any]], None]

AGENT_NAMES = list(TOOLS_BY_DOMAIN.keys())
RouteLiteral = Literal["售前导购", "售后处理", "物流追踪", "主动推荐", "FINISH"]

HISTORY_WINDOW = 6        # 单轮最多保留多少条外层历史消息
EVIDENCE_CHARS = 3000     # 单条工具返回作为证据时保留的字符数
MAX_VERIFY_RETRY = 1      # 校验失败最多让 Supervisor 重写几次


class RouteDecision(BaseModel):
    """Supervisor 的结构化路由决策。"""

    next_agent: RouteLiteral = Field(
        description="下一个要执行的专家 Agent 名称；信息已足够时填 FINISH"
    )
    task: str = Field(
        default="",
        description="交给专家 Agent 的具体任务说明，含用户原话、订单号、商品名等已知线索；FINISH 时留空",
    )
    reason: str = Field(description="一句话说明为什么这样路由")
    answer: str = Field(
        default="",
        description="next_agent=FINISH 时给用户的最终回复；否则留空",
    )


class Finding(TypedDict):
    agent: str
    task: str
    conclusion: str
    tools_used: list[str]


class MultiAgentState(TypedDict):
    """外层状态：保留用户问、最终答、专家结论、校验证据，不保留专家内部工具轨迹。"""

    messages: Annotated[list[BaseMessage], lambda a, b: a + b]
    user_id: str
    thread_id: str
    turn_started_at: str
    question: str
    findings: list[Finding]
    evidence: list[str]
    pending_actions: list[dict]
    execution_results: list[dict]
    handoffs: int
    pending_agent: str
    pending_task: str
    verify_issues: list[dict]
    verify_count: int
    answer: str


def _history_text(messages: list[BaseMessage], limit: int = HISTORY_WINDOW) -> str:
    """把外层会话历史渲染成文本（只含用户问与最终答）。"""
    picked = [m for m in messages if isinstance(m, (HumanMessage, AIMessage))][-limit:]
    if not picked:
        return "（无历史，本轮为首次提问）"
    lines: list[str] = []
    for m in picked:
        role = "用户" if isinstance(m, HumanMessage) else "小栗"
        content = m.content if isinstance(m.content, str) else str(m.content)
        lines.append(f"{role}：{content.strip()[:400]}")
    return "\n".join(lines)


def _emit(event: dict[str, Any]) -> None:
    """向 LangGraph custom stream 抛一个步骤事件（失败不影响主流程）。"""
    try:
        writer = get_stream_writer()
        if writer is not None:
            writer(event)
    except Exception:
        pass


def _user_order_nos(user_id: str) -> set[str]:
    with db.session() as conn:
        rows = db.query(conn, "SELECT order_no FROM orders WHERE user_id = ?", (user_id,))
    return {r["order_no"] for r in rows}


# --------------------------------------------------------------------------
# Supervisor 节点
# --------------------------------------------------------------------------

def make_supervisor_node(user: dict[str, Any] | None, memory: str = ""):
    system_prompt = build_supervisor_prompt(user, memory)
    # include_raw=True 让我们能拿到原始 AIMessage，从而统计 Supervisor 自身的 token 消耗
    router = build_llm(temperature=0.0).with_structured_output(RouteDecision, include_raw=True)

    def supervisor(state: MultiAgentState) -> dict[str, Any]:
        findings = state.get("findings") or []
        handoffs = int(state.get("handoffs") or 0)
        history = _history_text(state.get("messages") or [])
        question = state.get("question") or ""
        issues = state.get("verify_issues") or []

        limit_note = ""
        if handoffs >= config.MAX_HANDOFFS:
            limit_note = (
                f"\n\n【强制约束】已交接 {handoffs} 次，达到上限 {config.MAX_HANDOFFS}。"
                "本轮必须 FINISH，用现有结论给用户回复；信息不足就说明并建议转人工。"
            )

        fix_note = ""
        if issues:
            fix_note = (
                "\n\n## 上一版答复未通过校验，请修正后重新给出\n"
                f"{format_issues(issues)}\n"
                "修正要求：\n"
                "1. 金额只用专家结论里**原样出现**的数字；无法溯源的金额必须从答复中删除，"
                "改写成「差价需另行试算」这类不带数字的表述，不要自己重新计算。\n"
                "2. 涉及政策判断必须写《政策名》出处，没有依据的判断直接删掉。\n"
                "3. 不要出现不属于该用户的订单号。\n"
                "4. 存在待确认提案时不得声称已执行。"
            )

        prompt = (
            f"## 会话历史\n{history}\n\n"
            f"## 本轮用户问题\n{question}\n\n"
            f"## 专家 Agent 已给出的结论\n{format_findings(findings)}{limit_note}{fix_note}\n\n"
            "请给出路由决策。"
        )

        decision: RouteDecision | None = None
        try:
            result = router.invoke(
                [SystemMessage(content=system_prompt), HumanMessage(content=prompt)]
            )
            raw = result.get("raw") if isinstance(result, dict) else None
            decision = result.get("parsed") if isinstance(result, dict) else result
            meta = getattr(raw, "usage_metadata", None) or {}
            if meta:
                _emit({
                    "type": "usage",
                    "input_tokens": int(meta.get("input_tokens", 0) or 0),
                    "output_tokens": int(meta.get("output_tokens", 0) or 0),
                    "total_tokens": int(meta.get("total_tokens", 0) or 0),
                })
        except Exception as exc:  # 结构化输出失败时的兜底：直接结束，避免整轮挂掉
            _emit({
                "type": "route_error",
                "node": "supervisor",
                "error": f"{type(exc).__name__}: {exc}",
            })

        if decision is None:
            return _draft(state, SUPERVISOR_FALLBACK_ANSWER, "路由失败，兜底转人工")

        _emit({
            "type": "route",
            "node": "supervisor",
            "next": decision.next_agent,
            "task": decision.task,
            "reason": decision.reason,
            "handoffs": handoffs,
        })

        # 校验重写阶段：只允许改写答复，不允许再派专家（避免无限烧 token）
        if issues:
            answer = (decision.answer or "").strip() or SUPERVISOR_FALLBACK_ANSWER
            return _draft(state, answer, f"按校验意见重写：{decision.reason}")

        if decision.next_agent == "FINISH" or handoffs >= config.MAX_HANDOFFS:
            answer = (decision.answer or "").strip() or SUPERVISOR_FALLBACK_ANSWER
            return _draft(state, answer, decision.reason)

        if decision.next_agent not in AGENT_NAMES:
            return _draft(state, SUPERVISOR_FALLBACK_ANSWER,
                          f"未知 Agent：{decision.next_agent}")

        return {
            "handoffs": handoffs + 1,
            "pending_agent": decision.next_agent,
            "pending_task": decision.task or question,
            "verify_issues": [],
        }

    return supervisor


def _draft(state: MultiAgentState, answer: str, reason: str) -> dict[str, Any]:
    """Supervisor 给出答复草稿，交给校验节点。"""
    _emit({
        "type": "draft",
        "node": "supervisor",
        "content": answer,
        "reason": reason,
        "handoffs": int(state.get("handoffs") or 0),
    })
    return {
        "answer": answer,
        "pending_agent": "",
        "pending_task": "",
        "messages": [AIMessage(content=answer)],
    }


# --------------------------------------------------------------------------
# 专家 Agent 节点
# --------------------------------------------------------------------------

def make_specialist_node(domain: str, user: dict[str, Any] | None, memory: str = ""):
    """构建某个领域专家：独立 prompt + 本域工具子集 + 内部 ReAct 循环。"""
    system_prompt = build_specialist_prompt(domain, user, memory)
    tools = TOOLS_BY_DOMAIN[domain]

    def prompt_fn(state: dict[str, Any]) -> list[BaseMessage]:
        return [SystemMessage(content=system_prompt), *state["messages"]]

    inner_agent = create_react_agent(build_llm(temperature=0.0), tools, prompt=prompt_fn)

    def specialist(state: MultiAgentState) -> dict[str, Any]:
        question = state.get("question") or ""
        task = state.get("pending_task") or question
        findings = state.get("findings") or []
        history = _history_text(state.get("messages") or [], limit=4)
        user_id = state.get("user_id") or ""
        thread_id = state.get("thread_id") or ""

        brief = (
            f"## 用户本轮问题\n{question}\n\n"
            f"## Supervisor 交给你的任务\n{task}\n\n"
            f"## 会话历史（供参考）\n{history}\n\n"
            f"## 其他专家已给出的结论\n{format_findings(findings)}\n\n"
            "请用工具查证后，按「结论 / 关键数据 / 依据 / 遗留问题」四段输出。"
        )

        _emit({"type": "handoff", "node": "supervisor", "to": domain, "task": task})

        conclusion = ""
        tools_used: list[str] = []
        evidence: list[str] = list(state.get("evidence") or [])
        inner_cfg = {
            "configurable": {"user_id": user_id, "thread_id": thread_id},
            "recursion_limit": config.MAX_SPECIALIST_TOOL_CALLS * 2 + 3,
        }

        try:
            for chunk in inner_agent.stream(
                {"messages": [HumanMessage(content=brief)]},
                config=inner_cfg,
                stream_mode="updates",
            ):
                for _node, update in chunk.items():
                    for msg in (update or {}).get("messages", []):
                        if isinstance(msg, AIMessage):
                            meta = getattr(msg, "usage_metadata", None) or {}
                            if meta:
                                _emit({
                                    "type": "usage",
                                    "input_tokens": int(meta.get("input_tokens", 0) or 0),
                                    "output_tokens": int(meta.get("output_tokens", 0) or 0),
                                    "total_tokens": int(meta.get("total_tokens", 0) or 0),
                                })
                            if msg.tool_calls:
                                for call in msg.tool_calls:
                                    tools_used.append(call["name"])
                                    _emit({
                                        "type": "tool_call",
                                        "node": domain,
                                        "name": call["name"],
                                        "args": call["args"],
                                        "call_id": call.get("id"),
                                    })
                            else:
                                text = msg.content if isinstance(msg.content, str) else str(msg.content)
                                if text.strip():
                                    conclusion = text
                        elif isinstance(msg, ToolMessage):
                            content = msg.content if isinstance(msg.content, str) else str(msg.content)
                            evidence.append(f"[{msg.name}] {content[:EVIDENCE_CHARS]}")
                            _emit({
                                "type": "tool_result",
                                "node": domain,
                                "name": msg.name,
                                "call_id": msg.tool_call_id,
                                "content": content,
                            })
        except GraphRecursionError:
            conclusion = conclusion or (
                f"（{domain} 工具调用达到上限 {config.MAX_SPECIALIST_TOOL_CALLS} 次仍未得出结论）"
            )
            _emit({"type": "agent_warning", "node": domain, "error": "tool_limit_exceeded"})
        except Exception as exc:
            conclusion = conclusion or f"（{domain} 执行异常：{type(exc).__name__}: {exc}）"
            _emit({"type": "agent_warning", "node": domain, "error": f"{type(exc).__name__}: {exc}"})

        conclusion = (conclusion or "").strip() or f"（{domain} 未给出结论）"

        # 写操作提案落库后，从库里捞出来挂到外层状态，供校验与确认门使用
        turn_started = state.get("turn_started_at") or ""
        pending = [a for a in actions.list_actions_since(user_id, thread_id, turn_started)
                   if a["status"] == "pending"] if user_id else []

        _emit({
            "type": "agent_done",
            "node": domain,
            "conclusion": conclusion,
            "tools_used": tools_used,
        })
        for p in pending:
            _emit({
                "type": "pending_action",
                "node": domain,
                "action_id": p["id"],
                "action_type": p["action_type"],
                "impact": p["impact"],
            })

        return {
            "evidence": evidence,
            "pending_actions": pending,
            "findings": findings + [{
                "agent": domain,
                "task": task,
                "conclusion": conclusion,
                "tools_used": tools_used,
            }],
        }

    return specialist


# --------------------------------------------------------------------------
# 校验节点
# --------------------------------------------------------------------------

def verify_node(state: MultiAgentState) -> dict[str, Any]:
    answer = state.get("answer") or ""
    evidence = "\n".join(state.get("evidence") or [])
    user_id = state.get("user_id") or ""
    pending = state.get("pending_actions") or []
    count = int(state.get("verify_count") or 0)

    issues = verify_answer(
        answer=answer,
        evidence=evidence,
        user_order_nos=_user_order_nos(user_id) if user_id else set(),
        has_pending_actions=bool(pending),
        tools_used=[t for f in (state.get("findings") or []) for t in (f.get("tools_used") or [])],
        question=state.get("question") or "",
    )

    if issues:
        _emit({
            "type": "verify",
            "passed": False,
            "attempt": count + 1,
            "issues": issues,
        })
        if count < MAX_VERIFY_RETRY:
            # 回到 Supervisor 重写；answer 置空让条件边重新分派
            return {
                "verify_issues": issues,
                "verify_count": count + 1,
                "answer": "",
                "messages": [],
            }
        # 重写仍不通过：降级为保守答复，绝不把可疑内容放给用户
        _emit({"type": "verify", "passed": False, "attempt": count + 1,
               "issues": issues, "fallback": True})
        _emit({"type": "answer", "node": "verify", "content": SUPERVISOR_FALLBACK_ANSWER})
        return {
            "verify_issues": issues,
            "verify_count": count + 1,
            "answer": SUPERVISOR_FALLBACK_ANSWER,
        }

    _emit({"type": "verify", "passed": True, "attempt": count + 1, "issues": []})
    return {"verify_issues": [], "verify_count": count + 1}


# --------------------------------------------------------------------------
# 写操作确认门（human-in-the-loop）
# --------------------------------------------------------------------------

def verify_passthrough(state: MultiAgentState) -> dict[str, Any]:
    """A/B 对照用的透传节点：等价于「把校验节点关掉」，Supervisor 的草稿原样放行。

    保留节点而不是改图结构，是为了让两个变体的执行路径完全一致，
    唯一差异只有「有没有跑确定性校验」这一项，指标差异才可信。
    """
    _emit({"type": "verify", "passed": True, "skipped": True,
           "attempt": 0, "issues": []})
    return {"verify_issues": [], "verify_count": 0}


def confirm_gate(state: MultiAgentState, config: Optional[RunnableConfig] = None) -> dict[str, Any]:
    """存在待确认提案时用 interrupt() 挂起，等用户确认 / 拒绝。

    每次只处理一个提案：恢复后节点从头重跑，重新查库，
    已决的提案不再是 pending，自然进入下一个或结束。
    汇总结果从数据库读取（而不是节点内存），因为中断恢复会重跑节点。

    **范围**：默认处理会话内**全部** pending 提案，而不只本轮新建的——
    否则上一轮遗留的卡片会永远卡在库里，用户界面上看不到也点不了。
    但汇总只报本轮**决议**的提案（list_resolved_since），避免把历史操作再报一遍。

    **一次点击 = 一个动作**（客户版）：`config.configurable` 里带
    `target_action_id` + `target_approved` 时，用户点哪张、点的是确认还是拒绝
    已经随请求到了，**不需要再挂起等一次**，直接决议这一张，其余提案保持 pending。
    目标必须从 config 读而不是节点局部变量——中断恢复时节点会从头重跑，局部变量会丢。
    """
    user_id = state.get("user_id") or ""
    thread_id = state.get("thread_id") or ""
    turn_started = state.get("turn_started_at") or ""

    cfg = (config or {}).get("configurable") or {}
    target_id: str | None = cfg.get("target_action_id") or None
    pre_approved = cfg.get("target_approved")

    # ---- 客户版：决定已随请求到达，直接执行，不再 interrupt ----
    if target_id and pre_approved is not None:
        pending = actions.list_pending(user_id, thread_id) if user_id else []
        act = next((p for p in pending if p["id"] == target_id), None)
        if act is not None:
            try:
                if pre_approved:
                    actions.confirm(act["id"], user_id)
                else:
                    actions.reject(act["id"], user_id)
            except actions.ActionError as exc:
                _emit({"type": "action_failed", "action_id": act["id"],
                       "approved": bool(pre_approved), "error": exc.to_dict()})
        return _finish_gate(user_id, thread_id, turn_started)

    # ---- 原有语义：挂起等用户决定（评测 / CLI / 调试台）----
    while True:
        pending = actions.list_pending(user_id, thread_id) if user_id else []
        if not pending:
            break

        act = pending[0]
        _emit({
            "type": "await_confirmation",
            "action_id": act["id"],
            "action_type": act["action_type"],
            "impact": act["impact"],
        })

        decision = interrupt({
            "action_id": act["id"],
            "action_type": act["action_type"],
            "impact": act["impact"],
        })
        approved = bool(decision.get("approved")) if isinstance(decision, dict) else bool(decision)

        try:
            if approved:
                actions.confirm(act["id"], user_id)
            else:
                actions.reject(act["id"], user_id)
        except actions.ActionError as exc:
            _emit({"type": "action_failed", "action_id": act["id"],
                   "approved": approved, "error": exc.to_dict()})

    return _finish_gate(user_id, thread_id, turn_started)


def _finish_gate(user_id: str, thread_id: str, turn_started: str) -> dict[str, Any]:
    """汇总本轮决议并抛事件。刻意从数据库读：中断恢复会重跑节点，节点内存不可靠。"""
    rows = actions.list_resolved_since(user_id, thread_id, turn_started) if user_id else []
    records = _collect_results(rows)
    for r in records:
        _emit(r)
    summary = _summarize_results(records)
    _emit({"type": "gate_done", "executed": [r["action_id"] for r in records]})
    if summary:
        _emit({"type": "answer", "node": "confirm_gate", "content": summary})
    return {"execution_results": records, "answer": summary}


def _collect_results(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把本轮已决提案转成统一结构，供事件与答复汇总使用。"""
    out: list[dict[str, Any]] = []
    for r in rows:
        status = r["status"]
        record: dict[str, Any] = {
            "action_id": r["id"],
            "action_type": r["action_type"],
            "approved": status == "confirmed",
        }
        if status == "confirmed":
            record["type"] = "action_executed"
            record["result"] = r.get("result")
        elif status == "rejected":
            record["type"] = "action_rejected"
            record["result"] = r.get("result")
        else:
            record["type"] = "action_failed"
            record["error"] = (r.get("result") or {}).get("error") or {"message": "执行失败"}
        out.append(record)
    return out


def _summarize_results(records: list[dict[str, Any]]) -> str:
    """把确认门的执行结果写成给用户看的最终答复。"""
    if not records:
        return ""
    lines: list[str] = []
    for r in records:
        if r.get("type") == "action_failed":
            err = r.get("error") or {}
            lines.append(f"操作未能执行：{err.get('message')}（{err.get('code')}）。订单未发生任何变更。")
        elif r.get("approved"):
            res = r.get("result") or {}
            receipt = res.get("回执") or ""
            if res.get("售后单号"):
                lines.append(
                    f"已提交{res.get('类型')}申请，售后单号 {res['售后单号']}，"
                    f"金额 {res.get('金额')} 元。{receipt}"
                )
            elif res.get("状态") == "已取消":
                lines.append(
                    f"订单 {res.get('订单号')} 已取消，退款 {res.get('退款金额')} 元。{receipt}"
                )
            elif res.get("新地址"):
                addr = res["新地址"]
                lines.append(
                    f"订单 {res.get('订单号')} 收货地址已改为：{addr.get('省市区')} "
                    f"{addr.get('详细地址')}（收件人 {addr.get('收件人')}）。{receipt}"
                )
            else:
                lines.append(f"操作已执行。{receipt}")
        else:
            lines.append("已按您的要求取消本次操作，订单未发生任何变更。")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# 图构建
# --------------------------------------------------------------------------

def build_multi_agent(user: dict[str, Any] | None = None, verify: bool = True):
    """构建 Supervisor + 专家 Agent + 校验 + 确认门状态图（带会话记忆）。

    verify=False 时用透传节点替换校验节点，仅供评测做「有无校验」A/B 对比。
    """
    memory = load_memory_text((user or {}).get("id")) if user else ""

    graph = StateGraph(MultiAgentState)
    graph.add_node("supervisor", make_supervisor_node(user, memory))
    for domain in AGENT_NAMES:
        graph.add_node(domain, make_specialist_node(domain, user, memory))
    graph.add_node("verify", verify_node if verify else verify_passthrough)
    graph.add_node("confirm_gate", confirm_gate)

    graph.add_edge(START, "supervisor")

    def after_supervisor(state: MultiAgentState) -> str:
        if state.get("answer"):
            return "verify"
        return state.get("pending_agent") or "supervisor"

    graph.add_conditional_edges(
        "supervisor",
        after_supervisor,
        {**{d: d for d in AGENT_NAMES}, "supervisor": "supervisor", "verify": "verify"},
    )
    for domain in AGENT_NAMES:
        graph.add_edge(domain, "supervisor")

    # 校验不通过且还有重试机会 → 回 Supervisor 重写（answer 已被置空）
    graph.add_conditional_edges(
        "verify",
        lambda s: "supervisor" if (s.get("verify_issues") and not s.get("answer")) else "confirm_gate",
        {"supervisor": "supervisor", "confirm_gate": "confirm_gate"},
    )
    graph.add_edge("confirm_gate", END)

    return graph.compile(checkpointer=MemorySaver())


# --------------------------------------------------------------------------
# 对外接口
# --------------------------------------------------------------------------

def _initial_state(user_id: str, thread_id: str, question: str) -> dict[str, Any]:
    return {
        "messages": [HumanMessage(content=question)],
        "user_id": user_id,
        "thread_id": thread_id,
        "turn_started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "question": question,
        "findings": [],
        "evidence": [],
        "pending_actions": [],
        "execution_results": [],
        "handoffs": 0,
        "pending_agent": "",
        "pending_task": "",
        "verify_issues": [],
        "verify_count": 0,
        "answer": "",
    }


def _run_stream(agent, stream_input: Any, cfg: dict, on_step: StepCallback | None) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    answer = ""
    tool_calls = 0
    handoffs = 0
    interrupts: list[dict] = []

    def emit(step: dict[str, Any]) -> None:
        steps.append(step)
        if on_step:
            on_step(step)

    for mode, chunk in agent.stream(stream_input, config=cfg, stream_mode=["custom", "updates"]):
        if mode == "custom":
            if not isinstance(chunk, dict):
                continue
            kind = chunk.get("type")
            if kind == "usage":
                for k in usage:
                    usage[k] += int(chunk.get(k, 0) or 0)
                continue
            if kind == "tool_call":
                tool_calls += 1
            elif kind == "handoff":
                handoffs += 1
            elif kind == "draft":
                answer = chunk.get("content") or ""
            elif kind == "answer":
                answer = chunk.get("content") or answer
            emit(chunk)
        elif mode == "updates" and isinstance(chunk, dict) and "__interrupt__" in chunk:
            for it in chunk["__interrupt__"]:
                value = getattr(it, "value", it)
                interrupts.append(value if isinstance(value, dict) else {"raw": str(value)})

    return {
        "steps": steps,
        "usage": usage,
        "answer": answer,
        "tool_calls": tool_calls,
        "handoffs": handoffs,
        "interrupts": interrupts,
    }


def _pack(question: str, r: dict, started: float, stopped_reason: str) -> dict[str, Any]:
    answer = r["answer"]
    if not answer:
        answer = SUPERVISOR_FALLBACK_ANSWER
        if stopped_reason == "ok":
            stopped_reason = "no_answer"
    return {
        "question": question,
        "answer": answer,
        "steps": r["steps"],
        "tool_calls": r["tool_calls"],
        "handoffs": r["handoffs"],
        "usage": r["usage"],
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "stopped_reason": stopped_reason,
        "pending": r["interrupts"],
    }


def stream_turn_multi(
    agent,
    *,
    user_id: str,
    thread_id: str,
    question: str,
    on_step: StepCallback | None = None,
) -> dict[str, Any]:
    """跑一轮多 Agent 对话。遇到写操作确认门时返回 stopped_reason='awaiting_confirmation'。"""
    cfg = {
        "configurable": {"thread_id": thread_id, "user_id": user_id},
        "recursion_limit": (config.MAX_HANDOFFS + MAX_VERIFY_RETRY + 2) * 4 + 8,
    }
    started = time.perf_counter()
    try:
        r = _run_stream(agent, _initial_state(user_id, thread_id, question), cfg, on_step)
        reason = "awaiting_confirmation" if r["interrupts"] else "ok"
    except GraphRecursionError:
        return {
            "question": question, "answer": f"（已超过交接上限 {config.MAX_HANDOFFS} 次，已中止）",
            "steps": [], "tool_calls": 0, "handoffs": 0,
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "stopped_reason": "handoff_limit_exceeded", "pending": [],
        }
    return _pack(question, r, started, reason)


def _targeted_input(agent, cfg: dict, user_id: str, thread_id: str,
                    approved: bool, action_id: str):
    """客户版点某一张卡时的图输入。

    - 图正挂在确认门（本轮刚生成提案）→ 恢复中断，节点重跑后按 config 里的决定直接执行；
    - 图已经跑完（上一张卡处理完、还有遗留提案）→ 没有中断可恢复，直接跳到确认门。
    """
    try:
        snap = agent.get_state(cfg)
        tasks = getattr(snap, "tasks", ()) or ()
        has_interrupt = any(getattr(t, "interrupts", ()) for t in tasks)
    except Exception:
        has_interrupt = True  # 拿不到状态就按「有中断」处理，行为与旧版一致

    if has_interrupt:
        return Command(resume={"approved": approved, "action_id": action_id})
    return Command(goto="confirm_gate", update={
        "user_id": user_id,
        "thread_id": thread_id,
        "turn_started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    })


def resume_turn_multi(
    agent,
    *,
    user_id: str,
    thread_id: str,
    approved: bool,
    question: str = "",
    on_step: StepCallback | None = None,
    action_id: str | None = None,
) -> dict[str, Any]:
    """用户对确认卡片作出决定后恢复执行。

    action_id：用户点的是**哪一张**卡。传了就只决议这一张（客户版必须，
    否则一次点击会把会话里所有待确认提案一起执行）；不传则沿用旧行为，
    逐张处理会话内全部 pending 提案（评测与 CLI 依赖这个语义）。
    """
    cfg = {
        "configurable": {"thread_id": thread_id, "user_id": user_id},
        "recursion_limit": 40,
    }
    if action_id:
        # 节点重跑时靠它知道该决议哪一张、以及用户点的是确认还是拒绝（见 confirm_gate）
        cfg["configurable"]["target_action_id"] = action_id
        cfg["configurable"]["target_approved"] = bool(approved)
        stream_input: Any = _targeted_input(agent, cfg, user_id, thread_id, approved, action_id)
    else:
        stream_input = Command(resume={"approved": approved})

    started = time.perf_counter()
    r = _run_stream(agent, stream_input, cfg, on_step)
    reason = "awaiting_confirmation" if r["interrupts"] else "resumed"
    return _pack(question, r, started, reason)
