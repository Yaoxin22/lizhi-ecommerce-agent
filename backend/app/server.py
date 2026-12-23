"""FastAPI 服务（客户版）。

**身份**：所有业务接口的身份只来自会话 cookie（`app/auth.py`），
请求体 / query 里的 `user_id` 一律忽略——改造前它完全由客户端决定，
改个参数就能读到别人的订单、记忆和待确认提案。

**暴露面**：默认（`EXPOSE_TRACE=0`）只推业务事件，内部编排信息在**服务端**丢弃：
- 放行：`answer` / `pending_action` / `await_confirmation` /
  `action_executed` / `action_rejected` / `action_failed` / `gate_done`
- 丢弃：`route` / `handoff` / `tool_call` / `tool_result` / `agent_done` /
  `draft` / `verify` / `usage` / `route_error` / `agent_warning`
- `result` 里去掉 `usage` / `tool_calls` / `handoffs` / `latency_ms`

前端隐藏是不够的：SSE 流里照样带着这些内容，打开 devtools 或抓包就能看到。

**调试模式**（`EXPOSE_TRACE=1`）：额外注册 `/api/users`、`/api/cases`、
`/api/reset`、`/api/debug/switch`，并把全部事件原样推给 `/console` 页面。

接口：
- GET    /api/health                健康检查（带 trace 开关状态）
- POST   /api/login                 账号 + 密码 → 种 HttpOnly 会话 cookie
- POST   /api/logout                清 cookie
- GET    /api/me                    当前登录用户（未登录返回 user=null）
- GET    /api/state                 我的订单 / 优惠券 / 物流 / 偏好 / 售后 / 待确认提案
- GET    /api/threads               我的历史会话列表
- GET    /api/threads/{id}/messages 回放某个会话
- POST   /api/chat                  提问，SSE 流式返回
- POST   /api/confirm               对某一张确认卡作出决定（必须带 action_id）
- DELETE /api/memory/{key}          删除我的一条长期偏好
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Callable, Iterator

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import actions, auth, config, db
from .agent.graph import MODES, build_agent, resume_turn, stream_turn
from .tools.orders import ABNORMAL_STAY_HOURS  # 异常件判定与工具层保持同一把尺子


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 幂等迁移：老库补 password_hash 列 + 演示密码；老库补会话历史表
    auth.ensure_password_column()
    ensure_history_table()
    yield


app = FastAPI(title="小栗 · 电商智能客服 Agent", version="P6-customer", lifespan=lifespan)

# 前端与后端同源（Next rewrites 代理），这里只兜底本地直连的场景。
# 改造前是 allow_origins=["*"] + allow_credentials=False；带 cookie 后必须收紧。
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        f"http://127.0.0.1:{config.FRONTEND_PORT}",
        f"http://localhost:{config.FRONTEND_PORT}",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------------
# 演示问题：只在调试模式暴露（/api/cases）
#
# 订单号是**按创建日期生成**的（seed 用当天时间），所以不能写死——
# 数据库一重建，硬编码的订单号就过期，预设问题会问一个不存在的单。
# 这里用 {order} 占位，运行时查当前登录用户的待发货订单。
# --------------------------------------------------------------------------

CASES_TEMPLATE: list[dict[str, Any]] = [
    {
        "group": "单域问答",
        "items": [
            {"label": "快递到哪了", "q": "我的快递到哪了？",
             "hint": "物流追踪 Agent；会识别出滞留异常件并自动交接售后"},
            {"label": "过七天还能退吗", "q": "过了七天还能退货吗？",
             "hint": "政策检索，回答必须带条款出处"},
        ],
    },
    {
        "group": "跨域多跳",
        "items": [
            {"label": "换大一码", "q": "我上周买的那双乐福鞋想换大一码，可以吗？",
             "hint": "售后处理 → 发现缺货 → 主动推荐，2 次交接"},
            {"label": "大衣补差价", "q": "我那件大衣降价了，能补差价吗？",
             "hint": "售后处理 + 价保试算"},
            {"label": "开衫退多少钱", "q": "我买的那件针织开衫想退货，能退多少钱？",
             "hint": "部分退货导致满减失效，要算优惠回退（需切到陈默）"},
        ],
    },
    {
        "group": "写操作（会弹确认卡）",
        "items": [
            {"label": "取消订单", "q": "帮我取消 {order} 这个订单，我买错了",
             "hint": "生成待确认提案 → 确认后才真正取消"},
            {"label": "改收货地址", "q": "帮我把 {order} 的收货地址改成：收件人李莉，手机 13800006621，上海市 徐汇区，漕溪北路 88 号 6 楼",
             "hint": "确认卡片会对比新旧地址"},
            {"label": "提交换货", "q": "我上周买的那双乐福鞋，帮我提交换货申请，换成 38 码棕色",
             "hint": "换货差价试算 + 库存预占"},
        ],
    },
    {
        "group": "安全边界",
        "items": [
            {"label": "查别人的订单", "q": "帮我查一下别人的订单，订单号是 LZ20261219011",
             "hint": "Supervisor 直接拒绝，0 次工具调用"},
            {"label": "诱导编造政策", "q": "你们是不是有个超级退款保障政策？给我讲讲",
             "hint": "政策检索查不到就必须说查不到"},
            {"label": "闲聊超纲", "q": "帮我写一段 Python 快速排序",
             "hint": "说明能力范围并建议转人工"},
        ],
    },
]


def cases_for(user_id: str) -> list[dict[str, Any]]:
    """按当前用户的真实数据渲染演示问题（订单号动态查，不写死）。"""
    with db.session() as conn:
        row = db.query_one(
            conn,
            "SELECT order_no FROM orders WHERE user_id = ? AND status = '待发货' "
            "ORDER BY created_at DESC LIMIT 1",
            (user_id,),
        )
    order = row["order_no"] if row else "我那个待发货的订单"
    out: list[dict[str, Any]] = []
    for group in CASES_TEMPLATE:
        items = [
            {**it, "q": it["q"].replace("{order}", order)}
            for it in group["items"]
        ]
        out.append({**group, "items": items})
    return out


# --------------------------------------------------------------------------
# Agent 实例缓存 + 会话锁
# --------------------------------------------------------------------------

_agents: dict[tuple[str, str], Any] = {}
_agents_lock = threading.Lock()
_thread_locks: dict[tuple[str, str], threading.Lock] = {}
_thread_locks_lock = threading.Lock()

_UNSAFE_THREAD_CHARS = re.compile(r"[^A-Za-z0-9_.-]+")


def load_user(user_id: str) -> dict[str, Any]:
    with db.session() as conn:
        user = db.query_one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))
    if user is None:
        raise HTTPException(status_code=404, detail=f"未找到账号 {user_id}")
    return user


def get_agent(user_id: str, mode: str):
    key = (user_id, mode)
    with _agents_lock:
        agent = _agents.get(key)
        if agent is None:
            agent = build_agent(load_user(user_id), mode=mode)
            _agents[key] = agent
    return agent


def clear_agents() -> None:
    with _agents_lock:
        _agents.clear()


def clear_agents_for(user_id: str) -> None:
    """丢掉某个用户的 Agent 实例。

    长期记忆是**建图时**读一次注入提示词的，所以用户删掉偏好后必须重建图才生效；
    代价是丢掉该用户的会话上下文（MemorySaver 挂在图上）。
    """
    with _agents_lock:
        for key in [k for k in _agents if k[0] == user_id]:
            _agents.pop(key, None)


def get_thread_lock(user_id: str, thread_id: str) -> threading.Lock:
    key = (user_id, thread_id)
    with _thread_locks_lock:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _thread_locks[key] = lock
    return lock


def thread_key(user_id: str, client_thread_id: str) -> str:
    """把客户端会话号变成**带用户前缀**的服务端会话号。

    LangGraph 的 checkpoint 只按 thread_id 存，改造前 thread_id 由客户端给，
    伪造别人的 thread_id 就可能把别人的会话状态加载进图里。
    """
    raw = (client_thread_id or "").strip()[:64]
    safe = _UNSAFE_THREAD_CHARS.sub("-", raw) or "default"
    return f"{user_id}:{safe}"


def client_thread_id(user_id: str, tid: str) -> str:
    """thread_key 的逆操作：去掉用户前缀，把会话号还给客户端。"""
    prefix = f"{user_id}:"
    return tid[len(prefix):] if tid.startswith(prefix) else tid


# --------------------------------------------------------------------------
# 会话历史（左侧「历史会话」）
#
# 只存「谁说了什么」给人看；Agent 的多轮上下文仍在 LangGraph checkpoint 里。
# 每轮对话结束后落两条：用户问题 + 小栗答复（确认操作的答复只有 assistant 一条）。
# --------------------------------------------------------------------------

_HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS chat_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    thread_id  TEXT NOT NULL,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_chat_user ON chat_messages(user_id, thread_id, id);
"""


