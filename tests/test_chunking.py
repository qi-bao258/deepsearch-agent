"""
切分改造测试（对应 rag-memory-optimization-plan 方案 B）

验证四个目标：
1. 语义完整性：块以句读结尾的占比大幅提升
2. 碎块治理：短尾块合并、孤立碎块丢弃
3. 句级 overlap：重叠区是完整句而非半截字符
4. 文档类型适配：xlsx 行分组保持行完整、PDF 标题启发式、无句读文本字符兜底
"""

import statistics

from app.knowledge.local_kb import (
    MIN_CHUNK_CHARS,
    OVERLAP_CHARS,
    detect_heading,
    split_text,
    split_text_recursive,
    split_xlsx_rows,
)


def _make_report_text(paragraphs: int = 40) -> str:
    """合成一份典型研报文本：多个段落，每段若干完整句"""
    sentence = (
        "贝莱德智库认为2026年全球经济增长将呈现结构性放缓态势，"
        "人工智能投资仍是核心主题。"
    )
    paragraph = sentence * 4  # 每段约 192 字
    return "\n\n".join([paragraph] * paragraphs)


class TestSemanticCompleteness:
    def test_most_chunks_end_with_sentence_delimiter(self):
        """核心指标：句读结尾占比应从旧版的 13.7% 提升到 85% 以上"""
        chunks = split_text(_make_report_text(40), size=600)
        assert len(chunks) >= 3
        ends_ok = sum(1 for c in chunks if c.rstrip()[-1:] in "。！？!?；;")
        assert ends_ok / len(chunks) >= 0.85

    def test_no_fragment_below_min_chars(self):
        """切分产物中不应有低于碎块阈值的孤立块"""
        chunks = split_text(_make_report_text(15), size=600)
        assert all(len(c) >= MIN_CHUNK_CHARS for c in chunks)

    def test_all_content_preserved(self):
        """切分不丢内容：所有块拼接后（去 overlap）仍覆盖原文全部句子"""
        text = _make_report_text(10)
        chunks = split_text(text, size=600)
        joined = "".join(chunks)
        # 每个原始句子都应能在切分产物中找到（overlap 会造成重复，不会缺失）
        assert joined.count("贝莱德智库认为") >= text.count("贝莱德智库认为")


class TestRecursiveFallback:
    def test_long_text_without_punctuation_still_splits(self):
        """法规条文式无句读长文本走字符兜底，不丢内容不死循环"""
        text = "甲乙丙丁" * 400  # 1600 字无任何标点
        chunks = split_text_recursive(text, size=500)
        assert len(chunks) >= 3
        assert sum(len(c) for c in chunks) >= len(text) - 10

    def test_input_shorter_than_size_untouched(self):
        assert split_text("短文本", size=600) == ["短文本"]
        assert split_text("   ", size=600) == []

    def test_deterministic(self):
        text = _make_report_text(8)
        assert split_text(text, size=600) == split_text(text, size=600)


class TestSentenceOverlap:
    def test_overlap_is_whole_sentences(self):
        """相邻块的重叠区必须是完整句，而不是旧版的半截字符"""
        chunks = split_text(_make_report_text(12), size=600)
        for prev, cur in zip(chunks, chunks[1:], strict=False):
            # 若存在重叠，重叠区应是 prev 的尾部完整句
            overlap = ""
            for i in range(len(prev), 0, -1):
                if cur.startswith(prev[-i:]):
                    overlap = prev[-i:]
                    break
            if overlap:
                assert overlap.strip()[-1:] in "。！？!?；;", "重叠区以句读结尾"

    def test_overlap_budget_respected(self):
        chunks = split_text(_make_report_text(12), size=600)
        # 块长度不超过 size + overlap 预算的宽容上限
        for c in chunks:
            assert len(c) <= 600 * 1.2 + OVERLAP_CHARS


class TestXlsxRows:
    def test_rows_grouped_with_header(self):
        sheet = "# 工作表: 销量\n" + "\n".join(
            f"药品{i} | 100 | 2026-{i % 12 + 1:02d}" for i in range(120)
        )
        chunks = split_xlsx_rows(sheet, rows_per_chunk=50)
        assert len(chunks) == 3  # 120 行 → 50/50/20
        assert all("# 工作表: 销量" in c for c in chunks), "每组行都带工作表名"
        assert "药品119" in chunks[-1]  # 最后一组包含末行

    def test_row_never_split_mid_line(self):
        """行完整性：任何一块都不应出现半行内容"""
        sheet = "# 工作表: t\n" + "\n".join(f"row{i} | value{i}" for i in range(80))
        chunks = split_xlsx_rows(sheet, rows_per_chunk=50)
        for c in chunks:
            body_lines = [ln for ln in c.splitlines() if not ln.startswith("#")]
            assert all(ln.startswith("row") for ln in body_lines)


class TestPdfHeading:
    def test_detects_standard_heading(self):
        page = "执行摘要\n\n一、全球经济展望\n\n正文内容"
        assert detect_heading(page) == "一、全球经济展望"

    def test_detects_chapter_pattern(self):
        page = "第二章 市场分析\n正文"
        assert detect_heading(page) == "第二章 市场分析"

    def test_no_heading_returns_empty(self):
        assert detect_heading("普通正文没有标题\n第二行也是正文") == ""

    def test_heading_truncated(self):
        heading = "一、" + "超长标题" * 30
        assert len(detect_heading(heading)) <= 40


class TestChunkStats:
    def test_typical_report_statistics(self):
        """模拟方案评估指标：对 3 份合成文档统计句读占比与粒度分布"""
        all_chunks: list[str] = []
        for paragraphs in (20, 35, 50):
            all_chunks.extend(split_text(_make_report_text(paragraphs), size=600))
        ends = sum(1 for c in all_chunks if c.rstrip()[-1:] in "。！？!?；;")
        assert ends / len(all_chunks) >= 0.85
        lens = [len(c) for c in all_chunks]
        assert statistics.median(lens) >= 300, "中位数不应退化为碎块主导"
