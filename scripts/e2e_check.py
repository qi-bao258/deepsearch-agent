"""
端到端验证脚本（上线清单 P0-2）

真实调用 LLM/Tavily/MySQL 链路，验证任务从提交到终态事件的完整闭环。
不依赖前端：直接打 REST + WebSocket，事件流逐条打印。

用法：
    # 默认综合问题（验证知识库链路）
    uv run python scripts/e2e_check.py

    # 指定任意问题（验证网络搜索/数据库链路时换问题措辞）
    uv run python scripts/e2e_check.py --query "查一下有哪些药品表"

    # 指定服务地址与鉴权 token（与 .env 的 APP_AUTH_TOKEN 一致，未启用鉴权时留空）
    uv run python scripts/e2e_check.py --base http://localhost:8000 --token xxx

判定通过的标准：打印出 task_finished 或 task_cancelled 终态事件，退出码 0；
超时 / error 事件 / 连接失败退出码 1。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
import uuid


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="DeepSearch Agent 端到端验证")
    parser.add_argument("--base", default="http://localhost:8000", help="后端地址")
    parser.add_argument("--token", default="", help="APP_AUTH_TOKEN，未启用鉴权留空")
    parser.add_argument(
        "--query",
        default="结合本地知识库，总结2026年全球投资展望中对资产配置的核心建议",
        help="提交给智能体的问题",
    )
    parser.add_argument(
        "--timeout", type=float, default=300.0, help="整体超时秒数，超时视为失败"
    )
    return parser.parse_args()


async def main() -> int:
    import base64
    import os

    import httpx
    import websockets  # uvicorn[standard] 附带

    args = parse_args()
    args.token = args.token or os.getenv("APP_AUTH_TOKEN", "")
    thread_id = uuid.uuid4().hex[:12]

    headers = {"Authorization": f"Bearer {args.token}"} if args.token else {}
    base = args.base.rstrip("/")

    ws_url = f"{base.replace('http', 'ws', 1)}/ws/{thread_id}"
    protocols = ["deepsearch"]
    if args.token:
        encoded = base64.urlsafe_b64encode(args.token.encode()).decode().rstrip("=")
        protocols.insert(0, "auth." + encoded)
    started = time.monotonic()
    async with websockets.connect(
        ws_url, subprotocols=protocols, open_timeout=10
    ) as ws:
        async with httpx.AsyncClient(timeout=30, headers=headers) as client:
            print(f"[1/3] 提交任务 thread_id={thread_id}")
            response = await client.post(
                f"{base}/api/task",
                json={"query": args.query, "thread_id": thread_id},
            )
            if response.status_code != 200:
                print(f"提交失败 HTTP {response.status_code}: {response.text}")
                return 1
            print(f"      响应：{json.dumps(response.json(), ensure_ascii=False)}")

        print("[2/3] 等待终态")
        while True:
            remaining = args.timeout - (time.monotonic() - started)
            if remaining <= 0:
                print(f"超时（{args.timeout}s）未收到终态事件 -> FAIL")
                return 1
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except asyncio.TimeoutError:
                print(f"超时（{args.timeout}s）未收到终态事件 -> FAIL")
                return 1
            event = json.loads(raw)
            name = event.get("event", "?")
            message = event.get("message", "")
            elapsed = time.monotonic() - started
            print(f"      [{elapsed:6.1f}s] {name}: {message[:120]}")

            if name == "task_finished":
                data = event.get("data") or {}
                result_text = data.get("result")
                if data.get("status") != "success" or not result_text:
                    print(f"[3/3] FAIL {data.get('status')}")
                    if "401" in str(data.get("message")):
                        print("模型认证失败，请检查后端凭据与服务地址")
                    return 1
                print(f"[3/3] 收到终态事件 {name} -> PASS")
                print(f"      结果预览：{str(result_text)[:300]}")
                print(f"      总耗时 {elapsed:.1f}s（记入性能基线）")
                return 0
            if name in ("task_cancelled", "error"):
                print(f"[3/3] 收到异常终态 {name} -> FAIL（原因见上方事件）")
                return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
