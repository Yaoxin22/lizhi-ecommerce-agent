"""商品、库存相关工具（只读）。"""

from __future__ import annotations

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from .. import db
from ._common import error, ok

CATEGORIES = ("女装", "男装", "鞋", "包")


def _find_product(conn, product_id: str) -> dict | None:
    """按商品 ID 或名称关键词定位商品。

    三级匹配：精确 ID → 标题包含关键词 → 二元片段模糊匹配。
    最后一级是为了兜住「羊毛大衣」这种说法——标题是「羊毛混纺双面呢大衣」，
    整串 LIKE 匹配不到，但用户确实在说这件商品（P4 评测里因为这个产生了
    PRODUCT_NOT_FOUND 工具报错）。模糊匹配要求至少命中 2 个二元片段，
    避免把不相关商品硬凑上来。
    """
    kw = (product_id or "").strip()
    if not kw:
        return None
    row = db.query_one(conn, "SELECT * FROM products WHERE id = ?", (kw.upper(),))
    if row:
        return row
    row = db.query_one(conn, "SELECT * FROM products WHERE title LIKE ? LIMIT 1", (f"%{kw}%",))
    if row:
        return row

    if len(kw) < 3:
        return None
    grams = {kw[i:i + 2] for i in range(len(kw) - 1)}
    threshold = max(2, len(grams) // 2)
    best: dict | None = None
    best_score = 0
    for p in db.query(conn, "SELECT * FROM products"):
        score = sum(1 for g in grams if g in p["title"])
        if score > best_score:
            best, best_score = p, score
    if best and best_score >= threshold:
        return best
    return None


def _sku_rows(conn, product_id: str) -> list[dict]:
    return db.query(
        conn,
        "SELECT id, size, color, price, stock FROM product_skus WHERE product_id = ? "
        "ORDER BY size, color",
        (product_id,),
    )


def _price_info(conn, product: dict) -> dict:
    history = db.query(
        conn,
        "SELECT price, changed_at FROM product_price_history WHERE product_id = ? "
        "ORDER BY changed_at DESC LIMIT 3",
        (product["id"],),
    )
    original = history[-1]["price"] if history else product["price"]
    return {
        "当前售价": product["price"],
        "原价": original,
        "近期调价": [
            {"价格": h["price"], "生效时间": h["changed_at"]} for h in history
        ],
    }


@tool
def get_product_detail(config: RunnableConfig, product_id: str) -> str:
    """查询商品详情：价格、材质、尺码表、全部 SKU 的库存。

    参数 product_id 可以是商品 ID（如 P015）或商品名称关键词（如「乐福鞋」）。
    用户问「这双鞋多少钱」「有什么颜色」「尺码表」时使用。
    """
    with db.session() as conn:
        product = _find_product(conn, product_id)
        if product is None:
            return error("PRODUCT_NOT_FOUND", f"未找到商品：{product_id}，可先用 search_products 检索")
        skus = _sku_rows(conn, product["id"])
        price = _price_info(conn, product)

    return ok(
        商品={
            "商品ID": product["id"],
            "名称": product["title"],
            "品类": product["category"],
            "子类": product["sub_category"],
            "材质": product["material"],
            "描述": product["description"],
            "标签": product["tags"],
            "尺码表": product["size_chart"],
        },
        价格=price,
        SKU=[
            {"SKU": s["id"], "尺码": s["size"], "颜色": s["color"],
             "价格": s["price"], "库存": s["stock"], "是否有货": s["stock"] > 0}
            for s in skus
        ],
        缺货SKU=[s["id"] for s in skus if s["stock"] <= 0],
    )


@tool
def check_stock(config: RunnableConfig, product_id: str, size: str | None = None,
                color: str | None = None) -> str:
    """查询某商品指定尺码/颜色的实时库存。

    参数 product_id 为商品 ID 或名称关键词；size、color 可选，不填返回该商品全部 SKU 库存。
    用户问「38 码还有货吗」「这个颜色还有吗」时使用。换货、推荐替代款前必须先查库存。
    """
    with db.session() as conn:
        product = _find_product(conn, product_id)
        if product is None:
            return error("PRODUCT_NOT_FOUND", f"未找到商品：{product_id}")
        skus = _sku_rows(conn, product["id"])

    if size:
        skus = [s for s in skus if s["size"] == size]
    if color:
        skus = [s for s in skus if s["color"] == color]

    if not skus:
        return error(
            "SKU_NOT_FOUND",
            f"商品「{product['title']}」没有 {size or ''}/{color or ''} 这样的规格",
            该商品可选规格=[f"{s['size']}/{s['color']}" for s in _all_skus(product["id"])],
        )

    in_stock = [s for s in skus if s["stock"] > 0]
    return ok(
        商品ID=product["id"],
        商品名称=product["title"],
        查询条件={"尺码": size, "颜色": color},
        结果=[
            {"SKU": s["id"], "尺码": s["size"], "颜色": s["color"],
             "价格": s["price"], "库存": s["stock"], "是否有货": s["stock"] > 0}
            for s in skus
        ],
        有货数量=len(in_stock),
        结论=("有货" if in_stock else "全部缺货"),
        建议=(None if in_stock else
             "可考虑：换同款其他有货的规格、改为退货退款，或用 search_products 找相似替代款"),
    )


def _all_skus(product_id: str) -> list[dict]:
    with db.session() as conn:
        return _sku_rows(conn, product_id)


@tool
def search_products(
    config: RunnableConfig,
    keyword: str | None = None,
    category: str | None = None,
    size: str | None = None,
    color: str | None = None,
    in_stock_only: bool = True,
    max_price: float | None = None,
    limit: int = 8,
) -> str:
    """按条件检索店内商品，用于售前推荐与缺货替代款。

    参数说明：
    - keyword：名称/描述/标签关键词，如「乐福鞋」「通勤」「真皮」；
    - category：女装 / 男装 / 鞋 / 包；
    - size、color：按规格筛选，填了就只返回该规格有货的商品；
    - in_stock_only：默认 True，只返回有货商品；
    - max_price：价格上限；
    - limit：返回条数，默认 8，最大 20。
    """
    limit = max(1, min(int(limit), 20))
    sql = "SELECT * FROM products WHERE 1=1"
    params: list = []
    if keyword:
        sql += " AND (title LIKE ? OR description LIKE ? OR tags LIKE ?)"
        kw = f"%{keyword}%"
        params += [kw, kw, kw]
    if category:
        if category not in CATEGORIES:
            return error("BAD_CATEGORY", f"品类只能是 {CATEGORIES} 之一，收到：{category}")
        sql += " AND category = ?"
        params.append(category)
    if max_price is not None:
        sql += " AND price <= ?"
        params.append(float(max_price))
    sql += " ORDER BY price DESC LIMIT 60"

    with db.session() as conn:
        products = db.query(conn, sql, params)
        results = []
        for p in products:
            skus = _sku_rows(conn, p["id"])
            if size:
                skus = [s for s in skus if s["size"] == size]
            if color:
                skus = [s for s in skus if s["color"] == color]
            if in_stock_only:
                skus = [s for s in skus if s["stock"] > 0]
            if (size or color or in_stock_only) and not skus:
                continue
            results.append({
                "商品ID": p["id"],
                "名称": p["title"],
                "品类": p["category"],
                "价格": p["price"],
                "材质": p["material"],
                "标签": p["tags"],
                "可选规格": [f"{s['size']}/{s['color']}(余{s['stock']})" for s in skus][:12],
                "有货规格数": len(skus),
            })
            if len(results) >= limit:
                break

    return ok(count=len(results), 商品=results,
              提示=(None if results else "没有符合条件的商品，可放宽筛选条件再试"))


@tool
def get_size_chart(config: RunnableConfig, product_id: str) -> str:
    """查询商品尺码表与尺码选择建议。

    参数 product_id 为商品 ID 或名称关键词。用户问「我该穿多大」「38 码对应多少脚长」时使用。
    """
    with db.session() as conn:
        product = _find_product(conn, product_id)
        if product is None:
            return error("PRODUCT_NOT_FOUND", f"未找到商品：{product_id}")
    return ok(
        商品ID=product["id"],
        商品名称=product["title"],
        品类=product["category"],
        尺码表=product["size_chart"],
        选码建议=[
            "服饰按尺码表选择，实际尺寸可能存在 1–2cm 手工测量误差",
            "鞋码按脚长选择：脚长（mm）+ 5mm = 鞋内长",
            "脚长介于两个尺码之间时建议选大一码",
            "修身版型在两码之间建议选大码",
        ],
        政策依据="《尺码选择建议》第1–4条；如需换码见《换货规则》",
    )
