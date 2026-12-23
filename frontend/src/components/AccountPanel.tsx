"use client";

import type { AccountState } from "@/lib/types";

const STATUS_TONE: Record<string, string> = {
  待发货: "bg-sky-50 text-sky-700",
  运输中: "bg-amber-50 text-amber-700",
  已签收: "bg-emerald-50 text-emerald-700",
  已完成: "bg-stone-100 text-stone-600",
  已取消: "bg-stone-100 text-stone-400",
  售后中: "bg-rose-50 text-rose-700",
};

/** 左侧账号概览：让演示时能随时对照「这个账号有哪些订单、记了什么偏好」。 */
export function AccountPanel({ state }: { state: AccountState | null }) {
  if (!state) {
    return (
      <div className="px-4 py-6 text-xs text-stone-400">加载账号信息…</div>
    );
  }

  const sizes = Object.entries(state.user.size_profile);

  return (
    <div className="space-y-4 px-4 py-3">
      <div>
        <div className="text-[11px] text-stone-400">当前登录</div>
        <div className="mt-0.5 flex items-baseline gap-2">
          <span className="text-sm font-semibold text-stone-900">
            {state.user.name}
          </span>
          <span className="rounded bg-stone-100 px-1.5 py-0.5 text-[10px] text-stone-600">
            {state.user.member_level}
          </span>
        </div>
        {sizes.length > 0 ? (
          <div className="mt-1.5 flex flex-wrap gap-1">
            {sizes.map(([k, v]) => (
              <span
                key={k}
                className="rounded border border-stone-200 px-1.5 py-0.5 text-[10px] text-stone-600"
              >
                {k} {v}
              </span>
            ))}
          </div>
        ) : (
          <div className="mt-1.5 text-[11px] text-stone-400">未填写尺码档案</div>
        )}
      </div>

      <div>
        <div className="text-[11px] text-stone-400">长期记忆</div>
        {state.memory.length === 0 ? (
          <div className="mt-1 text-[11px] text-stone-400">
            暂无。对小栗说「我平时穿 38 码的鞋，帮我记一下」试试
          </div>
        ) : (
          <ul className="mt-1 space-y-1">
            {state.memory.map((m) => (
              <li
                key={m.key}
                className="rounded border border-stone-200 px-2 py-1 text-[11px] text-stone-700"
              >
                <span className="text-stone-400">{m.key}</span>
                <span className="mx-1">·</span>
                {m.value}
              </li>
            ))}
          </ul>
        )}
      </div>

      <div>
        <div className="text-[11px] text-stone-400">最近订单</div>
        <ul className="mt-1 space-y-1">
          {state.orders.map((o) => (
            <li
              key={o.order_no}
              className="flex items-center justify-between gap-2 rounded border border-stone-200 px-2 py-1.5"
            >
              <div className="min-w-0">
                <div className="truncate font-mono text-[10px] text-stone-600">
                  {o.order_no}
                </div>
                <div className="text-[11px] text-stone-400">
                  ¥{Number(o.paid_amount).toFixed(2)}
                </div>
              </div>
              <span
                className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] ${
                  STATUS_TONE[o.status] ?? "bg-stone-100 text-stone-600"
                }`}
              >
                {o.status}
              </span>
            </li>
          ))}
        </ul>
      </div>

      {state.after_sales.length > 0 && (
        <div>
          <div className="text-[11px] text-stone-400">售后单</div>
          <ul className="mt-1 space-y-1">
            {state.after_sales.map((s) => (
              <li
                key={s.id}
                className="rounded border border-stone-200 px-2 py-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] text-stone-700">{s.type}</span>
                  <span className="rounded bg-rose-50 px-1.5 py-0.5 text-[10px] text-rose-700">
                    {s.status}
                  </span>
                </div>
                <div className="mt-0.5 font-mono text-[10px] text-stone-400">
                  {s.id} · {s.order_no}
                </div>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
