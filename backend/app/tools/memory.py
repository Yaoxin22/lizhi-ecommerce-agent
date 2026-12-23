"""长期记忆工具（P2）：跨会话记住用户稳定偏好，区别于 checkpoint 里的多轮会话记忆。

分层设计（面试可讲）：
- **会话记忆**（LangGraph checkpointer）：本轮对话上下文，换会话就丢；
- **长期记忆**（user_memory 表）：跨会话的稳定事实，如「鞋码 38」「不要推荐粉色」。

长期记忆的写入是**低风险写操作**，不涉及金额与库存，因此不需要确认卡片；
但仍然只允许写当前登录用户自己的记忆，且只能写白名单里的 key，
防止模型把对话里的任意内容当成事实存进去。
"""

from __future__ import annotations

from datetime import datetime

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from .. import db
from ._common import error, ok, require_user

FMT = "%Y-%m-%d %H:%M:%S"

# 白名单：只有这些 key 能被写入，杜绝模型自由发挥
ALLOWED_KEYS = {
    "鞋码": "常穿鞋码",
    "上装尺码": "常穿上装尺码",
    "下装尺码": "常穿下装尺码",
    "身高": "身高",
    "体重": "体重",
    "偏好颜色": "偏好的颜色",
    "忌口品类": "明确不想要的品类",
    "收货地址偏好": "常用收货地址",
    "沟通偏好": "希望的回复风格",
    "其他备注": "其他稳定偏好",
}

MAX_VALUE_LEN = 100


@tool
def save_user_memory(config: RunnableConfig, key: str, value: str, source: str = "用户自述") -> str:
    """记住一条关于当前用户的稳定偏好（跨会话生效）。

    key 只能取以下之一：鞋码 / 上装尺码 / 下装尺码 / 身高 / 体重 / 偏好颜色 /
    忌口品类 / 收货地址偏好 / 沟通偏好 / 其他备注。
    只在用户**明确陈述**了稳定偏好时调用（如「我平时穿 38 码」「我不要粉色的」）；
    一次性的临时要求（「这次帮我看看大衣」）不要存。
    """
    uid, err = require_user(config)
    if err:
        return err
    key = (key or "").strip()
    value = (value or "").strip()
    if key not in ALLOWED_KEYS:
        return error("KEY_NOT_ALLOWED", f"不支持的记忆类型：{key}",
                     可选类型=sorted(ALLOWED_KEYS))
    if not value:
        return error("EMPTY_VALUE", "记忆内容不能为空")
    if len(value) > MAX_VALUE_LEN:
        return error("VALUE_TOO_LONG", f"记忆内容超过 {MAX_VALUE_LEN} 字上限")

    now = datetime.now().strftime(FMT)
    with db.session() as conn:
        conn.execute(
            "INSERT INTO user_memory(user_id,key,value,source,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(user_id,key) DO UPDATE SET "
            "value=excluded.value, source=excluded.source, updated_at=excluded.updated_at",
            (uid, key, value, source, now, now),
        )
    return ok(已记住=key, 内容=value, 来源=source, 说明="下次会话仍会生效")


@tool
def list_user_memory(config: RunnableConfig) -> str:
    """查询当前用户已记住的长期偏好。

    需要参考用户历史偏好时调用（如推荐商品、建议尺码前）。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        rows = db.query(
            conn,
            "SELECT key, value, source, updated_at FROM user_memory WHERE user_id = ? "
            "ORDER BY updated_at DESC",
            (uid,),
        )
    return ok(
        count=len(rows),
        长期记忆=[{"类型": r["key"], "内容": r["value"], "来源": r["source"],
                 "更新时间": r["updated_at"]} for r in rows],
    )


@tool
def forget_user_memory(config: RunnableConfig, key: str) -> str:
    """删除一条长期记忆。用户说「别记这个」「忘掉我的尺码」时调用。"""
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        cur = conn.execute("DELETE FROM user_memory WHERE user_id = ? AND key = ?",
                           (uid, (key or "").strip()))
    if cur.rowcount == 0:
        return error("MEMORY_NOT_FOUND", f"没有找到类型为「{key}」的记忆")
    return ok(已删除=key)


def load_memory_text(user_id: str) -> str:
    """把长期记忆渲染成提示词片段，供各 Agent 注入。"""
    with db.session() as conn:
        rows = db.query(
            conn,
            "SELECT key, value FROM user_memory WHERE user_id = ? ORDER BY updated_at DESC",
            (user_id,),
        )
    if not rows:
        return ""
    items = "；".join(f"{r['key']}：{r['value']}" for r in rows)
    return f"\n\n## 该用户的长期记忆（跨会话，用户明确陈述过）\n{items}\n参考这些偏好，但不要主动复述给用户。"
