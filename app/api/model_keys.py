"""Write-only admin settings. The API never returns provider credentials."""

import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, SecretStr

from app.agent.llm import get_model
from app.agent.main_agent import get_main_agent
from app.tools.tavily_tool import _get_client

FIELDS = {
    "chat": "OPENAI_API_KEY",
    "fast": "LLM_FAST_API_KEY",
    "embedding": "EMBEDDING_API_KEY",
    "search": "TAVILY_API_KEY",
    "ragflow": "RAGFLOW_API_KEY",
}


class KeyChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: SecretStr


def valid(value):
    return (
        isinstance(value, str)
        and 8 <= len(value) <= 512
        and all(33 <= ord(ch) <= 126 for ch in value)
    )


class KeyStore:
    def __init__(self, path):
        self.path = Path(path)
        self.defaults = {k: os.getenv(name, "") for k, name in FIELDS.items()}
        self.overrides = {}

    def load(self):
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf8"))
            if not isinstance(data, dict) or not all(
                k in FIELDS and valid(v) for k, v in data.items()
            ):
                raise RuntimeError("模型密钥文件格式错误")
            self.apply(data)

    def apply(self, data):
        changed = set()
        for k in self.overrides.keys() | data.keys():
            name = FIELDS[k]
            value = data.get(k, self.defaults[k])
            if os.getenv(name, "") != value:
                changed.add(k)
                os.environ[name] = value
        self.overrides = data
        if changed & {"chat", "fast", "embedding"}:
            get_model.cache_clear()
            get_main_agent.cache_clear()
        if "search" in changed:
            _get_client.cache_clear()

    def status(self):
        chat = os.getenv("LLM_MODEL") or os.getenv("LLM_QWEN_MAX")
        models = {
            "chat": chat,
            "fast": os.getenv("LLM_FAST") or chat,
            "embedding": os.getenv("EMBEDDING_MODEL"),
            "search": "Tavily",
            "ragflow": "RAGFlow（备用）",
        }
        result = []
        for k, name in FIELDS.items():
            if (
                k == "ragflow"
                and not os.getenv("RAGFLOW_API_URL")
                and not os.getenv(name)
            ):
                continue
            source = (
                "custom"
                if k in self.overrides
                else "env"
                if os.getenv(name)
                else "missing"
            )
            if k == "fast" and source == "missing" and os.getenv("OPENAI_API_KEY"):
                source = "shared"
            base = {
                "chat": "OPENAI_BASE_URL",
                "fast": "OPENAI_BASE_URL",
                "embedding": "EMBEDDING_BASE_URL",
                "ragflow": "RAGFLOW_API_URL",
            }.get(k)
            host = urlsplit(os.getenv(base, "")).hostname if base else "api.tavily.com"
            result.append(
                {
                    "id": k,
                    "model": models[k] or "未设置模型",
                    "source": source,
                    "host": host or "未配置地址",
                }
            )
        return result

    def update(self, k, change):
        if k not in FIELDS:
            raise HTTPException(404, "未知服务")
        data = self.overrides.copy()
        if change is None:
            data.pop(k, None)
        else:
            value = change.value.get_secret_value().strip()
            if not valid(value):
                raise HTTPException(400, "请输入 8–512 位 API Key，不要包含空格或换行")
            data[k] = value
        if k in {"chat", "fast", "embedding"}:
            effective = {**self.defaults, **data}
            if (
                urlsplit(os.getenv("OPENAI_BASE_URL", "")).hostname
                == "api.deepseek.com"
                and urlsplit(os.getenv("EMBEDDING_BASE_URL", "")).hostname
                == "api.siliconflow.cn"
                and effective["embedding"]
                and effective["embedding"] in (effective["chat"], effective["fast"])
            ):
                raise HTTPException(400, "DeepSeek 与硅基流动需要不同的密钥")
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp = tempfile.NamedTemporaryFile(
                mode="w", dir=self.path.parent, delete=False, encoding="utf8"
            )
            try:
                with tmp:
                    json.dump(data, tmp)
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
        except OSError:
            raise HTTPException(503, "密钥保存失败，请检查服务端配置目录权限") from None
        self.apply(data)
        return self.status()


store = KeyStore(
    Path(
        os.getenv("MODEL_KEYS_DIR") or Path.home() / ".deepsearch" / "deepsearch-agents"
    )
    / "keys.json"
)
