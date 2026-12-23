"""身份认证与会话（客户版改造）。

为什么需要这一层：
改造前 `user_id` 完全由客户端提供（请求体 / query），任何人改一下参数就能读到
别人的订单、长期记忆和待确认提案——工具层的归属校验只能防「模型越权」，
防不住「人伪造身份」。所以身份必须由**服务端会话**决定，客户端传来的 user_id 一律忽略。

设计（演示项目，够用且不假装成生产级）：
- 密码：pbkdf2_hmac(sha256, 120k 轮) + 每用户随机盐，存 `users.password_hash`；
- 会话：HMAC-SHA256 签名的 token（payload = user_id + 过期时间），放 HttpOnly cookie，
  前端 JS 读不到，XSS 也拿不走；
- 密钥：`AUTH_SECRET` 未配置时每次启动随机生成 → 重启即失效所有会话。

真实产品会换成 JWT + 刷新令牌 / OAuth，这里刻意保持简单，但**边界是对的**：
身份只来自会话，不来自请求参数。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request, Response

from . import config, db

PBKDF2_ROUNDS = 120_000
_SECRET = config.AUTH_SECRET or secrets.token_hex(32)


# --------------------------------------------------------------------------
# 密码
# --------------------------------------------------------------------------

def hash_password(password: str, salt: str | None = None) -> str:
    """返回 `pbkdf2_sha256$rounds$salt$hash`，salt 为 hex。"""
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ROUNDS
    ).hex()
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt}${digest}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    try:
        algo, rounds, salt, digest = stored.split("$", 3)
        if algo != "pbkdf2_sha256":
            return False
        calc = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt), int(rounds)
        ).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(calc, digest)


# --------------------------------------------------------------------------
# 会话 token
# --------------------------------------------------------------------------

def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _sign(payload: bytes) -> str:
    return _b64e(hmac.new(_SECRET.encode("utf-8"), payload, hashlib.sha256).digest())


def issue_token(user_id: str, ttl_hours: int | None = None) -> str:
    ttl = ttl_hours if ttl_hours is not None else config.SESSION_TTL_HOURS
    payload = json.dumps(
        {"uid": user_id, "exp": int(time.time()) + ttl * 3600},
        separators=(",", ":"),
    ).encode("utf-8")
    return f"{_b64e(payload)}.{_sign(payload)}"


def decode_token(token: str | None) -> str | None:
    """返回 user_id；签名不符 / 已过期 / 格式错误一律返回 None（不抛异常）。"""
    if not token or "." not in token:
        return None
    body, sig = token.split(".", 1)
    try:
        payload = _b64d(body)
    except Exception:
        return None
    if not hmac.compare_digest(_sign(payload), sig):
        return None
    try:
        data = json.loads(payload.decode("utf-8"))
    except Exception:
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    uid = data.get("uid")
    return uid if isinstance(uid, str) and uid else None


# --------------------------------------------------------------------------
# 数据库：password_hash 列 + 演示密码
# --------------------------------------------------------------------------

def ensure_password_column() -> None:
    """幂等迁移：老库里没有 password_hash 就加上，并把演示密码补进空值。

    刻意不要求重建数据库——`data/lizhi.db` 里的订单、售后、记忆都是演示要用的。
    """
    with db.session() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if not cols:
            return  # 表还没建（seed 会建），交给 seed 处理
        if "password_hash" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
        rows = conn.execute(
            "SELECT id FROM users WHERE password_hash IS NULL OR password_hash = ''"
        ).fetchall()
        for r in rows:
            conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (hash_password(config.DEMO_PASSWORD), r["id"]),
            )


def authenticate(user_id: str, password: str) -> dict[str, Any] | None:
    with db.session() as conn:
        user = db.query_one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))
    if user is None:
        return None
    if not verify_password(password, user.get("password_hash")):
        return None
    return user


# --------------------------------------------------------------------------
# FastAPI 依赖
# --------------------------------------------------------------------------

def set_session_cookie(response: Response, user_id: str) -> None:
    response.set_cookie(
        key=config.SESSION_COOKIE,
        value=issue_token(user_id),
        httponly=True,
        samesite="lax",
        max_age=config.SESSION_TTL_HOURS * 3600,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=config.SESSION_COOKIE, path="/")


def optional_user(request: Request) -> dict[str, Any] | None:
    uid = decode_token(request.cookies.get(config.SESSION_COOKIE))
    if not uid:
        return None
    with db.session() as conn:
        return db.query_one(conn, "SELECT * FROM users WHERE id = ?", (uid,))


def current_user(request: Request) -> dict[str, Any]:
    """所有业务接口的统一身份来源。客户端传什么 user_id 都不作数。"""
    user = optional_user(request)
    if user is None:
        raise HTTPException(status_code=401, detail="请先登录")
    return user


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    """对外返回的用户信息：绝不带 password_hash。"""
    return {
        "id": user["id"],
        "name": user["name"],
        "member_level": user.get("member_level", ""),
    }


__all__ = [
    "hash_password", "verify_password", "issue_token", "decode_token",
    "ensure_password_column", "authenticate", "set_session_cookie",
    "clear_session_cookie", "optional_user", "current_user", "public_user",
]
