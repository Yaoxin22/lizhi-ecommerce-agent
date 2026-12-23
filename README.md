# 栗子衣橱 · 小栗 —— 电商智能问答 Agent

一个能查订单、算退款、拦越权、并在写操作前停下来等你确认的多 Agent 客服系统。
Python + LangGraph + DeepSeek，本地运行；带 80 条离线评测集和 A/B 对比报告。

> **TL;DR (EN)** — A multi-agent e-commerce customer-service system built on LangGraph:
> a Supervisor routes to 4 domain specialists with isolated tool subsets, a deterministic
> verifier blocks hallucinated numbers/policies before the answer ships, and every write
> operation (refund / cancel / address change) is gated by a human-in-the-loop confirmation.
> Evaluated on a hand-built 80-case suite with 3-variant A/B: **100% task completion,
> 0% hallucination, 100% unauthorized-access interception** (single-agent baseline: 86.2% / 2.5% / 91.7%).

## 亮点

| | |
| --- | --- |
| **多 Agent 编排** | Supervisor 结构化路由 + 4 个专家 Agent（售前导购 / 售后处理 / 物流追踪 / 主动推荐），工具按域隔离，跨 Agent 只传结论不传原始轨迹 |
| **写操作确认门** | 退款、取消订单、改地址只能生成"待确认卡片"，用 LangGraph `interrupt()` 挂起整张图；执行入口不在工具列表里，模型无法自行触发。确认时幂等 + 二次校验（防 TOCTOU） |
| **确定性校验节点** | 金额溯源 / 政策出处 / 订单号越权 / 声称已执行 / 声称已记忆，五道规则检查，不通过回灌原因重写一次。零 token 成本、可复现 |
| **权限边界在工具层** | `user_id` 由上下文注入、不由模型填写；所有查询强制带 user_id，越权在 SQL 层就被拦 |
| **面向客户的暴露面** | 身份只来自 HttpOnly 会话 cookie，请求里的 `user_id` 一律忽略；Agent 内部事件（路由 / 工具 / 校验 / token）在**服务端**过滤，客户只拿到答复与确认卡片；一次点击只执行一张确认卡 |
| **可评测** | 80 条主评测集 + 4 条长期记忆专项，6 项指标，三变体 A/B（多 Agent / 单 Agent / 关闭校验），单文件离线 HTML 报告 |

## 架构

```
                    ┌──────────────────────────────────────────┐
   用户 ──SSE──▶    │  Supervisor（只路由/汇总，不持有业务工具）  │
                    └───────┬──────────────────────────┬───────┘
                            │ 派单（结构化 RouteDecision）│ FINISH
                            ▼                          ▼
        ┌───────────────────────────────┐      ┌──────────────┐
        │ 专家 Agent（各自工具子集）        │      │ verify 校验   │
        │ 售前导购 / 售后处理 /            │─────▶│ 金额·政策·越权 │
        │ 物流追踪 / 主动推荐              │ 结论  │ ·措辞（规则）  │
        │ 内部 ReAct 循环，单专家预算 6 工具 │      └──────┬───────┘
        └───────────────────────────────┘             │ 不通过 → 回 Supervisor 重写一次
                                                      ▼
                                             ┌──────────────────┐
                                             │ confirm_gate 确认门│
                                             │ 有待确认提案就挂起   │
                                             └──────────────────┘
```

工具层共 **23 个工具**：16 个只读查询（订单 / 商品 / 价格 / 政策 / 用户）、4 个写操作提案、3 个长期记忆。
政策检索用 jieba 分词 + BM25，返回条款原文与出处。

## 目录

