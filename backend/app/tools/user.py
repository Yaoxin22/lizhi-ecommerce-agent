"""用户资料与优惠券工具（只读）。"""

from __future__ import annotations

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from .. import db
from ._common import error, ok, require_user


@tool
def get_user_profile(config: RunnableConfig) -> str:
    """查询当前登录用户的会员等级、折扣率、尺码偏好与历史购买概览。

    用户问「我是什么会员」「我平时穿多大」「我买过什么」时使用；
    推荐商品或建议尺码前，也应先调用本工具拿到尺码偏好。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        user = db.query_one(conn, "SELECT * FROM users WHERE id = ?", (uid,))
        if user is None:
            return error("USER_NOT_FOUND", "未找到当前登录用户")
        stats = conn.execute(
            "SELECT COUNT(*) c, COALESCE(SUM(paid_amount), 0) s FROM orders "
            "WHERE user_id = ? AND status != '已取消'",
            (uid,),
        ).fetchone()
        recent = db.query(
            conn,
            "SELECT o.order_no, o.status, o.paid_amount, i.title_snapshot, i.size, i.color "
            "FROM orders o JOIN order_items i ON i.order_id = o.id "
            "WHERE o.user_id = ? ORDER BY o.created_at DESC LIMIT 6",
            (uid,),
        )

    return ok(
        用户={
            "用户ID": user["id"],
            "姓名": user["name"],
            "手机": user["phone_masked"],
            "会员等级": user["member_level"],
            "会员折扣率": user["member_rate"],
            "折扣说明": ("无折扣" if not user["member_rate"]
                     else f"全场 {round((1 - user['member_rate']) * 100)} 折"),
            "尺码偏好": user["size_profile"],
            "偏好": user["preferences"],
        },
        订单概览={"订单数": stats["c"], "累计实付": round(float(stats["s"]), 2)},
        近期购买=[
            {"订单号": r["order_no"], "状态": r["status"], "实付": r["paid_amount"],
             "商品": r["title_snapshot"], "尺码": r["size"], "颜色": r["color"]}
            for r in recent
        ],
        政策依据="《会员权益与运费》第1–3条",
    )


@tool
def list_coupons(config: RunnableConfig) -> str:
    """查询当前登录用户持有的优惠券（未使用/已使用/已过期）。

    用户问「我有什么券」「有什么优惠可以用」时使用。
    """
    uid, err = require_user(config)
    if err:
        return err
    with db.session() as conn:
        rows = db.query(
            conn,
            "SELECT c.code, c.name, c.type, c.threshold, c.discount, c.category, "
            "c.valid_from, c.valid_to, uc.status, uc.used_order_id "
            "FROM user_coupons uc JOIN coupons c ON c.id = uc.coupon_id "
            "WHERE uc.user_id = ? ORDER BY uc.status, c.threshold",
            (uid,),
        )

    return ok(
        count=len(rows),
        优惠券=[
            {
                "券码": r["code"],
                "名称": r["name"],
                "门槛": r["threshold"],
                "面额": r["discount"],
                "适用范围": r["category"] or "全店",
                "状态": {"unused": "未使用", "used": "已使用", "expired": "已过期"}[r["status"]],
                "有效期": f"{r['valid_from']} ~ {r['valid_to']}",
                "已用于订单": r["used_order_id"],
            }
            for r in rows
        ],
        政策依据="《会员权益与运费》第6条：同一订单只能使用 1 张优惠券，不可叠加",
    )
