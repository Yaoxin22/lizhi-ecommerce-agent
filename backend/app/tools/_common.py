"""工具层公共部分：上下文注入、返回格式、权限校验。

安全设计要点：
- user_id 由会话上下文注入（config.configurable），**不是模型可填的参数**，
  模型无论怎么写参数都无法越权查到别人的订单；
- 订单类工具一律先做归属校验，校验失败不返回任何订单字段。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.runnables import RunnableConfig

from .. import db


def dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def ok(**payload: Any) -> str:
    return dumps(payload)


def error(code: str, message: str, **extra: Any) -> str:
    return dumps({"error": {"code": code, "message": message, **extra}})


def current_user_id(config: RunnableConfig | None) -> str | None:
    cfg = (config or {}).get("configurable") or {}
    uid = cfg.get("user_id")
    return uid if isinstance(uid, str) and uid else None


def current_thread_id(config: RunnableConfig | None) -> str | None:
    """会话 ID：写操作提案要挂在会话上，方便前端按会话展示待确认卡片。"""
    cfg = (config or {}).get("configurable") or {}
    tid = cfg.get("thread_id")
    return tid if isinstance(tid, str) and tid else None


def require_user(config: RunnableConfig | None) -> tuple[str | None, str | None]:
    """返回 (user_id, error_json)。没有登录上下文时返回错误串。"""
    uid = current_user_id(config)
    if not uid:
        return None, error(
            "NO_USER_CONTEXT",
            "当前会话未绑定登录用户，无法查询任何个人数据",
        )
    return uid, None


def load_user(conn, user_id: str) -> dict[str, Any] | None:
    return db.query_one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))


def get_order_for_user(conn, order_no: str, user_id: str) -> tuple[dict | None, str | None]:
    """按订单号取订单并做归属校验。返回 (order, error_json)。"""
    order = db.query_one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no.strip(),))
    if order is None:
        return None, error(
            "ORDER_NOT_FOUND",
            f"未找到订单号 {order_no}，请确认订单号是否正确（订单号形如 LZ20261220001）",
        )
    if order["user_id"] != user_id:
        return None, error(
            "FORBIDDEN",
            "只能查询您当前登录账号下的订单，无法查看其他账号的订单",
        )
    return order, None


def get_order_items(conn, order_id: str) -> list[dict[str, Any]]:
    return db.query(conn, "SELECT * FROM order_items WHERE order_id = ?", (order_id,))


def latest_trace(conn, order_id: str) -> dict[str, Any] | None:
    return db.query_one(
        conn,
        "SELECT * FROM logistics_traces WHERE order_id = ? ORDER BY time DESC LIMIT 1",
        (order_id,),
    )