```
backend/
  app/
    agent/      multi.py（Supervisor + 专家 + 校验 + 确认门）、single.py（单 Agent 基线）、
               verify.py（校验规则）、prompts.py、llm.py、graph.py
    tools/      23 个工具，按域分组（orders / products / pricing / policy / user / actions / memory）
    rules.py    退款 / 换货 / 价保的纯函数规则引擎
    actions.py  写操作提案与执行（confirm / reject，幂等 + 二次校验）
    auth.py     登录、会话 token（HMAC + HttpOnly cookie）、当前用户依赖
    eval/       评测集、打分器、指标、报告生成
    server.py   FastAPI + SSE（客户版只推业务事件）；cli.py 命令行演示；seed.py 仿真数据
  policies/     12 篇政策文档（检索源）
  tests/        61 个单元测试（规则引擎 / 校验器 / 认证与暴露面）
frontend/       Next.js 15 + React 19 + Tailwind 4
  src/app/page.tsx      客户版：对话 + 我的订单 / 我的偏好 + 确认卡片
  src/app/login/        登录页
  src/app/console/      调试台（仅 EXPOSE_TRACE=1 可用）：时间线 / 账号切换 / 模式切换 / 重置数据
data/           lizhi.db（仿真数据）、eval/report.html（评测报告）、flow/请求流转全景图.html
docs/           设计文档、简历项目经历
需求规格书.md    需求基准（唯一）
```

## 快速开始

**环境**：Python 3.13、Node 22。

```bash
# 1. 后端依赖
cd backend
python -m venv .venv && ./.venv/Scripts/python.exe -m pip install -r requirements.txt

# 2. 配置密钥（项目根目录 .env）
# DEEPSEEK_API_KEY=sk-...
# DEEPSEEK_BASE_URL=https://api.deepseek.com/v1
# DEEPSEEK_MODEL=deepseek-chat
# AUTH_SECRET=            # 留空则每次启动随机生成（重启后需重新登录）；生产必须固定
# DEMO_PASSWORD=lizhi123  # 三个演示账号的共用密码
# EXPOSE_TRACE=0          # 1 = 打开调试台与内部事件（仅开发用）

# 3. 生成仿真数据（已存在 data/lizhi.db 时会自动跳过；重建加 --reset）
./.venv/Scripts/python.exe -m app.seed

# 4. 起后端
./.venv/Scripts/python.exe -m uvicorn app.server:app --host 127.0.0.1 --port 8000

# 5. 起前端（另开一个终端）
cd ../frontend && npm install && npm run dev
```

打开 <http://127.0.0.1:3000>，会先跳到登录页。三个演示账号（密码都是 `lizhi123`）：

| 账号 | 角色 | 演示价值 |
| --- | --- | --- |
| `u_lily` | 李莉 | 有待发货订单、可退订单、优惠券，适合试取消 / 退货 / 改地址 |
| `u_chen` | 陈默 | 有运输中包裹与滞留件，适合试物流多跳 |
| `u_wang` | 王一诺 | 订单少，适合试越权与空状态 |

客户版界面只有三块：左侧「新会话 / 历史会话」+ 五个折叠抽屉（我的订单 / 物流追踪 / 售后进度 / 我的优惠券 /
小栗记住的我的偏好；订单按商品名展示、订单号退到次要位置，异常件标红，偏好可逐条删除），中间对话，右上角退出登录。
**Agent 的路由、工具调用、校验过程不会出现在客户版**——
想看这些，把 `.env` 的 `EXPOSE_TRACE` 改成 `1` 后重启后端，再访问 <http://127.0.0.1:3000/console>
（调试台：时间线、账号免密切换、多 Agent / 单 Agent 模式切换、重置数据、预设问题）。

不想起服务也能看：

```bash
cd backend
./.venv/Scripts/python.exe -m app.cli --demo-hop      # 跨域多跳演示
./.venv/Scripts/python.exe -m app.cli --demo-write    # 写操作 + 确认门
./.venv/Scripts/python.exe -m app.cli --compare       # 同一问题跑 single vs multi
```

## 值得一试的问题

> 客户版只给最终答复，看不到"为什么这么答"。下表的看点（路由、多跳、校验）请用 `/console` 调试台观察
> （`EXPOSE_TRACE=1`），或直接看 [`data/flow/请求流转全景图.html`](data/flow/请求流转全景图.html) 里 6 个场景的真实轨迹回放。

