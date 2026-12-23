"""生成「栗子衣橱」仿真数据。

用法（在 backend 目录下）：
    python -m app.seed --reset

设计原则：
1. 全部数据由脚本生成、随机种子固定，可复现；
2. 时间全部相对于运行时刻生成，保证「签收 5 天前」这类演示条件永远成立；
3. 故意埋坑：缺货 SKU、异常物流件、已过 7 天的订单、用了满减券的订单、降价商品。
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta
from typing import Any

from . import config, db
from .rules import FREE_SHIPPING_THRESHOLD, SHIPPING_FEE, allocate

RNG = random.Random(20261221)
NOW = datetime.now().replace(microsecond=0)
FMT = "%Y-%m-%d %H:%M:%S"


def ts(dt: datetime) -> str:
    return dt.strftime(FMT)


def days_ago(n: float, hour: int = 10, minute: int = 30) -> datetime:
    base = NOW - timedelta(days=n)
    return base.replace(hour=hour, minute=minute, second=0, microsecond=0)


# --------------------------------------------------------------------------
# 商品目录
# --------------------------------------------------------------------------

def _apparel_chart(sizes: list[str]) -> dict[str, str]:
    table = {
        "S": "衣长 100cm / 胸围 104cm / 肩宽 40cm",
        "M": "衣长 102cm / 胸围 108cm / 肩宽 41cm",
        "L": "衣长 104cm / 胸围 112cm / 肩宽 42cm",
        "XL": "衣长 106cm / 胸围 116cm / 肩宽 43cm",
        "XXL": "衣长 108cm / 胸围 120cm / 肩宽 44cm",
        "25": "腰围 63cm / 臀围 89cm / 裤长 100cm",
        "26": "腰围 66cm / 臀围 92cm / 裤长 101cm",
        "27": "腰围 69cm / 臀围 95cm / 裤长 102cm",
        "28": "腰围 72cm / 臀围 98cm / 裤长 103cm",
        "29": "腰围 75cm / 臀围 101cm / 裤长 104cm",
        "30": "腰围 76cm / 臀围 96cm / 裤长 101cm",
        "31": "腰围 79cm / 臀围 99cm / 裤长 102cm",
        "32": "腰围 82cm / 臀围 102cm / 裤长 103cm",
        "33": "腰围 85cm / 臀围 105cm / 裤长 104cm",
        "34": "腰围 88cm / 臀围 108cm / 裤长 105cm",
    }
    return {s: table.get(s, "标准版型") for s in sizes}


def _shoe_chart(sizes: list[str]) -> dict[str, str]:
    out = {}
    for s in sizes:
        try:
            mm = 225 + (int(s) - 35) * 5
            out[s] = f"脚长约 {mm}mm / 欧码 {s}"
        except ValueError:
            out[s] = "标准尺码"
    return out


CATALOG: list[dict[str, Any]] = [
    # ---------------- 女装 ----------------
    dict(id="P001", title="羊毛混纺双面呢大衣", category="女装", sub="大衣", price=899,
         material="70% 羊毛 30% 聚酯纤维", sizes=["S", "M", "L"], colors=["驼色", "黑色"],
         desc="双面呢工艺，手工缝制，双排扣，冬季通勤主力款。", tags=["冬季", "通勤", "保暖"]),
    dict(id="P002", title="高腰阔腿牛仔裤", category="女装", sub="裤装", price=299,
         material="98% 棉 2% 氨纶", sizes=["25", "26", "27", "28", "29"], colors=["浅蓝", "深蓝"],
         desc="高腰显腿长，垂感阔腿版型，四季可穿。", tags=["百搭", "显瘦", "四季"]),
    dict(id="P003", title="法式碎花连衣裙", category="女装", sub="连衣裙", price=359,
         material="100% 聚酯纤维", sizes=["S", "M", "L"], colors=["奶白", "藏青"],
         desc="V 领收腰，茶歇裙版型，度假与日常皆宜。", tags=["春夏", "度假", "收腰"]),
    dict(id="P004", title="羊绒混纺圆领毛衣", category="女装", sub="针织", price=429,
         material="30% 羊绒 70% 羊毛", sizes=["S", "M", "L", "XL"], colors=["米白", "雾霾蓝", "焦糖"],
         desc="亲肤软糯，基础圆领，可单穿可叠穿。", tags=["冬季", "保暖", "亲肤"]),
    dict(id="P005", title="通勤西装外套", category="女装", sub="外套", price=499,
         material="65% 聚酯纤维 30% 粘纤 5% 氨纶", sizes=["S", "M", "L"], colors=["黑色", "燕麦"],
         desc="微垫肩设计，垂顺不易皱，职场标配。", tags=["通勤", "职场", "显瘦"]),
    dict(id="P006", title="纯棉白衬衫", category="女装", sub="衬衫", price=159,
         material="100% 棉", sizes=["S", "M", "L", "XL"], colors=["白色", "浅蓝"],
         desc="免烫处理，宽松版型，基础款必入。", tags=["基础款", "通勤", "免烫"]),
    dict(id="P007", title="A 字半身裙", category="女装", sub="半身裙", price=199,
         material="70% 聚酯纤维 30% 粘纤", sizes=["S", "M", "L"], colors=["黑色", "卡其"],
         desc="高腰 A 字，遮胯显瘦，附隐形拉链。", tags=["通勤", "显瘦", "百搭"]),
    dict(id="P008", title="轻薄羽绒内胆", category="女装", sub="内搭", price=259,
         material="90% 白鸭绒", sizes=["S", "M", "L", "XL"], colors=["黑色", "米白"],
         desc="可外穿可内搭，收纳方便，90 绒保暖。", tags=["冬季", "保暖", "便携"]),
    # ---------------- 男装 ----------------
    dict(id="P009", title="重磅纯棉 T 恤", category="男装", sub="T 恤", price=129,
         material="100% 棉 260g", sizes=["M", "L", "XL", "XXL"], colors=["白色", "黑色", "藏青"],
         desc="260g 重磅，不易变形，领口加固。", tags=["基础款", "四季", "耐穿"]),
    dict(id="P010", title="男士直筒休闲裤", category="男装", sub="裤装", price=239,
         material="97% 棉 3% 氨纶", sizes=["30", "31", "32", "33", "34"], colors=["卡其", "深灰"],
         desc="直筒微弹，免烫抗皱，通勤休闲两用。", tags=["通勤", "免烫", "百搭"]),
    dict(id="P011", title="男士防风夹克", category="男装", sub="外套", price=399,
         material="100% 锦纶", sizes=["M", "L", "XL", "XXL"], colors=["军绿", "黑色"],
         desc="防风防泼水，立领设计，春秋外穿。", tags=["春秋", "防风", "户外"]),
    dict(id="P012", title="商务免烫衬衫", category="男装", sub="衬衫", price=199,
         material="100% 长绒棉", sizes=["M", "L", "XL", "XXL"], colors=["白色", "浅蓝"],
         desc="免烫工艺，修身版型，商务正装。", tags=["商务", "免烫", "正装"]),
    dict(id="P013", title="男士针织开衫", category="男装", sub="针织", price=329,
         material="100% 棉", sizes=["M", "L", "XL"], colors=["藏青", "灰色"],
         desc="罗纹门襟，秋冬叠穿利器。", tags=["秋冬", "叠穿", "百搭"]),
    dict(id="P014", title="加绒卫衣", category="男装", sub="卫衣", price=219,
         material="65% 棉 35% 聚酯纤维", sizes=["M", "L", "XL", "XXL"], colors=["灰色", "黑色"],
         desc="内里加绒，圆领套头，冬季日常。", tags=["冬季", "保暖", "休闲"]),
    # ---------------- 鞋 ----------------
    dict(id="P015", title="真皮乐福鞋", category="鞋", sub="女鞋", price=399,
         material="头层牛皮", sizes=["36", "37", "38", "39", "40"], colors=["黑色", "棕色"],
         desc="头层牛皮鞋面，橡胶大底，通勤舒适。", tags=["通勤", "真皮", "舒适"]),
    dict(id="P016", title="复古小白鞋", category="鞋", sub="女鞋", price=259,
         material="牛皮 + 橡胶", sizes=["36", "37", "38", "39", "40"], colors=["白色"],
         desc="经典板鞋版型，厚底增高 3cm。", tags=["百搭", "增高", "四季"]),
    dict(id="P017", title="女士粗跟短靴", category="鞋", sub="女鞋", price=459,
         material="牛皮", sizes=["35", "36", "37", "38", "39"], colors=["黑色", "棕色"],
         desc="5cm 粗跟，修饰腿型，秋冬必备。", tags=["秋冬", "显高", "真皮"]),
    dict(id="P018", title="男士商务皮鞋", category="鞋", sub="男鞋", price=499,
         material="头层牛皮", sizes=["40", "41", "42", "43", "44"], colors=["黑色", "棕色"],
         desc="正装皮鞋，透气内里，正式场合。", tags=["商务", "正装", "真皮"]),
    dict(id="P019", title="轻量运动跑鞋", category="鞋", sub="运动", price=359,
         material="网布 + EVA 中底", sizes=["36", "37", "38", "39", "40", "41", "42", "43", "44"],
         colors=["黑白", "荧光绿"], desc="回弹中底，日常慢跑与通勤。", tags=["运动", "透气", "轻量"]),
    dict(id="P020", title="经典帆布鞋", category="鞋", sub="帆布", price=169,
         material="帆布 + 橡胶", sizes=["35", "36", "37", "38", "39", "40", "41", "42", "43", "44"],
         colors=["白色", "藏青"], desc="低帮帆布，硫化工艺，青春百搭。", tags=["百搭", "学生", "四季"]),
    # ---------------- 包 ----------------
    dict(id="P021", title="真皮托特包", category="包", sub="女包", price=599,
         material="头层牛皮", sizes=["均码"], colors=["黑色", "驼色"],
         desc="容量可放 14 寸电脑，附内胆包。", tags=["通勤", "大容量", "真皮"]),
    dict(id="P022", title="链条斜挎包", category="包", sub="女包", price=329,
         material="牛皮", sizes=["均码"], colors=["黑色", "米白"],
         desc="金属链条，可斜挎可手拿，晚宴约会。", tags=["约会", "小包", "精致"]),
    dict(id="P023", title="双肩通勤包", category="包", sub="男包", price=399,
         material="尼龙 + 皮革", sizes=["均码"], colors=["深灰", "黑色"],
         desc="16 寸电脑仓，防泼水，减压肩带。", tags=["通勤", "大容量", "防泼水"]),
    dict(id="P024", title="帆布托特包", category="包", sub="女包", price=129,
         material="加厚帆布", sizes=["均码"], colors=["米白", "藏青"],
         desc="轻便大容量，日常通勤与逛街。", tags=["轻便", "大容量", "平价"]),
    dict(id="P025", title="短款真皮钱包", category="包", sub="配件", price=199,
         material="头层牛皮", sizes=["均码"], colors=["黑色", "棕色"],
         desc="6 卡位 + 现金夹层，附礼盒。", tags=["配件", "真皮", "送礼"]),
    dict(id="P026", title="20 寸旅行登机箱", category="包", sub="箱包", price=699,
         material="PC 箱体 + 铝框", sizes=["20寸"], colors=["银色", "黑色"],
         desc="万向静音轮，TSA 海关锁，可登机。", tags=["旅行", "登机", "耐用"]),
]

# 故意设计的库存（缺货 / 仅剩少量）
STOCK_OVERRIDES: dict[str, int] = {
    "P015-38-黑色": 0,   # 核心 case：换大一码没货
    "P015-38-棕色": 4,   # 替代方案：同款换色
    "P015-37-黑色": 3,
    "P001-M-驼色": 0,    # 大衣黄金码缺货
    "P001-L-驼色": 6,
    "P002-27-浅蓝": 1,   # 仅剩 1 件
    "P016-37-白色": 0,
    "P017-38-黑色": 2,
    "P026-20寸-银色": 0,  # 整款售罄
}

# 降价记录：product_id -> (原价, 现价, 降价距今天数)
PRICE_DROPS: dict[str, tuple[float, float, int]] = {
    "P001": (899, 799, 1),    # 大衣昨天降价 -> 2 天前买的可价保
    "P002": (299, 249, 6),    # 牛仔裤 6 天前降价 -> 11 天前买的可价保
    "P003": (359, 299, 20),   # 连衣裙 20 天前降价 -> 超过 15 天，不可价保（边界 case）
    "P010": (239, 199, 10),
    "P019": (359, 299, 4),
}

COUPONS: list[dict[str, Any]] = [
    dict(id="CP01", code="FULL300-50", name="全店满 300 减 50", type="threshold",
         threshold=300, discount=50, category=None),
    dict(id="CP02", code="FULL600-120", name="全店满 600 减 120", type="threshold",
         threshold=600, discount=120, category=None),
    dict(id="CP03", code="FULL1000-200", name="全店满 1000 减 200", type="threshold",
         threshold=1000, discount=200, category=None),
    dict(id="CP04", code="WOMEN200-30", name="女装满 200 减 30", type="category",
         threshold=200, discount=30, category="女装"),
    dict(id="CP05", code="SHOES300-40", name="鞋类满 300 减 40", type="category",
         threshold=300, discount=40, category="鞋"),
    dict(id="CP06", code="BAG200-30", name="包类满 200 减 30", type="category",
         threshold=200, discount=30, category="包"),
]

USERS: list[dict[str, Any]] = [
    dict(id="u_lily", name="李莉", phone_masked="138****6621", member_level="金卡",
         member_rate=0.05,
         size_profile={"上装": "M", "下装": "26", "鞋": "37"},
         preferences={"品类": ["女装", "鞋", "包"], "颜色": ["驼色", "奶白", "黑色"]}),
    dict(id="u_chen", name="陈默", phone_masked="139****3087", member_level="银卡",
         member_rate=0.03,
         size_profile={"上装": "L", "下装": "32", "鞋": "42"},
         preferences={"品类": ["男装", "鞋"], "颜色": ["黑色", "深灰", "军绿"]}),
    dict(id="u_new", name="王一诺", phone_masked="150****9104", member_level="普通会员",
         member_rate=0.0, size_profile={}, preferences={}),
]

ADDRESSES: dict[str, dict[str, str]] = {
    "u_lily": {"收件人": "李莉", "手机": "138****6621", "省市区": "上海市 静安区",
               "详细地址": "南京西路 1266 号 12 楼 1203 室"},
    "u_chen": {"收件人": "陈默", "手机": "139****3087", "省市区": "杭州市 西湖区",
               "详细地址": "文三路 478 号 5 幢 302 室"},
    "u_new": {"收件人": "王一诺", "手机": "150****9104", "省市区": "苏州市 工业园区",
              "详细地址": "星湖街 328 号 3 号楼 808 室"},
}


# --------------------------------------------------------------------------
# 写入工具
# --------------------------------------------------------------------------

def seed_products(conn) -> None:
    for p in CATALOG:
        sizes = p["sizes"]
        chart = _shoe_chart(sizes) if p["category"] == "鞋" else _apparel_chart(sizes)
        if p["category"] == "包":
            chart = {s: "标准尺寸，详见商品详情" for s in sizes}

        drop = PRICE_DROPS.get(p["id"])
        original_price = drop[0] if drop else p["price"]
        current_price = drop[1] if drop else p["price"]

        conn.execute(
            "INSERT INTO products(id,title,category,sub_category,price,material,description,"
            "size_chart,tags,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (p["id"], p["title"], p["category"], p["sub"], current_price, p["material"],
             p["desc"], json.dumps(chart, ensure_ascii=False),
             json.dumps(p["tags"], ensure_ascii=False), ts(days_ago(180))),
        )

        for size in sizes:
            for color in p["colors"]:
                sku_id = f"{p['id']}-{size}-{color}"
                stock = STOCK_OVERRIDES.get(sku_id)
                if stock is None:
                    stock = RNG.choice([0, 2, 5, 8, 12, 15, 20, 26, 30])
                conn.execute(
                    "INSERT INTO product_skus(id,product_id,sku_code,size,color,price,stock) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (sku_id, p["id"], f"SKU-{sku_id}", size, color, current_price, stock),
                )

        # 价格历史：先写原价，再写降价记录
        conn.execute(
            "INSERT INTO product_price_history(product_id,price,changed_at) VALUES(?,?,?)",
            (p["id"], original_price, ts(days_ago(180))),
        )
        if drop:
            conn.execute(
                "INSERT INTO product_price_history(product_id,price,changed_at) VALUES(?,?,?)",
                (p["id"], drop[1], ts(days_ago(drop[2], hour=9))),
            )


def seed_coupons(conn) -> None:
    for c in COUPONS:
        conn.execute(
            "INSERT INTO coupons(id,code,name,type,threshold,discount,category,valid_from,valid_to) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (c["id"], c["code"], c["name"], c["type"], c["threshold"], c["discount"],
             c["category"], ts(days_ago(90)), ts(NOW + timedelta(days=90))),
        )


def seed_users(conn) -> None:
    from .auth import hash_password  # 局部导入：避免 seed ↔ auth 的模块级循环依赖

    for u in USERS:
        conn.execute(
            "INSERT INTO users(id,name,phone_masked,member_level,member_rate,size_profile,"
            "preferences,password_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (u["id"], u["name"], u["phone_masked"], u["member_level"], u["member_rate"],
             json.dumps(u["size_profile"], ensure_ascii=False),
             json.dumps(u["preferences"], ensure_ascii=False),
             hash_password(config.DEMO_PASSWORD),
             ts(days_ago(400 if u["id"] != "u_new" else 12))),
        )
    # 每人发几张券
    grants = {
        "u_lily": ["CP01", "CP02", "CP04", "CP06"],
        "u_chen": ["CP01", "CP02", "CP05"],
        "u_new": ["CP01"],
    }
    for uid, cids in grants.items():
        for cid in cids:
            conn.execute(
                "INSERT INTO user_coupons(id,user_id,coupon_id,status) VALUES(?,?,?,?)",
                (f"UC-{uid}-{cid}", uid, cid, "unused"),
            )


def price_at(conn, product_id: str, when: datetime) -> float:
    row = conn.execute(
        "SELECT price FROM product_price_history WHERE product_id=? AND changed_at<=? "
        "ORDER BY changed_at DESC LIMIT 1",
        (product_id, ts(when)),
    ).fetchone()
    if row:
        return float(row["price"])
    row = conn.execute("SELECT price FROM products WHERE id=?", (product_id,)).fetchone()
    return float(row["price"])


def build_traces(
    status: str,
    created_at: datetime,
    shipped_at: datetime | None,
    delivered_at: datetime | None,
    carrier: str,
    logistics_no: str,
    abnormal: bool,
) -> list[tuple[str, str, str, str]]:
    """返回 (time, status, description, location) 列表。

    中转节点按「发货 → 签收/当前」的时间跨度等比铺开，避免固定小时数导致的
    轨迹时间倒挂（签收之后又出现中转节点）。
    """
    nodes: list[tuple[datetime, str, str, str]] = [
        (created_at, "订单提交", "订单已提交，等待仓库打包", "栗子衣橱仓（嘉兴）")
    ]
    if not shipped_at:
        return [(ts(t), s, d, loc) for t, s, d, loc in nodes if t <= NOW]

    nodes.append((shipped_at, "已揽收", f"{carrier}已揽收，运单号 {logistics_no}",
                  "栗子衣橱仓（嘉兴）"))

    transit = [
        ("快件到达【杭州转运中心】", "杭州转运中心"),
        ("快件离开【杭州转运中心】，发往【上海转运中心】", "杭州转运中心"),
        ("快件到达【上海转运中心】", "上海转运中心"),
    ]

    def spread(start: datetime, end: datetime, fractions: tuple[float, ...]) -> None:
        span = (end - start).total_seconds()
        for (desc, loc), frac in zip(transit, fractions):
            nodes.append((start + timedelta(seconds=span * frac), "运输中", desc, loc))

    if abnormal:
        last_normal = NOW - timedelta(days=5)
        spread(shipped_at, last_normal, (0.3, 0.65, 1.0))
        nodes.append((NOW - timedelta(days=1, hours=2), "异常",
                      "包裹在该网点滞留超过 72 小时，已联系承运商核实中", "上海转运中心"))
    elif delivered_at:
        spread(shipped_at, delivered_at, (0.3, 0.6, 0.85))
        span = (delivered_at - shipped_at).total_seconds()
        nodes.append((shipped_at + timedelta(seconds=span * 0.94), "派送中",
                      "【上海静安营业部】派件员正在派送", "上海静安营业部"))
        nodes.append((delivered_at, "已签收", "您的快件已签收，签收方式：本人签收",
                      "上海静安营业部"))
    else:
        spread(shipped_at, NOW, (0.25, 0.5, 0.75))

    nodes.sort(key=lambda n: n[0])
    return [(ts(t), s, d, loc) for t, s, d, loc in nodes if t <= NOW]


def make_order(
    conn,
    *,
    order_no: str | None = None,
    order_suffix: str = "001",
    user: dict[str, Any],
    items: list[tuple[str, int]],
    status: str,
    created_days_ago: float,
    coupon_code: str | None = None,
    delivered_days_ago: float | None = None,
    abnormal: bool = False,
    note: str | None = None,
) -> dict[str, Any]:
    """按支付模型创建订单：实付 = 小计 - 会员折扣 - 券折扣 + 运费。"""
    created_at = days_ago(created_days_ago, hour=14)
    paid_at = created_at + timedelta(minutes=3)
    if order_no is None:
        order_no = f"LZ{created_at:%Y%m%d}{order_suffix}"

    rows = []
    for sku_id, qty in items:
        sku = conn.execute(
            "SELECT s.id, s.size, s.color, s.product_id, p.title, p.category "
            "FROM product_skus s JOIN products p ON p.id = s.product_id WHERE s.id = ?",
            (sku_id,),
        ).fetchone()
        if sku is None:
            raise ValueError(f"未知 SKU: {sku_id}")
        unit_price = price_at(conn, sku["product_id"], paid_at)
        rows.append(
            dict(sku_id=sku_id, product_id=sku["product_id"], title=sku["title"],
                 category=sku["category"], size=sku["size"], color=sku["color"],
                 unit_price=unit_price, qty=qty,
                 item_subtotal=round(unit_price * qty, 2))
        )

    item_subtotal = round(sum(r["item_subtotal"] for r in rows), 2)
    member_discount = round(item_subtotal * user["member_rate"], 2)
    after_member = round(item_subtotal - member_discount, 2)

    coupon = None
    if coupon_code:
        coupon = conn.execute("SELECT * FROM coupons WHERE code=?", (coupon_code,)).fetchone()
        if coupon is None:
            raise ValueError(f"未知券码: {coupon_code}")

    coupon_discount = 0.0
    if coupon:
        if coupon["type"] == "category":
            scope = round(sum(r["item_subtotal"] for r in rows
                              if r["category"] == coupon["category"])
                          - sum(r["item_subtotal"] for r in rows
                                if r["category"] == coupon["category"]) * user["member_rate"], 2)
        else:
            scope = after_member
        if scope >= float(coupon["threshold"]):
            coupon_discount = float(coupon["discount"])

    shipping_fee = 0.0 if after_member >= FREE_SHIPPING_THRESHOLD else SHIPPING_FEE
    paid_amount = round(after_member - coupon_discount + shipping_fee, 2)

    weights = [r["item_subtotal"] for r in rows]
    member_allocs = allocate(member_discount, weights)
    if coupon and coupon["type"] == "category":
        c_weights = [r["item_subtotal"] if r["category"] == coupon["category"] else 0.0
                     for r in rows]
    else:
        c_weights = weights
    coupon_allocs = allocate(coupon_discount, c_weights)

    shipped_at = delivered_at = None
    if status in ("运输中", "已签收", "已完成", "售后中"):
        shipped_at = created_at + timedelta(hours=20)
    if delivered_days_ago is not None:
        delivered_at = days_ago(delivered_days_ago, hour=16)
    if status in ("已完成", "售后中") and delivered_at is None:
        delivered_at = days_ago(created_days_ago - 4, hour=16)

    carrier = RNG.choice(["顺丰速运", "京东物流", "中通快递"])
    logistics_no = f"{RNG.randint(10**11, 10**12 - 1)}"
    order_id = f"O-{order_no}"

    conn.execute(
        "INSERT INTO orders(id,order_no,user_id,status,created_at,paid_at,shipped_at,"
        "delivered_at,item_subtotal,member_discount,coupon_discount,shipping_fee,paid_amount,"
        "coupon_id,carrier,logistics_no,address,note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (order_id, order_no, user["id"], status, ts(created_at), ts(paid_at),
         ts(shipped_at) if shipped_at else None, ts(delivered_at) if delivered_at else None,
         item_subtotal, member_discount, coupon_discount, shipping_fee, paid_amount,
         coupon["id"] if coupon and coupon_discount > 0 else None,
         carrier if shipped_at else None, logistics_no if shipped_at else None,
         json.dumps(ADDRESSES[user["id"]], ensure_ascii=False), note),
    )

    for idx, r in enumerate(rows):
        final_paid = round(r["item_subtotal"] - member_allocs[idx] - coupon_allocs[idx], 2)
        conn.execute(
            "INSERT INTO order_items(id,order_id,product_id,sku_id,title_snapshot,category,"
            "size,color,unit_price,quantity,item_subtotal,allocated_member_discount,"
            "allocated_coupon_discount,final_paid) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"{order_id}-I{idx + 1}", order_id, r["product_id"], r["sku_id"], r["title"],
             r["category"], r["size"], r["color"], r["unit_price"], r["qty"],
             r["item_subtotal"], member_allocs[idx], coupon_allocs[idx], final_paid),
        )

    for t, s, d, loc in build_traces(status, created_at, shipped_at, delivered_at,
                                     carrier, logistics_no, abnormal):
        conn.execute(
            "INSERT INTO logistics_traces(order_id,time,status,description,location) "
            "VALUES(?,?,?,?,?)",
            (order_id, t, s, d, loc),
        )

    if coupon and coupon_discount > 0:
        conn.execute(
            "INSERT INTO user_coupons(id,user_id,coupon_id,status,used_order_id) "
            "VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET status='used', used_order_id=?",
            (f"UC-{user['id']}-{coupon['id']}", user["id"], coupon["id"], "used", order_id,
             order_id),
        )

    return dict(order_no=order_no, user_id=user["id"], status=status,
                item_subtotal=item_subtotal, member_discount=member_discount,
                coupon_discount=coupon_discount, shipping_fee=shipping_fee,
                paid_amount=paid_amount)


def seed_demo_orders(conn) -> list[dict[str, Any]]:
    """手工设计的演示订单，每一单对应一个典型 case。

    订单号后缀固定，日期部分随生成时刻自动对齐，方便在文档和演示里引用。
    """
    users = {u["id"]: u for u in USERS}
    lily, chen, new = users["u_lily"], users["u_chen"], users["u_new"]
    made: list[dict[str, Any]] = []

    # --- 李莉 ---
    # 1) 运输中 + 大衣昨天降价 -> 可申请价保
    made.append(make_order(
        conn, order_suffix="001", user=lily,
        items=[("P015-37-黑色", 1), ("P001-M-驼色", 1)], status="运输中",
        created_days_ago=2, coupon_code="FULL600-120"))
    # 2) 已签收 5 天 + 想换大一码（38 码黑色缺货）-> 多跳 + 缺货分支
    made.append(make_order(
        conn, order_suffix="002", user=lily,
        items=[("P015-37-黑色", 1)], status="已签收",
        created_days_ago=6, delivered_days_ago=5))
    # 3) 已签收 13 天 -> 超过 7 天无理由（边界 case）
    made.append(make_order(
        conn, order_suffix="003", user=lily,
        items=[("P003-M-奶白", 1)], status="已签收",
        created_days_ago=15, delivered_days_ago=13))
    # 4) 牛仔裤 6 天前降价 + 12 天前购买 -> 可价保
    made.append(make_order(
        conn, order_suffix="004", user=lily,
        items=[("P002-26-浅蓝", 1), ("P006-M-白色", 1)], status="已完成",
        created_days_ago=12, delivered_days_ago=11, coupon_code="WOMEN200-30"))
    # 5) 物流异常件（滞留）
    made.append(make_order(
        conn, order_suffix="005", user=lily,
        items=[("P022-均码-黑色", 1), ("P007-M-黑色", 1)], status="运输中",
        created_days_ago=7, coupon_code="FULL300-50", abnormal=True,
        note="包裹滞留，已联系承运商"))
    # 6) 待发货 -> 可取消 / 改地址
    made.append(make_order(
        conn, order_suffix="006", user=lily,
        items=[("P004-M-米白", 1)], status="待发货", created_days_ago=0))
    # 7) 售后中
    made.append(make_order(
        conn, order_suffix="007", user=lily,
        items=[("P005-M-燕麦", 1)], status="售后中",
        created_days_ago=18, delivered_days_ago=14))

    # --- 陈默 ---
    made.append(make_order(
        conn, order_suffix="011", user=chen,
        items=[("P018-42-黑色", 1), ("P009-L-黑色", 2)], status="运输中",
        created_days_ago=3))
    made.append(make_order(
        conn, order_suffix="012", user=chen,
        items=[("P011-L-军绿", 1)], status="已签收",
        created_days_ago=7, delivered_days_ago=3))
    # 部分退货导致满减失效 -> 退款需回退优惠
    made.append(make_order(
        conn, order_suffix="013", user=chen,
        items=[("P018-42-黑色", 1), ("P013-L-藏青", 1)], status="已签收",
        created_days_ago=8, delivered_days_ago=6, coupon_code="FULL600-120"))
    made.append(make_order(
        conn, order_suffix="014", user=chen,
        items=[("P010-32-深灰", 1), ("P012-L-浅蓝", 1)], status="待发货",
        created_days_ago=1, coupon_code="FULL300-50"))

    # --- 王一诺 ---
    made.append(make_order(
        conn, order_suffix="021", user=new,
        items=[("P024-均码-米白", 1)], status="待发货", created_days_ago=0))
    made.append(make_order(
        conn, order_suffix="022", user=new,
        items=[("P016-37-白色", 1)], status="运输中", created_days_ago=4))
    made.append(make_order(
        conn, order_suffix="023", user=new,
        items=[("P020-37-白色", 1)], status="已签收",
        created_days_ago=14, delivered_days_ago=12))

    return made


def seed_filler_orders(conn, count_per_user: int = 6) -> None:
    """随机补充历史订单，让数据更像真实店铺。"""
    users = {u["id"]: u for u in USERS}
    all_skus = [r["id"] for r in conn.execute(
        "SELECT id FROM product_skus WHERE stock > 0").fetchall()]
    seq = 100
    for uid, user in users.items():
        for _ in range(count_per_user):
            seq += 1
            n_items = RNG.choice([1, 1, 2])
            picks = RNG.sample(all_skus, n_items)
            items = [(sku, RNG.choice([1, 1, 2])) for sku in picks]
            created_days = RNG.randint(25, 120)
            status = RNG.choice(["已完成", "已完成", "已完成", "已签收"])
            make_order(
                conn,
                order_suffix=f"F{seq}",
                user=user, items=items, status=status,
                created_days_ago=created_days,
                delivered_days_ago=created_days - 3,
                coupon_code=None,
            )


def seed_after_sales(conn) -> None:
    row = conn.execute(
        "SELECT o.order_no, o.user_id, i.id AS item_id, i.final_paid "
        "FROM orders o JOIN order_items i ON i.order_id = o.id "
        "WHERE o.status='售后中' AND o.user_id='u_lily' LIMIT 1"
    ).fetchone()
    if row is None:
        return
    conn.execute(
        "INSERT INTO after_sales(id,order_no,order_item_id,user_id,type,status,reason,"
        "refund_amount,detail,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        ("AS20261213001", row["order_no"], row["item_id"], row["user_id"], "换货",
         "审核中", "尺码偏大，想换小一码", None,
         json.dumps({"目标SKU": "P005-S-燕麦", "差价": 0.0}, ensure_ascii=False),
         ts(days_ago(2, hour=11)), ts(days_ago(1, hour=9))),
    )


def build(reset: bool = False, verbose: bool = True) -> dict:
    """生成仿真数据，返回统计信息。CLI 与 FastAPI 的 /api/reset 共用这个入口。

    刻意不依赖 argparse：服务进程里的 sys.argv 是 uvicorn 的参数，解析会直接报错。
    """
    config.ensure_dirs()
    if reset and config.DB_PATH.exists():
        config.DB_PATH.unlink()

    with db.session() as conn:
        db.init_schema(conn)
        if db.get_meta(conn, "seed_time"):
            if verbose:
                print("数据库已存在数据，跳过。如需重建请加 --reset")
            return {"skipped": True}
        db.set_meta(conn, "seed_time", ts(NOW))
        db.set_meta(conn, "shop_name", "栗子衣橱")
        db.set_meta(conn, "agent_name", "小栗")
        seed_products(conn)
        seed_coupons(conn)
        seed_users(conn)
        demo = seed_demo_orders(conn)
        seed_filler_orders(conn)
        seed_after_sales(conn)

        n_products = conn.execute("SELECT COUNT(*) c FROM products").fetchone()["c"]
        n_skus = conn.execute("SELECT COUNT(*) c FROM product_skus").fetchone()["c"]
        n_orders = conn.execute("SELECT COUNT(*) c FROM orders").fetchone()["c"]
        n_items = conn.execute("SELECT COUNT(*) c FROM order_items").fetchone()["c"]
        n_oos = conn.execute("SELECT COUNT(*) c FROM product_skus WHERE stock=0").fetchone()["c"]

    stats = {
        "skipped": False,
        "products": n_products,
        "skus": n_skus,
        "out_of_stock": n_oos,
        "orders": n_orders,
        "order_items": n_items,
        "demo_orders": demo,
    }
    if verbose:
        print(f"仿真数据生成完成 -> {config.DB_PATH}")
        print(f"  商品 {n_products} / SKU {n_skus}（其中缺货 {n_oos}）")
        print(f"  订单 {n_orders} / 订单项 {n_items}")
        print("  演示订单：")
        for d in demo:
            print(f"    {d['order_no']}  {d['user_id']:7s} {d['status']:5s} "
                  f"实付 ¥{d['paid_amount']:.2f}（小计 {d['item_subtotal']:.2f} / "
                  f"会员折扣 {d['member_discount']:.2f} / 券 {d['coupon_discount']:.2f} / "
                  f"运费 {d['shipping_fee']:.2f}）")
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(description="生成栗子衣橱仿真数据")
    parser.add_argument("--reset", action="store_true", help="先清空旧数据库")
    args = parser.parse_args()
    build(reset=args.reset)


if __name__ == "__main__":
    main()