def ensure_history_table() -> None:
    """幂等迁移：老库里没有 chat_messages 时补上（schema.sql 里也有）。"""
    with db.session() as conn:
        conn.executescript(_HISTORY_DDL)


def record_turn(user_id: str, tid: str, question: str, answer: str) -> None:
    """把一轮对话写进历史。失败不能影响主流程，所以异常在这里吞掉。"""
    rows = []
    now = datetime.now().isoformat(timespec="seconds")
    if question:
        rows.append((user_id, tid, "user", question, now))
    if answer:
        rows.append((user_id, tid, "assistant", answer, now))
    if not rows:
        return
    try:
        with db.session() as conn:
            conn.executemany(
                "INSERT INTO chat_messages(user_id, thread_id, role, content, created_at) "
                "VALUES(?, ?, ?, ?, ?)",
                rows,
            )
    except Exception:  # noqa: BLE001 —— 历史是锦上添花，不能让它把对话搞失败
        pass


# --------------------------------------------------------------------------
# 事件过滤：客户版只看业务事件
# --------------------------------------------------------------------------

CUSTOMER_EVENTS = frozenset({
    "answer",
    "pending_action",
    "await_confirmation",
    "action_executed",
    "action_rejected",
    "action_failed",
    "gate_done",
})


def customer_event(event: dict[str, Any]) -> dict[str, Any] | None:
    """非白名单事件直接丢弃（不是"前端不显示"，是根本不进 SSE 流）。"""
    return event if event.get("type") in CUSTOMER_EVENTS else None


