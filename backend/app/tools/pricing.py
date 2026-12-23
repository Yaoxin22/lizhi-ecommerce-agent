"""价格、退款、换货、价保相关工具（全部为只读试算，不改动任何数据）。

写操作（真正提交售后单、取消订单、改地址）在 P2 阶段实现，
并且必须经过「中断 → 用户确认」流程。
"""

from __future__ import annotations

from datetime import datetime

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from .. import db, rules
from ._common import error, get_order_for_user, get_order_items, ok, require_user
from .products import _find_product, _sku_rows


def _coupon_row(conn, coupon_id: str | None) -> dict | None:
    if not coupon_id:
        return None
    return db.query_one(conn, "SELECT * FROM coupons WHERE id = ?", (coupon_id,))


def _pick_coupon(conn, user_id: str, member_rate: float,
                 rows: list[dict], coupon_code: str | None) -> tuple[dict | None, float, list[dict]]:
    """返回 (选中的券, 折扣金额, 全部可用券候选)。"""
    available = db.query(
        conn,
        "SELECT c.* FROM coupons c JOIN user_coupons uc ON uc.coupon_id = c.id "
        "WHERE uc.user_id = ? AND uc.status = 'unused'",
        (user_id,),
    )
    after_member = sum(r["item_subtotal"] for r in rows) * (1 - member_rate)

    candidates = []
    for c in available:
        if c["type"] == "category":
            scope = sum(r["item_subtotal"] for r in rows if r["category"] == c["category"])
            scope = scope * (1 - member_rate)
        else:
            scope = after_member
        usable = scope >= float(c["threshold"])
        candidates.append({
            "券码": c["code"], "名称": c["name"], "门槛": c["threshold"],
            "面额": c["discount"], "适用范围": c["category"] or "全店",
            "本单可用": usable, "本单优惠后金额": round(scope, 2),
        })

    if coupon_code:
        chosen = next((c for c in available if c["code"] == coupon_code), None)
        if chosen is None:
            return None, 0.0, candidates
        cand = next(c for c in candidates if c["券码"] == coupon_code)
        if not cand["本单可用"]:
            return chosen, 0.0, candidates
        return chosen, float(chosen["discount"]), candidates

    usable = [c for c in available if any(
        x["券码"] == c["code"] and x["本单可用"] for x in candidates)]
    if not usable:
        return None, 0.0, candidates
    best = max(usable, key=lambda c: float(c["discount"]))
    return best, float(best["discount"]), candidates


@tool
def calc_price(config: RunnableConfig, product_id: str, size: str, color: str,
               quantity: int = 1, coupon_code: str | None = None) -> str:
    """试算购买某商品的实际到手价：会员折扣 + 优惠券 + 运费。

    参数 product_id 为商品 ID 或名称关键词；size、color 必填；quantity 默认 1；
    coupon_code 可选，不填则自动选当前用户可用券中面额最大的一张。
    用户问「多少钱」「到手价」「有什么优惠」时使用。
    """
    uid, err = require_user(config)
    if err:
        return err
    quantity = max(1, int(quantity))

    with db.session() as conn:
        product = _find_product(conn, product_id)
        if product is None:
            return error("PRODUCT_NOT_FOUND", f"未找到商品：{product_id}")
        skus = [s for s in _sku_rows(conn, product["id"])
                if s["size"] == size and s["color"] == color]
        if not skus:
            return error(
                "SKU_NOT_FOUND",
                f"商品「{product['title']}」没有 {size}/{color} 这个规格",
                可选规格=[f"{s['size']}/{s['color']}" for s in _sku_rows(conn, product["id"])],
            )
        sku = skus[0]
        user = db.query_one(conn, "SELECT * FROM users WHERE id = ?", (uid,))
        rate = float(user["member_rate"]) if user else 0.0

        rows = [{
            "item_subtotal": round(float(sku["price"]) * quantity, 2),
            "category": product["category"],
        }]
        item_subtotal = rows[0]["item_subtotal"]
        member_disc = rules.member_discount(item_subtotal, rate)
        after_member = rules.round2(item_subtotal - member_disc)
        chosen, coupon_disc, candidates = _pick_coupon(conn, uid, rate, rows, coupon_code)
        if coupon_code and chosen is None:
            return error("COUPON_NOT_FOUND", f"当前账号没有券码为 {coupon_code} 的可用券",
                         可用券=candidates)
        ship = rules.shipping_fee(after_member)
        final = rules.round2(after_member - coupon_disc + ship)

    return ok(
        商品={"商品ID": product["id"], "名称": product["title"], "SKU": sku["id"],
              "尺码": size, "颜色": color, "库存": sku["stock"]},
        数量=quantity,
        会员={"等级": user["member_level"], "折扣率": rate},
        金额明细={
            "商品小计": item_subtotal,
            "会员折扣": member_disc,
            "优惠后金额": after_member,
            "优惠券": chosen["name"] if chosen and coupon_disc > 0 else None,
            "优惠券折扣": coupon_disc,
            "运费": ship,
            "到手价": final,
        },
        可用券=candidates,
        政策依据="《会员权益与运费》第2–4条：先算会员折扣，再判券门槛，最后抵扣券面；满 99 免运费",
    )


