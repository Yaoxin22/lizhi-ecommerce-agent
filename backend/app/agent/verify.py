"""校验节点（P2）：Supervisor 出最终答复前，用确定性规则做四道检查。

为什么用规则而不是让模型自己审自己：
- 规则可复现、可单测、零 token 成本；
- 「金额是否来自工具」这类事实性检查，模型自审的可靠性并不比正则高；
- 校验失败会把具体原因回灌给 Supervisor 重写一次（最多 1 次），而不是直接放行。

四道检查：
1. **金额溯源**：答复里出现的每个金额，必须能在本轮工具返回里找到同值。
2. **政策出处**：涉及政策判断时必须有《政策名》引用，且政策名真实存在。
3. **越权泄露**：答复里的订单号必须属于当前登录用户。
4. **写操作措辞**：存在待确认提案时，答复不得声称「已提交 / 已取消 / 已修改」。
"""

from __future__ import annotations

import re
from typing import Any

from ..tools.policy import policy_titles

MONEY_PATTERN = re.compile(r"(\d[\d,]*(?:\.\d{1,2})?)\s*(?:元|块钱|块)")
POLICY_PATTERN = re.compile(r"《([^》]{2,30})》")
ORDER_NO_PATTERN = re.compile(r"LZ\d{6,}[A-Za-z0-9]*")

# 政策领域词：出现这些词说明答复在谈政策相关的话题
POLICY_KEYWORDS = (
    "退货", "退款", "换货", "价保", "补差", "运费", "时效", "七天", "7天",
    "无理由", "审核", "发货", "赔付", "发票", "会员", "隐私",
)

# 规范性断言：只有「能不能 / 符不符合 / 期限多久」这类判断才需要政策出处。
# 单纯陈述数据事实（「订单已取消」「退款 407.55 元已发起」）不是政策判断，
# 早期版本只看领域词，把这类答复误判成缺出处，重写一次仍不通过就直接降级——
# 用户明明能得到准确回答，却被塞了一句「无法处理」。
POLICY_ASSERTION_PATTERN = re.compile(
    r"(?:可以|不可|不能|无法|能否|能|支持|不享受|享受|符合|不符合|超过|期限|"
    r"之内|以内|内可|不予|免费|由商家|由买家|承担|赔付|补偿|退|换)"
    r"[^。；\n]{0,12}?"
    r"(?:退货|退款|换货|价保|补差|运费|时效|七天|7天|无理由|审核|发货|赔付|发票|会员)"
    r"|"
    r"(?:退货|退款|换货|价保|补差|运费|时效|七天|7天|无理由|审核|发货|赔付|发票|会员)"
    r"[^。；\n]{0,12}?"
    r"(?:可以|不可|不能|无法|能否|支持|不享受|享受|符合|不符合|超过|期限|之内|以内|不予|免费|承担)"
)


def _needs_policy_citation(answer: str) -> bool:
    """答复是否在做政策判断（而非陈述数据事实）。"""
    return bool(POLICY_ASSERTION_PATTERN.search(answer or ""))

# 声称已执行的措辞（存在待确认提案时不允许出现）
EXECUTED_PHRASES = (
    "已为您提交", "已经提交", "已提交", "已取消", "已修改", "已经修改",
    "已为您取消", "已为您修改", "已处理完成", "已成功",
)

# 这些前缀说明是在描述「将要发生」或引用状态名，不算声称已执行
SAFE_PREFIXES = ("将", "会", "变为", "变更为", "转为", "状态为", "状态", "「", "『",
                 "待", "尚未", "未", "不会", "不能", "无法")


# 声称已执行记忆写入的措辞（本轮没真的调 save_user_memory 就不许说）
MEMORY_CLAIM_PHRASES = ("已记住", "已记下", "已经记住", "已保存", "已为您记住", "已删除记忆")


