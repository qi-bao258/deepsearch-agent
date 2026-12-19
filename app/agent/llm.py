"""
大模型初始化模块

负责从 .env 中读取模型配置，并创建项目统一复用的模型对象。
后续主智能体和子智能体都从这里获取模型，避免在多个文件里重复加载环境变量。

工程约束（对应上线审计 P0-5 / P0-7）：
1. get_model 延迟初始化——import 本模块不再创建客户端，缺配置不会导致服务起不来；
2. 显式设置 timeout / max_retries——不再依赖 openai SDK 默认值
   （默认超时 600s × 3 次尝试，单次失败可阻塞约 30 分钟）。
"""

import os
from functools import lru_cache
from urllib.parse import urlsplit

from dotenv import find_dotenv, load_dotenv
from langchain.chat_models import init_chat_model

# find_dotenv 会从当前目录向上查找 .env，适合脚本和 Web 服务从不同入口启动的场景
load_dotenv(find_dotenv())

# 单次 LLM 请求的超时秒数与重试次数，均可通过环境变量覆盖
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT", "120"))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "2"))


@lru_cache(maxsize=2)
def get_model(tier: str = "standard"):
    """
    创建（并缓存）项目统一复用的模型对象。

    :raises RuntimeError: 主模型未配置时抛出可读错误，
        由调用方决定是降级还是终止任务
    """
    model_name = os.getenv("LLM_MODEL") or os.getenv("LLM_QWEN_MAX")
    if tier == "fast":
        model_name = os.getenv("LLM_FAST") or model_name
    if not model_name:
        raise RuntimeError("缺少 LLM_MODEL 配置，无法创建大模型客户端")

    base_url = os.getenv("OPENAI_BASE_URL", "").strip().rstrip("/")
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if tier == "fast":
        key = os.getenv("LLM_FAST_API_KEY", "").strip() or key
    if not key or not base_url:
        raise RuntimeError("请配置 OPENAI_BASE_URL 和 OPENAI_API_KEY")
    options = {}
    if urlsplit(base_url).hostname == "api.deepseek.com":
        if (
            key == os.getenv("EMBEDDING_API_KEY", "").strip()
            and urlsplit(os.getenv("EMBEDDING_BASE_URL", "")).hostname
            == "api.siliconflow.cn"
        ):
            raise RuntimeError("DeepSeek 与硅基流动必须分别使用各自的 API Key")
        # ChatOpenAI cannot round-trip DeepSeek reasoning_content across tools.
        options["extra_body"] = {"thinking": {"type": "disabled"}}
    return init_chat_model(
        model=model_name,
        model_provider="openai",
        base_url=base_url,
        api_key=key,
        timeout=LLM_TIMEOUT_SECONDS,
        max_retries=LLM_MAX_RETRIES,
        **options,
    )