@tool
def calc_refund_amount(config: RunnableConfig, order_no: str,
                       order_item_id: str | None = None,
                       reason: str | None = "不喜欢/不想要") -> str:
    """试算退货退款金额（只读预览，不提交申请）。

    参数 order_no 必填；order_item_id 可选，填则只退该商品，不填按整单退货试算；
    reason 为退货原因，填「质量问题」会走质量问题规则（期限 15 天、退运费、补 12 元运费）。
    用户问「能退多少钱」「退款怎么算」时使用。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        order, err = get_order_for_user(conn, order_no, uid)
        if err:
            return err
        items = get_order_items(conn, order["id"])
        coupon = _coupon_row(conn, order.get("coupon_id"))
        sales = db.query(conn, "SELECT type, status FROM after_sales WHERE order_no = ?",
                         (order["order_no"],))

    if order["status"] in ("待发货",):
        return ok(
            订单号=order["order_no"],
            订单状态=order["status"],
            可退金额=order["paid_amount"],
            说明="订单尚未发货，可直接取消订单并全额退款（含运费），不适用签收后的七天无理由规则",
            政策依据="《发货与物流时效》第2条",
        )
    if order["status"] == "运输中":
        return ok(
            订单号=order["order_no"],
            订单状态=order["status"],
            说明="订单运输中，需签收后按七天无理由申请退货；若确认丢件可按实付全额退款",
            政策依据="《物流异常处理》第3条",
        )

    result = rules.compute_refund(
        order=order,
        items=items,
        return_item_ids=[order_item_id] if order_item_id else None,
        reason=reason,
        coupon=coupon,
        now=datetime.now(),
    )
    if sales:
        result["已有售后单"] = sales
    return ok(**result)


@tool
def quote_exchange(config: RunnableConfig, order_no: str, order_item_id: str,
                   target_product_id: str, target_size: str | None = None,
                   target_color: str | None = None, reason: str | None = None) -> str:
    """试算换货（只读预览，不提交申请）：校验期限、目标库存、换货次数，并计算差价。

    参数 order_no、order_item_id 必填（订单项 ID 来自 get_order_detail）；
    target_product_id 为目标商品 ID；target_size、target_color 为目标规格。
    用户问「能不能换大一码」「换个颜色行不行」时使用。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        order, err = get_order_for_user(conn, order_no, uid)
        if err:
            return err
        items = get_order_items(conn, order["id"])
        item = next((i for i in items if i["id"] == order_item_id), None)
        if item is None:
            return error("ORDER_ITEM_NOT_FOUND",
                         f"订单 {order_no} 中没有订单项 {order_item_id}",
                         该订单的订单项=[{"订单项ID": i["id"], "商品": i["title_snapshot"],
                                      "尺码": i["size"], "颜色": i["color"]} for i in items])

        target_product = _find_product(conn, target_product_id)
        target_sku = None
        not_found = None
        if target_product is None:
            not_found = f"未找到目标商品：{target_product_id}"
        else:
            skus = _sku_rows(conn, target_product["id"])
            if target_size or target_color:
                matched = [s for s in skus
                           if (not target_size or s["size"] == target_size)
                           and (not target_color or s["color"] == target_color)]
                if matched:
                    target_sku = matched[0]
                else:
                    not_found = (
                        f"商品「{target_product['title']}」没有 "
                        f"{target_size or '任意尺码'}/{target_color or '任意颜色'} 这个规格"
                    )
            elif len(skus) == 1:
                target_sku = skus[0]
            else:
                not_found = "目标商品有多个规格，请指定 target_size 与 target_color"

        exchange_count = conn.execute(
            "SELECT COUNT(*) c FROM after_sales WHERE order_no = ? AND type = '换货'",
            (order["order_no"],),
        ).fetchone()["c"]

    result = rules.compute_exchange(
        order=order,
        item=item,
        target_sku=target_sku,
        target_product=target_product,
        reason=reason,
        now=datetime.now(),
        existing_exchange_count=exchange_count,
        target_not_found=not_found,
    )
    if target_sku is None and target_product is not None:
        with db.session() as conn:
            result["目标商品可选规格"] = [
                f"{s['size']}/{s['color']}(余{s['stock']})"
                for s in _sku_rows(conn, target_product["id"])
            ]
    return ok(**result)


@tool
def calc_price_protect(config: RunnableConfig, order_no: str,
                       order_item_id: str | None = None) -> str:
    """试算订单的价保补差金额（只读预览，不提交申请）。

    参数 order_no 必填；order_item_id 可选，不填则对该订单全部商品逐件试算。
    用户问「降价了能补差价吗」「价保」时使用。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        order, err = get_order_for_user(conn, order_no, uid)
        if err:
            return err
        items = get_order_items(conn, order["id"])
        if order_item_id:
            items = [i for i in items if i["id"] == order_item_id]
            if not items:
                return error("ORDER_ITEM_NOT_FOUND", f"订单 {order_no} 中没有订单项 {order_item_id}")
        claimed = {
            r["order_item_id"] for r in db.query(
                conn,
                "SELECT order_item_id FROM after_sales WHERE order_no = ? AND type = '价保补差'",
                (order["order_no"],),
            )
        }
        prices = {}
        for i in items:
            p = db.query_one(conn, "SELECT price FROM products WHERE id = ?", (i["product_id"],))
            prices[i["id"]] = float(p["price"]) if p else float(i["unit_price"])

    results = []
    total = 0.0
    for i in items:
        r = rules.compute_price_protect(
            order=order,
            item=i,
            current_price=prices[i["id"]],
            now=datetime.now(),
            already_claimed=i["id"] in claimed,
        )
        if r.get("eligible"):
            total = rules.round2(total + r["预计补差金额"])
        results.append(r)

    return ok(订单号=order["order_no"], 逐件试算=results, 预计补差合计=total,
              政策依据="《价格保护规则》：支付后 15 天内同款降价可补差，每件商品限 1 次")
