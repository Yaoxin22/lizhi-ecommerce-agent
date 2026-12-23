"""业务规则引擎：纯函数，不碰数据库、不依赖大模型。

把「钱怎么算」从 Agent 里剥出来单独放，有三个好处：
1. 金额计算可单元测试，不受模型输出影响；
2. Agent 只负责「什么时候该算」，规则负责「算得对不对」；
3. 面试时能清楚讲边界：模型不参与任何金额运算。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

# ---- 运费 ----
FREE_SHIPPING_THRESHOLD = 99.0
SHIPPING_FEE = 12.0

# ---- 售后期限 ----
RETURN_WINDOW_DAYS = 7            # 七天无理由：签收次日起 7 个自然日
QUALITY_WINDOW_DAYS = 15          # 质量问题：签收次日起 15 个自然日
PRICE_PROTECT_DAYS = 15           # 价保：支付后 15 个自然日
EXCHANGE_MAX_TIMES = 1            # 每单最多换货次数
RETURN_SHIPPING_COMPENSATION = 12.0   # 质量问题寄回运费补偿

QUALITY_REASONS = {"质量问题", "质量", "破损", "瑕疵", "做工问题", "开线", "掉色"}


def round2(x: float) -> float:
    return round(float(x) + 1e-9, 2)


def allocate(total: float, weights: list[float]) -> list[float]:
    """把 total 按 weights 等比分摊到每一项，精确到分，尾差由最后一项承担。"""
    if total <= 0 or sum(weights) <= 0:
        return [0.0] * len(weights)
    s = sum(weights)
    allocs = [round2(total * w / s) for w in weights]
    diff = round2(total - sum(allocs))
    allocs[-1] = round2(allocs[-1] + diff)
    return allocs


def member_discount(item_subtotal: float, rate: float) -> float:
    return round2(item_subtotal * rate)


def shipping_fee(after_member_amount: float) -> float:
    return 0.0 if after_member_amount >= FREE_SHIPPING_THRESHOLD else SHIPPING_FEE


def return_deadline(delivered_at: datetime, window_days: int = RETURN_WINDOW_DAYS) -> datetime:
    """签收次日起 N 个自然日 -> 截止到第 N+1 天的 00:00。"""
    return datetime.combine(
        delivered_at.date() + timedelta(days=window_days + 1), datetime.min.time()
    )


def price_protect_deadline(paid_at: datetime) -> datetime:
    return paid_at + timedelta(days=PRICE_PROTECT_DAYS)


def is_quality_reason(reason: str | None) -> bool:
    if not reason:
        return False
    return any(k in reason for k in QUALITY_REASONS)


# --------------------------------------------------------------------------
# 退款试算
# --------------------------------------------------------------------------

def compute_refund(
    *,
    order: dict[str, Any],
    items: list[dict[str, Any]],
    return_item_ids: list[str] | None,
    reason: str | None,
    coupon: dict[str, Any] | None,
    now: datetime,
) -> dict[str, Any]:
    """按政策计算退款预览金额。

    order: orders 表一行；items: 该订单全部订单项；return_item_ids: 要退的订单项 id，None 表示整单退。
    """
    quality = is_quality_reason(reason)
    window_days = QUALITY_WINDOW_DAYS if quality else RETURN_WINDOW_DAYS
    delivered_at = _parse(order.get("delivered_at"))

    result: dict[str, Any] = {
        "订单号": order["order_no"],
        "申请类型": "退货退款",
        "退货原因": reason or "未填写",
        "是否质量问题": quality,
        "政策依据": [],
        "notes": [],
    }

    if delivered_at is None:
        result["eligible"] = False
        result["ineligible_reason"] = "订单尚未签收，无法按签收后规则计算退货退款"
        return result

    deadline = return_deadline(delivered_at, window_days)
    days_since = (now.date() - delivered_at.date()).days
    within = now <= deadline
    result["期限"] = {
        "签收时间": order["delivered_at"],
        "距签收天数": days_since,
        "可申请截止": deadline.strftime("%Y-%m-%d %H:%M:%S"),
        "适用期限": f"{'质量问题 ' if quality else '七天无理由 '}{window_days} 天",
        "是否在期限内": within,
    }

    if not within:
        result["eligible"] = False
        result["ineligible_reason"] = (
            f"已超过{('质量问题' if quality else '七天无理由')}期限"
            f"（截止 {deadline:%Y-%m-%d}），无法自助申请"
        )
        result["notes"].append(
            "若为质量问题且在签收后 15 日内，可改按质量问题重新试算；"
            "超期需转人工客服登记，商家不承诺通过"
        )
        return result

    if return_item_ids is None:
        return_items = items
        remaining_items: list[dict[str, Any]] = []
    else:
        return_items = [i for i in items if i["id"] in set(return_item_ids)]
        remaining_items = [i for i in items if i["id"] not in set(return_item_ids)]
    if not return_items:
        result["eligible"] = False
        result["ineligible_reason"] = "未找到要退货的订单项"
        return result

    full_return = len(remaining_items) == 0
    gross = round2(sum(i["final_paid"] for i in return_items))
    result["政策依据"].append("《退款金额计算规则》第2条：退款=商品实付金额（已扣除分摊的会员折扣与优惠券折扣）")

    # 满减回退
    clawback = 0.0
    clawback_reason = None
    if coupon and float(order.get("coupon_discount") or 0) > 0 and not full_return:
        if coupon["type"] == "category":
            scope_items = [i for i in remaining_items if i.get("category") == coupon["category"]]
        else:
            scope_items = remaining_items
        scope_amount = round2(
            sum(i["item_subtotal"] - i["allocated_member_discount"] for i in scope_items)
        )
        threshold = float(coupon["threshold"])
        if scope_amount < threshold:
            clawback = round2(sum(i["allocated_coupon_discount"] for i in scope_items))
            clawback_reason = (
                f"部分退货后剩余商品优惠后金额 {scope_amount} 元，不满足「{coupon['name']}」"
                f"门槛 {threshold} 元，该券失效，需回退剩余商品已享优惠 {clawback} 元"
            )
            result["政策依据"].append("《满减优惠回退规则》第1、2条")

    # 运费
    shipping_refund = 0.0
    compensation = 0.0
    if quality:
        compensation = RETURN_SHIPPING_COMPENSATION
        if full_return:
            shipping_refund = float(order.get("shipping_fee") or 0)
        result["政策依据"].append(
            "《退款金额计算规则》第4条：质量问题退运费并补偿寄回运费 12 元"
        )
    else:
        result["notes"].append("非质量问题退货，订单运费不予退还，寄回运费由买家承担")

    total = round2(gross - clawback + shipping_refund + compensation)

    result.update({
        "eligible": True,
        "退货商品": [
            {
                "订单项ID": i["id"],
                "商品": i["title_snapshot"],
                "尺码": i["size"],
                "颜色": i["color"],
                "数量": i["quantity"],
                "单价": i["unit_price"],
                "商品小计": i["item_subtotal"],
                "分摊会员折扣": i["allocated_member_discount"],
                "分摊优惠券折扣": i["allocated_coupon_discount"],
                "实付金额": i["final_paid"],
            }
            for i in return_items
        ],
        "保留商品": [
            {"商品": i["title_snapshot"], "尺码": i["size"], "实付金额": i["final_paid"]}
            for i in remaining_items
        ],
        "金额明细": {
            "退货商品实付合计": gross,
            "优惠券回退": clawback,
            "优惠券回退原因": clawback_reason,
            "运费退还": shipping_refund,
            "寄回运费补偿": compensation,
            "预计退款总额": total,
        },
        "提示": "以上为试算预览，最终退款金额以仓库验货结果为准（《退款金额计算规则》第7条）",
    })
    return result


# --------------------------------------------------------------------------
# 换货试算
# --------------------------------------------------------------------------

def compute_exchange(
    *,
    order: dict[str, Any],
    item: dict[str, Any],
    target_sku: dict[str, Any] | None,
    target_product: dict[str, Any] | None,
    reason: str | None,
    now: datetime,
    existing_exchange_count: int,
    target_not_found: str | None = None,
) -> dict[str, Any]:
    quality = is_quality_reason(reason)
    window_days = QUALITY_WINDOW_DAYS if quality else RETURN_WINDOW_DAYS
    delivered_at = _parse(order.get("delivered_at"))

    result: dict[str, Any] = {
        "订单号": order["order_no"],
        "申请类型": "换货",
        "原商品": {
            "订单项ID": item["id"],
            "商品": item["title_snapshot"],
            "尺码": item["size"],
            "颜色": item["color"],
            "数量": item["quantity"],
            "单价": item["unit_price"],
        },
        "政策依据": [],
        "notes": [],
    }

    if existing_exchange_count >= EXCHANGE_MAX_TIMES:
        result["eligible"] = False
        result["ineligible_reason"] = (
            f"该订单已有 {existing_exchange_count} 次换货记录，每单最多换货 {EXCHANGE_MAX_TIMES} 次"
        )
        result["政策依据"].append("《换货规则》第4条")
        return result

    if delivered_at is None:
        result["eligible"] = False
        result["ineligible_reason"] = "订单尚未签收，无法申请换货"
        return result

    deadline = return_deadline(delivered_at, window_days)
    result["期限"] = {
        "签收时间": order["delivered_at"],
        "可申请截止": deadline.strftime("%Y-%m-%d %H:%M:%S"),
        "适用期限": f"{'质量问题 ' if quality else '常规 '}{window_days} 天",
        "是否在期限内": now <= deadline,
    }
    if now > deadline:
        result["eligible"] = False
        result["ineligible_reason"] = f"已超过换货期限（截止 {deadline:%Y-%m-%d}）"
        result["政策依据"].append("《换货规则》第1条")
        return result

    if target_sku is None:
        result["eligible"] = False
        result["ineligible_reason"] = target_not_found or "未找到目标 SKU"
        result["notes"].append("请先用 check_stock 或 get_product_detail 确认目标尺码/颜色的 SKU")
        return result

    result["目标商品"] = {
        "SKU": target_sku["id"],
        "商品": target_product["title"] if target_product else item["title_snapshot"],
        "尺码": target_sku["size"],
        "颜色": target_sku["color"],
        "单价": target_sku["price"],
        "库存": target_sku["stock"],
    }

    if int(target_sku["stock"]) <= 0:
        result["eligible"] = False
        result["ineligible_reason"] = (
            f"目标 SKU {target_sku['id']} 当前缺货（库存 0）"
        )
        result["政策依据"].append("《换货规则》第3条：换货以目标 SKU 有现货为前提")
        result["notes"].append(
            "可选方案：1) 换同款其他有货的颜色或尺码；2) 改为退货退款；3) 推荐店内相似替代款"
        )
        return result

    qty = int(item["quantity"])
    diff = round2((float(target_sku["price"]) - float(item["unit_price"])) * qty)
    same_product = target_product is not None and target_product["id"] == item["product_id"]

    result["差价"] = {
        "计算方式": "（目标单价 − 原单价）× 数量",
        "金额": diff,
        "说明": "正数需买家补款，负数由商家退款；只比较商品单价，不含运费与优惠券",
    }
    result["政策依据"].append("《换货规则》第6条")
    if same_product:
        result["运费"] = "同款换尺码/换颜色：商家承担往返首重运费，买家先行垫付，收货后 48 小时内返还"
        result["政策依据"].append("《换货规则》第5条")
    else:
        result["运费"] = "换其他商品：按新商品实付与原商品实付的差价多退少补，运费规则同普通订单"
        result["政策依据"].append("《换货规则》第5条")

    result["eligible"] = True
    result["提示"] = "以上为试算预览，提交后进入审核，仓库验货通过后 48 小时内发出新商品"
    return result


# --------------------------------------------------------------------------
# 价保
# --------------------------------------------------------------------------

def compute_price_protect(
    *,
    order: dict[str, Any],
    item: dict[str, Any],
    current_price: float,
    now: datetime,
    already_claimed: bool,
) -> dict[str, Any]:
    paid_at = _parse(order.get("paid_at"))
    result: dict[str, Any] = {
        "订单号": order["order_no"],
        "订单项ID": item["id"],
        "商品": item["title_snapshot"],
        "尺码": item["size"],
        "数量": item["quantity"],
        "下单单价": item["unit_price"],
        "当前售价": current_price,
        "政策依据": ["《价格保护规则》第1、2条"],
    }
    if paid_at is None:
        result["eligible"] = False
        result["ineligible_reason"] = "订单未支付，无法计算价保"
        return result

    deadline = price_protect_deadline(paid_at)
    result["期限"] = {
        "支付时间": order["paid_at"],
        "价保截止": deadline.strftime("%Y-%m-%d %H:%M:%S"),
        "是否在期限内": now <= deadline,
    }
    if now > deadline:
        result["eligible"] = False
        result["ineligible_reason"] = f"已超过 {PRICE_PROTECT_DAYS} 天价保期限（截止 {deadline:%Y-%m-%d}）"
        return result
    if already_claimed:
        result["eligible"] = False
        result["ineligible_reason"] = "该商品已申请过价保，每件商品限 1 次"
        result["政策依据"].append("《价格保护规则》第3条")
        return result

    diff = round2((float(item["unit_price"]) - float(current_price)) * int(item["quantity"]))
    if diff <= 0:
        result["eligible"] = False
        result["ineligible_reason"] = "当前售价不低于下单单价，无差价可补"
        return result

    result["eligible"] = True
    result["预计补差金额"] = diff
    result["提示"] = "价保补差按商品单价差额计算，不重新计算优惠券；审核通过后 3 个工作日原路退回"
    return result


# --------------------------------------------------------------------------

def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None
