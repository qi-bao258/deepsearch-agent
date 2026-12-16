"""
本地轻量知识库核心模块（RAGFlow 的本地替代实现）

职责与 RAGFlow 对齐：把企业内部非结构化文档切块、向量化、按问题检索出相关片段。
不依赖任何外部服务进程，只使用项目已有依赖（pypdf / python-docx / openpyxl / numpy）
加上一个 OpenAI 兼容的 Embedding 接口（默认 BAAI/bge-m3）。

设计要点：
1. 切块、相似度计算都是纯函数，便于单测和结果复现；
2. 索引落盘为 docs/knowledge_base/.kb_index/ 下的 npz + json，避免每次任务重新嵌入；
3. 文档指纹（路径 + 大小 + 修改时间）参与索引校验，文档增删改后自动重建；
4. 检索只返回原文片段与来源，不生成结论，最终汇总交给主智能体，语义与 RAGFlow 工具一致。

混合检索（对齐 GPT-Researcher / Local Deep Research / RAGFlow 的成熟做法）：
- 纯向量检索对中文专名、型号、数字等精确词命中率低（bge-m3 embedding 会把
  "贝莱德2026"抹平成语义空间里相近的泛化向量）；BM25 关键词通道恰好补足这一点。
- 两路召回用 Reciprocal Rank Fusion（RRF）融合，不需要分数归一化，业界默认做法。
- BM25 语料随文档指纹缓存落盘，指纹不变时直接复用，不重复分词。
- 命中后做相邻块合并（同文档连续片段拼回上下文）与来源多样性约束
  （top_k 不被同一份文档占满），这两点是多文档调研场景的关键质量手段。
- KB_HYBRID=0 可整体退回纯向量行为，作为故障回退开关。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Optional

import numpy as np
import requests
from dotenv import find_dotenv, load_dotenv

# 与其他工具模块保持一致：从当前目录向上查找 .env，保证脚本与 Web 服务都能拿到配置
load_dotenv(find_dotenv())

# 知识库根目录：默认指向项目自带示例文档 docs/knowledge_base
# 支持通过 .env 的 KB_ROOT 覆盖（可为相对路径，相对于项目根目录）
APP_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = APP_ROOT.parent


def _resolve_kb_root() -> Path:
    """解析知识库目录：未配置时回落到 docs/knowledge_base"""
    raw = os.getenv("KB_ROOT", "").strip()
    if not raw:
        return PROJECT_ROOT / "docs" / "knowledge_base"
    candidate = Path(raw)
    if not candidate.is_absolute():
        # 相对路径优先按项目根目录解析，不存在时再按 app 目录解析
        project_relative = PROJECT_ROOT / candidate
        if project_relative.exists():
            candidate = project_relative
        else:
            candidate = APP_ROOT / candidate
    return candidate


KB_ROOT = _resolve_kb_root()
INDEX_DIR = PROJECT_ROOT / "docs" / "knowledge_base" / ".kb_index"

# 切块参数按文档类型分型（对应切分优化方案）：研报类段落长用 600，
# 结构化文本用 500；不再使用全局固定 500 字符滑动窗口
DOC_TYPE_PARAMS: dict[str, int] = {
    ".pdf": 600,
    ".docx": 600,
    ".md": 500,
    ".txt": 500,
    ".csv": 500,
    ".xlsx": 600,  # xlsx 走行分组特殊路径，此值仅作兜底
}
DEFAULT_CHUNK_SIZE = 500

# 递归切分的分隔符层级：从段落级到字符级逐层降级，
# 当前层无法在 size 内容纳时才下钻，保证块尽可能停留在更高语义边界上
SEPARATOR_LEVELS = ("\n\n", "\n", "。", "；", "，")

# 碎块治理阈值与宽容系数：短于此长度且无法与相邻块合并的片段直接丢弃
MIN_CHUNK_CHARS = 50
MERGE_TOLERANCE = 1.2

# 句级 overlap 预算：相邻块之间重复前块尾部完整句，替代旧的 80 字符硬重叠
OVERLAP_CHARS = 120

# 收块边界判定集：pack 收块时若尾部不是这些句读，则回吐尾部段落重试
SENTENCE_ENDS = "。！？!?；；：:"

# PDF 页面标题行的启发式模式（heading 元信息，错了只影响展示不影响召回）
_HEADING_PATTERN = re.compile(
    r"^\s*(第[一二三四五六七八九十百\d]+[章节篇部]|[一二三四五六七八九十]+、"
    r"|（[一二三四五六七八九十\d]+）|[一二三四五六七八九十]+\s|附录|摘要|前言|目录)"
)

# 支持解析的文档后缀；PDF 走 pypdf，Office 格式走对应库，纯文本直接读
SUPPORTED_SUFFIXES = {".pdf", ".docx", ".xlsx", ".md", ".txt", ".csv"}

# 单个知识库最多参与检索的片段数上限，防止一次性塞爆模型上下文
MAX_TOP_K = 20


# 混合检索开关：KB_HYBRID=0 时退回纯向量（故障回退用），默认启用
def hybrid_enabled() -> bool:
    return os.getenv("KB_HYBRID", "1").strip().lower() not in {"0", "false"}


# 每路召回的候选池大小：融合与合并都在池上进行，太小会漏掉 BM25 深位命中
CANDIDATE_POOL = 24

# RRF 融合常数：业界默认 60，越大则排名差距对融合分影响越平缓
RRF_K = 60

# 极小停用词表：BM25 对中文虚词敏感，不滤会把"的/是/了"捧成高分词
_STOPWORDS = {
    "的",
    "了",
    "和",
    "是",
    "在",
    "有",
    "与",
    "对",
    "及",
    "等",
    "中",
    "为",
    "上",
    "下",
    "不",
    "或",
    "也",
    "都",
    "被",
    "从",
    "到",
    "the",
    "a",
    "an",
    "of",
    "to",
    "in",
    "on",
    "and",
    "or",
    "is",
    "are",
    "for",
}


@dataclass
class Chunk:
    """一个可检索的文本片段"""

    text: str
    source: str  # 原始文件名
    category: str  # 一级目录名，例如「金融行业」
    page: int  # PDF 页码，非 PDF 记为 0
    heading: str = ""  # 所属章节标题启发式提取，仅 PDF；错了只影响展示


# ---------------------------------------------------------------------------
# 文档解析
# ---------------------------------------------------------------------------


def _read_pdf(path: Path) -> list[tuple[int, str]]:
    """按页读取 PDF，返回 [(页码, 文本)]；页码从 1 开始"""
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages: list[tuple[int, str]] = []
    for index, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        if text.strip():
            pages.append((index, text))
    return pages


@lru_cache(maxsize=8)
def _page_texts(path: Path, mtime: int, size: int):
    return [(number, "".join(text.split())) for number, text in _read_pdf(path)]


def cited_text(chunk: Chunk) -> str:
    """Locate evidence on physical PDF pages, independent of batch start metadata."""
    if not chunk.source.lower().endswith(".pdf"):
        return chunk.text
    unknown = "【PDF 页码未核实】" + chunk.text
    folder = KB_ROOT if chunk.category == "未分类" else KB_ROOT / chunk.category
    try:
        path = (folder / chunk.source).resolve()
        if not path.is_relative_to(KB_ROOT.resolve()):
            return unknown
        stat = path.stat()
        pages = _page_texts(path, stat.st_mtime_ns, stat.st_size)
    except Exception:
        return unknown
    positions = [i for i, c in enumerate(chunk.text) if not c.isspace()]
    text = "".join(chunk.text[i] for i in positions)
    positions.append(len(chunk.text))
    blocks = []
    cursor = 0
    width = 18
    for pos in range(0, len(text) - width + 1, width):
        if pos < cursor:
            continue
        anchor = text[pos : pos + width]
        matches = [(n, raw) for n, raw in pages if anchor in raw]
        if len(matches) != 1:
            continue
        number, raw = matches[0]
        offset = raw.index(anchor) - pos
        start, end = pos, pos + width
        while (
            start > cursor
            and start + offset > 0
            and text[start - 1] == raw[start + offset - 1]
        ):
            start -= 1
        while (
            end < len(text)
            and end + offset < len(raw)
            and text[end] == raw[end + offset]
        ):
            end += 1
        if start > cursor:
            blocks.append(
                "【未定位】" + chunk.text[positions[cursor] : positions[start]]
            )
        excerpt = chunk.text[positions[start] : positions[end]]
        blocks.append(f"【PDF 第{number}页】" + excerpt)
        cursor = end
    if not blocks:
        return unknown
    if cursor < len(text):
        blocks.append("【未定位】" + chunk.text[positions[cursor] :])
    return "\n".join(blocks)


def _read_docx(path: Path) -> list[tuple[int, str]]:
    """读取 Word 文档，段落按顺序拼接，页码信息记为 0"""
    import docx

    document = docx.Document(str(path))
    parts = [p.text for p in document.paragraphs if p.text.strip()]
    # 表格内容也要纳入，否则研报里的数据表会整体丢失
    for table in document.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return [(0, "\n".join(parts))]


def _read_xlsx(path: Path) -> list[tuple[int, str]]:
    """读取 Excel，每个工作表转成 CSV 风格文本"""
    import openpyxl

    workbook = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    parts: list[str] = []
    for sheet in workbook.worksheets:
        parts.append(f"# 工作表: {sheet.title}")
        for row in sheet.iter_rows(values_only=True):
            cells = [str(c) for c in row if c is not None]
            if cells:
                parts.append(" | ".join(cells))
    workbook.close()
    return [(0, "\n".join(parts))]


def _read_text(path: Path) -> list[tuple[int, str]]:
    """读取纯文本类文件，编码异常时用替换字符兜底，避免整份文档失败"""
    return [(0, path.read_text(encoding="utf-8", errors="replace"))]


def read_document(path: Path) -> list[tuple[int, str]]:
    """按后缀分派到对应解析器；不支持的类型返回空列表"""
    suffix = path.suffix.lower()
    readers = {
        ".pdf": _read_pdf,
        ".docx": _read_docx,
        ".xlsx": _read_xlsx,
        ".md": _read_text,
        ".txt": _read_text,
        ".csv": _read_text,
    }
    reader = readers.get(suffix)
    if reader is None:
        return []
    return reader(path)


# ---------------------------------------------------------------------------
# 切块
# ---------------------------------------------------------------------------


def normalize_text(text: str) -> str:
    """
    压缩多余空白，保留段落边界

    注意：连续换行是递归切分第一层（\\n\\n）的段落信号，只把 3+ 连续换行
    收敛成 1 个空行，不能像旧版那样全部压成单换行。
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t\u3000]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split_keep_delims(text: str, level: str) -> list[str]:
    """
    按当前层级分隔符切段，并把分隔符保留在前段尾部

    句读层级用 lookbehind 截分，标点自然归属前句。
    """
    if level in ("\n\n", "\n"):
        parts = text.split(level)
        parts = [p + level for p in parts[:-1]] + [parts[-1]] if parts else [text]
    elif level in ("。", "；", "，"):
        parts = [p for p in re.split(rf"(?<={re.escape(level)})", text) if p]
    else:
        parts = [text]
    return [p for p in parts if p]


