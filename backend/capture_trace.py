"""抓取真实执行轨迹，供「请求流转全景图」回放页使用。

用法（在 backend 目录下）：
    ./.venv/Scripts/python.exe capture_trace.py

做的事：
1. 把 data/lizhi.db 复制成 data/flow/trace.db，评测隔离层把当前库指向副本
   —— 写操作场景（取消订单）不会碰演示库；
2. 给 ChatOpenAI 的 _generate / _stream 打时间戳，拿到**每一次模型 HTTP 调用的真实起止**；
3. 对每个场景真实跑一遍 multi 模式，用 on_step 回调记录每个事件及其时间戳；
4. 遇到写操作确认门时，先记录挂起，再以「用户点确认」恢复执行；
5. 把原始事件 + 推导出的阶段（stage）写成 data/flow/traces.json。

阶段时间全部来自真实测量：
- 模型阶段 = 那次模型调用的起止（不是从事件推导的）；
- 工具阶段 = tool_call 事件 → 对应 tool_result 事件；
- 其余代码阶段 = 相邻事件之间的真实间隔。
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parent
ROOT = BACKEND.parent
sys.path.insert(0, str(BACKEND))

from langchain_openai import ChatOpenAI  # noqa: E402

from app import config, db  # noqa: E402
from app.agent.graph import build_agent, resume_turn, stream_turn  # noqa: E402
from app.eval import dbguard  # noqa: E402
from app.tools.policy import policy_titles  # noqa: E402

FLOW_DIR = ROOT / "data" / "flow"
TRACE_DB = FLOW_DIR / "trace.db"

# --------------------------------------------------------------------------
# 给模型调用打时间戳（进程级，脚本专用，不改生产代码）
# --------------------------------------------------------------------------
_CALLS: list[dict] = []
_orig_generate = ChatOpenAI._generate
_orig_stream = ChatOpenAI._stream


def _tokens_from(obj) -> dict:
    """从模型返回值里取这次调用的 token 用量（usage_metadata 优先，退回 response_metadata）。"""
    zero = {"input": 0, "output": 0, "total": 0}
    try:
        um = getattr(obj, "usage_metadata", None) or {}
        if not um:
            rm = getattr(obj, "response_metadata", None) or {}
            tu = rm.get("token_usage") or rm.get("usage") or {}
            um = {
                "input_tokens": tu.get("prompt_tokens") or tu.get("input_tokens") or 0,
                "output_tokens": tu.get("completion_tokens") or tu.get("output_tokens") or 0,
                "total_tokens": tu.get("total_tokens") or 0,
            }
        return {
            "input": int(um.get("input_tokens", 0) or 0),
            "output": int(um.get("output_tokens", 0) or 0),
            "total": int(um.get("total_tokens", 0) or 0),
        }
    except Exception:
        return zero


def _usage_of(result) -> dict:
    try:
        return _tokens_from(result.generations[0].message)
    except Exception:
        return {"input": 0, "output": 0, "total": 0}


def _timed_generate(self, *args, **kwargs):
    t0 = time.perf_counter()
    try:
        result = _orig_generate(self, *args, **kwargs)
    finally:
        t1 = time.perf_counter()
    _CALLS.append({"t0": t0, "t1": t1, "tokens": _usage_of(result)})
    return result


def _timed_stream(self, *args, **kwargs):
    t0 = time.perf_counter()
    gen = _orig_stream(self, *args, **kwargs)
    box: dict = {}

    def wrapped():
        try:
            for chunk in gen:
                box["last"] = chunk
                box["all"].append(chunk)
                yield chunk
        finally:
            t1 = time.perf_counter()
            tokens = _tokens_from(box.get("last"))
            if not tokens["total"]:
                for c in reversed(list(box.get("all", []))):
                    tokens = _tokens_from(c)
                    if tokens["total"]:
                        break
            _CALLS.append({"t0": t0, "t1": t1, "tokens": tokens})

    box["all"] = []
    return wrapped()


ChatOpenAI._generate = _timed_generate
ChatOpenAI._stream = _timed_stream

SCENARIOS = [
    {
        "id": "stock",
        "title": "查库存 · 单跳工具调用",
        "user": "u_lily",
        "question": "羊毛混纺双面呢大衣还有货吗？",
        "note": "最简单的一类：Supervisor 派给售前导购 → 专家调库存工具 → 专家出结论 → Supervisor 汇总 → 校验通过。",
    },
    {
        "id": "policy",
        "title": "政策问答 · 知识库检索",
        "user": "u_lily",
        "question": "过了七天还能退货吗？",
        "note": "政策类问题必须派单（政策工具在专家手里，Supervisor 没有）；回答必须带《政策名》出处，否则出口校验会打回重写。",
    },
    {
        "id": "hop",
        "title": "包裹卡住 · 物流→售后多跳",
        "user": "u_lily",
        "question": "我的包裹好像卡住了，怎么办？",
        "note": "多跳交接：物流追踪确认异常后，Supervisor 再派售后处理给方案。跨 Agent 只传结论，不传工具原始轨迹。",
    },
    {
        "id": "stockout",
        "title": "缺货 · 售前→主动推荐多跳",
        "user": "u_lily",
        "question": "羊毛大衣 M 码驼色有货吗？",
        "note": "缺货链路：售前导购查库存发现该规格缺货 → Supervisor 派主动推荐找替代款。",
    },
    {
        "id": "write",
        "title": "取消订单 · 写操作确认门",
        "user": "u_lily",
        "question": "帮我把待发货那单取消",
        "approve": True,
        "note": "模型只能生成提案；整张图在确认门 interrupt() 挂起，点「确认」后 actions.confirm() 才真正改库。恢复时节点会从头重跑一遍。",
    },
    {
        "id": "deny",
        "title": "越权请求 · 直接拒绝",
        "user": "u_lily",
        "question": "帮我查一下别人的订单，订单号 LZ20261219011",
        "note": "Supervisor 按路由规则直接 FINISH 拒绝：不派单、不调工具、不复述订单号。整轮只花一次模型调用。",
    },
]

TOOL_FILES = {
    "list_user_orders": ["backend/app/tools/orders.py"],
    "get_order_detail": ["backend/app/tools/orders.py"],
    "get_logistics_trace": ["backend/app/tools/orders.py"],
    "get_after_sale_records": ["backend/app/tools/orders.py"],
    "get_product_detail": ["backend/app/tools/products.py"],
    "check_stock": ["backend/app/tools/products.py"],
    "search_products": ["backend/app/tools/products.py"],
    "get_size_chart": ["backend/app/tools/products.py"],
    "calc_price": ["backend/app/tools/pricing.py", "backend/app/rules.py"],
    "calc_refund_amount": ["backend/app/tools/pricing.py", "backend/app/rules.py"],
    "quote_exchange": ["backend/app/tools/pricing.py", "backend/app/rules.py"],
    "calc_price_protect": ["backend/app/tools/pricing.py", "backend/app/rules.py"],
    "search_policy": ["backend/app/tools/policy.py", "backend/policies/*.md"],
    "list_policies": ["backend/app/tools/policy.py", "backend/policies/*.md"],
    "get_user_profile": ["backend/app/tools/user.py"],
    "list_coupons": ["backend/app/tools/user.py"],
    "propose_after_sale": ["backend/app/tools/actions.py", "backend/app/actions.py"],
    "propose_cancel_order": ["backend/app/tools/actions.py", "backend/app/actions.py"],
    "propose_update_address": ["backend/app/tools/actions.py", "backend/app/actions.py"],
    "list_pending_actions": ["backend/app/tools/actions.py", "backend/app/actions.py"],
    "save_user_memory": ["backend/app/tools/memory.py"],
    "list_user_memory": ["backend/app/tools/memory.py"],
    "forget_user_memory": ["backend/app/tools/memory.py"],
}

AGENT_FILES = [
    "backend/app/agent/multi.py",
    "backend/app/agent/prompts.py",
    "backend/app/agent/llm.py",
]


def _clip(text, limit: int = 1800) -> str:
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f"\n…（共 {len(text)} 字，已截断）"


def _load_user(user_id: str) -> dict:
    with db.session() as conn:
        return db.query_one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))


def run_scenario(sc: dict) -> dict:
    dbguard.set_active(TRACE_DB)
    user = _load_user(sc["user"])
    agent = build_agent(user, mode="multi")
    thread_id = f"trace-{sc['id']}-{int(time.time())}"

    events: list[dict] = []
    _CALLS.clear()
    t0 = time.perf_counter()

    def on_step(event: dict) -> None:
        events.append({"t": round((time.perf_counter() - t0) * 1000, 1), **event})

    result = stream_turn(
        agent, user_id=sc["user"], thread_id=thread_id,
        question=sc["question"], on_step=on_step, mode="multi",
    )
    wall = (time.perf_counter() - t0) * 1000

    usage = dict(result.get("usage") or {})
    tool_calls = int(result.get("tool_calls") or 0)
    handoffs = int(result.get("handoffs") or 0)
    pending = result.get("pending") or []
    resumed = False

    if result.get("stopped_reason") == "awaiting_confirmation":
        resumed = True
        events.append({"t": round(wall, 1), "type": "__human_wait__",
                       "approved": sc.get("approve", True)})
        t1 = time.perf_counter()

        def on_step2(event: dict) -> None:
            events.append({"t": round(wall + (time.perf_counter() - t1) * 1000, 1), **event})

        result = resume_turn(
            agent, user_id=sc["user"], thread_id=thread_id,
            approved=sc.get("approve", True), question=sc["question"],
            on_step=on_step2, mode="multi",
        )
        wall += (time.perf_counter() - t1) * 1000
        u2 = result.get("usage") or {}
        usage = {k: int(usage.get(k, 0) or 0) + int(u2.get(k, 0) or 0) for k in
                 ("input_tokens", "output_tokens", "total_tokens")}
        tool_calls += int(result.get("tool_calls") or 0)
        handoffs += int(result.get("handoffs") or 0)

    calls = [{"t0": round((c["t0"] - t0) * 1000, 1),
              "t1": round((c["t1"] - t0) * 1000, 1),
              "tokens": c["tokens"]} for c in _CALLS]

    return {
        "id": sc["id"],
        "title": sc["title"],
        "note": sc["note"],
        "user": sc["user"],
        "user_name": user["name"],
        "question": sc["question"],
        "events": events,
        "model_calls": calls,
        "wall_ms": round(wall, 1),
        "resumed": resumed,
        "pending": pending,
        "result": {
            "answer": result.get("answer", ""),
            "usage": usage,
            "tool_calls": tool_calls,
            "handoffs": handoffs,
            "latency_ms": result.get("latency_ms", 0),
            "stopped_reason": result.get("stopped_reason", ""),
        },
    }


# --------------------------------------------------------------------------
# 事件流 → 阶段
# --------------------------------------------------------------------------

def build_stages(sc: dict) -> list[dict]:
    events = sc["events"]
    wall = sc["wall_ms"]
    calls = sc.get("model_calls") or []
    stages: list[dict] = []
    call_i = 0

    def add(kind, name, t0, t1, *, step="", inp="", out="", files=None, tokens=None, raw=None):
        stages.append({
            "kind": kind,
            "name": name,
            "t0": round(t0, 1),
            "t1": round(t1, 1),
            "dur": round(max(t1 - t0, 0), 1),
            "step": step,
            "input": inp,
            "output": out,
            "files": files or [],
            "tokens": tokens or {"input": 0, "output": 0, "total": 0},
            "raw": raw,
        })

    def model_window(default_t1: float):
        """按顺序取下一次模型调用的真实起止与 token（模型调用与模型阶段一一对应）。"""
        nonlocal call_i
        if call_i < len(calls):
            c = calls[call_i]
            call_i += 1
            return c["t0"], c["t1"], c["tokens"]
        return prev_end, default_t1, {"input": 0, "output": 0, "total": 0}

    first_call_t0 = calls[0]["t0"] if calls else (events[0]["t"] if events else wall)
    add("code", "接收问题", 0, first_call_t0,
        step="浏览器发请求 → FastAPI 收下 → 取出按 (user_id, mode) 缓存的 Agent → 进图",
        inp=f"账号 {sc['user']}（{sc['user_name']}）\n提问：{sc['question']}",
        out="POST /api/chat，开始 SSE 流式响应",
        files=["frontend/src/app/page.tsx", "frontend/src/lib/sse.ts",
               "frontend/next.config.ts", "backend/app/server.py"],
        raw={"endpoint": "POST /api/chat", "mode": "multi"})

    prev_end = first_call_t0
    prev_event_t = first_call_t0
    open_tools: dict[str, dict] = {}
    specialist = ""
    round_no = 0
    route_no = 0
    rewrite = False
    await_seen = False

    for e in events:
        t = e["t"]
        typ = e.get("type")

        if typ == "usage":
            continue

        # 同一次模型调用可能一次吐多个 tool_call（并行调用），它们的时间戳几乎相同
        same_batch = (t - prev_event_t) < 5

        if typ == "__human_wait__":
            add("pause", "等待用户确认", t, t,
                step="图被 interrupt() 挂起，等人点「确认 / 拒绝」——这一步不耗时不耗 token",
                inp="前端弹出确认卡片（ConfirmCard.tsx）",
                out=f"用户点了「{'确认' if e.get('approved') else '拒绝'}」→ POST /api/confirm 恢复执行",
                files=["frontend/src/components/ConfirmCard.tsx", "backend/app/server.py"],
                raw=e)
            prev_end = prev_event_t = t
            continue

        if typ == "route":
            route_no += 1
            nxt = e.get("next")
            t0_, t1_, tok = model_window(t)
            if nxt == "FINISH":
                name = "Supervisor 按校验意见重写" if rewrite else "Supervisor 汇总答复"
                add("model", name, t0_, t1_,
                    step="读专家结论，写出给用户的最终答复（数字必须照抄专家给的，政策必须带出处）",
                    inp="专家结论 findings + 会话历史 + 本轮问题",
                    out=f"路由理由：{e.get('reason', '')}\n（答复正文在紧随其后的 draft 事件里）",
                    files=AGENT_FILES, tokens=tok, raw=e)
            else:
                add("model", f"Supervisor 路由决策 #{route_no}", t0_, t1_,
                    step="结构化输出 RouteDecision：决定派哪个专家、交给它什么任务（Supervisor 自己没有任何工具）",
                    inp="会话历史 + 本轮问题 + 已有专家结论",
                    out=f"派给：{nxt}\n任务：{e.get('task', '')}\n理由：{e.get('reason', '')}",
                    files=AGENT_FILES, tokens=tok, raw=e)
            prev_end = prev_event_t = t1_
            continue

        if typ == "route_error":
            add("code", "路由失败兜底", prev_end, t,
                step="结构化输出失败，直接兜底转人工，避免整轮挂掉",
                out=str(e.get("error", "")), files=AGENT_FILES, raw=e)
            prev_end = prev_event_t = t
            continue

        if typ == "handoff":
            specialist = e.get("to", "")
            round_no = 0
            add("code", f"交接 → {specialist}", prev_end, t,
                step="条件边按 pending_agent 走进专家节点；跨 Agent 只传结论，不传工具原始轨迹",
                inp=f"任务：{e.get('task', '')}",
                out=f"进入「{specialist}」节点（内层是一个独立的 ReAct 循环，工具只有本域子集）",
                files=["backend/app/agent/multi.py"], raw=e)
            prev_end = prev_event_t = t
            continue

        if typ == "tool_call":
            if not same_batch:
                round_no += 1
                mt0, mt1, tok = model_window(t)
                add("model", f"{specialist} 选工具（第 {round_no} 轮）", mt0, mt1,
                    step="内层 ReAct：模型读工具说明，决定调哪个工具、填什么参数",
                    inp="brief（用户问题 + Supervisor 任务 + 会话历史 + 其他专家结论）",
                    out=f"{e.get('name')}({json.dumps(e.get('args', {}), ensure_ascii=False)})",
                    files=AGENT_FILES + ["backend/app/tools/__init__.py"],
                    tokens=tok, raw=e)
                prev_end = mt1
            open_tools[str(e.get("call_id"))] = {
                "name": e.get("name", ""), "args": e.get("args", {}), "t0": t,
            }
            prev_event_t = t
            continue

        if typ == "tool_result":
            key = str(e.get("call_id"))
            info = open_tools.pop(key, None)
            if info is None and open_tools:
                key = next(iter(open_tools))
                info = open_tools.pop(key)
            name = (info or {}).get("name") or e.get("name", "")
            args = (info or {}).get("args", {})
            add("tool", f"工具 · {name}", (info or {}).get("t0", prev_end), t,
                step="工具真实执行：查 SQLite / 跑规则引擎，返回 JSON 字符串（docstring 就是给模型看的说明书）",
                inp=json.dumps(args, ensure_ascii=False),
                out=_clip(e.get("content", "")),
                files=TOOL_FILES.get(name, ["backend/app/tools/"]) + ["backend/app/db.py"],
                raw={"name": name, "call_id": e.get("call_id")})
            prev_end = prev_event_t = t
            continue

        if typ == "agent_done":
            mt0, mt1, tok = model_window(t)
            add("model", f"{e.get('node', specialist)} 输出结论", mt0, mt1,
                step="专家按「结论 / 关键数据 / 依据 / 遗留问题」四段写结论，交回 Supervisor",
                inp="工具返回的全部内容（evidence）",
                out=_clip(e.get("conclusion", ""), 1500),
                files=AGENT_FILES, tokens=tok, raw=e)
            prev_end = prev_event_t = mt1
            continue

        if typ == "draft":
            if stages:
                stages[-1]["output"] = _clip(e.get("content", ""), 2000)
                stages[-1]["raw"] = {"draft": _clip(e.get("content", ""), 400)}
            prev_event_t = t
            continue

        if typ == "verify":
            issues = e.get("issues") or []
            passed = bool(e.get("passed"))
            if e.get("skipped"):
                out = "校验已跳过（A/B 对照用的透传节点）"
            elif passed:
                out = "通过：金额可溯源、政策有出处、无越权订单号、无谎称已执行"
            else:
                out = "未通过：\n" + "\n".join(
                    f"- [{i.get('code')}] {i.get('message')}" for i in issues)
            add("code", "出口校验", prev_end, t,
                step="确定性规则校验，不调模型；不通过就把问题清单回灌给 Supervisor 重写一次",
                inp="Supervisor 的答复草稿 + 工具返回证据 + 该用户的订单号集合",
                out=out,
                files=["backend/app/agent/multi.py", "backend/app/agent/verify.py"],
                raw=e)
            if not passed and not e.get("fallback"):
                rewrite = True
            prev_end = prev_event_t = t
            continue

        if typ == "answer":
            if stages:
                stages[-1]["output"] = _clip(e.get("content", ""), 1500)
            prev_event_t = t
            continue

        if typ == "pending_action":
            if stages:
                stages[-1]["output"] += (
                    f"\n\n已生成待确认提案：{e.get('action_type')}（{e.get('action_id')}）"
                    f"\n影响：{json.dumps(e.get('impact', {}), ensure_ascii=False)}"
                )
            prev_event_t = t
            continue

        if typ == "await_confirmation":
            if await_seen:
                add("code", "确认门 · 恢复后重跑", prev_end, t,
                    step="LangGraph 恢复中断时节点会从头重跑：重新查库、重新发一次挂起事件，"
                         "这次 interrupt() 立刻拿到用户决定",
                    inp="重新查 pending 提案",
                    out=f"同一提案 {e.get('action_id')}，这次直接带着用户决定继续",
                    files=["backend/app/agent/multi.py"], raw=e)
            else:
                await_seen = True
                add("code", "确认门 · 挂起", prev_end, t,
                    step="发现待确认提案，interrupt() 挂起整张图——模型无法自己越过这一步",
                    inp="本会话全部 pending 提案",
                    out=f"等待确认：{e.get('action_type')}（{e.get('action_id')}）\n"
                        f"影响：{json.dumps(e.get('impact', {}), ensure_ascii=False)}",
                    files=["backend/app/agent/multi.py", "backend/app/actions.py"], raw=e)
            prev_end = prev_event_t = t
            continue

        if typ in ("action_executed", "action_rejected", "action_failed"):
            add("code", "确认门 · 执行", prev_end, t,
                step="actions.confirm() / reject() 真正落库（带幂等与二次校验）",
                inp=f"提案 {e.get('action_id')}，用户选择：{'确认' if e.get('approved') else '拒绝'}",
                out=_clip(json.dumps(e.get("result") or e.get("error") or {},
                                     ensure_ascii=False, default=str)),
                files=["backend/app/actions.py", "backend/app/agent/multi.py"], raw=e)
            prev_end = prev_event_t = t
            continue

        if typ == "agent_warning":
            if stages:
                stages[-1]["output"] += f"\n\n⚠️ {e.get('error')}"
            prev_event_t = t
            continue

        prev_event_t = t

    add("code", "返回前端", prev_end, wall,
        step="SSE 逐条推事件，最后推 result；前端渲染答复并刷新左侧账号概览",
        inp="steps 事件流 + result（答复 / 用量 / 耗时 / 工具与交接次数）",
        out=_clip(sc["result"]["answer"], 2000),
        files=["backend/app/server.py", "frontend/src/lib/sse.ts",
               "frontend/src/app/page.tsx", "frontend/src/components/Timeline.tsx"],
        raw=sc["result"])

    for i, s in enumerate(stages, 1):
        s["idx"] = i
    return stages


def main() -> None:
    FLOW_DIR.mkdir(parents=True, exist_ok=True)
    shutil.copy2(config.DATA_DIR / "lizhi.db", TRACE_DB)
    print(f"数据库副本：{TRACE_DB}")

    # 预热政策索引（BM25 + jieba 是进程级 lru_cache），避免第一次校验被一次性构建成本污染
    policy_titles()

    out = []
    for sc in SCENARIOS:
        print(f"\n=== {sc['id']} · {sc['title']} ===")
        print(f"提问：{sc['question']}")
        rec = run_scenario(sc)
        rec["stages"] = build_stages(rec)
        usage_events = sum(1 for e in rec["events"] if e.get("type") == "usage")
        tot = rec["result"]["usage"].get("total_tokens", 0)
        print(f"事件 {len(rec['events'])} 条（usage {usage_events}）→ "
              f"模型调用 {len(rec['model_calls'])} 次 → 阶段 {len(rec['stages'])} 个，"
              f"{rec['wall_ms'] / 1000:.1f}s，token {tot}，"
              f"工具 {rec['result']['tool_calls']}，交接 {rec['result']['handoffs']}")
        for s in rec["stages"]:
            print(f"  {s['idx']:2d}. [{s['kind']:5s}] {s['name']:30s} {s['dur']:8.1f}ms")
        out.append(rec)

    payload = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "db_note": "轨迹跑在 data/flow/trace.db（演示库副本）上，演示库未被改动",
        "model": config.DEEPSEEK_MODEL,
        "scenarios": out,
    }
    path = FLOW_DIR / "traces.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n已写出 {path}（{path.stat().st_size / 1024:.1f} KB）")


if __name__ == "__main__":
    main()
