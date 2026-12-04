"""
主智能体组装与异步执行模块

负责把模型、主提示词、文件类工具和三个专家子智能体组装成 DeepAgent，
并提供 run_deep_agent 作为后续 API 层调用的统一入口。运行时还会为每个
session_id 创建独立工作目录，并把工具调用、子智能体调用和最终结果推送给前端。

事件契约（对应上线审计 P0-4）：
一次任务的完整事件序列固定为
    task_started -> (assistant_call / tool_start)* -> task_result -> task_finished
task_finished 必定出现（status: success / failed / cancelled / timeout），
前端以 task_finished 作为停止转圈的唯一依据，task_result 只携带最终文本。
"""

import asyncio
import os
import shutil
from functools import lru_cache
from pathlib import Path

from deepagents import create_deep_agent
from deepagents.backends import CompositeBackend, FilesystemBackend, StateBackend
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.errors import GraphRecursionError

from app.agent.llm import get_model
from app.agent.prompts import main_agent_content
from app.agent.subagents.database_query_agent import database_query_agent
from app.agent.subagents.knowledge_base_agent import knowledge_base_agent
from app.agent.subagents.network_search_agent import network_search_agent
from app.api.context import (
    reset_session_context,
    set_session_context,
    set_thread_context,
)
from app.api.monitor import monitor
from app.infra.log import logger

# 文件类工具由主智能体直接掌握，负责读取上传附件和生成最终交付文档
from app.tools.markdown_tools import generate_markdown
from app.tools.pdf_tools import convert_md_to_pdf
from app.tools.upload_file_read_tool import read_file_content

# 当前文件位于 app/agent/main_agent.py，parents[1] 即 app 目录
project_root_path = Path(__file__).parents[1].resolve()

# 会话输出根目录：所有 session_dir 必须落在它之下（P0-1 的纵深防御）
output_root_path = (project_root_path / "output").resolve()

# 单次任务整体超时（秒）与 LangGraph 步数上限（对应上线审计 P0-5 / P1-14）
TASK_TIMEOUT_SECONDS = float(os.getenv("TASK_TIMEOUT_SECONDS", "600"))
RECURSION_LIMIT = int(os.getenv("RECURSION_LIMIT", "60"))


@lru_cache(maxsize=1)
def get_main_agent():
    """
    组装（并缓存）主智能体。

    延迟到首次任务才创建模型与 DeepAgent：import 期不再因缺配置崩溃，
    配置错误会在启动校验或首次调用时以可读信息暴露。
    主智能体是调度中心：
    1. tools 只放最终交付相关的文件工具
    2. subagents 放网络、数据库、RAGFlow 三类信息获取助手
    3. checkpointer 通过 thread_id 保存同一会话中的执行上下文
    4. SummarizationMiddleware 压缩超长上下文（deepagents 默认内置，
       按 model-aware 阈值自动触发，无需手动配置）
    5. MemoryMiddleware 加载 /memories/AGENTS.md（跨会话长期记忆）
    """
    # 长期记忆：/memories/ 路由到磁盘上受约束的目录，其余路径仍走
    # StateBackend（线程内虚拟文件系统）。FilesystemBackend 必须
    # virtual_mode=True——文档明确这是 CompositeBackend 场景的安全用法，
    # 智能体只能碰到 memories 目录，拿不到全盘读写。
    memories_root = (project_root_path / "memories").resolve()
    memories_root.mkdir(parents=True, exist_ok=True)
    memory_backend = CompositeBackend(
        default=StateBackend(),
        routes={
            "/memories/": FilesystemBackend(root_dir=memories_root, virtual_mode=True)
        },
    )

    return create_deep_agent(
        model=get_model(),
        system_prompt=main_agent_content["system_prompt"],
        tools=[generate_markdown, convert_md_to_pdf, read_file_content],
        checkpointer=InMemorySaver(),
        subagents=[database_query_agent, network_search_agent, knowledge_base_agent],
        backend=memory_backend,
        memory=["/memories/AGENTS.md"],
    )