def split_text_recursive(text: str, size: int, level: int = 0) -> list[str]:
    """
    结构感知递归切分（对应切分优化方案 B）

    从段落级分隔符逐层降级到句读再到逗号，当前层能把文本控制在 size 内
    就不下钻；全部层级都无法容纳的残余走字符硬切兜底（处理法规条文
    这类无句读长文本）。纯函数：相同输入必然得到相同输出。
    """
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]

    if level >= len(SEPARATOR_LEVELS):
        # 字符兜底：硬切并保留与旧版一致的窗口逻辑
        return [
            text[i : i + size].strip()
            for i in range(0, len(text), size)
            if text[i : i + size].strip()
        ]

    segments: list[str] = []
    for part in _split_keep_delims(text, SEPARATOR_LEVELS[level]):
        if len(part) <= size:
            segments.append(part)
        else:
            # 单段超长 → 下钻一层继续切
            segments.extend(split_text_recursive(part, size, level + 1))

    # 贪心打包：段落顺序拼接，放不下就收块。
    # 收块边界修正：若当前 buffer 尾不是句读（如表格/目录区的无标点行），
    # 把尾部段落退回流重试，让块尾尽量停在完整句上；退到只剩一段仍不
    # 是句读时接受（该段本身就是不可再分的语义单元）。
    chunks: list[str] = []
    buf: list[str] = []
    buf_len = 0
    i = 0
    while i < len(segments):
        seg = segments[i]
        if buf and buf_len + len(seg) > size:
            joined = "".join(buf).strip()
            # 碎块保护：buf 不足最小块长度时不收块，并入下一段（超宽容上限除外）
            if joined and (
                len(joined) < MIN_CHUNK_CHARS and buf_len < size * MERGE_TOLERANCE
            ):
                buf.append(seg)
                buf_len += len(seg)
                i += 1
                continue
            while len(buf) > 1 and buf[-1].rstrip()[-1:] not in SENTENCE_ENDS:
                buf.pop()
                i -= 1  # 回吐的段落退回待处理流
            chunks.append("".join(buf).strip())
            buf, buf_len = [], 0
            continue
        buf.append(seg)
        buf_len += len(seg)
        i += 1
    if buf:
        chunks.append("".join(buf).strip())

    # 碎块治理：尾块太短则并入前块（宽容 20%）；孤立碎块丢弃由调用方统计
    if len(chunks) >= 2 and len(chunks[-1]) < MIN_CHUNK_CHARS:
        if len(chunks[-2]) + len(chunks[-1]) <= size * MERGE_TOLERANCE:
            merged = chunks[-2] + chunks[-1]
            chunks = chunks[:-2] + [merged]
    return [c for c in chunks if c]


