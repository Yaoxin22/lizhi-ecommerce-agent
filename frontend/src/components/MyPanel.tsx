"use client";

import { useState } from "react";
import type { AccountState, CouponBrief, OrderBrief, ShipmentBrief } from "@/lib/types";

const STATUS_TONE: Record<string, string> = {
  待发货: "bg-sky-50 text-sky-700",
  运输中: "bg-amber-50 text-amber-700",
  已签收: "bg-emerald-50 text-emerald-700",
  已完成: "bg-stone-100 text-stone-600",
  已取消: "bg-stone-100 text-stone-400",
  售后中: "bg-rose-50 text-rose-700",
};

/** 只显示月-日，订单号太长、日期太长都会挤掉商品名 */
function shortDate(value?: string | null): string {
  if (!value) return "";
  const m = value.match(/(\d{4})-(\d{2})-(\d{2})/);
  return m ? `${m[2]}-${m[3]}` : value.slice(0, 10);
}

/** 折叠抽屉：标题 + 数量，点一下展开/收起 */
function Section({
  title,
  count,
  hint,
  defaultOpen = false,
  children,
}: {
  title: string;
  count?: number;
  hint?: string;
  defaultOpen?: boolean;
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="border-t border-stone-100 pt-3">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="flex w-full items-center gap-2 text-left"
      >
        <span
          className={`text-[11px] text-stone-400 transition-transform ${
            open ? "rotate-90" : ""
          }`}
        >
          ▶
        </span>
        <span className="text-xs font-medium text-stone-700">{title}</span>
        {count !== undefined && (
          <span className="rounded-full bg-stone-100 px-1.5 py-0.5 text-[10px] text-stone-500">
            {count}
          </span>
        )}
        {hint && !open && (
          <span className="ml-auto truncate text-[10px] text-stone-400">{hint}</span>
        )}
      </button>
      {open && <div className="mt-2">{children}</div>}
    </div>
  );
}

/** 一张订单卡：商品名在前，订单号退到次要位置——订单号认不出是哪一单 */
function OrderCard({ order }: { order: OrderBrief }) {
  const items = order.items ?? [];
  const totalQty = items.reduce((sum, it) => sum + (it.quantity || 0), 0);
  const first = items[0];
  const rest = items.length - 1;

  return (
    <li className="rounded-lg border border-stone-200 px-2.5 py-2">
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-xs font-medium text-stone-800">
            {first ? first.title : "订单"}
            {rest > 0 && (
              <span className="ml-1 font-normal text-stone-400">等 {items.length} 件</span>
            )}
          </div>
          {first && (
            <div className="mt-0.5 truncate text-[10px] text-stone-500">
              {[first.color, first.size, `×${first.quantity}`].filter(Boolean).join(" · ")}
              {totalQty > (first.quantity || 0) && `（共 ${totalQty} 件）`}
            </div>
          )}
        </div>
        <span
          className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] ${
            STATUS_TONE[order.status] ?? "bg-stone-100 text-stone-600"
          }`}
        >
          {order.status}
        </span>
      </div>
      <div className="mt-1.5 flex items-center justify-between text-[10px] text-stone-400">
        <span className="font-mono">{order.order_no}</span>
        <span>
          {shortDate(order.created_at)} · 实付 ¥{Number(order.paid_amount).toFixed(2)}
        </span>
      </div>
    </li>
  );
}

/** 在途包裹：最新一条轨迹；异常件整张卡标红 */
function ShipmentCard({ s }: { s: ShipmentBrief }) {
  const bad = Boolean(s.abnormal);
  return (
    <li
      className={`rounded-lg border px-2.5 py-2 ${
        bad ? "border-rose-200 bg-rose-50/40" : "border-stone-200"
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate text-xs font-medium text-stone-800">{s.item_title}</div>
          <div className="mt-0.5 truncate text-[10px] text-stone-500">
            {[s.carrier, s.logistics_no].filter(Boolean).join(" · ")}
          </div>
        </div>
        {bad && (
          <span className="shrink-0 rounded bg-rose-100 px-1.5 py-0.5 text-[10px] text-rose-700">
            异常
          </span>
        )}
      </div>
      {s.last_trace ? (
        <div className="mt-1.5 text-[11px] leading-relaxed text-stone-600">
          <span className={bad ? "text-rose-700" : "text-stone-700"}>
            {s.last_trace.description}
          </span>
          <div className="mt-0.5 text-[10px] text-stone-400">
            {s.last_trace.location ? `${s.last_trace.location} · ` : ""}
            {shortDate(s.last_trace.time)} {s.last_trace.time?.slice(11, 16) ?? ""}
          </div>
        </div>
      ) : (
        <div className="mt-1.5 text-[11px] text-stone-400">暂无物流轨迹</div>
      )}
    </li>
  );
}

