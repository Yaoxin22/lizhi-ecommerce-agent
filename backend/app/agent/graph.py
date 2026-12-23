"""Agent 编排入口：对外暴露统一的 build_agent / stream_turn / resume_turn。

两种模式：
- mode="single"：P0 的单 Agent（全量工具），作为 A/B 对照基线与降级路径；
- mode="multi" ：P1/P2 的 Supervisor + 四个专家 Agent + 校验节点 + 写操作确认门。
"""

from __future__ import annotations

from typing import Any, Callable

from .multi import build_multi_agent, resume_turn_multi, stream_turn_multi
from .single import build_single_agent, stream_turn_single

StepCallback = Callable[[dict[str, Any]], None]

MODES = ("single", "multi")


def build_agent(user: dict[str, Any] | None = None, mode: str = "multi",
                verify: bool = True):
    if mode not in MODES:
        raise ValueError(f"未知模式 {mode}，可选：{' / '.join(MODES)}")
    if mode == "single":
        return build_single_agent(user)
    return build_multi_agent(user, verify=verify)


def stream_turn(
    agent,
    *,
    user_id: str,
    thread_id: str,
    question: str,
    on_step: StepCallback | None = None,
    mode: str = "multi",
) -> dict[str, Any]:
    if mode == "single":
        return stream_turn_single(
            agent, user_id=user_id, thread_id=thread_id,
            question=question, on_step=on_step,
        )
    return stream_turn_multi(
        agent, user_id=user_id, thread_id=thread_id,
        question=question, on_step=on_step,
    )


def resume_turn(
    agent,
    *,
    user_id: str,
    thread_id: str,
    approved: bool,
    question: str = "",
    on_step: StepCallback | None = None,
    mode: str = "multi",
    action_id: str | None = None,
) -> dict[str, Any]:
    """写操作确认门恢复执行。单 Agent 模式没有确认门，直接返回提示。

    action_id：用户点的是哪一张确认卡。传了就只决议这一张（客户版），
    不传则沿用旧语义，逐张处理会话内全部 pending 提案（评测与 CLI）。
    """
    if mode == "single":
        return {
            "question": question,
            "answer": "（单 Agent 基线不支持写操作确认门，请使用 --mode multi）",
            "steps": [], "tool_calls": 0, "handoffs": 0,
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            "latency_ms": 0, "stopped_reason": "unsupported", "pending": [],
        }
    return resume_turn_multi(
        agent, user_id=user_id, thread_id=thread_id, approved=approved,
        question=question, on_step=on_step, action_id=action_id,
    )


__all__ = ["build_agent", "stream_turn", "resume_turn", "MODES"]