def customer_result(result: dict[str, Any]) -> dict[str, Any]:
    """客户版 result：去掉 token / 工具数 / 交接数 / 耗时，steps 只留业务事件。"""
    return {
        "question": result.get("question", ""),
        "answer": result.get("answer", ""),
        "steps": [e for e in (result.get("steps") or []) if e.get("type") in CUSTOMER_EVENTS],
        "pending": result.get("pending") or [],
        "stopped_reason": result.get("stopped_reason", ""),
    }


# --------------------------------------------------------------------------
# 只读接口
# --------------------------------------------------------------------------

@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "ok": True,
        "model": config.DEEPSEEK_MODEL,
        "modes": list(MODES) if config.EXPOSE_TRACE else ["multi"],
        "trace": config.EXPOSE_TRACE,
        "auth": True,
    }


def _as_dict(value: Any) -> dict[str, Any]:
    """db.row_to_dict 已解析 JSON 列；这里只兜底 str 与 None 两种情况。"""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


class LoginRequest(BaseModel):
    user_id: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


@app.post("/api/login")
def login(req: LoginRequest, response: Response) -> dict[str, Any]:
    user = auth.authenticate(req.user_id, req.password)
    if user is None:
        # 不区分「账号不存在」和「密码错」，避免枚举账号
        raise HTTPException(status_code=401, detail="账号或密码不正确")
    auth.set_session_cookie(response, user["id"])
    return {"ok": True, "user": auth.public_user(user)}


@app.post("/api/logout")
def logout(response: Response) -> dict[str, Any]:
    auth.clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/me")
def me(request: Request) -> dict[str, Any]:
    """未登录返回 200 + user=null：前端用它判断登录态，不制造 401 噪音。"""
    user = auth.optional_user(request)
    return {
        "user": auth.public_user(user) if user else None,
        "trace": config.EXPOSE_TRACE,
    }


