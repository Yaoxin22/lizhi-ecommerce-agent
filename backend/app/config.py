"""全局配置：从项目根目录的 .env 读取，所有路径集中在这里。"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

# backend/app/config.py -> parents[2] = 项目根目录
ROOT = Path(__file__).resolve().parents[2]

load_dotenv(ROOT / ".env", override=False)

# --- 模型 ---
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")

# --- 路径 ---
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "lizhi.db"
POLICY_DIR = ROOT / "backend" / "policies"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
TRACE_DIR = DATA_DIR / "traces"

# --- 端口 ---
BACKEND_PORT = int(os.getenv("BACKEND_PORT", "8000"))
FRONTEND_PORT = int(os.getenv("FRONTEND_PORT", "3000"))

# --- 身份与会话 ---
# AUTH_SECRET 用来给会话 token 签名。**不配就每次启动随机生成**：
# 好处是重启后旧 token 自动失效，坏处是重启后所有人要重新登录。
AUTH_SECRET = os.getenv("AUTH_SECRET", "")
SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "12"))
SESSION_COOKIE = "lizhi_session"
# 三个演示账号共用一个密码（演示用，真实产品必然是每人一密）
DEMO_PASSWORD = os.getenv("DEMO_PASSWORD", "lizhi123")

# --- 调试模式 ---
# 默认关闭：客户版只暴露业务接口与业务事件。
# 打开后才会注册 /api/users、/api/cases、/api/reset、/api/debug/switch，
# 并把路由/工具/校验等内部事件原样推给前端（/console 页面依赖它）。
EXPOSE_TRACE = os.getenv("EXPOSE_TRACE", "0").strip().lower() in {"1", "true", "yes", "on"}

# --- Agent 运行约束 ---
MAX_TOOL_CALLS = 8          # 单次请求工具调用上限，防止死循环
MAX_SPECIALIST_TOOL_CALLS = 6  # 单个专家 Agent 的工具预算（比单 Agent 更紧，倒逼一次查准）
REQUEST_TIMEOUT = 30        # 单次模型请求超时（秒）
MAX_HANDOFFS = 4            # 单轮最多专家 Agent 交接次数，防止 Agent 间互相甩锅


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
