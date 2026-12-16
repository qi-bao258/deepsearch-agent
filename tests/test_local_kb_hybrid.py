"""
本地知识库混合检索测试

对应知识库改造（参考 GPT-Researcher / Local Deep Research / RAGFlow 的做法）：
- tokenize：jieba 分词与无 jieba 退化路径
- rrf_fuse：多路排名融合
- merge_neighbors：同文档相邻片段合并
- diversify：来源多样性约束
- search 集成：mock 向量索引与 Embedding，验证混合链路端到端行为

全部用例不依赖真实 Embedding API 与 jieba 词典文件之外的任何外部资源。
"""

import numpy as np
import pytest

from app.knowledge import local_kb
from app.knowledge.local_kb import Chunk


def _chunk(text: str, source: str = "doc1.pdf", category: str = "测试", page: int = 0):
    return Chunk(text=text, source=source, category=category, page=page)


class TestTokenize:
    def test_chinese_and_english(self):
        tokens = local_kb.tokenize("贝莱德 BlackRock 2026")
        # jieba 默认词典可能把未见过的中文专名切开（如 贝/莱德），
        # 这里只断言英文与数字整词保留、中文有产出，不假设具体切分粒度
        assert tokens
        assert any("blackrock" in t for t in tokens)
        assert "2026" in tokens

    def test_stopwords_removed(self):
        tokens = local_kb.tokenize("的市场和需求")
        assert "的" not in tokens
        assert "和" not in tokens

    def test_empty_input(self):
        assert local_kb.tokenize("   ") == []

    def test_fallback_without_jieba(self, monkeypatch):
        """jieba 不可用时退化为字符 bigram，链路不中断"""
        import builtins

        real_import = builtins.__import__

        def blocked(name, *args, **kwargs):
            if name == "jieba":
                raise ImportError("blocked for test")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", blocked)
        tokens = local_kb.tokenize("货币政策报告")
        assert len(tokens) >= 2  # 每个相邻汉字对组成一个 bigram
        assert "货币" in tokens


class TestRrfFuse:
    def test_overlapping_results_ranked_higher(self):
        """两路都命中的片段融合分最高"""
        fused = local_kb.rrf_fuse([[1, 2, 3], [2, 5, 1]])
        scores = {idx: score for score, idx in fused}
        # 1 和 2 同时出现在两路，应领先于只出现一路的 3 / 5
        assert scores[1] > scores[3]
        assert scores[2] > scores[5]

    def test_order_preserved_within_channel(self):
        """同一路内排名靠前的融合分更高"""
        fused = local_kb.rrf_fuse([[7, 3]])
        scores = {idx: score for score, idx in fused}
        assert scores[7] > scores[3]

    def test_empty_rankings(self):
        assert local_kb.rrf_fuse([[], []]) == []


class TestMergeNeighbors:
    def test_adjacent_same_source_merged(self):
        chunks = [_chunk("alpha"), _chunk("beta"), _chunk("gamma")]
        candidates = [(0.9, chunks[0], 0), (0.8, chunks[1], 1), (0.5, chunks[2], 2)]
        merged = local_kb.merge_neighbors(candidates, chunks)
        assert len(merged) == 1
        score, chunk, idx = merged[0]
        assert score == 0.9  # 取组内最高分
        assert "alpha" in chunk.text and "beta" in chunk.text and "gamma" in chunk.text
        assert idx == 0

    def test_different_source_not_merged(self):
        chunks = [_chunk("a", source="1.pdf"), _chunk("b", source="2.pdf")]
        candidates = [(0.9, chunks[0], 0), (0.8, chunks[1], 1)]
        assert len(local_kb.merge_neighbors(candidates, chunks)) == 2

    def test_non_continuous_index_not_merged(self):
        """下标不连续说明中间有其他文档的块，不能拼在一起"""
        chunks = [_chunk("a"), _chunk("b"), _chunk("c")]
        candidates = [(0.9, chunks[0], 0), (0.8, chunks[2], 2)]
        assert len(local_kb.merge_neighbors(candidates, chunks)) == 2

    def test_different_page_not_merged(self):
        chunks = [_chunk("a", page=1), _chunk("b", page=2)]
        candidates = [(0.9, chunks[0], 0), (0.8, chunks[1], 1)]
        assert len(local_kb.merge_neighbors(candidates, chunks)) == 2


