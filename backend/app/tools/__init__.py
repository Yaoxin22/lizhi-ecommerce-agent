"""工具注册表：Agent 只能看到这里列出的工具。

工具分三类：
1. 只读查询工具（P0）：订单 / 商品 / 价格 / 政策 / 用户
2. 写操作提案工具（P2）：只能创建待确认卡片，不能真正执行
3. 长期记忆工具（P2）：低风险写操作，只影响用户自己的偏好档案

真正的写操作执行入口在 `app.actions.confirm()`，**不在工具列表里**，
模型无法通过工具调用触发执行。
"""

from __future__ import annotations

from langchain_core.tools import BaseTool

from .actions import (
    list_pending_actions,
    propose_after_sale,
    propose_cancel_order,
    propose_update_address,
)
from .memory import forget_user_memory, list_user_memory, save_user_memory
from .orders import get_after_sale_records, get_logistics_trace, get_order_detail, list_user_orders
from .policy import list_policies, search_policy
from .pricing import calc_price, calc_price_protect, calc_refund_amount, quote_exchange
from .products import check_stock, get_product_detail, get_size_chart, search_products
from .user import get_user_profile, list_coupons

ORDER_TOOLS: list[BaseTool] = [
    list_user_orders,
    get_order_detail,
    get_logistics_trace,
    get_after_sale_records,
]

PRODUCT_TOOLS: list[BaseTool] = [
    get_product_detail,
    check_stock,
    search_products,
    get_size_chart,
]

PRICING_TOOLS: list[BaseTool] = [
    calc_price,
    calc_refund_amount,
    quote_exchange,
    calc_price_protect,
]

POLICY_TOOLS: list[BaseTool] = [search_policy, list_policies]

USER_TOOLS: list[BaseTool] = [get_user_profile, list_coupons]

# 写操作提案：只生成待确认卡片
ACTION_TOOLS: list[BaseTool] = [
    propose_after_sale,
    propose_cancel_order,
    propose_update_address,
    list_pending_actions,
]

MEMORY_TOOLS: list[BaseTool] = [save_user_memory, list_user_memory, forget_user_memory]

ALL_TOOLS: list[BaseTool] = (
    ORDER_TOOLS + PRODUCT_TOOLS + PRICING_TOOLS + POLICY_TOOLS + USER_TOOLS
)

# 多 Agent 全量（含提案与记忆），用于 single 模式的 A/B 对照
ALL_TOOLS_WITH_ACTIONS: list[BaseTool] = ALL_TOOLS + ACTION_TOOLS + MEMORY_TOOLS

# 专家 Agent 按域取工具子集（缩小工具范围能显著提升工具调用准确率）
TOOLS_BY_DOMAIN: dict[str, list[BaseTool]] = {
    "售前导购": PRODUCT_TOOLS + [calc_price, get_user_profile, list_coupons, search_policy]
                + MEMORY_TOOLS,
    "售后处理": [get_order_detail, list_user_orders, calc_refund_amount, quote_exchange,
               calc_price_protect, get_after_sale_records, search_policy, check_stock,
               get_product_detail] + ACTION_TOOLS + MEMORY_TOOLS,
    "物流追踪": [get_logistics_trace, get_order_detail, list_user_orders, search_policy]
                + [propose_cancel_order, propose_update_address, list_pending_actions],
    "主动推荐": [get_user_profile, search_products, check_stock, get_product_detail, calc_price]
                + MEMORY_TOOLS,
}

__all__ = [
    "ALL_TOOLS",
    "ALL_TOOLS_WITH_ACTIONS",
    "TOOLS_BY_DOMAIN",
    "ORDER_TOOLS",
    "PRODUCT_TOOLS",
    "PRICING_TOOLS",
    "POLICY_TOOLS",
    "USER_TOOLS",
    "ACTION_TOOLS",
    "MEMORY_TOOLS",
]
