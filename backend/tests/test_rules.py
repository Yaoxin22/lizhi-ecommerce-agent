"""单元测试入门示例：测 app/rules.py（退款规则引擎）。

为什么先测这个文件：
- 它是**纯函数**——不碰数据库、不调大模型、不读网络。给定输入，输出唯一确定。
- 它算的是钱。算错 1 块钱就是资损，比"回答语气不好"严重得多。
- 现有 80 条端到端评测跑一次要 20 分钟，单元测试跑一次 0.1 秒——
  改完规则立刻能知道有没有把别的地方改坏（这叫**回归**）。

运行：cd backend && ./.venv/Scripts/python.exe -m pytest tests/ -v
（用 `python -m pytest` 而不是 `pytest`，这样当前目录会被加进 sys.path，才能 import app）
"""

from datetime import datetime

import pytest

from app.rules import allocate, compute_refund, is_quality_reason, return_deadline


# --------------------------------------------------------------------------
# 第 1 类：最简单的纯函数，一个输入一个输出
# --------------------------------------------------------------------------

def test_分摊尾差由最后一项承担():
    """100 元分给 3 个人，每人 33.33 会少 1 分钱，规则要求尾差落在最后一项。"""
    # 断言就是「我期望它等于什么」。算错了这里会直接报出来。
    assert allocate(100.0, [1, 1, 1]) == [33.33, 33.33, 33.34]


def test_分摊总额为零时全部为零():
    assert allocate(0.0, [1, 2, 3]) == [0.0, 0.0, 0.0]


# --------------------------------------------------------------------------
# 第 2 类：边界值——bug 最爱藏在边界上
# --------------------------------------------------------------------------

def test_七天无理由截止到第8天零点():
    """签收次日起 7 个自然日：12-16 签收，7 天是 12-17~12-23，截止 12-24 00:00。"""
    d = return_deadline(datetime(2026, 12, 16, 16, 30), window_days=7)
    assert d == datetime(2026, 12, 24, 0, 0, 0)


# --------------------------------------------------------------------------
# 第 3 类：参数化——同一个逻辑测多组输入，不用复制粘贴
# --------------------------------------------------------------------------

@pytest.mark.parametrize("reason, expected", [
    ("质量问题", True),
    ("衣服开线了", True),      # 关键词包含匹配
    ("不喜欢", False),
    ("尺码不合适", False),
    (None, False),             # 空值也不能崩
    ("", False),
])
def test_是否质量问题(reason, expected):
    assert is_quality_reason(reason) is expected


# --------------------------------------------------------------------------
# 第 4 类：真实业务 case——直接用评测集里的那条「满减回退」
# --------------------------------------------------------------------------

@pytest.fixture
def 订单013():
    """fixture：把测试要用的数据准备好，多个测试共用。

    数据直接取自演示库真实订单 LZ20261214013（陈默：皮鞋 499 + 开衫 329，
    用了「全店满 600 减 120」）。**故意不连数据库**——手写字典，
    这样测试不依赖数据库状态，数据库被谁改了测试都照样跑。
    """
    order = {
        "order_no": "LZ20261214013",
        "delivered_at": "2026-12-16 16:30:00",
        "coupon_discount": 120.0,
        "shipping_fee": 0.0,
    }
    items = [
        {"id": "I1", "title_snapshot": "男士商务皮鞋", "category": "鞋", "size": "42",
         "color": "黑色", "unit_price": 499.0, "quantity": 1, "item_subtotal": 499.0,
         "allocated_member_discount": 14.97, "allocated_coupon_discount": 72.32,
         "final_paid": 411.71},
        {"id": "I2", "title_snapshot": "男士针织开衫", "category": "男装", "size": "L",
         "color": "藏青", "unit_price": 329.0, "quantity": 1, "item_subtotal": 329.0,
         "allocated_member_discount": 9.87, "allocated_coupon_discount": 47.68,
         "final_paid": 271.45},
    ]
    coupon = {"id": "CP02", "name": "全店满 600 减 120", "type": "threshold",
              "threshold": 600.0, "discount": 120.0, "category": None}
    return order, items, coupon


def test_只退开衫触发满减回退(订单013):
    """退开衫后只剩皮鞋 484.03 元，不满 600，券失效 → 回退皮鞋已享的 72.32。

    实退 = 开衫实付 271.45 - 回退 72.32 = 199.13。
    这条和评测集 B03 是同一个 case——评测跑 20 分钟才能验证一次，
    这里 0.1 秒就验证了。
    """
    order, items, coupon = 订单013
    r = compute_refund(order=order, items=items, return_item_ids=["I2"],
                       reason="不喜欢", coupon=coupon,
                       now=datetime(2026, 12, 20, 10, 0, 0))

    assert r["eligible"] is True
    assert r["金额明细"]["退货商品实付合计"] == 271.45
    assert r["金额明细"]["优惠券回退"] == 72.32
    assert r["金额明细"]["预计退款总额"] == 199.13
    # 也要断言"为什么"——只断言总额的话，回退金额算错但总额碰巧对了就测不出来
    assert "不满足" in r["金额明细"]["优惠券回退原因"]


def test_整单退不触发回退(订单013):
    """整单退（return_item_ids=None）时没有"剩余商品"，券不需要回退。"""
    order, items, coupon = 订单013
    r = compute_refund(order=order, items=items, return_item_ids=None,
                       reason="不喜欢", coupon=coupon,
                       now=datetime(2026, 12, 20, 10, 0, 0))

    assert r["金额明细"]["优惠券回退"] == 0.0
    assert r["金额明细"]["预计退款总额"] == 683.16   # 411.71 + 271.45


def test_超期不可自助申请(订单013):
    """超过 7 天 → eligible=False，且要说清原因，不能返回一个 0 元退款。"""
    order, items, coupon = 订单013
    r = compute_refund(order=order, items=items, return_item_ids=["I2"],
                       reason="不喜欢", coupon=coupon,
                       now=datetime(2026, 12, 25, 10, 0, 0))   # 截止日 12-24 之后

    assert r["eligible"] is False
    assert "超过" in r["ineligible_reason"]
    assert "金额明细" not in r      # 不可退就不该给金额，避免被下游误读


def test_质量问题整单退要退运费并补偿12元(订单013):
    """质量问题：期限放宽到 15 天，且退运费 + 补偿寄回运费 12 元。"""
    order, items, coupon = 订单013
    order = {**order, "shipping_fee": 12.0}          # 造一个有运费的订单
    r = compute_refund(order=order, items=items, return_item_ids=None,
                       reason="质量问题", coupon=coupon,
                       now=datetime(2026, 12, 28, 10, 0, 0))   # 第 12 天，无理由已超期

    assert r["是否质量问题"] is True
    assert r["期限"]["是否在期限内"] is True
    assert r["金额明细"]["运费退还"] == 12.0
    assert r["金额明细"]["寄回运费补偿"] == 12.0
    assert r["金额明细"]["预计退款总额"] == 683.16 + 12.0 + 12.0