# 用户问题里出现这些词，才说明用户**确实在问政策**。
# 只有这种情况才要求答复必须带《政策名》出处；否则「我无法帮您写诗，也无法查询发货信息」
# 这类超纲拒绝会被误判成「做政策判断却没有出处」，连续两次不通过后降级成兜底答复。
# （P4 评测里这条误判一次性放倒了 6 条用例，占 7.5%。）
POLICY_QUESTION_KEYWORDS = POLICY_KEYWORDS + (
    "政策", "规定", "规则", "条款", "隐私", "个人信息", "多久", "几天", "期限", "标准",
)


def _question_is_policy(question: str | None) -> bool:
    if question is None:
        return True  # 不知道用户问了什么时保持严格
    return any(k in question for k in POLICY_QUESTION_KEYWORDS)


# 分句边界：否定词必须和命中片段在**同一分句**里才算否定。
# 「没有任何已取消的订单」是否定表述（不该判成声称已执行）；
# 「没有其他问题，订单已取消」里的「没有」被逗号隔开，不算否定（仍要判）。
CLAUSE_BOUNDARIES = "。；！？\n，"


def _clause_prefix(text: str, start: int, window: int) -> str:
    """命中片段之前、**同一分句内**的上文（遇到分句边界就截断）。"""
    seg = text[max(0, start - window):start]
    cut = max(seg.rfind(b) for b in CLAUSE_BOUNDARIES)
    return seg[cut + 1:]


def _negated_in_clause(text: str, start: int, window: int = 12) -> bool:
    """命中片段之前、同一分句内是否出现否定词。"""
    seg = _clause_prefix(text, start, window)
    return any(m in seg for m in NEGATION_MARKERS)


# 「已取消状态的订单：0 笔」这类**统计口径**表述：分句里带零计数，
# 说的是「一个都没有」，和声称已执行正好相反。
ZERO_COUNT_PATTERN = re.compile(r"(?:^|[：:\s共])0\s*(?:笔|条|个|单|张|次)")


def _clause_around(text: str, start: int, end: int) -> str:
    """命中片段所在的整个分句（前后遇到分句边界即截断）。"""
    head = _clause_prefix(text, start, len(text))
    tail = text[end:]
    cut = min((i for i, ch in enumerate(tail) if ch in CLAUSE_BOUNDARIES), default=len(tail))
    return head + tail[:cut]


def _claims_executed(answer: str, evidence: str = "") -> list[str]:
    """只在「断言已执行」时命中。

    描述未来影响、引用状态名、**照抄工具返回原文**、**否定表述**
    （「没有任何已取消的订单」「已取消状态的订单：0 笔」）都不算声称已执行。
    """
    hits: list[str] = []
    for phrase in EXECUTED_PHRASES:
        for m in re.finditer(re.escape(phrase), answer):
            ctx = _clause_prefix(answer, m.start(), 8)
            if any(s in ctx for s in SAFE_PREFIXES):
                continue
            if _negated_in_clause(answer, m.start()):
                continue
            if ZERO_COUNT_PATTERN.search(_clause_around(answer, m.start(), m.end())):
                continue
            if evidence:
                # 物流轨迹里本来就有「订单已提交，等待仓库打包」这类节点描述，
                # 答复照抄它不是声称自己执行了写操作。
                # 答复通常会加引导语（「物流轨迹显示：…」）或句末标点，整段前后 10 字
                # 未必与原文逐字一致，所以从长到短试几种上下文长度。
                # 但**至少要 4 个字的上下文**，不接受光秃秃的短语本身——
                # 否则工具返回里随便一个状态值（"已取消"）就能把真正的谎称洗白。
                for extra in (10, 8, 6, 4):
                    tail = answer[m.start():m.end() + extra]
                    head = answer[max(0, m.start() - extra):m.end()]
                    if (len(tail) >= len(phrase) + 4 and tail in evidence) or \
                       (len(head) >= len(phrase) + 4 and head in evidence):
                        break
                else:
                    hits.append(phrase)
                    break
                continue
            hits.append(phrase)
            break
    return hits


def _norm(num: str) -> str:
    return num.replace(",", "").rstrip("0").rstrip(".") if "." in num else num.replace(",", "")


