-- 栗子衣橱仿真数据库 schema（P0）
-- 支付模型：实付 = 商品小计 - 会员折扣 - 优惠券折扣 + 运费
-- 优惠按商品小计比例分摊到每个订单项，退款与价保都基于分摊结果计算。

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    phone_masked  TEXT,
    member_level  TEXT NOT NULL DEFAULT '普通会员',  -- 普通会员 / 银卡 / 金卡
    member_rate   REAL NOT NULL DEFAULT 0.0,        -- 会员折扣率，如 0.05 表示 95 折
    size_profile  TEXT,                             -- JSON：上装/下装/鞋码
    preferences   TEXT,                             -- JSON：偏好品类、颜色
    password_hash TEXT,                             -- pbkdf2_sha256$rounds$salt$hash（客户版登录用）
    created_at    TEXT
);

CREATE TABLE IF NOT EXISTS products (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    category     TEXT NOT NULL,      -- 女装 / 男装 / 鞋 / 包
    sub_category TEXT,
    price        REAL NOT NULL,      -- 当前售价（吊牌价）
    material     TEXT,
    description  TEXT,
    size_chart   TEXT,               -- JSON：尺码 -> 尺寸说明
    tags         TEXT,               -- JSON 数组
    created_at   TEXT
);

CREATE TABLE IF NOT EXISTS product_skus (
    id         TEXT PRIMARY KEY,
    product_id TEXT NOT NULL REFERENCES products(id),
    sku_code   TEXT UNIQUE NOT NULL,
    size       TEXT,
    color      TEXT,
    price      REAL NOT NULL,
    stock      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS product_price_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL REFERENCES products(id),
    price      REAL NOT NULL,
    changed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS coupons (
    id         TEXT PRIMARY KEY,
    code       TEXT UNIQUE NOT NULL,
    name       TEXT NOT NULL,
    type       TEXT NOT NULL,        -- threshold（全店满减）/ category（品类满减）
    threshold  REAL NOT NULL,
    discount   REAL NOT NULL,
    category   TEXT,                 -- 仅 category 类型有值
    valid_from TEXT,
    valid_to   TEXT
);

CREATE TABLE IF NOT EXISTS user_coupons (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL REFERENCES users(id),
    coupon_id     TEXT NOT NULL REFERENCES coupons(id),
    status        TEXT NOT NULL,     -- unused / used / expired
    used_order_id TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    id             TEXT PRIMARY KEY,
    order_no       TEXT UNIQUE NOT NULL,
    user_id        TEXT NOT NULL REFERENCES users(id),
    status         TEXT NOT NULL,    -- 待发货 / 运输中 / 已签收 / 已完成 / 已取消 / 售后中
    created_at     TEXT,
    paid_at        TEXT,
    shipped_at     TEXT,
    delivered_at   TEXT,
    item_subtotal  REAL NOT NULL,
    member_discount REAL NOT NULL DEFAULT 0,
    coupon_discount REAL NOT NULL DEFAULT 0,
    shipping_fee   REAL NOT NULL DEFAULT 0,
    paid_amount    REAL NOT NULL,
    coupon_id      TEXT,
    carrier        TEXT,
    logistics_no   TEXT,
    address        TEXT,             -- JSON
    note           TEXT
);

CREATE TABLE IF NOT EXISTS order_items (
    id                       TEXT PRIMARY KEY,
    order_id                 TEXT NOT NULL REFERENCES orders(id),
    product_id               TEXT,
    sku_id                   TEXT,
    title_snapshot           TEXT,
    category                 TEXT,
    size                     TEXT,
    color                    TEXT,
    unit_price               REAL NOT NULL,
    quantity                 INTEGER NOT NULL,
    item_subtotal            REAL NOT NULL,
    allocated_member_discount REAL NOT NULL DEFAULT 0,
    allocated_coupon_discount REAL NOT NULL DEFAULT 0,
    final_paid               REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS logistics_traces (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id    TEXT NOT NULL REFERENCES orders(id),
    time        TEXT,
    status      TEXT,
    description TEXT,
    location    TEXT
);

CREATE TABLE IF NOT EXISTS after_sales (
    id            TEXT PRIMARY KEY,
    order_no      TEXT NOT NULL,
    order_item_id TEXT,
    user_id       TEXT NOT NULL,
    type          TEXT NOT NULL,     -- 退货退款 / 换货 / 仅退款 / 价保补差
    status        TEXT NOT NULL,     -- 待审核 / 审核中 / 已通过 / 已拒绝 / 已完成
    reason        TEXT,
    refund_amount REAL,
    detail        TEXT,              -- JSON：试算明细快照
    created_at    TEXT,
    updated_at    TEXT
);

-- P2：写操作提案表。Agent 只能创建 pending 提案，真正执行必须由用户确认后
-- 调用 actions.confirm()，确认时二次校验（防 TOCTOU），并记录执行结果。
CREATE TABLE IF NOT EXISTS pending_actions (
    id          TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    thread_id   TEXT,
    action_type TEXT NOT NULL,       -- submit_after_sale / cancel_order / update_address
    order_no    TEXT,
    payload     TEXT,                -- JSON：执行所需参数
    impact      TEXT,                -- JSON：给用户看的影响说明（确认卡片内容）
    status      TEXT NOT NULL,       -- pending / confirmed / rejected / failed
    result      TEXT,                -- JSON：执行结果
    created_at  TEXT,
    resolved_at TEXT
);

-- P2：跨会话长期记忆（区别于 checkpoint 里的多轮会话记忆）
CREATE TABLE IF NOT EXISTS user_memory (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    source     TEXT,                 -- 记忆来源：用户自述 / 订单推断 / 售后备注
    created_at TEXT,
    updated_at TEXT,
    UNIQUE(user_id, key)
);

-- P6：客户版会话历史。左侧「历史会话」列表与消息回放的数据源。
-- LangGraph 的 checkpoint 在内存里（MemorySaver），后端一重启就没了；
-- 这里单独落一份**给人看**的对话记录，Agent 自己的多轮上下文仍走 checkpoint。
CREATE TABLE IF NOT EXISTS chat_messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    TEXT NOT NULL,
    thread_id  TEXT NOT NULL,     -- 服务端会话号（thread_key，自带用户前缀）
    role       TEXT NOT NULL,     -- user / assistant
    content    TEXT NOT NULL,
    created_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_orders_user   ON orders(user_id);
CREATE INDEX IF NOT EXISTS idx_items_order   ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_sku_product   ON product_skus(product_id);
CREATE INDEX IF NOT EXISTS idx_trace_order   ON logistics_traces(order_id);
CREATE INDEX IF NOT EXISTS idx_pending_user  ON pending_actions(user_id, status);
CREATE INDEX IF NOT EXISTS idx_memory_user   ON user_memory(user_id);
CREATE INDEX IF NOT EXISTS idx_chat_user     ON chat_messages(user_id, thread_id, id);
