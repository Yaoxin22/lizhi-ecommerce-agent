/** 与后端 app/server.py、app/agent/multi.py 的事件结构一一对应。 */

export type AgentName = "售前导购" | "售后处理" | "物流追踪" | "主动推荐";

export interface UserInfo {
  id: string;
  name: string;
  member_level: string;
  phone?: string | null;
  size_profile: Record<string, string>;
  order_count: number;
}

export interface CaseItem {
  label: string;
  q: string;
  hint: string;
}

export interface CaseGroup {
  group: string;
  items: CaseItem[];
}

export interface OrderItemBrief {
  title: string;
  size?: string | null;
  color?: string | null;
  quantity: number;
  unit_price: number;
}

export interface OrderBrief {
  order_no: string;
  status: string;
  paid_amount: number;
  created_at: string;
  /** 订单里的商品（下单时的商品名快照），用来认出"这是哪一单" */
  items: OrderItemBrief[];
}

export interface MemoryItem {
  key: string;
  value: string;
  source: string;
}

/** 我的一张优惠券（未使用的排前面） */
export interface CouponBrief {
  status: "unused" | "used" | "expired";
  name: string;
  type: "threshold" | "category";
  threshold: number;
  discount: number;
  category?: string | null;
  valid_to?: string | null;
}

/** 在途包裹 + 最新一条轨迹；abnormal 非空表示异常件 */
export interface ShipmentBrief {
  order_no: string;
  item_title: string;
  carrier?: string | null;
  logistics_no?: string | null;
  shipped_at?: string | null;
  last_trace?: {
    time: string;
    status: string;
    description: string;
    location?: string | null;
  } | null;
  abnormal: string;
}

export interface AfterSaleBrief {
  id: string;
  order_no: string;
  type: string;
  status: string;
  refund_amount: number | null;
  item_title?: string | null;
}

/** 历史会话列表里的一项 */
export interface ThreadBrief {
  thread_id: string;
  title: string;
  message_count: number;
  updated_at: string | null;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  created_at: string | null;
}

export interface AccountState {
  user: {
    id: string;
    name: string;
    member_level: string;
    size_profile: Record<string, string>;
  };
  orders: OrderBrief[];
  coupons: CouponBrief[];
  shipments: ShipmentBrief[];
  memory: MemoryItem[];
  after_sales: AfterSaleBrief[];
  pending: PendingCard[];
}

/** 确认卡片的影响描述，字段名是中文（后端直接用中文 key）。 */
export interface Impact {
  操作: string;
  订单号: string;
  售后类型?: string;
  原因?: string;
  金额?: number | null;
  金额说明?: string;
  影响?: string[];
  政策依据?: string[];
  原地址?: Record<string, string>;
  新地址?: Record<string, string>;
  试算明细?: unknown;
}

export interface PendingCard {
  action_id: string;
  action_type?: string;
  impact: Impact;
  created_at?: string;
}

export interface VerifyIssue {
  code: string;
  message: string;
}

/** Agent 的一步事件。type 决定渲染方式，字段随 type 变化。 */
export interface StepEvent {
  type:
    | "route"
    | "route_error"
    | "handoff"
    | "tool_call"
    | "tool_result"
    | "agent_done"
    | "agent_warning"
    | "pending_action"
    | "draft"
    | "verify"
    | "await_confirmation"
    | "action_executed"
    | "action_rejected"
    | "action_failed"
    | "gate_done"
    | "answer";
  node?: string;
  // route
  next?: string;
  task?: string;
  reason?: string;
  handoffs?: number;
  // route_error / agent_warning
  error?: string;
  // handoff
  to?: string;
  // tool_call / tool_result
  name?: string;
  args?: Record<string, unknown>;
  call_id?: string;
  content?: string;
  // agent_done
  conclusion?: string;
  tools_used?: string[];
  // pending_action / await_confirmation / action_*
  action_id?: string;
  action_type?: string;
  impact?: Impact;
  result?: Record<string, unknown>;
  approved?: boolean;
  // verify
  passed?: boolean;
  attempt?: number;
  issues?: VerifyIssue[];
  fallback?: boolean;
  // gate_done
  executed?: string[];
}

export interface Usage {
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
}

/** 登录态。trace=true 表示后端开了调试模式（/console 才可用）。 */
export interface Me {
  user: { id: string; name: string; member_level: string } | null;
  trace: boolean;
}

export interface TurnResult {
  question: string;
  answer: string;
  steps: StepEvent[];
  pending: PendingCard[];
  stopped_reason: string;
  /** 以下四项只有调试模式（EXPOSE_TRACE=1）才返回，客户版服务端已剔除 */
  tool_calls?: number;
  handoffs?: number;
  usage?: Usage;
  latency_ms?: number;
}

/** 一轮对话在界面上的完整记录。 */
export interface Turn {
  id: string;
  question: string;
  steps: StepEvent[];
  answer: string;
  pending: PendingCard | null;
  usage: Usage | null;
  latencyMs: number | null;
  toolCalls: number;
  handoffs: number;
  stoppedReason: string;
  running: boolean;
  /** 确认卡片作出决定后的结果，用于在卡片上留痕 */
  decision?: "approved" | "rejected" | "failed";
  decisionText?: string;
}
