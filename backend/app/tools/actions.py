"""写操作提案工具（P2）。

**关键安全边界**：这里的所有工具都只创建「待确认提案」，不修改任何业务数据。
真正的执行入口是 `app.actions.confirm()`，它只接受用户确认指令，
模型无法通过工具调用触发执行——所以即使模型被提示词注入骗了，
也最多产生一张待确认卡片，不会真的退钱或改地址。
"""

from __future__ import annotations

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from .. import actions
from ._common import current_thread_id, dumps, error, ok, require_user


def _wrap(exc: actions.ActionError) -> str:
    return dumps({"error": exc.to_dict()})


@tool
def propose_after_sale(config: RunnableConfig, order_no: str, sale_type: str,
                       reason: str, order_item_id: str | None = None,
                       target_sku_id: str | None = None) -> str:
    """创建一张「提交售后单」的待确认卡片（不会真的提交）。

    参数 order_no 为订单号；sale_type 取值：退货退款 / 换货 / 价保补差；
    reason 为售后原因，填「质量问题」会走 15 天期限与运费补偿规则；
    order_item_id 为要处理的订单项 ID（来自 get_order_detail），换货与价保必填；
    target_sku_id 为换货目标 SKU（来自 check_stock 或 get_product_detail），换货必填。

    **sale_type 只有上面三种，不要填其他值**：催件、丢件登记、破损登记、投诉都**不是**售后单类型，
    系统没有自助入口——遇到这类诉求不要调用本工具，直接告知用户联系人工客服登记。

    **调用前必须已经试算过**（calc_refund_amount / quote_exchange / calc_price_protect），
    不要跳过试算直接调用本工具。
    用户明确说「帮我提交」「确认要退」「帮我申请」时才调用；用户只是问「能退吗」不要调用。
    """
    uid, err = require_user(config)
    if err:
        return err
    try:
        result = actions.propose_after_sale(
            user_id=uid, thread_id=current_thread_id(config),
            order_no=order_no, order_item_id=order_item_id,
            sale_type=sale_type, reason=reason, target_sku_id=target_sku_id,
        )
    except actions.ActionError as exc:
        return _wrap(exc)
    return ok(
        状态="PENDING_CONFIRMATION",
        说明="已生成待确认操作，**尚未执行**。必须由用户确认后才会真正提交。",
        操作ID=result["action_id"],
        确认卡片=result["impact"],
        下一步="把确认卡片内容展示给用户，并明确告知：确认后才会执行；用户拒绝则不执行",
    )


@tool
def propose_cancel_order(config: RunnableConfig, order_no: str, reason: str = "用户主动取消") -> str:
    """创建一张「取消订单」的待确认卡片（不会真的取消）。

    仅「待发货」订单可取消；已发货订单请走退货流程。
    用户明确说「帮我取消」「这单不要了」时才调用。
    """
    uid, err = require_user(config)
    if err:
        return err
    try:
        result = actions.propose_cancel_order(
            user_id=uid, thread_id=current_thread_id(config),
            order_no=order_no, reason=reason,
        )
    except actions.ActionError as exc:
        return _wrap(exc)
    return ok(
        状态="PENDING_CONFIRMATION",
        说明="已生成待确认操作，**尚未执行**。必须由用户确认后才会真正取消订单并退款。",
        操作ID=result["action_id"],
        确认卡片=result["impact"],
        下一步="把确认卡片内容展示给用户，强调取消不可恢复",
    )


@tool
def propose_update_address(config: RunnableConfig, order_no: str, 收件人: str,
                           手机: str, 省市区: str, 详细地址: str) -> str:
    """创建一张「修改收货地址」的待确认卡片（不会真的修改）。

    仅「待发货」订单可改地址。四个地址字段都必须由用户提供，不要自行编造。
    用户明确说「帮我改地址」「寄到别的地方」时才调用。
    """
    uid, err = require_user(config)
    if err:
        return err
    try:
        result = actions.propose_update_address(
            user_id=uid, thread_id=current_thread_id(config),
            order_no=order_no,
            new_address={"收件人": 收件人, "手机": 手机, "省市区": 省市区, "详细地址": 详细地址},
        )
    except actions.ActionError as exc:
        return _wrap(exc)
    return ok(
        状态="PENDING_CONFIRMATION",
        说明="已生成待确认操作，**尚未执行**。必须由用户确认后才会真正修改地址。",
        操作ID=result["action_id"],
        确认卡片=result["impact"],
        下一步="把新旧地址对比展示给用户，强调修改后不可再次自助修改",
    )


@tool
def list_pending_actions(config: RunnableConfig) -> str:
    """查询当前会话中还没确认的写操作提案。

    用户问「我刚才那个操作确认了吗」「有哪些待确认的」时使用。
    """
    uid, err = require_user(config)
    if err:
        return err
    rows = actions.list_pending(uid, current_thread_id(config))
    return ok(
        count=len(rows),
        待确认操作=[
            {
                "操作ID": r["id"],
                "类型": actions.ACTION_TYPES.get(r["action_type"], r["action_type"]),
                "订单号": r["order_no"],
                "创建时间": r["created_at"],
                "确认卡片": r["impact"],
            }
            for r in rows
        ],
    )
