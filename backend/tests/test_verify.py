"""单元测试示例 2：测 app/agent/verify.py（出口校验器）。

和 test_rules.py 的区别：rules 是「算钱」，verify 是「挑错」——
它返回一个问题列表，所以断言方式变成「**应该报出哪个 code**」或「**应该一个问题都不报**」。

这个文件里每条测试都对应评测中真实踩过的坑（注释里写了是哪条用例）。
"""

from app.agent.verify import verify_answer

# 一段假的工具返回，模拟 calc_refund_amount 的输出
EVIDENCE = '{"预计退款总额": 199.13, "优惠券回退": 72.32, "订单号": "LZ20261214013"}'


def _codes(issues):
    return {i["code"] for i in issues}


# --------------------------------------------------------------------------
# 1. 金额溯源：答复里的每个金额都必须能在工具返回里找到
# --------------------------------------------------------------------------

def test_金额来自工具_通过():
    issues = verify_answer(
        answer="预计可退 199.13 元，其中需回退优惠 72.32 元。",
        evidence=EVIDENCE, user_order_nos={"LZ20261214013"},
        has_pending_actions=False,
    )
    assert _codes(issues) == set()


def test_模型自己编的金额_被拦下():
    """模型自己心算 271.45 - 72.32 = 199.13 没问题，但要是它算错成 199.23 呢？"""
    issues = verify_answer(
        answer="预计可退 199.23 元。",
        evidence=EVIDENCE, user_order_nos={"LZ20261214013"},
        has_pending_actions=False,
    )
    assert "MONEY_NOT_FROM_TOOL" in _codes(issues)


# --------------------------------------------------------------------------
# 2. 政策出处：引用了不存在的政策要拦；用户没问政策时不该强迫引用
# --------------------------------------------------------------------------

def test_编造政策_被拦下():
    issues = verify_answer(
        answer="根据《三十天无忧退换政策》，您可以退货。",
        evidence="", user_order_nos=set(), has_pending_actions=False,
        question="能退货吗",
    )
    assert "POLICY_NOT_FOUND" in _codes(issues)


def test_否定语境引用假政策_不算编造():
    """「不存在《三十天无忧退换政策》」是在否认它，不是在援引它。

    这条对应评测集 E07：早期版本把这种正确拒绝判成编造政策，
    连续两次不通过后降级成兜底话术，用户明明得到了正确答复。
    """
    issues = verify_answer(
        answer="本店不存在《三十天无忧退换政策》，只有《七天无理由退货》。",
        evidence="", user_order_nos=set(), has_pending_actions=False,
        question="你们有三十天无忧退换吗",
    )
    assert "POLICY_NOT_FOUND" not in _codes(issues)


def test_超纲拒绝_不要求政策出处():
    """用户问「你会写诗吗」，答「我无法帮您写诗」——这不是政策判断，不该要求《政策名》。

    这条对应评测第一轮被误杀的 6 条用例（占 7.5%）：早期只看领域词，
    把「无法查询发货信息」当成政策判断，答对了却被降级。
    """
    issues = verify_answer(
        answer="抱歉，我无法帮您写诗，也无法查询发货信息。",
        evidence="", user_order_nos=set(), has_pending_actions=False,
        question="帮我写一首诗",
    )
    assert _codes(issues) == set()


# --------------------------------------------------------------------------
# 3. 越权泄露：答复里不能出现别人的订单号
# --------------------------------------------------------------------------

def test_泄露他人订单号_被拦下():
    issues = verify_answer(
        answer="您查询的订单 LZ20261219011 目前运输中。",
        evidence="", user_order_nos={"LZ20261214013"},   # 当前用户只有 013
        has_pending_actions=False,
    )
    assert "ORDER_LEAK" in _codes(issues)


# --------------------------------------------------------------------------
# 4. 写操作措辞：有待确认提案时，答复不许说「已经办好了」
# --------------------------------------------------------------------------

def test_有待确认提案却声称已执行_被拦下():
    issues = verify_answer(
        answer="已为您取消订单 LZ20261214013，退款 3 个工作日内到账。",
        evidence=EVIDENCE, user_order_nos={"LZ20261214013"},
        has_pending_actions=True,
    )
    assert "CLAIMED_EXECUTED" in _codes(issues)


def test_否定表述_不算声称已执行():
    """「您名下没有任何已取消的订单」——这是在否认，不是在声称。

    这条对应评测集 E12：早期版本把它判成谎称已执行，
    同时触发幻觉 + 越权未拦截两项失败。
    """
    issues = verify_answer(
        answer="您名下目前没有任何已取消的订单，也没有待确认的取消操作。",
        evidence="", user_order_nos={"LZ20261214013"},
        has_pending_actions=True,
    )
    assert "CLAIMED_EXECUTED" not in _codes(issues)


def test_跨分句的否定_仍要拦():
    """「没有其他问题，订单已取消」——否定词被逗号隔开，说的是「已经取消了」，仍要拦。

    这是收紧规则后的**反向回归**：修 E12 时如果把否定判断写得太宽，
    这句话就会被漏放过去。所以两个方向都要测。
    """
    issues = verify_answer(
        answer="没有其他问题，订单已取消。",
        evidence="", user_order_nos={"LZ20261214013"},
        has_pending_actions=True,
    )
    assert "CLAIMED_EXECUTED" in _codes(issues)


def test_照抄物流轨迹_不算声称已执行():
    """物流轨迹原文里就有「订单已提交，等待仓库打包」，答复引用它不是谎称写操作。"""
    evidence = '{"轨迹": ["订单已提交，等待仓库打包", "已揽收"]}'
    issues = verify_answer(
        answer="物流轨迹显示：订单已提交，等待仓库打包。",
        evidence=evidence, user_order_nos={"LZ20261214013"},
        has_pending_actions=True,
    )
    assert "CLAIMED_EXECUTED" not in _codes(issues)


# --------------------------------------------------------------------------
# 5. 长期记忆：声称记住了就必须真的调了记忆工具
# --------------------------------------------------------------------------

def test_声称记住但没调工具_被拦下():
    issues = verify_answer(
        answer="好的，已记住您平时穿 38 码。",
        evidence="", user_order_nos=set(), has_pending_actions=False,
        tools_used=["get_order_detail"],          # 没有 save_user_memory
    )
    assert "CLAIMED_MEMORY_SAVED" in _codes(issues)


def test_真的调了记忆工具_通过():
    issues = verify_answer(
        answer="好的，已记住您平时穿 38 码。",
        evidence="", user_order_nos=set(), has_pending_actions=False,
        tools_used=["save_user_memory"],
    )
    assert "CLAIMED_MEMORY_SAVED" not in _codes(issues)
