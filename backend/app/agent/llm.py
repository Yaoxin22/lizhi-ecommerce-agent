"""DeepSeek 客户端封装（OpenAI 兼容接口，可随时切换其他模型）。"""

from __future__ import annotations

from langchain_openai import ChatOpenAI

from .. import config


def build_llm(temperature: float = 0.0, model: str | None = None) -> ChatOpenAI:
    if not config.DEEPSEEK_API_KEY:
        raise RuntimeError(
            "未配置 DEEPSEEK_API_KEY，请检查项目根目录的 .env 文件"
        )
    return ChatOpenAI(
        model=model or config.DEEPSEEK_MODEL,
        api_key=config.DEEPSEEK_API_KEY,
        base_url=config.DEEPSEEK_BASE_URL,
        temperature=temperature,
        timeout=config.REQUEST_TIMEOUT,
        max_retries=2,
    )
