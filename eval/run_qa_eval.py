"""
golden QA 检索命中率评测

测量知识库检索链路（混合检索 + 合并 + 多样性约束）的端到端命中率，
作为切分/检索策略变更前后对比的质量基线。只调用检索，不调 LLM。

判定规则见 eval/golden_qa.yaml 头部注释：
top-5 结果中存在「source 一致 且 命中关键词数达 min_hits」的片段即命中。

用法：
    python eval/run_qa_eval.py            # 跑全部用例
    python eval/run_qa_eval.py --top-k 3  # 改变检索深度（默认与 golden_qa.yaml 一致）

产出：stdout 汇总 + eval/qa_report.json（含逐题名次与耗时）
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import yaml
from dotenv import find_dotenv, load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


load_dotenv(find_dotenv())

from app.knowledge import local_kb  # noqa: E402

QA_SPEC_PATH = ROOT / "eval" / "golden_qa.yaml"
REPORT_PATH = ROOT / "eval" / "qa_report.json"


def keyword_hits(text: str, keywords: list[str]) -> int:
    """统计关键词在片段原文中的命中数"""
    return sum(1 for kw in keywords if kw in text)


def run_case(case: dict, top_k: int) -> dict:
    """执行单条 QA 用例的检索与判定"""
    expect = case["expect"]
    t0 = time.perf_counter()
    results = local_kb.search(
        case["question"], top_k=top_k, category=case.get("category")
    )
    elapsed = time.perf_counter() - t0

    hit_rank: int | None = None
    best_source_rank: int | None = None
    for rank, (_score, chunk) in enumerate(results, start=1):
        if chunk.source == expect["source"] and best_source_rank is None:
            best_source_rank = rank
        if chunk.source != expect["source"]:
            continue
        hits = keyword_hits(chunk.text, expect["keywords"])
        if hits >= expect.get("min_hits", 2):
            hit_rank = rank
            break

    return {
        "id": case["id"],
        "question": case["question"],
        "hit": hit_rank is not None,
        "hit_rank": hit_rank,
        "top1": hit_rank == 1,
        "source_in_top5": best_source_rank is not None,
        "latency_s": round(elapsed, 2),
        "matched": (
            {"rank": hit_rank, "page": results[hit_rank - 1][1].page}
            if hit_rank is not None
            else None
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="golden QA 检索命中率评测")
    parser.add_argument(
        "--top-k", type=int, default=None, help="检索深度，默认取 spec 的 top_k"
    )
    args = parser.parse_args()

    spec = yaml.safe_load(QA_SPEC_PATH.read_text(encoding="utf-8"))
    top_k = args.top_k or int(spec["meta"].get("top_k", 5))

    cases = spec["cases"]
    rows: list[dict] = []
    for case in cases:
        row = run_case(case, top_k)
        rows.append(row)
        flag = "PASS" if row["hit"] else "MISS"
        rank_info = f"rank={row['hit_rank']}" if row["hit"] else "not in top-%d" % top_k
        print(
            f"[{flag}] {row['id']}  {rank_info:<14} {row['latency_s']:>5.2f}s  "
            f"{row['question']}"
        )

    total = len(rows)
    top5_hits = sum(1 for r in rows if r["hit"])
    top1_hits = sum(1 for r in rows if r["top1"])
    source_hits = sum(1 for r in rows if r["source_in_top5"])
    mrr = sum(1.0 / r["hit_rank"] for r in rows if r["hit_rank"]) / total
    avg_latency = sum(r["latency_s"] for r in rows) / total

    summary = {
        "total": total,
        "top_k": top_k,
        "top5_hit_rate": round(top5_hits / total, 4),
        "top1_hit_rate": round(top1_hits / total, 4),
        "source_in_top5_rate": round(source_hits / total, 4),
        "mrr": round(mrr, 4),
        "avg_latency_s": round(avg_latency, 2),
        "rows": rows,
    }

    REPORT_PATH.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print()
    print(
        f"总计 {total} 条 | top-5 命中率 {summary['top5_hit_rate']:.1%} | "
        f"top-1 命中率 {summary['top1_hit_rate']:.1%} | "
        f"文档命中(不限关键词) {summary['source_in_top5_rate']:.1%} | "
        f"MRR {summary['mrr']:.3f} | 平均耗时 {summary['avg_latency_s']:.2f}s"
    )
    print(f"报告已写入 {REPORT_PATH}")
    return 0 if top5_hits == total else 1


if __name__ == "__main__":
    sys.exit(main())
