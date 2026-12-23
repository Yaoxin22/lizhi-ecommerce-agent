"use client";

import type { ThreadBrief } from "@/lib/types";

function when(value: string | null): string {
  if (!value) return "";
  const m = value.match(/(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})/);
  if (!m) return value.slice(0, 10);
  return `${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
}

/**
 * 左侧「历史会话」：新会话按钮 + 过往会话列表。
 *
 * 会话列表来自后端 `/api/threads`（只返回本人的），
 * 点一条就把那一轮的对话回放出来；点「新会话」换一个 thread_id。
 */
export function SessionsPanel({
  threads,
  currentThreadId,
  busy,
  onNew,
  onOpen,
}: {
  threads: ThreadBrief[];
  currentThreadId: string;
  busy: boolean;
  onNew: () => void;
  onOpen: (threadId: string) => void;
}) {
  return (
    <div className="border-b border-stone-200 px-4 py-3">
      <button
        type="button"
        disabled={busy}
        onClick={onNew}
        className="w-full rounded-lg bg-stone-900 px-3 py-2 text-xs font-medium text-white transition hover:bg-stone-700 disabled:cursor-not-allowed disabled:opacity-40"
      >
        + 新会话
      </button>

      <div className="mt-3 text-[11px] text-stone-400">历史会话</div>
      {threads.length === 0 ? (
        <div className="mt-1 text-[11px] text-stone-400">还没有历史会话</div>
      ) : (
        <ul className="mt-1.5 max-h-56 space-y-1 overflow-y-auto pr-0.5">
          {threads.map((t) => {
            const active = t.thread_id === currentThreadId;
            return (
              <li key={t.thread_id}>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onOpen(t.thread_id)}
                  className={`w-full rounded-lg px-2 py-1.5 text-left transition disabled:opacity-50 ${
                    active
                      ? "bg-stone-100 text-stone-900"
                      : "text-stone-600 hover:bg-stone-50"
                  }`}
                >
                  <div className="truncate text-xs">{t.title}</div>
                  <div className="mt-0.5 text-[10px] text-stone-400">
                    {when(t.updated_at)}
                    {active && " · 当前"}
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