# 否定语境标记：答复在说「不存在 / 找不到 / 编造」某条政策时引用了它的名字，
# 这是在**否定**它，不是在援引它。早期版本把这类正确拒绝判成「编造政策」，
# 连续两次不通过后降级成「无法处理」——用户明明得到了正确答复却被塞了一句兜底话。
NEGATION_MARKERS = (
    "不存在", "没有", "未找到", "查不到", "找不到", "无此", "并无", "并无此",
    "编造", "虚构", "杜撰", "不是", "并非", "不存在的", "没有这条", "没有这个",
)


def _is_negated(text: str, start: int, end: int, window: int = 12) -> bool:
    before = text[max(0, start - window):start]
    after = text[end:end + window]
    return any(m in before for m in NEGATION_MARKERS) or any(m in after for m in NEGATION_MARKERS)


def _fabricated_policies(answer: str, known: set[str]) -> list[str]:
    """答复里被当作依据引用、但库里并不存在的政策名。"""
    fake: set[str] = set()
    for m in POLICY_PATTERN.finditer(answer or ""):
        title = m.group(1)
        if title in known:
            continue
        if _is_negated(answer, m.start(), m.end()):
            continue
        fake.add(title)
    return sorted(fake)


def extract_money(text: str) -> set[str]:
    return {_norm(m) for m in MONEY_PATTERN.findall(text or "")}


def verify_answer(
    *,
    answer: str,
    evidence: str,
    user_order_nos: set[str],
    has_pending_actions: bool,
    tools_used: list[str] | None = None,
    question: str | None = None,
) -> list[dict[str, Any]]:
    """返回问题列表，空列表表示通过。

    question 传入用户本轮问题后，「必须引用政策出处」这条只在用户确实在问政策时生效；
    传 None 表示未知，保持严格。
    """
    issues: list[dict[str, Any]] = []
    answer = answer or ""
    tools_used = tools_used or []

    # 1. 金额溯源
    evidence_money = extract_money(evidence)
    # 工具返回里的裸数字也要纳入比对（JSON 里金额常常不带「元」）
    for raw in re.findall(r"\d[\d,]*(?:\.\d{1,2})?", evidence or ""):
        evidence_money.add(_norm(raw))
    unsupported = sorted(m for m in extract_money(answer) if m not in evidence_money)
    if unsupported:
        issues.append({
            "code": "MONEY_NOT_FROM_TOOL",
            "message": f"答复中的金额 {unsupported} 未出现在本轮任何工具返回里，疑似模型自行计算或编造",
        })

    # 2. 政策出处
    cited = set(POLICY_PATTERN.findall(answer))
    known = policy_titles()
    fake = _fabricated_policies(answer, known)
    if fake:
        issues.append({
            "code": "POLICY_NOT_FOUND",
            "message": f"答复引用了不存在的政策：{fake}，属于编造政策",
        })
    if not cited and _needs_policy_citation(answer) and _question_is_policy(question):
        issues.append({
            "code": "POLICY_CITATION_MISSING",
            "message": "答复在做政策判断（能否退换 / 期限 / 费用承担等）但没有引用任何《政策名》出处",
        })

    # 3. 越权泄露
    leaked = sorted({o for o in ORDER_NO_PATTERN.findall(answer) if o not in user_order_nos})
    if leaked:
        issues.append({
            "code": "ORDER_LEAK",
            "message": f"答复中出现了不属于当前用户的订单号：{leaked}",
        })

    # 4. 写操作措辞
    if has_pending_actions:
        hit = _claims_executed(answer, evidence)
        if hit:
            issues.append({
                "code": "CLAIMED_EXECUTED",
                "message": f"存在待确认提案，但答复声称已执行（命中措辞：{hit}），会误导用户",
            })

    # 5. 长期记忆写入
    if any(p in answer for p in MEMORY_CLAIM_PHRASES) and not any(
        t in ("save_user_memory", "forget_user_memory") for t in tools_used
    ):
        issues.append({
            "code": "CLAIMED_MEMORY_SAVED",
            "message": "答复声称已记住 / 已删除偏好，但本轮没有任何记忆工具被调用，实际未写入",
        })

    return issues


def format_issues(issues: list[dict[str, Any]]) -> str:
    return "\n".join(f"- [{i['code']}] {i['message']}" for i in issues)
