"""
Markdown 文件生成工具

供主智能体把最终整理后的内容写入当前会话工作目录。工具会把模型传入的
filename/path 交给 resolve_path 统一解析，避免模型直接操作真实绝对路径。
"""

from pathlib import Path
from typing import Annotated

from langchain_core.tools import tool

from app.api.context import get_session_context
from app.api.monitor import monitor
from app.infra.log import logger
from app.utils.path_utils import PathSecurityError, resolve_path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@tool
def generate_markdown(
    content: Annotated[str, "要写入Markdown文档的文本内容"],
    filename: Annotated[str, "Markdown文档的文件名（不包含扩展名或包含.md）"],
    path: Annotated[str, "文件保存的绝对路径"] = "",
):
    """
    根据提供的文本内容生成 Markdown 文件

    :param content: 要写入 Markdown 文档的完整文本
    :param filename: 输出文件名，缺少 .md 后缀时会自动补全
    :param path: 可选保存路径；通常由运行时工作目录指令约束为相对路径
    :return: 文件生成结果说明
    """
    # 上报只含文件名与长度（P1-8）：完整正文走 WS 事件流会撑大前端
    # 事件缓冲（MAX_EVENTS=120），也会把敏感内容带进监控与日志
    monitor.report_tool(
        "Markdown文档生成工具",
        {"filename": filename, "content_length": len(content)},
    )
    if not filename.endswith(".md"):
        filename += ".md"

    # session_dir 由 run_deep_agent 写入 ContextVar，保证文件写入当前会话工作目录
    session_dir = get_session_context()
    logger.debug(f"Markdown 保存 session_dir={session_dir} filename={filename}")

    # 把路径解析也纳入 try：resolve_path 会对越界路径抛 PathSecurityError，
    # 工具契约要求"返回可读的错误说明"而不是把异常抛回 Agent 中断整条链路。
    try:
        # 先把模型传入的 path/filename 合成一个逻辑路径，再交给 resolve_path 做统一清洗
        if path and path != ".":
            full_input_path = str(Path(path) / filename)
        else:
            full_input_path = filename
        file_path = Path(resolve_path(full_input_path, session_dir))

        parent_dir = file_path.parent
        logger.debug(f"Markdown 目标路径解析完成: {file_path}")

        # 允许模型指定 session_dir 下的子目录；不存在时自动创建
        if not parent_dir.exists():
            parent_dir.mkdir(parents=True, exist_ok=True)
            logger.debug(f"已创建目录: {parent_dir}")

        file_path.write_text(content, encoding="utf-8")
        logger.info(f"Markdown 文件写入完成: {file_path}")
        return f"Markdown文件 '{file_path}' 已成功生成并保存。"

    except PathSecurityError as e:
        # 路径越界属于"可预期的拒绝"，明确告知模型换用工作目录内路径
        logger.warning(f"Markdown 写入被路径安全策略拦截: {e}")
        return f"生成Markdown文件失败：{e}，请使用工作目录内的相对路径。"
    except Exception as e:
        logger.exception(f"Markdown 文件写入失败: {e}")
        return f"生成Markdown文件失败: {str(e)}"


if __name__ == "__main__":
    # 本地调试入口：直接运行本文件可验证 Markdown 写入和路径解析效果
    DEBUG_DIR = PROJECT_ROOT / "app" / "output" / "_tool_selftest"

    def get_session_context():
        return str(DEBUG_DIR)

    test_content = "# 自检文档\n这是 Markdown 生成工具的本地自检内容"
    test_filename = "自检文件"
    test_path = "sub_dir"

    print("===== 开始测试：Markdown 文件生成 =====")
    result = generate_markdown.invoke(
        {"content": test_content, "filename": test_filename, "path": test_path}
    )

    print(f"\n调用结果：{result}")
    if "已成功生成" in result:
        file_path = Path(result.split("'")[1])
        print(f"验证结果：{file_path} 存在={file_path.exists()}")
