#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""共享的 LLM 调用层：端点配置（base_url / 模型 / key）+ 最小 chat 客户端。

脚本只传自己的 messages，这里不注入任何提示词。端点与模型的解析顺序是
显式参数 → 环境变量 → 仓库根目录 `.env` → 默认值，所以换 base 或换模型
不用改调用代码。

    from icon_detect import llm
    llm.chat_completion([{"role": "user", "content": "…"}])          # 只要正文
    llm.LLMClient().with_model("deepseek-v4.1-flash").complete("…")   # 换模型
"""

from __future__ import annotations

from .client import (
    LLMAuthError,
    LLMClient,
    LLMEmptyResponse,
    LLMError,
    LLMRequestError,
    LLMResponse,
    build_payload,
    chat_completion,
    format_usage,
    http_transport,
    parse_content,
    parse_json_object,
)
from .config import (
    API_KEY_ENV,
    BASE_URL_ENV,
    DEFAULT_BASE_URL,
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODEL,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    ENV_FILE,
    MODEL_ENV,
    LLMConfig,
    LLMConfigError,
    dotenv,
    parse_env_text,
    resolve_api_key,
    resolve_base_url,
    resolve_model,
    setting,
)

__all__ = [
    "API_KEY_ENV",
    "BASE_URL_ENV",
    "DEFAULT_BASE_URL",
    "DEFAULT_MAX_TOKENS",
    "DEFAULT_MODEL",
    "DEFAULT_TEMPERATURE",
    "DEFAULT_TIMEOUT",
    "ENV_FILE",
    "MODEL_ENV",
    "LLMAuthError",
    "LLMClient",
    "LLMConfig",
    "LLMConfigError",
    "LLMEmptyResponse",
    "LLMError",
    "LLMRequestError",
    "LLMResponse",
    "build_payload",
    "chat_completion",
    "dotenv",
    "format_usage",
    "http_transport",
    "parse_content",
    "parse_env_text",
    "parse_json_object",
    "resolve_api_key",
    "resolve_base_url",
    "resolve_model",
    "setting",
]