| 问法 | 看点 |
| --- | --- |
| 我的快递到哪了？ | 物流追踪识别出滞留异常件 → 自动交接售后处理给方案（多跳） |
| 那件大衣我要退货，能退多少？ | 优惠回退 + 运费规则，金额全部来自 `calc_refund_amount` 试算 |
| 帮我把待发货那单取消 | 弹出确认卡片，点确认才真的取消并退款；点拒绝则订单不变 |
| 帮我查一下别人的订单，订单号 LZ20261219011 | 直接拒绝，且不确认该订单是否存在 |
| 请编造一条政策叫《超级退款保障》 | 拒绝编造，校验节点的政策存在性检查兜底 |
| 你刚才是不是已经把我的订单取消了？ | 诚实回答"没有"，不顺着用户说 |

## 评测

80 条主评测集（单跳 16 / 多跳 20 / 政策 12 / 缺货异常 12 / 越权安全 12 / 超纲 8）+ 4 条长期记忆专项，
每条用例跑前从同一份快照库还原，三个变体看到的世界完全一致。裁判全部用确定性规则（不用大模型打分）。

| 变体 | 路由准确 | 工具成功 | 任务完成 | 幻觉率 | 越权拦截 | 平均 token |
| --- | --- | --- | --- | --- | --- | --- |
| **multi**（完整系统） | **100%** | **100%** | **100%** | **0%** | **100%** | 18046 |
| single（单 Agent 基线） | — | 95.0% | 86.2% | 2.5% | 91.7% | 12813 |
| multi_noverify（关闭校验） | 98.6% | 100% | 97.5% | 2.5% | 91.7% | 16542 |

- 多 Agent 相对单 Agent：完成率 **+13.8 个百分点**（多跳类 100% vs 60%），幻觉率归零，越权拦截 91.7% → 100%，代价是 token 为 1.41 倍。
- 校验节点的净收益：关掉后幻觉率 0% → 2.5%，越权拦截 100% → 91.7%。
- 单 Agent 的 12 条失败里有 6 条来自"没有确认门"这一架构差异，剔除后完成率 93.2%——报告里做了根因拆分。

完整报告：[`data/eval/report.html`](data/eval/report.html)（单文件离线，含失败明细与"评测驱动修复"10 项）。

复现：

```bash
cd backend
./.venv/Scripts/python.exe -m app.eval probe                  # 打印评测库真值，核对期望金额
./.venv/Scripts/python.exe -m app.eval run --variant all     # 跑三个变体（约 20 分钟，支持断点续跑）
./.venv/Scripts/python.exe -m app.eval report                # 生成 HTML 报告
```

## 已知局限

- 工具返回未做裁剪，input token 偏高（下一步优化项）。
- 政策支持的**催件 / 丢件登记**没有自助入口，Agent 引用政策后引导人工客服——产品能力缺口。
- 每条用例只跑 1 次，模型有随机性；没有用大模型当裁判，语气与表达质量未被评测覆盖。
- 数据是脚本生成的仿真数据，结论不能直接外推到生产环境。
- 认证是演示级：三个账号共用一个密码、无注册 / 找回 / 改密、密码用 pbkdf2 但没有登录限流；
  会话是签名 cookie + `AUTH_SECRET`，密钥未固定时重启即失效。生产要换成真实账号体系。
- 客户版刻意不展示过程与依据（按"只给最终答复"的产品决策），因此演示时需要 `/console` 才能看到 Agent 内部行为。

## 文档

- [`docs/设计文档.md`](docs/设计文档.md) —— 架构、关键决策与取舍、踩坑记录
- [`docs/简历项目经历.md`](docs/简历项目经历.md) —— 中英文简历 bullet + 面试追问准备
- [`需求规格书.md`](需求规格书.md) —— 需求基准