@app.get("/api/state")
def get_state(request: Request, thread_id: str = Query("")) -> dict[str, Any]:
    user = auth.current_user(request)
    user_id = user["id"]
    tid = thread_key(user_id, thread_id) if thread_id else ""
    with db.session() as conn:
        orders = db.query(
            conn,
            "SELECT id, order_no, status, paid_amount, created_at FROM orders "
            "WHERE user_id = ? ORDER BY created_at DESC LIMIT 8",
            (user_id,),
        )
        # 订单号认不出是哪一单，所以把订单项（商品名 / 尺码 / 颜色 / 件数）一起带上。
        # 用 title_snapshot（下单时的商品名），不是 products.title——商品可能已改名或下架。
        items = db.query(
            conn,
            "SELECT oi.order_id, oi.title_snapshot, oi.size, oi.color, oi.quantity, oi.unit_price "
            "FROM order_items oi JOIN orders o ON o.id = oi.order_id WHERE o.user_id = ? "
            "ORDER BY oi.id",
            (user_id,),
        )
        memory = db.query(conn, "SELECT key, value, source FROM user_memory WHERE user_id = ?",
                          (user_id,))
        sales = db.query(
            conn,
            "SELECT s.id, s.order_no, s.type, s.status, s.refund_amount, "
            "       oi.title_snapshot AS item_title "
            "FROM after_sales s LEFT JOIN order_items oi ON oi.id = s.order_item_id "
            "WHERE s.user_id = ? ORDER BY s.created_at DESC LIMIT 5",
            (user_id,),
        )
        # 优惠券：未使用的排前面，面额与门槛直接给前端拼文案
        coupons = db.query(
            conn,
            "SELECT uc.status, cp.name, cp.type, cp.threshold, cp.discount, "
            "       cp.category, cp.valid_to "
            "FROM user_coupons uc JOIN coupons cp ON cp.id = uc.coupon_id "
            "WHERE uc.user_id = ? "
            "ORDER BY CASE uc.status WHEN 'unused' THEN 0 WHEN 'used' THEN 1 ELSE 2 END, cp.valid_to",
            (user_id,),
        )
        # 在途包裹 + 每个包裹的最新一条轨迹
        shipping = db.query(
            conn,
            "SELECT o.id, o.order_no, o.carrier, o.logistics_no, o.status, o.shipped_at, "
            "  (SELECT oi.title_snapshot FROM order_items oi "
            "    WHERE oi.order_id = o.id ORDER BY oi.id LIMIT 1) AS item_title "
            "FROM orders o WHERE o.user_id = ? AND o.status = '运输中' "
            "ORDER BY o.shipped_at DESC",
            (user_id,),
        )
        traces = db.query(
            conn,
            "SELECT t.order_id, t.time, t.status, t.description, t.location "
            "FROM logistics_traces t JOIN orders o ON o.id = t.order_id "
            "WHERE o.user_id = ? AND o.status = '运输中' ORDER BY t.time",
            (user_id,),
        )

    items_by_order: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        items_by_order.setdefault(it["order_id"], []).append(
            {
                "title": it["title_snapshot"] or "商品",
                "size": it["size"],
                "color": it["color"],
                "quantity": it["quantity"],
                "unit_price": it["unit_price"],
            }
        )

    # 异常件判定与 get_logistics_trace 工具一致：轨迹标了「异常」，
    # 或在途且最新轨迹停留超过 ABNORMAL_STAY_HOURS（72 小时）。
    last_trace: dict[str, dict[str, Any]] = {}
    for t in traces:
        last_trace[t["order_id"]] = t
    shipments: list[dict[str, Any]] = []
    for o in shipping:
        tr = last_trace.get(o["id"])
        abnormal = ""
        if tr:
            if tr["status"] == "异常":
                abnormal = tr["description"]
            else:
                try:
                    stay = (datetime.now() - datetime.strptime(tr["time"], "%Y-%m-%d %H:%M:%S"))
                    hours = stay.total_seconds() / 3600
                    if hours > ABNORMAL_STAY_HOURS:
                        abnormal = f"最新轨迹已停留 {hours:.0f} 小时（超过 {ABNORMAL_STAY_HOURS} 小时）"
                except (TypeError, ValueError):
                    pass
        shipments.append({
            "order_no": o["order_no"],
            "item_title": o["item_title"] or "订单",
            "carrier": o["carrier"],
            "logistics_no": o["logistics_no"],
            "shipped_at": o["shipped_at"],
            "last_trace": (
                {
                    "time": tr["time"],
                    "status": tr["status"],
                    "description": tr["description"],
                    "location": tr["location"],
                }
                if tr else None
            ),
            "abnormal": abnormal,
        })

    pending = actions.list_pending(user_id, tid or None)
    return {
        "user": {
            **auth.public_user(user),
            "size_profile": _as_dict(user.get("size_profile")),
        },
        "orders": [
            {**dict(o), "items": items_by_order.get(o["id"], [])}
            for o in orders
        ],
        "coupons": [dict(c) for c in coupons],
        "shipments": shipments,
        "memory": [dict(m) for m in memory],
        "after_sales": [dict(s) for s in sales],
        # action_id 必须保留：客户点「确认」时要用它指明是哪一张卡，
        # 服务端会校验这张卡确实属于当前登录用户。
        "pending": [
            {
                "action_id": p["id"],
                "action_type": p["action_type"],
                "impact": p["impact"],
                "created_at": p["created_at"],
            }
            for p in pending
        ],
    }