const COUPON_TONE: Record<CouponBrief["status"], string> = {
  unused: "bg-amber-50 text-amber-700",
  used: "bg-stone-100 text-stone-400",
  expired: "bg-stone-100 text-stone-400",
};

const COUPON_LABEL: Record<CouponBrief["status"], string> = {
  unused: "未使用",
  used: "已使用",
  expired: "已过期",
};

/** 一张优惠券：面额在前，使用条件与有效期在后 */
function CouponCard({ c }: { c: CouponBrief }) {
  const dim = c.status !== "unused";
  return (
    <li
      className={`rounded-lg border px-2.5 py-2 ${
        dim ? "border-stone-100 bg-stone-50/60" : "border-amber-200 bg-amber-50/30"
      }`}
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div
            className={`truncate text-xs font-medium ${
              dim ? "text-stone-400" : "text-stone-800"
            }`}
          >
            {c.name}
          </div>
          <div className="mt-0.5 text-[10px] text-stone-400">
            满 ¥{Number(c.threshold).toFixed(0)} 可用
            {c.category ? ` · 限${c.category}` : " · 全店"}
            {c.valid_to ? ` · 至 ${shortDate(c.valid_to)}` : ""}
          </div>
        </div>
        <span
          className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] ${COUPON_TONE[c.status]}`}
        >
          {COUPON_LABEL[c.status]}
        </span>
      </div>
    </li>
  );
}

/**
 * 客户版左侧面板：我的账号 + 折叠抽屉（订单 / 物流 / 售后 / 优惠券 / 偏好）。
 *
 * 展示的都是**本人**数据（后端按会话里的 user_id 查），
 * 长期偏好提供删除入口——用户有权撤回被记住的信息。
 */
export function MyPanel({
  state,
  onForget,
  forgetting,
}: {
  state: AccountState | null;
  onForget?: (key: string) => void;
  forgetting?: string | null;
}) {
  if (!state) {
    return <div className="px-4 py-6 text-xs text-stone-400">加载中…</div>;
  }

  const sizes = Object.entries(state.user.size_profile);
  const shipments = state.shipments ?? [];
  const coupons = state.coupons ?? [];
  const unusedCoupons = coupons.filter((c) => c.status === "unused");
  const abnormalCount = shipments.filter((s) => s.abnormal).length;

  return (
    <div className="space-y-3 px-4 py-4">
      <div>
        <div className="text-[11px] text-stone-400">我的账号</div>
        <div className="mt-0.5 flex items-baseline gap-2">
          <span className="text-sm font-semibold text-stone-900">{state.user.name}</span>
          <span className="rounded bg-stone-100 px-1.5 py-0.5 text-[10px] text-stone-600">
            {state.user.member_level}
          </span>
        </div>
        {sizes.length > 0 && (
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
        )}
      </div>

      <Section
        title="我的订单"
        count={state.orders.length}
        hint={state.orders[0] ? `${state.orders[0].status}` : undefined}
      >
        {state.orders.length === 0 ? (
          <div className="text-[11px] text-stone-400">还没有订单</div>
        ) : (
          <ul className="space-y-1.5">
            {state.orders.map((o) => (
              <OrderCard key={o.order_no} order={o} />
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="物流追踪"
        count={shipments.length}
        hint={abnormalCount > 0 ? `${abnormalCount} 件异常` : undefined}
        defaultOpen={abnormalCount > 0}
      >
        {shipments.length === 0 ? (
          <div className="text-[11px] text-stone-400">没有在途包裹</div>
        ) : (
          <ul className="space-y-1.5">
            {shipments.map((s) => (
              <ShipmentCard key={s.order_no} s={s} />
            ))}
          </ul>
        )}
      </Section>

      <Section title="售后进度" count={state.after_sales.length}>
        {state.after_sales.length === 0 ? (
          <div className="text-[11px] text-stone-400">没有进行中的售后</div>
        ) : (
          <ul className="space-y-1.5">
            {state.after_sales.map((s) => (
              <li key={s.id} className="rounded-lg border border-stone-200 px-2.5 py-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-xs font-medium text-stone-800">
                    {s.item_title || s.type}
                  </span>
                  <span className="shrink-0 rounded bg-rose-50 px-1.5 py-0.5 text-[10px] text-rose-700">
                    {s.status}
                  </span>
                </div>
                <div className="mt-1 flex items-center justify-between text-[10px] text-stone-400">
                  <span className="font-mono">{s.order_no}</span>
                  <span>
                    {s.type}
                    {s.refund_amount != null && ` · ¥${Number(s.refund_amount).toFixed(2)}`}
                  </span>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section
        title="我的优惠券"
        count={unusedCoupons.length}
        hint={unusedCoupons.length === 0 ? "暂无可用" : `可用 ${unusedCoupons.length} 张`}
      >
        {coupons.length === 0 ? (
          <div className="text-[11px] text-stone-400">还没有优惠券</div>
        ) : (
          <>
            <ul className="space-y-1.5">
              {(unusedCoupons.length > 0 ? unusedCoupons : coupons).map((c, i) => (
                <CouponCard key={`${c.name}-${i}`} c={c} />
              ))}
            </ul>
            {unusedCoupons.length > 0 && coupons.length > unusedCoupons.length && (
              <div className="mt-1.5 text-[10px] text-stone-400">
                另有 {coupons.length - unusedCoupons.length} 张已使用或已过期
              </div>
            )}
          </>
        )}
      </Section>

      <Section title="小栗记住的我的偏好" count={state.memory.length}>
        {state.memory.length === 0 ? (
          <div className="text-[11px] leading-relaxed text-stone-400">
            还没有。你可以说「我平时穿 38 码的鞋，帮我记一下」，下次会话我也会记得。
          </div>
        ) : (
          <>
            <ul className="space-y-1">
              {state.memory.map((m) => (
                <li
                  key={m.key}
                  className="flex items-center justify-between gap-2 rounded border border-stone-200 px-2 py-1"
                >
                  <div className="min-w-0 text-[11px] text-stone-700">
                    <span className="text-stone-400">{m.key}</span>
                    <span className="mx-1">·</span>
                    {m.value}
                  </div>
                  {onForget && (
                    <button
                      type="button"
                      disabled={forgetting === m.key}
                      onClick={() => onForget(m.key)}
                      className="shrink-0 rounded px-1.5 py-0.5 text-[10px] text-stone-400 transition hover:bg-stone-100 hover:text-rose-600 disabled:opacity-50"
                    >
                      {forgetting === m.key ? "删除中…" : "删除"}
                    </button>
                  )}
                </li>
              ))}
            </ul>
            <div className="mt-1 text-[10px] text-stone-400">
              这些是你明确告诉过小栗的，随时可以删除。
            </div>
          </>
        )}
      </Section>
    </div>
  );
}