def _append_sentence_overlap(chunks: list[str], size: int) -> list[str]:
    """
    句级 overlap：每块开头补前块尾部 1-2 个完整句（预算 OVERLAP_CHARS）

    与旧的字符硬重叠不同，重叠区本身是完整句子，embedding 语义更稳定。
    """
    if len(chunks) <= 1:
        return chunks
    result = [chunks[0]]
    for prev, cur in zip(chunks, chunks[1:], strict=False):
        # 从前块尾部收集完整句，直到用完预算
        pieces: list[str] = []
        budget = OVERLAP_CHARS
        sentences = [s for s in re.split(r"(?<=[。！？!?])", prev) if s.strip()]
        for sentence in reversed(sentences):
            if len(sentence) > budget:
                break
            pieces.insert(0, sentence)
            budget -= len(sentence)
        overlap = "".join(pieces).strip()
        if (
            overlap
            and len(overlap) + len(cur) <= size * MERGE_TOLERANCE + OVERLAP_CHARS
        ):
            result.append(f"{overlap}{cur}")
        else:
            result.append(cur)
    return result


def split_text(text: str, size: int = DEFAULT_CHUNK_SIZE) -> list[str]:
    """
    把长文本切成语义完整的片段（递归切分 + 碎块治理 + 句级 overlap）

    纯函数入口：相同输入必然得到相同输出，便于索引复用与单元测试。
    """
    if size <= 0:
        raise ValueError("size 必须为正整数")

    normalized = normalize_text(text)
    if not normalized:
        return []
    if len(normalized) <= size:
        return [normalized]

    chunks = split_text_recursive(normalized, size)
    return _append_sentence_overlap(chunks, size)


def detect_heading(page_text: str, scan_lines: int = 20) -> str:
    """
    PDF 页内章节标题启发式提取：取前若干行中首个匹配章节编号模式的行

    提取失败返回空串；标题截断到 40 字，只用于检索结果展示。
    """
    for line in page_text.splitlines()[:scan_lines]:
        candidate = line.strip()
        if not candidate:
            continue
        if _HEADING_PATTERN.match(candidate):
            return candidate[:40]
    return ""


