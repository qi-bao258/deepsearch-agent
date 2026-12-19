"""
Tavily 网络搜索工具模块

封装 internet_search 工具，供网络搜索子智能体检索互联网公开信息
工具内部会先通过 monitor 上报调用参数，再请求 Tavily API 返回结构化搜索结果

工程约束（对应上线审计 P0-5 / P0-7）：
1. 客户端延迟初始化——import 期不再创建 TavilyClient，缺 API Key 不会导致服务起不来；
2. 瞬时失败（超时/网络错误/5xx/429）自动重试，指数退避；
3. 不可重试错误（401/配额用尽/参数错误）转成中文可读说明返回给模型，
   让模型知道"不该继续重试"，而不是把英文原始异常丢进上下文。
"""

import os
import time
from functools import lru_cache
from typing import Literal

from dotenv import load_dotenv
from langchain_core.tools import tool
from tavily import TavilyClient
from tavily.errors import (
    BadRequestError,
    ForbiddenError,
    InvalidAPIKeyError,
    UsageLimitExceededError,
)

from app.api.monitor import monitor

load_dotenv()

# 重试次数与退避间隔；次数可用环境变量调整
TAVILY_MAX_ATTEMPTS = int(os.getenv("TAVILY_MAX_ATTEMPTS", "3"))
_RETRY_BACKOFF_SECONDS = (0.5, 1.0, 2.0)


@lru_cache(maxsize=1)
def _get_client() -> TavilyClient:
    """
    创建（并缓存）Tavily 客户端。

    :raises RuntimeError: TAVILY_API_KEY 未配置时抛出可读错误
    """
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("缺少 TAVILY_API_KEY 配置，网络搜索助手不可用")
    return TavilyClient(api_key=api_key)


# @tool 会把函数签名和 docstring 暴露给 DeepAgents，模型据此决定是否调用以及如何填参
@tool
def internet_search(
    query: str,
    topic: Literal["news", "finance", "general"] = "general",
    max_results: int = 5,
    include_raw_content: bool = False,
):
    """
    根据用户问题检索互联网公开信息

    注意：本工具只用于外部公开网页、新闻、政策等信息，
    不用于查询业务数据库或私有知识库。
    :param query: 搜索关键词或自然语言问题
    :param topic: 搜索主题，可选 news、finance、general
    :param max_results: 返回的最大结果数
    :param include_raw_content: 是否返回网页原文；False 返回摘要，True 尝试返回完整正文
    :return: Tavily 返回的结构化搜索结果；失败时返回中文错误说明
    """
    # 工具内部埋点比外层 stream 解析更直接：只要工具被调用，前端就能看到本次搜索参数
    # 这里只上报查询参数，不上报搜索结果正文，避免监控事件体过大
    monitor.report_tool(
        tool_name="网络搜索工具",
        args={
            "query": query,
            "topic": topic,
            "max_results": max_results,
            "include_raw_content": include_raw_content,
        },
    )

    # 瞬时失败重试：超时、网络抖动、服务端 5xx / 429
    last_error: Exception | None = None
    for attempt in range(1, TAVILY_MAX_ATTEMPTS + 1):
        try:
            return _get_client().search(
                query=query,
                topic=topic,
                max_results=max_results,
                include_raw_content=include_raw_content,
            )
        except RuntimeError as e:
            # 配置缺失属于永久性失败，直接告知模型不要重试
            return f"网络搜索不可用：{e}"
        except (InvalidAPIKeyError, ForbiddenError, UsageLimitExceededError) as e:
            # 鉴权/配额类错误重试没有意义，返回可读说明让模型停止尝试
            return (
                f"网络搜索被服务端拒绝（{type(e).__name__}）。请换用其他信息来源。"
            )
        except BadRequestError:
            # 参数错误重试同样无意义，提示模型修正查询词
            return "网络搜索请求参数不合法。请调整搜索关键词后重试。"
        except Exception as e:  # noqa: BLE001 —— 瞬时网络错误进入退避重试
            last_error = e
            if attempt < TAVILY_MAX_ATTEMPTS:
                backoff = _RETRY_BACKOFF_SECONDS[
                    min(attempt - 1, len(_RETRY_BACKOFF_SECONDS) - 1)
                ]
                time.sleep(backoff)

    return (
        f"网络搜索失败（已重试 {TAVILY_MAX_ATTEMPTS} 次）："
        f"{type(last_error).__name__}。"
        "可以稍后再试，或改用知识库检索。"
    )


if __name__ == "__main__":
    from pprint import pprint

    # 本地调试入口：直接运行本文件可验证 TAVILY_API_KEY 和 Tavily API 是否可用
    pprint(
        internet_search.invoke(
            {"query": "2026中国法定节假日放假安排表，我天天都想要放假"}
        )
    )
