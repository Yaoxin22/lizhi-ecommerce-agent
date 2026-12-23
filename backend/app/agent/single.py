"""P0 单 Agent 基线：create_react_agent + 全量工具 + 会话记忆。

保留它有两个用途：
1. 作为多 Agent 方案的 A/B 对照组（评测阶段跑同一套题对比指标）；
2. 作为多 Agent 出问题时的降级路径。
"""

from __future__ import annotations

import time
from typing import Any, Callable

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.errors import GraphRecursionError
from langgraph.prebuilt import create_react_agent

from .. import config
from ..tools import ALL_TOOLS_WITH_ACTIONS
from .llm import build_llm
from .prompts import build_system_prompt

StepCallback = Callable[[dict[str, Any]], None]


def build_single_agent(user: dict[str, Any] | None = None, tools: list | None = None):
    """构建带会话记忆的 ReAct Agent。user 用于把登录身份写进系统提示词。"""
    system_prompt = build_system_prompt(user)

    def prompt_fn(state: dict[str, Any]) -> list[BaseMessage]:
        return [SystemMessage(content=system_prompt), *state["messages"]]

    return create_react_agent(
        build_llm(),
        tools if tools is not None else ALL_TOOLS_WITH_ACTIONS,
        prompt=prompt_fn,
        checkpointer=MemorySaver(),
    )


def _usage(msg: BaseMessage) -> dict[str, int]:
    meta = getattr(msg, "usage_metadata", None) or {}
    return {
        "input_tokens": int(meta.get("input_tokens", 0) or 0),
        "output_tokens": int(meta.get("output_tokens", 0) or 0),
        "total_tokens": int(meta.get("total_tokens", 0) or 0),
    }


def stream_turn_single(
    agent,
    *,
    user_id: str,
    thread_id: str,
    question: str,
    on_step: StepCallback | None = None,
) -> dict[str, Any]:
    """跑一轮对话，返回 {answer, steps, usage, latency_ms, tool_calls, stopped_reason}。

    on_step 会在每一步（工具调用 / 工具返回 / 最终回答）时回调，用于 CLI 与前端时间线。
    """
    cfg = {
        "configurable": {"thread_id": thread_id, "user_id": user_id},
        # 每个工具往返约消耗 2 步，留出余量后作为硬上限，防止死循环
        "recursion_limit": config.MAX_TOOL_CALLS * 2 + 3,
    }
    steps: list[dict[str, Any]] = []
    usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    answer = ""
    tool_calls = 0
    stopped_reason = "ok"
    started = time.perf_counter()

    def emit(step: dict[str, Any]) -> None:
        steps.append(step)
        if on_step:
            on_step(step)

    try:
        for chunk in agent.stream(
            {"messages": [HumanMessage(content=question)]},
            config=cfg,
            stream_mode="updates",
        ):
            for node, update in chunk.items():
                for msg in (update or {}).get("messages", []):
                    if isinstance(msg, AIMessage):
                        for k, v in _usage(msg).items():
                            usage[k] += v
                        if msg.tool_calls:
                            for call in msg.tool_calls:
                                tool_calls += 1
                                emit({
                                    "type": "tool_call",
                                    "node": node,
                                    "name": call["name"],
                                    "args": call["args"],
                                    "call_id": call.get("id"),
                                })
                        else:
                            answer = msg.content if isinstance(msg.content, str) else str(msg.content)
                            emit({"type": "answer", "node": node, "content": answer})
                    elif isinstance(msg, ToolMessage):
                        emit({
                            "type": "tool_result",
                            "node": node,
                            "name": msg.name,
                            "call_id": msg.tool_call_id,
                            "content": msg.content if isinstance(msg.content, str) else str(msg.content),
                        })
    except GraphRecursionError:
        stopped_reason = "tool_limit_exceeded"
        answer = answer or (
            f"（已超过单次请求工具调用上限 {config.MAX_TOOL_CALLS} 次，已中止）"
        )

    return {
        "question": question,
        "answer": answer,
        "steps": steps,
        "tool_calls": tool_calls,
        "handoffs": 0,
        "usage": usage,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "stopped_reason": stopped_reason,
        "pending": [],
    }
