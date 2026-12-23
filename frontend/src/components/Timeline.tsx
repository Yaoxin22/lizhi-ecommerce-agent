"use client";

import { useState } from "react";
import type { StepEvent } from "@/lib/types";

/** 工具返回可能很长，默认折叠，点了才展开。 */
function ToolResultBlock({ content }: { content: string }) {
  const [open, setOpen] = useState(false);
  const preview = content.replace(/\s+/g, " ").slice(0, 140);
  const needFold = content.length > 140;

  return (
    <div className="mt-1">
      <div
        className={`text-[11px] leading-relaxed text-stone-500 ${
          open ? "whitespace-pre-wrap break-all" : "truncate"
        }`}
      >
        {open ? content : preview}
      </div>
      {needFold && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          className="mt-0.5 text-[11px] text-stone-400 underline-offset-2 hover:text-stone-700 hover:underline"
        >
          {open ? "收起" : `展开全部（${content.length} 字符）`}
        </button>
      )}
    </div>
  );
}

function Dot({ tone }: { tone: "sup" | "agent" | "tool" | "ok" | "warn" | "bad" }) {
  const map: Record<string, string> = {
    sup: "bg-violet-500",
    agent: "bg-sky-500",
    tool: "bg-stone-300",
    ok: "bg-emerald-500",
    warn: "bg-amber-500",
    bad: "bg-rose-500",
  };
  return <span className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${map[tone]}`} />;
}

function Row({
  tone,
  label,
  children,
}: {
  tone: "sup" | "agent" | "tool" | "ok" | "warn" | "bad";
  label: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="flex gap-2.5">
      <Dot tone={tone} />
      <div className="min-w-0 flex-1 pb-3">
        <div className="text-xs font-medium text-stone-800">{label}</div>
        {children}
      </div>
    </div>
  );
}

export function Timeline({ steps, running }: { steps: StepEvent[]; running: boolean }) {
  if (steps.length === 0 && !running) {
    return (
      <div className="px-4 py-8 text-center text-xs text-stone-400">
        提问后，这里会实时显示 Agent 的每一步决策
      </div>
    );
  }

  return (
    <div className="px-4 py-3">
      {steps.map((s, i) => {
        const key = `${i}-${s.type}`;

        switch (s.type) {
          case "route":
            return (
              <Row key={key} tone="sup" label={`路由决策 → ${s.next}`}>
                <div className="mt-0.5 text-[11px] leading-relaxed text-stone-500">
                  {s.reason}
                </div>
                {s.task && (
                  <div className="mt-1 rounded bg-violet-50 px-2 py-1 text-[11px] leading-relaxed text-violet-900">
                    <span className="text-violet-400">任务 </span>
                    {s.task}
                  </div>
                )}
              </Row>
            );

          case "route_error":
            return (
              <Row key={key} tone="bad" label="路由失败">
                <div className="mt-0.5 text-[11px] text-rose-600">{s.error}</div>
              </Row>
            );

          case "handoff":
            return (
              <Row key={key} tone="agent" label={`交接给 ${s.to}`}>
                <div className="mt-0.5 text-[11px] text-stone-500">{s.task}</div>
              </Row>
            );

          case "tool_call":
            return (
              <Row key={key} tone="tool" label={`调用 ${s.name}`}>
                <div className="mt-0.5 break-all font-mono text-[10px] text-stone-400">
                  {JSON.stringify(s.args ?? {})}
                </div>
              </Row>
            );

          case "tool_result":
            return (
              <Row key={key} tone="tool" label={`返回 ${s.name}`}>
                <ToolResultBlock content={s.content ?? ""} />
              </Row>
            );

          case "agent_done":
            return (
              <Row key={key} tone="ok" label={`${s.node} 完成`}>
                <div className="mt-0.5 text-[11px] text-stone-400">
                  用过工具：{(s.tools_used ?? []).join("、") || "无"}
                </div>
                <div className="mt-1 whitespace-pre-wrap rounded bg-stone-50 px-2 py-1.5 text-[11px] leading-relaxed text-stone-600">
                  {s.conclusion}
                </div>
              </Row>
            );

          case "agent_warning":
            return (
              <Row key={key} tone="bad" label={`${s.node} 异常`}>
                <div className="mt-0.5 text-[11px] text-rose-600">{s.error}</div>
              </Row>
            );

          case "pending_action":
            return (
              <Row key={key} tone="warn" label={`生成待确认操作 · ${s.impact?.操作 ?? ""}`}>
                <div className="mt-0.5 font-mono text-[10px] text-stone-400">
                  {s.action_id}
                </div>
              </Row>
            );

          case "draft":
            return (
              <Row key={key} tone="sup" label="Supervisor 写出答复草稿">
                <div className="mt-0.5 text-[11px] text-stone-500">{s.reason}</div>
              </Row>
            );

          case "verify":
            return s.passed ? (
              <Row key={key} tone="ok" label={`校验通过（第 ${s.attempt} 次）`} />
            ) : (
              <Row key={key} tone="bad" label={`校验未通过（第 ${s.attempt} 次）`}>
                <ul className="mt-1 space-y-1">
                  {(s.issues ?? []).map((iss, j) => (
                    <li
                      key={j}
                      className="rounded bg-rose-50 px-2 py-1 text-[11px] leading-relaxed text-rose-800"
                    >
                      <span className="font-mono text-[10px] text-rose-500">
                        {iss.code}
                      </span>
                      <span className="mx-1">·</span>
                      {iss.message}
                    </li>
                  ))}
                </ul>
                {s.fallback && (
                  <div className="mt-1 text-[11px] font-medium text-rose-600">
                    重写仍不通过，已降级为保守答复
                  </div>
                )}
              </Row>
            );

          case "await_confirmation":
            return (
              <Row key={key} tone="warn" label="等待用户确认">
                <div className="mt-0.5 text-[11px] text-stone-500">
                  图已挂起（interrupt），确认后才会真正执行
                </div>
              </Row>
            );

          case "action_executed":
            return (
              <Row key={key} tone="ok" label={`已执行 · ${s.action_id}`}>
                <div className="mt-0.5 break-all font-mono text-[10px] text-stone-400">
                  {JSON.stringify(s.result ?? {})}
                </div>
              </Row>
            );

          case "action_rejected":
            return (
              <Row key={key} tone="bad" label={`用户拒绝 · ${s.action_id}`} />
            );

          case "action_failed":
            return (
              <Row key={key} tone="bad" label={`执行失败 · ${s.action_id}`}>
                <div className="mt-0.5 text-[11px] text-rose-600">
                  {(s.error as unknown as { message?: string })?.message ?? "未知错误"}
                </div>
              </Row>
            );

          case "gate_done":
            return <Row key={key} tone="ok" label="确认门结束" />;

          case "answer":
            return (
              <Row key={key} tone="ok" label="最终答复已生成">
                <div className="mt-0.5 text-[11px] text-stone-400">来源：{s.node}</div>
              </Row>
            );

          default:
            return null;
        }
      })}

      {running && (
        <div className="flex items-center gap-2.5">
          <span className="mt-1.5 h-2 w-2 shrink-0 animate-pulse rounded-full bg-stone-400" />
          <span className="text-xs text-stone-400">Agent 思考中…</span>
        </div>
      )}
    </div>
  );
}