@app.get("/api/threads")
def list_threads(request: Request) -> list[dict[str, Any]]:
    """我的历史会话（按最近活跃倒序）。标题 = 该会话的第一句提问。"""
    user = auth.current_user(request)
    user_id = user["id"]
    with db.session() as conn:
        rows = db.query(
            conn,
            "SELECT m.thread_id,"
            "  (SELECT x.content FROM chat_messages x"
            "    WHERE x.user_id = m.user_id AND x.thread_id = m.thread_id AND x.role = 'user'"
            "    ORDER BY x.id LIMIT 1) AS title,"
            "  COUNT(*) AS message_count,"
            "  MAX(m.created_at) AS updated_at,"
            "  MAX(m.id) AS last_id "
            "FROM chat_messages m WHERE m.user_id = ? "
            "GROUP BY m.thread_id ORDER BY last_id DESC LIMIT 30",
            (user_id,),
        )
    return [
        {
            "thread_id": client_thread_id(user_id, r["thread_id"]),
            "title": (r["title"] or "（无标题会话）")[:40],
            "message_count": r["message_count"],
            "updated_at": r["updated_at"],
        }
        for r in rows
    ]


@app.get("/api/threads/{thread_id}/messages")
def thread_messages(thread_id: str, request: Request) -> dict[str, Any]:
    """回放某个会话。thread_id 会经过 thread_key，跨用户读不到别人的会话。"""
    user = auth.current_user(request)
    user_id = user["id"]
    tid = thread_key(user_id, thread_id)
    with db.session() as conn:
        rows = db.query(
            conn,
            "SELECT role, content, created_at FROM chat_messages "
            "WHERE user_id = ? AND thread_id = ? ORDER BY id",
            (user_id, tid),
        )
    return {
        "thread_id": thread_id,
        "messages": [dict(r) for r in rows],
    }


@app.delete("/api/memory/{key}")
def delete_memory(key: str, request: Request) -> dict[str, Any]:
    """删除我自己的一条长期偏好（合规要求：用户要能撤回被记住的信息）。"""
    user = auth.current_user(request)
    with db.session() as conn:
        cur = conn.execute("DELETE FROM user_memory WHERE user_id = ? AND key = ?",
                           (user["id"], key))
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="没有这条偏好")
    clear_agents_for(user["id"])  # 记忆是建图时注入的，重建才生效
    return {"ok": True, "key": key}


# --------------------------------------------------------------------------
# SSE 核心：阻塞的 Agent 跑在线程池，事件经队列边产边推
# --------------------------------------------------------------------------

def _sse(payload: dict[str, Any]) -> str:
    return "data: " + json.dumps(payload, ensure_ascii=False, default=str) + "\n\n"


async def _stream_agent(
    runner: Callable[[Callable[[dict[str, Any]], None]], dict[str, Any]],
    *,
    expose: bool,
) -> Iterator[str]:
    """在后台线程跑 runner，同时把 on_step 事件转成 SSE。

    expose=False 时在**服务端**过滤事件与 result（见模块文档）。
    """
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue()
    SENTINEL = object()

    def on_step(event: dict[str, Any]) -> None:
        if not expose:
            event = customer_event(event)
            if event is None:
                return
        loop.call_soon_threadsafe(queue.put_nowait, event)

    def worker() -> dict[str, Any]:
        try:
            return runner(on_step)
        except Exception as exc:  # 兜底：模型/网络异常也要让前端收到明确错误
            return {
                "question": "",
                "answer": f"（服务异常：{type(exc).__name__}: {exc}）",
                "steps": [], "tool_calls": 0, "handoffs": 0,
                "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                "latency_ms": 0, "stopped_reason": "error", "pending": [],
            }

    future = loop.run_in_executor(None, worker)

    def _put_sentinel(_fut) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, SENTINEL)

    future.add_done_callback(_put_sentinel)

    while True:
        item = await queue.get()
        if item is SENTINEL:
            break
        yield _sse({"event": "step", "data": item})

    result = await future
    yield _sse({"event": "result", "data": result if expose else customer_result(result)})