def reflow_pdf_lines(text: str) -> str:
    """
    PDF 版面换行重排：行尾非句读时与下一行拼接，恢复语义边界

    pypdf 提取的文本按版面宽度硬换行（每行约 30 字），换行处大概率是
    半句话；先按"行尾是否句读"把版面行合并成语义句，再交给递归切分，
    句读层才能成为有效边界。这是中文 PDF RAG 的通行预处理。
    """
    if not text.strip():
        return text
    merged: list[str] = []
    buffer = ""
    for line in text.split("\n"):
        stripped = line.rstrip()
        if not stripped:
            continue
        buffer += stripped
        if buffer.rstrip()[-1:] in "。！？；：!?:；":
            merged.append(buffer)
            buffer = ""
        # 非句读结尾 → 继续拼接下一行（中文版面换行处不加空格）
    if buffer.strip():
        merged.append(buffer)
    return "\n".join(merged)


def split_xlsx_rows(sheet_text: str, rows_per_chunk: int = 50) -> list[str]:
    """
    Excel 文本按行分组切块：整表结构化，句切分会破坏行完整性

    sheet_text 首行是 "# 工作表: xxx"，每组行数由 rows_per_chunk 控制，
    组头部补回工作表名，保证每块都能独立指明出处。
    """
    lines = [ln for ln in sheet_text.splitlines() if ln.strip()]
    if not lines:
        return []
    header = lines[0] if lines[0].startswith("# 工作表") else ""
    body = lines[1:] if header else lines
    chunks: list[str] = []
    for start in range(0, len(body), rows_per_chunk):
        group = body[start : start + rows_per_chunk]
        text = "\n".join(([header] if header else []) + group)
        chunks.append(text)
    return chunks


