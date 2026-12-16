"""
集中配置校验模块

启动时一次性报出全部缺失配置，而不是像过去那样：
- 缺 TAVILY_API_KEY 在 import 期抛 MissingAPIKeyError（看不出缺什么）
- /health/ready 又只检查三个变量，漏掉真正会导致功能残缺的依赖

校验分级：
1. REQUIRED_KEYS   —— 缺任意一项直接拒绝启动（fail fast，但报错信息完整）
2. OPTIONAL_GROUPS —— 缺失只降级对应子智能体，服务仍可提供其余能力
"""

import os

# 缺失即拒绝启动：主链路（LLM + 网络搜索）依赖的变量
REQUIRED_KEYS: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "TAVILY_API_KEY",
)

# 缺失只降级不阻断：按能力组归类，报告时能直接指出哪个助手不可用
OPTIONAL_GROUPS: dict[str, tuple[str, ...]] = {
    "knowledge_base": (
        "EMBEDDING_BASE_URL",
        "EMBEDDING_API_KEY",
        "EMBEDDING_MODEL",
    ),
    "mysql": (
        "MYSQL_USER",
        "MYSQL_PASSWORD",
        "MYSQL_DATABASE",
    ),
}

# ---------------------------------------------------------------------------
# 知识库上传（/api/kb/* 管理端点）配置
# ---------------------------------------------------------------------------

# 单个知识库文档的大小上限（默认 20MB）：知识库文档参与全量索引与 embedding，
# 从严于会话附件的 50MB——超大文件既拖慢解析预检，又会推高重建成本
KB_UPLOAD_MAX_SIZE = int(os.getenv("KB_UPLOAD_MAX_SIZE", str(20 * 1024 * 1024)))

# 写端点权限红线（默认 true）：APP_AUTH_TOKEN 未启用时，/api/kb 的上传与重建
# 端点直接 503 拒绝服务，杜绝"无鉴权的公开写接口"。仅在本机明确需要
# 免 token 调试时才设 KB_UPLOAD_REQUIRE_AUTH=0 放行。
KB_UPLOAD_REQUIRE_AUTH = os.getenv(
    "KB_UPLOAD_REQUIRE_AUTH", "1"
).strip().lower() not in {
    "0",
    "false",
}


def validate_settings() -> dict:
    """
    汇总当前环境变量配置状态。

    :return: {
        "required_missing": [...],           # 缺失的必需变量
        "groups": {name: bool, ...},         # 各可选能力组是否配置完整
    }
    """
    required_missing = [key for key in REQUIRED_KEYS if not os.getenv(key)]
    if not (os.getenv("LLM_MODEL") or os.getenv("LLM_QWEN_MAX")):
        required_missing.append("LLM_MODEL")
    groups = {
        name: all(os.getenv(key) for key in keys)
        for name, keys in OPTIONAL_GROUPS.items()
    }
    return {"required_missing": required_missing, "groups": groups}
