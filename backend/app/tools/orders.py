"""订单、物流、售后相关工具（只读）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from .. import db
from ._common import (
    error,
    get_order_for_user,
    get_order_items,
    latest_trace,
    ok,
    require_user,
)

ABNORMAL_STAY_HOURS = 72


@tool
def list_user_orders(config: RunnableConfig, status: str | None = None,
                     keyword: str | None = None, limit: int = 10) -> str:
    """列出当前登录用户的订单，按下单时间倒序。

    参数 status 可选，取值：待发货 / 运输中 / 已签收 / 已完成 / 已取消 / 售后中；不填返回全部状态。
    参数 keyword 可选，按商品名称筛选订单（如「乐福鞋」「大衣」），用户提到具体商品时用它定位订单。
    参数 limit 返回条数上限，默认 10，最大 30。
    用户说「我的订单」「我买的东西」时先调这个工具拿到订单号。
    """
    uid, err = require_user(config)
    if err:
        return err
    limit = max(1, min(int(limit), 30))

    sql = "SELECT * FROM orders WHERE user_id = ?"
    params: list = [uid]
    if status:
        sql += " AND status = ?"
        params.append(status)
    if keyword:
        sql += " AND id IN (SELECT order_id FROM order_items WHERE title_snapshot LIKE ?)"
        params.append(f"%{keyword.strip()}%")
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(limit)

    with db.session() as conn:
        orders = db.query(conn, sql, params)
        out = []
        for o in orders:
            items = get_order_items(conn, o["id"])
            trace = latest_trace(conn, o["id"])
            out.append({
                "订单号": o["order_no"],
                "状态": o["status"],
                "下单时间": o["created_at"],
                "实付金额": o["paid_amount"],
                "商品数": len(items),
                "商品": [f"{i['title_snapshot']} {i['size']}/{i['color']}×{i['quantity']}"
                        for i in items],
                "最新物流": (f"{trace['status']}｜{trace['description']}" if trace else "暂无物流"),
            })
    return ok(count=len(out), orders=out)


@tool
def get_order_detail(config: RunnableConfig, order_no: str) -> str:
    """查询指定订单的完整详情：商品明细、支付拆分、收货地址、售后记录。

    参数 order_no 为订单号（如 LZ20261220001）。订单号必须来自 list_user_orders，
    不要凭猜测填写。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        order, err = get_order_for_user(conn, order_no, uid)
        if err:
            return err
        items = get_order_items(conn, order["id"])
        traces = db.query(
            conn,
            "SELECT time, status, description, location FROM logistics_traces "
            "WHERE order_id = ? ORDER BY time",
            (order["id"],),
        )
        sales = db.query(
            conn,
            "SELECT id, type, status, reason, refund_amount, created_at, updated_at "
            "FROM after_sales WHERE order_no = ? ORDER BY created_at DESC",
            (order["order_no"],),
        )
        coupon = None
        if order.get("coupon_id"):
            coupon = db.query_one(conn, "SELECT name, code FROM coupons WHERE id = ?",
                                  (order["coupon_id"],))

    return ok(
        订单={
            "订单号": order["order_no"],
            "状态": order["status"],
            "下单时间": order["created_at"],
            "支付时间": order["paid_at"],
            "发货时间": order["shipped_at"],
            "签收时间": order["delivered_at"],
            "承运商": order["carrier"],
            "运单号": order["logistics_no"],
            "收货地址": order["address"],
            "备注": order["note"],
        },
        支付={
            "商品小计": order["item_subtotal"],
            "会员折扣": order["member_discount"],
            "优惠券": coupon["name"] if coupon else None,
            "优惠券折扣": order["coupon_discount"],
            "运费": order["shipping_fee"],
            "实付金额": order["paid_amount"],
        },
        商品=[
            {
                "订单项ID": i["id"],
                "商品ID": i["product_id"],
                "SKU": i["sku_id"],
                "商品": i["title_snapshot"],
                "品类": i["category"],
                "尺码": i["size"],
                "颜色": i["color"],
                "数量": i["quantity"],
                "单价": i["unit_price"],
                "商品小计": i["item_subtotal"],
                "分摊会员折扣": i["allocated_member_discount"],
                "分摊优惠券折扣": i["allocated_coupon_discount"],
                "实付金额": i["final_paid"],
            }
            for i in items
        ],
        物流轨迹=traces,
        售后记录=sales,
    )


@tool
def get_logistics_trace(config: RunnableConfig, order_no: str) -> str:
    """查询订单的物流轨迹，并自动判断是否存在物流异常（同一网点滞留超过 72 小时或轨迹标记异常）。

    参数 order_no 为订单号。用户问「快递到哪了」「什么时候到」「物流是不是卡住了」时使用。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        order, err = get_order_for_user(conn, order_no, uid)
        if err:
            return err
        if not order["logistics_no"]:
            return ok(
                订单号=order["order_no"],
                订单状态=order["status"],
                物流="该订单尚未发货，暂无物流信息",
            )
        traces = db.query(
            conn,
            "SELECT time, status, description, location FROM logistics_traces "
            "WHERE order_id = ? ORDER BY time",
            (order["id"],),
        )

    abnormal = None
    if traces:
        last = traces[-1]
        if last["status"] == "异常":
            abnormal = f"轨迹标记为异常：{last['description']}"
        elif order["status"] == "运输中":
            last_time = datetime.strptime(last["time"], "%Y-%m-%d %H:%M:%S")
            stay_hours = (datetime.now() - last_time).total_seconds() / 3600
            if stay_hours > ABNORMAL_STAY_HOURS:
                abnormal = (
                    f"最新轨迹已停留 {stay_hours:.0f} 小时（超过 {ABNORMAL_STAY_HOURS} 小时），"
                    f"地点：{last['location']}"
                )

    return ok(
        订单号=order["order_no"],
        订单状态=order["status"],
        承运商=order["carrier"],
        运单号=order["logistics_no"],
        发货时间=order["shipped_at"],
        签收时间=order["delivered_at"],
        轨迹=traces,
        是否异常=abnormal is not None,
        异常说明=abnormal,
        提示=("可参考《物流异常处理》政策说明后续处理方式" if abnormal else None),
    )


@tool
def get_after_sale_records(config: RunnableConfig, order_no: str | None = None) -> str:
    """查询当前用户的售后单（退货/换货/仅退款/价保）进度。

    参数 order_no 可选：填订单号则只查该订单；不填则返回当前用户全部售后单。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        if order_no:
            order, err = get_order_for_user(conn, order_no, uid)
            if err:
                return err
            rows = db.query(
                conn,
                "SELECT * FROM after_sales WHERE order_no = ? ORDER BY created_at DESC",
                (order["order_no"],),
            )
        else:
            rows = db.query(
                conn,
                "SELECT * FROM after_sales WHERE user_id = ? ORDER BY created_at DESC LIMIT 20",
                (uid,),
            )
    return ok(
        count=len(rows),
        售后单=[
            {
                "售后单号": r["id"],
                "订单号": r["order_no"],
                "类型": r["type"],
                "状态": r["status"],
                "原因": r["reason"],
                "退款金额": r["refund_amount"],
                "详情": r["detail"],
                "提交时间": r["created_at"],
                "更新时间": r["updated_at"],
            }
            for r in rows
        ],
    )