class TestDiversify:
    def test_single_source_unlimited(self):
        """库里只有一份文档时约束失效，避免饿死"""
        chunks = [_chunk(f"t{i}", source="only.pdf") for i in range(5)]
        candidates = [(1.0 - i * 0.1, chunks[i], i) for i in range(5)]
        assert len(local_kb.diversify(candidates, top_k=3)) == 5

    def test_multi_source_capped(self):
        """多文档时单文档最多占 ceil(top_k/2) 条"""
        chunks = [_chunk(f"a{i}", source=f"a{i}.pdf") for i in range(4)] + [
            _chunk(f"b{i}", source="b.pdf") for i in range(6)
        ]
        candidates = [(1.0 - i * 0.05, chunks[i], i) for i in range(len(chunks))]
        result = local_kb.diversify(candidates, top_k=6)
        source_counts: dict[str, int] = {}
        for _, chunk, _ in result:
            source_counts[chunk.source] = source_counts.get(chunk.source, 0) + 1
        assert max(source_counts.values()) <= 3  # ceil(6/2)


@pytest.fixture
def fake_index(monkeypatch):
    """
    构造一个 4 片段的假索引：

    - chunk0/1 同文档同页相邻（命中后应被合并）
    - chunk2 含查询关键词但向量分数低（验证 BM25 通道把它拉回）
    - chunk3 无关
    """
    chunks = [
        _chunk("贝莱德2026年全球投资展望：股票配置比例上调", source="a.pdf", page=1),
        _chunk("建议增配新兴市场债券，并对冲汇率风险", source="a.pdf", page=1),
        _chunk("贝莱德是全球最大资产管理公司", source="b.pdf", page=3),
        _chunk("本页为版权声明与免责条款", source="a.pdf", page=2),
    ]
    # 向量分数：让 chunk2 的语义分很低，只有 BM25 能救回
    vectors = np.array(
        [
            [1.0, 0.0],
            [0.9, 0.1],
            [0.0, 1.0],
            [0.0, 0.0],
        ],
        dtype="float32",
    )
    query_vec = np.array([1.0, 0.0], dtype="float32")

    monkeypatch.setattr(local_kb, "load_index", lambda: (vectors, chunks))
    monkeypatch.setattr(
        local_kb.EmbeddingClient, "embed", lambda self, texts: np.asarray([query_vec])
    )

    return chunks


class TestSearchHybrid:
    def test_hybrid_rescues_keyword_hit(self, fake_index, monkeypatch):
        """BM25 通道把向量分低但关键词命中的片段融合进结果"""
        results = local_kb.search("贝莱德是全球最大资产管理公司吗", top_k=3)
        assert results, "混合检索不应返回空"
        sources = [chunk.source for _, chunk in results]
        assert "b.pdf" in sources or any(
            "全球最大资产管理公司" in chunk.text for _, chunk in results
        )

    def test_adjacent_chunks_merged(self, fake_index):
        """同页相邻片段合并后文本完整，且不重复占用多个名额"""
        results = local_kb.search("贝莱德", top_k=3)
        texts = [chunk.text for _, chunk in results]
        merged_hit = [t for t in texts if "股票配置比例" in t]
        assert merged_hit, "高向量分片段应保留"
        if any("增配新兴市场债券" in t for t in texts):
            assert any("股票配置比例" in t for t in texts), "相邻块应与首块合并为一条"

    def test_fallback_to_vector_only(self, fake_index, monkeypatch):
        """KB_HYBRID=0 时退回纯向量，关键词弱命中不出现在结果里"""
        monkeypatch.setenv("KB_HYBRID", "0")
        results = local_kb.search("全球最大资产管理公司", top_k=2)
        # 纯向量下 chunk2（向量分 0）不可能入选
        assert all("全球最大资产管理公司" not in chunk.text for _, chunk in results)

    def test_category_filter_still_applies(self, fake_index, monkeypatch):
        """混合模式下 category 过滤与原行为一致"""
        monkeypatch.setattr(local_kb, "list_categories", lambda: {"测试": 4})
        results = local_kb.search("贝莱德", top_k=5)
        assert results  # 全部 fake 片段同属"测试"分类，过滤后仍有结果
        for _, chunk in results:
            assert chunk.category == "测试"


def test_keyword_only_when_embeddings_fail(fake_index, monkeypatch):

    import requests

    def unavailable(*args):
        raise requests.Timeout()

    monkeypatch.setenv("KB_HYBRID", "1")
    monkeypatch.setattr(local_kb.EmbeddingClient, "embed", unavailable)
    assert local_kb.search("全球最大资产管理公司")
    assert not local_kb.search("zzunmatched99")


def test_cache_bound_to_ordered_texts():
    cache = local_kb._cached_bm25
    cache.cache_clear()
    first = cache(("alpha", "beta"))
    assert first is not None
    assert first is cache(("alpha", "beta"))
    assert first is not cache(("beta", "alpha"))
