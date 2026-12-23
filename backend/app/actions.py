"""写操作执行层：提案（propose）→ 用户确认（confirm）→ 真正执行。

设计要点（面试可讲）：
1. **Agent 没有写权限**。写操作工具只做两件事：校验 + 创建 pending 提案，
   真正的数据变更只发生在 `confirm()` 里，而 confirm 只能由用户确认触发，
   模型无法调用——这是权限边界，不是提示词约束。
2. **确认时二次校验**。提案到确认之间可能过了几分钟甚至几小时，
   订单状态、库存都可能变。confirm() 会重新跑一遍规则，
   不通过就标记 failed 并说明原因，避免「确认的是过期方案」（TOCTOU）。
3. **幂等**。同一个 action_id 重复确认不会重复执行，直接返回上次结果。
4. **金额仍由 rules.py 算**，执行层不引入任何新的计算逻辑。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from . import db, rules

ACTION_TYPES = {
    "submit_after_sale": "提交售后单",
    "cancel_order": "取消订单",
    "update_address": "修改收货地址",
}

FMT = "%Y-%m-%d %H:%M:%S"


class ActionError(Exception):
    def __init__(self, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


def _now() -> str:
    return datetime.now().strftime(FMT)


def _new_action_id() -> str:
    return f"PA{datetime.now():%Y%m%d}{uuid.uuid4().hex[:6].upper()}"


def _new_after_sale_id() -> str:
    return f"AS{datetime.now():%Y%m%d}{uuid.uuid4().hex[:4].upper()}"


# --------------------------------------------------------------------------
# 读取
# --------------------------------------------------------------------------

def load_action(action_id: str, user_id: str) -> dict[str, Any]:
    """取提案并做归属校验。跨账号一律按「不存在」处理，不泄露他人提案。"""
    with db.session() as conn:
        row = db.query_one(conn, "SELECT * FROM pending_actions WHERE id = ?", (action_id,))
    if row is None or row["user_id"] != user_id:
        raise ActionError("ACTION_NOT_FOUND", f"未找到待确认操作 {action_id}")
    for key in ("payload", "impact", "result"):
        if isinstance(row.get(key), str):
            try:
                row[key] = json.loads(row[key])
            except json.JSONDecodeError:
                pass
    return row


def list_pending(user_id: str, thread_id: str | None = None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM pending_actions WHERE user_id = ? AND status = 'pending'"
    params: list[Any] = [user_id]
    if thread_id:
        sql += " AND thread_id = ?"
        params.append(thread_id)
    sql += " ORDER BY created_at"
    with db.session() as conn:
        rows = db.query(conn, sql, params)
    for r in rows:
        for key in ("payload", "impact", "result"):
            if isinstance(r.get(key), str):
                try:
                    r[key] = json.loads(r[key])
                except json.JSONDecodeError:
                    pass
    return rows


def list_actions_since(user_id: str, thread_id: str, since: str) -> list[dict[str, Any]]:
    """列出本轮开始之后**创建**的全部提案（含已决的）。

    用「创建时间」限定范围：专家节点用它判断本轮自己新建了哪些提案。
    """
    with db.session() as conn:
        rows = db.query(
            conn,
            "SELECT * FROM pending_actions WHERE user_id = ? AND thread_id = ? "
            "AND created_at >= ? ORDER BY created_at",
            (user_id, thread_id, since),
        )
    for r in rows:
        for key in ("payload", "impact", "result"):
            if isinstance(r.get(key), str):
                try:
                    r[key] = json.loads(r[key])
                except json.JSONDecodeError:
                    pass
    return rows


def list_resolved_since(user_id: str, thread_id: str, since: str) -> list[dict[str, Any]]:
    """列出本轮开始之后**决议**的提案，用于确认门的执行结果汇总。

    与 list_actions_since 的区别：确认门要处理会话内全部 pending 提案
    （包括上一轮遗留的），但汇总只能报本轮决议的，否则会把历史操作再报一遍。
    """
    with db.session() as conn:
        rows = db.query(
            conn,
            "SELECT * FROM pending_actions WHERE user_id = ? AND thread_id = ? "
            "AND status != 'pending' AND resolved_at >= ? ORDER BY resolved_at",
            (user_id, thread_id, since),
        )
    for r in rows:
        for key in ("payload", "impact", "result"):
            if isinstance(r.get(key), str):
                try:
                    r[key] = json.loads(r[key])
                except json.JSONDecodeError:
                    pass
    return rows


# --------------------------------------------------------------------------
# 提案：只校验 + 落 pending，不改业务数据
# --------------------------------------------------------------------------

def propose_after_sale(
    *,
    user_id: str,
    thread_id: str | None,
    order_no: str,
    order_item_id: str | None,
    sale_type: str,
    reason: str,
    target_sku_id: str | None = None,
) -> dict[str, Any]:
    """提案提交售后单（退货退款 / 换货 / 价保补差）。"""
    if sale_type not in ("退货退款", "换货", "价保补差"):
        raise ActionError(
            "INVALID_TYPE",
            f"不支持的售后类型：{sale_type}。可用类型只有：退货退款 / 换货 / 价保补差。"
            "催件、丢件登记、破损登记、投诉不属于售后单，系统无自助入口，请引导用户联系人工客服。",
        )

    with db.session() as conn:
        order = db.query_one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no,))
        if order is None or order["user_id"] != user_id:
            raise ActionError("ORDER_NOT_FOUND", f"未找到订单 {order_no}")
        items = db.query(conn, "SELECT * FROM order_items WHERE order_id = ?", (order["id"],))
        coupon = db.query_one(conn, "SELECT * FROM coupons WHERE id = ?",
                              (order.get("coupon_id"),)) if order.get("coupon_id") else None
        existing = db.query(conn, "SELECT * FROM after_sales WHERE order_no = ?",
                            (order["order_no"],))
        target_sku = None
        target_product = None
        if target_sku_id:
            target_sku = db.query_one(conn, "SELECT * FROM product_skus WHERE id = ?",
                                      (target_sku_id,))
            if target_sku is None:
                raise ActionError("SKU_NOT_FOUND", f"未找到目标 SKU {target_sku_id}")
            target_product = db.query_one(conn, "SELECT * FROM products WHERE id = ?",
                                          (target_sku["product_id"],))

    if any(r["status"] in ("待审核", "审核中") for r in existing):
        raise ActionError(
            "DUPLICATE_AFTER_SALE",
            f"订单 {order_no} 已有处理中的售后单，请等待审核结果",
            现有售后单=[{"单号": r["id"], "类型": r["type"], "状态": r["status"]} for r in existing],
        )

    now = datetime.now()
    if sale_type == "退货退款":
        plan = rules.compute_refund(
            order=order, items=items,
            return_item_ids=[order_item_id] if order_item_id else None,
            reason=reason, coupon=coupon, now=now,
        )
        amount = plan.get("金额明细", {}).get("预计退款总额")
    elif sale_type == "换货":
        if not order_item_id:
            raise ActionError("ITEM_REQUIRED", "换货必须指定要换的订单项")
        item = next((i for i in items if i["id"] == order_item_id), None)
        if item is None:
            raise ActionError("ORDER_ITEM_NOT_FOUND", f"订单 {order_no} 中没有订单项 {order_item_id}")
        exchange_count = sum(1 for r in existing if r["type"] == "换货")
        plan = rules.compute_exchange(
            order=order, item=item, target_sku=target_sku, target_product=target_product,
            reason=reason, now=now, existing_exchange_count=exchange_count,
            target_not_found=None if target_sku else "未指定目标 SKU",
        )
        amount = plan.get("差价", {}).get("金额")
    else:  # 价保补差
        if not order_item_id:
            raise ActionError("ITEM_REQUIRED", "价保补差必须指定商品")
        item = next((i for i in items if i["id"] == order_item_id), None)
        if item is None:
            raise ActionError("ORDER_ITEM_NOT_FOUND", f"订单 {order_no} 中没有订单项 {order_item_id}")
        with db.session() as conn:
            p = db.query_one(conn, "SELECT price FROM products WHERE id = ?", (item["product_id"],))
        already = any(r["type"] == "价保补差" and r["order_item_id"] == order_item_id
                      for r in existing)
        plan = rules.compute_price_protect(
            order=order, item=item, current_price=float(p["price"]) if p else float(item["unit_price"]),
            now=now, already_claimed=already,
        )
        amount = plan.get("预计补差金额")

    if not plan.get("eligible"):
        raise ActionError(
            "NOT_ELIGIBLE",
            plan.get("ineligible_reason") or "当前不满足申请条件",
            政策依据=plan.get("政策依据"),
        )

    impact = {
        "操作": ACTION_TYPES["submit_after_sale"],
        "订单号": order_no,
        "售后类型": sale_type,
        "原因": reason,
        "金额": amount,
        "金额说明": {
            "退货退款": "预计退款金额（试算，最终以仓库验货结果为准）",
            "换货": "换货差价：正数需买家补款，负数由商家退款",
            "价保补差": "预计补差金额（审核通过后 3 个工作日原路退回）",
        }[sale_type],
        "影响": [
            f"订单 {order_no} 状态将变更为「售后中」",
            "生成售后单并进入仓库审核，审核时效 48 小时内",
            "提交后不可自行撤回，需联系人工客服",
        ],
        "政策依据": plan.get("政策依据") or [],
        "试算明细": plan,
    }
    payload = {
        "order_no": order_no,
        "order_item_id": order_item_id,
        "sale_type": sale_type,
        "reason": reason,
        "target_sku_id": target_sku_id,
        "plan": plan,
        "amount": amount,
    }
    return _insert_proposal(user_id, thread_id, "submit_after_sale", order_no, payload, impact)


def propose_cancel_order(*, user_id: str, thread_id: str | None,
                         order_no: str, reason: str) -> dict[str, Any]:
    """提案取消订单（仅待发货可取消）。"""
    with db.session() as conn:
        order = db.query_one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no,))
        if order is None or order["user_id"] != user_id:
            raise ActionError("ORDER_NOT_FOUND", f"未找到订单 {order_no}")
        items = db.query(conn, "SELECT * FROM order_items WHERE order_id = ?", (order["id"],))
        sales = db.query(conn, "SELECT * FROM after_sales WHERE order_no = ?", (order["order_no"],))

    if order["status"] != "待发货":
        raise ActionError(
            "NOT_CANCELLABLE",
            f"订单当前状态为「{order['status']}」，只有「待发货」订单可以直接取消",
            订单状态=order["status"],
        )
    if sales:
        raise ActionError("HAS_AFTER_SALE", f"订单 {order_no} 已有售后单，无法直接取消")

    impact = {
        "操作": ACTION_TYPES["cancel_order"],
        "订单号": order_no,
        "原因": reason,
        "金额": order["paid_amount"],
        "金额说明": "取消后全额退款（含运费），原路退回",
        "影响": [
            f"订单 {order_no} 状态将变更为「已取消」，不可恢复",
            f"全额退款 {order['paid_amount']} 元（含运费 {order['shipping_fee']} 元）",
            "订单使用的优惠券将退回账户（未过期可再次使用）",
            "订单内商品库存将释放",
        ],
        "政策依据": ["《发货与物流时效》第2条：待发货订单可自助取消并全额退款"],
    }
    payload = {"order_no": order_no, "reason": reason}
    return _insert_proposal(user_id, thread_id, "cancel_order", order_no, payload, impact)


def propose_update_address(*, user_id: str, thread_id: str | None, order_no: str,
                           new_address: dict[str, str]) -> dict[str, Any]:
    """提案修改收货地址（仅待发货可改）。"""
    required = ("收件人", "手机", "省市区", "详细地址")
    missing = [k for k in required if not str(new_address.get(k, "")).strip()]
    if missing:
        raise ActionError("ADDRESS_INCOMPLETE", f"收货地址缺少字段：{'、'.join(missing)}",
                          必填字段=required)

    with db.session() as conn:
        order = db.query_one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no,))
        if order is None or order["user_id"] != user_id:
            raise ActionError("ORDER_NOT_FOUND", f"未找到订单 {order_no}")

    if order["status"] != "待发货":
        raise ActionError(
            "NOT_EDITABLE",
            f"订单当前状态为「{order['status']}」，只有「待发货」订单可以修改地址",
            订单状态=order["status"],
        )

    old = order["address"] if isinstance(order["address"], dict) else {}
    impact = {
        "操作": ACTION_TYPES["update_address"],
        "订单号": order_no,
        "影响": [
            f"收货地址将从「{old.get('省市区', '')} {old.get('详细地址', '')}」变更为"
            f"「{new_address['省市区']} {new_address['详细地址']}」",
            "修改后仓库按新地址发货，不可再次自助修改",
            "收件人与手机号同步变更",
        ],
        "原地址": old,
        "新地址": new_address,
        "政策依据": ["《发货与物流时效》第3条：待发货订单可自助修改收货地址"],
    }
    payload = {"order_no": order_no, "new_address": new_address}
    return _insert_proposal(user_id, thread_id, "update_address", order_no, payload, impact)


def _insert_proposal(user_id: str, thread_id: str | None, action_type: str,
                     order_no: str, payload: dict, impact: dict) -> dict[str, Any]:
    action_id = _new_action_id()
    with db.session() as conn:
        conn.execute(
            "INSERT INTO pending_actions(id,user_id,thread_id,action_type,order_no,"
            "payload,impact,status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (action_id, user_id, thread_id, action_type, order_no,
             json.dumps(payload, ensure_ascii=False, default=str),
             json.dumps(impact, ensure_ascii=False, default=str),
             "pending", _now()),
        )
    return {
        "action_id": action_id,
        "action_type": action_type,
        "status": "pending",
        "impact": impact,
    }


# --------------------------------------------------------------------------
# 确认 / 拒绝：唯一真正改数据的地方
# --------------------------------------------------------------------------

def confirm(action_id: str, user_id: str) -> dict[str, Any]:
    """用户确认后执行。幂等 + 二次校验。"""
    action = load_action(action_id, user_id)

    if action["status"] == "confirmed":
        return {"action_id": action_id, "status": "confirmed", "idempotent": True,
                "result": action.get("result")}
    if action["status"] == "rejected":
        raise ActionError("ALREADY_REJECTED", "该操作已被拒绝，无法再确认")
    if action["status"] == "failed":
        raise ActionError("ALREADY_FAILED", "该操作此前执行失败，请重新发起",
                          上次失败原因=(action.get("result") or {}).get("error"))

    payload = action.get("payload") or {}
    try:
        if action["action_type"] == "submit_after_sale":
            result = _exec_after_sale(user_id, payload)
        elif action["action_type"] == "cancel_order":
            result = _exec_cancel_order(user_id, payload)
        elif action["action_type"] == "update_address":
            result = _exec_update_address(user_id, payload)
        else:
            raise ActionError("UNKNOWN_ACTION", f"未知操作类型：{action['action_type']}")
    except ActionError as exc:
        _mark(action_id, "failed", {"error": exc.to_dict()})
        raise
    except Exception as exc:  # 兜底：任何异常都要留痕，不能静默
        _mark(action_id, "failed", {"error": {"code": "INTERNAL", "message": f"{type(exc).__name__}: {exc}"}})
        raise

    _mark(action_id, "confirmed", result)
    return {"action_id": action_id, "status": "confirmed", "result": result}


def reject(action_id: str, user_id: str) -> dict[str, Any]:
    action = load_action(action_id, user_id)
    if action["status"] != "pending":
        raise ActionError("NOT_PENDING", f"该操作当前状态为 {action['status']}，无法拒绝")
    _mark(action_id, "rejected", {"note": "用户拒绝执行"})
    return {"action_id": action_id, "status": "rejected"}


def _mark(action_id: str, status: str, result: dict) -> None:
    with db.session() as conn:
        conn.execute(
            "UPDATE pending_actions SET status = ?, result = ?, resolved_at = ? WHERE id = ?",
            (status, json.dumps(result, ensure_ascii=False, default=str), _now(), action_id),
        )


# --------------------------------------------------------------------------
# 具体执行器：每个都重新校验，不信任提案里的快照
# --------------------------------------------------------------------------

def _exec_after_sale(user_id: str, payload: dict) -> dict[str, Any]:
    order_no = payload["order_no"]
    sale_type = payload["sale_type"]
    reason = payload.get("reason") or ""
    order_item_id = payload.get("order_item_id")
    target_sku_id = payload.get("target_sku_id")

    with db.session() as conn:
        order = db.query_one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no,))
        if order is None or order["user_id"] != user_id:
            raise ActionError("ORDER_NOT_FOUND", f"未找到订单 {order_no}")
        items = db.query(conn, "SELECT * FROM order_items WHERE order_id = ?", (order["id"],))
        coupon = db.query_one(conn, "SELECT * FROM coupons WHERE id = ?",
                              (order.get("coupon_id"),)) if order.get("coupon_id") else None
        existing = db.query(conn, "SELECT * FROM after_sales WHERE order_no = ?", (order_no,))
        if any(r["status"] in ("待审核", "审核中") for r in existing):
            raise ActionError("DUPLICATE_AFTER_SALE", f"订单 {order_no} 已存在处理中的售后单")
        if order["status"] == "已取消":
            raise ActionError("ORDER_CANCELLED", "订单已取消，无法提交售后单")

        now = datetime.now()
        target_sku = None
        target_product = None
        if sale_type == "换货":
            item = next((i for i in items if i["id"] == order_item_id), None)
            if item is None:
                raise ActionError("ORDER_ITEM_NOT_FOUND", "订单项不存在")
            target_sku = db.query_one(conn, "SELECT * FROM product_skus WHERE id = ?",
                                      (target_sku_id,))
            if target_sku is None:
                raise ActionError("SKU_NOT_FOUND", f"目标 SKU {target_sku_id} 不存在")
            if int(target_sku["stock"]) <= 0:
                raise ActionError("OUT_OF_STOCK", f"目标 SKU {target_sku_id} 已售罄，换货无法提交")
            target_product = db.query_one(conn, "SELECT * FROM products WHERE id = ?",
                                          (target_sku["product_id"],))
            plan = rules.compute_exchange(
                order=order, item=item, target_sku=target_sku, target_product=target_product,
                reason=reason, now=now,
                existing_exchange_count=sum(1 for r in existing if r["type"] == "换货"),
            )
            amount = plan.get("差价", {}).get("金额")
        elif sale_type == "退货退款":
            plan = rules.compute_refund(
                order=order, items=items,
                return_item_ids=[order_item_id] if order_item_id else None,
                reason=reason, coupon=coupon, now=now,
            )
            amount = plan.get("金额明细", {}).get("预计退款总额")
        else:
            item = next((i for i in items if i["id"] == order_item_id), None)
            if item is None:
                raise ActionError("ORDER_ITEM_NOT_FOUND", "订单项不存在")
            p = db.query_one(conn, "SELECT price FROM products WHERE id = ?", (item["product_id"],))
            plan = rules.compute_price_protect(
                order=order, item=item,
                current_price=float(p["price"]) if p else float(item["unit_price"]),
                now=now,
                already_claimed=any(r["type"] == "价保补差" and r["order_item_id"] == order_item_id
                                    for r in existing),
            )
            amount = plan.get("预计补差金额")

        if not plan.get("eligible"):
            raise ActionError("NOT_ELIGIBLE", plan.get("ineligible_reason") or "当前不满足申请条件")

        sale_id = _new_after_sale_id()
        detail = dict(plan)
        if sale_type == "换货" and target_sku:
            detail["目标SKU"] = target_sku["id"]
        conn.execute(
            "INSERT INTO after_sales(id,order_no,order_item_id,user_id,type,status,reason,"
            "refund_amount,detail,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (sale_id, order_no, order_item_id, user_id, sale_type, "审核中", reason,
             amount, json.dumps(detail, ensure_ascii=False, default=str), _now(), _now()),
        )
        conn.execute("UPDATE orders SET status = '售后中' WHERE id = ?", (order["id"],))
        if sale_type == "换货" and target_sku:
            # 预占目标库存，避免审核期间被买走
            conn.execute("UPDATE product_skus SET stock = stock - 1 WHERE id = ?",
                         (target_sku["id"],))

    return {
        "售后单号": sale_id,
        "订单号": order_no,
        "类型": sale_type,
        "状态": "审核中",
        "金额": amount,
        "回执": f"仓库审核中，预计 48 小时内出审核结果（《售后流程与审核时效》第1条）",
    }


def _exec_cancel_order(user_id: str, payload: dict) -> dict[str, Any]:
    order_no = payload["order_no"]
    with db.session() as conn:
        order = db.query_one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no,))
        if order is None or order["user_id"] != user_id:
            raise ActionError("ORDER_NOT_FOUND", f"未找到订单 {order_no}")
        if order["status"] != "待发货":
            raise ActionError("NOT_CANCELLABLE",
                              f"订单当前状态为「{order['status']}」，已无法取消")
        sales = db.query(conn, "SELECT * FROM after_sales WHERE order_no = ?", (order_no,))
        if sales:
            raise ActionError("HAS_AFTER_SALE", f"订单 {order_no} 已有售后单，无法取消")

        items = db.query(conn, "SELECT * FROM order_items WHERE order_id = ?", (order["id"],))
        for i in items:
            if i.get("sku_id"):
                conn.execute("UPDATE product_skus SET stock = stock + ? WHERE id = ?",
                             (int(i["quantity"]), i["sku_id"]))
        conn.execute("UPDATE orders SET status = '已取消', note = ? WHERE id = ?",
                     (f"用户取消：{payload.get('reason') or '未填写'}", order["id"]))

        coupon_returned = False
        if order.get("coupon_id"):
            cur = conn.execute(
                "UPDATE user_coupons SET status = 'unused', used_order_id = NULL "
                "WHERE user_id = ? AND coupon_id = ? AND used_order_id = ?",
                (user_id, order["coupon_id"], order["id"]),
            )
            coupon_returned = cur.rowcount > 0

    return {
        "订单号": order_no,
        "状态": "已取消",
        "退款金额": order["paid_amount"],
        "优惠券退回": coupon_returned,
        "回执": "订单已取消，款项将在 1–3 个工作日内原路退回",
    }


def _exec_update_address(user_id: str, payload: dict) -> dict[str, Any]:
    order_no = payload["order_no"]
    new_address = payload["new_address"]
    with db.session() as conn:
        order = db.query_one(conn, "SELECT * FROM orders WHERE order_no = ?", (order_no,))
        if order is None or order["user_id"] != user_id:
            raise ActionError("ORDER_NOT_FOUND", f"未找到订单 {order_no}")
        if order["status"] != "待发货":
            raise ActionError("NOT_EDITABLE",
                              f"订单当前状态为「{order['status']}」，已无法修改地址")
        conn.execute("UPDATE orders SET address = ? WHERE id = ?",
                     (json.dumps(new_address, ensure_ascii=False), order["id"]))

    return {
        "订单号": order_no,
        "状态": order["status"],
        "新地址": new_address,
        "回执": "收货地址已修改，仓库将按新地址发货",
    }
