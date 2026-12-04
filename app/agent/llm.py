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

from dotenv import find_dotenv, load_dotenv
from langchain.chat_models import init_chat_model

# find_dotenv 会从当前目录向上查找 .env，适合脚本和 Web 服务从不同入口启动的场景
load_dotenv(find_dotenv())

# 单次 LLM 请求的超时秒数与重试次数，均可通过环境变量覆盖
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT", "120"))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "2"))


@lru_cache(maxsize=1)
def get_model():
    """
    创建（并缓存）项目统一复用的模型对象。

    :raises RuntimeError: LLM_QWEN_MAX 未配置时抛出可读错误，
        由调用方决定是降级还是终止任务
    """
    model_name = os.getenv("LLM_QWEN_MAX")
    if not model_name:
        raise RuntimeError("缺少 LLM_QWEN_MAX 配置，无法创建大模型客户端")

    # 使用 OpenAI 兼容协议接入模型；具体模型名由 .env 中的 LLM_QWEN_MAX 控制
    return init_chat_model(
        model=model_name,
        model_provider="openai",
        timeout=LLM_TIMEOUT_SECONDS,
        max_retries=LLM_MAX_RETRIES,
    )
