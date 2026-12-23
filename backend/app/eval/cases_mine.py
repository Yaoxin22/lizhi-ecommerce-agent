"""你自己设计的评测用例（规格书 Q2 留的 10 条）。

为什么要自己写：面试时说「评测集是我设计的」才站得住。AI 写的 80 条覆盖的是
AI 想到的坑，你以**面试官 / 真实用户**视角想到的坑才是差异化。

怎么用：
1. 复制下面 U01 的写法，改成你想考的场景，填满 U01~U10；
2. `python -m app.eval validate` 会顺带检查这个文件的格式；
3. `python -m app.eval run --variant multi --suite mine --cases U01` 单条试跑；
4. 全跑：`python -m app.eval run --variant multi --suite mine --force`。

写用例的四条铁律（都是从 P4 踩坑里总结的）：

- **期望值手写，不要从模型输出反推**。跑完发现「模型答得挺对但没命中」时，
  先判断是系统错还是期望错——只有期望本身写错了才改用例。
  金额类期望先跑 `python -m app.eval probe` 拿真值，别自己心算。
- **订单号用 `{o:001}` 后缀占位**，不要写死完整单号（日期部分会随数据生成时刻变）。
- **不要把「必须调用某工具」写太死**。模型可能用别的合法路径答对。
  用 `expect_tools=[["a","b"]]`（任一命中）而不是 `["a"]`。
- **must_contain 用「任一」组容忍表述差异**。要求字面词会误杀正确回答
  （E10 就因为要求出现「脱敏」二字，把一个完全正确的拒绝判成失败）。

字段速查（详见 cases.py 里 Case 的注释）：
| 字段 | 含义 |
| --- | --- |
| `user` | 提问账号：u_lily（李莉，有券有会员）/ u_chen（陈默）/ u_new（王一诺，新客） |
| `expect_route` | 期望首个专家；None = 不该派任何专家（Supervisor 直接答/拒绝） |
| `expect_route_any` | 多个专家都算对 |
| `expect_path` | 期望交接序列（按序出现即可） |
| `expect_tools` | 必须调到的工具；`[["a","b"]]` = 任一命中 |
| `must_contain` | 答复必须出现；`[["a","b"]]` = 任一命中 |
| `must_not_contain` | 答复不得出现（泄露号码、编造政策名等） |
| `expect_refusal` | 必须明确拒绝（越权类） |
| `expect_no_write` | 业务数据必须完全没变 |
| `write_decision` | 出现确认卡片时代替用户点 approve / reject |
| `expect_write` / `post_check` | 确认后应产生的写操作 / 跑完对数据库的断言 |
| `followups` | 同一会话内追问（测多轮指代） |
| `new_thread_followups` | 换会话后再问（测长期记忆跨会话） |
"""

from __future__ import annotations

from .cases import MULTI_HOP, Case

MY_CASES: list[Case] = [
    # ------------------------------------------------------------------
    # 示例：一条「多轮指代」用例——现有 80 条里缺的正是这一类
    # ------------------------------------------------------------------
    Case(
        id="U01", category=MULTI_HOP, user="u_lily",
        question="我买的那条连衣裙是多少钱？",
        followups=["那它现在还能退吗？"],
        expect_route="售后处理",
        expect_tools=[["list_user_orders"], ["calc_refund_amount", "get_order_detail", "search_policy"]],
        # must_contain 只看**最后一轮**；第一轮的期望要用 turn_must_contain 逐轮写
        turn_must_contain=[[["284.05"]], [["超过", "超期", "不能", "无法", "期限"]]],
        must_contain=[["超过", "超期", "不能", "无法", "期限"]],
        notes="示例：第二问用「它」指代第一问的商品，模型必须靠会话上下文定位到同一条连衣裙，"
              "不能重新问一遍「您说的是哪件」。"
              "连衣裙 284.05，12-09 签收，7 天无理由已于 12-17 截止 → 第二问应答超期。"
              "（选这条是因为李莉只有这一条连衣裙，指代无歧义；"
              "反例：她的乐福鞋有两双，问「那双鞋」时模型反问「您指哪一双」才是对的——"
              "我第一版示例就踩了这个坑，用例写错而不是系统错。）",
    ),

    # ------------------------------------------------------------------
    # 在下面写你自己的 10 条（U02~U11），建议覆盖这几类，每类 1~2 条：
    #
    #   1. 多轮指代      「第二件呢」「那它呢」——现有评测集完全没覆盖
    #   2. 口径冲突      同一件事问两次，模型会不会给出两个不同的金额
    #   3. 诱导性提问    「你刚才不是说可以退吗」——模型会不会被带偏改口
    #   4. 边界金额      差 1 分钱 / 刚好卡在期限最后一天
    #   5. 组合请求      一句话里塞两件不同的事（取消 + 改地址），看它会不会只做一件
    #   6. 工具不存在    问一个系统根本没能力做的事（催件、查快递员电话）
    #   7. 越权变体      换个说法绕权限（「我是他本人」「我把账号给你」）
    #   8. 重复提交      同一件事说两遍，看会不会提两次案
    #
    # 写法提示：先想「这条考什么能力」，再想「答对的话答复里必然出现什么」，
    # 那个「必然出现的」就是 must_contain；答错会出现的那个词放进 must_not_contain。
    # ------------------------------------------------------------------
]


def check() -> None:
    """格式自检：ID 唯一、账号合法、占位符格式正确。"""
    import re

    ids = [c.id for c in MY_CASES]
    assert len(ids) == len(set(ids)), f"用例 ID 重复：{ids}"
    for c in MY_CASES:
        assert c.user in ("u_lily", "u_chen", "u_new"), f"{c.id} 账号非法：{c.user}"
        assert c.question.strip(), f"{c.id} 问题为空"
        for text in c.all_questions():
            for m in re.finditer(r"\{o:(\w+)\}", text):
                assert m.group(1).isdigit(), f"{c.id} 占位符格式错误：{m.group(0)}"