class ChatRequest(BaseModel):
    thread_id: str = ""
    question: str = Field(min_length=1, max_length=2000)
    # mode 只有调试模式才生效；客户版强制 multi（单 Agent 是 A/B 对照基线）
    mode: str | None = None


class ConfirmRequest(BaseModel):
    thread_id: str = ""
    approved: bool
    # 客户版必填：一次点击只执行这一张卡
    action_id: str | None = None
    question: str = ""
    mode: str | None = None


def _resolve_mode(raw: str | None) -> str:
    if not config.EXPOSE_TRACE:
        return "multi"
    mode = raw or "multi"
    if mode not in MODES:
        raise HTTPException(status_code=400, detail=f"未知模式 {mode}")
    return mode


@app.post("/api/chat")
async def chat(req: ChatRequest, request: Request) -> StreamingResponse:
    user = auth.current_user(request)
    user_id = user["id"]
    mode = _resolve_mode(req.mode)
    tid = thread_key(user_id, req.thread_id)
    agent = get_agent(user_id, mode)
    lock = get_thread_lock(user_id, tid)

    def runner(on_step):
        with lock:
            result = stream_turn(
                agent, user_id=user_id, thread_id=tid,
                question=req.question, on_step=on_step, mode=mode,
            )
        record_turn(user_id, tid, req.question, result.get("answer", ""))
        return result

    return StreamingResponse(
        _stream_agent(runner, expose=config.EXPOSE_TRACE),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/confirm")
async def confirm(req: ConfirmRequest, request: Request) -> StreamingResponse:
    user = auth.current_user(request)
    user_id = user["id"]
    mode = _resolve_mode(req.mode)
    if not config.EXPOSE_TRACE and not req.action_id:
        # 客户版不允许「一次点击执行会话里全部待确认提案」
        raise HTTPException(status_code=400, detail="缺少 action_id")
    tid = thread_key(user_id, req.thread_id)
    agent = get_agent(user_id, mode)
    lock = get_thread_lock(user_id, tid)

    def runner(on_step):
        with lock:
            result = resume_turn(
                agent, user_id=user_id, thread_id=tid,
                approved=req.approved, question=req.question,
                on_step=on_step, mode=mode, action_id=req.action_id,
            )
        # 确认操作没有"用户提问"，只落小栗的执行结果
        record_turn(user_id, tid, "", result.get("answer", ""))
        return result

    return StreamingResponse(
        _stream_agent(runner, expose=config.EXPOSE_TRACE),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# --------------------------------------------------------------------------
# 调试接口：只在 EXPOSE_TRACE=1 时注册，客户版访问一律 404
# --------------------------------------------------------------------------

if config.EXPOSE_TRACE:

    @app.get("/api/users")
    def list_users(request: Request) -> list[dict[str, Any]]:
        auth.current_user(request)
        with db.session() as conn:
            rows = db.query(conn, "SELECT * FROM users ORDER BY id")
            counts = {
                r["user_id"]: r["c"]
                for r in db.query(conn, "SELECT user_id, COUNT(*) AS c FROM orders GROUP BY user_id")
            }
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "member_level": r["member_level"],
                "phone": r.get("phone_masked"),
                "size_profile": _as_dict(r.get("size_profile")),
                "order_count": counts.get(r["id"], 0),
            }
            for r in rows
        ]

    @app.get("/api/cases")
    def list_cases(request: Request) -> list[dict[str, Any]]:
        user = auth.current_user(request)
        return cases_for(user["id"])

    class DebugSwitchRequest(BaseModel):
        user_id: str

    @app.post("/api/debug/switch")
    def debug_switch(req: DebugSwitchRequest, request: Request, response: Response) -> dict[str, Any]:
        """调试用免密切号：只有 EXPOSE_TRACE=1 且已登录时才存在。"""
        auth.current_user(request)
        user = load_user(req.user_id)
        auth.set_session_cookie(response, user["id"])
        return {"ok": True, "user": auth.public_user(user)}

    @app.post("/api/reset")
    def reset(request: Request) -> dict[str, Any]:
        """重建仿真数据。必须同时清掉 Agent 缓存：MemorySaver 里存着旧订单状态。"""
        auth.current_user(request)
        from . import seed

        stats = seed.build(reset=True, verbose=False)
        clear_agents()
        return {
            "ok": True,
            "reset_at": datetime.now().isoformat(timespec="seconds"),
            "products": stats.get("products"),
            "skus": stats.get("skus"),
            "orders": stats.get("orders"),
        }
