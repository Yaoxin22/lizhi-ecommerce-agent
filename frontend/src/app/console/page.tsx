"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { AccountPanel } from "@/components/AccountPanel";
import { ConfirmCard } from "@/components/ConfirmCard";
import { Timeline } from "@/components/Timeline";
import { api, streamTurn, UnauthorizedError } from "@/lib/sse";
import type {
  AccountState,
  CaseGroup,
  PendingCard,
  StepEvent,
  Turn,
  UserInfo,
} from "@/lib/types";

function newThreadId(userId: string): string {
  return `${userId}-${Date.now().toString(36)}`;
}

function uid(): string {
  return Math.random().toString(36).slice(2, 10);
}

/**
 * 调试台（/console）。
 *
 * 只有后端 `EXPOSE_TRACE=1` 时才有数据：内部事件、账号切换、模式切换、
 * 数据重置、预设问题都只在这里出现。客户版首页（/）拿不到这些内容。
 */
export default function ConsolePage() {
  const router = useRouter();
  const [traceOn, setTraceOn] = useState<boolean | null>(null);
  const [users, setUsers] = useState<UserInfo[]>([]);
  const [cases, setCases] = useState<CaseGroup[]>([]);
  const [userId, setUserId] = useState("");
  const [mode, setMode] = useState<"multi" | "single">("multi");
  const [threadId, setThreadId] = useState("");
  const [state, setState] = useState<AccountState | null>(null);

  const [turns, setTurns] = useState<Turn[]>([]);
  const [activeTurnId, setActiveTurnId] = useState<string | null>(null);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);

  const chatEndRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const activeTurn = useMemo(
    () => turns.find((t) => t.id === activeTurnId) ?? turns[turns.length - 1] ?? null,
    [turns, activeTurnId],
  );

  const loadState = useCallback(async (tid: string) => {
    try {
      setState(await api.state(tid));
    } catch {
      /* 概览拿不到不影响主流程 */
    }
  }, []);

  useEffect(() => {
    api
      .me()
      .then(async (m) => {
        if (!m.user) {
          router.replace("/login");
          return;
        }
        setTraceOn(m.trace);
        if (!m.trace) return;
        setUserId(m.user.id);
        setThreadId(newThreadId(m.user.id));
        const [u, c] = await Promise.all([api.users(), api.cases()]);
        setUsers(u);
        setCases(c);
      })
      .catch((e) => {
        if (e instanceof UnauthorizedError) router.replace("/login");
        else setError(String(e));
      });
  }, [router]);

  useEffect(() => {
    if (threadId) loadState(threadId);
  }, [threadId, loadState]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);

  const patchTurn = useCallback((id: string, patch: Partial<Turn>) => {
    setTurns((prev) => prev.map((t) => (t.id === id ? { ...t, ...patch } : t)));
  }, []);

  const appendStep = useCallback((id: string, step: StepEvent) => {
    setTurns((prev) =>
      prev.map((t) => (t.id === id ? { ...t, steps: [...t.steps, step] } : t)),
    );
  }, []);

  const resetChat = (tid: string) => {
    setThreadId(tid);
    setTurns([]);
    setActiveTurnId(null);
    setError(null);
  };

  /** 调试台切账号走免密接口（仅 EXPOSE_TRACE=1 存在）。 */
  const switchUser = async (nextId: string) => {
    if (busy || nextId === userId) return;
    try {
      await api.debugSwitch(nextId);
      setUserId(nextId);
      resetChat(newThreadId(nextId));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const switchMode = (next: "multi" | "single") => {
    if (busy || next === mode) return;
    setMode(next);
    resetChat(newThreadId(userId));
  };

  const ask = async (question: string) => {
    const q = question.trim();
    if (!q || busy || !userId) return;

    const turnId = uid();
    setBusy(true);
    setError(null);
    setInput("");
    setTurns((prev) => [
      ...prev,
      {
        id: turnId,
        question: q,
        steps: [],
        answer: "",
        pending: null,
        usage: null,
        latencyMs: null,
        toolCalls: 0,
        handoffs: 0,
        stoppedReason: "",
        running: true,
      },
    ]);
    setActiveTurnId(turnId);

    const ac = new AbortController();
    abortRef.current = ac;

    try {
      const result = await streamTurn(
        "/api/chat",
        { thread_id: threadId, question: q, mode },
        (step) => appendStep(turnId, step),
        ac.signal,
      );
      patchTurn(turnId, {
        answer: result.answer,
        pending: (result.pending?.[0] as PendingCard) ?? null,
        usage: result.usage ?? null,
        latencyMs: result.latency_ms ?? null,
        toolCalls: result.tool_calls ?? 0,
        handoffs: result.handoffs ?? 0,
        stoppedReason: result.stopped_reason,
        running: false,
      });
      await loadState(threadId);
    } catch (e) {
      if (e instanceof UnauthorizedError) {
        router.replace("/login");
        return;
      }
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      patchTurn(turnId, { running: false, answer: `（出错了：${msg}）` });
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  const decide = async (turnId: string, approved: boolean) => {
    const turn = turns.find((t) => t.id === turnId);
    if (!turn?.pending || busy) return;

    setBusy(true);
    setError(null);
    const ac = new AbortController();
    abortRef.current = ac;

    try {
      const result = await streamTurn(
        "/api/confirm",
        {
          thread_id: threadId,
          approved,
          action_id: turn.pending.action_id,
          mode,
          question: turn.question,
        },
        (step) => appendStep(turnId, step),
        ac.signal,
      );

      const failed = (result.steps ?? []).some((s) => s.type === "action_failed");
      patchTurn(turnId, {
        answer: result.answer || turn.answer,
        decision: failed ? "failed" : approved ? "approved" : "rejected",
        decisionText: result.answer,
        latencyMs: result.latency_ms ?? null,
        stoppedReason: result.stopped_reason,
        running: false,
      });
      await loadState(threadId);
    } catch (e) {
      if (e instanceof UnauthorizedError) {
        router.replace("/login");
        return;
      }
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  const doReset = async () => {
    if (busy || resetting) return;
    setResetting(true);
    setError(null);
    try {
      await api.reset();
      const tid = newThreadId(userId);
      resetChat(tid);
      await loadState(tid);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setResetting(false);
    }
  };

  const stop = () => {
    abortRef.current?.abort();
    setBusy(false);
  };

  if (traceOn === null) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#f7f7f5] text-xs text-stone-400">
        加载中…
      </div>
    );
  }

  if (!traceOn) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#f7f7f5] px-4">
        <div className="max-w-md rounded-xl border border-stone-200 bg-white p-6 text-sm text-stone-700">
          <div className="font-semibold">调试模式未开启</div>
          <p className="mt-2 text-xs leading-relaxed text-stone-500">
            客户版默认不暴露 Agent 内部过程、账号切换与数据重置。
            要用调试台，请在项目根目录 <span className="font-mono">.env</span> 里设
            <span className="font-mono"> EXPOSE_TRACE=1</span> 后重启后端。
          </p>
          <Link
            href="/"
            className="mt-4 inline-block rounded-lg bg-stone-900 px-3 py-1.5 text-xs text-white"
          >
            返回客户版
          </Link>
        </div>
      </div>
    );
  }

  return (
    <div className="flex h-screen flex-col bg-[#f7f7f5] text-stone-900">
      <header className="flex shrink-0 flex-wrap items-center gap-3 border-b border-stone-200 bg-white px-4 py-2.5">
        <div className="flex items-center gap-2">
          <span className="text-base">🛠</span>
          <div>
            <div className="text-sm font-semibold leading-tight">小栗 · 调试台</div>
            <div className="text-[11px] text-stone-400">EXPOSE_TRACE=1 · 内部视图</div>
          </div>
        </div>

        <div className="ml-4 flex items-center gap-1.5">
          <span className="text-[11px] text-stone-400">账号</span>
          {users.map((u) => (
            <button
              key={u.id}
              type="button"
              disabled={busy}
              onClick={() => switchUser(u.id)}
              title={`${u.member_level} · ${u.order_count} 单`}
              className={`rounded px-2 py-1 text-xs transition ${
                u.id === userId
                  ? "bg-stone-900 text-white"
                  : "bg-stone-100 text-stone-600 hover:bg-stone-200"
              } disabled:opacity-50`}
            >
              {u.name}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-1.5">
          <span className="text-[11px] text-stone-400">模式</span>
          {(["multi", "single"] as const).map((m) => (
            <button
              key={m}
              type="button"
              disabled={busy}
              onClick={() => switchMode(m)}
              className={`rounded px-2 py-1 text-xs transition ${
                m === mode
                  ? "bg-stone-900 text-white"
                  : "bg-stone-100 text-stone-600 hover:bg-stone-200"
              } disabled:opacity-50`}
            >
              {m === "multi" ? "多 Agent" : "单 Agent 基线"}
            </button>
          ))}
        </div>

        <div className="ml-auto flex items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => resetChat(newThreadId(userId))}
            className="rounded border border-stone-200 px-2.5 py-1 text-xs text-stone-600 transition hover:bg-stone-50 disabled:opacity-50"
          >
            新会话
          </button>
          <button
            type="button"
            disabled={busy || resetting}
            onClick={doReset}
            className="rounded border border-stone-200 px-2.5 py-1 text-xs text-stone-600 transition hover:bg-stone-50 disabled:opacity-50"
          >
            {resetting ? "重置中…" : "重置数据"}
          </button>
          <Link
            href="/"
            className="rounded border border-stone-200 px-2.5 py-1 text-xs text-stone-600 transition hover:bg-stone-50"
          >
            客户版 →
          </Link>
        </div>
      </header>

      {error && (
        <div className="shrink-0 border-b border-rose-200 bg-rose-50 px-4 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-72 shrink-0 flex-col overflow-y-auto border-r border-stone-200 bg-white lg:flex">
          <div className="border-b border-stone-100 py-1">
            <AccountPanel state={state} />
          </div>

          <div className="px-4 py-3">
            <div className="text-[11px] text-stone-400">经典问题（点一下直接问）</div>
            <div className="mt-2 space-y-3">
              {cases.map((g) => (
                <div key={g.group}>
                  <div className="text-[11px] font-medium text-stone-600">{g.group}</div>
                  <div className="mt-1 space-y-1">
                    {g.items.map((it) => (
                      <button
                        key={it.label}
                        type="button"
                        disabled={busy}
                        onClick={() => ask(it.q)}
                        title={it.hint}
                        className="w-full rounded border border-stone-200 px-2 py-1.5 text-left transition hover:border-stone-300 hover:bg-stone-50 disabled:opacity-50"
                      >
                        <div className="text-xs text-stone-700">{it.label}</div>
                        <div className="mt-0.5 truncate text-[10px] text-stone-400">
                          {it.hint}
                        </div>
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </aside>

        <main className="flex min-w-0 flex-1 flex-col">
          <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
            {turns.length === 0 && (
              <div className="mx-auto mt-16 max-w-md text-center">
                <div className="text-3xl">🛠</div>
                <div className="mt-3 text-sm font-medium text-stone-700">调试台</div>
                <div className="mt-1.5 text-xs leading-relaxed text-stone-500">
                  这里能看到路由决策、每次工具调用、专家交接与校验结果。
                  客户版（/）看不到这些内容。
                </div>
              </div>
            )}

            <div className="mx-auto max-w-3xl space-y-6">
              {turns.map((t) => (
                <div key={t.id}>
                  <div className="flex justify-end">
                    <div className="max-w-[80%] rounded-2xl rounded-tr-sm bg-stone-900 px-3.5 py-2 text-sm leading-relaxed text-white">
                      {t.question}
                    </div>
                  </div>

                  <div className="mt-3 flex justify-start">
                    <div className="w-full max-w-[92%]">
                      <div className="mb-1 flex items-center gap-2">
                        <span className="text-xs font-medium text-stone-500">小栗</span>
                        {t.running && (
                          <span className="text-[11px] text-stone-400">思考中…</span>
                        )}
                        {!t.running && t.usage && (
                          <span className="text-[10px] text-stone-400">
                            {t.handoffs > 0 && `交接 ${t.handoffs} 次 · `}
                            工具 {t.toolCalls} 次 · {t.usage.total_tokens} token ·{" "}
                            {t.latencyMs} ms
                          </span>
                        )}
                      </div>

                      {t.answer ? (
                        <div className="whitespace-pre-wrap rounded-2xl rounded-tl-sm border border-stone-200 bg-white px-3.5 py-2.5 text-sm leading-relaxed text-stone-800">
                          {t.answer}
                        </div>
                      ) : (
                        t.running && (
                          <div className="rounded-2xl rounded-tl-sm border border-stone-200 bg-white px-3.5 py-2.5 text-sm text-stone-400">
                            正在查证…
                          </div>
                        )
                      )}

                      {t.pending && (
                        <ConfirmCard
                          card={t.pending}
                          decision={t.decision}
                          decisionText={t.decisionText}
                          busy={busy}
                          onDecide={(approved) => decide(t.id, approved)}
                        />
                      )}
                    </div>
                  </div>
                </div>
              ))}
              <div ref={chatEndRef} />
            </div>
          </div>

          <div className="shrink-0 border-t border-stone-200 bg-white px-4 py-3">
            <form
              className="mx-auto flex max-w-3xl gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                ask(input);
              }}
            >
              <input
                value={input}
                onChange={(e) => setInput(e.target.value)}
                disabled={busy}
                placeholder={
                  mode === "single"
                    ? "单 Agent 基线模式（无确认门）"
                    : "问点什么，比如：我上周买的那双乐福鞋想换大一码，可以吗？"
                }
                className="flex-1 rounded-lg border border-stone-300 px-3 py-2 text-sm outline-none transition focus:border-stone-500 disabled:bg-stone-50"
              />
              {busy ? (
                <button
                  type="button"
                  onClick={stop}
                  className="rounded-lg border border-stone-300 px-4 py-2 text-sm text-stone-700 transition hover:bg-stone-50"
                >
                  停止
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={!input.trim()}
                  className="rounded-lg bg-stone-900 px-4 py-2 text-sm font-medium text-white transition hover:bg-stone-700 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  发送
                </button>
              )}
            </form>
          </div>
        </main>

        <aside className="hidden w-96 shrink-0 flex-col border-l border-stone-200 bg-white xl:flex">
          <div className="flex shrink-0 items-center justify-between border-b border-stone-100 px-4 py-2.5">
            <div>
              <div className="text-xs font-semibold text-stone-800">Agent 思考过程</div>
              <div className="text-[10px] text-stone-400">
                路由 → 交接 → 工具 → 校验 → 确认门
              </div>
            </div>
            {activeTurn?.usage && (
              <span className="font-mono text-[10px] text-stone-400">
                {activeTurn.usage.total_tokens} tok
              </span>
            )}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">
            <Timeline steps={activeTurn?.steps ?? []} running={activeTurn?.running ?? false} />
          </div>
        </aside>
      </div>
    </div>
  );
}