def build_chunks() -> list[Chunk]:
    """
    遍历知识库目录，把所有文档解析并切块

    按文档类型分派切分策略（对应切分优化方案）：
    - xlsx    → 行分组（50 行/块），保持行完整性
    - pdf     → 递归切分 + 页内标题启发式
    - 其余    → 递归切分
    低于 MIN_CHUNK_CHARS 且无法合并的碎块直接丢弃并计数（日志可见）。
    """
    chunks: list[Chunk] = []
    dropped = 0
    if not KB_ROOT.exists():
        return chunks

    for path in sorted(KB_ROOT.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        # 跳过索引目录本身与隐藏文件
        if INDEX_DIR in path.parents or path.name.startswith("."):
            continue

        suffix = path.suffix.lower()
        chunk_size = DOC_TYPE_PARAMS.get(suffix, DEFAULT_CHUNK_SIZE)
        if path.parent == KB_ROOT:
            category = "未分类"
        else:
            category = path.relative_to(KB_ROOT).parts[0]
        try:
            pages = read_document(path)
        except Exception as exc:  # 单份文档损坏不应阻断整库构建
            print(f"[LocalKB] 解析失败，已跳过 {path.name}: {exc}")
            continue

        if suffix == ".xlsx":
            # xlsx 逐 sheet 已是行结构，页循环内直接分组
            for _page_no, page_text in pages:
                for piece in split_xlsx_rows(page_text):
                    chunks.append(
                        Chunk(
                            text=piece.strip(),
                            source=path.name,
                            category=category,
                            page=0,
                        )
                    )
            continue

        # 非 xlsx：累积原始页文本后统一 reflow 再切分。
        # 页间直接拼接（不加分隔符）是关键：PDF 分页截断的半句跨页缝合后
        # 才能被 reflow 识别成完整句。页码记录起始页（跨页块的取舍）。
        raw_buffer = ""
        pending_page: int | None = None
        pending_heading = ""

        def _emit(
            buffer_text: str,
            page_no: int,
            heading: str,
            *,
            path=path,
            category=category,
            chunk_size=chunk_size,
        ) -> str:
            """
            切分并发出 buffer 内容，返回回吐的残余

            若最后一块不以句读结尾，说明 emit 的固定切断点落在半句上，
            把这块文本回吐（作为返回值）到下一批继续切，避免批量边界
            制造人工的语义截断。
            """
            nonlocal dropped
            pieces = split_text(buffer_text, size=chunk_size)
            remainder = ""
            if len(pieces) > 1 and pieces[-1].rstrip()[-1:] not in "。！？!?；；：:":
                remainder = pieces.pop()
            for piece in pieces:
                piece = piece.strip()
                if not piece:
                    continue
                # 短块治理：<100 字且与上一块同源则并入（上限 1.2 倍），
                # <50 字且无法合并的丢弃计数
                if chunks and len(piece) < 100:
                    last = chunks[-1]
                    if (
                        last.source == path.name
                        and len(last.text) + len(piece) <= chunk_size * MERGE_TOLERANCE
                    ):
                        last.text += piece
                        continue
                    if len(piece) < MIN_CHUNK_CHARS:
                        dropped += 1
                        continue
                chunks.append(
                    Chunk(
                        text=piece,
                        source=path.name,
                        category=category,
                        page=page_no,
                        heading=heading,
                    )
                )
            return remainder

        for page_no, page_text in pages:
            if pending_page is None:
                pending_page = page_no
            if suffix == ".pdf" and not pending_heading:
                pending_heading = detect_heading(page_text)
            # 页间直接拼接，版面换行留给统一 reflow 处理
            raw_buffer += page_text
            if len(raw_buffer) >= 2 * chunk_size:
                reflowed = (
                    reflow_pdf_lines(raw_buffer) if suffix == ".pdf" else raw_buffer
                )
                raw_buffer = _emit(reflowed, pending_page, pending_heading)
                if not raw_buffer:
                    pending_page, pending_heading = None, ""
                # 回吐的残余继续参与下一批（pending_page/heading 保留）

        # 文档尾部残余
        if raw_buffer.strip():
            reflowed = reflow_pdf_lines(raw_buffer) if suffix == ".pdf" else raw_buffer
            _emit(reflowed, pending_page or 0, pending_heading)
    if dropped:
        print(f"[LocalKB] 已丢弃 {dropped} 个无法合并的碎块（< {MIN_CHUNK_CHARS} 字）")
    # 收尾治理：文档末尾残留的孤立碎块并入前块，避免整库以碎块收尾
    if len(chunks) >= 2 and len(chunks[-1].text) < MIN_CHUNK_CHARS:
        prev = chunks[-1 - 1]
        last_chunk = chunks[-1]
        suffix = prev.source.rsplit(".", 1)[-1].lower()
        size_limit = DOC_TYPE_PARAMS.get(f".{suffix}", DEFAULT_CHUNK_SIZE)
        if (
            prev.source == last_chunk.source
            and len(prev.text) + len(last_chunk.text) <= size_limit * MERGE_TOLERANCE
        ):
            prev.text += last_chunk.text
            chunks.pop()
    return chunks


# ---------------------------------------------------------------------------
# 向量化（OpenAI 兼容 Embedding 接口）
# ---------------------------------------------------------------------------


class EmbeddingClient:
    """最小化的 OpenAI 兼容 Embedding 客户端"""

    def __init__(
        self,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
    ) -> None:
        self.base_url = (base_url or os.getenv("EMBEDDING_BASE_URL") or "").rstrip("/")
        self.api_key = api_key or os.getenv("EMBEDDING_API_KEY") or ""
        self.model = model or os.getenv("EMBEDDING_MODEL") or ""
        self.batch_size = int(os.getenv("EMBEDDING_BATCH_SIZE", "16"))

    def validate(self) -> None:
        """配置缺失时尽早失败，避免构建到一半才发现没有 Key"""
        missing = [
            name
            for name, value in (
                ("EMBEDDING_BASE_URL", self.base_url),
                ("EMBEDDING_API_KEY", self.api_key),
                ("EMBEDDING_MODEL", self.model),
            )
            if not value
        ]
        if missing:
            joined = ", ".join(missing)
            raise ValueError(f"缺失 Embedding 配置：{joined}，请在 .env 中补齐")

    def embed(self, texts: Iterable[str]) -> np.ndarray:
        """批量嵌入，返回 float32 矩阵，形状为 [文本数, 维度]"""

        self.validate()
        items = list(texts)
        if not items:
            return np.zeros((0, 0), dtype="float32")

        vectors: list[list[float]] = []
        url = f"{self.base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        for start in range(0, len(items), self.batch_size):
            batch = items[start : start + self.batch_size]
            response = requests.post(
                url,
                headers=headers,
                json={"model": self.model, "input": batch},
                timeout=120,
            )
            response.raise_for_status()
            payload = response.json()
            # 接口按 index 返回，正常与输入顺序一致；显式排序可防止服务端乱序
            rows = sorted(payload["data"], key=lambda x: x.get("index", 0))
            if [r.get("index", i) for i, r in enumerate(rows)] != list(
                range(len(batch))
            ):
                raise ValueError("Embedding 返回条目缺失或重复")
            vectors.extend([row["embedding"] for row in rows])

        matrix = np.asarray(vectors, dtype="float32")
        return l2_normalize(matrix)


def l2_normalize(matrix: np.ndarray) -> np.ndarray:
    """按行做 L2 归一化，归一化后点积即余弦相似度"""
    if matrix.size == 0:
        return matrix
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return matrix / norms


# ---------------------------------------------------------------------------
# 索引持久化
# ---------------------------------------------------------------------------


def _fingerprint(*, legacy_windows: bool = False) -> str:
    """对知识库目录做指纹，文档增删改后指纹变化即触发重建"""
    digest = hashlib.sha256()
    if not KB_ROOT.exists():
        return digest.hexdigest()

    def order(path):
        value = path.relative_to(KB_ROOT).parts
        return tuple(part.lower() for part in value) if legacy_windows else value

    for path in sorted(KB_ROOT.rglob("*"), key=order):
        if not path.is_file() or path.suffix.lower() not in SUPPORTED_SUFFIXES:
            continue
        if INDEX_DIR in path.parents or path.name.startswith("."):
            continue
        stat = path.stat()
        name = path.relative_to(KB_ROOT).as_posix()
        if legacy_windows:
            name = name.replace("/", chr(92))
        digest.update(f"{name}|{stat.st_size}|{int(stat.st_mtime)}".encode())
    return digest.hexdigest()


def _meta_path() -> Path:
    return INDEX_DIR / "meta.json"


def _vectors_path() -> Path:
    return INDEX_DIR / "vectors.npy"


def index_exists() -> bool:
    """索引是否已构建且与当前文档一致"""
    if not (_meta_path().exists() and _vectors_path().exists()):
        return False
    try:
        meta = json.loads(_meta_path().read_text(encoding="utf-8"))
    except Exception:
        return False
    fingerprint_ok = meta.get("fingerprint") == _fingerprint()
    if not fingerprint_ok:
        fingerprint_ok = meta.get("fingerprint") == _fingerprint(legacy_windows=True)
    model_ok = meta.get("model") == os.getenv("EMBEDDING_MODEL")
    return fingerprint_ok and model_ok


_fallback: tuple[str, float, list[Chunk]] | None = None


def keyword_snapshot() -> list[Chunk] | None:
    """Briefly reuse parsed documents after a failed embedding request."""
    cached = _fallback
    if cached and hybrid_enabled() and time.monotonic() < cached[1]:
        if cached[0] == _fingerprint():
            return cached[2]
    return None


def load_index() -> tuple[np.ndarray | None, list[Chunk]]:
    """读取已落盘索引；不存在或已过期时抛错，由调用方决定是否重建"""
    if not index_exists():
        if snapshot := keyword_snapshot():
            return None, snapshot
        raise FileNotFoundError("知识库索引不存在或已过期，请先执行 rebuild_index()")
    meta = json.loads(_meta_path().read_text(encoding="utf-8"))
    vectors = np.load(_vectors_path())
    chunks = [
        Chunk(
            text=c["text"],
            source=c["source"],
            category=c["category"],
            page=c["page"],
            heading=c.get("heading", ""),
        )
        for c in meta["chunks"]
    ]
    return vectors, chunks


# ---------------------------------------------------------------------------
# 重建锁与状态机（/api/kb/rebuild 管理端点与 _ensure_index 自动重建共用）
# ---------------------------------------------------------------------------

# 全局互斥锁：手动重建与 _ensure_index 自动重建双跑会重复消耗 embedding 配额，
# 还可能交叉写坏索引文件，必须串行化
_rebuild_lock = threading.Lock()

# 重建状态机：idle → building → (success | failed)
# docs/chunks 保留最近一次成功（或进行中）构建的统计，供前端展示
_rebuild_state: dict = {
    "status": "idle",
    "progress": 0,  # 0-100，embedding 阶段按批推进
    "stage": "",  # parsing | embedding | saving | ""（非 building 时为空）
    "docs": 0,
    "chunks": 0,
    "last_error": "",
    "started_at": 0.0,  # epoch 秒；0 表示本次进程启动后尚未重建过
    "finished_at": 0.0,
}


def rebuild_running() -> bool:
    """是否有重建正在执行（供管理端点做 409 快速判断）"""
    return _rebuild_lock.locked()


def rebuild_status() -> dict:
    """查询当前重建状态机的快照（浅拷贝，防止调用方误改内部状态）"""
    return dict(_rebuild_state)


class RebuildInProgressError(RuntimeError):
    """已有重建在执行时再次触发重建的可预期错误，管理端点据此返回 409"""


def rebuild_index(
    progress: Optional[callable] = None, nonblocking: bool = False
) -> Optional[dict]:
    """
    重建索引并落盘（带全局互斥锁与状态机）

    :param progress: 可选回调，签名 (当前批, 总批数)，embedding 阶段按批调用
    :param nonblocking: True 时若已有重建在执行则立即抛 RebuildInProgressError，
        不排队等待——管理端点用它防止手动重建与自动重建并发双跑；
        False（默认）时排队等锁，锁内发现重建已被他人完成则直接复用现成索引
    :return: 统计信息（文档数、片段数、维度、耗时）；他人已完成重建时 skipped=True
    """
    acquired = _rebuild_lock.acquire(blocking=not nonblocking)
    if not acquired:
        raise RebuildInProgressError("知识库索引正在重建中，请稍后再试")
    try:
        if index_exists():
            # 排队等锁期间重建已被他人完成：读取现成索引统计，避免重复嵌入
            meta = json.loads(_meta_path().read_text(encoding="utf-8"))
            chunk_items = meta.get("chunks", [])
            docs = len({c.get("source") for c in chunk_items})
            _rebuild_state.update(
                status="success",
                progress=100,
                stage="",
                docs=docs,
                chunks=len(chunk_items),
                last_error="",
                finished_at=time.time(),
            )
            return {
                "documents": docs,
                "chunks": len(chunk_items),
                "dim": meta.get("dim", 0),
                "elapsed": 0.0,
                "skipped": True,
            }
        return _do_rebuild(progress)
    finally:
        _rebuild_lock.release()


def _do_rebuild(progress: Optional[callable] = None) -> dict:
    """
    执行实际重建（调用方必须已持有 _rebuild_lock）

    状态机随阶段推进：parsing → embedding → saving → success/failed；
    指纹在解析前采集：重建期间新上传的文档不参与本次构建，但会让落盘
    指纹过期，下次检索时 _ensure_index 自动再触发（自愈）。
    """
    global _fallback
    started = time.time()
    _rebuild_state.update(
        status="building",
        progress=0,
        stage="parsing",
        docs=0,
        chunks=0,
        last_error="",
        started_at=started,
        finished_at=0.0,
    )
    try:
        fingerprint = _fingerprint()
        model = os.getenv("EMBEDDING_MODEL")
        chunks = build_chunks()
        if not chunks:
            raise ValueError(f"知识库目录为空或无可解析文档：{KB_ROOT}")
        _rebuild_state["chunks"] = len(chunks)

        _rebuild_state["stage"] = "embedding"
        client = EmbeddingClient()
        client.validate()

        texts = [c.text for c in chunks]
        batch = max(client.batch_size, 1)
        vectors_list: list[np.ndarray] = []
        total_steps = (len(texts) + batch - 1) // batch
        for step, start in enumerate(range(0, len(texts), batch), start=1):
            try:
                vectors_list.append(client.embed(texts[start : start + batch]))
            except requests.RequestException:
                if hybrid_enabled():
                    _fallback = (fingerprint, time.monotonic() + 300, chunks)
                raise
            if progress:
                progress(step, total_steps)
            if total_steps:
                _rebuild_state["progress"] = int(step / total_steps * 100)

        if vectors_list:
            vectors = np.vstack(vectors_list)
        else:
            vectors = np.zeros((0, 0), dtype="float32")

        _rebuild_state["stage"] = "saving"
        INDEX_DIR.mkdir(parents=True, exist_ok=True)

        # 原子写：先落 .tmp 再 os.replace，重建中断不会留下半成品索引。
        # meta.json 是索引有效性的判定文件（index_exists 双文件校验），
        # 放在最后替换——中途崩溃时旧 meta 仍在，指纹过期由自动重建兜底。
        vectors_tmp = INDEX_DIR / "vectors.npy.tmp"
        meta_tmp = INDEX_DIR / "meta.json.tmp"
        meta = {
            "fingerprint": fingerprint,
            "model": model,
            "dim": int(vectors.shape[1]) if vectors.size else 0,
            "chunks": [
                {
                    "text": c.text,
                    "source": c.source,
                    "category": c.category,
                    "page": c.page,
                    "heading": c.heading,
                }
                for c in chunks
            ],
        }
        meta_text = json.dumps(meta, ensure_ascii=False, indent=2)
        with vectors_tmp.open("wb") as fh:
            np.save(fh, vectors)
        meta_tmp.write_text(meta_text, encoding="utf-8")

        os.replace(vectors_tmp, _vectors_path())
        os.replace(meta_tmp, _meta_path())
        _fallback = None

        sources = {c.source for c in chunks}
        elapsed = round(time.time() - started, 2)
        _rebuild_state.update(
            status="success",
            progress=100,
            stage="",
            docs=len(sources),
            finished_at=time.time(),
        )
        return {
            "documents": len(sources),
            "chunks": len(chunks),
            "dim": meta["dim"],
            "elapsed": elapsed,
        }
    except Exception as exc:
        # 清理残片，失败原因透传给管理端点的轮询接口
        for leftover in (INDEX_DIR / "vectors.npy.tmp", INDEX_DIR / "meta.json.tmp"):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass
        _rebuild_state.update(
            status="failed",
            stage="",
            last_error=(
                f"embedding: {type(exc).__name__}"
                if isinstance(exc, requests.RequestException)
                else str(exc)[:500]
            ),
            finished_at=time.time(),
        )
        raise


# ---------------------------------------------------------------------------
# 混合检索：分词 / BM25 / RRF 融合 / 相邻块合并 / 来源多样性
# ---------------------------------------------------------------------------


def tokenize(text: str) -> list[str]:
    """
    中文分词，供 BM25 使用

    jieba 存在时用精确模式；不可用时退化为「字母数字词 + 中文二元组」，
    保证可选依赖缺失时检索链路仍然可用（只是关键词精度略降）。
    纯函数：相同输入得到相同输出。
    """
    text = text.lower().strip()
    if not text:
        return []
    try:
        import jieba

        tokens = jieba.lcut(text)
    except ImportError:
        tokens = []
        buffer = []
        for ch in text:
            if "\u4e00" <= ch <= "\u9fff":
                buffer.append(ch)
            else:
                if buffer:
                    tokens.extend(
                        buffer[i] + buffer[i + 1] for i in range(len(buffer) - 1)
                    )
                    buffer = []
                if ch.isalnum():
                    tokens.append(ch)
        if buffer:
            tokens.extend(buffer[i] + buffer[i + 1] for i in range(len(buffer) - 1))
    return [t for t in tokens if t.strip() and t not in _STOPWORDS]


def build_bm25(token_lists: list[list[str]]) -> object:
    """由分词结果构建 BM25 索引；rank_bm25 缺失时返回 None（退回纯向量）"""
    try:
        from rank_bm25 import BM25Okapi
    except ImportError:
        return None
    if not token_lists:
        return None
    # 空语料（全部片段无有效词）会让 BM25Okapi 除零，包一层兜底
    if all(not tokens for tokens in token_lists):
        return None
    return BM25Okapi(token_lists)


@lru_cache(maxsize=1)
def _cached_bm25(texts: tuple[str, ...]) -> object | None:
    """Only reuse identical, ordered corpora. No executable disk cache."""
    return build_bm25([tokenize(text) for text in texts])


def _load_or_build_bm25(chunks: list[Chunk]) -> object | None:
    return _cached_bm25(tuple(c.text for c in chunks))


def _ranked_indices(
    scores: np.ndarray, chunks: list[Chunk], category: Optional[str], limit: int
) -> list[int]:
    """按分数降序返回片段下标；category 过滤与零分剔除在此完成"""
    order = np.argsort(-scores)
    indices: list[int] = []
    for idx in order:
        if category and chunks[idx].category != category:
            continue
        if scores[idx] <= 0:
            break  # 降序排列，后面只会更低
        indices.append(int(idx))
        if len(indices) >= limit:
            break
    return indices


def rrf_fuse(rankings: list[list[int]], k: int = RRF_K) -> list[tuple[float, int]]:
    """
    Reciprocal Rank Fusion：多路排名融合，不需要跨通道分数归一化

    :param rankings: 每路召回的片段下标（按分数降序）
    :param k: 平滑常数
    :return: [(融合分, 片段下标)]，按融合分降序
    """
    fused: dict[int, float] = {}
    for ranking in rankings:
        for rank, idx in enumerate(ranking, start=1):
            fused[idx] = fused.get(idx, 0.0) + 1.0 / (k + rank)
    return sorted(((score, idx) for idx, score in fused.items()), key=lambda x: -x[0])


def merge_neighbors(
    candidates: list[tuple[float, Chunk, int]], chunks: list[Chunk]
) -> list[tuple[float, Chunk, int]]:
    """
    相邻块合并：同一文档里下标连续的片段拼回完整上下文

    build_chunks 按文档逐页逐块顺序追加，因此同 source 且原始下标连续
    即为物理相邻。合并后分数取块内最高，page 取首块。
    这样同一页拆出的多块不会互相挤占 top_k 名额，且返回片段自带上下文。
    """
    if not candidates:
        return candidates
    merged: list[tuple[float, Chunk, int]] = []
    group: list[tuple[float, Chunk, int]] = [candidates[0]]
    for prev, cur in zip(candidates, candidates[1:], strict=False):
        prev_chunk = prev[1]
        cur_chunk = cur[1]
        adjacent = (
            cur_chunk.source == prev_chunk.source
            and cur[2] == prev[2] + 1
            and cur_chunk.page == prev_chunk.page
        )
        if adjacent:
            group.append(cur)
        else:
            merged.append(_collapse_group(group))
            group = [cur]
    merged.append(_collapse_group(group))
    return merged


def _collapse_group(group: list[tuple[float, Chunk, int]]) -> tuple[float, Chunk, int]:
    """把一组相邻片段折叠成单个片段：文本顺序拼接，分数取最高"""
    best_score = max(score for score, _, _ in group)
    texts = []
    seen = set()
    for _, chunk, _ in group:
        if chunk.text not in seen:
            seen.add(chunk.text)
            texts.append(chunk.text)
    first = group[0][1]
    merged_chunk = Chunk(
        text="\n".join(texts),
        source=first.source,
        category=first.category,
        page=first.page,
    )
    return (best_score, merged_chunk, group[0][2])


def diversify(
    candidates: list[tuple[float, Chunk, int]], top_k: int
) -> list[tuple[float, Chunk, int]]:
    """
    来源多样性约束：候选来自多份文档时，单文档最多占 ceil(top_k / 2) 条

    调研场景需要多源交叉验证（GPT-Researcher 的多源综合原则）；
    只有单份文档时约束自动失效，避免小库被限流饿死。
    """
    if not candidates:
        return candidates
    sources = {chunk.source for _, chunk, _ in candidates}
    if len(sources) <= 1:
        return candidates
    per_source_limit = max(2, -(-top_k // 2))
    counter: dict[str, int] = {}
    result: list[tuple[float, Chunk, int]] = []
    for score, chunk, idx in candidates:
        used = counter.get(chunk.source, 0)
        if used >= per_source_limit:
            continue
        counter[chunk.source] = used + 1
        result.append((score, chunk, idx))
    return result


def search(
    question: str, top_k: int = 5, category: Optional[str] = None
) -> list[tuple[float, Chunk]]:
    """
    按问题检索最相关的片段（向量 + BM25 关键词混合，RRF 融合）

    :param question: 用户问题
    :param top_k: 返回片段数，超过 MAX_TOP_K 会被截断
    :param category: 可选，限定在某一个知识库分类内检索
    :return: [(相关度, 片段)]，按相关度降序
    """
    top_k = max(1, min(int(top_k), MAX_TOP_K))
    vectors, chunks = load_index()
    if not chunks:
        return []

    # 向量通道：整矩阵一次点积，语义相似度
    question = question.strip()
    if not question or (category and not any(c.category == category for c in chunks)):
        return []
    vec_scores = None
    if vectors is not None:
        try:
            query_vec = EmbeddingClient().embed([question])[0]
            vec_scores = vectors @ query_vec
            if not np.isfinite(vec_scores).all():
                raise ValueError("无效向量")
        except (requests.RequestException, ValueError, KeyError, IndexError) as exc:
            if not hybrid_enabled():
                raise
            logging.getLogger(__name__).warning(
                "Embedding fallback: %s", type(exc).__name__
            )
            vec_scores = None

    rankings: list[list[int]] = []
    if hybrid_enabled():
        # 关键词通道：BM25 精确命中专名 / 型号 / 数字，补向量的语义盲区
        bm25 = _load_or_build_bm25(chunks)
        if bm25 is not None:
            query_tokens = tokenize(question)
            if query_tokens:
                bm_scores = np.asarray(bm25.get_scores(query_tokens), dtype="float32")
                hits = _ranked_indices(bm_scores, chunks, category, CANDIDATE_POOL)
                hits = [i for i in hits if bm_scores[i] > 0]
                if hits:
                    rankings.append(hits)
    if vec_scores is not None:
        rankings.append(_ranked_indices(vec_scores, chunks, category, CANDIDATE_POOL))
    elif rankings:
        vec_scores = bm_scores
    else:
        return []

    if len(rankings) == 2:
        fused = rrf_fuse(rankings)
    else:
        # 纯向量路径（KB_HYBRID=0 或 rank_bm25 缺失）：保留原始相似度语义
        fused = [(float(vec_scores[i]), i) for i in rankings[0]]

    # 融合排序 -> 相邻块合并 -> 多样性约束 -> 截断
    pool_size = top_k * 3
    candidates = [(float(score), chunks[idx], idx) for score, idx in fused[:pool_size]]
    candidates = merge_neighbors(candidates, chunks)
    candidates = diversify(candidates, top_k)
    return [(score, chunk) for score, chunk, _ in candidates[:top_k]]


def list_categories() -> dict[str, int]:
    """列出可用知识库分类及各自片段数，供子智能体先了解有哪些资料"""
    _, chunks = load_index()
    counter: dict[str, int] = {}
    for chunk in chunks:
        counter[chunk.category] = counter.get(chunk.category, 0) + 1
    return counter