async def _final_answer(agent, config: dict) -> str:
    """
    从执行结束后的最终 state 里取主智能体的最终答复。

    逐 chunk 判断"当前消息是不是最终结果"不可靠（消息可能带 tool_calls、
    content 为空、或只是中途思考），只有 stream 结束后的 state 才是权威。
    """
    try:
        snapshot = await agent.aget_state(config)
        messages = (snapshot.values or {}).get("messages") or []
        for message in reversed(messages):
            content = getattr(message, "content", "")
            tool_calls = getattr(message, "tool_calls", None)
            if content and not tool_calls:
                return content if isinstance(content, str) else str(content)
    except Exception as e:  # noqa: BLE001 —— 取不到最终 state 不应吞掉任务本身的成功
        logger.warning(f"读取最终 state 失败，回退为空结果: {e}")
    return ""


async def run_deep_agent(task_query, session_id):
    """
    异步流式执行主智能体

    API 层会为每次任务传入用户问题和 session_id。本函数负责准备会话目录、
    复制上传文件、写入 ContextVar，并在流式执行过程中把关键事件上报给前端。
    :param task_query: 前端提交的原始任务问题
    :param session_id: 当前任务 ID，同时用于 thread_id、输出目录和 WebSocket 定向推送
    """
    logger.info(f"开始执行会话 session_id={session_id}")
    monitor.report_task_started(session_id)

    # 每个会话独立使用 output/session_{session_id}，避免不同用户的产物互相覆盖
    session_dir = project_root_path / "output" / f"session_{session_id}"

    # P0-1 纵深防御：API 层已做正则校验，这里在创建目录之前再确认路径确实落在
    # output 根之内。若未来新增入口绕过了 API 校验，这一层仍能挡住目录穿越。
    # 注意必须在 mkdir 之前校验，否则目录已经被穿越创建。
    if not session_dir.resolve().is_relative_to(output_root_path):
        message = f"会话目录越界，拒绝执行: {session_dir}"
        logger.error(message)
        monitor.report_task_finished(status="failed", message=message)
        return

    session_dir.mkdir(parents=True, exist_ok=True)

    # 前端和工具使用绝对路径；提示词里只给模型相对路径，降低模型误用系统绝对路径的概率
    session_dir_str = str(session_dir).replace("\\", "/")
    relative_session_dir_str = str(session_dir.relative_to(project_root_path)).replace(
        "\\", "/"
    )

    # 上传文件先落在 updated/session_{session_id}，执行前复制到本次 output 工作目录
    # 这样读文件工具和生成文件工具都只需要围绕同一个 session_dir 工作
    updated_dir_path = project_root_path / "updated" / f"session_{session_id}"
    updated_info_prompt = ""
    if updated_dir_path.exists():
        files = [f.name for f in updated_dir_path.iterdir() if f.is_file()]
        if files:
            for filename in files:
                # copy2 会保留上传文件的修改时间、权限等元数据，便于后续排查文件来源
                shutil.copy2(updated_dir_path / filename, session_dir / filename)

            # 把上传文件列表注入用户消息，提醒模型先调用 read_file_content 获取附件内容
            updated_info_prompt = (
                "\n    [已上传文件] 已加载到工作目录:\n"
                + "\n".join([f"    - {f}" for f in files])
                + "\n    请优先使用工具（read_file_content）读取并参考这些文件。"
            )

    # ContextVar 让深层工具无需显式传参，也能拿到当前会话目录和 WebSocket thread_id
    session_dir_token = set_session_context(session_dir_str)
    session_id_token = set_thread_context(session_id)

    # 前端拿到工作目录后，可以展示本次任务生成的 Markdown/PDF 等产物
    monitor.report_session_dir(session_dir_str)

    # checkpointer 依赖 thread_id 区分会话记忆；同一 session_id 会复用同一条执行上下文
    # recursion_limit 显式放宽：默认 25 步对"检索->追问->写文档"链路不够用
    config = {
        "configurable": {"thread_id": session_id},
        "recursion_limit": RECURSION_LIMIT,
    }

    # 工作环境指令是运行时动态补充的，约束模型只在当前会话目录读写文件
    path_instruction = f"""
    【工作环境指令】
    工作目录: {relative_session_dir_str}
    {updated_info_prompt}

    规则：
    1. 新生成文件必须保存到工作目录：'{relative_session_dir_str}/filename'
    2. 读取已上传的文件时，直接把文件名（例如 '开篇.txt'）作为 filename 参数
       传给 read_file_content 工具，不要带任何目录前缀。
    3. 使用相对路径，禁止使用绝对路径
    4. 若存在上传文件，请先分析内容
    """

    try:
        agent = get_main_agent()

        # 任务级 wall-clock 预算：无论 LLM/DB/搜索哪一环悬挂，任务都会在预算内终结
        async with asyncio.timeout(TASK_TIMEOUT_SECONDS):
            # astream 会持续产出模型节点、工具节点和子智能体节点的状态片段
            async for chunk in agent.astream(
                {"messages": [{"role": "user", "content": task_query + path_instruction}]},
                config=config,
            ):
                # chunk 形如 {"model": {"messages": [...]}}，这里只关心子智能体调度事件
                # 最终结果不再从中间 chunk 判断（P0-4），统一在流结束后读最终 state
                for node_name, state in chunk.items():
                    if not state or "messages" not in state:
                        continue
                    messages = state["messages"]
                    if messages and isinstance(messages, list):
                        last_msg = messages[-1]
                        if node_name == "model" and last_msg.tool_calls:
                            # 子智能体调用表现为名为 task 的工具调用
                            for tool_call in last_msg.tool_calls:
                                if tool_call["name"] == "task":
                                    # 单独上报，前端据此展示当前专家助手
                                    monitor.report_assistant(
                                        tool_call["args"]["subagent_type"],
                                        {
                                            "description": tool_call["args"][
                                                "description"
                                            ]
                                        },
                                    )

        # 流正常结束：从最终 state 取答复，随后必定发终态事件
        final_text = await _final_answer(agent, config)
        if not final_text:
            final_text = "任务已执行完成，但未返回文本内容。"
        monitor.report_task_result(final_text)
        monitor.report_task_finished(status="success", result=final_text)

    except asyncio.TimeoutError:
        message = f"任务超过 {int(TASK_TIMEOUT_SECONDS)} 秒执行预算，已终止。"
        logger.warning(f"session_id={session_id} {message}")
        monitor.report_task_finished(status="timeout", message=message)

    except asyncio.CancelledError:
        monitor.report_task_cancelled()
        monitor.report_task_finished(status="cancelled", message="任务已取消")
        raise

    except GraphRecursionError:
        # 步数上限被触发放单独提示，用户能看懂并拆分任务，而不是一句内部异常
        message = (
            f"任务达到单次执行步数上限（{RECURSION_LIMIT} 步），"
            "请把问题拆分为更小的子任务后重试。"
        )
        logger.warning(f"session_id={session_id} {message}")
        monitor._emit("error", message)
        monitor.report_task_finished(status="failed", message=message)

    except Exception as e:  # noqa: BLE001 —— 后台任务必须自己消化异常并给出终态
        # 异步执行异常也走 monitor，保证前端能收到明确错误事件与终态事件
        logger.exception(f"session_id={session_id} 执行主智能体异常")
        monitor._emit("error", f"执行主智能发生异常信息：{str(e)}")
        monitor.report_task_finished(status="failed", message=str(e))

    finally:
        # 任务结束后恢复 ContextVar，避免后续请求复用到本次会话目录或 thread_id
        reset_session_context(session_dir_token, session_id_token)


if __name__ == "__main__":
    import asyncio

    asyncio.run(
        run_deep_agent("从网络查询机器人信息，并生成Markdown文件", "test_session_001")
    )
