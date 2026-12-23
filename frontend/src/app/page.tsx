"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { ConfirmCard } from "@/components/ConfirmCard";
import { MyPanel } from "@/components/MyPanel";
import { SessionsPanel } from "@/components/SessionsPanel";
import { api, streamTurn, UnauthorizedError } from "@/lib/sse";
import type { AccountState, ChatMessage, PendingCard, ThreadBrief } from "@/lib/types";

interface Turn {
  id: string;
  question: string;
  answer: string;
  running: boolean;
}

interface Resolved {
  card: PendingCard;
  decision: "approved" | "rejected" | "failed";
  text: string;
}

const STARTERS = [
  "我的快递到哪了？",
  "过了七天还能退货吗？",
  "我买的那件大衣想退货，能退多少？",
];

function uid(): string {
  return Math.random().toString(36).slice(2, 10);
}

function newThreadId(): string {
  return `c-${Date.now().toString(36)}`;
}

/**
 * 客户版首页。
 *
 * 刻意不展示：Agent 内部过程（路由 / 工具 / 校验 / token / 耗时）、
 * 账号切换、单 Agent 对照、数据重置、调试预设问题。
 * 后端在服务端就把这些内容剔掉了，前端拿不到。
 */
export default function Home() {
  const router = useRouter();
  const [userName, setUserName] = useState("");
  const [ready, setReady] = useState(false);
  const [threadId, setThreadId] = useState(newThreadId);
  const [state, setState] = useState<AccountState | null>(null);

  const [turns, setTurns] = useState<Turn[]>([]);
  const [resolved, setResolved] = useState<Resolved[]>([]);
  const [threads, setThreads] = useState<ThreadBrief[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [forgetting, setForgetting] = useState<string | null>(null);

  const chatEndRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const toLogin = useCallback(() => {
    router.replace("/login");
  }, [router]);

  const loadState = useCallback(
    async (tid: string) => {
      try {
        setState(await api.state(tid));
      } catch (e) {
        if (e instanceof UnauthorizedError) toLogin();
      }
    },
    [toLogin],
  );

  /** 历史会话列表（只返回本人的）。失败不影响主流程。 */
  const loadThreads = useCallback(async () => {
    try {
      setThreads(await api.threads());
    } catch (e) {
      if (e instanceof UnauthorizedError) toLogin();
    }
  }, [toLogin]);

  /** 把后端存的扁平消息还原成一轮一轮的对话 */
  const toTurns = (messages: ChatMessage[]): Turn[] => {
    const out: Turn[] = [];
    for (const m of messages) {
      if (m.role === "user") {
        out.push({ id: uid(), question: m.content, answer: "", running: false });
      } else if (out.length > 0) {
        out[out.length - 1] = { ...out[out.length - 1], answer: m.content };
      } else {
        // 确认操作产生的答复没有对应的提问，单独成一条
        out.push({ id: uid(), question: "（确认操作）", answer: m.content, running: false });
      }
    }
    return out;
  };

  const openThread = async (tid: string) => {
    if (busy || tid === threadId) return;
    setError(null);
    try {
      const { messages } = await api.threadMessages(tid);
      setThreadId(tid); // 触发下面的 effect 重新拉 /api/state
      setTurns(toTurns(messages));
      setResolved([]);
    } catch (e) {
      if (e instanceof UnauthorizedError) {
        toLogin();
        return;
      }
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  useEffect(() => {
    api
      .me()
      .then((m) => {
        if (!m.user) {
          toLogin();
          return;
        }
        setUserName(m.user.name);
        setReady(true);
        loadState(threadId);
        loadThreads();
      })
      .catch(() => toLogin());
  }, [toLogin, loadState, loadThreads, threadId]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns, resolved]);

  const ask = async (question: string) => {
    const q = question.trim();
    if (!q || busy) return;

    const turnId = uid();
    setBusy(true);
    setError(null);
    setInput("");
    setTurns((prev) => [...prev, { id: turnId, question: q, answer: "", running: true }]);

    const ac = new AbortController();
    abortRef.current = ac;

    try {
      const result = await streamTurn(
        "/api/chat",
        { thread_id: threadId, question: q },
        () => {}, // 客户版不消费过程事件
        ac.signal,
      );
      setTurns((prev) =>
        prev.map((t) =>
          t.id === turnId ? { ...t, answer: result.answer, running: false } : t,
        ),
      );
      await loadState(threadId);
      await loadThreads(); // 新会话第一轮问完就要出现在历史列表里
    } catch (e) {
      if (e instanceof UnauthorizedError) {
        toLogin();
        return;
      }
      const msg = e instanceof Error ? e.message : String(e);
      setError(msg);
      setTurns((prev) =>
        prev.map((t) =>
          t.id === turnId ? { ...t, answer: "抱歉，这次没能处理成功，请稍后再试。", running: false } : t,
        ),
      );
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  const decide = async (card: PendingCard, approved: boolean) => {
    if (busy) return;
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
          action_id: card.action_id, // 一次点击只执行这一张
        },
        () => {},
        ac.signal,
      );
      const failed = (result.steps ?? []).some((s) => s.type === "action_failed");
      setResolved((prev) => [
        ...prev,
        {
          card,
          decision: failed ? "failed" : approved ? "approved" : "rejected",
          text: result.answer,
        },
      ]);
      await loadState(threadId);
      await loadThreads();
    } catch (e) {
      if (e instanceof UnauthorizedError) {
        toLogin();
        return;
      }
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
      abortRef.current = null;
    }
  };

  const forget = async (key: string) => {
    if (forgetting) return;
    setForgetting(key);
    try {
      await api.forgetMemory(key);
      await loadState(threadId);
    } catch (e) {
      if (e instanceof UnauthorizedError) {
        toLogin();
        return;
      }
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setForgetting(null);
    }
  };

  const newChat = () => {
    if (busy) return;
    setThreadId(newThreadId());
    setTurns([]);
    setResolved([]);
    setError(null);
  };

  const logout = async () => {
    try {
      await api.logout();
    } catch {
      /* 无论如何都回登录页 */
    }
    toLogin();
  };

  const stop = () => {
    abortRef.current?.abort();
    setBusy(false);
  };

  if (!ready) {
    return (
      <div className="flex h-screen items-center justify-center bg-[#f7f7f5] text-xs text-stone-400">
        加载中…
      </div>
    );
  }

  const pending = state?.pending ?? [];

  return (
    <div className="flex h-screen flex-col bg-[#f7f7f5] text-stone-900">
      <header className="flex shrink-0 items-center gap-3 border-b border-stone-200 bg-white px-4 py-2.5">
        <span className="text-base">🌰</span>
        <div>
          <div className="text-sm font-semibold leading-tight">小栗 · 智能客服</div>
          <div className="text-[11px] text-stone-400">栗子衣橱</div>
        </div>

        <div className="ml-auto flex items-center gap-3">
          <span className="text-xs text-stone-600">{userName}</span>
          <button
            type="button"
            onClick={logout}
            className="rounded border border-stone-200 px-2.5 py-1 text-xs text-stone-600 transition hover:bg-stone-50"
          >
            退出登录
          </button>
        </div>
      </header>

      {error && (
        <div className="shrink-0 border-b border-rose-200 bg-rose-50 px-4 py-2 text-xs text-rose-700">
          {error}
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        <aside className="hidden w-72 shrink-0 overflow-y-auto border-r border-stone-200 bg-white lg:block">
          <SessionsPanel
            threads={threads}
            currentThreadId={threadId}
            busy={busy}
            onNew={newChat}
            onOpen={openThread}
          />
          <MyPanel state={state} onForget={forget} forgetting={forgetting} />
        </aside>

        <main className="flex min-w-0 flex-1 flex-col">
          <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
            {turns.length === 0 && resolved.length === 0 && (
              <div className="mx-auto mt-16 max-w-md text-center">
                <div className="text-3xl">🌰</div>
                <div className="mt-3 text-sm font-medium text-stone-700">
                  你好，我是小栗
                </div>
                <div className="mt-1.5 text-xs leading-relaxed text-stone-500">
                  我可以帮你查订单、追物流、算退款、判断能不能退换。
                  <br />
                  涉及取消订单、改地址、提交售后单时，我会先把影响列出来，等你确认。
                </div>
                <div className="mt-5 text-[11px] text-stone-400">你可以这样问</div>
                <div className="mt-2 flex flex-wrap justify-center gap-2">
                  {STARTERS.map((q) => (
                    <button
                      key={q}
                      type="button"
                      disabled={busy}
                      onClick={() => ask(q)}
                      className="rounded-full border border-stone-200 bg-white px-3 py-1.5 text-xs text-stone-600 transition hover:border-stone-300 hover:bg-stone-50 disabled:opacity-50"
                    >
                      {q}
                    </button>
                  ))}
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
                      <div className="mb-1 text-xs font-medium text-stone-500">小栗</div>
                      {t.answer ? (
                        <div className="whitespace-pre-wrap rounded-2xl rounded-tl-sm border border-stone-200 bg-white px-3.5 py-2.5 text-sm leading-relaxed text-stone-800">
                          {t.answer}
                        </div>
                      ) : (
                        t.running && (
                          <div className="rounded-2xl rounded-tl-sm border border-stone-200 bg-white px-3.5 py-2.5 text-sm text-stone-400">
                            正在处理…
                          </div>
                        )
                      )}
                    </div>
                  </div>
                </div>
              ))}

              {resolved.length > 0 && (
                <div className="mx-auto max-w-3xl">
                  <div className="mb-1 text-[11px] text-stone-400">已处理的操作</div>
                  {resolved.map((r) => (
                    <ConfirmCard
                      key={r.card.action_id}
                      card={r.card}
                      decision={r.decision}
                      decisionText={r.text}
                      busy={busy}
                      onDecide={() => {}}
                    />
                  ))}
                </div>
              )}

              <div ref={chatEndRef} />
            </div>
          </div>

          {/* 待确认操作：数据来自后端（会话里全部 pending 提案），不是前端自己拼的 */}
          {pending.length > 0 && (
            <div className="shrink-0 border-t border-amber-200 bg-amber-50/40 px-4 py-3">
              <div className="mx-auto max-w-3xl">
                <div className="mb-1 text-[11px] font-medium text-amber-800">
                  有 {pending.length} 项操作需要你确认
                </div>
                {pending.map((card) => (
                  <ConfirmCard
                    key={card.action_id}
                    card={card}
                    busy={busy}
                    onDecide={(approved) => decide(card, approved)}
                  />
                ))}
              </div>
            </div>
          )}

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
                placeholder="有什么可以帮你？"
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
      </div>
    </div>
  );
}
