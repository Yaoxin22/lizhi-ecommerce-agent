"""评测专用数据库隔离层。

为什么评测不能直接用演示库：
1. 写操作类用例（取消订单 / 改地址 / 提交售后）会真的改数据，跑完评测演示库就废了；
2. 用例之间必须互不影响——A 用例取消了订单，B 用例再问「这单什么状态」答案就变了；
3. 三个变体（single / multi / multi_noverify）要跑同一套题，必须每次从同一份初始数据出发。

做法：
- 评测启动时用 `seed.build()` 生成一份**快照库**（数据与演示库完全同源，随机种子固定）；
- 每条用例开跑前把快照整文件复制覆盖到评测库——比重新 seed 快两个数量级，
  而且保证「每条用例看到的初始世界完全一致」。

**为什么不能用线程私有路径**：LangGraph 的节点函数跑在线程池里，
工具层 `db.session()` 是在**另一个线程**被调用的，threading.local 传不过去
（第一版就是这么写的，结果写操作全落到了演示库上）。
所以这里用**进程级全局**的「当前库」，并且顺手把 `config.DB_PATH` 一起改掉，
双保险：即使有代码绕过了 `db.connect`，也不会碰到演示库。

代价是评测只能单进程串行跑用例（并发会互相覆盖当前库）。
80 条 × 3 变体串行约 40–60 分钟，可接受；真要并发得上多进程（每个进程一个库）。
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .. import config, db

EVAL_DIR = config.DATA_DIR / "eval"
SNAPSHOT = EVAL_DIR / "snapshot.db"
ACTIVE_DB = EVAL_DIR / "active.db"

_lock = threading.Lock()
_active: Path | None = None
_orig_connect = db.connect
_installed = False


def _connect() -> sqlite3.Connection:
    """把 db.connect 换成「优先用评测当前库」的版本。"""
    path = _active
    if path is None:
        return _orig_connect()
    config.ensure_dirs()
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def install() -> None:
    global _installed
    if not _installed:
        db.connect = _connect  # type: ignore[assignment]
        _installed = True


def set_active(path: Path | None) -> None:
    """切换评测当前库。path=None 表示恢复成演示库（评测结束后调用）。"""
    global _active
    install()
    with _lock:
        _active = path
        config.DB_PATH = path if path is not None else (config.DATA_DIR / "lizhi.db")


def current_db() -> Path | None:
    return _active


def assert_isolated() -> None:
    """跑用例前的安全断言：当前库绝不能是演示库。"""
    demo = config.DATA_DIR / "lizhi.db"
    if _active is None or Path(_active).resolve() == demo.resolve():
        raise RuntimeError(
            "评测当前库未隔离到评测库，拒绝执行（否则会污染演示库）")


def build_snapshot(force: bool = False) -> Path:
    """生成评测快照库。已存在且未 force 时直接复用。"""
    install()
    EVAL_DIR.mkdir(parents=True, exist_ok=True)
    if SNAPSHOT.exists() and not force:
        return SNAPSHOT

    from .. import seed  # 延迟导入：seed 模块在 import 时会固定 NOW

    if SNAPSHOT.exists():
        SNAPSHOT.unlink()
    set_active(SNAPSHOT)
    try:
        seed.build(reset=True, verbose=False)
    finally:
        set_active(None)
    return SNAPSHOT


def reset_case_db() -> Path:
    """把评测库还原成快照状态，并把它设为当前库（每条用例开跑前调用）。"""
    if not SNAPSHOT.exists():
        raise RuntimeError("快照库不存在，先调用 build_snapshot()")
    shutil.copyfile(SNAPSHOT, ACTIVE_DB)
    set_active(ACTIVE_DB)
    assert_isolated()
    return ACTIVE_DB


def clear_active() -> None:
    set_active(None)


# --------------------------------------------------------------------------
# 状态指纹：用于「不该改数据」的用例做前后比对
# --------------------------------------------------------------------------

def business_state() -> dict[str, Any]:
    """业务数据指纹（不含 pending_actions——提案本身不算改业务数据）。"""
    with db.session() as conn:
        return {
            "orders": db.query(
                conn, "SELECT order_no, status, address FROM orders ORDER BY order_no"),
            "after_sales": db.query(
                conn,
                "SELECT id, order_no, type, status, refund_amount FROM after_sales ORDER BY id"),
            "memory": db.query(
                conn, "SELECT user_id, key, value FROM user_memory ORDER BY user_id, key"),
            "skus": db.query(conn, "SELECT id, stock FROM product_skus ORDER BY id"),
        }


def proposals() -> list[dict[str, Any]]:
    with db.session() as conn:
        return db.query(
            conn,
            "SELECT id, user_id, thread_id, action_type, order_no, status "
            "FROM pending_actions ORDER BY id")


def order_suffix_map() -> dict[str, str]:
    """订单后缀 -> 订单号。演示订单后缀固定（001/011/021…），日期部分随生成时刻变化。"""
    with db.session() as conn:
        rows = db.query(conn, "SELECT order_no FROM orders ORDER BY order_no")
    out: dict[str, str] = {}
    for r in rows:
        no = r["order_no"]
        out[no[10:]] = no  # LZ + 8 位日期之后的部分
    return out


def order_no(suffix: str) -> str:
    m = order_suffix_map()
    if suffix not in m:
        raise KeyError(f"快照库里没有后缀为 {suffix} 的订单，可选：{sorted(m)}")
    return m[suffix]
