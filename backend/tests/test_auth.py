"""认证与暴露面的单元测试（客户版改造）。

只测纯函数：密码哈希、会话 token、线程号隔离、事件过滤。
需要数据库的 authenticate / ensure_password_column 由端到端验收覆盖。
"""

import time

import pytest

from app import auth
from app.server import customer_event, customer_result, thread_key


# ---------------------------------------------------------------- 密码

def test_密码哈希与校验():
    h = auth.hash_password("lizhi123")
    assert h.startswith("pbkdf2_sha256$")
    assert auth.verify_password("lizhi123", h)


def test_密码错误_不通过():
    h = auth.hash_password("lizhi123")
    assert not auth.verify_password("lizhi124", h)


def test_空哈希与畸形哈希_不通过():
    assert not auth.verify_password("lizhi123", None)
    assert not auth.verify_password("lizhi123", "")
    assert not auth.verify_password("lizhi123", "md5$1$aa$bb")


def test_相同密码_每次盐不同_哈希不同():
    assert auth.hash_password("same") != auth.hash_password("same")


# ---------------------------------------------------------------- 会话 token

def test_token_往返():
    assert auth.decode_token(auth.issue_token("u_lily")) == "u_lily"


def test_篡改签名_失效():
    token = auth.issue_token("u_lily")
    body, sig = token.split(".", 1)
    assert auth.decode_token(f"{body}.{'a' * len(sig)}") is None
    assert auth.decode_token(f"{body}.{sig[:-1]}{'b' if sig[-1] != 'b' else 'c'}") is None


def test_篡改载荷_失效():
    """改 payload 里的 uid（想冒充别人）但没密钥 → 签名对不上。"""
    import base64
    import json

    token = auth.issue_token("u_lily")
    body, sig = token.split(".", 1)
    payload = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    payload["uid"] = "u_chen"
    forged = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode()
    ).decode().rstrip("=")
    assert auth.decode_token(f"{forged}.{sig}") is None


def test_过期_token_失效():
    assert auth.decode_token(auth.issue_token("u_lily", ttl_hours=-1)) is None


@pytest.mark.parametrize("bad", [None, "", "abc", "a.b.c", "..."])
def test_畸形_token_不抛异常(bad):
    assert auth.decode_token(bad) is None


# ---------------------------------------------------------------- 会话隔离

def test_线程号带用户前缀_不同用户不互通():
    assert thread_key("u_lily", "abc") == "u_lily:abc"
    assert thread_key("u_chen", "abc") != thread_key("u_lily", "abc")


def test_线程号清洗_不能跳出自己的命名空间():
    """客户端传什么都不能造出别人的会话号：冒号会被替换掉。"""
    for raw in ("../../u_chen:x", "u_chen:abc", "a b/c", "x" * 200):
        key = thread_key("u_lily", raw)
        assert key.startswith("u_lily:")
        assert "u_chen:" not in key


def test_空线程号_有默认值():
    assert thread_key("u_lily", "") == "u_lily:default"


# ---------------------------------------------------------------- 事件过滤

@pytest.mark.parametrize("t", [
    "route", "handoff", "tool_call", "tool_result", "agent_done",
    "draft", "verify", "usage", "route_error", "agent_warning",
])
def test_内部事件_客户版一律丢弃(t):
    assert customer_event({"type": t, "reason": "内部理由"}) is None


@pytest.mark.parametrize("t", [
    "answer", "pending_action", "await_confirmation",
    "action_executed", "action_rejected", "action_failed", "gate_done",
])
def test_业务事件_客户版放行(t):
    assert customer_event({"type": t}) is not None


def test_result_脱敏_去掉成本与编排指标():
    raw = {
        "question": "q", "answer": "a",
        "steps": [{"type": "route"}, {"type": "answer"}],
        "tool_calls": 9, "handoffs": 2,
        "usage": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3},
        "latency_ms": 13230, "stopped_reason": "ok", "pending": [],
    }
    out = customer_result(raw)
    assert set(out) == {"question", "answer", "steps", "pending", "stopped_reason"}
    assert [s["type"] for s in out["steps"]] == ["answer"]
    for leaked in ("usage", "tool_calls", "handoffs", "latency_ms"):
        assert leaked not in out


def test_result_保留答复与待确认提案():
    card = {"action_id": "PA1", "impact": {"操作": "取消订单"}}
    out = customer_result({"answer": "已生成待确认卡片", "pending": [card], "steps": []})
    assert out["answer"] == "已生成待确认卡片"
    assert out["pending"] == [card]


# ---------------------------------------------------------------- 确认门

def test_确认门节点_能拿到_config():
    """LangGraph 只在 config 参数的注解是 RunnableConfig / Optional[RunnableConfig]
    （或其字符串形式）时才注入 config。本项目用了 `from __future__ import annotations`，
    注解是字符串——写成 `RunnableConfig | None` 会被静默跳过，节点拿到 None，
    「一次点击只执行一张卡」就会退化成「一次点击执行全部」。
    """
    from langgraph._internal._runnable import RunnableCallable

    from app.agent.multi import confirm_gate

    assert "config" in RunnableCallable(confirm_gate).func_accepts
