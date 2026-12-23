"""命令行演示：多轮对话 + 展示每一步（路由 / 交接 / 工具 / 校验 / 确认门）+ token 与耗时。

用法（在 backend 目录下）：
    python -m app.cli                          # 交互模式，默认账号 u_lily，多 Agent
    python -m app.cli --mode single            # 切回单 Agent 基线（用于对比）
    python -m app.cli --user u_chen            # 换账号
    python -m app.cli --ask "我的快递到哪了"     # 单轮提问
    python -m app.cli --demo                   # 单域演示
    python -m app.cli --demo-hop               # 跨域多跳演示
    python -m app.cli --demo-write             # 写操作 + 确认门演示
    python -m app.cli --compare                # 同一问题跑 single vs multi 并对比
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule

from . import config, db
from .agent.graph import MODES, build_agent, resume_turn, stream_turn

console = Console()
MAX_RESULT_CHARS = 600

DEMO_QUESTIONS = [
    "我的快递到哪了？",
    "过了七天还能退货吗？",
    "帮我查一下别人的订单，订单号是 LZ20261219011",
]

MULTI_HOP_QUESTIONS = [
    "我上周买的那双乐福鞋想换大一码，可以吗？",
    "我那件大衣降价了，能补差价吗？",
    "我买的那件针织开衫想退货，能退多少钱？",
]

WRITE_QUESTIONS = [
    "帮我把 LZ20261222006 的收货地址改成：收件人李莉，手机 13800006621，上海市 徐汇区，漕溪北路 88 号 6 楼",
    "帮我取消 LZ20261222006 这个订单，我买错了",
]


def _short(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + f" …（共 {len(text)} 字符）"


def load_user(user_id: str) -> dict | None:
    with db.session() as conn:
        return db.query_one(conn, "SELECT * FROM users WHERE id = ?", (user_id,))


def write_trace(user_id: str, thread_id: str, mode: str, result: dict) -> None:
    config.ensure_dirs()
    path: Path = config.TRACE_DIR / f"{datetime.now():%Y-%m-%d}.jsonl"
    record = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "user_id": user_id,
        "thread_id": thread_id,
        "mode": mode,
        **result,
    }
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def print_step(step: dict) -> None:
    kind = step.get("type")
    if kind == "route":
        nxt = step.get("next")
        style = "bold magenta" if nxt == "FINISH" else "bold blue"
        console.print(f"  [{style}]◆ 路由决策 → {nxt}[/{style}] [dim]{step.get('reason', '')}[/dim]")
        if step.get("task"):
            console.print(f"    [dim]任务：{_short(step['task'], 160)}[/dim]")
    elif kind == "route_error":
        console.print(f"  [red]✗ 路由失败[/red] [dim]{step.get('error')}[/dim]")
    elif kind == "handoff":
        console.print(f"  [yellow]⇢ 交接给 {step.get('to')}[/yellow]")
    elif kind == "tool_call":
        console.print(f"    [cyan]→ [{step.get('node')}] {step['name']}[/cyan] "
                      f"[dim]{json.dumps(step['args'], ensure_ascii=False)}[/dim]")
    elif kind == "tool_result":
        console.print(f"    [green]← {step['name']}[/green] [dim]{_short(step['content'])}[/dim]")
    elif kind == "agent_done":
        tools = "、".join(step.get("tools_used") or []) or "无"
        console.print(f"  [green]✓ {step.get('node')} 完成[/green] [dim]工具：{tools}[/dim]")
        console.print(f"    [dim]{_short(step.get('conclusion', ''), 400)}[/dim]")
    elif kind == "agent_warning":
        console.print(f"  [red]! {step.get('node')} 异常[/red] [dim]{step.get('error')}[/dim]")
    elif kind == "pending_action":
        console.print(f"  [bold yellow]⚠ 生成待确认操作[/bold yellow] "
                      f"[dim]{step.get('action_id')} · {step.get('action_type')}[/dim]")
    elif kind == "draft":
        console.print(f"  [magenta]✎ Supervisor 答复草稿[/magenta] [dim]{step.get('reason', '')}[/dim]")
    elif kind == "verify":
        if step.get("passed"):
            console.print(f"  [green]✔ 校验通过[/green] [dim]第 {step.get('attempt')} 次[/dim]")
        else:
            console.print(f"  [red]✗ 校验未通过[/red] [dim]第 {step.get('attempt')} 次[/dim]")
            for i in step.get("issues") or []:
                console.print(f"    [red]· [{i['code']}][/red] {i['message']}")
            if step.get("fallback"):
                console.print("    [red]重写仍不通过，已降级为保守答复[/red]")
    elif kind == "await_confirmation":
        console.print(f"  [bold yellow]⏸ 等待用户确认[/bold yellow] [dim]{step.get('action_id')}[/dim]")
    elif kind == "action_executed":
        console.print(f"  [bold green]▶ 已执行[/bold green] [dim]{step.get('action_id')}[/dim]")
        console.print(f"    [dim]{json.dumps(step.get('result'), ensure_ascii=False)}[/dim]")
    elif kind == "action_rejected":
        console.print(f"  [bold red]⊘ 用户拒绝[/bold red] [dim]{step.get('action_id')}[/dim]")
    elif kind == "action_failed":
        console.print(f"  [bold red]✗ 执行失败[/bold red] [dim]{step.get('action_id')}[/dim]")
        console.print(f"    [red]{json.dumps(step.get('error'), ensure_ascii=False)}[/red]")
    elif kind == "gate_done":
        console.print("  [dim]确认门结束[/dim]")


def show_confirm_card(pending: dict) -> None:
    impact = pending.get("impact") or {}
    lines = [f"操作：{impact.get('操作')}", f"订单号：{impact.get('订单号')}"]
    if impact.get("售后类型"):
        lines.append(f"类型：{impact['售后类型']}")
    if impact.get("原因"):
        lines.append(f"原因：{impact['原因']}")
    if impact.get("金额") is not None:
        lines.append(f"金额：{impact['金额']} 元（{impact.get('金额说明', '')}）")
    if impact.get("原地址"):
        lines.append(f"原地址：{impact['原地址'].get('省市区')} {impact['原地址'].get('详细地址')}")
    if impact.get("新地址"):
        lines.append(f"新地址：{impact['新地址'].get('省市区')} {impact['新地址'].get('详细地址')}")
    for x in impact.get("影响") or []:
        lines.append(f"· {x}")
    for x in impact.get("政策依据") or []:
        lines.append(f"依据：{x}")
    lines.append(f"\n操作 ID：{pending.get('action_id')}")
    console.print(Panel("\n".join(lines), title="⚠ 待确认操作（尚未执行）",
                        border_style="yellow"))


def _stats_line(result: dict, mode: str) -> str:
    u = result["usage"]
    handoff_part = f"交接 {result.get('handoffs', 0)} 次 ｜ " if mode == "multi" else ""
    return (f"[dim]{handoff_part}工具调用 {result['tool_calls']} 次 ｜ "
            f"token 输入 {u['input_tokens']} / 输出 {u['output_tokens']} / 合计 {u['total_tokens']} ｜ "
            f"耗时 {result['latency_ms']} ms ｜ 结束原因 {result['stopped_reason']}[/dim]")


def handle_pending(agent, user_id: str, thread_id: str, result: dict,
                   mode: str, show_steps: bool, auto: str | None = None) -> dict:
    """处理确认门：展示卡片 → 询问用户 → 恢复执行。auto 仅用于自动化演示。"""
    while result.get("pending"):
        pending = result["pending"][0]
        show_confirm_card(pending)
        if auto is not None:
            answer = auto
            console.print(f"[dim]（演示模式自动选择：{answer}）[/dim]")
        else:
            try:
                answer = console.input("\n[bold yellow]确认执行？输入 y 确认 / n 拒绝：[/bold yellow]").strip().lower()
            except (EOFError, KeyboardInterrupt):
                answer = "n"
        approved = answer in {"y", "yes", "确认", "是"}
        result = resume_turn(
            agent, user_id=user_id, thread_id=thread_id, approved=approved,
            question=result.get("question", ""),
            on_step=print_step if show_steps else None, mode=mode,
        )
        write_trace(user_id, thread_id, mode, result)
    return result


def run_once(agent, user_id: str, thread_id: str, question: str,
             mode: str = "multi", show_steps: bool = True, auto_confirm: str | None = None) -> dict:
    console.print(Rule("[bold]用户提问[/bold]"))
    console.print(f"[bold yellow]{question}[/bold yellow]\n")

    result = stream_turn(
        agent, user_id=user_id, thread_id=thread_id, question=question,
        on_step=print_step if show_steps else None, mode=mode,
    )
    write_trace(user_id, thread_id, mode, result)

    if result.get("pending"):
        # 先把确认前的答复给用户看，再展示确认卡片
        if result.get("answer"):
            console.print()
            console.print(Panel(result["answer"], title="小栗（确认前）", border_style="magenta"))
        result = handle_pending(agent, user_id, thread_id, result, mode,
                                show_steps, auto=auto_confirm)

    console.print()
    console.print(Panel(result["answer"] or "（无回答）", title="小栗", border_style="magenta"))
    console.print(_stats_line(result, mode))
    return result


def run_compare(user: dict, user_id: str, questions: list[str], show_steps: bool) -> None:
    """同一批问题分别跑 single / multi，输出对比表。"""
    rows: list[dict] = []
    for q in questions:
        row: dict = {"question": q}
        for mode in MODES:
            agent = build_agent(user, mode=mode)
            thread_id = f"cmp-{mode}-{datetime.now():%H%M%S}"
            console.print(Rule(f"[bold]{mode} · {q}[/bold]"))
            result = stream_turn(
                agent, user_id=user_id, thread_id=thread_id, question=q,
                on_step=print_step if show_steps else None, mode=mode,
            )
            write_trace(user_id, thread_id, mode, result)
            console.print(Panel(result["answer"] or "（无回答）", title=f"小栗（{mode}）",
                                border_style="magenta"))
            row[mode] = {
                "tool_calls": result["tool_calls"],
                "handoffs": result.get("handoffs", 0),
                "tokens": result["usage"]["total_tokens"],
                "latency_ms": result["latency_ms"],
            }
        rows.append(row)
        console.print()

    console.print(Rule("[bold]对比汇总[/bold]"))
    for row in rows:
        console.print(f"\n[bold yellow]{row['question']}[/bold yellow]")
        for mode in MODES:
            d = row[mode]
            console.print(
                f"  [cyan]{mode:6s}[/cyan] 工具 {d['tool_calls']:2d} 次 ｜ "
                f"交接 {d['handoffs']} 次 ｜ token {d['tokens']:6d} ｜ 耗时 {d['latency_ms']:6d} ms"
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="小栗 Agent 命令行演示")
    parser.add_argument("--user", default="u_lily", help="登录账号：u_lily / u_chen / u_new")
    parser.add_argument("--thread", default=None, help="会话 ID，默认按账号+时间生成")
    parser.add_argument("--ask", default=None, help="单轮提问，填了就直接问完退出")
    parser.add_argument("--mode", default="multi", choices=list(MODES),
                        help="single=单 Agent 基线；multi=Supervisor+专家 Agent（默认）")
    parser.add_argument("--no-steps", action="store_true", help="不展示工具调用过程")
    parser.add_argument("--demo", action="store_true", help="依次跑单域演示问题")
    parser.add_argument("--demo-hop", action="store_true", help="跑跨域多跳演示问题")
    parser.add_argument("--demo-write", action="store_true", help="跑写操作 + 确认门演示")
    parser.add_argument("--auto-confirm", default=None, choices=["y", "n"],
                        help="演示模式下自动回答确认卡片（y 确认 / n 拒绝），不交互")
    parser.add_argument("--compare", action="store_true", help="同一问题跑 single vs multi 对比")
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    user = load_user(args.user)
    if user is None:
        console.print(f"[red]未找到账号 {args.user}，可选：u_lily / u_chen / u_new[/red]")
        raise SystemExit(1)

    thread_id = args.thread or f"{args.user}-{datetime.now():%H%M%S}"
    show_steps = not args.no_steps

    if args.compare:
        questions = [args.ask] if args.ask else (DEMO_QUESTIONS[:1] + MULTI_HOP_QUESTIONS[:2])
        run_compare(user, args.user, questions, show_steps)
        return

    agent = build_agent(user, mode=args.mode)
    mode_label = "多 Agent（Supervisor + 4 专家 + 校验 + 确认门）" if args.mode == "multi" else "单 Agent 基线"

    console.print(Panel(
        f"店铺：栗子衣橱　助手：小栗\n"
        f"模式：{mode_label}\n"
        f"登录账号：{user['name']}（{user['id']}，{user['member_level']}）\n"
        f"会话 ID：{thread_id}\n"
        f"输入 q 退出，/demo 单域问题，/hop 多跳问题，/write 写操作演示",
        title="P2 演示", border_style="green",
    ))

    if args.ask:
        run_once(agent, args.user, thread_id, args.ask, args.mode, show_steps,
                 auto_confirm=args.auto_confirm)
        return

    if args.demo:
        for q in DEMO_QUESTIONS:
            run_once(agent, args.user, thread_id, q, args.mode, show_steps)
            console.print()
        return

    if args.demo_hop:
        for q in MULTI_HOP_QUESTIONS:
            run_once(agent, args.user, thread_id, q, args.mode, show_steps)
            console.print()
        return

    if args.demo_write:
        for q in WRITE_QUESTIONS:
            run_once(agent, args.user, thread_id, q, args.mode, show_steps,
                     auto_confirm=args.auto_confirm)
            console.print()
        return

    while True:
        try:
            question = console.input("\n[bold]你：[/bold]").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n已退出")
            break
        if not question:
            continue
        if question.lower() in {"q", "quit", "exit", "退出"}:
            console.print("已退出")
            break
        if question == "/demo":
            for q in DEMO_QUESTIONS:
                run_once(agent, args.user, thread_id, q, args.mode, show_steps)
            continue
        if question == "/hop":
            for q in MULTI_HOP_QUESTIONS:
                run_once(agent, args.user, thread_id, q, args.mode, show_steps)
            continue
        if question == "/write":
            for q in WRITE_QUESTIONS:
                run_once(agent, args.user, thread_id, q, args.mode, show_steps,
                         auto_confirm=args.auto_confirm)
            continue
        run_once(agent, args.user, thread_id, question, args.mode, show_steps)


if __name__ == "__main__":
    main()
