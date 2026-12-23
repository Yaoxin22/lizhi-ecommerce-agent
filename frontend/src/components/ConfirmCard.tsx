"use client";

import type { PendingCard } from "@/lib/types";

function AddressBlock({ title, addr }: { title: string; addr: Record<string, string> }) {
  return (
    <div className="rounded border border-stone-200 bg-white px-2.5 py-2">
      <div className="text-[10px] text-stone-400">{title}</div>
      <div className="mt-0.5 text-xs text-stone-800">
        {addr.省市区} {addr.详细地址}
      </div>
      <div className="mt-0.5 text-[11px] text-stone-500">
        {addr.收件人} · {addr.手机}
      </div>
    </div>
  );
}

/**
 * 写操作确认卡片。
 *
 * 设计上刻意把「不可逆」放在最显眼的位置：用户需要先看清影响，再决定。
 * 按钮只在 pending 状态下可点；已作出决定后卡片变成只读留痕。
 */
export function ConfirmCard({
  card,
  decision,
  decisionText,
  busy,
  onDecide,
}: {
  card: PendingCard;
  decision?: "approved" | "rejected" | "failed";
  decisionText?: string;
  busy: boolean;
  onDecide: (approved: boolean) => void;
}) {
  const im = card.impact;
  const decided = decision !== undefined;

  return (
    <div
      className={`mt-3 overflow-hidden rounded-lg border ${
        decided ? "border-stone-200 bg-stone-50" : "border-amber-300 bg-amber-50/60"
      }`}
    >
      <div
        className={`flex items-center justify-between px-3 py-2 ${
          decided ? "bg-stone-100" : "bg-amber-100/80"
        }`}
      >
        <div className="flex items-center gap-2">
          <span className="text-sm">{decided ? "✓" : "⚠"}</span>
          <span className="text-xs font-semibold text-stone-800">
            {decided ? `已处理 · ${im.操作}` : `待确认操作 · ${im.操作}`}
          </span>
        </div>
      </div>

      <div className="space-y-2.5 px-3 py-3">
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs">
          <span className="text-stone-500">
            订单号 <span className="font-mono text-stone-800">{im.订单号}</span>
          </span>
          {im.售后类型 && (
            <span className="text-stone-500">
              类型 <span className="text-stone-800">{im.售后类型}</span>
            </span>
          )}
          {im.原因 && (
            <span className="text-stone-500">
              原因 <span className="text-stone-800">{im.原因}</span>
            </span>
          )}
        </div>

        {im.金额 !== undefined && im.金额 !== null && (
          <div className="rounded border border-stone-200 bg-white px-2.5 py-2">
            <div className="flex items-baseline gap-2">
              <span className="text-[11px] text-stone-500">金额</span>
              <span className="text-base font-semibold text-stone-900">
                ¥{Number(im.金额).toFixed(2)}
              </span>
            </div>
            {im.金额说明 && (
              <div className="mt-0.5 text-[11px] text-stone-500">{im.金额说明}</div>
            )}
          </div>
        )}

        {im.原地址 && im.新地址 && (
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <AddressBlock title="原地址" addr={im.原地址} />
            <AddressBlock title="新地址" addr={im.新地址} />
          </div>
        )}

        {(im.影响 ?? []).length > 0 && (
          <div>
            <div className="text-[11px] font-medium text-stone-600">执行后影响</div>
            <ul className="mt-1 space-y-1">
              {(im.影响 ?? []).map((x, i) => (
                <li key={i} className="flex gap-1.5 text-xs leading-relaxed text-stone-700">
                  <span className="text-stone-400">·</span>
                  <span>{x}</span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {(im.政策依据 ?? []).length > 0 && (
          <div className="rounded bg-white px-2.5 py-2">
            <div className="text-[11px] text-stone-400">政策依据</div>
            <ul className="mt-1 space-y-0.5">
              {(im.政策依据 ?? []).map((x, i) => (
                <li key={i} className="text-[11px] leading-relaxed text-stone-600">
                  {x}
                </li>
              ))}
            </ul>
          </div>
        )}

        {decided ? (
          <div
            className={`rounded px-2.5 py-2 text-xs leading-relaxed ${
              decision === "approved"
                ? "bg-emerald-50 text-emerald-800"
                : decision === "rejected"
                  ? "bg-stone-200/70 text-stone-700"
                  : "bg-rose-50 text-rose-800"
            }`}
          >
            {decisionText ||
              (decision === "approved"
                ? "已确认并执行"
                : decision === "rejected"
                  ? "已拒绝，订单未发生任何变更"
                  : "执行失败")}
          </div>
        ) : (
          <div className="flex items-center gap-2 pt-1">
            <button
              type="button"
              disabled={busy}
              onClick={() => onDecide(true)}
              className="rounded bg-stone-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-stone-700 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {busy ? "处理中…" : "确认执行"}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => onDecide(false)}
              className="rounded border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-50 disabled:cursor-not-allowed disabled:opacity-50"
            >
              拒绝
            </button>
            <span className="ml-auto text-[11px] text-stone-500">
              确认前不会改动任何数据
            </span>
          </div>
        )}
      </div>
    </div>
  );
}
