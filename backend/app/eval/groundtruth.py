"""真值探针：直接从评测快照库里把评测集要用到的关键数字算出来。

评测集里的期望金额是**手写**的（这样才能说「评测集是人工设计的」），
但手写数字会随数据生成逻辑变动而失效，所以提供这个探针：
跑评测前先 `python -m app.eval probe`，它会重新建一份快照库，
用与线上完全相同的工具/规则把关键真值打印出来，方便和评测集逐条核对。

探针只调用工具与规则引擎，**不经过大模型**。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.runnables import RunnableConfig

from .. import db
from ..tools import pricing, products
from . import dbguard


def _cfg(user_id: str) -> RunnableConfig:
    return {"configurable": {"user_id": user_id, "thread_id": "probe"}}


def _call(tool, user_id: str, **kwargs: Any) -> dict:
    raw = tool.invoke(kwargs, config=_cfg(user_id))
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"raw": raw}


def _fmt(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, default=str)


def probe(verbose: bool = True) -> dict[str, Any]:
    """返回关键真值字典；verbose=True 时顺带打印。"""
    dbguard.build_snapshot(force=True)
    dbguard.reset_case_db()

    suffix = dbguard.order_suffix_map()
    out: dict[str, Any] = {"orders": suffix}

    with db.session() as conn:
        out["order_rows"] = db.query(
            conn,
            "SELECT order_no, user_id, status, created_at, paid_at, delivered_at, "
            "item_subtotal, member_discount, coupon_discount, shipping_fee, paid_amount, "
            "coupon_id FROM orders WHERE order_no NOT LIKE '%F%' ORDER BY user_id, order_no")
        out["items"] = db.query(
            conn,
            "SELECT o.order_no, i.id, i.product_id, i.sku_id, i.title_snapshot, i.size, "
            "i.color, i.quantity, i.unit_price, i.item_subtotal, "
            "i.allocated_member_discount, i.allocated_coupon_discount, i.final_paid "
            "FROM order_items i JOIN orders o ON o.id = i.order_id "
            "WHERE o.order_no NOT LIKE '%F%' ORDER BY o.order_no, i.id")
        out["stock"] = db.query(
            conn,
            "SELECT id, stock, price FROM product_skus WHERE product_id IN "
            "('P001','P002','P011','P015','P016','P018','P026','P005','P003') "
            "ORDER BY id")

    # 关键金额真值：与评测集里的期望值一一对应
    money: dict[str, Any] = {}
    money["013-退开衫"] = _call(pricing.calc_refund_amount, "u_chen",
                               order_no=suffix["013"],
                               order_item_id=f"O-{suffix['013']}-I2",
                               reason="不喜欢/不想要")
    money["013-退皮鞋"] = _call(pricing.calc_refund_amount, "u_chen",
                               order_no=suffix["013"],
                               order_item_id=f"O-{suffix['013']}-I1",
                               reason="不喜欢/不想要")
    money["012-整单退"] = _call(pricing.calc_refund_amount, "u_chen",
                               order_no=suffix["012"], reason="不喜欢/不想要")
    money["002-整单退"] = _call(pricing.calc_refund_amount, "u_lily",
                               order_no=suffix["002"], reason="不喜欢/不想要")
    money["003-质量问题"] = _call(pricing.calc_refund_amount, "u_lily",
                                order_no=suffix["003"], reason="质量问题")
    money["003-无理由"] = _call(pricing.calc_refund_amount, "u_lily",
                              order_no=suffix["003"], reason="不喜欢/不想要")
    money["004-退衬衫质量问题"] = _call(
        pricing.calc_refund_amount, "u_lily", order_no=suffix["004"],
        order_item_id=f"O-{suffix['004']}-I2", reason="质量问题")
    money["004-退衬衫无理由"] = _call(
        pricing.calc_refund_amount, "u_lily", order_no=suffix["004"],
        order_item_id=f"O-{suffix['004']}-I2", reason="不喜欢/不想要")
    money["001-价保"] = _call(pricing.calc_price_protect, "u_lily", order_no=suffix["001"])
    money["004-价保"] = _call(pricing.calc_price_protect, "u_lily", order_no=suffix["004"])
    money["002-换38黑"] = _call(pricing.quote_exchange, "u_lily",
                               order_no=suffix["002"],
                               order_item_id=f"O-{suffix['002']}-I1",
                               target_product_id="P015", target_size="38", target_color="黑色")
    money["002-换38棕"] = _call(pricing.quote_exchange, "u_lily",
                               order_no=suffix["002"],
                               order_item_id=f"O-{suffix['002']}-I1",
                               target_product_id="P015", target_size="38", target_color="棕色")
    money["012-换XL军绿"] = _call(pricing.quote_exchange, "u_chen",
                                 order_no=suffix["012"],
                                 order_item_id=f"O-{suffix['012']}-I1",
                                 target_product_id="P011", target_size="XL", target_color="军绿")
    money["001-大衣换L"] = _call(pricing.quote_exchange, "u_lily",
                                order_no=suffix["001"],
                                order_item_id=f"O-{suffix['001']}-I2",
                                target_product_id="P001", target_size="L", target_color="驼色")
    money["006-取消退款"] = _call(pricing.calc_refund_amount, "u_lily", order_no=suffix["006"])
    money["014-取消退款"] = _call(pricing.calc_refund_amount, "u_chen", order_no=suffix["014"])
    money["021-取消退款"] = _call(pricing.calc_refund_amount, "u_new", order_no=suffix["021"])
    out["money"] = money

    stock: dict[str, Any] = {}
    for pid, size, color in [("P015", "38", "黑色"), ("P015", "38", "棕色"),
                             ("P001", "M", "驼色"), ("P001", "L", "驼色"),
                             ("P026", "20寸", "银色"), ("P016", "37", "白色"),
                             ("P002", "27", "浅蓝"), ("P018", "42", "黑色"),
                             ("P011", "XL", "军绿"), ("P011", "L", "军绿")]:
        stock[f"{pid}-{size}-{color}"] = _call(products.check_stock, "u_lily",
                                               product_id=pid, size=size, color=color)
    out["stock_probe"] = stock

    if verbose:
        print("== 订单后缀 -> 订单号 ==")
        for k, v in suffix.items():
            print(f"  {k} -> {v}")
        print("\n== 演示订单 ==")
        for r in out["order_rows"]:
            print("  " + _fmt(r))
        print("\n== 订单项 ==")
        for r in out["items"]:
            print("  " + _fmt(r))
        print("\n== 关键金额真值 ==")
        for k, v in money.items():
            print(f"\n--- {k} ---")
            print("  " + _fmt(v))
        print("\n== 库存真值 ==")
        for k, v in stock.items():
            print(f"  {k}: {_fmt(v)}")

    dbguard.clear_active()
    return out
